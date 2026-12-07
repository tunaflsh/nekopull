"""Argument parser, terminal formatting helpers, logging setup, and CLI entrypoint."""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import re
import sys
import unicodedata
from pathlib import Path

from . import __version__, completions, config as cfg_mod
from .api import NekobtError
from .config import CONFIG_PATH, ConfigError, _SHOW_EDITABLE_KEYS

LOG = logging.getLogger("nekopull")
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 3

_INLINE_WS = re.compile(r"[\t\r\n]+")
_ZERO_WIDTH_CATEGORIES = frozenset({"Mn", "Me", "Cf", "Cc"})


def _default_log_path() -> Path:
    return cfg_mod._default_state_path().with_name("nekopull.log")


def _sanitize_inline(text: str) -> str:
    """Collapse embedded tabs/newlines so single-line table/TSV cells stay intact."""
    return _INLINE_WS.sub(" ", text).strip()


def display_width(text: str) -> int:
    """Return the visual terminal column width of a plain string."""
    width = 0
    join_next = False
    for ch in text:
        if ch == "\u200d":
            join_next = True
            continue
        code = ord(ch)
        if (
            unicodedata.combining(ch)
            or unicodedata.category(ch) in _ZERO_WIDTH_CATEGORIES
            or 0x1160 <= code <= 0x11FF
            or 0xD7B0 <= code <= 0xD7FF
        ):
            continue
        if join_next:
            join_next = False
            continue
        width += 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1
    return width


def _pad_right(text: str, width: int) -> str:
    """Return spaces needed to pad ``text`` on the right to ``width`` columns."""
    return " " * max(0, width - display_width(text))


def _is_tty(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def _supports_hyperlinks(stream=None) -> bool:
    if not _is_tty(stream):
        return False
    if sys.platform == "win32":
        return bool(
            os.environ.get("WT_SESSION")
            or os.environ.get("TERM_PROGRAM")
            or os.environ.get("TERM")
        )
    return os.environ.get("TERM") != "dumb"


def _terminal_link(text: str, url: str, *, enabled: bool | None = None) -> str:
    if enabled is None:
        enabled = _supports_hyperlinks()
    if not enabled or not url:
        return text
    return f"\x1b]8;;{url}\x1b\\{text}\x1b]8;;\x1b\\"


def _int_at_least(minimum: int):
    def _parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"invalid integer: {value!r}") from None
        if number < minimum:
            raise argparse.ArgumentTypeError(f"must be >= {minimum}")
        return number

    return _parse


_non_negative_int = _int_at_least(0)
_positive_int = _int_at_least(1)


def _add_show_option_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument(
        "--title",
        default=None,
        help="decorative display title (on add, overrides automatic nekoBT title lookup)",
    )
    subparser.add_argument(
        "--begin", default=None, help="first episode to pull (e.g. S03, S03E07, or 55)"
    )
    subparser.add_argument(
        "--levels",
        action="append",
        metavar="N",
        help="sub levels 0-3 (0=official..3=fansub; comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--codec", action="append", metavar="CODEC", help="codecs (comma-separated or repeatable)"
    )
    subparser.add_argument(
        "--type",
        dest="video_type",
        action="append",
        metavar="TYPE",
        help="release types (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--resolutions",
        action="append",
        metavar="RES",
        help="resolutions (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--groups",
        action="append",
        metavar="NAME",
        help="preferred release groups in priority order, not a filter (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--audio",
        action="append",
        metavar="LANG",
        help="audio languages that must all be present (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--subs",
        action="append",
        metavar="LANG",
        help="subtitle languages, matching any (comma-separated or repeatable)",
    )
    subparser.add_argument(
        "--hardsub", action=argparse.BooleanOptionalAction, default=None, help="allow/forbid hardsubs"
    )
    subparser.add_argument(
        "--mtl", action=argparse.BooleanOptionalAction, default=None, help="allow/forbid machine TL"
    )
    subparser.add_argument(
        "--otl",
        action=argparse.BooleanOptionalAction,
        default=None,
        help='allow/forbid "original translation" subtitles',
    )
    subparser.add_argument(
        "--batch",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="allow/forbid season batches",
    )
    subparser.add_argument(
        "--private-magnet",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="request private/passkeyed magnets",
    )
    subparser.add_argument(
        "--subdir", default=None, help="subfolder policy: true, false, or custom folder name"
    )
    subparser.add_argument("--dry-run", action="store_true", help="report without rewriting config")


def build_parser() -> argparse.ArgumentParser:
    from .commands import (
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

    parser = argparse.ArgumentParser(
        prog="nekopull", description="Watch nekoBT for new episodes of the shows you follow."
    )
    parser.add_argument(
        "--config", type=Path, default=CONFIG_PATH, metavar="PATH", help="path to config.toml"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="write rotating logs to PATH (auto-enabled when running without a console)",
    )
    parser.add_argument(
        "--log-backups",
        type=_non_negative_int,
        default=LOG_BACKUPS,
        metavar="N",
        help=f"number of rotated log files to keep (default {LOG_BACKUPS})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="poll configured shows")
    run.add_argument(
        "shows",
        nargs="*",
        metavar="MEDIA_ID",
        help="only poll these show id(s) (default: all configured shows)",
    )
    run.add_argument("--dry-run", action="store_true", help="report without adding anything")
    run.set_defaults(func=command_run)

    lookup = subparsers.add_parser("lookup", help="resolve a title to show ids, groups, and episodes")
    lookup.add_argument(
        "query", nargs="+", metavar="QUERY", help="show title or media id (e.g. s462)"
    )
    lookup.add_argument(
        "--limit",
        type=_positive_int,
        default=10,
        metavar="N",
        help="maximum results (>= 1, default 10)",
    )
    lookup.add_argument(
        "--group",
        metavar="NAME",
        help="list episodes released by a specific group (name, tag, or id)",
    )
    lookup.add_argument(
        "--episodes", action="store_true", help="list available episodes for matching show(s)"
    )
    lookup.set_defaults(
        func=lambda config, options: command_lookup(options, apikey=config.apikey if config else "")
    )

    listing = subparsers.add_parser(
        "list", help="print configured shows, or recorded episodes for one show"
    )
    listing.add_argument(
        "media_id",
        nargs="?",
        metavar="MEDIA_ID",
        help="print recorded episodes and packs of this show",
    )
    listing.set_defaults(func=command_list)

    add = subparsers.add_parser("add", help="add show(s) to config.toml")
    add.add_argument("shows", nargs="+", metavar="MEDIA_ID", help="show id(s) to add (e.g. s1539)")
    _add_show_option_args(add)
    add.set_defaults(func=command_add)

    remove = subparsers.add_parser("remove", help="remove show(s) from config.toml")
    remove.add_argument("shows", nargs="+", metavar="MEDIA_ID", help="show ids to remove")
    remove.add_argument(
        "--forget",
        action="store_true",
        help="also forget recorded episodes and poll time from state",
    )
    remove.add_argument(
        "--dry-run", action="store_true", help="report without changing config or state"
    )
    remove.set_defaults(func=command_remove)

    edit = subparsers.add_parser("edit", help="update configured show(s)' title or overrides")
    edit.add_argument("shows", nargs="*", metavar="MEDIA_ID", help="show id(s) to update")
    edit.add_argument(
        "--all", dest="all_shows", action="store_true", help="update every configured show"
    )
    edit.add_argument(
        "--fetch-title",
        action="store_true",
        help="look up the show's title from nekoBT and store it in `title`",
    )
    _add_show_option_args(edit)
    edit.add_argument(
        "--unset",
        action="append",
        metavar="KEY",
        help=(
            "remove option(s) from each target [[show]] entry "
            "(comma-separated or repeatable; keys: "
            + ", ".join(sorted(_SHOW_EDITABLE_KEYS))
            + "; private-magnet also accepted)"
        ),
    )
    edit.set_defaults(func=command_edit)

    forget = subparsers.add_parser(
        "forget",
        help="drop the record of which releases were added, so the next poll offers them again",
    )
    forget.add_argument("shows", nargs="+", metavar="MEDIA_ID", help="show ids to forget")
    forget.add_argument(
        "--episode",
        action="append",
        metavar="SPEC",
        help="forget one recorded episode or pack spec, e.g. S03E09, S04E01-E16, S04 (repeatable)",
    )
    forget.add_argument("--dry-run", action="store_true", help="report without changing state")
    forget.set_defaults(func=command_forget)

    daemon = subparsers.add_parser(
        "daemon", help="poll continuously, resolving credentials only once"
    )
    daemon.add_argument(
        "--interval",
        default=None,
        help="override the config interval, e.g. 30m, 6h, 1d",
    )
    daemon.add_argument("--dry-run", action="store_true", help="report without adding anything")
    daemon.set_defaults(func=command_daemon)

    verify = subparsers.add_parser("verify", help="check the API key, nekoBT and the client")
    verify.set_defaults(func=lambda config, options: command_verify(config, options.config))

    completion = subparsers.add_parser("completion", help="print a shell completion script")
    completion.add_argument(
        "shell",
        choices=["bash", "zsh", "powershell"],
        help="target shell (bash, zsh, or powershell)",
    )
    completion.set_defaults(func=completions.command_completion)
    return parser


def _configure_logging(
    *,
    verbose: bool,
    log_file: Path | None,
    log_backups: int,
) -> logging.Handler | None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = []
    file_handler: logging.Handler | None = None
    if sys.stderr is not None:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        handlers.append(stderr_handler)
    target = (
        log_file.expanduser()
        if log_file is not None
        else (_default_log_path() if sys.stderr is None else None)
    )
    if target is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            target,
            maxBytes=LOG_MAX_BYTES,
            backupCount=log_backups,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        handlers.append(file_handler)
    logging.basicConfig(level=level, handlers=handlers, force=True)
    return file_handler


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    try:
        file_handler = _configure_logging(
            verbose=options.verbose,
            log_file=options.log_file,
            log_backups=options.log_backups,
        )
    except OSError as exc:
        if sys.stderr is not None:
            print(f"error: cannot open log file: {exc}", file=sys.stderr)
        return 2
    try:
        migrate = options.command in {"run", "verify"} and not getattr(options, "dry_run", False)
        # Resolve secrets only where they are used: `list`, `add`, `remove`,
        # `edit` and a dry run must not block on a locked keyring.
        resolve = options.command in {"verify", "daemon"} or (
            options.command == "run" and not getattr(options, "dry_run", False)
        )
        if options.command in {"add", "remove", "edit"}:
            config = None
        else:
            allow_empty = options.command in {
                "daemon",
                "verify",
                "list",
                "forget",
                "lookup",
                "completion",
            }
            try:
                config = cfg_mod.load_config(
                    options.config,
                    migrate=migrate,
                    resolve=resolve,
                    allow_empty_shows=allow_empty,
                )
            except ConfigError as exc:
                if options.command in {"lookup", "completion"}:
                    config = None  # neither needs a config file
                else:
                    LOG.error("%s", exc)
                    return 2
        try:
            return options.func(config, options)
        except (ConfigError, NekobtError) as exc:
            LOG.error("%s", exc)
            return 2
        except KeyboardInterrupt:
            return 130
        except Exception:
            if file_handler is not None:
                LOG.exception("unhandled error")
                return 2
            raise
    finally:
        if file_handler is not None:
            logging.getLogger().removeHandler(file_handler)
            file_handler.close()
