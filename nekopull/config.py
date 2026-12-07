"""Configuration models, parsing, validation, credential loading, and TOML I/O."""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomlkit
import tomlkit.exceptions

from . import clients, parsing, secrets
from .clients import DEFAULT_CLIENT_TYPE, DEFAULT_CLIENT_URL, ClientConfig
from .parsing import _CODECS, _LANGUAGES, _VIDEO_TYPES
from .secrets import SECRET_APIKEY, SECRET_SERVICE, SECRET_STUB, _SECRET_STUBS

LOG = logging.getLogger("nekopull")


class ConfigError(RuntimeError):
    """Raised when config.toml is unusable."""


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
    begin: tuple[int, int] | int | None = None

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
_CLIENT_KEYS = {"type", "url", "username", "password", "download_dir"}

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

_INTERVAL = re.compile(r"^\s*(\d+)\s*([smhd])\s*$")
_INTERVAL_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

_BEGIN_SEASON = re.compile(r"(?i)^\s*S(\d{1,2})(?:E(\d{1,3}))?\s*$")
_BEGIN_ABSOLUTE = re.compile(r"^\s*(\d{1,4})\s*$")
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


def _parse_interval(value: str) -> int:
    match = _INTERVAL.match(str(value))
    if not match:
        raise ConfigError(f"interval must look like 30m, 1h or 1d (got {value!r})")
    amount = int(match.group(1))
    if amount <= 0:
        raise ConfigError(f"interval must be greater than zero (got {value!r})")
    return amount * _INTERVAL_SECONDS[match.group(2)]


def _language_matches(have, want: str) -> bool:
    """Whether a configured code is present; a bare code accepts its variants."""
    if not have:
        return False
    if want in have:
        return True
    return "-" not in want and any(code.startswith(want + "-") for code in have)


def _as_list(value) -> list:
    return list(value) if isinstance(value, (list, tuple)) else [value]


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
    requested = [parsing._slug(item) for item in raw_items]
    by_slug = {parsing._slug(name): name for name in _VIDEO_TYPES}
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


def _safe_subdir_name(title: str, fallback: str) -> str:
    """Turn a show title into a safe single-segment folder name."""
    cleaned = _UNSAFE_DIR_CHARS.sub(" ", title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if (
        not cleaned
        or cleaned in {".", ".."}
        or cleaned.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
    ):
        return fallback
    return cleaned


def _subdir_value(path: Path, where: str, value) -> bool | str | None:
    """Parse ``subdir`` on a show: boolean or safe relative folder name."""
    if value is None or isinstance(value, bool):
        return value
    if not isinstance(value, str):
        raise ConfigError(
            f"{path}: {where} `subdir` must be true, false, or a relative folder name"
        )
    text = value.strip()
    if not text or "\x00" in text or "\\" in text:
        raise ConfigError(f"{path}: {where} `subdir` must be a non-empty relative folder name")
    if text.startswith("/"):
        raise ConfigError(f"{path}: {where} `subdir` must be relative, not an absolute path")
    parts = [part.strip() for part in text.split("/") if part.strip()]
    if not parts or any(part in {".", ".."} for part in parts):
        raise ConfigError(f"{path}: {where} `subdir` must not contain '.' or '..' segments")
    for part in parts:
        if (
            ":" in part
            or part.endswith(".")
            or part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
        ):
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
    if not isinstance(client_type, str) or client_type not in clients.CLIENTS:
        raise ConfigError(
            f"{path}: unsupported client `{client_type}`"
            f" (known: {', '.join(sorted(clients.CLIENTS))})"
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
        f"config not found: {path}"
        " (run `nekopull add <media_id>` to create one, or copy config.example.toml)"
    )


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
        stored = secrets.read_secret(name)
        if stored is not None:
            if cache is not None:
                cache[name] = stored
            return stored
        raise ConfigError(
            f"{path}: no {name} in {secrets._secret_backend_name()}."
            f' Put it back as {key} = "..." and nekopull will store it for you.'
        )
    if stash and secrets.store_secret(name, value):
        stubbed.append(key)
    if cache is not None:
        cache[name] = value
    return value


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

    stash = migrate and secrets.secret_store_available()
    cached_secrets = {} if cache is None else cache
    stubbed: list[str] = []
    apikey = _credential(
        path,
        raw,
        "apikey",
        "apikey",
        stash=stash,
        stubbed=stubbed,
        cache=cached_secrets,
        resolve=resolve,
    )
    backend = secrets._secret_backend_name()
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
            cache=cached_secrets,
            resolve=resolve,
        ),
        password=_credential(
            path,
            client_raw,
            "password",
            "client-password",
            stash=stash,
            stubbed=stubbed,
            cache=cached_secrets,
            resolve=resolve,
        ),
        download_dir=download_dir,
    )
    if stubbed and not _stub_config(path, stubbed):
        raise ConfigError(
            f"{path}: stored credentials in {secrets._secret_backend_name()}"
            " but could not rewrite the file; replace them with the stub by hand"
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


def _ordered_keys(table: dict, preferred: tuple[str, ...]) -> list[str]:
    seen = [key for key in preferred if key in table]
    rest = sorted(key for key in table if key not in preferred)
    return [*seen, *rest]


def _build_toml_document(raw: dict) -> tomlkit.TOMLDocument:
    doc = tomlkit.document()
    scalar_keys = [
        key
        for key in _ordered_keys(raw, _TOP_SCALAR_ORDER)
        if key not in {"client", "defaults", "show"} and not isinstance(raw[key], dict)
    ]
    for key in scalar_keys:
        if raw[key] is not None:
            doc[key] = raw[key]

    for section, preferred in (("client", _CLIENT_KEY_ORDER), ("defaults", _DEFAULTS_KEY_ORDER)):
        table = raw.get(section)
        if isinstance(table, dict):
            tbl = tomlkit.table()
            for key in _ordered_keys(table, preferred):
                if table[key] is not None:
                    tbl[key] = table[key]
            doc[section] = tbl

    for key in sorted(raw):
        if key not in {"client", "defaults", "show"} and isinstance(raw[key], dict):
            tbl = tomlkit.table()
            for subkey in sorted(raw[key]):
                if raw[key][subkey] is not None:
                    tbl[subkey] = raw[key][subkey]
            doc[key] = tbl

    shows = raw.get("show")
    if isinstance(shows, list):
        aot = tomlkit.aot()
        for entry in shows:
            if isinstance(entry, dict):
                tbl = tomlkit.table()
                for key in _ordered_keys(entry, _SHOW_KEY_ORDER):
                    if entry[key] is not None:
                        tbl[key] = entry[key]
                aot.append(tbl)
        if aot:
            doc["show"] = aot
    return doc


def _dump_config_toml(raw: dict) -> str:
    """Serialize a validated config mapping or TOMLDocument with tomlkit."""
    if isinstance(raw, tomlkit.TOMLDocument):
        text = tomlkit.dumps(raw)
        return text if (not text or text.endswith("\n")) else text + "\n"
    text = tomlkit.dumps(_build_toml_document(raw))
    return text if (not text or text.endswith("\n")) else text + "\n"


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
    """Replace migrated credential values with the stub, preserving comments."""
    try:
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    except (OSError, tomlkit.exceptions.TOMLKitError) as exc:
        LOG.warning("cannot read %s to move credentials: %s", path, exc)
        return False
    for key in keys:
        if key == "apikey":
            if key not in doc:
                LOG.warning("cannot find `%s =` in %s", key, path)
                return False
            doc[key] = SECRET_STUB
        else:
            client = doc.get("client")
            if not isinstance(client, dict) or key not in client:
                LOG.warning("cannot find `[client] %s =` in %s", key, path)
                return False
            client[key] = SECRET_STUB
    try:
        _atomic_write_text(path, _dump_config_toml(doc))
    except OSError as exc:
        LOG.warning("cannot rewrite %s: %s", path, exc)
        return False
    LOG.info(
        "credentials moved to %s; %s now uses the stub",
        secrets._secret_backend_name(),
        path,
    )
    return True


def _load_raw_config(
    path: Path, *, create: bool = False
) -> tuple[tomlkit.TOMLDocument, Path]:
    path = Path(path).expanduser()
    if not path.exists():
        if not create:
            raise _missing_config_error(path)
        doc = tomlkit.document()
    else:
        try:
            doc = tomlkit.parse(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"cannot read {path}: {exc}") from None
        except tomlkit.exceptions.TOMLKitError as exc:
            raise ConfigError(f"{path}: {exc}") from None
    _, _, _, _, _, _, state_path, _ = _parse_config_dict(
        doc.unwrap(), path, allow_empty_shows=True
    )
    return doc, state_path
