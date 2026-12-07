"""Release title, episode, air-date, interval, and pack-spec parsing helpers."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .constants import (
    LOG,
    TORRENT_URL,
    _CODEC_BY_INDEX,
    _VIDEO_TYPE_BY_INDEX,
)
from .models import ConfigError, Release

_TAGS = re.compile(r"\s*\{Tags:([^}]*)\}\s*$")
_EP_SXXEYY = re.compile(r"(?i)(?<![A-Za-z0-9])S(\d{1,2})E(\d{1,3})(?:v(\d+))?(?![A-Za-z0-9])")
_EP_NXNN = re.compile(r"(?i)(?<![A-Za-z0-9])(\d{1,2})x(\d{1,3})(?:v(\d+))?(?![A-Za-z0-9])")
_EP_PREFIXED = re.compile(r"(?i)(?<![A-Za-z0-9])EP?(\d{1,4})(?:v(\d+))?(?![A-Za-z0-9])")
_EP_DASH = re.compile(r"(?:^|[\s_])-[\s_](\d{1,4})(?:v(\d+))?(?=[\s_\[(]|$)")
_RESOLUTION = re.compile(
    r"(?i)(?<![A-Za-z0-9])(2160p|1440p|1080p|720p|576p|480p)(?![A-Za-z0-9])"
)
_MEDIA_ID_RE = re.compile(r"^[sm]\d+$", re.IGNORECASE)

_INTERVAL = re.compile(r"^\s*(\d+)\s*([smhd])\s*$")
_INTERVAL_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

_FORGET_SEASON_ONLY = re.compile(r"^S(\d+)$", re.IGNORECASE)
_FORGET_RANGE = re.compile(r"^S(\d+)E(\d+)(?:-(?:S(\d+))?E?(\d+))?$", re.IGNORECASE)
_FORGET_CONT = re.compile(r"^E(\d+)(?:-E?(\d+))?$", re.IGNORECASE)


def _slug(name: str) -> str:
    return re.sub(r"[\s_-]+", "", name).lower()


def _as_int(value: str | None) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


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
            aired = (not episodes) or (
                latest_aired is not None and (season, episode) <= latest_aired
            )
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


def _parse_interval(value: str) -> int:
    match = _INTERVAL.match(str(value))
    if not match:
        raise ConfigError(f"interval must look like 30m, 1h or 1d (got {value!r})")
    amount = int(match.group(1))
    if amount <= 0:
        raise ConfigError(f"interval must be greater than zero (got {value!r})")
    return amount * _INTERVAL_SECONDS[match.group(2)]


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
