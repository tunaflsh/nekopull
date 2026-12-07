"""Read-only/diagnostic/state commands: `list`, `forget`, and `verify`."""

from __future__ import annotations

import argparse
import contextlib
import logging
import sqlite3
import sys
import urllib.parse
from pathlib import Path

from .. import api, cli, clients, parsing
from ..api import MEDIA_URL, NekobtError
from ..clients import ClientError
from ..config import Config, ConfigError
from ..state import State, _parse_forget_spec

LOG = logging.getLogger("nekopull")


def _format_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(item) for item in value) if value else "[]"
    if isinstance(value, tuple) and len(value) == 2:
        return f"S{value[0]:02d}" if value[1] == 0 else f"S{value[0]:02d}E{value[1]:02d}"
    return str(value)


def _normalize_media_id(raw_id: str, by_lower: dict[str, str]) -> str:
    cleaned = raw_id.strip()
    if not cleaned:
        raise ConfigError("show id must not be empty")
    key = cleaned.lower()
    if key in by_lower:
        return by_lower[key]
    return key if parsing._MEDIA_ID_RE.match(cleaned) else cleaned


def command_list(config: Config, options: argparse.Namespace | None = None) -> int:
    aligned = cli._is_tty()
    links = cli._supports_hyperlinks()
    raw_media_id = getattr(options, "media_id", None)
    if raw_media_id is not None:
        by_lower = {show.media_id.lower(): show.media_id for show in config.shows}
        media_id = _normalize_media_id(raw_media_id, by_lower)
        # Completion calls this with TAB: never create, migrate or lock state.
        if config.state_path.exists():
            rows: list[tuple[str, str, str]] = []
            try:
                with State(config.state_path, readonly=True) as state:
                    for label, _season, _episode, title, url in state.episode_details(media_id):
                        display_title = (
                            cli._sanitize_inline(title or "")
                            or cli._sanitize_inline(url or "")
                            or label
                        )
                        rows.append((label, display_title, url))
            except sqlite3.Error as exc:
                LOG.debug("cannot read %s: %s", config.state_path, exc)
                return 0
            if not rows:
                return 0
            if aligned:
                label_w = max(cli.display_width(label) for label, _, _ in rows)
                for label, display_title, url in rows:
                    linked_title = cli._terminal_link(display_title, url, enabled=links)
                    print(f"{label}{cli._pad_right(label, label_w)}  {linked_title}")
            else:
                for label, display_title, url in rows:
                    linked_title = cli._terminal_link(display_title, url, enabled=links)
                    print(f"{label}\t{linked_title}")
        return 0

    # State titles take precedence over the decorative config title.
    titles: dict[str, str] = {}
    if config.state_path.exists():
        try:
            with State(config.state_path, readonly=True) as state:
                titles = state.media_titles()
        except sqlite3.Error as exc:
            LOG.debug("cannot read %s: %s", config.state_path, exc)

    display_map = {"codecs": "codec", "video_types": "type", "allow_batch": "batch"}
    show_rows: list[tuple[str, str, str, str]] = []
    for show in config.shows:
        raw_name = titles.get(show.media_id) or show.title or show.media_id
        display_name = cli._sanitize_inline(raw_name) or show.media_id
        show_url = f"{MEDIA_URL}/{urllib.parse.quote(show.media_id)}"
        overrides = {
            display_map.get(key, key): value
            for key, value in show.overrides().items()
            if value is not None
        }
        if show.begin is not None:
            overrides["begin"] = show.begin
        extra = " ".join(f"{key}={_format_value(value)}" for key, value in overrides.items())
        show_rows.append((show.media_id, display_name, show_url, extra))

    if not show_rows:
        return 0

    if aligned:
        id_w = max(cli.display_width(mid) for mid, _, _, _ in show_rows)
        has_extra = any(extra for _, _, _, extra in show_rows)
        title_w = (
            max(cli.display_width(name) for _, name, _, _ in show_rows) if has_extra else 0
        )
        for mid, display_name, show_url, extra in show_rows:
            id_col = f"{mid}{cli._pad_right(mid, id_w)}"
            linked_name = cli._terminal_link(display_name, show_url, enabled=links)
            if extra:
                title_pad = cli._pad_right(display_name, title_w)
                print(f"{id_col}  {linked_name}{title_pad}  {extra}")
            else:
                print(f"{id_col}  {linked_name}")
    else:
        for mid, display_name, show_url, extra in show_rows:
            linked_name = cli._terminal_link(display_name, show_url, enabled=links)
            print(f"{mid}\t{linked_name}" + (f"\t{extra}" if extra else ""))
    return 0


def command_forget(config: Config, options: argparse.Namespace) -> int:
    """Drop recorded state so the next poll offers the episodes again."""
    parsed_specs: list[tuple[str, tuple[int, int] | None]] = []
    seen_specs: set[str] = set()
    for raw_spec in options.episode or []:
        spec, single_pair = _parse_forget_spec(raw_spec)
        if spec not in seen_specs:
            seen_specs.add(spec)
            parsed_specs.append((spec, single_pair))
    by_lower = {show.media_id.lower(): show.media_id for show in config.shows}
    verb = "would forget" if options.dry_run else "forgot"
    poll_note = "last-poll time would be cleared" if options.dry_run else "last-poll time cleared"
    state_ctx = (
        contextlib.nullcontext(None)
        if options.dry_run and not config.state_path.exists()
        else State(config.state_path, readonly=options.dry_run)
    )
    seen_lower: set[str] = set()
    targets: list[tuple[str, str | None]] = []
    for raw_id in options.shows:
        media_id = _normalize_media_id(raw_id, by_lower)
        key = media_id.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        canonical = by_lower.get(key)
        targets.append((media_id, canonical))

    with state_ctx as state:
        for media_id, canonical in targets:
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
                            print(
                                f"{label}: no recorded grab{note}"
                                f" (covered by pack {', '.join(packs)})"
                            )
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


def command_verify(config: Config, config_path: Path | None = None) -> int:
    aligned = cli._is_tty()
    labels = ["api key", "nekoBT", config.client.type, "shows"]
    if config_path is not None:
        labels.insert(0, "config")
    label_w = max(cli.display_width(label) for label in labels) if aligned else 0

    def emit(label: str, message: str, *, err: bool = False) -> None:
        pad = cli._pad_right(label, label_w) if aligned else ""
        print(f"{label}:{pad} {message}", file=sys.stderr if err else sys.stdout)

    failures = 0
    if config_path is not None:
        emit("config", str(Path(config_path).expanduser()))
    if not config.apikey:
        emit("api key", "none — anonymous access, rate limited per address")
    elif api.api_key_valid(config.apikey):
        emit("api key", f"accepted ({config.apikey_source})")
    else:
        emit(
            "api key",
            f"rejected ({config.apikey_source}) — runs continue"
            " anonymously, with lower rate limits and public magnets only",
            err=True,
        )
        failures += 1
    if config.shows:
        probe_id = config.shows[0].media_id
        try:
            api.fetch_releases(
                config.apikey,
                probe_id,
                limit=1,
                max_pages=1,
                private_magnet=config.defaults.private_magnet,
            )
        except NekobtError as exc:
            emit("nekoBT", str(exc), err=True)
            failures += 1
        else:
            emit("nekoBT", f"reachable (checked {probe_id})")
    else:
        try:
            api.lookup_media("a", limit=1)
        except NekobtError as exc:
            emit("nekoBT", str(exc), err=True)
            failures += 1
        else:
            emit("nekoBT", "reachable")
    try:
        version = clients.make_client(config.client).version()
    except ClientError as exc:
        emit(config.client.type, str(exc), err=True)
        failures += 1
    else:
        emit(config.client.type, f"OK (version {version})")
    emit("shows", str(len(config.shows)))
    return 1 if failures else 0
