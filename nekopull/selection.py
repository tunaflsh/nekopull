"""Release filtering, ranking, and episode/pack deduplication."""

from __future__ import annotations

import logging

from . import config, parsing
from .config import Defaults
from .parsing import Release
from .state import State

LOG = logging.getLogger("nekopull")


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
    if settings.groups:
        wanted = {group.lower() for group in settings.groups}
        release_groups = release.groups or ((release.group,) if release.group else ())
        if not any(name.lower() in wanted for name in release_groups):
            return f"groups {list(release_groups)} not in {settings.groups}"
    if settings.audio and not all(
        config._language_matches(release.audio_lang, want) for want in settings.audio
    ):
        return f"audio {sorted(release.audio_lang)} missing {settings.audio}"
    if settings.subs and not any(
        config._language_matches(release.sub_lang, want)
        or config._language_matches(release.fsub_lang, want)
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
        state._grabbed_specs(media_id) if (state is not None and media_id) else []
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
        span = parsing._format_episode_span(covered, season)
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
                or parsing._intervals_contain(run_intervals, s, ep)
                or parsing._intervals_contain(state_intervals, s, ep)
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
            run_intervals = parsing._merge_intervals(covered_pairs)
        elif season > 0:
            run_seasons.add(season)
        else:
            existing_specs.add(span)

    for key in sorted(single_candidates):
        group = single_candidates[key]
        if key[0] in run_seasons or parsing._intervals_contain(run_intervals, key[0], key[1]):
            LOG.debug(
                "%s: skipped S%02dE%02d (%d candidate(s)): covered by selected pack",
                prefix,
                key[0],
                key[1],
                len(group),
            )
            continue
        if key[0] in state_seasons or parsing._intervals_contain(state_intervals, key[0], key[1]):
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
