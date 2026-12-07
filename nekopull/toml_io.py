"""Pure-stdlib TOML serialization and atomic config file rewriting."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import tomllib
from pathlib import Path

from . import secrets
from .constants import LOG, SECRET_STUB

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
        return (
            "{ "
            + ", ".join(
                f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items() if v is not None
            )
            + " }"
        )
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
    LOG.info(
        "credentials moved to %s; %s now uses the stub",
        secrets._secret_backend_name(),
        path,
    )
    return True
