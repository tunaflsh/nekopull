"""nekoBT HTTP client and JSON API queries."""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, parsing
from .parsing import TORRENT_URL, Release, _CODEC_IDS, _VIDEO_TYPES

LOG = logging.getLogger("nekopull")

JSON_SEARCH_URL = "https://nekobt.to/api/v1/torrents/search"
MEDIA_URL = "https://nekobt.to/media"
GROUPS_URL = "https://nekobt.to/groups"
WEB_SEARCH_URL = "https://nekobt.to/search"
MEDIA_SEARCH_URL = "https://nekobt.to/api/v1/media/search"
ME_URL = "https://nekobt.to/api/v1/users/@me"

# A safety net, not a real limit: a long show with many groups can need a few
# dozen pages. With a poll marker a normal poll fetches one.
_MAX_PAGES = 200
USER_AGENT = f"nekopull/{__version__}"


class NekobtError(RuntimeError):
    """Raised when nekoBT cannot be queried."""


def http_get(
    url: str, *, timeout: float = 30.0, attempts: int = 3, headers: dict | None = None
) -> bytes:
    """GET a URL, honouring 429 Retry-After, with bounded retries."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, **(headers or {})}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            code = exc.code
            retry_after = exc.headers.get("Retry-After")
            exc.close()
            if code == 429 and attempt < attempts:
                wait = _retry_after(retry_after, attempt)
                LOG.warning("rate limited by nekoBT, waiting %ss", wait)
                time.sleep(wait)
                continue
            if code >= 500 and attempt < attempts:
                time.sleep(attempt)
                continue
            raise NekobtError(f"HTTP {code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
            last_error = exc
            if attempt < attempts:
                time.sleep(attempt)
                continue
            reason = getattr(exc, "reason", exc)
            raise NekobtError(f"cannot reach nekoBT: {reason}") from exc
    raise NekobtError(f"giving up on {url}: {last_error}")


def _retry_after(value: str | None, attempt: int) -> int:
    try:
        seconds = int(value or "")
    except (TypeError, ValueError):
        seconds = 5 * attempt
    return max(1, min(seconds, 120))


def _video_type_ids(video_types: list[str]) -> list[int]:
    mapped = [_VIDEO_TYPES[name] for name in video_types if name in _VIDEO_TYPES]
    return mapped if len(mapped) == len(video_types) else []


def _codec_ids(codecs: list[str]) -> list[int]:
    """API ids for every requested codec, or none if one of them has no id."""
    mapped = [_CODEC_IDS[codec] for codec in codecs if codec in _CODEC_IDS]
    return mapped if len(mapped) == len(codecs) else []


def _auth(apikey: str) -> dict[str, str]:
    """An empty key means anonymous access; nekoBT's search allows that."""
    return {"Cookie": f"ssid={apikey}"} if apikey else {}


def _fetch_page(
    apikey: str,
    media_id: str,
    *,
    offset: int,
    limit: int,
    levels: list[int] | None = None,
    codecs: list[str] | None = None,
    video_types: list[str] | None = None,
    allow_batch: bool = False,
    private_magnet: bool = True,
    group_id: str | None = None,
) -> tuple[str | None, list[Release]]:
    params = {
        "media_id": media_id,
        "sort_by": "latest",
        "limit": str(limit),
    }
    if offset:
        params["offset"] = str(offset)
    if group_id:
        params["group_id"] = str(group_id)
    if not allow_batch:
        params["batch"] = "false"
    if levels:
        params["levels"] = ",".join(str(level) for level in levels)
    codec_ids = _codec_ids(codecs or [])
    if codec_ids:
        params["video_codec"] = ",".join(str(index) for index in codec_ids)
    type_ids = _video_type_ids(video_types or [])
    if type_ids:
        params["video_type"] = ",".join(str(index) for index in type_ids)

    url = f"{JSON_SEARCH_URL}?{urllib.parse.urlencode(params)}"
    LOG.debug("%s: GET %s", media_id, url)
    payload = http_get(url, headers=_auth(apikey))
    try:
        answer = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise NekobtError(f"unparseable search response for {media_id}: {exc}") from exc
    if answer.get("error"):
        raise NekobtError(str(answer.get("message") or "nekoBT search failed"))

    block = answer.get("data") or {}
    media = block.get("media") or {}
    episodes = {
        str(entry.get("id")): entry
        for entry in media.get("episodes") or []
        if entry.get("id") is not None
    }
    releases = [
        parsing.release_from_item(item, episodes, private_magnet=private_magnet)
        for item in block.get("results") or []
    ]
    return media.get("title"), releases


def _fetch(
    apikey: str,
    media_id: str,
    *,
    limit: int = 100,
    levels: list[int] | None = None,
    codecs: list[str] | None = None,
    video_types: list[str] | None = None,
    allow_batch: bool = False,
    private_magnet: bool = True,
    group_id: str | None = None,
    since: int | None = None,
    max_pages: int = _MAX_PAGES,
) -> tuple[list[Release], str | None]:
    """Fetch releases for ``media_id``, walking back page by page."""
    page_limit = max(1, min(int(limit), 100))
    releases: list[Release] = []
    title: str | None = None
    offset = 0
    for _ in range(max_pages):
        page_title, page = _fetch_page(
            apikey,
            media_id,
            offset=offset,
            limit=page_limit,
            levels=levels,
            codecs=codecs,
            video_types=video_types,
            allow_batch=allow_batch,
            private_magnet=private_magnet,
            group_id=group_id,
        )
        if isinstance(page_title, str):
            page_title = page_title.strip()
        if page_title:
            title = page_title
        releases.extend(page)
        LOG.debug("%s: page offset=%d returned %d release(s)", media_id, offset, len(page))
        if len(page) < page_limit:
            break
        stamps = [release.uploaded_at for release in page if release.uploaded_at]
        if since is not None and stamps and min(stamps) < since:
            LOG.debug(
                "%s: stopping paging at offset=%d (oldest upload %d < since %d)",
                media_id,
                offset,
                min(stamps),
                since,
            )
            break
        offset += page_limit
    else:
        LOG.warning("%s: stopped paging after %d pages", media_id, max_pages)
    return releases, title


def fetch_releases(
    apikey: str,
    media_id: str,
    *,
    limit: int = 100,
    levels: list[int] | None = None,
    codecs: list[str] | None = None,
    video_types: list[str] | None = None,
    allow_batch: bool = False,
    private_magnet: bool = True,
    group_id: str | None = None,
    since: int | None = None,
    max_pages: int = _MAX_PAGES,
) -> list[Release]:
    """Fetch the releases nekoBT holds for ``media_id``."""
    return _fetch(
        apikey,
        media_id,
        limit=limit,
        levels=levels,
        codecs=codecs,
        video_types=video_types,
        allow_batch=allow_batch,
        private_magnet=private_magnet,
        group_id=group_id,
        since=since,
        max_pages=max_pages,
    )[0]


def fetch_feed(
    apikey: str,
    media_id: str,
    *,
    limit: int = 100,
    levels: list[int] | None = None,
    codecs: list[str] | None = None,
    video_types: list[str] | None = None,
    allow_batch: bool = False,
    private_magnet: bool = True,
    group_id: str | None = None,
    since: int | None = None,
    max_pages: int = _MAX_PAGES,
) -> tuple[list[Release], str | None]:
    """Fetch releases plus the media's own title."""
    return _fetch(
        apikey,
        media_id,
        limit=limit,
        levels=levels,
        codecs=codecs,
        video_types=video_types,
        allow_batch=allow_batch,
        private_magnet=private_magnet,
        group_id=group_id,
        since=since,
        max_pages=max_pages,
    )


def api_key_valid(apikey: str) -> bool:
    """Whether nekoBT accepts the key. Search works anonymously, so ask /users/@me."""
    try:
        payload = http_get(ME_URL, headers=_auth(apikey))
    except NekobtError:
        return False
    try:
        answer = json.loads(payload)
    except json.JSONDecodeError:
        return False
    return not answer.get("error")


def media_info(apikey: str, media_id: str) -> dict | None:
    """Full nekoBT media record (title, episodes, groups) for a media id."""
    payload = http_get(
        f"https://nekobt.to/api/v1/media/{urllib.parse.quote(str(media_id))}",
        headers=_auth(apikey),
    )
    try:
        answer = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if answer.get("error"):
        return None
    return answer.get("data") or None


def media_title(apikey: str, media_id: str) -> str | None:
    """The title nekoBT uses for a media id."""
    data = media_info(apikey, media_id)
    raw = data.get("title") if data else None
    if not isinstance(raw, str):
        return None
    return raw.strip() or None


def lookup_media(query: str, *, limit: int = 10) -> list[dict]:
    """Resolve a title to nekoBT media ids."""
    url = f"{MEDIA_SEARCH_URL}?" + urllib.parse.urlencode({"query": query, "limit": str(limit)})
    payload = http_get(url)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise NekobtError(f"unparseable media search: {exc}") from exc
    if data.get("error"):
        raise NekobtError(data.get("message", "media search failed"))
    return data.get("data", {}).get("results", [])
