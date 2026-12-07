"""Shared constants, URLs, default paths, and site enum tables."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

__version__ = "1.0.0"

LOG = logging.getLogger("nekopull")

JSON_SEARCH_URL = "https://nekobt.to/api/v1/torrents/search"
MEDIA_URL = "https://nekobt.to/media"
GROUPS_URL = "https://nekobt.to/groups"
TORRENT_URL = "https://nekobt.to/torrents"
WEB_SEARCH_URL = "https://nekobt.to/search"
MEDIA_SEARCH_URL = "https://nekobt.to/api/v1/media/search"
ME_URL = "https://nekobt.to/api/v1/users/@me"

# A safety net, not a real limit: a long show with many groups can need a few
# dozen pages. With a poll marker a normal poll fetches one.
_MAX_PAGES = 200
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


DEFAULT_CLIENT_TYPE = "transmission"
DEFAULT_CLIENT_URL = "http://127.0.0.1:9091/transmission/rpc"
SECRET_SERVICE = "nekopull"
SECRET_APIKEY = "apikey"
SECRET_STUB = "keyring"
_SECRET_STUBS = frozenset({SECRET_STUB, "libsecret"})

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
_CODECS = set(_CODEC_IDS)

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

_RESOLUTIONS = ("2160p", "1440p", "1080p", "720p", "576p", "480p")

# nekoBT's own language list, taken from the site's frontend bundle. Regional
# variants are separate codes; a bare code matches its variants ("fr" accepts
# "fr-fr"), but "en" does not accept "enm" (English (Weeb)).
_LANGUAGES = frozenset(
    """ja en enm af sq ar eu bn bs bg my yue ca kw hr cs da nl eo et fi fil gd gl
    ka de el gu he hi hu is id ga it jv kn kk ko la lv lt mk ms ml mt zh mr mn
    ne no fa pl pa ro ru sr si sk sl sv ta te th tr uk ur vi zxx zh-hans
    zh-hant fr-fr fr-ca pt-pt pt-br es-es es-419""".split()
)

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
