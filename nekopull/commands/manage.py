"""Config show management commands: `add`, `remove`, and `edit`."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from .. import api, config as cfg_mod, parsing, toml_io
from ..constants import CONFIG_PATH, LOG, _SECRET_STUBS, _SHOW_EDITABLE_KEYS
from ..models import Config, ConfigError, NekobtError
from ..state import State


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
            raise ConfigError(
                f"`--levels` entries must be integers (got {raw_levels!r})"
            ) from None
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
        cfg_mod._begin_value(path, where, pending_sets["begin"])
    if "levels" in pending_sets:
        cfg_mod._level_list(path, where, pending_sets["levels"])
    if "codec" in pending_sets:
        cfg_mod._codec_list(path, where, pending_sets["codec"])
    if "type" in pending_sets:
        cfg_mod._video_type_list(path, where, pending_sets["type"])
    if "resolutions" in pending_sets:
        cfg_mod._resolution_list(path, where, pending_sets["resolutions"])
    if "groups" in pending_sets:
        cfg_mod._group_list(path, where, pending_sets["groups"])
    if "audio" in pending_sets:
        cfg_mod._language_list(path, where, pending_sets["audio"], "audio")
    if "subs" in pending_sets:
        cfg_mod._language_list(path, where, pending_sets["subs"], "subs")
    if "subdir" in pending_sets:
        cfg_mod._subdir_value(path, where, pending_sets["subdir"])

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
            fetched = api.media_title(apikey, entry["media_id"])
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
    raw_ids = list(getattr(options, "shows", None) or [])
    if not raw_ids and getattr(options, "media_id", None) is not None:
        raw_ids = [options.media_id]
    if not raw_ids:
        raise ConfigError(f"{path}: specify at least one show id to add")

    raw, _ = cfg_mod._load_raw_config(path, create=True)
    shows = list(raw.get("show", []))
    existing_lower = {
        str(entry.get("media_id", "")).lower()
        for entry in shows
        if isinstance(entry, dict) and entry.get("media_id")
    }

    targets: list[str] = []
    seen_lower: set[str] = set()
    for raw_id in raw_ids:
        media_id = raw_id.strip()
        if not media_id or re.search(r"\s", media_id):
            raise ConfigError(f"{path}: `media_id` must be a non-empty id without whitespace")
        if parsing._MEDIA_ID_RE.match(media_id):
            media_id = media_id.lower()
        lowered = media_id.lower()
        if lowered in existing_lower:
            raise ConfigError(
                f"{path}: {media_id} is already configured (use `edit` to modify it)"
            )
        if lowered not in seen_lower:
            seen_lower.add(lowered)
            targets.append(media_id)

    if len(targets) > 1 and options.title is not None and options.title.strip():
        raise ConfigError("cannot set a single --title across multiple shows")

    prepared = _prepare_show_options(path, options, allow_unset=False)

    raw_key = raw.get("apikey", "")
    apikey = "" if (not isinstance(raw_key, str) or raw_key in _SECRET_STUBS) else raw_key
    new_entries: list[dict] = []
    for media_id in targets:
        if not parsing._MEDIA_ID_RE.match(media_id):
            LOG.warning(
                "%r does not look like a nekoBT media id (expected e.g. s1539 or m42)", media_id
            )
        entry: dict = {"media_id": media_id}
        _apply_show_options(entry, options, raw, allow_unset=False, prepared=prepared, path=path)
        if options.title is None:
            try:
                fetched = api.media_title(apikey, media_id)
            except NekobtError as exc:
                LOG.warning("%s: could not fetch title (%s); adding without title", media_id, exc)
            else:
                if fetched:
                    entry["title"] = fetched
                else:
                    LOG.warning("%s: no title found; adding without title", media_id)
        new_entries.append(entry)

    shows.extend(new_entries)
    raw["show"] = shows
    cfg_mod._parse_config_dict(raw, path, allow_empty_shows=True)
    if not options.dry_run:
        try:
            toml_io._atomic_write_text(path, toml_io._dump_config_toml(raw))
        except OSError as exc:
            LOG.error("cannot write %s: %s", path, exc)
            return 2
    verb = "would add" if options.dry_run else "added"
    for entry in new_entries:
        label = f"{entry['media_id']} ({entry['title']})" if "title" in entry else entry["media_id"]
        print(f"{verb} {label}")
    return 0


def command_remove(config: Config | None, options: argparse.Namespace) -> int:
    path = Path(options.config).expanduser()
    raw, state_path = cfg_mod._load_raw_config(path, create=False)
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

    remaining = [
        entry for entry in shows if str(entry.get("media_id", "")).lower() not in seen_lower
    ]
    if remaining:
        raw["show"] = remaining
    else:
        raw.pop("show", None)
    cfg_mod._parse_config_dict(raw, path, allow_empty_shows=True)

    if not options.dry_run:
        try:
            toml_io._atomic_write_text(path, toml_io._dump_config_toml(raw))
        except OSError as exc:
            LOG.error("cannot write %s: %s", path, exc)
            return 2
        if options.forget and state_path.exists():
            with State(state_path) as state:
                for media_id in targets:
                    state.forget(media_id)
                    state.reset_poll(media_id)

    verb = "would remove" if options.dry_run else "removed"
    suffix = (
        " (would forget recorded state)"
        if (options.forget and options.dry_run)
        else (" (and forgot recorded state)" if options.forget else "")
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

    raw, _ = cfg_mod._load_raw_config(path, create=False)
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
        indices = []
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
                fetched_title = api.media_title(apikey, entry["media_id"])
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
            label = (
                f"{entry['media_id']} ({entry['title']})" if "title" in entry else entry["media_id"]
            )
            messages.append(f"{verb} {label}")
        else:
            messages.append(f"{entry['media_id']}: no changes")

    raw["show"] = shows
    cfg_mod._parse_config_dict(raw, path, allow_empty_shows=True)

    if any_changed and not options.dry_run:
        try:
            toml_io._atomic_write_text(path, toml_io._dump_config_toml(raw))
        except OSError as exc:
            LOG.error("cannot write %s: %s", path, exc)
            return 2

    for line in messages:
        print(line)
    return 1 if failed else 0
