#!/usr/bin/env python3
"""Tests for the Transmission RPC torrent client."""

from __future__ import annotations

import http.server
import sys
import threading
import unittest
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from nekopull import ClientConfig, ClientError, Transmission  # noqa: E402
from tests.helpers import MAGNET, _TransmissionHandler  # noqa: E402


class TransmissionTest(unittest.TestCase):
    def setUp(self):
        _TransmissionHandler.calls = 0
        _TransmissionHandler.requests = []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), _TransmissionHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.config = ClientConfig(url=f"http://127.0.0.1:{port}/transmission/rpc")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_session_handshake_and_add(self):
        client = Transmission(self.config)
        self.assertEqual(client.version(), "4.0.6")
        self.assertEqual(client.add(MAGNET, tags=["show"]), "added")
        self.assertNotIn("download-dir", _TransmissionHandler.requests[-1]["arguments"])

    def test_default_download_dir_is_cached(self):
        client = Transmission(self.config)
        self.assertEqual(client.default_download_dir(), "/downloads")
        self.assertEqual(client.default_download_dir(), "/downloads")
        session_gets = [r for r in _TransmissionHandler.requests if r["method"] == "session-get"]
        self.assertEqual(len(session_gets), 1)

    def test_add_download_dir_precedence(self):
        client = Transmission(ClientConfig(url=self.config.url, download_dir="/tv"))
        self.assertEqual(client.add(MAGNET, tags=["show"]), "added")
        self.assertEqual(_TransmissionHandler.requests[-1]["arguments"]["download-dir"], "/tv")
        self.assertEqual(client.add(MAGNET, tags=["show"], download_dir="/tv/Custom"), "added")
        self.assertEqual(
            _TransmissionHandler.requests[-1]["arguments"]["download-dir"], "/tv/Custom"
        )

    def test_unreachable(self):
        client = Transmission(ClientConfig(url="http://127.0.0.1:1/transmission/rpc"))
        with self.assertRaises(ClientError):
            client.version()


if __name__ == "__main__":
    unittest.main()
