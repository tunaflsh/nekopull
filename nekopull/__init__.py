"""Watch nekoBT for new episodes of the shows you follow."""

from __future__ import annotations

import logging

__version__ = "1.1.1"
LOG = logging.getLogger("nekopull")

from .api import (  # noqa: E402
    GROUPS_URL,
    JSON_SEARCH_URL,
    ME_URL,
    MEDIA_SEARCH_URL,
    MEDIA_URL,
    TORRENT_URL,
    USER_AGENT,
    WEB_SEARCH_URL,
    NekobtError,
    api_key_valid,
    fetch_feed,
    fetch_releases,
    http_get,
    lookup_media,
    media_info,
    media_title,
)
from .cli import LOG_BACKUPS, LOG_MAX_BYTES, build_parser, main  # noqa: E402
from .clients import (  # noqa: E402
    CLIENTS,
    DEFAULT_CLIENT_TYPE,
    DEFAULT_CLIENT_URL,
    ClientConfig,
    ClientError,
    TorrentClient,
    Transmission,
    make_client,
)
from .commands import (  # noqa: E402
    command_add,
    command_daemon,
    command_edit,
    command_forget,
    command_list,
    command_lookup,
    command_remove,
    command_run,
    command_verify,
)
from .completions import command_completion  # noqa: E402
from .config import (  # noqa: E402
    CONFIG_PATH,
    STATE_PATH,
    Config,
    ConfigError,
    Defaults,
    Show,
    load_config,
)
from .parsing import Release, parse_episode, release_from_item, split_tags  # noqa: E402
from .secrets import (  # noqa: E402
    SECRET_APIKEY,
    SECRET_SERVICE,
    SECRET_STUB,
    read_secret,
    secret_store_available,
    secret_tool_available,
    store_secret,
)
from .selection import passes_filters, rank, select  # noqa: E402
from .state import State  # noqa: E402

__all__ = [
    "CLIENTS",
    "CONFIG_PATH",
    "DEFAULT_CLIENT_TYPE",
    "DEFAULT_CLIENT_URL",
    "GROUPS_URL",
    "JSON_SEARCH_URL",
    "LOG",
    "LOG_BACKUPS",
    "LOG_MAX_BYTES",
    "MEDIA_SEARCH_URL",
    "MEDIA_URL",
    "ME_URL",
    "SECRET_APIKEY",
    "SECRET_SERVICE",
    "SECRET_STUB",
    "STATE_PATH",
    "TORRENT_URL",
    "USER_AGENT",
    "WEB_SEARCH_URL",
    "ClientConfig",
    "ClientError",
    "Config",
    "ConfigError",
    "Defaults",
    "NekobtError",
    "Release",
    "Show",
    "State",
    "TorrentClient",
    "Transmission",
    "__version__",
    "api_key_valid",
    "build_parser",
    "command_add",
    "command_completion",
    "command_daemon",
    "command_edit",
    "command_forget",
    "command_list",
    "command_lookup",
    "command_remove",
    "command_run",
    "command_verify",
    "fetch_feed",
    "fetch_releases",
    "http_get",
    "load_config",
    "lookup_media",
    "main",
    "make_client",
    "media_info",
    "media_title",
    "parse_episode",
    "passes_filters",
    "rank",
    "read_secret",
    "release_from_item",
    "secret_store_available",
    "secret_tool_available",
    "select",
    "split_tags",
    "store_secret",
]
