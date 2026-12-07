#!/usr/bin/env python3
"""Tests for nekoBT API fetching and HTTP retry behavior."""

from __future__ import annotations

import http.client
import http.server
import json
import sys
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nekopull  # noqa: E402
from nekopull import ClientConfig, ClientError, Transmission, api as nekopull_api  # noqa: E402
from tests.helpers import EPISODES, ITEM, make_release  # noqa: E402


class FetchTest(unittest.TestCase):
    def _call(self, payload: dict | None = None, **kwargs):
        captured = {}

        def fake_get(url, **options):
            captured["url"] = url
            captured["headers"] = options.get("headers") or {}
            return json.dumps(
                payload
                or {"data": {"results": [ITEM], "media": {"episodes": list(EPISODES.values())}}}
            ).encode()

        original = nekopull_api.http_get
        nekopull_api.http_get = fake_get
        try:
            releases = nekopull.fetch_releases("key", "s1477", **kwargs)
        finally:
            nekopull_api.http_get = original
        query = {
            key: value[0]
            for key, value in urllib.parse.parse_qs(
                urllib.parse.urlparse(captured["url"]).query
            ).items()
        }
        return releases, query, captured["headers"]

    def test_episodes_resolved_from_the_media_map(self):
        releases, query, headers = self._call()
        self.assertEqual(query["media_id"], "s1477")
        self.assertEqual(query["sort_by"], "latest")
        self.assertEqual(query["batch"], "false")
        self.assertEqual(headers["Cookie"], "ssid=key")
        self.assertEqual((releases[0].season, releases[0].episode), (3, 7))

    def test_filters_are_sent_to_the_api(self):
        _, query, _ = self._call(levels=[2, 3], codecs=["h265", "av1"], video_types=["web_dl"])
        self.assertEqual(query["levels"], "2,3")
        self.assertEqual(query["video_codec"], "2,3")
        self.assertEqual(query["video_type"], "9")

    def test_private_magnet_is_configurable(self):
        _, _, _ = self._call()
        releases, _, _ = self._call(private_magnet=False)
        self.assertEqual(releases[0].magnet, "magnet:?xt=urn:btih:public")

    def test_allow_batch_drops_the_batch_filter(self):
        _, query, _ = self._call(allow_batch=True)
        self.assertNotIn("batch", query)

    def test_no_filters_means_no_extra_params(self):
        _, query, _ = self._call()
        self.assertNotIn("levels", query)
        self.assertNotIn("video_codec", query)
        self.assertNotIn("video_type", query)

    def test_api_error_is_reported(self):
        with self.assertRaises(nekopull.NekobtError):
            self._call({"error": True, "message": "nope"})

    def test_anonymous_requests_carry_no_cookie(self):
        captured = {}

        def fake_get(url, **options):
            captured["headers"] = options.get("headers") or {}
            return b'{"data": {"results": [], "media": {"episodes": []}}}'

        with mock.patch("nekopull.api.http_get", fake_get):
            nekopull.fetch_releases("", "s1")
        self.assertEqual(captured["headers"], {})

    def test_fetch_pages_until_a_short_page(self):
        seen_offsets = []

        def fake_page(apikey, media_id, **options):
            seen_offsets.append(options["offset"])
            if options["offset"] == 0:
                return "Title", [make_release(season=3, episode=2), make_release(season=3, episode=1)]
            return "Title", [make_release(season=2, episode=5)]

        with mock.patch("nekopull.api._fetch_page", side_effect=fake_page):
            releases, title = nekopull.fetch_feed("k", "s1", limit=2)
        self.assertEqual(seen_offsets, [0, 2])
        self.assertEqual(len(releases), 3)
        self.assertEqual(title, "Title")

    def test_fetch_stops_at_an_upload_older_than_the_last_poll(self):
        seen_offsets = []

        def fake_page(apikey, media_id, **options):
            seen_offsets.append(options["offset"])
            return "Title", [
                make_release(season=1, episode=5, uploaded_at=2000),
                make_release(season=1, episode=4, uploaded_at=1000),
            ]

        with mock.patch("nekopull.api._fetch_page", side_effect=fake_page):
            releases, _ = nekopull.fetch_feed("k", "s1", limit=2, since=1500)
        self.assertEqual(seen_offsets, [0])
        self.assertEqual(len(releases), 2)

    def test_fetch_keeps_paging_while_uploads_are_newer_than_the_marker(self):
        seen_offsets = []

        def fake_page(apikey, media_id, **options):
            seen_offsets.append(options["offset"])
            if options["offset"] == 0:
                return "Title", [
                    make_release(season=3, episode=9, uploaded_at=3000),
                    make_release(season=3, episode=8, uploaded_at=2500),
                ]
            return "Title", []

        with mock.patch("nekopull.api._fetch_page", side_effect=fake_page):
            nekopull.fetch_feed("k", "s1", limit=2, since=2000)
        self.assertEqual(seen_offsets, [0, 2])

    def test_fetch_preserves_page1_title_when_later_page_omits_or_empties_title(self):
        def fake_page_none(apikey, media_id, **options):
            if options["offset"] == 0:
                return "  Page One Title  ", [
                    make_release(season=1, episode=2, uploaded_at=3000),
                    make_release(season=1, episode=1, uploaded_at=2500),
                ]
            return None, [make_release(season=1, episode=0, uploaded_at=2400)]

        with mock.patch("nekopull.api._fetch_page", side_effect=fake_page_none):
            releases, title = nekopull.fetch_feed("k", "s1", limit=2)
        self.assertEqual(len(releases), 3)
        self.assertEqual(title, "Page One Title")

        def fake_page_blank(apikey, media_id, **options):
            if options["offset"] == 0:
                return "First Title", [
                    make_release(season=1, episode=2, uploaded_at=3000),
                    make_release(season=1, episode=1, uploaded_at=2500),
                ]
            return "   ", []

        with mock.patch("nekopull.api._fetch_page", side_effect=fake_page_blank):
            _, title2 = nekopull.fetch_feed("k", "s1", limit=2)
        self.assertEqual(title2, "First Title")

        with mock.patch("nekopull.api._fetch_page", return_value=("   ", [])):
            _, empty_title = nekopull.fetch_feed("k", "s1", limit=2)
        self.assertIsNone(empty_title)


class HttpTest(unittest.TestCase):
    def test_retries_after_a_429(self):
        calls = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                calls.append(1)
                if len(calls) == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "1")
                    self.end_headers()
                    return
                body = b"ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with mock.patch("nekopull.api.time.sleep"):
                body = nekopull.http_get(f"http://127.0.0.1:{server.server_address[1]}/")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(body, b"ok")
        self.assertEqual(len(calls), 2)

    def test_lookup_media(self):
        payload = '{"data": {"results": [{"id": "s1", "title": "One"}]}}'
        with mock.patch("nekopull.api.http_get", return_value=payload.encode()):
            results = nekopull.lookup_media("one")
        self.assertEqual(results[0]["id"], "s1")

    def test_lookup_media_error(self):
        with mock.patch("nekopull.api.http_get", return_value=b'{"error": true, "message": "no"}'):
            with self.assertRaises(nekopull.NekobtError):
                nekopull.lookup_media("one")

    def test_network_timeout_retries_and_final_429_does_not_sleep(self):
        sleeps: list[float] = []
        with mock.patch("nekopull.api.urllib.request.urlopen", side_effect=TimeoutError("timed out")), \
                mock.patch("nekopull.api.time.sleep", side_effect=sleeps.append):
            with self.assertRaises(nekopull.NekobtError):
                nekopull.http_get("https://example.invalid/", attempts=2)
        self.assertEqual(len(sleeps), 1)

        sleeps.clear()
        hdrs = http.client.HTTPMessage()
        hdrs["Retry-After"] = "5"
        err = urllib.error.HTTPError("https://example.invalid/", 429, "Too Many Requests", hdrs, None)
        with mock.patch("nekopull.api.urllib.request.urlopen", side_effect=err), \
                mock.patch("nekopull.api.time.sleep", side_effect=sleeps.append):
            with self.assertRaises(nekopull.NekobtError):
                nekopull.http_get("https://example.invalid/", attempts=1)
        self.assertEqual(sleeps, [])

        client = Transmission(ClientConfig())
        with mock.patch("nekopull.clients.urllib.request.urlopen", side_effect=TimeoutError("rpc timeout")):
            with self.assertRaises(ClientError):
                client.version()


if __name__ == "__main__":
    unittest.main()
