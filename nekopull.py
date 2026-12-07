#!/usr/bin/env python3
"""Watch nekoBT for new episodes of the shows you follow.

Each configured show is polled by its nekoBT media id, so a feed only ever
contains that one show. Release titles are parsed for the episode number,
resolution, codec and nekoBT's ``{Tags:Ln;...}`` sub level; nothing else about
them is trusted or needed.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import ctypes
import http.client
import json
import logging
import logging.handlers
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

__version__ = "1.0.0"

LOG = logging.getLogger("nekopull")

JSON_SEARCH_URL = "https://nekobt.to/api/v1/torrents/search"
MEDIA_URL = "https://nekobt.to/media"
GROUPS_URL = "https://nekobt.to/groups"
TORRENT_URL = "https://nekobt.to/torrents"
WEB_SEARCH_URL = "https://nekobt.to/search"

# A safety net, not a real limit: a long show with many groups can need a few
# dozen pages. With a poll marker a normal poll fetches one.
_MAX_PAGES = 200
MEDIA_SEARCH_URL = "https://nekobt.to/api/v1/media/search"
USER_AGENT = f"nekopull/{__version__}"

def _default_config_path() -> Path:
    override = os.environ.get("NEKOPULL_CONFIG")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData/Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "nekopull/config.toml"


def _default_state_path() -> Path:
    override = os.environ.get("NEKOPULL_STATE")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData/Local"))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
    return base / "nekopull/state.db"


CONFIG_PATH = _default_config_path()
STATE_PATH = _default_state_path()
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 3


def _default_log_path() -> Path:
    return _default_state_path().with_name("nekopull.log")

# --- release title parsing -------------------------------------------------

_TAGS = re.compile(r"\s*\{Tags:([^}]*)\}\s*$")
_EP_SXXEYY = re.compile(r"(?i)(?<![A-Za-z0-9])S(\d{1,2})E(\d{1,3})(?:v(\d+))?(?![A-Za-z0-9])")
_EP_NXNN = re.compile(r"(?i)(?<![A-Za-z0-9])(\d{1,2})x(\d{1,3})(?:v(\d+))?(?![A-Za-z0-9])")
_EP_PREFIXED = re.compile(r"(?i)(?<![A-Za-z0-9])EP?(\d{1,4})(?:v(\d+))?(?![A-Za-z0-9])")
_EP_DASH = re.compile(r"(?:^|[\s_])-[\s_](\d{1,4})(?:v(\d+))?(?=[\s_\[(]|$)")
_RESOLUTION = re.compile(r"(?i)(?<![A-Za-z0-9])(2160p|1440p|1080p|720p|576p|480p)(?![A-Za-z0-9])")



@dataclass(slots=True)
class Release:
    """A single release from a feed."""

    title: str
    magnet: str
    infohash: str
    size: int = 0
    level: int | None = None
    resolution: str | None = None
    codec: str | None = None
    video_type: str | None = None
    group: str | None = None
    groups: tuple[str, ...] = ()
    season: int = 0
    episode: int = 0
    absolute: int | None = None
    batch: bool = False
    aired: bool = True
    uploaded_at: int = 0
    audio_lang: frozenset[str] = frozenset()
    sub_lang: frozenset[str] = frozenset()
    fsub_lang: frozenset[str] = frozenset()
    hardsub: bool = False
    mtl: bool = False
    otl: bool = False
    episode_source: str = ""
    url: str = ""
    covered_episodes: tuple[tuple[int, int], ...] = ()

    @property
    def episode_key(self) -> tuple[int, int]:
        return (self.season, self.episode)


def _merge_intervals(
    pairs: list[tuple[int, int]] | tuple[tuple[int, int], ...] | set[tuple[int, int]],
) -> list[tuple[int, int, int]]:
    ordered = sorted({(season, ep) for season, ep in pairs if ep > 0})
    intervals: list[tuple[int, int, int]] = []
    for season, ep in ordered:
        if intervals and intervals[-1][0] == season and ep == intervals[-1][2] + 1:
            s, lo, _ = intervals[-1]
            intervals[-1] = (s, lo, ep)
        else:
            intervals.append((season, ep, ep))
    return intervals


def _intervals_contain(
    intervals: list[tuple[int, int, int]], season: int, episode: int
) -> bool:
    return any(s == season and lo <= episode <= hi for s, lo, hi in intervals)


def _format_episode_span(
    pairs: list[tuple[int, int]] | tuple[tuple[int, int], ...] | set[tuple[int, int]],
    fallback_season: int,
) -> str:
    intervals = _merge_intervals(pairs)
    if not intervals:
        return f"S{fallback_season:02d}"
    return ",".join(
        f"S{s:02d}E{lo:02d}" if lo == hi else f"S{s:02d}E{lo:02d}-E{hi:02d}"
        for s, lo, hi in intervals
    )


# nekoBT's video codec ids, taken from the site's own enum (the frontend bundle
# defines H264=1, H265=2, AV1=3, VP9=4, MPEG2=5, XVID=6, WMV=7, VC1=8,
# Other=0). Probing ?video_codec=N only reveals the ids that have releases, so
# it under-reports: XviD/WMV/VC1 exist but are unused. "other" has no useful
# meaning here, so it is not accepted.
_CODEC_IDS = {
    "h264": 1,
    "h265": 2,
    "av1": 3,
    "vp9": 4,
    "mpeg2": 5,
    "xvid": 6,
    "wmv": 7,
    "vc1": 8,
}
_CODEC_BY_INDEX = {index: name for name, index in _CODEC_IDS.items()}

# The site's release-type enum ("video_type" in the API), also from the frontend
# bundle. 10 is not used.
_VIDEO_TYPES = {
    "other": 0,
    "vhs": 1,
    "laserdisc": 2,
    "tv_encode": 3,
    "tv_raw": 4,
    "dvd_raw": 5,
    "dvd_encode": 6,
    "web_mini": 7,
    "web_encode": 8,
    "web_dl": 9,
    "bd_disc": 11,
    "bd_mini": 12,
    "bd_encode": 13,
    "bd_remux": 14,
    "hybrid": 15,
    "dvd_disc": 16,
}
_VIDEO_TYPE_BY_INDEX = {index: name for name, index in _VIDEO_TYPES.items()}


def _slug(name: str) -> str:
    return re.sub(r"[\s_-]+", "", name).lower()


def split_tags(title: str) -> tuple[str, dict]:
    """Split nekoBT's trailing ``{Tags:L0;V9;C1;A=ja;S=en;}`` block off a title.

    Returns the title without the block and a dict of the parsed fields, e.g.
    ``{"L": 0, "V": 9, "C": 1, "A": "ja", "S": "en"}``.
    """
    match = _TAGS.search(title)
    if not match:
        return title.strip(), {}
    tags: dict = {}
    for part in match.group(1).split(";"):
        part = part.strip()
        if not part:
            continue
        flag = re.fullmatch(r"([A-Za-z]+)(\d+)", part)
        if flag:
            tags[flag.group(1)] = int(flag.group(2))
        elif "=" in part:
            key, value = part.split("=", 1)
            tags[key.strip()] = value.strip()
        else:
            tags[part] = True
    return title[: match.start()].strip(), tags


def _parse_episode_parts(title: str) -> tuple[int | None, int, bool]:
    """Return ``(season, episode, proper)``; season is None when title has no season."""
    match = _EP_SXXEYY.search(title)
    if match:
        return int(match.group(1)), int(match.group(2)), bool(match.group(3))
    match = _EP_NXNN.search(title)
    if match:
        return int(match.group(1)), int(match.group(2)), bool(match.group(3))
    match = _EP_PREFIXED.search(title)
    if match:
        return None, int(match.group(1)), bool(match.group(2))
    match = _EP_DASH.search(title)
    if match:
        return None, int(match.group(1)), bool(match.group(2))
    return None, 0, False


def parse_episode(title: str) -> tuple[int, int, bool]:
    """Return ``(season, episode, proper)``; season is 0 when unknown.

    Patterns are tried most-specific first. Bare numbers are deliberately not
    accepted: with no name to anchor on, "1080p" or "H.264" would match.
    """
    season, episode, proper = _parse_episode_parts(title)
    return (0 if season is None else season), episode, proper


def _parse_air(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _aired(entry: dict, now: datetime) -> bool:
    air = _parse_air(entry.get("airDateUtc"))
    return air is not None and air <= now


def _normalise_fallback(
    season: int, episode: int, episodes: dict[str, dict]
) -> tuple[int, int]:
    """Map a title-derived identifier onto the site's season/episode numbering.

    Absolute numbers (``- 55``) must resolve to the same pair a mapped torrent
    would get, otherwise the same episode could be grabbed twice. An absolute
    number that the media does not know is dropped rather than guessed.
    """
    if season > 0 or episode <= 0:
        return season, episode
    matches = [
        entry for entry in episodes.values() if int(entry.get("absolute") or 0) == episode
    ]
    if not matches:
        return 0, 0
    best = max(
        matches, key=lambda entry: (int(entry.get("season") or 0), int(entry.get("episode") or 0))
    )
    return int(best.get("season") or 0), int(best.get("episode") or 0)


def release_from_item(
    item: dict, episodes: dict[str, dict], *, private_magnet: bool = True
) -> Release:
    """Build a :class:`Release` from a ``/torrents/search`` result.

    ``episodes`` is the ``media.episodes`` map from the same response, which is
    what makes the season and episode exact instead of a guess from the title.
    """
    title = str(item.get("title") or "")
    clean, _ = split_tags(title)
    resolution = _RESOLUTION.search(clean)

    group_names = tuple(
        name
        for g in (item.get("groups") or [])
        if (name := str(g.get("name") or g.get("display_name") or "").strip())
    )
    group = group_names[0] if group_names else None

    uploaded_at = int(item.get("uploaded_at") or 0)

    def languages(field: str) -> frozenset[str]:
        return frozenset(
            code.strip() for code in str(item.get(field) or "").split(",") if code.strip()
        )

    now = datetime.now(timezone.utc)
    by_pair = {
        (int(entry.get("season") or 0), int(entry.get("episode") or 0)): entry
        for entry in episodes.values()
    }
    aired_pairs = [pair for pair, entry in by_pair.items() if _aired(entry, now)]
    latest_aired = max(aired_pairs) if aired_pairs else None

    torrent_id = item.get("id")
    url = f"{TORRENT_URL}/{torrent_id}" if torrent_id is not None and str(torrent_id) else ""
    infohash = str(item.get("infohash") or "").lower()
    raw_episode_ids = item.get("media_episode_ids") or []
    mapped = [
        episodes[str(episode_id)]
        for episode_id in raw_episode_ids
        if str(episode_id) in episodes
    ]
    absolute = None
    aired = True
    covered_episodes: tuple[tuple[int, int], ...] = ()
    if len(mapped) == 1:
        season = int(mapped[0].get("season") or 0)
        episode = int(mapped[0].get("episode") or 0)
        absolute = int(mapped[0].get("absolute") or 0) or None
        aired = _aired(mapped[0], now)
        episode_source = "mapped"
    elif mapped:
        # Several episodes means a pack; record exact covered pairs so split cours stay independent.
        covered_episodes = tuple(
            sorted(
                {
                    (int(entry.get("season") or 0), int(entry.get("episode") or 0))
                    for entry in mapped
                    if int(entry.get("episode") or 0) > 0
                }
            )
        )
        season = (
            min(s for s, _ in covered_episodes)
            if covered_episodes
            else min(int(entry.get("season") or 0) for entry in mapped)
        )
        episode = 0
        episode_source = "pack"
    else:
        if raw_episode_ids:
            LOG.debug(
                "torrent %s (%s): episode ids %s not in media map",
                infohash[:8],
                title,
                raw_episode_ids,
            )
        raw_season, raw_episode, _ = _parse_episode_parts(clean)
        was_absolute = raw_season is None and raw_episode > 0
        if was_absolute:
            absolute = raw_episode
            season, episode = _normalise_fallback(0, raw_episode, episodes)
        else:
            season = 0 if raw_season is None else raw_season
            episode = raw_episode
        episode_source = "title" if episode > 0 else ""
        entry = by_pair.get((season, episode))
        if entry is not None:
            if absolute is None:
                absolute = int(entry.get("absolute") or 0) or None
            aired = _aired(entry, now)
        elif was_absolute:
            aired = False  # an absolute number the media does not know
        else:
            # unmapped title episode: accept it only if the site has aired that far
            aired = (not episodes) or (latest_aired is not None and (season, episode) <= latest_aired)
        LOG.debug(
            "unmapped torrent %s (%s): title S%02dE%02d -> S%02dE%02d, aired=%s%s",
            infohash[:8],
            title,
            0 if raw_season is None else raw_season,
            raw_episode,
            season,
            episode,
            aired,
            f" {url}" if url else "",
        )

    magnet = str(
        (item.get("private_magnet") if private_magnet else item.get("magnet"))
        or item.get("magnet")
        or ""
    )

    return Release(
        title=title,
        magnet=magnet,
        infohash=infohash,
        size=_as_int(item.get("filesize")),
        level=item.get("level") if isinstance(item.get("level"), int) else None,
        resolution=resolution.group(1).lower() if resolution else None,
        codec=_CODEC_BY_INDEX.get(item.get("video_codec")),
        video_type=_VIDEO_TYPE_BY_INDEX.get(item.get("video_type")),
        group=group,
        groups=group_names,
        season=season,
        episode=episode,
        absolute=absolute,
        batch=bool(item.get("batch")),
        aired=aired,
        uploaded_at=uploaded_at,
        audio_lang=languages("audio_lang"),
        sub_lang=languages("sub_lang"),
        fsub_lang=languages("fsub_lang"),
        hardsub=bool(item.get("hardsub")),
        mtl=bool(item.get("mtl")),
        otl=bool(item.get("otl")),
        episode_source=episode_source,
        url=url,
        covered_episodes=covered_episodes,
    )


# --- http ------------------------------------------------------------------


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
        since=since,
        max_pages=max_pages,
    )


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
    since: int | None = None,
    max_pages: int = _MAX_PAGES,
) -> tuple[list[Release], str | None]:
    """Fetch releases for ``media_id``, walking back page by page.

    The response carries each torrent's episode ids plus the media's episode
    map, so season and episode come from the site rather than from the title.
    ``since`` is when this media was last polled (ms); paging stops once a page
    holds an upload older than that, so reuploads of old episodes are still
    seen and nothing is skipped because of episode numbering. Without
    ``since`` the whole back catalogue is read.
    """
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
) -> tuple[str | None, list[Release]]:
    params = {
        "media_id": media_id,
        "sort_by": "latest",
        "limit": str(limit),
    }
    if offset:
        params["offset"] = str(offset)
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
        release_from_item(item, episodes, private_magnet=private_magnet)
        for item in block.get("results") or []
    ]
    return media.get("title"), releases


def _video_type_ids(video_types: list[str]) -> list[int]:
    mapped = [_VIDEO_TYPES[name] for name in video_types if name in _VIDEO_TYPES]
    return mapped if len(mapped) == len(video_types) else []


def _codec_ids(codecs: list[str]) -> list[int]:
    """API ids for every requested codec, or none if one of them has no id."""
    mapped = [_CODEC_IDS[codec] for codec in codecs if codec in _CODEC_IDS]
    return mapped if len(mapped) == len(codecs) else []


ME_URL = "https://nekobt.to/api/v1/users/@me"



def _auth(apikey: str) -> dict[str, str]:
    """An empty key means anonymous access; nekoBT's search allows that."""
    return {"Cookie": f"ssid={apikey}"} if apikey else {}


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


def _as_int(value: str | None) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# --- configuration ---------------------------------------------------------


class ConfigError(RuntimeError):
    """Raised when config.toml is unusable."""


@dataclass(slots=True)
class Defaults:
    levels: list[int] = field(default_factory=list)
    codecs: list[str] = field(default_factory=list)
    video_types: list[str] = field(default_factory=list)
    resolutions: list[str] = field(default_factory=lambda: ["1080p"])
    allow_batch: bool = False
    private_magnet: bool = True
    subdir: bool | str = False
    groups: list[str] = field(default_factory=list)
    audio: list[str] = field(default_factory=list)
    subs: list[str] = field(default_factory=list)
    hardsub: bool | None = None
    mtl: bool | None = None
    otl: bool | None = None

    def merged(self, overrides: dict) -> Defaults:
        data = {
            "levels": list(self.levels),
            "codecs": list(self.codecs),
            "video_types": list(self.video_types),
            "resolutions": list(self.resolutions),
            "allow_batch": self.allow_batch,
            "private_magnet": self.private_magnet,
            "subdir": self.subdir,
            "groups": list(self.groups),
            "audio": list(self.audio),
            "subs": list(self.subs),
            "hardsub": self.hardsub,
            "mtl": self.mtl,
            "otl": self.otl,
        }
        for key, value in overrides.items():
            if value is not None:
                data[key] = value
        return Defaults(**data)


@dataclass(slots=True)
class Show:
    media_id: str
    title: str | None = None
    levels: list[int] | None = None
    codecs: list[str] | None = None
    video_types: list[str] | None = None
    resolutions: list[str] | None = None
    groups: list[str] | None = None
    allow_batch: bool | None = None
    private_magnet: bool | None = None
    subdir: bool | str | None = None
    audio: list[str] | None = None
    subs: list[str] | None = None
    hardsub: bool | None = None
    mtl: bool | None = None
    otl: bool | None = None
    begin: tuple[int, int] | None = None

    def overrides(self) -> dict:
        return {
            "levels": None if self.levels is None else list(self.levels),
            "codecs": None if self.codecs is None else list(self.codecs),
            "video_types": None if self.video_types is None else list(self.video_types),
            "resolutions": None if self.resolutions is None else list(self.resolutions),
            "allow_batch": self.allow_batch,
            "private_magnet": self.private_magnet,
            "subdir": self.subdir,
            "groups": None if self.groups is None else list(self.groups),
            "audio": None if self.audio is None else list(self.audio),
            "subs": None if self.subs is None else list(self.subs),
            "hardsub": self.hardsub,
            "mtl": self.mtl,
            "otl": self.otl,
        }


DEFAULT_CLIENT_TYPE = "transmission"
DEFAULT_CLIENT_URL = "http://127.0.0.1:9091/transmission/rpc"
SECRET_SERVICE = "nekopull"
SECRET_APIKEY = "apikey"
SECRET_STUB = "keyring"
_SECRET_STUBS = frozenset({SECRET_STUB, "libsecret"})


@dataclass(slots=True)
class ClientConfig:
    """Connection settings handed to a torrent client backend."""

    type: str = DEFAULT_CLIENT_TYPE
    url: str = DEFAULT_CLIENT_URL
    username: str = ""
    password: str = ""
    download_dir: str | None = None


@dataclass(slots=True)
class Config:
    apikey: str
    apikey_source: str
    defaults: Defaults
    shows: list[Show]
    client: ClientConfig = field(default_factory=ClientConfig)
    state_path: Path = STATE_PATH
    interval: str = "1d"


_TOP_LEVEL_KEYS = {"apikey", "state_path", "interval", "defaults", "show", "client"}
_SHOW_KEYS = {
    "media_id",
    "title",
    "begin",
    "levels",
    "codec",
    "type",
    "resolutions",
    "groups",
    "batch",
    "private_magnet",
    "subdir",
    "audio",
    "subs",
    "hardsub",
    "mtl",
    "otl",
}
_SHOW_EDITABLE_KEYS = _SHOW_KEYS - {"media_id"}
_DEFAULT_KEYS = {
    "levels",
    "codec",
    "type",
    "resolutions",
    "batch",
    "private_magnet",
    "subdir",
    "groups",
    "audio",
    "subs",
    "hardsub",
    "mtl",
    "otl",
}

_TOGGLE_KEYS = {"hardsub", "mtl", "otl"}

# config-facing key -> Defaults attribute
_DEFAULTS_ALIASES = {"type": "video_types", "batch": "allow_batch"}
_CLIENT_KEYS = {"type", "url", "username", "password", "download_dir"}
_CODECS = set(_CODEC_IDS)

# nekoBT's own language list, taken from the site's frontend bundle. Regional
# variants are separate codes; a bare code matches its variants ("fr" accepts
# "fr-fr"), but "en" does not accept "enm" (English (Weeb)).
_LANGUAGES = frozenset(
    """ja en enm af sq ar eu bn bs bg my yue ca kw hr cs da nl eo et fi fil gd gl
    ka de el gu he hi hu is id ga it jv kn kk ko la lv lt mk ms ml mt zh mr mn
    ne no fa pl pa ro ru sr si sk sl sv ta te th tr uk ur vi zxx zh-hans
    zh-hant fr-fr fr-ca pt-pt pt-br es-es es-419""".split()
)


def _language_matches(have, want: str) -> bool:
    """Whether a configured code is present; a bare code accepts its variants."""
    if not have:
        return False
    if want in have:
        return True
    return "-" not in want and any(code.startswith(want + "-") for code in have)


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else [value]


_BEGIN_SEASON = re.compile(r"(?i)^\s*S(\d{1,2})(?:E(\d{1,3}))?\s*$")
_BEGIN_ABSOLUTE = re.compile(r"^\s*(\d{1,4})\s*$")


def _begin_value(path: Path, where: str, value) -> tuple[int, int] | int | None:
    """Parse ``begin``: ``S03``/``S03E07`` as a pair, or an absolute number."""
    if value is None:
        return None
    text = str(value).strip()
    match = _BEGIN_SEASON.match(text)
    if match:
        return int(match.group(1)), int(match.group(2) or 0)
    match = _BEGIN_ABSOLUTE.match(text)
    if match and not isinstance(value, float):
        return int(match.group(1))
    raise ConfigError(
        f"{path}: {where} `begin` must be S03, S03E07, or an absolute episode number"
    )


def _video_type_list(path: Path, where: str, value) -> list[str] | None:
    if value is None:
        return None
    raw_items = _as_list(value)
    if any(not isinstance(item, str) for item in raw_items):
        raise ConfigError(f"{path}: {where} `type` entries must be strings")
    requested = [_slug(item) for item in raw_items]
    by_slug = {_slug(name): name for name in _VIDEO_TYPES}
    unknown = [item for item in requested if item not in by_slug]
    if unknown:
        raise ConfigError(
            f"{path}: {where} has unknown video type(s): {', '.join(unknown)}"
            f" (known: {', '.join(sorted(_VIDEO_TYPES))})"
        )
    return [by_slug[item] for item in requested]


def _language_list(path: Path, where: str, value, key: str) -> list[str] | None:
    if value is None:
        return None
    raw_items = _as_list(value)
    if any(not isinstance(item, str) for item in raw_items):
        raise ConfigError(f"{path}: {where} `{key}` entries must be strings")
    languages = [item.strip().lower() for item in raw_items]
    unknown = [code for code in languages if code not in _LANGUAGES]
    if unknown:
        raise ConfigError(
            f"{path}: {where} `{key}` has unknown language(s): {', '.join(unknown)}"
            f" (known: {', '.join(sorted(_LANGUAGES))})"
        )
    return languages


def _toggle(path: Path, where: str, key: str, value) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ConfigError(f"{path}: {where} `{key}` must be true or false")
    return value


_UNSAFE_DIR_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _safe_subdir_name(title: str, fallback: str) -> str:
    """Turn a show title into a safe single-segment folder name."""
    cleaned = _UNSAFE_DIR_CHARS.sub(" ", title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned or cleaned in {".", ".."} or cleaned.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        return fallback
    return cleaned


def _subdir_value(path: Path, where: str, value) -> bool | str | None:
    """Parse ``subdir`` on a show: boolean or safe relative folder name."""
    if value is None or isinstance(value, bool):
        return value
    if not isinstance(value, str):
        raise ConfigError(f"{path}: {where} `subdir` must be true, false, or a relative folder name")
    text = value.strip()
    if not text or "\x00" in text or "\\" in text:
        raise ConfigError(f"{path}: {where} `subdir` must be a non-empty relative folder name")
    if text.startswith("/"):
        raise ConfigError(f"{path}: {where} `subdir` must be relative, not an absolute path")
    parts = [part.strip() for part in text.split("/") if part.strip()]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ConfigError(f"{path}: {where} `subdir` must not contain '.' or '..' segments")
    for part in parts:
        if ":" in part or part.endswith(".") or part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
            raise ConfigError(f"{path}: {where} `subdir` contains invalid folder name {part!r}")
    return "/".join(parts)


def _level_list(path: Path, where: str, value) -> list[int] | None:
    if value is None:
        return None
    levels: list[int] = []
    for item in _as_list(value):
        if isinstance(item, bool) or not isinstance(item, int):
            raise ConfigError(f"{path}: {where} `levels` entries must be integers")
        if not 0 <= item <= 3:
            raise ConfigError(
                f"{path}: {where} `levels` entries must be between 0 and 3 (got {item})"
            )
        levels.append(int(item))
    return levels


def _resolution_list(path: Path, where: str, value) -> list[str] | None:
    if value is None:
        return None
    resolutions: list[str] = []
    for item in _as_list(value):
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{path}: {where} `resolutions` entries must be non-empty strings")
        resolutions.append(item.strip().lower())
    return resolutions


def _group_list(path: Path, where: str, value) -> list[str] | None:
    if value is None:
        return None
    groups: list[str] = []
    for item in _as_list(value):
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{path}: {where} `groups` entries must be non-empty strings")
        groups.append(item.strip())
    return groups


def _codec_list(path: Path, where: str, value) -> list[str] | None:
    if value is None:
        return None
    raw_items = _as_list(value)
    if any(not isinstance(item, str) for item in raw_items):
        raise ConfigError(f"{path}: {where} `codec` entries must be strings")
    codecs = [item.lower() for item in raw_items]
    unknown = [codec for codec in codecs if codec not in _CODECS]
    if unknown:
        raise ConfigError(
            f"{path}: {where} has unknown codec(s): {', '.join(unknown)}"
            f" (known: {', '.join(sorted(_CODECS))})"
        )
    return codecs


def _parse_config_dict(
    raw: dict,
    path: Path,
    *,
    allow_empty_shows: bool = False,
) -> tuple[Defaults, list[Show], dict, str, str, str | None, Path, str]:
    unknown_top = set(raw) - _TOP_LEVEL_KEYS
    if unknown_top:
        raise ConfigError(
            f"{path}: unknown keys: {', '.join(sorted(unknown_top))}"
            f" (known: {', '.join(sorted(_TOP_LEVEL_KEYS))})"
        )

    defaults_raw = raw.get("defaults", {})
    if not isinstance(defaults_raw, dict):
        raise ConfigError(f"{path}: [defaults] must be a table")
    defaults = Defaults()
    for key, value in defaults_raw.items():
        if key not in _DEFAULT_KEYS:
            raise ConfigError(f"{path}: unknown defaults key `{key}`")
        if key == "levels":
            defaults.levels = _level_list(path, "[defaults]", value) or []
        elif key == "codec":
            defaults.codecs = _codec_list(path, "[defaults]", value) or []
        elif key == "type":
            defaults.video_types = _video_type_list(path, "[defaults]", value) or []
        elif key == "resolutions":
            defaults.resolutions = _resolution_list(path, "[defaults]", value) or []
        elif key == "groups":
            defaults.groups = _group_list(path, "[defaults]", value) or []
        elif key == "batch":
            if not isinstance(value, bool):
                raise ConfigError(f"{path}: [defaults] `batch` must be true or false")
            defaults.allow_batch = value
        elif key == "private_magnet":
            if not isinstance(value, bool):
                raise ConfigError(f"{path}: [defaults] `private_magnet` must be true or false")
            defaults.private_magnet = value
        elif key == "subdir":
            if not isinstance(value, bool):
                raise ConfigError(f"{path}: [defaults] `subdir` must be true or false")
            defaults.subdir = value
        elif key == "audio":
            defaults.audio = _language_list(path, "[defaults]", value, "audio") or []
        elif key == "subs":
            defaults.subs = _language_list(path, "[defaults]", value, "subs") or []
        elif key in _TOGGLE_KEYS:
            setattr(defaults, key, _toggle(path, "[defaults]", key, value))
        else:
            setattr(defaults, key, value)

    shows_raw = raw.get("show", [])
    if not isinstance(shows_raw, list) or any(not isinstance(entry, dict) for entry in shows_raw):
        raise ConfigError(f"{path}: [[show]] entries must be tables")
    shows: list[Show] = []
    for index, entry in enumerate(shows_raw, start=1):
        unknown = set(entry) - _SHOW_KEYS
        if unknown:
            raise ConfigError(
                f"{path}: show #{index} has unknown keys: {', '.join(sorted(unknown))}"
            )
        media_id = entry.get("media_id")
        if not isinstance(media_id, str) or not media_id:
            raise ConfigError(f"{path}: show #{index} is missing `media_id`")
        if re.search(r"\s", media_id):
            # completion reads ids as tab-separated records, and argparse takes
            # them as bare words, so an id may not contain whitespace.
            raise ConfigError(
                f"{path}: show #{index}: `media_id` must not contain whitespace"
            )
        title_raw = entry.get("title")
        if title_raw is not None and not isinstance(title_raw, str):
            raise ConfigError(f"{path}: show #{index}: `title` must be a string")
        title = title_raw.strip() or None if isinstance(title_raw, str) else None
        for boolean_key in ("batch", "private_magnet", *_TOGGLE_KEYS):
            if boolean_key in entry and not isinstance(entry[boolean_key], bool):
                raise ConfigError(
                    f"{path}: show #{index}: `{boolean_key}` must be true or false"
                )
        shows.append(
            Show(
                media_id=media_id,
                title=title,
                levels=_level_list(path, f"show #{index}", entry.get("levels")),
                codecs=_codec_list(path, f"show #{index}", entry.get("codec")),
                video_types=_video_type_list(path, f"show #{index}", entry.get("type")),
                resolutions=_resolution_list(path, f"show #{index}", entry.get("resolutions")),
                groups=_group_list(path, f"show #{index}", entry.get("groups")),
                allow_batch=entry.get("batch"),
                private_magnet=entry.get("private_magnet"),
                subdir=_subdir_value(path, f"show #{index}", entry.get("subdir")),
                audio=_language_list(path, f"show #{index}", entry.get("audio"), "audio"),
                subs=_language_list(path, f"show #{index}", entry.get("subs"), "subs"),
                hardsub=entry.get("hardsub"),
                mtl=entry.get("mtl"),
                otl=entry.get("otl"),
                begin=_begin_value(path, f"show #{index}", entry.get("begin")),
            )
        )
    if not shows and not allow_empty_shows:
        raise ConfigError(f"{path}: no [[show]] entries")

    client_raw = raw.get("client", {})
    if not isinstance(client_raw, dict):
        raise ConfigError(f"{path}: [client] must be a table")
    unknown = set(client_raw) - _CLIENT_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown client keys: {', '.join(sorted(unknown))}")
    client_type = client_raw.get("type", DEFAULT_CLIENT_TYPE)
    if not isinstance(client_type, str) or client_type not in CLIENTS:
        raise ConfigError(
            f"{path}: unsupported client `{client_type}` (known: {', '.join(sorted(CLIENTS))})"
        )
    client_url = client_raw.get("url", DEFAULT_CLIENT_URL)
    if not isinstance(client_url, str) or not client_url.startswith(("http://", "https://")):
        raise ConfigError(f"{path}: [client] `url` must be an http:// or https:// URL")
    download_dir_raw = client_raw.get("download_dir")
    if download_dir_raw is not None and not isinstance(download_dir_raw, str):
        raise ConfigError(f"{path}: [client] `download_dir` must be a string")
    download_dir = (
        (download_dir_raw.strip() or None) if isinstance(download_dir_raw, str) else None
    )

    interval = raw.get("interval", "1d")
    if not isinstance(interval, str):
        raise ConfigError(f"{path}: `interval` must be a string")
    _parse_interval(interval)  # validated here so a typo fails at load

    state_raw = raw.get("state_path", STATE_PATH)
    if not isinstance(state_raw, (str, Path)):
        raise ConfigError(f"{path}: `state_path` must be a string")
    # Default to the state directory, not next to the config: the state is
    # not portable between machines and must survive a reboot.
    state_path = Path(state_raw).expanduser()

    for table, cred_key in ((raw, "apikey"), (client_raw, "username"), (client_raw, "password")):
        val = table.get(cred_key)
        if val is not None and not isinstance(val, str):
            raise ConfigError(f"{path}: `{cred_key}` must be a string")

    return (
        defaults,
        shows,
        client_raw,
        client_type,
        client_url,
        download_dir,
        state_path,
        interval,
    )


def _missing_config_error(path: Path) -> ConfigError:
    return ConfigError(
        f"config not found: {path} (run `nekopull add <media_id>` to create one, or copy config.example.toml)"
    )


def load_config(
    path: Path | str = CONFIG_PATH,
    *,
    migrate: bool = True,
    cache: dict[str, str] | None = None,
    resolve: bool = True,
    allow_empty_shows: bool = False,
) -> Config:
    path = Path(path).expanduser()
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except FileNotFoundError:
        raise _missing_config_error(path) from None
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None

    (
        defaults,
        shows,
        client_raw,
        client_type,
        client_url,
        download_dir,
        state_path,
        interval,
    ) = _parse_config_dict(raw, path, allow_empty_shows=allow_empty_shows)

    stash = migrate and secret_store_available()
    secrets = {} if cache is None else cache
    stubbed: list[str] = []
    apikey = _credential(
        path,
        raw,
        "apikey",
        "apikey",
        stash=stash,
        stubbed=stubbed,
        cache=secrets,
        resolve=resolve,
    )
    backend = _secret_backend_name()
    if not apikey and str(raw.get("apikey")) in _SECRET_STUBS:
        apikey_source = f"{backend} (not read)"
    elif not apikey:
        apikey_source = "none (anonymous)"
    elif str(raw.get("apikey")) in _SECRET_STUBS:
        apikey_source = f"{backend} ({SECRET_SERVICE}/{SECRET_APIKEY})"
    elif "apikey" in stubbed:
        apikey_source = f"{backend} (migrated)"
    else:
        apikey_source = "config file"

    client = ClientConfig(
        type=client_type,
        url=client_url,
        username=_credential(
            path,
            client_raw,
            "username",
            "client-username",
            stash=stash,
            stubbed=stubbed,
            cache=secrets,
            resolve=resolve,
        ),
        password=_credential(
            path,
            client_raw,
            "password",
            "client-password",
            stash=stash,
            stubbed=stubbed,
            cache=secrets,
            resolve=resolve,
        ),
        download_dir=download_dir,
    )
    if stubbed and not _stub_config(path, stubbed):
        raise ConfigError(
            f"{path}: stored credentials in {_secret_backend_name()} but could not rewrite the file;"
            " replace them with the stub by hand"
        )

    return Config(
        apikey,
        apikey_source,
        defaults,
        shows,
        client,
        state_path,
        interval,
    )


def _secret_backend_name() -> str:
    return "wincred" if sys.platform == "win32" else "libsecret"


def _credential(
    path: Path,
    table: dict,
    key: str,
    name: str,
    *,
    stash: bool,
    stubbed: list[str],
    required: bool = False,
    cache: dict[str, str] | None = None,
    resolve: bool = True,
) -> str:
    value = table.get(key)
    if value is None or value == "":
        if required:
            raise ConfigError(f"{path}: `{key}` is required")
        return ""
    if not isinstance(value, str):
        raise ConfigError(f"{path}: `{key}` must be a string")
    if value in _SECRET_STUBS:
        if not resolve:
            return ""  # this command has no use for the secret
        if cache is not None and name in cache:
            return cache[name]
        stored = read_secret(name)
        if stored is not None:
            if cache is not None:
                cache[name] = stored
            return stored
        raise ConfigError(
            f"{path}: no {name} in {_secret_backend_name()}. Put it back as {key} = \"...\""
            " and nekopull will store it for you."
        )
    if stash and store_secret(name, value):
        stubbed.append(key)
    if cache is not None:
        cache[name] = value
    return value


_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_WIN_ERROR_NOT_FOUND = 1168


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("Type", ctypes.c_uint32),
        ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


def _wincred_dll():
    if sys.platform != "win32":
        return None
    windll = getattr(ctypes, "WinDLL", None)
    if windll is None:
        return None
    try:
        advapi32 = windll("advapi32", use_last_error=True)
    except OSError as exc:
        LOG.warning("cannot load advapi32.dll: %s", exc)
        return None
    advapi32.CredReadW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = ctypes.c_int
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), ctypes.c_uint32]
    advapi32.CredWriteW.restype = ctypes.c_int
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    return advapi32


def _wincred_read(name: str) -> str | None:
    advapi32 = _wincred_dll()
    if advapi32 is None:
        return None
    cred_ptr = ctypes.POINTER(_CREDENTIALW)()
    target = f"{SECRET_SERVICE}/{name}"
    if not advapi32.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr)):
        err = ctypes.get_last_error()
        if err != _WIN_ERROR_NOT_FOUND:
            LOG.warning("cannot query wincred (%s): error %d", name, err)
        return None
    try:
        cred = cred_ptr.contents
        size = cred.CredentialBlobSize
        if not size or not cred.CredentialBlob:
            return None
        raw = bytes(cred.CredentialBlob[:size])
    finally:
        advapi32.CredFree(cred_ptr)
    if len(raw) % 2 == 0:
        text = raw.decode("utf-16-le", errors="replace").rstrip("\x00")
    else:
        text = raw.decode("utf-8", errors="replace").rstrip("\x00")
    return text or None


def _wincred_store(name: str, value: str) -> bool:
    advapi32 = _wincred_dll()
    if advapi32 is None:
        return False
    raw = value.encode("utf-16-le")
    blob = (ctypes.c_ubyte * len(raw))(*raw)
    cred = _CREDENTIALW(
        Type=_CRED_TYPE_GENERIC,
        TargetName=f"{SECRET_SERVICE}/{name}",
        Comment=f"nekopull {name}",
        CredentialBlobSize=len(raw),
        CredentialBlob=blob,
        Persist=_CRED_PERSIST_LOCAL_MACHINE,
        UserName=name,
    )
    if not advapi32.CredWriteW(ctypes.byref(cred), 0):
        LOG.warning("wincred refused to store %s: error %d", name, ctypes.get_last_error())
        return False
    return True


def secret_tool_available() -> bool:
    return shutil.which("secret-tool") is not None


def secret_store_available() -> bool:
    if sys.platform == "win32":
        return _wincred_dll() is not None
    return secret_tool_available()


def _secret_command(*args: str) -> list[str]:
    return ["secret-tool", *args, "service", SECRET_SERVICE, "username"]


def read_secret(name: str) -> str | None:
    """Return the stored credential, or None when it is not there."""
    if sys.platform == "win32":
        return _wincred_read(name)
    if not secret_tool_available():
        return None
    try:
        result = subprocess.run(
            [*_secret_command("lookup"), name],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("cannot query libsecret: %s", exc)
        return None
    if result.returncode != 0:
        return None
    return result.stdout.removesuffix("\n").removesuffix("\r") or None


def store_secret(name: str, value: str) -> bool:
    """Write a credential to the OS secret store; True when it was stored."""
    if sys.platform == "win32":
        return _wincred_store(name, value)
    if not secret_tool_available():
        return False
    try:
        result = subprocess.run(
            [
                "secret-tool",
                "store",
                f"--label=nekopull {name}",
                "service",
                SECRET_SERVICE,
                "username",
                name,
            ],
            input=value + "\n",
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("cannot store %s in libsecret: %s", name, exc)
        return False
    if result.returncode != 0:
        LOG.warning("libsecret refused to store %s: %s", name, result.stderr.strip())
        return False
    return True


_TOP_SCALAR_ORDER = ("apikey", "state_path", "interval")
_CLIENT_KEY_ORDER = ("type", "url", "username", "password", "download_dir")
_DEFAULTS_KEY_ORDER = (
    "levels",
    "codec",
    "type",
    "resolutions",
    "groups",
    "audio",
    "subs",
    "hardsub",
    "mtl",
    "otl",
    "batch",
    "private_magnet",
    "subdir",
)
_SHOW_KEY_ORDER = ("media_id", "title", "begin", *_DEFAULTS_KEY_ORDER)


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_key(key: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", key):
        return key
    return _toml_string(key)


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items() if v is not None) + " }"
    raise TypeError(f"unsupported TOML value: {type(value).__name__}")


def _ordered_keys(table: dict, preferred: tuple[str, ...]) -> list[str]:
    seen = [key for key in preferred if key in table]
    rest = sorted(key for key in table if key not in preferred)
    return [*seen, *rest]


def _dump_table_lines(table: dict, preferred: tuple[str, ...]) -> list[str]:
    lines: list[str] = []
    for key in _ordered_keys(table, preferred):
        value = table[key]
        if value is not None:
            lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    return lines


def _dump_config_toml(raw: dict) -> str:
    """Serialize a validated config mapping cleanly with stdlib primitives."""
    blocks: list[list[str]] = []

    scalar_keys = [
        key
        for key in _ordered_keys(raw, _TOP_SCALAR_ORDER)
        if key not in {"client", "defaults", "show"} and not isinstance(raw[key], dict)
    ]
    scalar_lines = [
        f"{_toml_key(key)} = {_toml_value(raw[key])}"
        for key in scalar_keys
        if raw[key] is not None
    ]
    if scalar_lines:
        blocks.append(scalar_lines)

    for section, preferred in (("client", _CLIENT_KEY_ORDER), ("defaults", _DEFAULTS_KEY_ORDER)):
        table = raw.get(section)
        if isinstance(table, dict):
            blocks.append([f"[{section}]", *_dump_table_lines(table, preferred)])

    for key in sorted(raw):
        if key not in {"client", "defaults", "show"} and isinstance(raw[key], dict):
            blocks.append([f"[{_toml_key(key)}]", *_dump_table_lines(raw[key], ())])

    shows = raw.get("show")
    if isinstance(shows, list):
        for entry in shows:
            if isinstance(entry, dict):
                blocks.append(["[[show]]", *_dump_table_lines(entry, _SHOW_KEY_ORDER)])

    if not blocks:
        return ""
    return "\n\n".join("\n".join(block) for block in blocks) + "\n"


def _atomic_write_text(path: Path, text: str) -> None:
    existed = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        if existed:
            shutil.copymode(path, temporary)
        os.replace(temporary, path)
    except BaseException:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def _stub_config(path: Path, keys: list[str]) -> bool:
    """Replace migrated credential values with the stub, in one write."""
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        LOG.warning("cannot read %s to move credentials: %s", path, exc)
        return False
    for key in keys:
        if key == "apikey":
            if key not in raw:
                LOG.warning("cannot find `%s =` in %s", key, path)
                return False
            raw[key] = SECRET_STUB
        else:
            client = raw.get("client")
            if not isinstance(client, dict) or key not in client:
                LOG.warning("cannot find `[client] %s =` in %s", key, path)
                return False
            client[key] = SECRET_STUB
    try:
        _atomic_write_text(path, _dump_config_toml(raw))
    except OSError as exc:
        LOG.warning("cannot rewrite %s: %s", path, exc)
        return False
    LOG.info("credentials moved to %s; %s now uses the stub", _secret_backend_name(), path)
    return True


# --- state -----------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS grabbed (
    infohash  TEXT PRIMARY KEY,
    media_id  TEXT NOT NULL,
    season    INTEGER NOT NULL,
    episode   INTEGER NOT NULL,
    title     TEXT NOT NULL,
    level     INTEGER,
    url       TEXT NOT NULL DEFAULT '',
    grabbed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS grabbed_episode ON grabbed (media_id, season, episode);
CREATE TABLE IF NOT EXISTS grabbed_episodes (
    media_id  TEXT NOT NULL,
    season    INTEGER NOT NULL,
    episode   INTEGER NOT NULL,
    infohash  TEXT NOT NULL,
    PRIMARY KEY (media_id, season, episode, infohash)
);
CREATE INDEX IF NOT EXISTS grabbed_episodes_lookup
    ON grabbed_episodes (media_id, season, episode);
CREATE TABLE IF NOT EXISTS polls (
    media_id  TEXT PRIMARY KEY,
    polled_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
    media_id   TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _sqlite_readonly_uri(path: Path) -> str:
    resolved = path.resolve()
    raw = str(resolved)
    if raw.startswith("\\\\?\\UNC\\"):
        resolved = Path("\\\\" + raw[8:])
    elif raw.startswith("\\\\?\\"):
        resolved = Path(raw[4:])
    uri = resolved.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri[len("file://") :]
    return f"{uri}?mode=ro"


class State:
    """Remembers which releases and episodes were already handed off."""

    def __init__(self, path: Path | str, *, readonly: bool = False):
        path = Path(path)
        if readonly:
            self._connection = sqlite3.connect(_sqlite_readonly_uri(path), uri=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        creating = not path.exists()
        self._connection = sqlite3.connect(path)
        self._connection.executescript(_SCHEMA)
        if not self._has_url_column():
            self._connection.execute(
                "ALTER TABLE grabbed ADD COLUMN url TEXT NOT NULL DEFAULT ''"
            )
        self._connection.execute(
            "INSERT OR IGNORE INTO grabbed_episodes (media_id, season, episode, infohash)"
            " SELECT media_id, season, episode, infohash FROM grabbed WHERE episode > 0"
        )
        self._connection.commit()
        if creating:
            LOG.info("creating state database at %s", path)

    def _has_url_column(self) -> bool:
        cols = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(grabbed)").fetchall()
        }
        return "url" in cols

    def _has_grabbed_episodes_table(self) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'grabbed_episodes'"
        ).fetchone()
        return row is not None

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> State:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def has_release(self, infohash: str) -> bool:
        if not infohash:
            return False
        row = self._connection.execute(
            "SELECT 1 FROM grabbed WHERE infohash = ?", (infohash,)
        ).fetchone()
        return row is not None

    def newest_episode(self, media_id: str) -> tuple[int, int] | None:
        row = self._connection.execute(
            "SELECT season, episode FROM grabbed WHERE media_id = ?"
            " ORDER BY season DESC, episode DESC LIMIT 1",
            (media_id,),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def last_poll(self, media_id: str) -> int | None:
        row = self._connection.execute(
            "SELECT polled_at FROM polls WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row[0] if row else None

    def mark_polled(self, media_id: str, when: int) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO polls (media_id, polled_at) VALUES (?, ?)",
            (media_id, when),
        )
        self._connection.commit()

    def forget(self, media_id: str, episode: str | tuple[int, int] | None = None) -> int:
        """Drop recorded releases for a show, or for one exact episode/pack spec."""
        has_ep_table = self._has_grabbed_episodes_table()
        if episode is None:
            cursor = self._connection.execute(
                "DELETE FROM grabbed WHERE media_id = ?", (media_id,)
            )
            if has_ep_table:
                self._connection.execute(
                    "DELETE FROM grabbed_episodes WHERE media_id = ?", (media_id,)
                )
            self._connection.commit()
            return cursor.rowcount
        target = _normalize_state_spec(episode)
        hashes = [
            infohash
            for infohash, spec, *_ in self._grabbed_specs(media_id)
            if spec == target
        ]
        if not hashes:
            return 0
        placeholders = ",".join("?" for _ in hashes)
        cursor = self._connection.execute(
            f"DELETE FROM grabbed WHERE media_id = ? AND infohash IN ({placeholders})",
            (media_id, *hashes),
        )
        if has_ep_table:
            self._connection.execute(
                f"DELETE FROM grabbed_episodes WHERE media_id = ? AND infohash IN ({placeholders})",
                (media_id, *hashes),
            )
        self._connection.commit()
        return cursor.rowcount

    def reset_poll(self, media_id: str) -> None:
        """Forget when the show was last polled, so the next poll reads it all."""
        self._connection.execute("DELETE FROM polls WHERE media_id = ?", (media_id,))
        self._connection.commit()

    def record_media(self, media_id: str, title: str) -> None:
        """Remember the title nekoBT uses for a show."""
        self._connection.execute(
            "INSERT OR REPLACE INTO media (media_id, title, updated_at) VALUES (?, ?, ?)",
            (media_id, title, datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        self._connection.commit()

    def media_titles(self) -> dict[str, str]:
        rows = self._connection.execute("SELECT media_id, title FROM media").fetchall()
        return {row[0]: row[1] for row in rows}

    def count(self, media_id: str, episode: str | tuple[int, int] | None = None) -> int:
        if episode is None:
            row = self._connection.execute(
                "SELECT COUNT(*) FROM grabbed WHERE media_id = ?", (media_id,)
            ).fetchone()
            return row[0] if row else 0
        target = _normalize_state_spec(episode)
        return sum(1 for _ih, spec, *_ in self._grabbed_specs(media_id) if spec == target)

    def episodes(self, media_id: str) -> list[tuple[int, int]]:
        """Recorded episodes of a show, oldest first, packs excluded."""
        rows = self._connection.execute(
            "SELECT DISTINCT season, episode FROM grabbed"
            " WHERE media_id = ? AND episode > 0 ORDER BY season, episode",
            (media_id,),
        ).fetchall()
        return [(row[0], row[1]) for row in rows]

    def _grabbed_specs(
        self, media_id: str
    ) -> list[tuple[str, str, int, int, str, str]]:
        """Grabbed rows with canonical specs: (infohash, spec, season, episode, title, url)."""
        has_url = self._has_url_column()
        has_ep_table = self._has_grabbed_episodes_table()
        select_url = "url" if has_url else "''"
        rows = self._connection.execute(
            f"SELECT infohash, season, episode, title, {select_url} FROM grabbed WHERE media_id = ?",
            (media_id,),
        ).fetchall()
        covered_by_hash: dict[str, list[tuple[int, int]]] = {}
        if has_ep_table:
            for infohash, season, episode in self._connection.execute(
                "SELECT infohash, season, episode FROM grabbed_episodes"
                " WHERE media_id = ? ORDER BY season, episode",
                (media_id,),
            ).fetchall():
                covered_by_hash.setdefault(infohash, []).append((season, episode))
        items: list[tuple[tuple[int, int, int, str, str], tuple[str, str, int, int, str, str]]] = []
        for infohash, season, episode, title, url in rows:
            if episode > 0:
                spec = f"S{season:02d}E{episode:02d}"
                sort_key = (season, episode, 0, title, infohash)
            else:
                pairs = covered_by_hash.get(infohash, [])
                spec = _format_episode_span(pairs, season)
                first_s, first_e = pairs[0] if pairs else (season, 0)
                sort_key = (first_s, first_e, -1, title, infohash)
            items.append((sort_key, (infohash, spec, season, episode, title, url or "")))
        items.sort(key=lambda entry: entry[0])
        return [entry[1] for entry in items]

    def episode_details(self, media_id: str) -> list[tuple[str, int, int, str, str]]:
        """Recorded episodes and packs of a show: (label, season, episode, title, url)."""
        return [
            (spec, season, episode, title, url)
            for _ih, spec, season, episode, title, url in self._grabbed_specs(media_id)
        ]

    def covering_packs(self, media_id: str, season: int, episode: int) -> list[str]:
        """Canonical specs of grabbed packs whose coverage includes (season, episode)."""
        if episode <= 0 or not self._has_grabbed_episodes_table():
            return []
        pack_hashes = {
            row[0]
            for row in self._connection.execute(
                "SELECT ge.infohash FROM grabbed_episodes ge"
                " JOIN grabbed g ON g.infohash = ge.infohash"
                " WHERE ge.media_id = ? AND ge.season = ? AND ge.episode = ? AND g.episode = 0",
                (media_id, season, episode),
            ).fetchall()
        }
        if not pack_hashes:
            return []
        return [
            spec
            for infohash, spec, *_ in self._grabbed_specs(media_id)
            if infohash in pack_hashes
        ]

    def covered_intervals(self, media_id: str) -> list[tuple[int, int, int]]:
        """Canonical merged (season, start_ep, end_ep) intervals across grabbed releases."""
        pairs = set(
            self._connection.execute(
                "SELECT season, episode FROM grabbed WHERE media_id = ? AND episode > 0",
                (media_id,),
            ).fetchall()
        )
        if self._has_grabbed_episodes_table():
            pairs.update(
                self._connection.execute(
                    "SELECT season, episode FROM grabbed_episodes"
                    " WHERE media_id = ? AND episode > 0",
                    (media_id,),
                ).fetchall()
            )
        return _merge_intervals(pairs)

    def has_episode(self, media_id: str, season: int, episode: int) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM grabbed WHERE media_id = ? AND season = ? AND episode = ?",
            (media_id, season, episode),
        ).fetchone()
        if row is not None:
            return True
        if episode > 0 and self._has_grabbed_episodes_table():
            row = self._connection.execute(
                "SELECT 1 FROM grabbed_episodes WHERE media_id = ? AND season = ? AND episode = ?",
                (media_id, season, episode),
            ).fetchone()
            return row is not None
        return False

    def backfill_url(self, infohash: str, url: str) -> bool:
        """Fill in an empty torrent URL when matching an already-grabbed infohash."""
        if not infohash or not url:
            return False
        cursor = self._connection.execute(
            "UPDATE grabbed SET url = ? WHERE infohash = ? AND url = ''",
            (url, infohash),
        )
        if cursor.rowcount:
            self._connection.commit()
            return True
        return False

    def record(self, media_id: str, release: Release) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO grabbed"
            " (infohash, media_id, season, episode, title, level, url, grabbed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                release.infohash,
                media_id,
                release.season,
                release.episode,
                release.title,
                release.level,
                release.url,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        self._connection.execute(
            "DELETE FROM grabbed_episodes WHERE infohash = ?", (release.infohash,)
        )
        pairs = (
            release.covered_episodes
            if release.covered_episodes
            else (((release.season, release.episode),) if release.episode > 0 else ())
        )
        if pairs:
            self._connection.executemany(
                "INSERT OR IGNORE INTO grabbed_episodes (media_id, season, episode, infohash)"
                " VALUES (?, ?, ?, ?)",
                [(media_id, season, episode, release.infohash) for season, episode in pairs],
            )
        self._connection.commit()


# --- torrent clients -------------------------------------------------------


class ClientError(RuntimeError):
    """Raised when the torrent client cannot be reached or refuses a request."""


class TorrentClient:
    """Backend interface every client implements."""

    name = "base"

    def __init__(self, config: ClientConfig, *, timeout: float = 30.0):
        self.url = config.url
        self.download_dir = config.download_dir
        self.timeout = timeout

    def version(self) -> str:
        raise NotImplementedError

    def default_download_dir(self) -> str | None:
        return None

    def add(
        self, magnet: str, tags: list[str] | None = None, download_dir: str | None = None
    ) -> str:
        """Add a magnet link; return ``added``, ``duplicate`` or ``error``."""
        raise NotImplementedError


class Transmission(TorrentClient):
    """Transmission RPC backend (session id handshake included)."""

    name = "transmission"

    def __init__(self, config: ClientConfig, *, timeout: float = 30.0):
        super().__init__(config, timeout=timeout)
        self.session_id: str | None = None
        self._default_download_dir: str | None = None
        self._default_download_dir_loaded = False
        self._authorization = ""
        if config.username:
            token = base64.b64encode(f"{config.username}:{config.password}".encode()).decode()
            self._authorization = f"Basic {token}"

    def _call(self, method: str, arguments: dict | None = None) -> dict:
        payload = json.dumps({"method": method, "arguments": arguments or {}}).encode()
        for _ in range(2):
            headers = {
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if self._authorization:
                headers["Authorization"] = self._authorization
            if self.session_id:
                headers["X-Transmission-Session-Id"] = self.session_id
            request = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 409:
                    self.session_id = exc.headers.get("X-Transmission-Session-Id")
                    exc.close()
                    if not self.session_id:
                        raise ClientError("Transmission did not send a session id") from exc
                    continue
                code = exc.code
                exc.close()
                raise ClientError(f"Transmission HTTP {code}") from exc
            except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                raise ClientError(f"cannot reach Transmission: {reason}") from exc
            try:
                answer = json.loads(body)
            except json.JSONDecodeError as exc:
                raise ClientError(f"unparseable Transmission response: {exc}") from exc
            if answer.get("result") != "success":
                raise ClientError(f"Transmission refused {method}: {answer.get('result')}")
            return answer.get("arguments", {})
        raise ClientError("Transmission session handshake failed")

    def version(self) -> str:
        return self._call("session-get").get("version", "unknown")

    def default_download_dir(self) -> str | None:
        if not self._default_download_dir_loaded:
            raw = self._call("session-get").get("download-dir")
            self._default_download_dir = str(raw).strip() or None if raw is not None else None
            self._default_download_dir_loaded = True
        return self._default_download_dir

    def add(
        self, magnet: str, tags: list[str] | None = None, download_dir: str | None = None
    ) -> str:
        arguments: dict = {"filename": magnet}
        target_dir = download_dir if download_dir is not None else self.download_dir
        if target_dir:
            arguments["download-dir"] = target_dir
        if tags:
            arguments["labels"] = tags
        answer = self._call("torrent-add", arguments)
        if "torrent-added" in answer:
            return "added"
        if "torrent-duplicate" in answer:
            return "duplicate"
        return "error"


CLIENTS: dict[str, type[TorrentClient]] = {Transmission.name: Transmission}


def make_client(config: ClientConfig) -> TorrentClient:
    backend = CLIENTS.get(config.type)
    if backend is None:
        raise ConfigError(
            f"unsupported client `{config.type}` (known: {', '.join(sorted(CLIENTS))})"
        )
    return backend(config)


# --- selection -------------------------------------------------------------


def _rejection_reason(
    release: Release, settings: Defaults, begin: tuple[int, int] | int | None = None
) -> str | None:
    """Return the first filter reason rejecting ``release``, or None when accepted."""
    if not release.aired:
        return "not aired"
    if not settings.allow_batch and release.batch:
        return "batch disabled"
    if settings.resolutions and release.resolution not in settings.resolutions:
        return f"resolution {release.resolution!r} not in {settings.resolutions}"
    if begin is not None:
        if isinstance(begin, tuple):
            if release.batch and release.covered_episodes:
                if max(release.covered_episodes) < begin:
                    return f"before begin {begin}"
            elif release.episode_key < begin:
                return f"before begin {begin}"
        elif release.absolute is None:
            return f"no absolute episode number for begin {begin}"
        elif release.absolute < begin:
            return f"before begin {begin}"
    if settings.levels and release.level not in settings.levels:
        return f"level {release.level!r} not in {settings.levels}"
    if settings.codecs and release.codec not in settings.codecs:
        return f"codec {release.codec!r} not in {settings.codecs}"
    if settings.video_types and release.video_type not in settings.video_types:
        return f"type {release.video_type!r} not in {settings.video_types}"
    if settings.audio and not all(
        _language_matches(release.audio_lang, want) for want in settings.audio
    ):
        return f"audio {sorted(release.audio_lang)} missing {settings.audio}"
    if settings.subs and not any(
        _language_matches(release.sub_lang, want)
        or _language_matches(release.fsub_lang, want)
        for want in settings.subs
    ):
        return f"subs {sorted(release.sub_lang | release.fsub_lang)} missing {settings.subs}"
    for toggle in ("hardsub", "mtl", "otl"):
        wanted = getattr(settings, toggle)
        if wanted is not None and getattr(release, toggle) != wanted:
            return f"{toggle}={getattr(release, toggle)} != {wanted}"
    return None


def passes_filters(
    release: Release, settings: Defaults, begin: tuple[int, int] | int | None = None
) -> bool:
    return _rejection_reason(release, settings, begin) is None


def _preference(value: str | None, order: list) -> int:
    """Position of ``value`` in a configured order; 0 when there is no order."""
    if not order:
        return 0
    try:
        return order.index(value)
    except ValueError:
        return len(order)


def rank(release: Release, settings: Defaults) -> tuple:
    """Sort key: group, resolution, sub level, release type, codec.

    Each configured list doubles as a preference order, so the first entry wins
    a tie. Anything still tied falls back to feed order, i.e. the newest release.
    """
    order = [group.lower() for group in settings.groups]
    release_groups = release.groups or ((release.group,) if release.group else ())
    if not order:
        group_rank = 0
    elif release_groups:
        group_rank = min(_preference(name.lower(), order) for name in release_groups)
    else:
        group_rank = len(order)
    level = release.level if release.level is not None else -1
    return (
        group_rank,
        _preference(release.resolution, settings.resolutions),
        -level,
        _preference(release.video_type, settings.video_types),
        _preference(release.codec, settings.codecs),
    )


def select(
    releases: list[Release],
    settings: Defaults,
    *,
    media_id: str = "",
    state: State | None = None,
    begin: tuple[int, int] | int | None = None,
) -> list[Release]:
    """Pick at most one release per episode, best-first, skipping known ones."""
    prefix = media_id or "select"
    pack_candidates: dict[tuple[int, int, tuple[tuple[int, int], ...]], list[Release]] = {}
    single_candidates: dict[tuple[int, int], list[Release]] = {}
    for release in releases:
        if not release.infohash:
            LOG.debug("%s: skipped %s: missing infohash", prefix, release.title)
            continue
        if release.episode <= 0 and not (release.batch and settings.allow_batch):
            LOG.debug(
                "%s: skipped %s (%s): no episode number (S%02dE%02d, batch=%s)",
                prefix,
                release.infohash[:8],
                release.title,
                release.season,
                release.episode,
                release.batch,
            )
            continue
        reason = _rejection_reason(release, settings, begin)
        if reason is not None:
            LOG.debug(
                "%s: rejected S%02dE%02d %s (%s): %s%s",
                prefix,
                release.season,
                release.episode,
                release.infohash[:8],
                release.title,
                reason,
                f" {release.url}" if release.url else "",
            )
            continue
        if release.batch and release.episode == 0:
            pack_key = (release.season, release.episode, release.covered_episodes)
            pack_candidates.setdefault(pack_key, []).append(release)
        else:
            single_candidates.setdefault(release.episode_key, []).append(release)

    chosen: list[Release] = []
    state_intervals = (
        state.covered_intervals(media_id) if (state is not None and media_id) else []
    )
    run_intervals: list[tuple[int, int, int]] = []
    grabbed_specs = (
        state._grabbed_specs(media_id)
        if (state is not None and media_id)
        else []
    )
    state_seasons = {
        season
        for _ih, spec, season, episode, *_ in grabbed_specs
        if episode == 0 and season > 0 and spec == f"S{season:02d}"
    }
    run_seasons: set[int] = set()
    existing_specs = {spec for _ih, spec, *_ in grabbed_specs}

    pack_entries: list[
        tuple[tuple, Release, tuple[int, int, tuple[tuple[int, int], ...]], list[Release]]
    ] = []
    for pack_key, group in pack_candidates.items():
        best = min(group, key=lambda release: rank(release, settings))
        season, _ep, covered = pack_key
        sort_key = (
            rank(best, settings),
            min(covered) if covered else (season, 0),
            -len(covered),
            season,
            covered,
        )
        pack_entries.append((sort_key, best, pack_key, group))
    pack_entries.sort(key=lambda entry: entry[0])

    for _sort_key, best, pack_key, group in pack_entries:
        season, _ep, covered = pack_key
        span = _format_episode_span(covered, season)
        if state is not None and state.has_release(best.infohash):
            LOG.debug(
                "%s: skipped %s %s: infohash already in state",
                prefix,
                span,
                best.infohash[:8],
            )
            continue
        if covered:
            if any(
                s in state_seasons
                or s in run_seasons
                or _intervals_contain(run_intervals, s, ep)
                or _intervals_contain(state_intervals, s, ep)
                for s, ep in covered
            ):
                LOG.debug(
                    "%s: skipped %s (%d candidate(s)): covered episode already recorded",
                    prefix,
                    span,
                    len(group),
                )
                continue
        elif season > 0:
            if (
                season in state_seasons
                or season in run_seasons
                or any(s == season for s, _, _ in state_intervals)
                or any(s == season for s, _, _ in run_intervals)
            ):
                LOG.debug(
                    "%s: skipped %s (%d candidate(s)): season already recorded",
                    prefix,
                    span,
                    len(group),
                )
                continue
        elif span in existing_specs:
            LOG.debug(
                "%s: skipped %s (%d candidate(s)): episode already in state",
                prefix,
                span,
                len(group),
            )
            continue
        LOG.debug(
            "%s: picked %s (%s) from %d candidate(s): %s rank=%s %s%s",
            prefix,
            span,
            best.episode_source or "unknown",
            len(group),
            best.infohash[:8],
            rank(best, settings),
            best.title,
            f" {best.url}" if best.url else "",
        )
        if len(group) > 1:
            for candidate in group:
                if candidate is not best:
                    LOG.debug(
                        "%s:   not picked %s: %s rank=%s %s%s",
                        prefix,
                        span,
                        candidate.infohash[:8],
                        rank(candidate, settings),
                        candidate.title,
                        f" {candidate.url}" if candidate.url else "",
                    )
        chosen.append(best)
        if covered:
            covered_pairs = {
                (s, e)
                for s, lo, hi in run_intervals
                for e in range(lo, hi + 1)
            }
            covered_pairs.update(covered)
            run_intervals = _merge_intervals(covered_pairs)
        elif season > 0:
            run_seasons.add(season)
        else:
            existing_specs.add(span)

    for key in sorted(single_candidates):
        group = single_candidates[key]
        if key[0] in run_seasons or _intervals_contain(run_intervals, key[0], key[1]):
            LOG.debug(
                "%s: skipped S%02dE%02d (%d candidate(s)): covered by selected pack",
                prefix,
                key[0],
                key[1],
                len(group),
            )
            continue
        if key[0] in state_seasons or _intervals_contain(state_intervals, key[0], key[1]):
            LOG.debug(
                "%s: skipped S%02dE%02d (%d candidate(s)): episode already in state",
                prefix,
                key[0],
                key[1],
                len(group),
            )
            continue
        best = min(group, key=lambda release: rank(release, settings))
        if state is not None and state.has_release(best.infohash):
            LOG.debug(
                "%s: skipped S%02dE%02d %s: infohash already in state",
                prefix,
                key[0],
                key[1],
                best.infohash[:8],
            )
            continue
        LOG.debug(
            "%s: picked S%02dE%02d (%s) from %d candidate(s): %s rank=%s %s%s",
            prefix,
            key[0],
            key[1],
            best.episode_source or "unknown",
            len(group),
            best.infohash[:8],
            rank(best, settings),
            best.title,
            f" {best.url}" if best.url else "",
        )
        if len(group) > 1:
            for candidate in group:
                if candidate is not best:
                    LOG.debug(
                        "%s:   not picked S%02dE%02d: %s rank=%s %s%s",
                        prefix,
                        key[0],
                        key[1],
                        candidate.infohash[:8],
                        rank(candidate, settings),
                        candidate.title,
                        f" {candidate.url}" if candidate.url else "",
                    )
        chosen.append(best)
    return chosen


# --- commands --------------------------------------------------------------


def command_run(config: Config, options: argparse.Namespace) -> int:
    return _run_once(config, dry_run=options.dry_run, only=options.show)


_RELOAD_DEBOUNCE = 5.0


def command_daemon(config: Config, options: argparse.Namespace) -> int:
    """Poll on an interval, watching the config file for changes."""
    # main already resolved these; seed the cache so the first poll does not
    # ask the keyring again (which shows up as a second prompt/notification).
    secrets: dict[str, str] = {}
    if config.apikey:
        secrets["apikey"] = config.apikey
    if config.client.username:
        secrets["client-username"] = config.client.username
    if config.client.password:
        secrets["client-password"] = config.client.password

    path = Path(options.config).expanduser()
    interval = _daemon_interval(config, options)
    LOG.info(
        "holding credentials in memory; polling every %ss, watching %s, state %s",
        interval,
        path,
        config.state_path,
    )
    if not config.shows:
        LOG.info("no shows configured; watching %s for changes", path)
    stamp = _config_mtime(path)
    next_poll = 0.0
    reload_before_poll = False
    pending_reload: float | None = None
    while True:
        now = time.monotonic()
        if now >= next_poll:
            if reload_before_poll:
                stamp = _config_mtime(path)
                try:
                    config = load_config(path, migrate=False, cache=secrets, allow_empty_shows=True)
                except ConfigError as exc:
                    LOG.error("config reload failed (%s); keeping the previous one", exc)
            reload_before_poll = True
            pending_reload = None
            interval = _daemon_interval(config, options)
            if config.shows:
                try:
                    _run_once(config, dry_run=options.dry_run)
                except KeyboardInterrupt:
                    raise
                except Exception:  # a bad run must not kill the daemon
                    LOG.exception("run failed, will retry next interval")
            next_poll = time.monotonic() + interval
        else:
            current = _config_mtime(path)
            if current != stamp:
                stamp = current
                pending_reload = now + _RELOAD_DEBOUNCE
                LOG.debug("config change detected; reloading in %.0fs", _RELOAD_DEBOUNCE)
            if pending_reload is not None and now >= pending_reload:
                pending_reload = None
                try:
                    config = load_config(path, migrate=False, cache=secrets, allow_empty_shows=True)
                except ConfigError as exc:
                    LOG.error("config reload failed (%s); keeping the previous one", exc)
                else:
                    if config.shows:
                        LOG.info(
                            "config changed; reloaded, polling now (every %ss, state %s)",
                            _daemon_interval(config, options),
                            config.state_path,
                        )
                        reload_before_poll = False
                        next_poll = 0.0
                        continue
                    LOG.info("config changed; no shows configured, waiting for changes to %s", path)
                    reload_before_poll = False
                    next_poll = time.monotonic() + _daemon_interval(config, options)
        wake = next_poll if pending_reload is None else min(next_poll, pending_reload)
        time.sleep(max(0.0, min(1.0, wake - time.monotonic())))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _config_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _daemon_interval(config: Config, options: argparse.Namespace) -> int:
    return _parse_interval(options.interval or config.interval)


_INTERVAL = re.compile(r"^\s*(\d+)\s*([smhd])\s*$")
_INTERVAL_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _parse_interval(value: str) -> int:
    match = _INTERVAL.match(str(value))
    if not match:
        raise ConfigError(f"interval must look like 30m, 1h or 1d (got {value!r})")
    amount = int(match.group(1))
    if amount <= 0:
        raise ConfigError(f"interval must be greater than zero (got {value!r})")
    return amount * _INTERVAL_SECONDS[match.group(2)]


def _is_windows_path(path: str) -> bool:
    return "\\" in path or (len(path) >= 2 and path[0].isalpha() and path[1] == ":")


def _resolve_download_dir(
    base_dir: str | None,
    subdir: bool | str,
    title: str,
    fallback: str,
    *,
    client: TorrentClient | None = None,
) -> str | None:
    if subdir is False:
        return base_dir
    folder = subdir if isinstance(subdir, str) else _safe_subdir_name(title, fallback)
    base = base_dir
    if not base and client is not None:
        base = client.default_download_dir()
    if not base:
        if client is None:
            return folder
        raise ClientError(
            f"{client.name} did not report a default download directory; set [client].download_dir"
        )
    if _is_windows_path(base):
        return str(PureWindowsPath(base) / PureWindowsPath(*folder.split("/")))
    return str(PurePosixPath(base) / folder)


def _run_once(config: Config, *, dry_run: bool = False, only: list[str] | None = None) -> int:
    selected = _select_shows(config, only)
    failures = 0
    added = 0
    LOG.debug("using state %s", config.state_path)
    state_ctx = (
        contextlib.nullcontext(None)
        if dry_run and not config.state_path.exists()
        else State(config.state_path, readonly=dry_run)
    )
    with state_ctx as state:
        client = None if dry_run else make_client(config.client)
        for show in selected:
            settings = config.defaults.merged(show.overrides())
            label = show.title or show.media_id
            started = _now_ms()
            handed_over = True
            since = state.last_poll(show.media_id) if state is not None else None
            LOG.debug(
                "%s: fetching releases (since=%s)",
                show.media_id,
                since if since is not None else "never",
            )
            try:
                releases, feed_title = fetch_feed(
                    config.apikey,
                    show.media_id,
                    levels=settings.levels,
                    codecs=settings.codecs,
                    video_types=settings.video_types,
                    allow_batch=settings.allow_batch,
                    private_magnet=settings.private_magnet,
                    since=since,
                )
            except NekobtError as exc:
                LOG.error("%s: %s", label, exc)
                failures += 1
                continue
            feed_title = feed_title.strip() if isinstance(feed_title, str) else None
            label = feed_title or show.title or show.media_id
            log_label = label if label == show.media_id else f"{label} ({show.media_id})"
            show_url = f"{MEDIA_URL}/{urllib.parse.quote(show.media_id)}"
            if not dry_run and state is not None:
                if feed_title:
                    state.record_media(show.media_id, feed_title)
                for release in releases:
                    if release.infohash and release.url and state.has_release(release.infohash):
                        state.backfill_url(release.infohash, release.url)
            picks = select(
                releases, settings, media_id=show.media_id, state=state, begin=show.begin
            )
            LOG.info(
                "%s: %d releases, %d new episode(s) %s",
                log_label,
                len(releases),
                len(picks),
                show_url,
            )
            target_dir: str | None = None
            if picks:
                try:
                    target_dir = _resolve_download_dir(
                        config.client.download_dir,
                        settings.subdir,
                        label,
                        show.media_id,
                        client=client,
                    )
                except ClientError as exc:
                    LOG.error("%s: %s", label, exc)
                    failures += 1
                    handed_over = False
                    picks = []
                else:
                    if target_dir is not None:
                        LOG.debug("%s: download_dir=%s", show.media_id, target_dir)
            for release in picks:
                source = (
                    " (from title)"
                    if release.episode_source == "title"
                    else " (pack)"
                    if release.episode_source == "pack"
                    else ""
                )
                meta = [release.resolution or "?"]
                if release.level is not None:
                    meta.append(f"L{release.level}")
                if release.infohash:
                    meta.append(release.infohash[:8])
                ep_label = (
                    _format_episode_span(release.covered_episodes, release.season)
                    if release.covered_episodes
                    else f"S{release.season:02d}E{release.episode:02d}"
                )
                description = (
                    f"{log_label} {ep_label}{source}"
                    f" [{', '.join(meta)}] {release.title}"
                )
                suffix = f" {release.url}" if release.url else ""
                if dry_run:
                    dest = f" -> {target_dir}" if target_dir else ""
                    LOG.info("[dry-run] would add %s%s%s", description, dest, suffix)
                    added += 1
                    continue
                assert client is not None
                try:
                    if target_dir is not None:
                        result = client.add(release.magnet, tags=[label], download_dir=target_dir)
                    else:
                        result = client.add(release.magnet, tags=[label])
                except ClientError as exc:
                    LOG.error("%s: %s", label, exc)
                    failures += 1
                    handed_over = False
                    break
                if result not in {"added", "duplicate"}:
                    LOG.error("%s (%s)%s", description, result, suffix)
                    failures += 1
                    handed_over = False
                    continue
                LOG.info("%s (%s)%s", description, result, suffix)
                if result == "added":
                    added += 1
                state.record(show.media_id, release)
                LOG.debug(
                    "%s: recorded S%02dE%02d (%s) in state",
                    show.media_id,
                    release.season,
                    release.episode,
                    release.infohash[:8],
                )
            if handed_over and not dry_run:
                # Only a poll that handed everything over may move the marker;
                # otherwise a failed add would fall behind it and never retry.
                state.mark_polled(show.media_id, started)
                LOG.debug("%s: marked polled at %d", show.media_id, started)
    if dry_run:
        LOG.info("[dry-run] done: %d would be added, %d failure(s)", added, failures)
    else:
        LOG.info("done: %d added, %d failure(s)", added, failures)
    return 1 if failures else 0


def _select_shows(config: Config, wanted: list[str] | None) -> list[Show]:
    if not wanted:
        return config.shows
    lookup = {show.media_id.lower(): show for show in config.shows}
    chosen = []
    for name in wanted:
        show = lookup.get(name.lower())
        if show is None:
            raise ConfigError(f"unknown show: {name}")
        chosen.append(show)
    return chosen


def _format_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(item) for item in value) if value else "[]"
    if isinstance(value, tuple) and len(value) == 2:
        return f"S{value[0]:02d}" if value[1] == 0 else f"S{value[0]:02d}E{value[1]:02d}"
    return str(value)


_MEDIA_ID_RE = re.compile(r"^[sm]\d+$", re.IGNORECASE)


def _supports_hyperlinks(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    try:
        if not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if sys.platform == "win32":
        return bool(
            os.environ.get("WT_SESSION")
            or os.environ.get("TERM_PROGRAM")
            or os.environ.get("TERM")
        )
    return os.environ.get("TERM") != "dumb"


def _terminal_link(text: str, url: str, *, enabled: bool | None = None) -> str:
    if enabled is None:
        enabled = _supports_hyperlinks()
    if not enabled or not url:
        return text
    return f"\x1b]8;;{url}\x1b\\{text}\x1b]8;;\x1b\\"


def _format_media_line(media_id: str | None, year, title: str, *, links: bool) -> str:
    mid = str(media_id) if media_id else "?"
    pad = " " * max(0, 8 - len(mid))
    text = f"{mid}  {year if year is not None else '????'}  {title}"
    url = f"{MEDIA_URL}/{urllib.parse.quote(mid)}" if media_id else ""
    return f"{pad}{_terminal_link(text, url, enabled=links)}"


def _format_group_langs(langs: dict) -> str:
    parts: list[str] = []
    for key in ("fsub", "sub"):
        codes = [str(code) for code in (langs.get(key) or []) if code]
        if not codes:
            continue
        shown = ", ".join(codes[:4])
        if len(codes) > 4:
            shown += f" (+{len(codes) - 4})"
        parts.append(f"{key}: {shown}")
    return "; ".join(parts)


def _episode_search_url(
    media_id: str,
    episode_ids: list[str],
    *,
    group_id: str = "",
    match_any: bool = False,
) -> str:
    if not media_id or not episode_ids:
        return ""
    params: list[tuple[str, str]] = [("media_id", media_id)]
    if group_id:
        params.append(("group_id", group_id))
    params.append(("episode_ids", ",".join(episode_ids)))
    if match_any:
        params.append(("episode_match_any", "true"))
    return f"{WEB_SEARCH_URL}?{urllib.parse.urlencode(params, safe=',')}"


def _match_media_groups(info: dict, query: str) -> list[dict]:
    needle = query.strip().lower()
    if not needle:
        return []
    matched: list[dict] = []
    for entry in info.get("groups") or []:
        candidates = (
            entry.get("name"),
            entry.get("display_name"),
            entry.get("tag"),
            entry.get("display_tag"),
            str(entry.get("id") or ""),
        )
        if any(
            isinstance(val, str) and val.strip().lower() == needle
            for val in candidates
        ):
            matched.append(entry)
    return matched


def _group_episode_status(ep_meta: dict) -> str:
    level = ep_meta.get("level")
    vtype = _VIDEO_TYPE_BY_INDEX.get(ep_meta.get("video_type"))
    parts: list[str] = []
    if isinstance(level, int):
        parts.append(f"L{level}")
    if vtype:
        parts.append(vtype)
    if ep_meta.get("mtl"):
        parts.append("mtl")
    return " ".join(parts) or "available"


def _episode_group_counts(info: dict) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in info.get("groups") or []:
        for ep_id in entry.get("episodes") or {}:
            key = str(ep_id)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _format_detailed_episodes(
    ordered: list[dict],
    status_for: dict[str, str],
    media_id: str,
    *,
    group_id: str = "",
    links: bool = False,
) -> None:
    rows: list[tuple[str, str, str, str, str, str]] = []
    for ep in ordered:
        season = int(ep.get("season") or 0)
        number = int(ep.get("episode") or 0)
        ep_tag = f"S{season:02d}E{number:02d}"
        air = _parse_air(ep.get("airDateUtc"))
        date_str = air.strftime("%Y-%m-%d") if air else "TBA"
        ep_id = str(ep["id"]) if ep.get("id") is not None else ""
        status = status_for[ep_id]
        abs_num = ep.get("absolute")
        abs_str = f"#{abs_num}" if abs_num else ""
        title = str(ep.get("title") or "")
        url = _episode_search_url(media_id, [ep_id], group_id=group_id) if ep_id else ""
        rows.append((ep_tag, abs_str, date_str, status, title, url))
    ep_w = max(len(r[0]) for r in rows)
    has_abs = any(r[1] for r in rows)
    abs_w = max(5, max(len(r[1]) for r in rows)) if has_abs else 0
    status_w = max(11, max(len(r[3]) for r in rows))
    for ep_tag, abs_str, date_str, status, title, url in rows:
        abs_col = f"  {abs_str:<{abs_w}}" if has_abs else ""
        title_col = f"  {title}" if title else ""
        row_text = f"{ep_tag:<{ep_w}}{abs_col}  {date_str:<10}  {status:<{status_w}}{title_col}"
        print(f"  {_terminal_link(row_text, url, enabled=links)}")


def _print_media_episodes(
    info: dict,
    *,
    detailed: bool,
    group_filter: str | None = None,
    links: bool = False,
) -> None:
    episodes = list(info.get("episodes") or [])
    media_id = str(info.get("id") or "")
    ordered = sorted(
        episodes,
        key=lambda ep: (
            int(ep.get("season") or 0) == 0,
            int(ep.get("season") or 0),
            int(ep.get("episode") or 0),
        ),
    )
    if group_filter is not None:
        matched = _match_media_groups(info, group_filter)
        header_name = (
            str(matched[0].get("name") or matched[0].get("display_name") or group_filter.strip())
            if len(matched) == 1
            else group_filter.strip()
        )
        print(f"episodes ({header_name}):")
        if not matched or not episodes:
            print("  (none)")
            return
        group_id = str(matched[0].get("id") or "") if len(matched) == 1 else ""
        ep_meta_by_id: dict[str, dict] = {}
        for group_entry in matched:
            for ep_id, meta in (group_entry.get("episodes") or {}).items():
                key = str(ep_id)
                meta_dict = meta if isinstance(meta, dict) else {}
                existing = ep_meta_by_id.get(key)
                if existing is None:
                    ep_meta_by_id[key] = meta_dict
                else:
                    new_lvl = meta_dict.get("level")
                    old_lvl = existing.get("level")
                    if isinstance(new_lvl, int) and (
                        not isinstance(old_lvl, int) or new_lvl > old_lvl
                    ):
                        ep_meta_by_id[key] = meta_dict
        filtered = [ep for ep in ordered if ep.get("id") is not None and str(ep.get("id")) in ep_meta_by_id]
        if not filtered:
            print("  (none)")
            return
        status_for = {
            str(ep["id"]): _group_episode_status(ep_meta_by_id[str(ep["id"])])
            for ep in filtered
        }
        _format_detailed_episodes(
            filtered, status_for, media_id, group_id=group_id, links=links
        )
        return

    print("episodes:")
    if not episodes:
        print("  (none)")
        return
    counts = _episode_group_counts(info)
    now = datetime.now(timezone.utc)
    if detailed:
        status_for = {}
        for ep in ordered:
            ep_id = str(ep["id"]) if ep.get("id") is not None else ""
            count = counts.get(ep_id, 0) if ep_id else 0
            if count > 0:
                status = f"{count} {'group' if count == 1 else 'groups'}"
            elif _aired(ep, now):
                status = "no releases"
            else:
                status = "unaired"
            status_for[ep_id] = status
        _format_detailed_episodes(ordered, status_for, media_id, links=links)
        return

    by_season: dict[int, list[dict]] = {}
    for ep in ordered:
        by_season.setdefault(int(ep.get("season") or 0), []).append(ep)
    summary_rows: list[tuple[str, str, int, int, int, list[str]]] = []
    for season in sorted(by_season, key=lambda s: (s == 0, s)):
        items = by_season[season]
        nums = [int(ep.get("episode") or 0) for ep in items]
        lo, hi = min(nums), max(nums)
        span = f"E{lo:02d}" if lo == hi else f"E{lo:02d}-E{hi:02d}"
        aired_n = sum(1 for ep in items if _aired(ep, now))
        avail_n = sum(1 for ep in items if ep.get("id") is not None and counts.get(str(ep.get("id")), 0) > 0)
        ep_ids = [str(ep["id"]) for ep in items if ep.get("id") is not None and str(ep["id"])]
        summary_rows.append((f"S{season:02d}", span, aired_n, len(items), avail_n, ep_ids))
    season_w = max(3, max(len(r[0]) for r in summary_rows))
    span_w = max(9, max(len(r[1]) for r in summary_rows))
    for season_str, span, aired_n, total_n, avail_n, ep_ids in summary_rows:
        row_text = f"{season_str:<{season_w}}  {span:<{span_w}}  ({aired_n}/{total_n} aired, {avail_n} available)"
        url = _episode_search_url(media_id, ep_ids, match_any=len(ep_ids) > 1)
        print(f"  {_terminal_link(row_text, url, enabled=links)}")


def _print_media_groups(info: dict, *, links: bool = False) -> None:
    raw_groups = list(info.get("groups") or [])
    print("groups:")
    if not raw_groups:
        print("  (none)")
        return
    rows: list[tuple[int, int, str, str, str, str]] = []
    for g in raw_groups:
        name = str(g.get("name") or g.get("display_name") or "?")
        group_id = str(g.get("id") or "")
        level = g.get("max_level")
        level_num = level if isinstance(level, int) else -1
        level_str = f"L{level}" if isinstance(level, int) else "L?"
        ep_count = len(g.get("episodes") or {})
        langs_str = _format_group_langs(g.get("langs") or {})
        rows.append((level_num, ep_count, name, group_id, level_str, langs_str))
    rows.sort(key=lambda r: (-r[0], -r[1], r[2].lower()))
    width = max(len(r[2]) for r in rows)
    for _, ep_count, name, group_id, level_str, langs_str in rows:
        url = f"{GROUPS_URL}/{urllib.parse.quote(group_id)}" if group_id else ""
        pad = " " * (width - len(name))
        extra = f"  {langs_str}" if langs_str else ""
        print(f"  {_terminal_link(name, url, enabled=links)}{pad}  {level_str}  {ep_count:>3} ep{extra}")


def _print_media_details(
    info: dict,
    *,
    show_episodes: bool,
    show_groups: bool,
    detailed_episodes: bool,
    group_filter: str | None = None,
    links: bool = False,
) -> None:
    if show_episodes:
        _print_media_episodes(
            info,
            detailed=detailed_episodes,
            group_filter=group_filter,
            links=links,
        )
    if show_groups:
        _print_media_groups(info, links=links)


def command_lookup(options: argparse.Namespace, *, apikey: str = "") -> int:
    raw_group = getattr(options, "group", None)
    group_filter = raw_group.strip() if isinstance(raw_group, str) and raw_group.strip() else None
    show_episodes = getattr(options, "episodes", False)
    links = _supports_hyperlinks()
    query = options.query.strip()
    if _MEDIA_ID_RE.match(query):
        try:
            info = media_info(apikey, query.lower())
        except NekobtError:
            info = None
        if info:
            if group_filter is not None:
                if not _match_media_groups(info, group_filter):
                    target = info.get("id") or query.lower()
                    print(
                        f"no release group matched {group_filter!r} for {target}",
                        file=sys.stderr,
                    )
                    return 1
                print(_format_media_line(info.get("id"), info.get("year"), str(info.get("title") or ""), links=links))
                _print_media_details(
                    info,
                    show_episodes=True,
                    show_groups=False,
                    detailed_episodes=True,
                    group_filter=group_filter,
                    links=links,
                )
                return 0
            print(_format_media_line(info.get("id"), info.get("year"), str(info.get("title") or ""), links=links))
            _print_media_details(
                info,
                show_episodes=True,
                show_groups=not show_episodes,
                detailed_episodes=show_episodes,
                links=links,
            )
            return 0

    results = lookup_media(options.query, limit=options.limit)
    if not results:
        print(f"no media matched {options.query!r}", file=sys.stderr)
        return 1
    want_details = show_episodes or group_filter is not None
    for index, result in enumerate(results):
        if index and want_details:
            print()
        print(_format_media_line(result.get("id"), result.get("year"), str(result.get("title") or ""), links=links))
        if want_details:
            mid = str(result.get("id") or "")
            if not mid:
                continue
            try:
                info = media_info(apikey, mid)
            except NekobtError as exc:
                LOG.warning("%s: %s", mid, exc)
                continue
            if info:
                _print_media_details(
                    info,
                    show_episodes=True,
                    show_groups=False,
                    detailed_episodes=(group_filter is not None) or (show_episodes and len(results) == 1),
                    group_filter=group_filter,
                    links=links,
                )
    return 0


def command_list(config: Config, options: argparse.Namespace | None = None) -> int:
    links = _supports_hyperlinks()
    if getattr(options, "episodes", None):
        # Completion calls this with TAB: never create, migrate or lock state.
        if config.state_path.exists():
            by_lower = {show.media_id.lower(): show.media_id for show in config.shows}
            raw_id = options.episodes.strip()
            media_id = by_lower.get(raw_id.lower(), raw_id)
            try:
                with State(config.state_path, readonly=True) as state:
                    for label, _season, _episode, title, url in state.episode_details(media_id):
                        display_title = title or url or label
                        linked_title = _terminal_link(display_title, url, enabled=links)
                        print(f"{label}\t{linked_title}")
            except sqlite3.Error as exc:
                LOG.debug("cannot read %s: %s", config.state_path, exc)
        return 0
    # State titles take precedence over the decorative config title.
    titles: dict[str, str] = {}
    if config.state_path.exists():
        try:
            with State(config.state_path, readonly=True) as state:
                titles = state.media_titles()
        except sqlite3.Error as exc:
            LOG.debug("cannot read %s: %s", config.state_path, exc)
    for show in config.shows:
        display_name = titles.get(show.media_id) or show.title or show.media_id
        show_url = f"{MEDIA_URL}/{urllib.parse.quote(show.media_id)}"
        linked_name = _terminal_link(display_name, show_url, enabled=links)
        display = {"video_types": "type", "allow_batch": "batch"}
        overrides = {
            display.get(key, key): value
            for key, value in show.overrides().items()
            if value is not None
        }
        if show.begin is not None:
            overrides["begin"] = show.begin
        extra = " ".join(f"{key}={_format_value(value)}" for key, value in overrides.items())
        print(f"{show.media_id}\t{linked_name}" + (f"\t{extra}" if extra else ""))
    return 0


_FORGET_SEASON_ONLY = re.compile(r"^S(\d+)$", re.IGNORECASE)
_FORGET_RANGE = re.compile(r"^S(\d+)E(\d+)(?:-(?:S(\d+))?E?(\d+))?$", re.IGNORECASE)
_FORGET_CONT = re.compile(r"^E(\d+)(?:-E?(\d+))?$", re.IGNORECASE)


def _parse_forget_spec(spec: str) -> tuple[str, tuple[int, int] | None]:
    text = str(spec).strip()
    bad = ConfigError(
        f"episode/pack spec must look like S03E09, S04E01-E16, or S04 (got {spec!r})"
    )
    if not text:
        raise bad
    season_only = _FORGET_SEASON_ONLY.fullmatch(text)
    if season_only:
        return f"S{int(season_only.group(1)):02d}", None

    last_season: int | None = None
    pairs: list[tuple[int, int]] = []
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            raise bad
        m_range = _FORGET_RANGE.fullmatch(part)
        if m_range:
            season = int(m_range.group(1))
            start = int(m_range.group(2))
            if start <= 0:
                raise bad
            if m_range.group(4) is not None:
                if m_range.group(3) is not None and int(m_range.group(3)) != season:
                    raise bad
                end = int(m_range.group(4))
                if end < start:
                    raise bad
                pairs.extend((season, ep) for ep in range(start, end + 1))
            else:
                pairs.append((season, start))
            last_season = season
            continue
        m_cont = _FORGET_CONT.fullmatch(part)
        if m_cont and last_season is not None:
            start = int(m_cont.group(1))
            end = int(m_cont.group(2)) if m_cont.group(2) is not None else start
            if start <= 0 or end < start:
                raise bad
            pairs.extend((last_season, ep) for ep in range(start, end + 1))
            continue
        raise bad

    canonical = _format_episode_span(pairs, 0)
    unique = set(pairs)
    single_pair = next(iter(unique)) if len(unique) == 1 else None
    return canonical, single_pair


def _normalize_state_spec(spec: str | tuple[int, int]) -> str:
    if isinstance(spec, tuple):
        season, episode = spec
        return f"S{season:02d}" if episode == 0 else f"S{season:02d}E{episode:02d}"
    return _parse_forget_spec(spec)[0]


def command_forget(config: Config, options: argparse.Namespace) -> int:
    """Drop recorded state so the next poll offers the episodes again."""
    parsed_specs = [_parse_forget_spec(spec) for spec in options.episode or []]
    by_lower = {show.media_id.lower(): show.media_id for show in config.shows}
    verb = "would forget" if options.dry_run else "forgot"
    poll_note = "last-poll time would be cleared" if options.dry_run else "last-poll time cleared"
    state_ctx = (
        contextlib.nullcontext(None)
        if options.dry_run and not config.state_path.exists()
        else State(config.state_path, readonly=options.dry_run)
    )
    with state_ctx as state:
        for raw_id in options.shows:
            canonical = by_lower.get(raw_id.lower())
            media_id = canonical or raw_id
            note = "" if canonical is not None else " (not in the config)"
            if parsed_specs:
                for spec, single_pair in parsed_specs:
                    if options.dry_run:
                        removed = state.count(media_id, spec) if state is not None else 0
                    else:
                        assert state is not None
                        removed = state.forget(media_id, spec)
                        if removed:
                            state.reset_poll(media_id)
                    label = f"{media_id} {spec}"
                    if removed:
                        print(f"{verb} {label}{note}")
                    else:
                        packs = (
                            state.covering_packs(media_id, single_pair[0], single_pair[1])
                            if single_pair is not None and state is not None
                            else []
                        )
                        if packs:
                            print(f"{label}: no recorded grab{note} (covered by pack {', '.join(packs)})")
                        else:
                            print(f"{label}: no recorded grab{note}")
                continue
            if options.dry_run:
                removed = state.count(media_id) if state is not None else 0
            else:
                assert state is not None
                removed = state.forget(media_id)
                state.reset_poll(media_id)
            if removed:
                print(f"{verb} {media_id}{note}: {removed} episode(s); {poll_note}")
            else:
                print(f"{verb} {media_id}{note}: nothing recorded; {poll_note}")
    if options.dry_run:
        print("dry-run: state was not changed; the torrents themselves are untouched")
    else:
        print("the torrents themselves are untouched; the next poll re-offers them")
    return 0


def _load_raw_config(path: Path, *, create: bool = False) -> tuple[dict, Path]:
    path = Path(path).expanduser()
    if not path.exists():
        if not create:
            raise _missing_config_error(path)
        raw: dict = {}
    else:
        try:
            with path.open("rb") as handle:
                raw = tomllib.load(handle)
        except OSError as exc:
            raise ConfigError(f"cannot read {path}: {exc}") from None
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path}: {exc}") from None
    _, _, _, _, _, _, state_path, _ = _parse_config_dict(raw, path, allow_empty_shows=True)
    return raw, state_path


def _split_csv_args(values: list[str]) -> list[str]:
    parts = [part.strip() for item in values for part in item.split(",")]
    if not any(parts):
        return []
    return [part for part in parts if part]


def _unset_keys(values: list[str] | None) -> set[str]:
    if values is None:
        return set()
    parts = _split_csv_args(values)
    if not parts:
        raise ConfigError(
            f"`--unset` requires at least one key (valid: {', '.join(sorted(_SHOW_EDITABLE_KEYS))})"
        )
    keys = {part.lower().replace("-", "_") for part in parts}
    unknown = sorted(keys - _SHOW_EDITABLE_KEYS)
    if unknown:
        raise ConfigError(
            f"unknown --unset key(s): {', '.join(unknown)}"
            f" (valid: {', '.join(sorted(_SHOW_EDITABLE_KEYS))})"
        )
    return keys


def _prepare_show_options(
    path: Path,
    options: argparse.Namespace,
    *,
    allow_unset: bool,
) -> tuple[dict[str, object], set[str], bool]:
    fetch_title = bool(getattr(options, "fetch_title", False))
    if options.title is not None and fetch_title:
        raise ConfigError("cannot use both --title and --fetch-title")

    unset = _unset_keys(getattr(options, "unset", None)) if allow_unset else set()
    clear_title = False
    pending_sets: dict[str, object] = {}

    if options.title is not None:
        cleaned = options.title.strip()
        if cleaned:
            pending_sets["title"] = cleaned
        elif allow_unset:
            unset.add("title")
        else:
            clear_title = True

    if options.begin is not None:
        text = options.begin.strip()
        pending_sets["begin"] = int(text) if re.fullmatch(r"\d{1,4}", text) else text
    if options.levels is not None:
        raw_levels = _split_csv_args(options.levels)
        try:
            pending_sets["levels"] = [int(item) for item in raw_levels]
        except ValueError:
            raise ConfigError(f"`--levels` entries must be integers (got {raw_levels!r})") from None
    for opt_name, key_name in (
        ("codec", "codec"),
        ("video_type", "type"),
        ("resolutions", "resolutions"),
        ("groups", "groups"),
        ("audio", "audio"),
        ("subs", "subs"),
    ):
        val = getattr(options, opt_name, None)
        if val is not None:
            pending_sets[key_name] = _split_csv_args(val)
    if options.subdir is not None:
        lowered = options.subdir.strip().lower()
        if lowered == "true":
            pending_sets["subdir"] = True
        elif lowered == "false":
            pending_sets["subdir"] = False
        else:
            pending_sets["subdir"] = options.subdir.strip()
    for key in ("batch", "private_magnet", "hardsub", "mtl", "otl"):
        val = getattr(options, key, None)
        if val is not None:
            pending_sets[key] = val

    planned = set(pending_sets) | ({"title"} if fetch_title else set())
    conflict = unset & planned
    if conflict:
        raise ConfigError(f"cannot both set and --unset {', '.join(sorted(conflict))}")

    where = "CLI options"
    if "begin" in pending_sets:
        _begin_value(path, where, pending_sets["begin"])
    if "levels" in pending_sets:
        _level_list(path, where, pending_sets["levels"])
    if "codec" in pending_sets:
        _codec_list(path, where, pending_sets["codec"])
    if "type" in pending_sets:
        _video_type_list(path, where, pending_sets["type"])
    if "resolutions" in pending_sets:
        _resolution_list(path, where, pending_sets["resolutions"])
    if "groups" in pending_sets:
        _group_list(path, where, pending_sets["groups"])
    if "audio" in pending_sets:
        _language_list(path, where, pending_sets["audio"], "audio")
    if "subs" in pending_sets:
        _language_list(path, where, pending_sets["subs"], "subs")
    if "subdir" in pending_sets:
        _subdir_value(path, where, pending_sets["subdir"])

    return pending_sets, unset, clear_title


def _apply_show_options(
    entry: dict,
    options: argparse.Namespace,
    raw: dict,
    *,
    allow_unset: bool,
    fetched_title: str | None = None,
    prepared: tuple[dict[str, object], set[str], bool] | None = None,
    path: Path = CONFIG_PATH,
) -> bool:
    base_sets, base_unset, clear_title = (
        prepared
        if prepared is not None
        else _prepare_show_options(path, options, allow_unset=allow_unset)
    )
    pending_sets = dict(base_sets)
    unset = set(base_unset)
    changed = False

    fetch_title = bool(getattr(options, "fetch_title", False))
    if clear_title:
        changed = entry.pop("title", None) is not None or changed
    elif fetch_title:
        if fetched_title is not None:
            cleaned_fetched = fetched_title.strip() if isinstance(fetched_title, str) else ""
            if not cleaned_fetched:
                raise ConfigError(f"no title found for {entry['media_id']}")
            pending_sets["title"] = cleaned_fetched
        else:
            raw_key = raw.get("apikey", "")
            apikey = "" if (not isinstance(raw_key, str) or raw_key in _SECRET_STUBS) else raw_key
            fetched = media_title(apikey, entry["media_id"])
            if not fetched:
                raise ConfigError(f"no title found for {entry['media_id']}")
            pending_sets["title"] = fetched

    for key in unset:
        if key in entry:
            entry.pop(key)
            changed = True
    for key, value in pending_sets.items():
        if entry.get(key) != value or type(entry.get(key)) is not type(value):
            changed = True
        entry[key] = value
    return changed


def command_add(config: Config | None, options: argparse.Namespace) -> int:
    path = Path(options.config).expanduser()
    media_id = options.media_id.strip()
    if not media_id or re.search(r"\s", media_id):
        raise ConfigError(f"{path}: `media_id` must be a non-empty id without whitespace")
    if _MEDIA_ID_RE.match(media_id):
        media_id = media_id.lower()
    else:
        LOG.warning("%r does not look like a nekoBT media id (expected e.g. s1539 or m42)", media_id)
    raw, _ = _load_raw_config(path, create=True)
    shows = list(raw.get("show", []))
    if any(isinstance(entry, dict) and str(entry.get("media_id", "")).lower() == media_id.lower() for entry in shows):
        raise ConfigError(f"{path}: {media_id} is already configured (use `edit` to modify it)")
    prepared = _prepare_show_options(path, options, allow_unset=False)
    entry: dict = {"media_id": media_id}
    _apply_show_options(entry, options, raw, allow_unset=False, prepared=prepared, path=path)
    if options.title is None:
        raw_key = raw.get("apikey", "")
        apikey = "" if (not isinstance(raw_key, str) or raw_key in _SECRET_STUBS) else raw_key
        try:
            fetched = media_title(apikey, media_id)
        except NekobtError as exc:
            LOG.warning("%s: could not fetch title (%s); adding without title", media_id, exc)
        else:
            if fetched:
                entry["title"] = fetched
            else:
                LOG.warning("%s: no title found; adding without title", media_id)
    shows.append(entry)
    raw["show"] = shows
    _parse_config_dict(raw, path, allow_empty_shows=True)
    if not options.dry_run:
        try:
            _atomic_write_text(path, _dump_config_toml(raw))
        except OSError as exc:
            LOG.error("cannot write %s: %s", path, exc)
            return 2
    verb = "would add" if options.dry_run else "added"
    label = f"{media_id} ({entry['title']})" if "title" in entry else media_id
    print(f"{verb} {label}")
    return 0


def command_remove(config: Config | None, options: argparse.Namespace) -> int:
    path = Path(options.config).expanduser()
    raw, state_path = _load_raw_config(path, create=False)
    shows = list(raw.get("show", []))
    by_lower = {
        str(entry.get("media_id", "")).lower(): entry
        for entry in shows
        if isinstance(entry, dict) and entry.get("media_id")
    }
    targets: list[str] = []
    seen_lower: set[str] = set()
    for raw_id in options.shows:
        key = raw_id.strip().lower()
        if key not in by_lower:
            raise ConfigError(f"{path}: show {raw_id!r} is not configured")
        if key not in seen_lower:
            seen_lower.add(key)
            targets.append(by_lower[key]["media_id"])

    remaining = [entry for entry in shows if str(entry.get("media_id", "")).lower() not in seen_lower]
    if remaining:
        raw["show"] = remaining
    else:
        raw.pop("show", None)
    _parse_config_dict(raw, path, allow_empty_shows=True)

    if not options.dry_run:
        try:
            _atomic_write_text(path, _dump_config_toml(raw))
        except OSError as exc:
            LOG.error("cannot write %s: %s", path, exc)
            return 2
        if options.forget and state_path.exists():
            with State(state_path) as state:
                for media_id in targets:
                    state.forget(media_id)
                    state.reset_poll(media_id)

    verb = "would remove" if options.dry_run else "removed"
    suffix = " (would forget recorded state)" if (options.forget and options.dry_run) else (
        " (and forgot recorded state)" if options.forget else ""
    )
    for media_id in targets:
        print(f"{verb} {media_id}{suffix}")
    return 0


def command_edit(config: Config | None, options: argparse.Namespace) -> int:
    path = Path(options.config).expanduser()
    all_shows = bool(getattr(options, "all_shows", False))
    show_ids = list(getattr(options, "shows", None) or [])
    if all_shows and show_ids:
        raise ConfigError("cannot combine --all with specific show ids")
    if not all_shows and not show_ids:
        raise ConfigError("specify one or more show ids or --all")

    had_mutation = any(
        getattr(options, attr, None) is not None
        for attr in (
            "title",
            "begin",
            "levels",
            "codec",
            "video_type",
            "resolutions",
            "groups",
            "audio",
            "subs",
            "subdir",
            "batch",
            "private_magnet",
            "hardsub",
            "mtl",
            "otl",
            "unset",
        )
    ) or bool(options.fetch_title)
    if not had_mutation:
        raise ConfigError("nothing to change: specify at least one option or --unset")
    if options.title is not None and options.fetch_title:
        raise ConfigError("cannot use both --title and --fetch-title")

    raw, _ = _load_raw_config(path, create=False)
    shows = list(raw.get("show", []))
    if all_shows:
        if not shows:
            raise ConfigError(f"{path}: no [[show]] entries")
        indices = list(range(len(shows)))
    else:
        by_lower = {
            str(entry.get("media_id", "")).lower(): i
            for i, entry in enumerate(shows)
            if isinstance(entry, dict) and entry.get("media_id")
        }
        indices: list[int] = []
        seen_lower: set[str] = set()
        for raw_id in show_ids:
            key = raw_id.strip().lower()
            if key not in by_lower:
                raise ConfigError(f"{path}: show {raw_id!r} is not configured")
            if key not in seen_lower:
                seen_lower.add(key)
                indices.append(by_lower[key])

    if len(indices) > 1 and options.title is not None and options.title.strip():
        raise ConfigError("cannot set a single --title across multiple shows; use --fetch-title")

    prepared = _prepare_show_options(path, options, allow_unset=True)

    raw_key = raw.get("apikey", "")
    apikey = "" if (not isinstance(raw_key, str) or raw_key in _SECRET_STUBS) else raw_key
    any_changed = False
    failed = 0
    messages: list[str] = []
    verb = "would update" if options.dry_run else "updated"

    for index in indices:
        entry = dict(shows[index])
        fetched_title: str | None = None
        if options.fetch_title and len(indices) > 1:
            try:
                fetched_title = media_title(apikey, entry["media_id"])
            except NekobtError as exc:
                failed += 1
                LOG.warning("%s: %s", entry["media_id"], exc)
                continue
            if not fetched_title:
                failed += 1
                LOG.warning("%s: no title found", entry["media_id"])
                continue
        changed = _apply_show_options(
            entry,
            options,
            raw,
            allow_unset=True,
            fetched_title=fetched_title,
            prepared=prepared,
            path=path,
        )
        shows[index] = entry
        if changed:
            any_changed = True
            label = f"{entry['media_id']} ({entry['title']})" if "title" in entry else entry["media_id"]
            messages.append(f"{verb} {label}")
        else:
            messages.append(f"{entry['media_id']}: no changes")

    raw["show"] = shows
    _parse_config_dict(raw, path, allow_empty_shows=True)

    if any_changed and not options.dry_run:
        try:
            _atomic_write_text(path, _dump_config_toml(raw))
        except OSError as exc:
            LOG.error("cannot write %s: %s", path, exc)
            return 2

    for line in messages:
        print(line)
    return 1 if failed else 0


def command_verify(config: Config, config_path: Path | None = None) -> int:
    failures = 0
    if config_path is not None:
        print(f"config: {Path(config_path).expanduser()}")
    if not config.apikey:
        print("api key: none — anonymous access, rate limited per address")
    elif api_key_valid(config.apikey):
        print(f"api key: accepted ({config.apikey_source})")
    else:
        print(
            f"api key: rejected ({config.apikey_source}) — runs continue"
            " anonymously, with lower rate limits and public magnets only",
            file=sys.stderr,
        )
        failures += 1
    if config.shows:
        probe_id = config.shows[0].media_id
        try:
            fetch_releases(
                config.apikey,
                probe_id,
                limit=1,
                max_pages=1,
                private_magnet=config.defaults.private_magnet,
            )
        except NekobtError as exc:
            print(f"nekoBT: {exc}", file=sys.stderr)
            failures += 1
        else:
            print(f"nekoBT: reachable (checked {probe_id})")
    else:
        try:
            lookup_media("a", limit=1)
        except NekobtError as exc:
            print(f"nekoBT: {exc}", file=sys.stderr)
            failures += 1
        else:
            print("nekoBT: reachable")
    try:
        version = make_client(config.client).version()
    except ClientError as exc:
        print(f"{config.client.type}: {exc}", file=sys.stderr)
        failures += 1
    else:
        print(f"{config.client.type}: OK (version {version})")
    print(f"shows: {len(config.shows)}")
    return 1 if failures else 0


_SHOW_OPTION_FLAGS = [
    "--title",
    "--begin",
    "--levels",
    "--codec",
    "--type",
    "--resolutions",
    "--groups",
    "--audio",
    "--subs",
    "--hardsub",
    "--no-hardsub",
    "--mtl",
    "--no-mtl",
    "--otl",
    "--no-otl",
    "--batch",
    "--no-batch",
    "--private-magnet",
    "--no-private-magnet",
    "--subdir",
    "--dry-run",
]

_COMPLETIONS = {
    "global": ["--config", "--version", "-v", "--verbose", "--log-file", "--log-backups"],
    "commands": {
        "run": ["--dry-run", "--show"],
        "lookup": ["--limit", "--group", "--episodes"],
        "list": ["--episodes"],
        "add": [*_SHOW_OPTION_FLAGS],
        "remove": ["--forget", "--dry-run"],
        "edit": [*_SHOW_OPTION_FLAGS, "--all", "--fetch-title", "--unset"],
        "forget": ["--episode", "--dry-run"],
        "daemon": ["--interval", "--dry-run"],
        "verify": [],
        "completion": [],
    },
}


_COMPLETION_NAMES = " ".join(_COMPLETIONS["commands"])
_COMPLETION_GLOBALS = " ".join(_COMPLETIONS["global"])
_COMPLETION_SHOW_KEYS = sorted(_SHOW_EDITABLE_KEYS)
_COMPLETION_LANGUAGES = sorted(_LANGUAGES)
_COMPLETION_RESOLUTIONS = ("2160p", "1440p", "1080p", "720p", "576p", "480p")
_COMPLETION_LEVELS = ("0", "1", "2", "3")
_COMPLETION_CODECS = ("h264", "h265", "av1", "vp9", "mpeg2", "xvid", "wmv", "vc1")
_COMPLETION_VIDEO_TYPES = (
    "bd_disc",
    "bd_mini",
    "bd_encode",
    "bd_remux",
    "web_dl",
    "web_encode",
    "web_mini",
    "tv_encode",
    "tv_raw",
    "dvd_disc",
    "dvd_encode",
    "dvd_raw",
    "hybrid",
    "laserdisc",
    "vhs",
    "other",
)
_COMPLETION_BASH_CASES = "\n".join(
    f'        {name}) opts="{" ".join(options)}" ;;' if options else f'        {name}) opts="" ;;'
    for name, options in _COMPLETIONS["commands"].items()
)
_COMPLETION_ZSH_CASES = "\n".join(
    f"        {name}) opts=({' '.join(options)});;" if options else f"        {name}) opts=();;"
    for name, options in _COMPLETIONS["commands"].items()
)
_COMPLETION_PWSH_CASES = "\n".join(
    f"        '{name}' {{ $opts = @({', '.join(repr(o) for o in options)}) }}"
    for name, options in _COMPLETIONS["commands"].items()
)


def _bash_completion() -> str:
    template = r"""# bash completion for nekopull
# nekopull completion bash > ~/.local/share/bash-completion/completions/nekopull

_nekopull_config() {
    local i word
    for ((i = 1; i < COMP_CWORD; i++)); do
        word="${COMP_WORDS[i]}"
        case "$word" in
            --config)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then
                    printf '%s\n' "${COMP_WORDS[i+2]}"
                else
                    printf '%s\n' "${COMP_WORDS[i+1]}"
                fi
                return ;;
            --config=*) printf '%s\n' "${word#--config=}"; return ;;
        esac
    done
}

_nekopull_list() {
    local config
    config="$(_nekopull_config)"
    if [[ -n "$config" ]]; then
        nekopull --config "$config" list "$@" 2>/dev/null
    else
        nekopull list "$@" 2>/dev/null
    fi
}

_nekopull_ids() {
    _nekopull_list | cut -f1
}

_nekopull_episodes() {
    local show
    show="$(_nekopull_show_arg)"
    [[ -n "$show" ]] || return 0
    _nekopull_list --episodes "$show" | cut -f1
}

_nekopull_show_arg() {
    local i=1 word
    while (( i < COMP_CWORD )); do
        [[ "${COMP_WORDS[i]}" == "forget" ]] && break
        (( i++ ))
    done
    (( i++ ))
    while (( i < COMP_CWORD )); do
        word="${COMP_WORDS[i]}"
        case "$word" in
            --episode|--show|--episodes|--config|--log-file|--log-backups)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi ;;
            -*) (( i++ )) ;;
            *) printf '%s\n' "$word"; return ;;
        esac
    done
}

_nekopull_offer() {
    local cur="$1" candidate
    shift
    COMPREPLY=()
    for candidate in "$@"; do
        [[ $candidate == "$cur"* ]] && COMPREPLY+=("$candidate")
    done
}

_nekopull_offer_eq() {
    local eq_prefix="$1" cur="$2" candidate
    shift 2
    COMPREPLY=()
    for candidate in "$@"; do
        [[ $candidate == "$cur"* ]] && COMPREPLY+=("${eq_prefix}${candidate}")
    done
}

_nekopull_offer_csv() {
    local eq_prefix="$1" cur="$2" prefix="" needle="$2" candidate
    shift 2
    if [[ "$cur" == *,* ]]; then
        prefix="${cur%,*},"
        needle="${cur##*,}"
    fi
    COMPREPLY=()
    for candidate in "$@"; do
        if [[ ",$prefix" != *",$candidate,"* && "$candidate" == "$needle"* ]]; then
            COMPREPLY+=("${eq_prefix}${prefix}${candidate}")
        fi
    done
}

_nekopull_lines() {
    local cur="$1" line
    shift
    COMPREPLY=()
    while IFS= read -r line; do
        [[ -n "$line" && $line == "$cur"* ]] && COMPREPLY+=("$line")
    done < <("$@")
}

_nekopull_lines_eq() {
    local eq_prefix="$1" cur="$2" line
    shift 2
    COMPREPLY=()
    while IFS= read -r line; do
        [[ -n "$line" && $line == "$cur"* ]] && COMPREPLY+=("${eq_prefix}${line}")
    done < <("$@")
}

_nekopull_files() {
    local cur="$1" eq_prefix="${2:-}" file
    COMPREPLY=()
    if [[ -z "$eq_prefix" ]]; then
        compopt -o filenames 2>/dev/null || true
    fi
    while IFS= read -r file; do
        COMPREPLY+=("${eq_prefix}${file}")
    done < <(compgen -f -- "$cur")
}

_nekopull() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local prev=""
    (( COMP_CWORD > 0 )) && prev="${COMP_WORDS[COMP_CWORD-1]}"
    local opt="" eq_prefix="" val="$cur" has_eq=0 cmd="" opts="" word i j has_all=0
    i=1
    while (( i < COMP_CWORD )); do
        word="${COMP_WORDS[i]}"
        case "$word" in
            --config|--log-file|--log-backups)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi ;;
            run|lookup|list|add|remove|edit|forget|daemon|verify|completion)
                cmd="$word"
                for (( j = i + 1; j < COMP_CWORD; j++ )); do
                    [[ "${COMP_WORDS[j]}" == "--all" ]] && has_all=1
                done
                break ;;
            *) (( i++ )) ;;
        esac
    done
    if [[ "$cur" == "=" && COMP_CWORD -ge 2 ]]; then
        opt="$prev"
        val=""
        has_eq=1
    elif [[ "$prev" == "=" && COMP_CWORD -ge 2 ]]; then
        opt="${COMP_WORDS[COMP_CWORD-2]}"
        has_eq=1
    elif [[ "$cur" == --*=* ]]; then
        opt="${cur%%=*}"
        eq_prefix="${opt}="
        val="${cur#*=}"
        has_eq=1
    else
        opt="$prev"
    fi
    case "$opt" in
        --config|--log-file) _nekopull_files "$val" "$eq_prefix"; return 0 ;;
        --log-backups) return 0 ;;
        --show) [[ "$cmd" == "run" ]] && { _nekopull_lines_eq "$eq_prefix" "$val" _nekopull_ids; return 0; } ;;
        --episodes) [[ "$cmd" == "list" ]] && { _nekopull_lines_eq "$eq_prefix" "$val" _nekopull_ids; return 0; } ;;
        --episode) [[ "$cmd" == "forget" ]] && { _nekopull_lines_eq "$eq_prefix" "$val" _nekopull_episodes; return 0; } ;;
        --interval) [[ "$cmd" == "daemon" ]] && { _nekopull_offer_eq "$eq_prefix" "$val" 30m 1h 6h 1d; return 0; } ;;
        --unset) [[ "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @SHOW_KEYS@; return 0; } ;;
        --codec) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @CODECS@; return 0; } ;;
        --type) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @VIDEO_TYPES@; return 0; } ;;
        --resolutions) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @RESOLUTIONS@; return 0; } ;;
        --levels) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @LEVELS@; return 0; } ;;
        --audio|--subs) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_csv "$eq_prefix" "$val" @LANGUAGES@; return 0; } ;;
        --subdir) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && { _nekopull_offer_eq "$eq_prefix" "$val" true false; return 0; } ;;
        --title|--begin|--groups) [[ "$cmd" == "add" || "$cmd" == "edit" ]] && return 0 ;;
        --limit|--group) [[ "$cmd" == "lookup" ]] && return 0 ;;
    esac
    (( has_eq )) && return 0
    if [[ -z "$cmd" ]]; then
        if [[ "$cur" == -* ]]; then
            _nekopull_offer "$cur" @GLOBALS@
        else
            _nekopull_offer "$cur" @NAMES@
        fi
        return 0
    fi
    if [[ "$cur" == -* ]]; then
        case "$cmd" in
@BASH_CASES@
        esac
        _nekopull_offer "$cur" $opts
        return 0
    fi
    case "$cmd" in
        forget|remove)
            _nekopull_lines "$cur" _nekopull_ids ;;
        edit)
            (( has_all )) || _nekopull_lines "$cur" _nekopull_ids ;;
        completion)
            if [[ "$prev" != "bash" && "$prev" != "zsh" && "$prev" != "powershell" ]]; then
                _nekopull_offer "$cur" bash zsh powershell
            fi ;;
    esac
    return 0
}

complete -F _nekopull nekopull
"""
    return (
        template.replace("@NAMES@", _COMPLETION_NAMES)
        .replace("@GLOBALS@", _COMPLETION_GLOBALS)
        .replace("@SHOW_KEYS@", " ".join(_COMPLETION_SHOW_KEYS))
        .replace("@CODECS@", " ".join(_COMPLETION_CODECS))
        .replace("@VIDEO_TYPES@", " ".join(_COMPLETION_VIDEO_TYPES))
        .replace("@RESOLUTIONS@", " ".join(_COMPLETION_RESOLUTIONS))
        .replace("@LEVELS@", " ".join(_COMPLETION_LEVELS))
        .replace("@LANGUAGES@", " ".join(_COMPLETION_LANGUAGES))
        .replace("@BASH_CASES@", _COMPLETION_BASH_CASES)
    )


def _zsh_completion() -> str:
    template = r"""#compdef nekopull
# nekopull completion zsh > ~/.zfunc/_nekopull

_nekopull_config() {
    local i word
    for (( i = 2; i < CURRENT; i++ )); do
        word=$words[i]
        case $word in
            --config) print -r -- $words[i+1]; return ;;
            --config=*) print -r -- ${word#--config=}; return ;;
        esac
    done
}

_nekopull_list() {
    local config
    config="$(_nekopull_config)"
    if [[ -n $config ]]; then
        nekopull --config $config list "$@" 2>/dev/null
    else
        nekopull list "$@" 2>/dev/null
    fi
}

_nekopull_ids() { _nekopull_list | cut -f1 }

_nekopull_episodes() {
    local show
    show="$(_nekopull_show_arg)"
    [[ -n $show ]] || return 0
    _nekopull_list --episodes $show | cut -f1
}

_nekopull_show_arg() {
    local -a argv
    argv=(${words[2,CURRENT-1]})
    local i=1 word
    while (( i <= $#argv )); do
        [[ $argv[i] == forget ]] && break
        (( i++ ))
    done
    (( i++ ))
    while (( i <= $#argv )); do
        word=$argv[i]
        case $word in
            --episode|--show|--episodes|--config|--log-file|--log-backups) (( i += 2 )) ;;
            -*) (( i++ )) ;;
            *) print -r -- $word; return ;;
        esac
    done
}

_nekopull_shows() {
    local cur=${words[CURRENT]}
    local -a ids shows cand
    local -A titles
    local id title
    while IFS=$'\t' read -r id title _; do
        if [[ -n $id ]]; then
            ids+=("$id")
            titles[$id]=$title
        fi
    done < <(_nekopull_list)
    (( $#ids )) || return 1
    if [[ $cur == --show=* || $cur == --episodes=* ]]; then
        local prefix=${cur%%=*}
        for id in $ids; do
            cand+=("$prefix=$id")
        done
        compadd -a cand
        return 0
    fi
    for id in $ids; do
        title=${titles[$id]:-}
        if [[ -z $title || $title == $id ]]; then
            shows+=("$id")
        else
            title=${title//\\/\\\\}
            title=${title//:/\\:}
            shows+=("$id:$title")
        fi
    done
    _describe 'show' shows
}

_nekopull() {
    local cur=${words[CURRENT]} prev=${words[CURRENT-1]} cmd="" word i j has_all=0
    local -a opts ids
    if [[ $prev == --config || $prev == --log-file ]]; then
        _files
        return
    fi
    if [[ $cur == --config=* || $cur == --log-file=* ]]; then
        compset -P '*='
        _files
        return
    fi
    if [[ $prev == --show || $cur == --show=* ]]; then
        _nekopull_shows
        return
    fi
    if [[ $prev == --episode || $cur == --episode=* ]]; then
        ids=(${(f)"$(_nekopull_episodes)"})
        if (( $#ids )); then
            if [[ $cur == --episode=* ]]; then
                local -a cand
                local ep
                for ep in $ids; do
                    cand+=("--episode=$ep")
                done
                compadd -a cand
            else
                compadd -a ids
            fi
        else
            _message 'episode or pack spec, e.g. S03E09 or S04E01-E16'
        fi
        return
    fi
    if [[ $prev == --interval ]]; then
        compadd -- 30m 1h 6h 1d
        return
    fi
    if [[ $cur == --interval=* ]]; then
        compset -P '*='
        compadd -- 30m 1h 6h 1d
        return
    fi
    if [[ $prev == --limit || $prev == --group || $prev == --log-backups || $cur == --limit=* || $cur == --group=* || $cur == --log-backups=* ]]; then
        return
    fi
    if [[ $prev == --title || $prev == --begin || $prev == --groups || $cur == --title=* || $cur == --begin=* || $cur == --groups=* ]]; then
        return
    fi
    i=2
    while (( i < CURRENT )); do
        word=$words[i]
        case $word in
            --config|--log-file|--log-backups) (( i += 2 )) ;;
            run|lookup|list|add|remove|edit|forget|daemon|verify|completion)
                cmd=$word
                for (( j = i + 1; j < CURRENT; j++ )); do
                    [[ $words[j] == --all ]] && has_all=1
                done
                break ;;
            *) (( i++ )) ;;
        esac
    done
    if [[ -z $cmd ]]; then
        if [[ $cur == -* ]]; then
            compadd -- @GLOBALS@
        else
            compadd -- @NAMES@
        fi
        return
    fi
    if [[ $cmd == list && ($prev == --episodes || $cur == --episodes=*) ]]; then
        _nekopull_shows
        return
    fi
    if [[ $cmd == edit && $prev == --unset ]]; then
        compset -P '*,'
        compadd -- @SHOW_KEYS@
        return
    fi
    if [[ $cmd == edit && $cur == --unset=* ]]; then
        compset -P '*='
        compset -P '*,'
        compadd -- @SHOW_KEYS@
        return
    fi
    if [[ $cmd == add || $cmd == edit ]]; then
        case $prev in
            --codec) compset -P '*,'; compadd -- @CODECS@; return ;;
            --type) compset -P '*,'; compadd -- @VIDEO_TYPES@; return ;;
            --resolutions) compset -P '*,'; compadd -- @RESOLUTIONS@; return ;;
            --levels) compset -P '*,'; compadd -- @LEVELS@; return ;;
            --audio|--subs) compset -P '*,'; compadd -- @LANGUAGES@; return ;;
            --subdir) compadd -- true false; return ;;
        esac
        case $cur in
            --codec=*) compset -P '*='; compset -P '*,'; compadd -- @CODECS@; return ;;
            --type=*) compset -P '*='; compset -P '*,'; compadd -- @VIDEO_TYPES@; return ;;
            --resolutions=*) compset -P '*='; compset -P '*,'; compadd -- @RESOLUTIONS@; return ;;
            --levels=*) compset -P '*='; compset -P '*,'; compadd -- @LEVELS@; return ;;
            --audio=*|--subs=*) compset -P '*='; compset -P '*,'; compadd -- @LANGUAGES@; return ;;
            --subdir=*) compset -P '*='; compadd -- true false; return ;;
        esac
    fi
    if [[ $cur == -* ]]; then
        case $cmd in
@ZSH_CASES@
        esac
        compadd -- $opts
        return
    fi
    case $cmd in
        forget|remove)
            _nekopull_shows ;;
        edit)
            (( has_all )) || _nekopull_shows ;;
        completion)
            [[ $prev == bash || $prev == zsh || $prev == powershell ]] || compadd -- bash zsh powershell ;;
    esac
}

_nekopull "$@"
"""
    return (
        template.replace("@NAMES@", _COMPLETION_NAMES)
        .replace("@GLOBALS@", _COMPLETION_GLOBALS)
        .replace("@SHOW_KEYS@", " ".join(_COMPLETION_SHOW_KEYS))
        .replace("@CODECS@", " ".join(_COMPLETION_CODECS))
        .replace("@VIDEO_TYPES@", " ".join(_COMPLETION_VIDEO_TYPES))
        .replace("@RESOLUTIONS@", " ".join(_COMPLETION_RESOLUTIONS))
        .replace("@LEVELS@", " ".join(_COMPLETION_LEVELS))
        .replace("@LANGUAGES@", " ".join(_COMPLETION_LANGUAGES))
        .replace("@ZSH_CASES@", _COMPLETION_ZSH_CASES)
    )


def _powershell_completion() -> str:
    pwsh_names = ", ".join(repr(name) for name in _COMPLETIONS["commands"])
    pwsh_globals = ", ".join(repr(flag) for flag in _COMPLETIONS["global"])
    pwsh_show_keys = ", ".join(repr(k) for k in _COMPLETION_SHOW_KEYS)
    pwsh_codecs = ", ".join(repr(c) for c in _COMPLETION_CODECS)
    pwsh_video_types = ", ".join(repr(t) for t in _COMPLETION_VIDEO_TYPES)
    pwsh_resolutions = ", ".join(repr(r) for r in _COMPLETION_RESOLUTIONS)
    pwsh_levels = ", ".join(repr(lv) for lv in _COMPLETION_LEVELS)
    pwsh_languages = ", ".join(repr(lang) for lang in _COMPLETION_LANGUAGES)
    template = r"""# PowerShell completion for nekopull
# nekopull completion powershell | Out-String | Invoke-Expression

Register-ArgumentCompleter -Native -CommandName @('nekopull', 'nekopull.exe') -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)

    $tokens = @()
    $csvText = $null
    $elements = $commandAst.CommandElements
    for ($i = 1; $i -lt $elements.Count; $i++) {
        $el = $elements[$i]
        $rawText = $el.Extent.Text
        if ($el.Extent.StartOffset -le $cursorPosition -and $el.Extent.EndOffset -ge $cursorPosition -and $rawText -like '*,*' -and $rawText -notmatch '^[''"]') {
            $csvText = $rawText.Substring(0, $cursorPosition - $el.Extent.StartOffset)
            continue
        }
        if ($el.Extent.EndOffset -lt $cursorPosition -or ($el.Extent.EndOffset -eq $cursorPosition -and -not $wordToComplete)) {
            if ($el -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
                $tokens += $el.Value
            } else {
                $tokens += $rawText
            }
        }
    }
    $prev = if ($tokens.Count -gt 0) { $tokens[$tokens.Count - 1] } else { '' }

    function Get-NekopullConfig {
        for ($i = 0; $i -lt $tokens.Count; $i++) {
            $t = $tokens[$i]
            if ($t -eq '--config' -and ($i + 1) -lt $tokens.Count) {
                return $tokens[$i + 1]
            }
            if ($t -like '--config=*') {
                return $t.Substring(9)
            }
        }
        return $null
    }

    function Invoke-NekopullList([string[]]$ExtraArgs) {
        $cfg = Get-NekopullConfig
        if ($cfg) {
            return (& nekopull --config $cfg list @ExtraArgs 2>$null)
        }
        return (& nekopull list @ExtraArgs 2>$null)
    }

    function Get-NekopullShowArg {
        $i = 0
        while ($i -lt $tokens.Count -and $tokens[$i] -ne 'forget') { $i++ }
        $i++
        while ($i -lt $tokens.Count) {
            $w = $tokens[$i]
            if ($w -in @('--episode', '--show', '--episodes', '--config', '--log-file', '--log-backups')) {
                $i += 2
                continue
            }
            if ($w -like '-*') {
                $i++
                continue
            }
            return $w
        }
        return $null
    }

    function Complete-NekopullFiles([string]$Prefix, [string]$EqPrefix) {
        foreach ($res in [System.Management.Automation.CompletionCompleters]::CompleteFilename($Prefix)) {
            if ($EqPrefix) {
                [System.Management.Automation.CompletionResult]::new(
                    "$EqPrefix$($res.CompletionText)",
                    $res.ListItemText,
                    'ParameterValue',
                    $res.ToolTip
                )
            } else {
                $res
            }
        }
    }

    function Complete-NekopullShows([string]$EqPrefix) {
        foreach ($line in (Invoke-NekopullList @())) {
            if (-not $line) { continue }
            $parts = $line -split "`t", 3
            $id = $parts[0]
            if (-not $id) { continue }
            $title = if ($parts.Count -gt 1) { $parts[1] } else { $id }
            $text = "$EqPrefix$id"
            if ($text -notlike "$wordToComplete*") { continue }
            $label = if ($title -and $title -ne $id) { "$id -- $title" } else { $id }
            $tip = if ($title) { $title } else { $id }
            [System.Management.Automation.CompletionResult]::new($text, $label, 'ParameterValue', $tip)
        }
    }

    function Complete-NekopullEpisodes([string]$EqPrefix) {
        $show = Get-NekopullShowArg
        if (-not $show) { return }
        foreach ($line in (Invoke-NekopullList @('--episodes', $show))) {
            if (-not $line) { continue }
            $parts = $line -split "`t", 2
            $ep = $parts[0]
            if (-not $ep) { continue }
            $title = if ($parts.Count -gt 1 -and $parts[1]) { $parts[1] } else { $ep }
            $text = "$EqPrefix$ep"
            if ($text -like "$wordToComplete*") {
                [System.Management.Automation.CompletionResult]::new($text, $ep, 'ParameterValue', $title)
            }
        }
    }

    function Complete-NekopullWords([string[]]$Candidates) {
        foreach ($cand in $Candidates) {
            if ($cand -like "$wordToComplete*") {
                [System.Management.Automation.CompletionResult]::new($cand, $cand, 'ParameterValue', $cand)
            }
        }
    }

    function Complete-NekopullCsv([string[]]$Candidates, [string]$EqPrefix) {
        if ($null -ne $csvText) {
            $rawVal = if ($EqPrefix) { $csvText.Substring($EqPrefix.Length) } else { $csvText }
            $comma = $rawVal.LastIndexOf(',')
            $needle = $rawVal.Substring($comma + 1)
            $seen = $rawVal.Substring(0, $comma).Split(',')
            foreach ($cand in $Candidates) {
                if ($cand -notin $seen -and $cand -like "$needle*") {
                    [System.Management.Automation.CompletionResult]::new($cand, $cand, 'ParameterValue', $cand)
                }
            }
            return
        }
        $val = if ($EqPrefix) { $wordToComplete.Substring($EqPrefix.Length) } else { $wordToComplete }
        $csvPrefix = ''
        $needle = $val
        $seen = @()
        $comma = $val.LastIndexOf(',')
        if ($comma -ge 0) {
            $csvPrefix = $val.Substring(0, $comma + 1)
            $needle = $val.Substring($comma + 1)
            $seen = $val.Substring(0, $comma).Split(',')
        }
        foreach ($cand in $Candidates) {
            if ($cand -notin $seen -and $cand -like "$needle*") {
                $text = "$EqPrefix$csvPrefix$cand"
                [System.Management.Automation.CompletionResult]::new($text, $cand, 'ParameterValue', $cand)
            }
        }
    }

    if ($prev -eq '--config' -or $prev -eq '--log-file') {
        return Complete-NekopullFiles $wordToComplete ''
    }
    if ($prev -eq '--log-backups') {
        return
    }
    if ($wordToComplete -like '--config=*') {
        return Complete-NekopullFiles $wordToComplete.Substring(9) '--config='
    }
    if ($wordToComplete -like '--log-file=*') {
        return Complete-NekopullFiles $wordToComplete.Substring(11) '--log-file='
    }
    if ($wordToComplete -like '--log-backups=*') {
        return
    }
    if ($wordToComplete -like '--show=*') {
        return Complete-NekopullShows '--show='
    }
    if ($wordToComplete -like '--episodes=*') {
        return Complete-NekopullShows '--episodes='
    }
    if ($wordToComplete -like '--episode=*') {
        return Complete-NekopullEpisodes '--episode='
    }
    if ($wordToComplete -like '--interval=*') {
        return Complete-NekopullWords @('--interval=30m', '--interval=1h', '--interval=6h', '--interval=1d')
    }
    if ($wordToComplete -like '--limit=*' -or $wordToComplete -like '--group=*' -or $wordToComplete -like '--title=*' -or $wordToComplete -like '--begin=*' -or $wordToComplete -like '--groups=*') {
        return
    }
    $showKeys = @(@PWSH_SHOW_KEYS@)
    $codecs = @(@PWSH_CODECS@)
    $videoTypes = @(@PWSH_VIDEO_TYPES@)
    $resolutions = @(@PWSH_RESOLUTIONS@)
    $levels = @(@PWSH_LEVELS@)
    $languages = @(@PWSH_LANGUAGES@)
    $matchTarget = if ($null -ne $csvText) { $csvText } else { $wordToComplete }
    if ($matchTarget -like '--unset=*') {
        return Complete-NekopullCsv $showKeys '--unset='
    }
    if ($matchTarget -like '--codec=*') {
        return Complete-NekopullCsv $codecs '--codec='
    }
    if ($matchTarget -like '--type=*') {
        return Complete-NekopullCsv $videoTypes '--type='
    }
    if ($matchTarget -like '--resolutions=*') {
        return Complete-NekopullCsv $resolutions '--resolutions='
    }
    if ($matchTarget -like '--levels=*') {
        return Complete-NekopullCsv $levels '--levels='
    }
    if ($matchTarget -like '--audio=*') {
        return Complete-NekopullCsv $languages '--audio='
    }
    if ($matchTarget -like '--subs=*') {
        return Complete-NekopullCsv $languages '--subs='
    }
    if ($wordToComplete -like '--subdir=*') {
        return Complete-NekopullWords @('--subdir=true', '--subdir=false')
    }

    $cmd = $null
    $hasAll = $false
    for ($i = 0; $i -lt $tokens.Count; $i++) {
        $w = $tokens[$i]
        if ($w -in @('--config', '--log-file', '--log-backups')) { $i++; continue }
        if ($w -match '^(run|lookup|list|add|remove|edit|forget|daemon|verify|completion)$') {
            $cmd = $w
            for ($j = $i + 1; $j -lt $tokens.Count; $j++) {
                if ($tokens[$j] -eq '--all') { $hasAll = $true; break }
            }
            break
        }
    }

    if (-not $cmd) {
        if ($wordToComplete -like '-*') {
            return Complete-NekopullWords @(@GLOBALS@)
        }
        return Complete-NekopullWords @(@NAMES@)
    }

    switch ($prev) {
        '--show' { if ($cmd -eq 'run') { return Complete-NekopullShows '' } }
        '--episodes' { if ($cmd -eq 'list') { return Complete-NekopullShows '' } }
        '--episode' { if ($cmd -eq 'forget') { return Complete-NekopullEpisodes '' } }
        '--interval' { if ($cmd -eq 'daemon') { return Complete-NekopullWords @('30m', '1h', '6h', '1d') } }
        '--unset' { if ($cmd -eq 'edit') { return Complete-NekopullCsv $showKeys '' } }
        '--codec' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $codecs '' } }
        '--type' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $videoTypes '' } }
        '--resolutions' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $resolutions '' } }
        '--levels' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $levels '' } }
        '--audio' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $languages '' } }
        '--subs' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullCsv $languages '' } }
        '--subdir' { if ($cmd -in @('add', 'edit')) { return Complete-NekopullWords @('true', 'false') } }
        '--title' { if ($cmd -in @('add', 'edit')) { return } }
        '--begin' { if ($cmd -in @('add', 'edit')) { return } }
        '--groups' { if ($cmd -in @('add', 'edit')) { return } }
        '--limit' { if ($cmd -eq 'lookup') { return } }
        '--group' { if ($cmd -eq 'lookup') { return } }
    }

    if ($wordToComplete -like '-*') {
        $opts = @()
        switch ($cmd) {
@PWSH_CASES@
        }
        return Complete-NekopullWords $opts
    }

    switch ($cmd) {
        { $_ -in @('forget', 'remove') } { return Complete-NekopullShows '' }
        'edit' {
            if (-not $hasAll) { return Complete-NekopullShows '' }
        }
        'completion' {
            if ($prev -notin @('bash', 'zsh', 'powershell')) {
                return Complete-NekopullWords @('bash', 'zsh', 'powershell')
            }
        }
    }
}
"""
    return (
        template.replace("@NAMES@", pwsh_names)
        .replace("@GLOBALS@", pwsh_globals)
        .replace("@PWSH_SHOW_KEYS@", pwsh_show_keys)
        .replace("@PWSH_CODECS@", pwsh_codecs)
        .replace("@PWSH_VIDEO_TYPES@", pwsh_video_types)
        .replace("@PWSH_RESOLUTIONS@", pwsh_resolutions)
        .replace("@PWSH_LEVELS@", pwsh_levels)
        .replace("@PWSH_LANGUAGES@", pwsh_languages)
        .replace("@PWSH_CASES@", _COMPLETION_PWSH_CASES)
    )


def command_completion(config: Config | None, options: argparse.Namespace) -> int:
    if options.shell == "bash":
        script = _bash_completion()
    elif options.shell == "zsh":
        script = _zsh_completion()
    else:
        script = _powershell_completion()
    sys.stdout.write(script)
    return 0


def _int_at_least(minimum: int):
    def _parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from None
        if number < minimum:
            raise argparse.ArgumentTypeError(f"must be >= {minimum}")
        return number

    return _parse


_non_negative_int = _int_at_least(0)
_positive_int = _int_at_least(1)


def _add_show_option_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument(
        "--title",
        default=None,
        help="decorative display title (on add, overrides automatic nekoBT title lookup)",
    )
    subparser.add_argument(
        "--begin", default=None, help="first episode to pull (e.g. S03, S03E07, or 55)"
    )
    subparser.add_argument(
        "--levels",
        action="append",
        metavar="N",
        help="sub levels 0-3 (0=official..3=fansub; comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--codec", action="append", metavar="CODEC", help="codecs (comma-separated or repeatable)"
    )
    subparser.add_argument(
        "--type",
        dest="video_type",
        action="append",
        metavar="TYPE",
        help="release types (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--resolutions",
        action="append",
        metavar="RES",
        help="resolutions (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--groups",
        action="append",
        metavar="NAME",
        help="preferred release groups in priority order, not a filter (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--audio",
        action="append",
        metavar="LANG",
        help="audio languages that must all be present (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--subs",
        action="append",
        metavar="LANG",
        help="subtitle languages, matching any (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--hardsub", action=argparse.BooleanOptionalAction, default=None, help="allow/forbid hardsubs"
    )
    subparser.add_argument(
        "--mtl", action=argparse.BooleanOptionalAction, default=None, help="allow/forbid machine TL"
    )
    subparser.add_argument(
        "--otl",
        action=argparse.BooleanOptionalAction,
        default=None,
        help='allow/forbid "original translation" subtitles',
    )
    subparser.add_argument(
        "--batch", action=argparse.BooleanOptionalAction, default=None, help="allow/forbid season batches"
    )
    subparser.add_argument(
        "--private-magnet",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="request private/passkeyed magnets",
    )
    subparser.add_argument(
        "--subdir", default=None, help="subfolder policy: true, false, or custom folder name"
    )
    subparser.add_argument("--dry-run", action="store_true", help="report without rewriting config")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nekopull", description="Watch nekoBT for new episodes of the shows you follow."
    )
    parser.add_argument(
        "--config", type=Path, default=CONFIG_PATH, metavar="PATH", help="path to config.toml"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="write rotating logs to PATH (auto-enabled when running without a console)",
    )
    parser.add_argument(
        "--log-backups",
        type=_non_negative_int,
        default=LOG_BACKUPS,
        metavar="N",
        help=f"number of rotated log files to keep (default {LOG_BACKUPS})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="poll every configured show")
    run.add_argument("--dry-run", action="store_true", help="report without adding anything")
    run.add_argument(
        "--show", action="append", metavar="MEDIA_ID", help="only this show id (repeatable)"
    )
    run.set_defaults(func=command_run)

    lookup = subparsers.add_parser("lookup", help="resolve a title to show ids, groups, and episodes")
    lookup.add_argument("query", help="show title or media id (e.g. s462)")
    lookup.add_argument(
        "--limit",
        type=_positive_int,
        default=10,
        metavar="N",
        help="maximum results (>= 1, default 10)",
    )
    lookup.add_argument(
        "--group",
        metavar="NAME",
        help="list episodes released by a specific group (name, tag, or id)",
    )
    lookup.add_argument(
        "--episodes", action="store_true", help="list available episodes for matching show(s)"
    )
    lookup.set_defaults(
        func=lambda config, options: command_lookup(options, apikey=config.apikey if config else "")
    )

    listing = subparsers.add_parser("list", help="print configured shows")
    listing.add_argument(
        "--episodes",
        metavar="MEDIA_ID",
        help="print recorded episodes and packs of one show as tab-separated lines",
    )
    listing.set_defaults(func=command_list)

    add = subparsers.add_parser("add", help="add a show to config.toml")
    add.add_argument("media_id", metavar="MEDIA_ID", help="show id to add (e.g. s1539)")
    _add_show_option_args(add)
    add.set_defaults(func=command_add)

    remove = subparsers.add_parser("remove", help="remove show(s) from config.toml")
    remove.add_argument("shows", nargs="+", metavar="MEDIA_ID", help="show ids to remove")
    remove.add_argument(
        "--forget",
        action="store_true",
        help="also forget recorded episodes and poll time from state",
    )
    remove.add_argument("--dry-run", action="store_true", help="report without changing config or state")
    remove.set_defaults(func=command_remove)

    edit = subparsers.add_parser("edit", help="update configured show(s)' title or overrides")
    edit.add_argument("shows", nargs="*", metavar="MEDIA_ID", help="show id(s) to update")
    edit.add_argument(
        "--all", dest="all_shows", action="store_true", help="update every configured show"
    )
    edit.add_argument(
        "--fetch-title",
        action="store_true",
        help="look up the show's title from nekoBT and store it in `title`",
    )
    _add_show_option_args(edit)
    edit.add_argument(
        "--unset",
        action="append",
        metavar="KEY",
        help=(
            "remove option(s) from each target [[show]] entry "
            "(comma-separated or repeatable; keys: "
            + ", ".join(sorted(_SHOW_EDITABLE_KEYS))
            + "; private-magnet also accepted)"
        ),
    )
    edit.set_defaults(func=command_edit)

    forget = subparsers.add_parser(
        "forget", help="drop the record of which releases were added, so the next poll offers them again"
    )
    forget.add_argument("shows", nargs="+", metavar="MEDIA_ID", help="show ids to forget")
    forget.add_argument(
        "--episode",
        action="append",
        metavar="SPEC",
        help="forget one recorded episode or pack spec, e.g. S03E09, S04E01-E16, S04 (repeatable)",
    )
    forget.add_argument("--dry-run", action="store_true", help="report without changing state")
    forget.set_defaults(func=command_forget)

    daemon = subparsers.add_parser(
        "daemon", help="poll continuously, resolving credentials only once"
    )
    daemon.add_argument(
        "--interval",
        default=None,
        help="override the config interval, e.g. 30m, 6h, 1d",
    )
    daemon.add_argument("--dry-run", action="store_true", help="report without adding anything")
    daemon.set_defaults(func=command_daemon)

    verify = subparsers.add_parser("verify", help="check the API key, nekoBT and the client")
    verify.set_defaults(func=lambda config, options: command_verify(config, options.config))

    completion = subparsers.add_parser(
        "completion", help="print a shell completion script"
    )
    completion.add_argument(
        "shell",
        choices=["bash", "zsh", "powershell"],
        help="target shell (bash, zsh, or powershell)",
    )
    completion.set_defaults(func=command_completion)
    return parser


def _configure_logging(
    *,
    verbose: bool,
    log_file: Path | None,
    log_backups: int,
) -> logging.Handler | None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = []
    file_handler: logging.Handler | None = None
    if sys.stderr is not None:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        handlers.append(stderr_handler)
    target = (
        log_file.expanduser()
        if log_file is not None
        else (_default_log_path() if sys.stderr is None else None)
    )
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            target,
            maxBytes=LOG_MAX_BYTES,
            backupCount=log_backups,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        handlers.append(file_handler)
    logging.basicConfig(level=level, handlers=handlers, force=True)
    return file_handler


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    try:
        file_handler = _configure_logging(
            verbose=options.verbose,
            log_file=options.log_file,
            log_backups=options.log_backups,
        )
    except OSError as exc:
        if sys.stderr is not None:
            print(f"error: cannot open log file: {exc}", file=sys.stderr)
        return 2
    try:
        migrate = options.command in {"run", "verify"} and not getattr(options, "dry_run", False)
        # Resolve secrets only where they are used: `list`, `add`, `remove`,
        # `edit` and a dry run must not block on a locked keyring.
        resolve = options.command in {"verify", "daemon"} or (
            options.command == "run" and not getattr(options, "dry_run", False)
        )
        if options.command in {"add", "remove", "edit"}:
            config = None
        else:
            allow_empty = options.command in {
                "daemon",
                "verify",
                "list",
                "forget",
                "lookup",
                "completion",
            }
            try:
                config = load_config(
                    options.config,
                    migrate=migrate,
                    resolve=resolve,
                    allow_empty_shows=allow_empty,
                )
            except ConfigError as exc:
                if options.command in {"lookup", "completion"}:
                    config = None  # neither needs a config file
                else:
                    LOG.error("%s", exc)
                    return 2
        try:
            return options.func(config, options)
        except (ConfigError, NekobtError) as exc:
            LOG.error("%s", exc)
            return 2
        except KeyboardInterrupt:
            return 130
        except Exception:
            if file_handler is not None:
                LOG.exception("unhandled error")
                return 2
            raise
    finally:
        if file_handler is not None:
            logging.getLogger().removeHandler(file_handler)
            file_handler.close()


if __name__ == "__main__":
    raise SystemExit(main())
