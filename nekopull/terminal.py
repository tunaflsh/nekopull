"""Terminal capability detection, OSC 8 hyperlinks, and column alignment helpers."""

from __future__ import annotations

import os
import re
import sys
import unicodedata
import urllib.parse

from .constants import MEDIA_URL

_INLINE_WS = re.compile(r"[\t\r\n]+")
_ZERO_WIDTH_CATEGORIES = frozenset({"Mn", "Me", "Cf", "Cc"})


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


def _format_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(item) for item in value) if value else "[]"
    if isinstance(value, tuple) and len(value) == 2:
        return f"S{value[0]:02d}" if value[1] == 0 else f"S{value[0]:02d}E{value[1]:02d}"
    return str(value)


def _format_media_line(
    media_id: str | None,
    year,
    title: str,
    *,
    links: bool,
    id_width: int = 8,
) -> str:
    mid = _sanitize_inline(str(media_id)) if media_id else "?"
    pad = " " * max(0, id_width - display_width(mid))
    year_str = str(year).strip() if year not in (None, "") else "????"
    clean_title = _sanitize_inline(title)
    text = f"{mid}  {year_str:<4}  {clean_title}" if clean_title else f"{mid}  {year_str:<4}"
    url = f"{MEDIA_URL}/{urllib.parse.quote(mid)}" if media_id else ""
    return f"{pad}{_terminal_link(text, url, enabled=links)}"
