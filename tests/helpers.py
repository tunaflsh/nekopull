"""Shared fixtures and helpers for the nekopull test suite."""

from __future__ import annotations

import http.server
import json
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nekopull import Config, Release, load_config  # noqa: E402

HASH = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=x"

EPISODES = {
    "546146": {
        "id": 546146,
        "season": 3,
        "episode": 7,
        "absolute": 55,
        "airDateUtc": "2026-11-13T14:00:00Z",
    },
    "546147": {
        "id": 546147,
        "season": 3,
        "episode": 6,
        "absolute": 54,
        "airDateUtc": "2026-11-06T14:00:00Z",
    },
    "546148": {"id": 546148, "season": 3, "episode": 8, "absolute": 56, "airDateUtc": None},
}

ITEM = {
    "id": 15262011588621,
    "title": "[Anarchy] Kusuriya no Hitorigoto - 55 (WEB 1080p).mkv",
    "media_id": "s1477",
    "media_episode_ids": ["546146"],
    "level": 3,
    "video_codec": 2,
    "video_type": 8,
    "batch": False,
    "filesize": "2416879361",
    "infohash": HASH,
    "magnet": "magnet:?xt=urn:btih:public",
    "private_magnet": "magnet:?xt=urn:btih:private",
    "groups": [{"name": "anarchy subs", "display_name": "Anarchy Subs"}],
}


def make_release(**kwargs) -> Release:
    defaults = {
        "title": "Show S01E01 1080p",
        "magnet": MAGNET,
        "infohash": HASH,
        "size": 100,
        "level": 0,
        "resolution": "1080p",
        "codec": "h264",
        "video_type": "web_dl",
        "group": "show",
        "season": 1,
        "episode": 1,
        "batch": False,
        "uploaded_at": 1_000,
    }
    defaults.update(kwargs)
    return Release(**defaults)


def write_config(tmp: str | Path, body: str) -> Path:
    path = Path(tmp) / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


def state_config(
    tmp: str | Path,
    shows: str = '[[show]]\nmedia_id = "s1"\n',
    *,
    allow_empty_shows: bool = False,
) -> Config:
    body = f'apikey = "k"\nstate_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n' + shows
    return load_config(write_config(tmp, body), migrate=False, allow_empty_shows=allow_empty_shows)


class _TransmissionHandler(http.server.BaseHTTPRequestHandler):
    calls = 0
    requests: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body_bytes = self.rfile.read(length) if length else b""
        type(self).calls += 1
        if type(self).calls == 1:
            self.send_response(409)
            self.send_header("X-Transmission-Session-Id", "session-1")
            self.end_headers()
            return
        payload = json.loads(body_bytes)
        type(self).requests.append(payload)
        if payload["method"] == "session-get":
            body = {
                "result": "success",
                "arguments": {"version": "4.0.6", "download-dir": "/downloads"},
            }
        else:
            body = {"result": "success", "arguments": {"torrent-added": {"id": 1}}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass
