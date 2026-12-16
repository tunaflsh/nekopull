"""`lookup` command and media/group/episode detail formatting."""

from __future__ import annotations

import argparse
import logging
import sys
import urllib.parse
from datetime import datetime, timezone

from .. import api, cli, parsing
from ..api import GROUPS_URL, MEDIA_URL, WEB_SEARCH_URL, NekobtError
from ..config import ConfigError
from ..parsing import _VIDEO_TYPE_BY_INDEX

LOG = logging.getLogger("nekopull")


def _format_media_line(
    media_id: str | None,
    year,
    title: str,
    *,
    links: bool,
    id_width: int = 8,
) -> str:
    mid = cli._sanitize_inline(str(media_id)) if media_id else "?"
    pad = " " * max(0, id_width - cli.display_width(mid))
    year_str = str(year).strip() if year not in (None, "") else "????"
    clean_title = cli._sanitize_inline(title)
    text = f"{mid}  {year_str:<4}  {clean_title}" if clean_title else f"{mid}  {year_str:<4}"
    url = f"{MEDIA_URL}/{urllib.parse.quote(mid)}" if media_id else ""
    return f"{pad}{cli._terminal_link(text, url, enabled=links)}"


def _sort_audio_langs(codes: set[str] | frozenset[str]) -> list[str]:
    return sorted(codes, key=lambda c: (0 if c == "ja" else 1 if c == "en" else 2, c))


def _format_group_langs(langs: dict, *, audio: list[str] | None = None) -> str:
    parts: list[str] = []
    audio_codes = (
        [str(code) for code in audio if code]
        if audio is not None
        else [str(code) for code in (langs.get("audio") or []) if code]
    )
    entries = [
        ("audio", audio_codes),
        ("fsub", [str(code) for code in (langs.get("fsub") or []) if code]),
        ("sub", [str(code) for code in (langs.get("sub") or []) if code]),
    ]
    for key, codes in entries:
        if not codes:
            continue
        shown = ", ".join(codes[:4])
        if len(codes) > 4:
            shown += f" (+{len(codes) - 4})"
        parts.append(f"{key}: {shown}")
    return "; ".join(parts)


def _fetch_group_audio_langs(
    apikey: str, media_id: str, *, group_id: str | None = None
) -> dict[str, list[str]]:
    if not media_id:
        return {}
    try:
        releases = api.fetch_releases(
            apikey,
            media_id,
            allow_batch=True,
            private_magnet=False,
            group_id=group_id,
        )
    except NekobtError as exc:
        LOG.debug("%s: could not fetch audio languages (%s)", media_id, exc)
        return {}
    by_group: dict[str, set[str]] = {}
    for release in releases:
        if not release.audio_lang:
            continue
        release_groups = release.groups or ((release.group,) if release.group else ())
        for name in release_groups:
            by_group.setdefault(name.lower(), set()).update(release.audio_lang)
    return {name: _sort_audio_langs(codes) for name, codes in by_group.items()}


def _group_audio_for_entry(
    group_entry: dict, audio_by_group: dict[str, list[str]] | None
) -> list[str] | None:
    if not audio_by_group:
        return None
    for field in ("name", "display_name"):
        val = group_entry.get(field)
        if isinstance(val, str):
            found = audio_by_group.get(val.strip().lower())
            if found:
                return found
    return None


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
        if any(isinstance(val, str) and val.strip().lower() == needle for val in candidates):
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
    statuses: list[str],
    media_id: str,
    *,
    group_id: str = "",
    links: bool = False,
) -> None:
    rows: list[tuple[str, str, str, str, str, str]] = []
    for ep, status in zip(ordered, statuses, strict=True):
        season = int(ep.get("season") or 0)
        number = int(ep.get("episode") or 0)
        ep_tag = f"S{season:02d}E{number:02d}"
        air = parsing._parse_air(ep.get("airDateUtc"))
        date_str = air.strftime("%Y-%m-%d") if air else "TBA"
        ep_id = str(ep["id"]) if ep.get("id") is not None else ""
        abs_num = ep.get("absolute")
        abs_str = f"#{abs_num}" if abs_num else ""
        title = cli._sanitize_inline(str(ep.get("title") or ""))
        url = _episode_search_url(media_id, [ep_id], group_id=group_id) if ep_id else ""
        rows.append((ep_tag, abs_str, date_str, status, title, url))
    ep_w = max(len(r[0]) for r in rows)
    has_abs = any(r[1] for r in rows)
    abs_w = max(5, max(len(r[1]) for r in rows)) if has_abs else 0
    status_w = max(11, max(len(r[3]) for r in rows))
    for ep_tag, abs_str, date_str, status, title, url in rows:
        abs_col = f"  {abs_str:<{abs_w}}" if has_abs else ""
        if title:
            row_text = f"{ep_tag:<{ep_w}}{abs_col}  {date_str:<10}  {status:<{status_w}}  {title}"
        else:
            row_text = f"{ep_tag:<{ep_w}}{abs_col}  {date_str:<10}  {status}"
        print(f"  {cli._terminal_link(row_text, url, enabled=links)}")


def _print_media_episodes(
    info: dict,
    *,
    detailed: bool,
    group_filter: str | None = None,
    links: bool = False,
    audio_by_group: dict[str, list[str]] | None = None,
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
        if matched:
            merged_audio: set[str] = set()
            merged_fsub: list[str] = []
            merged_sub: list[str] = []
            seen_fsub: set[str] = set()
            seen_sub: set[str] = set()
            for group_entry in matched:
                entry_audio = _group_audio_for_entry(group_entry, audio_by_group)
                if entry_audio:
                    merged_audio.update(entry_audio)
                langs = group_entry.get("langs") or {}
                for code in langs.get("fsub") or []:
                    code_s = str(code)
                    if code_s and code_s not in seen_fsub:
                        seen_fsub.add(code_s)
                        merged_fsub.append(code_s)
                for code in langs.get("sub") or []:
                    code_s = str(code)
                    if code_s and code_s not in seen_sub:
                        seen_sub.add(code_s)
                        merged_sub.append(code_s)
            langs_str = _format_group_langs(
                {"fsub": merged_fsub, "sub": merged_sub},
                audio=_sort_audio_langs(merged_audio) if merged_audio else None,
            )
            if langs_str:
                print("langs:")
                print(f"  {langs_str}")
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
        filtered = [
            ep
            for ep in ordered
            if ep.get("id") is not None and str(ep.get("id")) in ep_meta_by_id
        ]
        if not filtered:
            print("  (none)")
            return
        statuses = [
            _group_episode_status(ep_meta_by_id[str(ep["id"])])
            for ep in filtered
        ]
        _format_detailed_episodes(
            filtered, statuses, media_id, group_id=group_id, links=links
        )
        return

    print("episodes:")
    if not episodes:
        print("  (none)")
        return
    counts = _episode_group_counts(info)
    now = datetime.now(timezone.utc)
    if detailed:
        statuses = []
        for ep in ordered:
            ep_id = str(ep["id"]) if ep.get("id") is not None else ""
            count = counts.get(ep_id, 0) if ep_id else 0
            if count > 0:
                status = f"{count} {'group' if count == 1 else 'groups'}"
            elif parsing._aired(ep, now):
                status = "no releases"
            else:
                status = "unaired"
            statuses.append(status)
        _format_detailed_episodes(ordered, statuses, media_id, links=links)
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
        aired_n = sum(1 for ep in items if parsing._aired(ep, now))
        avail_n = sum(
            1
            for ep in items
            if ep.get("id") is not None and counts.get(str(ep.get("id")), 0) > 0
        )
        ep_ids = [str(ep["id"]) for ep in items if ep.get("id") is not None and str(ep["id"])]
        summary_rows.append((f"S{season:02d}", span, aired_n, len(items), avail_n, ep_ids))
    season_w = max(3, max(len(r[0]) for r in summary_rows))
    span_w = max(9, max(len(r[1]) for r in summary_rows))
    for season_str, span, aired_n, total_n, avail_n, ep_ids in summary_rows:
        row_text = (
            f"{season_str:<{season_w}}  {span:<{span_w}}"
            f"  ({aired_n}/{total_n} aired, {avail_n} available)"
        )
        url = _episode_search_url(media_id, ep_ids, match_any=len(ep_ids) > 1)
        print(f"  {cli._terminal_link(row_text, url, enabled=links)}")


def _print_media_groups(
    info: dict,
    *,
    links: bool = False,
    audio_by_group: dict[str, list[str]] | None = None,
) -> None:
    raw_groups = list(info.get("groups") or [])
    print("groups:")
    if not raw_groups:
        print("  (none)")
        return
    rows: list[tuple[int, int, str, str, str, str]] = []
    for g in raw_groups:
        raw_name = str(g.get("name") or g.get("display_name") or "?")
        name = cli._sanitize_inline(raw_name) or "?"
        group_id = str(g.get("id") or "")
        level = g.get("max_level")
        level_num = level if isinstance(level, int) else -1
        level_str = f"L{level}" if isinstance(level, int) else "L?"
        ep_count = len(g.get("episodes") or {})
        langs_str = _format_group_langs(
            g.get("langs") or {},
            audio=_group_audio_for_entry(g, audio_by_group),
        )
        rows.append((level_num, ep_count, name, group_id, level_str, langs_str))
    rows.sort(key=lambda r: (-r[0], -r[1], r[2].lower()))
    name_w = max(cli.display_width(r[2]) for r in rows)
    ep_w = max(3, max(len(str(r[1])) for r in rows))
    for _, ep_count, name, group_id, level_str, langs_str in rows:
        url = f"{GROUPS_URL}/{urllib.parse.quote(group_id)}" if group_id else ""
        pad = cli._pad_right(name, name_w)
        extra = f"  {langs_str}" if langs_str else ""
        print(
            f"  {cli._terminal_link(name, url, enabled=links)}{pad}"
            f"  {level_str}  {ep_count:>{ep_w}} ep{extra}"
        )


def _print_media_details(
    info: dict,
    *,
    show_episodes: bool,
    show_groups: bool,
    detailed_episodes: bool,
    group_filter: str | None = None,
    links: bool = False,
    apikey: str = "",
    fetch_audio: bool = False,
) -> None:
    audio_by_group: dict[str, list[str]] | None = None
    media_id = str(info.get("id") or "")
    if fetch_audio and media_id:
        if show_groups and info.get("groups"):
            audio_by_group = _fetch_group_audio_langs(apikey, media_id)
        elif group_filter is not None:
            matched = _match_media_groups(info, group_filter)
            if matched:
                gid = str(matched[0].get("id") or "") or None if len(matched) == 1 else None
                audio_by_group = _fetch_group_audio_langs(apikey, media_id, group_id=gid)
    if show_episodes:
        _print_media_episodes(
            info,
            detailed=detailed_episodes,
            group_filter=group_filter,
            links=links,
            audio_by_group=audio_by_group,
        )
    if show_groups:
        _print_media_groups(info, links=links, audio_by_group=audio_by_group)


def command_lookup(options: argparse.Namespace, *, apikey: str = "") -> int:
    raw_group = getattr(options, "group", None)
    group_filter = raw_group.strip() if isinstance(raw_group, str) and raw_group.strip() else None
    show_episodes = getattr(options, "episodes", False)
    links = cli._supports_hyperlinks()
    raw_query = options.query
    query_text = " ".join(raw_query) if isinstance(raw_query, (list, tuple)) else str(raw_query)
    query = query_text.strip()
    if not query:
        raise ConfigError("lookup query must not be empty")
    if parsing._MEDIA_ID_RE.match(query):
        try:
            info = api.media_info(apikey, query.lower())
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
                print(
                    _format_media_line(
                        info.get("id"), info.get("year"), str(info.get("title") or ""), links=links
                    )
                )
                _print_media_details(
                    info,
                    show_episodes=True,
                    show_groups=False,
                    detailed_episodes=True,
                    group_filter=group_filter,
                    links=links,
                    apikey=apikey,
                    fetch_audio=True,
                )
                return 0
            print(
                _format_media_line(
                    info.get("id"), info.get("year"), str(info.get("title") or ""), links=links
                )
            )
            _print_media_details(
                info,
                show_episodes=True,
                show_groups=not show_episodes,
                detailed_episodes=show_episodes,
                links=links,
                apikey=apikey,
                fetch_audio=True,
            )
            return 0

    results = api.lookup_media(query, limit=options.limit)
    if not results:
        print(f"no media matched {query!r}", file=sys.stderr)
        return 1
    id_width = max(
        8,
        *(cli.display_width(str(result.get("id") or "?")) for result in results),
    )
    want_details = show_episodes or group_filter is not None
    for index, result in enumerate(results):
        if index and want_details:
            print()
        print(
            _format_media_line(
                result.get("id"),
                result.get("year"),
                str(result.get("title") or ""),
                links=links,
                id_width=id_width,
            )
        )
        if want_details:
            mid = str(result.get("id") or "")
            if not mid:
                continue
            try:
                info = api.media_info(apikey, mid)
            except NekobtError as exc:
                LOG.warning("%s: %s", mid, exc)
                continue
            if info:
                _print_media_details(
                    info,
                    show_episodes=True,
                    show_groups=False,
                    detailed_episodes=(group_filter is not None)
                    or (show_episodes and len(results) == 1),
                    group_filter=group_filter,
                    links=links,
                    apikey=apikey,
                    fetch_audio=True,
                )
    return 0
