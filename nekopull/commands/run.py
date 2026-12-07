"""Polling (`run`) and continuous daemon (`daemon`) commands."""

from __future__ import annotations

import argparse
import contextlib
import logging
import time
import urllib.parse
from pathlib import Path, PurePosixPath, PureWindowsPath

from .. import api, clients, config as cfg_mod, parsing, selection
from ..api import MEDIA_URL, NekobtError
from ..clients import ClientError
from ..config import Config, ConfigError, Show
from ..state import State

LOG = logging.getLogger("nekopull")

_RELOAD_DEBOUNCE = 5.0


def command_run(config: Config, options: argparse.Namespace) -> int:
    only = getattr(options, "shows", None) or None
    return _run_once(config, dry_run=options.dry_run, only=only)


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
                    config = cfg_mod.load_config(
                        path, migrate=False, cache=secrets, allow_empty_shows=True
                    )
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
                    config = cfg_mod.load_config(
                        path, migrate=False, cache=secrets, allow_empty_shows=True
                    )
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
                    LOG.info(
                        "config changed; no shows configured, waiting for changes to %s", path
                    )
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
    return cfg_mod._parse_interval(options.interval or config.interval)


def _is_windows_path(path: str) -> bool:
    return "\\" in path or (len(path) >= 2 and path[0].isalpha() and path[1] == ":")


def _resolve_download_dir(
    base_dir: str | None,
    subdir: bool | str,
    title: str,
    fallback: str,
    *,
    client: clients.TorrentClient | None = None,
) -> str | None:
    if subdir is False:
        return base_dir
    folder = subdir if isinstance(subdir, str) else cfg_mod._safe_subdir_name(title, fallback)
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
        client = None if dry_run else clients.make_client(config.client)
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
                releases, feed_title = api.fetch_feed(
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
            picks = selection.select(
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
                    parsing._format_episode_span(release.covered_episodes, release.season)
                    if release.covered_episodes
                    else f"S{release.season:02d}E{release.episode:02d}"
                )
                description = (
                    f"{log_label} {ep_label}{source} [{', '.join(meta)}] {release.title}"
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
    chosen: list[Show] = []
    seen: set[str] = set()
    for name in wanted:
        key = name.strip().lower()
        show = lookup.get(key)
        if show is None:
            raise ConfigError(f"unknown show: {name}")
        if key not in seen:
            seen.add(key)
            chosen.append(show)
    return chosen
