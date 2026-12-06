#!/usr/bin/env python3
"""Tests for nekopull. Run with: python3 -m unittest discover -s tests -v"""

from __future__ import annotations

import contextlib
import argparse
import ctypes
import http.client
import http.server
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nekopull  # noqa: E402
from nekopull import (  # noqa: E402
    ClientConfig,
    ClientError,
    ConfigError,
    Defaults,
    Release,
    Show,
    State,
    Transmission,
    load_config,
    make_client,
    parse_episode,
    passes_filters,
    rank,
    release_from_item,
    select,
    split_tags,
)

HASH = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HASH}&dn=x"

EPISODES = {
    "546146": {
        "id": 546146, "season": 3, "episode": 7, "absolute": 55,
        "airDateUtc": "2026-11-13T14:00:00Z",
    },
    "546147": {
        "id": 546147, "season": 3, "episode": 6, "absolute": 54,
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


class EpisodeFallbackTest(unittest.TestCase):
    """Title parsing is now only a fallback for torrents without episode ids."""

    def test_sxxeyy(self):
        self.assertEqual(parse_episode("Show S01E12 Title 1080p"), (1, 12, False))
        self.assertEqual(parse_episode("Show s2e05 MULTi AAC2.0"), (2, 5, False))

    def test_dash_number(self):
        self.assertEqual(
            parse_episode("[Erai-raws] Tensei Goblin dakedo Shitsumon Aru - 08 [1080p]"),
            (0, 8, False),
        )

    def test_explicit_prefix(self):
        self.assertEqual(parse_episode("[ToonsHub] Chiikawa EP382 1080p"), (0, 382, False))

    def test_no_false_positive_on_quality(self):
        for title in ("Show 1080p H.264 AAC2.0", "Show [1080p][HEVC x265 10bit]"):
            self.assertEqual(parse_episode(title), (0, 0, False), title)


class TagParsingTest(unittest.TestCase):
    def test_fields_extracted(self):
        clean, tags = split_tags("Show - 08 [1080p] {Tags:L2;V9;C1;A=ja;S=en;}")
        self.assertEqual(clean, "Show - 08 [1080p]")
        self.assertEqual(tags, {"L": 2, "V": 9, "C": 1, "A": "ja", "S": "en"})

    def test_no_tags(self):
        clean, tags = split_tags("Show - 08 [1080p]")
        self.assertEqual(clean, "Show - 08 [1080p]")
        self.assertEqual(tags, {})


class ReleaseParsingTest(unittest.TestCase):
    def test_episode_comes_from_the_media_map(self):
        release = release_from_item(ITEM, EPISODES)
        self.assertEqual((release.season, release.episode), (3, 7))
        self.assertEqual(release.level, 3)
        self.assertEqual(release.codec, "h265")
        self.assertEqual(release.video_type, "web_encode")
        self.assertEqual(release.group, "anarchy subs")
        self.assertEqual(release.resolution, "1080p")
        self.assertEqual(release.size, 2416879361)
        self.assertFalse(release.batch)

    def test_private_magnet_preferred(self):
        self.assertEqual(
            release_from_item(ITEM, EPISODES).magnet, "magnet:?xt=urn:btih:private"
        )
        self.assertEqual(
            release_from_item(ITEM, EPISODES, private_magnet=False).magnet,
            "magnet:?xt=urn:btih:public",
        )

    def test_a_pack_maps_to_its_season(self):
        pack = dict(ITEM, media_episode_ids=["546146", "546147"], batch=True)
        release = release_from_item(pack, EPISODES)
        self.assertEqual(release.season, 3)
        self.assertEqual(release.episode, 0)
        self.assertTrue(release.batch)

    def test_fallback_resolves_an_absolute_number(self):
        orphan = dict(ITEM, media_episode_ids=[], title="[Erai-raws] Show - 54 [1080p]")
        release = release_from_item(orphan, EPISODES)
        self.assertEqual((release.season, release.episode), (3, 6))

    def test_fallback_keeps_an_explicit_season(self):
        orphan = dict(ITEM, media_episode_ids=[], title="[X] Show S02E03 1080p")
        release = release_from_item(orphan, EPISODES)
        self.assertEqual((release.season, release.episode), (2, 3))

    def test_fallback_drops_an_unknown_absolute_number(self):
        orphan = dict(ITEM, media_episode_ids=[], title="[Erai-raws] Show - 99 [1080p]")
        release = release_from_item(orphan, EPISODES)
        self.assertEqual((release.season, release.episode), (0, 0))

    def test_unknown_episode_id_is_ignored(self):
        orphan = dict(ITEM, media_episode_ids=["999"], title="Show S02E03 1080p")
        release = release_from_item(orphan, EPISODES)
        self.assertEqual((release.season, release.episode), (2, 3))

    def test_announced_episode_is_not_taken(self):
        announced = dict(ITEM, media_episode_ids=["546148"])
        self.assertFalse(release_from_item(announced, EPISODES).aired)

    def test_unmapped_episode_past_the_last_aired_is_rejected(self):
        # e.g. "S05E14" when the season only has 12 episodes
        beyond = dict(ITEM, media_episode_ids=[], title="[X] Show S03E14 1080p")
        self.assertFalse(release_from_item(beyond, EPISODES).aired)

    def test_unmapped_episode_within_aired_range_is_accepted(self):
        # the site has not mapped it yet, but it cannot be newer than what aired
        lagging = dict(ITEM, media_episode_ids=[], title="[X] Show S03E05 1080p")
        self.assertTrue(release_from_item(lagging, EPISODES).aired)

    def test_unmapped_absolute_number_must_be_known(self):
        unknown = dict(ITEM, media_episode_ids=[], title="[X] Show - 99 [1080p]")
        self.assertFalse(release_from_item(unknown, EPISODES).aired)

    def test_anonymous_release_has_no_group(self):
        self.assertIsNone(release_from_item(dict(ITEM, groups=[]), EPISODES).group)

    def test_episode_source_tracks_how_episode_was_resolved(self):
        mapped = release_from_item(ITEM, EPISODES)
        self.assertEqual(mapped.episode_source, "mapped")
        self.assertEqual(mapped.url, "https://nekobt.to/torrents/15262011588621")
        without_id = release_from_item({k: v for k, v in ITEM.items() if k != "id"}, EPISODES)
        self.assertEqual(without_id.url, "")
        pack = dict(ITEM, media_episode_ids=["546146", "546147"], batch=True)
        self.assertEqual(release_from_item(pack, EPISODES).episode_source, "pack")
        orphan = dict(ITEM, media_episode_ids=[], title="Show S02E03 1080p")
        self.assertEqual(release_from_item(orphan, EPISODES).episode_source, "title")
        unnumbered = dict(ITEM, media_episode_ids=[], title="Show 1080p")
        self.assertEqual(release_from_item(unnumbered, EPISODES).episode_source, "")


class FilterTest(unittest.TestCase):
    def setUp(self):
        self.settings = Defaults(levels=[3], resolutions=["1080p"])

    def test_level_must_be_accepted(self):
        self.assertFalse(passes_filters(make_release(level=0), self.settings))
        self.assertTrue(passes_filters(make_release(level=3), self.settings))

    def test_no_level_filter_accepts_everything(self):
        settings = Defaults(resolutions=["1080p"])
        self.assertTrue(passes_filters(make_release(level=0), settings))

    def test_untagged_release_rejected_when_levels_set(self):
        self.assertFalse(passes_filters(make_release(level=None), self.settings))

    def test_unaired_release_is_skipped(self):
        self.assertFalse(passes_filters(make_release(aired=False), self.settings))

    def test_resolution(self):
        self.assertFalse(passes_filters(make_release(resolution="720p"), self.settings))

    def test_codec(self):
        settings = Defaults(codecs=["h265"])
        self.assertTrue(passes_filters(make_release(codec="h265"), settings))
        self.assertFalse(passes_filters(make_release(codec="h264"), settings))

    def test_video_type(self):
        settings = Defaults(video_types=["web_dl"])
        self.assertTrue(passes_filters(make_release(video_type="web_dl"), settings))
        self.assertFalse(passes_filters(make_release(video_type="web_encode"), settings))

    def test_batch(self):
        batch = make_release(batch=True)
        self.assertFalse(passes_filters(batch, self.settings))
        relaxed = Defaults(resolutions=["1080p"], allow_batch=True)
        self.assertTrue(passes_filters(batch, relaxed))

    def test_prefers_higher_level(self):
        settings = Defaults(resolutions=["1080p"])
        self.assertLess(
            rank(make_release(level=3), settings), rank(make_release(level=0), settings)
        )

    def test_resolution_order_breaks_a_tie(self):
        settings = Defaults(resolutions=["1080p", "720p"])
        hd = make_release(resolution="1080p")
        sd = make_release(resolution="720p")
        self.assertLess(rank(hd, settings), rank(sd, settings))

    def test_group_beats_resolution(self):
        settings = Defaults(resolutions=["1080p", "720p"], groups=["erai-raws"])
        wanted = make_release(resolution="720p", group="erai-raws")
        other = make_release(resolution="1080p", group="toonshub")
        self.assertLess(rank(wanted, settings), rank(other, settings))

    def test_level_beats_type_and_codec(self):
        settings = Defaults(
            resolutions=["1080p"], video_types=["web_dl", "web_encode"], codecs=["h265", "h264"]
        )
        better_subs = make_release(level=3, video_type="web_encode", codec="h264")
        nicer_source = make_release(level=0, video_type="web_dl", codec="h265")
        self.assertLess(rank(better_subs, settings), rank(nicer_source, settings))

    def test_type_then_codec_break_ties(self):
        settings = Defaults(
            resolutions=["1080p"], video_types=["web_dl", "web_encode"], codecs=["h265", "h264"]
        )
        web = make_release(video_type="web_dl", codec="h264")
        encode = make_release(video_type="web_encode", codec="h265")
        self.assertLess(rank(web, settings), rank(encode, settings))
        self.assertLess(
            rank(make_release(codec="h265"), settings),
            rank(make_release(codec="h264"), settings),
        )

    def test_audio_requires_every_listed_track(self):
        single = Defaults(audio=["ja"])
        self.assertTrue(passes_filters(make_release(audio_lang=frozenset({"ja"})), single))
        self.assertTrue(passes_filters(make_release(audio_lang=frozenset({"ja", "en"})), single))
        self.assertFalse(passes_filters(make_release(audio_lang=frozenset({"en"})), single))
        both = Defaults(audio=["ja", "en"])
        self.assertTrue(passes_filters(make_release(audio_lang=frozenset({"ja", "en"})), both))
        self.assertFalse(passes_filters(make_release(audio_lang=frozenset({"ja"})), both))

    def test_a_bare_language_accepts_its_variants(self):
        self.assertTrue(
            passes_filters(make_release(audio_lang=frozenset({"zh-hans"})), Defaults(audio=["zh"]))
        )
        # enm (English (Weeb)) is its own code, not an English variant
        self.assertFalse(
            passes_filters(make_release(sub_lang=frozenset({"enm"})), Defaults(subs=["en"]))
        )

    def test_subs_accept_official_or_fansub(self):
        settings = Defaults(subs=["en"])
        self.assertTrue(passes_filters(make_release(sub_lang=frozenset({"en"})), settings))
        self.assertTrue(passes_filters(make_release(fsub_lang=frozenset({"en"})), settings))
        self.assertFalse(
            passes_filters(
                make_release(sub_lang=frozenset({"de"}), fsub_lang=frozenset({"de"})), settings
            )
        )
        self.assertFalse(passes_filters(make_release(), settings))

    def test_toggles_must_be_requested_explicitly(self):
        self.assertFalse(passes_filters(make_release(hardsub=True), Defaults(hardsub=False)))
        self.assertTrue(passes_filters(make_release(hardsub=False), Defaults(hardsub=False)))
        self.assertTrue(passes_filters(make_release(hardsub=True), Defaults()))
        self.assertFalse(passes_filters(make_release(mtl=True), Defaults(mtl=False)))
        self.assertFalse(passes_filters(make_release(otl=True), Defaults(otl=False)))
        self.assertTrue(passes_filters(make_release(mtl=True), Defaults(mtl=True)))

    def test_group_preference_wins_ties(self):
        settings = Defaults(resolutions=["1080p"], groups=["Erai-raws"])
        wanted = make_release(group="erai-raws")
        other = make_release(group="toonshub")
        self.assertLess(rank(wanted, settings), rank(other, settings))


class SelectTest(unittest.TestCase):
    def test_one_per_episode_best_wins(self):
        settings = Defaults(resolutions=["1080p"])
        picks = select(
            [
                make_release(episode=1, level=1, group="a"),
                make_release(episode=1, level=3, group="b"),
                make_release(episode=2, level=3, group="c"),
            ],
            settings,
        )
        self.assertEqual([release.episode for release in picks], [1, 2])
        self.assertEqual(picks[0].group, "b")

    def test_packs_are_skipped_unless_allowed(self):
        settings = Defaults(resolutions=["1080p"])
        packs = [make_release(episode=0, batch=True)]
        self.assertEqual(select(packs, settings), [])
        relaxed = Defaults(resolutions=["1080p"], allow_batch=True)
        self.assertEqual(len(select(packs, relaxed)), 1)

    def test_state_skips_known_episode(self):
        settings = Defaults(resolutions=["1080p"])
        with tempfile.TemporaryDirectory() as tmp:
            state = State(Path(tmp) / "state.db")
            release = make_release(season=3, episode=7)
            self.assertEqual(len(select([release], settings, media_id="s1", state=state)), 1)
            state.record("s1", release)
            self.assertEqual(select([release], settings, media_id="s1", state=state), [])
            self.assertTrue(state.has_release(HASH))
            reopened = State(Path(tmp) / "state.db")
            self.assertTrue(reopened.has_episode("s1", 3, 7))
            reopened.close()
            state.close()

    def test_select_logs_rejections_skips_and_candidates(self):
        settings = Defaults(resolutions=["1080p"], levels=[3])
        with tempfile.TemporaryDirectory() as tmp:
            with State(Path(tmp) / "state.db") as state:
                state.record("s1", make_release(season=1, episode=1, infohash="aaaa1111"))
                releases = [
                    make_release(episode=1, level=3, infohash="bbbb2222", title="Ep1 new"),
                    make_release(
                        episode=2,
                        level=0,
                        infohash="cccc3333",
                        title="Ep2 wrong level",
                        url="https://nekobt.to/torrents/99",
                    ),
                    make_release(
                        episode=2,
                        level=3,
                        infohash="dddd4444",
                        video_type="web_dl",
                        title="Ep2 winner",
                        episode_source="title",
                        url="https://nekobt.to/torrents/101",
                    ),
                    make_release(
                        episode=2,
                        level=3,
                        infohash="eeee5555",
                        video_type="web_encode",
                        title="Ep2 runner up",
                        episode_source="mapped",
                    ),
                ]
                with self.assertLogs("nekopull", level="DEBUG") as logs:
                    picks = select(releases, settings, media_id="s1", state=state)
        self.assertEqual([r.infohash for r in picks], ["dddd4444"])
        joined = "\n".join(logs.output)
        self.assertIn("s1: skipped S01E01 (1 candidate(s)): episode already in state", joined)
        self.assertIn(
            "s1: rejected S01E02 cccc3333 (Ep2 wrong level): level 0 not in [3] https://nekobt.to/torrents/99",
            joined,
        )
        self.assertIn("s1: picked S01E02 (title) from 2 candidate(s): dddd4444", joined)
        self.assertIn("https://nekobt.to/torrents/101", joined)
        self.assertIn("s1:   not picked S01E02: eeee5555", joined)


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

        original = nekopull.http_get
        nekopull.http_get = fake_get
        try:
            releases = nekopull.fetch_releases("key", "s1477", **kwargs)
        finally:
            nekopull.http_get = original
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


class ConfigTest(unittest.TestCase):
    def test_minimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            self.assertEqual(config.apikey, "k")
            self.assertEqual(config.apikey_source, "config file")
            self.assertEqual(config.shows[0].media_id, "s1")
            self.assertEqual(config.client.type, "transmission")
            self.assertTrue(config.defaults.private_magnet)
            self.assertEqual(config.state_path, nekopull.STATE_PATH)

    def test_show_override_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nlevels = [3]\n\n'
                '[[show]]\nmedia_id = "s1"\nlevels = [0, 1]\n',
            )
            config = load_config(path, migrate=False)
            merged = config.defaults.merged(config.shows[0].overrides())
            self.assertEqual(merged.levels, [0, 1])
            self.assertEqual(merged.resolutions, ["1080p"])

    def test_filters_parse_from_strings_or_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\ncodec = "h265"\n\n'
                '[[show]]\nmedia_id = "s1"\ncodec = ["h264", "AV1"]\n'
                'type = ["webdl", "BD_Remux"]\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.defaults.codecs, ["h265"])
            merged = config.defaults.merged(config.shows[0].overrides())
            self.assertEqual(merged.codecs, ["h264", "av1"])
            self.assertEqual(merged.video_types, ["web_dl", "bd_remux"])

    def test_unknown_codec_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\ncodec = "h266"\n')
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_begin_skips_older_episodes(self):
        settings = Defaults()
        begin = (3, 7)
        self.assertFalse(passes_filters(make_release(season=3, episode=6), settings, begin))
        self.assertTrue(passes_filters(make_release(season=3, episode=7), settings, begin))
        self.assertTrue(passes_filters(make_release(season=4, episode=1), settings, begin))

    def test_begin_is_per_show(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nbegin = "S03"\n\n'
                '[[show]]\nmedia_id = "s2"\nbegin = "S03E07"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.shows[0].begin, (3, 0))
            self.assertEqual(config.shows[1].begin, (3, 7))
            self.assertEqual(config.defaults.merged(config.shows[0].overrides()).levels, [])

    def test_media_id_with_whitespace_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1\tx"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_name_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nname = "one"\n')
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_config_comments_are_never_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"  # Canonical One\n',
            )
            config = load_config(path, migrate=False)
            self.assertFalse(hasattr(config, "annotations"))
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertEqual(nekopull.main(["--config", str(path), "list"]), 0)
            self.assertNotIn("Canonical One", buffer.getvalue())

    def test_list_falls_back_to_the_media_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertEqual(nekopull.command_list(load_config(path, migrate=False)), 0)
            self.assertIn("s1", buffer.getvalue())

    def test_begin_in_defaults_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nbegin = "S03"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_begin_accepts_absolute_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nbegin = 55\n\n'
                '[[show]]\nmedia_id = "s2"\nbegin = "3x07"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.shows[0].begin, 55)
            self.assertEqual(config.shows[1].begin, (3, 7))

    def test_absolute_begin_filters_by_absolute_number(self):
        settings = Defaults()
        self.assertFalse(passes_filters(make_release(absolute=54), settings, 55))
        self.assertTrue(passes_filters(make_release(absolute=55), settings, 55))
        # releases without an absolute episode number must not bypass an integer begin
        self.assertFalse(passes_filters(make_release(absolute=None), settings, 55))

    def test_invalid_begin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nbegin = "later"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_batch_key_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nbatch = true\n\n'
                '[[show]]\nmedia_id = "s1"\nbatch = false\n',
            )
            config = load_config(path, migrate=False)
            self.assertTrue(config.defaults.allow_batch)
            merged = config.defaults.merged(config.shows[0].overrides())
            self.assertFalse(merged.allow_batch)

    def test_list_uses_config_key_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"  # Canonical One\n'
                'type = ["web_dl"]\n'
                'batch = true\nbegin = "S01E05"\n',
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                nekopull.command_list(load_config(path, migrate=False))
            output = buffer.getvalue()
            self.assertNotIn("Canonical One", output)
            self.assertIn("s1", output)
            self.assertIn("type=['web_dl']", output)
            self.assertIn("batch=True", output)
            self.assertIn("begin=S01E05", output)

    def test_language_filters_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\naudio = "ja"\nsubs = ["en", "fr-fr"]\n'
                'hardsub = false\nmtl = false\notl = false\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.defaults.audio, ["ja"])
            self.assertEqual(config.defaults.subs, ["en", "fr-fr"])
            self.assertFalse(config.defaults.hardsub)
            self.assertFalse(config.defaults.mtl)
            self.assertFalse(config.defaults.otl)

    def test_unknown_language_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[defaults]\nsubs = ["english"]\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError) as caught:
                load_config(path, migrate=False)
            self.assertIn("english", str(caught.exception))

    def test_toggle_must_be_a_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[defaults]\nhardsub = "no"\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_show_overrides_languages(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\naudio = ["ja"]\nsubs = ["en"]\n\n'
                '[[show]]\nmedia_id = "s1"\naudio = ["en"]\nsubs = ["de"]\nhardsub = true\n',
            )
            config = load_config(path, migrate=False)
            merged = config.defaults.merged(config.shows[0].overrides())
            self.assertEqual(merged.audio, ["en"])
            self.assertEqual(merged.subs, ["de"])
            self.assertTrue(merged.hardsub)

    def test_unknown_video_type_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\ntype = "bluray"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_private_magnet_per_show(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nprivate_magnet = false\n',
            )
            config = load_config(path, migrate=False)
            self.assertFalse(config.shows[0].private_magnet)
            self.assertTrue(config.defaults.private_magnet)
            merged = config.defaults.merged(config.shows[0].overrides())
            self.assertFalse(merged.private_magnet)

    def test_private_magnet_per_show_must_be_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nprivate_magnet = "yes"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_private_magnet_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nprivate_magnet = false\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            self.assertFalse(load_config(path, migrate=False).defaults.private_magnet)

    def test_private_magnet_must_be_boolean(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nprivate_magnet = "no"\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_unknown_top_level_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\npivat = false\n\n[[show]]\nmedia_id = "s1"\n')
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_client_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[client]\ntype = "transmission"\n'
                'url = "http://box:9091/transmission/rpc"\ndownload_dir = "/tv"\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.client.url, "http://box:9091/transmission/rpc")
            self.assertEqual(config.client.download_dir, "/tv")

    def test_client_download_dir_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[client]\ndownload_dir = "   "\n\n[[show]]\nmedia_id = "s1"\n',
            )
            self.assertIsNone(load_config(path, migrate=False).client.download_dir)

            bad = write_config(
                tmp,
                'apikey = "k"\n\n[client]\ndownload_dir = 123\n\n[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(bad, migrate=False)

    def test_subdir_defaults_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            minimal = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            self.assertFalse(load_config(minimal, migrate=False).defaults.subdir)

            path = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nsubdir = true\n\n'
                '[[show]]\nmedia_id = "s1"\n\n'
                '[[show]]\nmedia_id = "s2"\nsubdir = false\n\n'
                '[[show]]\nmedia_id = "s3"\nsubdir = "Custom/Show/"\n',
            )
            config = load_config(path, migrate=False)
            self.assertTrue(config.defaults.subdir)
            self.assertTrue(config.defaults.merged(config.shows[0].overrides()).subdir)
            self.assertFalse(config.defaults.merged(config.shows[1].overrides()).subdir)
            self.assertEqual(
                config.defaults.merged(config.shows[2].overrides()).subdir, "Custom/Show"
            )

            false_default = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nsubdir = false\n\n'
                '[[show]]\nmedia_id = "s1"\nsubdir = true\n\n'
                '[[show]]\nmedia_id = "s2"\nsubdir = "Custom"\n',
            )
            cfg2 = load_config(false_default, migrate=False)
            self.assertTrue(cfg2.defaults.merged(cfg2.shows[0].overrides()).subdir)
            self.assertEqual(cfg2.defaults.merged(cfg2.shows[1].overrides()).subdir, "Custom")

    def test_subdir_validation_and_list_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_default = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nsubdir = "Folder"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(bad_default, migrate=False)

            for bad_val in ('""', '"  "', '"/abs"', '"../x"', '"a/../b"', '"."', '"./x"', r'"a\\b"', "123"):
                bad_show = write_config(
                    tmp,
                    f'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nsubdir = {bad_val}\n',
                )
                with self.assertRaises(ConfigError, msg=f"expected rejection for {bad_val}"):
                    load_config(bad_show, migrate=False)

            shown = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\nsubdir = "Custom Show"\n',
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                nekopull.command_list(load_config(shown, migrate=False))
            self.assertIn("subdir=Custom Show", buffer.getvalue())

    def test_windows_download_dir_and_reserved_names(self):
        self.assertEqual(
            nekopull._resolve_download_dir(r"C:\Downloads", True, "Show: Name?", "s1"),
            r"C:\Downloads\Show Name",
        )
        self.assertEqual(
            nekopull._resolve_download_dir("C:/Downloads", "Anime/Show", "Ignored", "s1"),
            r"C:\Downloads\Anime\Show",
        )
        self.assertEqual(
            nekopull._resolve_download_dir(r"\\server\share\tv", True, "CON", "s1"),
            r"\\server\share\tv\s1",
        )
        self.assertEqual(nekopull._safe_subdir_name("NUL", "s1"), "s1")
        self.assertEqual(nekopull._safe_subdir_name("com1.2", "s1"), "s1")

    def test_default_paths_on_windows(self):
        env = {
            "APPDATA": r"C:\Users\me\AppData\Roaming",
            "LOCALAPPDATA": r"C:\Users\me\AppData\Local",
        }
        with mock.patch("nekopull.sys.platform", "win32"), \
                mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                nekopull._default_config_path(),
                Path(r"C:\Users\me\AppData\Roaming") / "nekopull/config.toml",
            )
            self.assertEqual(
                nekopull._default_state_path(),
                Path(r"C:\Users\me\AppData\Local") / "nekopull/state.db",
            )
        with mock.patch("nekopull.sys.platform", "win32"), mock.patch.dict(
            os.environ,
            {
                "USERPROFILE": str(Path.home()),
                "NEKOPULL_CONFIG": "~/alt/cfg.toml",
                "NEKOPULL_STATE": "~/alt/st.db",
            },
            clear=True,
        ):
            self.assertEqual(nekopull._default_config_path(), Path.home() / "alt/cfg.toml")
            self.assertEqual(nekopull._default_state_path(), Path.home() / "alt/st.db")

    def test_safe_subdir_name(self):
        self.assertEqual(nekopull._safe_subdir_name("Normal Title", "s1"), "Normal Title")
        self.assertEqual(
            nekopull._safe_subdir_name("Frieren: Beyond Journey's End", "s1"),
            "Frieren Beyond Journey's End",
        )
        self.assertEqual(nekopull._safe_subdir_name("Fate/stay night", "s1"), "Fate stay night")
        self.assertEqual(
            nekopull._safe_subdir_name("Kaguya-sama: Love Is War?", "s1"),
            "Kaguya-sama Love Is War",
        )
        self.assertEqual(nekopull._safe_subdir_name(".hack//SIGN", "s1"), "hack SIGN")
        self.assertEqual(nekopull._safe_subdir_name('.. / : * ? " < > | ..', "s99"), "s99")

    def test_unknown_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[client]\ntype = "deluge"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_apikey_is_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, '[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            self.assertEqual(config.apikey, "")
            self.assertIn("anonymous", config.apikey_source)

    def test_anonymous_requests_carry_no_cookie(self):
        captured = {}

        def fake_get(url, **options):
            captured["headers"] = options.get("headers") or {}
            return b'{"data": {"results": [], "media": {"episodes": []}}}'

        with mock.patch("nekopull.http_get", fake_get):
            nekopull.fetch_releases("", "s1")
        self.assertEqual(captured["headers"], {})

    def test_verify_is_fine_without_a_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, '[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            client = SimpleNamespace(version=lambda: "4.0.6")
            with mock.patch("nekopull.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.make_client", return_value=client), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 0)

    def test_unknown_show_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nbogus = "x"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_key_migrated_to_libsecret(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "secret-value"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ) as run:
                config = load_config(path)
            self.assertEqual(config.apikey, "secret-value")
            self.assertIn("libsecret", config.apikey_source)
            self.assertEqual(run.call_args.kwargs["input"], "secret-value\n")
            self.assertIn("store", run.call_args.args[0])
            self.assertEqual(
                path.read_text(), 'apikey = "keyring"\n\n[[show]]\nmedia_id = "s1"\n'
            )

    def test_migration_rewrites_clean_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "secret-value"  # inline\n\n[[show]]\nmedia_id = "s1"\ntitle = "Show One"\n'
            )
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ):
                load_config(path)
            text = path.read_text(encoding="utf-8")
            self.assertIn('apikey = "keyring"', text)
            self.assertNotIn("# inline", text)
            parsed = nekopull.tomllib.loads(text)
            self.assertEqual(parsed["apikey"], "keyring")
            self.assertEqual(parsed["show"], [{"media_id": "s1", "title": "Show One"}])

    def test_client_credentials_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[client]\nusername = "box"\npassword = "hunter2"\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ) as run:
                config = load_config(path)
            self.assertEqual(config.client.username, "box")
            self.assertEqual(config.client.password, "hunter2")
            self.assertEqual(run.call_count, 3)
            text = path.read_text()
            for key in ("apikey", "username", "password"):
                self.assertIn(f'{key} = "keyring"', text)

    def test_client_credentials_read_from_libsecret(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "libsecret"\n\n[client]\nusername = "libsecret"\n'
                'password = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            stored = {"apikey": "key", "client-username": "box", "client-password": "hunter2"}

            def fake_run(args, **kwargs):
                return SimpleNamespace(returncode=0, stdout=stored[args[-1]] + "\n", stderr="")

            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.subprocess.run", side_effect=fake_run):
                config = load_config(path)
            self.assertEqual(config.apikey, "key")
            self.assertEqual(config.client.username, "box")
            self.assertEqual(config.client.password, "hunter2")

    def test_client_credential_missing_from_libsecret(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[client]\npassword = "libsecret"\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )

            def fake_run(args, **kwargs):
                code = 0 if "store" in args else 1
                return SimpleNamespace(returncode=code, stdout="", stderr="")

            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.subprocess.run", side_effect=fake_run):
                with self.assertRaises(ConfigError) as caught:
                    load_config(path)
            self.assertIn("client-password", str(caught.exception))

    def test_stub_without_stored_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.subprocess.run",
                        return_value=SimpleNamespace(returncode=1, stdout="", stderr=""),
                    ):
                with self.assertRaises(ConfigError):
                    load_config(path)

    def test_wincred_round_trip_and_migration(self):
        store: dict[str, tuple[str, bytes]] = {}
        freed: list[bool] = []
        kept: list[tuple] = []
        last_err = [0]

        class FakeAdvapi32:
            def CredWriteW(self, cred_ptr, flags):  # noqa: N802
                cred = cred_ptr._obj
                blob = bytes(cred.CredentialBlob[: cred.CredentialBlobSize])
                store[cred.TargetName] = (cred.UserName, blob)
                return 1

            def CredReadW(self, target, cred_type, flags, out_ptr):  # noqa: N802
                if target not in store:
                    last_err[0] = nekopull._WIN_ERROR_NOT_FOUND
                    return 0
                username, blob = store[target]
                buf = (ctypes.c_ubyte * len(blob))(*blob)
                cred = nekopull._CREDENTIALW(
                    Type=cred_type,
                    TargetName=target,
                    CredentialBlobSize=len(blob),
                    CredentialBlob=buf,
                    UserName=username,
                )
                kept.append((cred, buf))
                out_ptr._obj.contents = cred
                return 1

            def CredFree(self, ptr):  # noqa: N802
                freed.append(True)
                kept.clear()

        fake_dll = FakeAdvapi32()
        with mock.patch("nekopull.sys.platform", "win32"), \
                mock.patch("nekopull._wincred_dll", return_value=fake_dll), \
                mock.patch(
                    "nekopull.ctypes.get_last_error",
                    side_effect=lambda: last_err[0],
                    create=True,
                ):
            self.assertIsNone(nekopull.read_secret("apikey"))
            self.assertTrue(nekopull.store_secret("apikey", "secret-key"))
            self.assertEqual(store["nekopull/apikey"][0], "apikey")
            self.assertEqual(store["nekopull/apikey"][1], "secret-key".encode("utf-16-le"))
            self.assertEqual(nekopull.read_secret("apikey"), "secret-key")
            self.assertEqual(len(freed), 1)

            with tempfile.TemporaryDirectory() as tmp:
                path = write_config(tmp, 'apikey = "plain-key"\n\n[[show]]\nmedia_id = "s1"\n')
                migrated = load_config(path)
                self.assertEqual(migrated.apikey, "plain-key")
                self.assertIn("wincred", migrated.apikey_source)
                self.assertIn('apikey = "keyring"', path.read_text(encoding="utf-8"))

                reloaded = load_config(path)
                self.assertEqual(reloaded.apikey, "plain-key")
                self.assertEqual(reloaded.apikey_source, "wincred (nekopull/apikey)")

                # Existing legacy "libsecret" stub also resolves.
                path.write_text('apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n', encoding="utf-8")
                self.assertEqual(load_config(path).apikey, "plain-key")

    @unittest.skipUnless(sys.platform == "win32", "Windows-only CredMan test")
    def test_wincred_live_round_trip(self):
        name = f"nekopull-test-{os.getpid()}"
        advapi32 = nekopull._wincred_dll()
        self.assertIsNotNone(advapi32)
        advapi32.CredDeleteW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        advapi32.CredDeleteW.restype = ctypes.c_int
        try:
            self.assertIsNone(nekopull.read_secret(name))
            self.assertTrue(nekopull.store_secret(name, "secret-日本語-123"))
            self.assertEqual(nekopull.read_secret(name), "secret-日本語-123")
        finally:
            advapi32.CredDeleteW(f"{nekopull.SECRET_SERVICE}/{name}", nekopull._CRED_TYPE_GENERIC, 0)


def write_config(tmp: str, body: str) -> Path:
    path = Path(tmp) / "config.toml"
    path.write_text(body, encoding="utf-8")
    return path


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
            with mock.patch("nekopull.time.sleep"):
                body = nekopull.http_get(f"http://127.0.0.1:{server.server_address[1]}/")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(body, b"ok")
        self.assertEqual(len(calls), 2)

    def test_lookup_media(self):
        payload = '{"data": {"results": [{"id": "s1", "title": "One"}]}}'
        with mock.patch("nekopull.http_get", return_value=payload.encode()):
            results = nekopull.lookup_media("one")
        self.assertEqual(results[0]["id"], "s1")

    def test_lookup_media_error(self):
        with mock.patch("nekopull.http_get", return_value=b'{"error": true, "message": "no"}'):
            with self.assertRaises(nekopull.NekobtError):
                nekopull.lookup_media("one")


class CommandsTest(unittest.TestCase):
    def _config(self, tmp: str, shows: str = '[[show]]\nmedia_id = "s1"\n'):
        body = f'apikey = "k"\nstate_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n' + shows
        return load_config(write_config(tmp, body), migrate=False)

    def test_forget_clears_the_show_and_its_poll_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(shows=["s1"], episode=None, dry_run=False)
            with State(config.state_path) as state:
                state.record("s1", make_release(season=1, episode=1))
                state.record("s1", make_release(season=1, episode=2, infohash="b"))
                state.mark_polled("s1", 1234)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.command_forget(config, options), 0)
            with State(config.state_path) as state:
                self.assertFalse(state.has_episode("s1", 1, 1))
                self.assertFalse(state.has_episode("s1", 1, 2))
                self.assertIsNone(state.last_poll("s1"))

    def test_forget_one_episode_keeps_the_others(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(shows=["s1"], episode=["S01E02"], dry_run=False)
            with State(config.state_path) as state:
                state.record("s1", make_release(season=1, episode=1))
                state.record("s1", make_release(season=1, episode=2, infohash="b"))
                state.mark_polled("s1", 1234)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.command_forget(config, options), 0)
            with State(config.state_path) as state:
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertFalse(state.has_episode("s1", 1, 2))
                self.assertIsNone(state.last_poll("s1"))

    def test_forget_dry_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(shows=["s1"], episode=None, dry_run=True)
            with State(config.state_path) as state:
                state.record("s1", make_release(season=1, episode=1))
                state.mark_polled("s1", 1234)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertEqual(nekopull.command_forget(config, options), 0)
            self.assertIn("would forget", buffer.getvalue())
            with State(config.state_path) as state:
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertEqual(state.last_poll("s1"), 1234)

    def test_state_lists_recorded_episodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with nekopull.State(Path(tmp) / "state.db") as state:
                state.record("s1", make_release(season=1, episode=2))
                state.record("s1", make_release(season=1, episode=1, infohash="b"))
                state.record("s1", make_release(season=2, episode=1, infohash="c"))
                state.record("s1", make_release(season=1, episode=0, infohash="d"))
                state.record("s2", make_release(season=9, episode=9, infohash="e"))
                self.assertEqual(state.episodes("s1"), [(1, 1), (1, 2), (2, 1)])
                self.assertEqual(state.episodes("nope"), [])

    def test_state_remembers_media_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.db"
            with nekopull.State(path) as state:
                self.assertEqual(state.media_titles(), {})
                state.record_media("s1", "First")
                state.record_media("s2", "Second")
                state.record_media("s1", "Renamed")
            with nekopull.State(path) as state:
                self.assertEqual(state.media_titles(), {"s1": "Renamed", "s2": "Second"})

    def test_list_prints_state_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"  # Annotation Title\n',
            )
            config = load_config(path, migrate=False)
            with State(config.state_path) as state:
                state.record_media("s1", "State Title")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list"])
            self.assertEqual(code, 0)
            self.assertEqual(buffer.getvalue().splitlines(), ["s1\tState Title"])
            self.assertNotIn("Annotation Title", buffer.getvalue())

    def test_list_never_creates_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "missing.db"
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(state_path))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list"])
            self.assertEqual(code, 0)
            self.assertEqual(buffer.getvalue().splitlines(), ["s1\ts1"])
            self.assertFalse(state_path.exists())

    def test_list_episodes_prints_recorded_specs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            with State(config.state_path) as state:
                state.record("s1", make_release(season=3, episode=9))
                state.record("s1", make_release(season=3, episode=7, infohash="b"))
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list", "--episodes", "s1"])
            self.assertEqual(code, 0)
            self.assertEqual(buffer.getvalue().splitlines(), ["S03E07", "S03E09"])

    def test_forget_rejects_a_bad_episode_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(shows=["s1"], episode=["later"], dry_run=False)
            with self.assertRaises(ConfigError):
                nekopull.command_forget(config, options)
            options = SimpleNamespace(shows=["s1"], episode=["S01"], dry_run=False)
            with self.assertRaises(ConfigError):
                nekopull.command_forget(config, options)

    def test_forget_needs_no_keyring(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "libsecret"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "forget", "s1"]), 0)

    def test_select_shows_by_media_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(
                tmp,
                '[[show]]\nmedia_id = "s1"\n\n[[show]]\nmedia_id = "s2"\n',
            )
            self.assertEqual([s.media_id for s in nekopull._select_shows(config, ["s2"])], ["s2"])
            self.assertEqual([s.media_id for s in nekopull._select_shows(config, ["S1"])], ["s1"])
            with self.assertRaises(ConfigError):
                nekopull._select_shows(config, ["nope"])

    def test_dry_run_adds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=True, show=None)
            with mock.patch("nekopull.fetch_feed", return_value=([make_release()], "Canonical Title")), \
                    mock.patch("nekopull.make_client", side_effect=AssertionError("client used")):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path) as state:
                self.assertFalse(state.has_episode("s1", 1, 1))
                self.assertIsNone(state.last_poll("s1"))

    def test_a_run_records_the_media_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=False, show=None)
            client = SimpleNamespace(add=lambda magnet, tags: "added")
            with mock.patch(
                "nekopull.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.make_client", return_value=client):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path) as state:
                self.assertEqual(state.media_titles(), {"s1": "Canonical Title"})

    def test_a_dry_run_does_not_record_the_media_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=True, show=None)
            with mock.patch(
                "nekopull.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.make_client", side_effect=AssertionError("client used")):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path) as state:
                self.assertEqual(state.media_titles(), {})

    def test_a_successful_run_records_the_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=False, show=None)
            client = SimpleNamespace(add=lambda magnet, tags: "added")
            with mock.patch(
                "nekopull.fetch_feed", return_value=([make_release()], "s1")
            ), mock.patch("nekopull.make_client", return_value=client):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path) as state:
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertIsNotNone(state.last_poll("s1"))

    def test_run_logs_details_and_keeps_clean_client_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=False, show=None)
            seen_tags = []

            def fake_add(magnet, tags):
                seen_tags.append(tags)
                return "added"

            long_title = "[Group] Very Long Show Title That Exceeds Seventy Characters Easily S01E01 1080p"
            release = make_release(
                infohash="deadbeef1234567890abcdef1234567890abcdef",
                title=long_title,
                episode_source="title",
                url="https://nekobt.to/torrents/42",
            )
            client = SimpleNamespace(add=fake_add)
            with mock.patch(
                "nekopull.fetch_feed", return_value=([release], "Canonical Title")
            ), mock.patch("nekopull.make_client", return_value=client), self.assertLogs(
                "nekopull", level="INFO"
            ) as logs:
                self.assertEqual(nekopull.command_run(config, options), 0)
            self.assertEqual(seen_tags, [["Canonical Title"]])
            joined = "\n".join(logs.output)
            self.assertIn("creating state database at", joined)
            self.assertIn(
                "Canonical Title (s1): 1 releases, 1 new episode(s) https://nekobt.to/media/s1",
                joined,
            )
            self.assertIn("S01E01 (from title) [1080p, L0, deadbeef]", joined)
            self.assertIn(f"{long_title} (added) https://nekobt.to/torrents/42", joined)

    def test_run_resolves_download_dir_and_subdirs(self):
        cases = [
            ('download_dir = "/tv"\n', '[[show]]\nmedia_id = "s1"\n', "/tv"),
            (
                'download_dir = "/tv"\n',
                '[[show]]\nmedia_id = "s1"\nsubdir = true\n',
                "/tv/Frieren Beyond Journey's End",
            ),
            (
                'download_dir = "/tv"\n',
                '[defaults]\nsubdir = false\n\n[[show]]\nmedia_id = "s1"\nsubdir = "Fire Force"\n',
                "/tv/Fire Force",
            ),
            (
                'download_dir = "/tv"\n',
                '[defaults]\nsubdir = true\n\n[[show]]\nmedia_id = "s1"\nsubdir = false\n',
                "/tv",
            ),
        ]
        for client_extra, body_extra, expected_dir in cases:
            with tempfile.TemporaryDirectory() as tmp:
                body = (
                    'apikey = "k"\n'
                    f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n'
                    f'[client]\n{client_extra}\n'
                    f'{body_extra}'
                )
                config = load_config(write_config(tmp, body), migrate=False)
                seen_dirs = []

                def fake_add(magnet, tags=None, download_dir=None):
                    seen_dirs.append(download_dir)
                    return "added"

                client = SimpleNamespace(
                    name="fake",
                    default_download_dir=lambda: "/client-default",
                    add=fake_add,
                )
                with mock.patch(
                    "nekopull.fetch_feed",
                    return_value=([make_release()], "Frieren: Beyond Journey's End"),
                ), mock.patch("nekopull.make_client", return_value=client):
                    self.assertEqual(
                        nekopull.command_run(config, SimpleNamespace(dry_run=False, show=None)), 0
                    )
                self.assertEqual(seen_dirs, [expected_dir])

    def test_run_queries_client_default_download_dir_when_unset(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp, '[[show]]\nmedia_id = "s1"\nsubdir = true\n')
            seen_dirs = []

            def fake_add(magnet, tags=None, download_dir=None):
                seen_dirs.append(download_dir)
                return "added"

            client = SimpleNamespace(
                name="fake",
                default_download_dir=lambda: "/client-default",
                add=fake_add,
            )
            with mock.patch(
                "nekopull.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.make_client", return_value=client):
                self.assertEqual(
                    nekopull.command_run(config, SimpleNamespace(dry_run=False, show=None)), 0
                )
            self.assertEqual(seen_dirs, ["/client-default/Canonical Title"])

    def test_run_fails_without_marking_polled_if_client_has_no_default_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp, '[[show]]\nmedia_id = "s1"\nsubdir = true\n')
            client = SimpleNamespace(
                name="fake",
                default_download_dir=lambda: None,
                add=lambda *args, **kwargs: "added",
            )
            with mock.patch(
                "nekopull.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.make_client", return_value=client), self.assertLogs(
                "nekopull", level="ERROR"
            ):
                self.assertEqual(
                    nekopull.command_run(config, SimpleNamespace(dry_run=False, show=None)), 1
                )
            with State(config.state_path) as state:
                self.assertIsNone(state.last_poll("s1"))

    def test_dry_run_logs_subdir_destination_without_client(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = (
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n'
                '[client]\ndownload_dir = "/tv"\n\n'
                '[[show]]\nmedia_id = "s1"\nsubdir = true\n'
            )
            config = load_config(write_config(tmp, body), migrate=False)
            with mock.patch(
                "nekopull.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch(
                "nekopull.make_client", side_effect=AssertionError("client used")
            ), self.assertLogs("nekopull", level="INFO") as logs:
                self.assertEqual(
                    nekopull.command_run(config, SimpleNamespace(dry_run=True, show=None)), 0
                )
            self.assertIn("-> /tv/Canonical Title", "\n".join(logs.output))

    def test_verify_rejects_a_bad_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            client = SimpleNamespace(version=lambda: "4.0.6")
            with mock.patch("nekopull.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.make_client", return_value=client), \
                    mock.patch("nekopull.api_key_valid", return_value=False), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 1)

    def test_verify_reports_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            client = SimpleNamespace(version=lambda: "4.0.6")
            with mock.patch("nekopull.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.make_client", return_value=client), \
                    mock.patch("nekopull.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 0)
            with mock.patch("nekopull.fetch_releases", side_effect=nekopull.NekobtError("down")), \
                    mock.patch("nekopull.make_client", return_value=client), \
                    mock.patch("nekopull.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 1)


class CliTest(unittest.TestCase):
    def test_completions_cover_the_parser(self):
        parser = nekopull.build_parser()
        global_opts = {
            option
            for action in parser._actions
            if not isinstance(action, argparse._SubParsersAction)
            for option in action.option_strings
            if option not in {"-h", "--help"}
        }
        self.assertEqual(global_opts, set(nekopull._COMPLETIONS["global"]))
        subparsers = next(
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        )
        self.assertEqual(set(subparsers.choices), set(nekopull._COMPLETIONS["commands"]))
        for name, sub in subparsers.choices.items():
            offered = {
                option
                for action in sub._actions
                for option in action.option_strings
                if option not in {"-h", "--help"}
            }
            self.assertEqual(offered, set(nekopull._COMPLETIONS["commands"][name]))

    def test_completion_scripts_are_printed(self):
        for shell, marker in (
            ("bash", "complete -F _nekopull nekopull"),
            ("zsh", "#compdef nekopull"),
            ("powershell", "Register-ArgumentCompleter"),
        ):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.command_completion(None, SimpleNamespace(shell=shell))
            self.assertEqual(code, 0)
            text = buffer.getvalue()
            self.assertIn(marker, text)
            for name in nekopull._COMPLETIONS["commands"]:
                self.assertIn(name, text)

    def test_powershell_completion_script(self):
        script = nekopull._powershell_completion()
        self.assertIn("Register-ArgumentCompleter -Native -CommandName @('nekopull', 'nekopull.exe')", script)
        self.assertIn("CompleteFilename", script)
        self.assertIn("--episodes", script)
        self.assertIn("'30m', '1h', '6h', '1d'", script)
        self.assertIn("nekopull --config $cfg list", script)
        self.assertNotIn("??", script)
        self.assertNotIn("&&", script)
        self.assertNotIn("||", script)
        for sh_script in (nekopull._bash_completion(), nekopull._zsh_completion(), script):
            self.assertIn("powershell", sh_script)

    def test_powershell_completion_executes(self):
        candidates = [
            sh
            for sh in ("pwsh", "powershell")
            if (found := shutil.which(sh))
            and (sys.platform != "win32" or found.lower().endswith((".exe", ".cmd", ".bat")))
        ]
        if not candidates:
            self.skipTest("pwsh/powershell not installed")
        script = nekopull._powershell_completion()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ps1_path = tmp_path / "nekopull.ps1"
            ps1_path.write_text(script, encoding="utf-8")
            cfg_dir = tmp_path / "dir with space"
            cfg_dir.mkdir()
            cfg_path = write_config(
                cfg_dir,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(tmp_path / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with State(tmp_path / "state.db") as state:
                state.record_media("s1", "Canonical One")
                state.record("s1", make_release(season=3, episode=9))

            shim_dir = tmp_path / "bin"
            shim_dir.mkdir()
            repo_root = str(Path(__file__).resolve().parents[1])
            if sys.platform == "win32":
                shim = shim_dir / "nekopull.cmd"
                shim.write_text(
                    f'@echo off\n"{sys.executable}" "{Path(repo_root) / "nekopull.py"}" %*\n',
                    encoding="utf-8",
                )
            else:
                shim = shim_dir / "nekopull"
                shim.write_text(
                    f'#!/bin/sh\nexec "{sys.executable}" "{Path(repo_root) / "nekopull.py"}" "$@"\n',
                    encoding="utf-8",
                )
                shim.chmod(0o755)

            ps_file = str(ps1_path).replace("'", "''")
            cfg_quoted = f'"{str(cfg_path).replace(chr(39), chr(39)*2)}"'
            ps_test = (
                "$ErrorActionPreference = 'Stop'\n"
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
                f"$code = Get-Content -Raw -Encoding UTF8 '{ps_file}'\n"
                "$tokens = $null\n"
                "$errors = $null\n"
                "$null = [System.Management.Automation.Language.Parser]::ParseInput($code, [ref]$tokens, [ref]$errors)\n"
                "if ($errors.Count -gt 0) { throw ($errors | ForEach-Object { $_.Message } | Out-String) }\n"
                f". '{ps_file}'\n"
                "$cases = @(\n"
                "    'nekopull ',\n"
                "    'nekopull -',\n"
                "    'nekopull run --',\n"
                "    'nekopull daemon --interval ',\n"
                "    'nekopull daemon --interval=1',\n"
                "    'nekopull completion ',\n"
                "    'nekopull completion powershell ',\n"
                f"    'nekopull --config {cfg_quoted} run --show ',\n"
                f"    'nekopull --config {cfg_quoted} forget s1 --episode ',\n"
                f"    'nekopull --config={cfg_quoted} forget s1 --episode=S03',\n"
                "    'nekopull edit s1 --unset ',\n"
                f"    'nekopull --config {cfg_quoted} remove '\n"
                ")\n"
                "$out = @{}\n"
                "foreach ($c in $cases) {\n"
                "    $res = TabExpansion2 -inputScript $c -cursorColumn $c.Length\n"
                "    $texts = @($res.CompletionMatches | ForEach-Object { $_.CompletionText })\n"
                "    $labels = @($res.CompletionMatches | ForEach-Object { $_.ListItemText })\n"
                "    $out[$c] = @{ texts = $texts; labels = $labels }\n"
                "}\n"
                "$out | ConvertTo-Json -Depth 4 -Compress\n"
            )
            ps_home = tmp_path / "pshome"
            ps_home.mkdir()
            env = dict(os.environ)
            path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
            env[path_key] = f"{shim_dir}{os.pathsep}{env.get(path_key, '')}"
            if sys.platform != "win32":
                env["HOME"] = str(ps_home)
                env["XDG_CONFIG_HOME"] = str(ps_home / ".config")
                env["XDG_DATA_HOME"] = str(ps_home / ".local/share")
                env["XDG_CACHE_HOME"] = str(ps_home / ".cache")
            shells = []
            for sh in candidates:
                probe = subprocess.run(
                    [sh, "-NoProfile", "-NonInteractive", "-Command", "Write-Output $PSVersionTable.PSVersion"],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=15,
                )
                if probe.returncode == 0 and probe.stdout.strip():
                    shells.append(sh)
            if not shells:
                self.skipTest("pwsh/powershell not installed")
            for shell in shells:
                proc = subprocess.run(
                    [shell, "-NoProfile", "-NonInteractive", "-Command", ps_test],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=30,
                )
                self.assertEqual(
                    proc.returncode,
                    0,
                    msg=f"{shell} failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
                )
                data = json.loads(proc.stdout)
                for subcmd in ("run", "daemon", "add", "remove", "edit", "forget", "completion"):
                    self.assertIn(subcmd, data["nekopull "]["texts"])
                for flag in ("--config", "--log-file", "--log-backups", "--verbose", "-v", "--version"):
                    self.assertIn(flag, data["nekopull -"]["texts"])
                self.assertEqual(data["nekopull run --"]["texts"], ["--dry-run", "--show"])
                self.assertEqual(
                    data["nekopull daemon --interval "]["texts"], ["30m", "1h", "6h", "1d"]
                )
                self.assertEqual(
                    data["nekopull daemon --interval=1"]["texts"],
                    ["--interval=1h", "--interval=1d"],
                )
                self.assertEqual(
                    data["nekopull completion "]["texts"], ["bash", "zsh", "powershell"]
                )
                for shell_name in ("bash", "zsh", "powershell"):
                    self.assertNotIn(shell_name, data["nekopull completion powershell "]["texts"])
                show_case = f"nekopull --config {cfg_quoted} run --show "
                self.assertEqual(data[show_case]["texts"], ["s1"])
                self.assertEqual(data[show_case]["labels"], ["s1 -- Canonical One"])
                ep_case = f"nekopull --config {cfg_quoted} forget s1 --episode "
                self.assertEqual(data[ep_case]["texts"], ["S03E09"])
                ep_eq_case = f"nekopull --config={cfg_quoted} forget s1 --episode=S03"
                self.assertEqual(data[ep_eq_case]["texts"], ["--episode=S03E09"])
                self.assertIn("title", data["nekopull edit s1 --unset "]["texts"])
                rm_case = f"nekopull --config {cfg_quoted} remove "
                self.assertEqual(data[rm_case]["texts"], ["s1"])

    def test_completions_list_titles_for_the_menu(self):
        bash_script = nekopull._bash_completion()
        zsh_script = nekopull._zsh_completion()
        self.assertNotIn("list --ids", bash_script)
        self.assertNotIn("list --ids", zsh_script)
        self.assertIn("cut -f1", bash_script)
        self.assertIn("cut -f1", zsh_script)
        self.assertIn('"$prev" == "="', bash_script)  # bash splits --opt=value
        self.assertIn("--episode=", zsh_script)
        # ids are data, never shell words: no compgen -W over the id list
        self.assertNotIn('compgen -W "$(_nekopull_ids)"', bash_script)
        self.assertIn("_nekopull_lines", bash_script)
        # an explicit --config is forwarded to the list calls
        self.assertIn("--config \"$config\" list", bash_script)
        self.assertIn("--config $config list", zsh_script)
        self.assertIn("--config|--log-file) _nekopull_files", bash_script)
        self.assertIn("prev == --episode", zsh_script)
        self.assertIn('--episode) [[ "$cmd" == "forget" ]]', bash_script)
        self.assertNotIn("--titles", zsh_script)
        self.assertNotIn("--titles", bash_script)
        self.assertIn("_describe 'show' shows", zsh_script)
        self.assertIn(r"title=${title//\\/\\\\}", zsh_script)
        self.assertIn(r"title=${title//:/\\:}", zsh_script)

    def test_list_episodes_never_creates_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "missing.db"
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(state_path))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list", "--episodes", "s1"])
            self.assertEqual(code, 0)
            self.assertEqual(buffer.getvalue(), "")
            self.assertFalse(state_path.exists())

    def test_parser_wires_commands(self):
        parser = nekopull.build_parser()
        self.assertEqual(parser.parse_args(["run", "--dry-run"]).dry_run, True)
        self.assertEqual(parser.parse_args(["lookup", "x"]).command, "lookup")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit_info:
            parser.parse_args(["--version"])
        self.assertEqual(exit_info.exception.code, 0)

    def test_lookup_command_prints_results(self):
        options = SimpleNamespace(query="one", limit=5)
        buffer = io.StringIO()
        with mock.patch(
            "nekopull.lookup_media",
            return_value=[{"id": "s1", "year": 2025, "title": "One"}],
        ), contextlib.redirect_stdout(buffer):
            self.assertEqual(nekopull.command_lookup(options), 0)
        self.assertIn("s1", buffer.getvalue())

    def test_lookup_command_without_matches(self):
        options = SimpleNamespace(query="nope", limit=5)
        with mock.patch("nekopull.lookup_media", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(nekopull.command_lookup(options), 1)

    def test_lookup_media_id_shows_episodes_and_groups(self):
        sample = {
            "id": "s462",
            "year": 2023,
            "title": "Frieren: Beyond Journey's End",
            "episodes": [
                {
                    "id": 101,
                    "season": 1,
                    "episode": 1,
                    "absolute": 1,
                    "title": "The Journey's End",
                    "airDateUtc": "2023-09-29T14:00:00Z",
                },
                {
                    "id": 102,
                    "season": 1,
                    "episode": 2,
                    "absolute": 2,
                    "title": "Future Ep",
                    "airDateUtc": "2099-01-01T00:00:00Z",
                },
            ],
            "groups": [
                {
                    "name": "9volt",
                    "max_level": 3,
                    "episodes": {"101": {"level": 3}},
                    "langs": {"fsub": ["en"], "sub": []},
                },
                {
                    "name": "toonshub",
                    "max_level": 0,
                    "episodes": {"101": {"level": 0}},
                    "langs": {"fsub": [], "sub": ["en", "ja", "fr-fr", "de", "es-419"]},
                },
            ],
        }
        buf = io.StringIO()
        with mock.patch("nekopull.media_info", return_value=sample), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="S462", limit=5, groups=False, episodes=False))
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("s462  2023  Frieren: Beyond Journey's End", out)
        self.assertIn("S01  E01-E02    (1/2 aired, 1 available)", out)
        self.assertIn("9volt     L3    1 ep  fsub: en", out)
        self.assertIn("toonshub  L0    1 ep  sub: en, ja, fr-fr, de (+1)", out)

        buf = io.StringIO()
        with mock.patch("nekopull.media_info", return_value=sample), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, groups=False, episodes=True))
        self.assertEqual(code, 0)
        ep_out = buf.getvalue()
        self.assertIn("S01E01  #1     2023-09-29  2 groups     The Journey's End", ep_out)
        self.assertIn("S01E02  #2     2099-01-01  unaired      Future Ep", ep_out)
        self.assertNotIn("groups:", ep_out)

    def test_lookup_query_with_groups_and_id_fallback(self):
        sample = {
            "id": "s1",
            "year": 2025,
            "title": "One",
            "episodes": [],
            "groups": [{"name": "erai-raws", "max_level": 1, "episodes": {"1": {}}, "langs": {}}],
        }
        buf = io.StringIO()
        with mock.patch("nekopull.lookup_media", return_value=[{"id": "s1", "year": 2025, "title": "One"}]), \
                mock.patch("nekopull.media_info", return_value=sample), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="one", limit=5, groups=True, episodes=False))
        self.assertEqual(code, 0)
        self.assertIn("erai-raws", buf.getvalue())
        self.assertNotIn("episodes:", buf.getvalue())

        # An m-prefixed search term like "m3" falls back to title search when /media/m3 fails.
        buf = io.StringIO()
        with mock.patch("nekopull.media_info", side_effect=nekopull.NekobtError("HTTP 404")), \
                mock.patch("nekopull.lookup_media", return_value=[{"id": "s9", "year": 2024, "title": "M3"}]), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="m3", limit=5, groups=False, episodes=False))
        self.assertEqual(code, 0)
        self.assertIn("s9", buf.getvalue())

    def test_joint_release_groups_matched_for_ranking(self):
        item = {
            "title": "Show S01E01 1080p",
            "infohash": "a" * 40,
            "groups": [
                {"name": "himejoshi", "display_name": "Himejoshi"},
                {"name": "frixysubs", "display_name": "FrixySubs"},
            ],
        }
        release = nekopull.release_from_item(item, {})
        self.assertEqual(release.groups, ("himejoshi", "frixysubs"))
        other = make_release(group="other")
        settings = Defaults(resolutions=["1080p"], groups=["FrixySubs"])
        self.assertLess(rank(release, settings), rank(other, settings))

    def test_lookup_emits_osc8_links_only_on_tty(self):
        sample = {
            "id": "s462",
            "year": 2023,
            "title": "Frieren",
            "episodes": [],
            "groups": [{"id": "4398244388404", "name": "9volt", "max_level": 3, "episodes": {"1": {}}, "langs": {}}],
        }
        buf = io.StringIO()
        with mock.patch("nekopull._supports_hyperlinks", return_value=True), \
                mock.patch("nekopull.media_info", return_value=sample), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, groups=True, episodes=False))
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("\x1b]8;;https://nekobt.to/media/s462\x1b\\s462  2023  Frieren\x1b]8;;\x1b\\", out)
        self.assertIn("\x1b]8;;https://nekobt.to/groups/4398244388404\x1b\\9volt\x1b]8;;\x1b\\", out)

        buf = io.StringIO()
        with mock.patch("nekopull._supports_hyperlinks", return_value=False), \
                mock.patch("nekopull.media_info", return_value=sample), \
                contextlib.redirect_stdout(buf):
            nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, groups=True, episodes=False))
        self.assertNotIn("\x1b]8;;", buf.getvalue())

        tty = SimpleNamespace(isatty=lambda: True)
        non_tty = SimpleNamespace(isatty=lambda: False)
        self.assertFalse(nekopull._supports_hyperlinks(non_tty))
        with mock.patch("nekopull.sys.platform", "linux"), mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=True):
            self.assertTrue(nekopull._supports_hyperlinks(tty))
        with mock.patch("nekopull.sys.platform", "linux"), mock.patch.dict(os.environ, {"TERM": "dumb"}, clear=True):
            self.assertFalse(nekopull._supports_hyperlinks(tty))
        with mock.patch("nekopull.sys.platform", "win32"), mock.patch.dict(os.environ, {"WT_SESSION": "1"}, clear=True):
            self.assertTrue(nekopull._supports_hyperlinks(tty))
        with mock.patch("nekopull.sys.platform", "win32"), mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(nekopull._supports_hyperlinks(tty))

    def test_interval_comes_from_the_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\ninterval = "6h"\n\n[[show]]\nmedia_id = "s1"\n'
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.interval, "6h")
            self.assertEqual(nekopull._daemon_interval(config, SimpleNamespace(interval=None)), 21600)
            self.assertEqual(nekopull._daemon_interval(config, SimpleNamespace(interval="30m")), 1800)

    def test_bad_interval_in_the_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\ninterval = "daily"\n\n[[show]]\nmedia_id = "s1"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_interval_parsing(self):
        self.assertEqual(nekopull._parse_interval("1d"), 86400)
        self.assertEqual(nekopull._parse_interval("30m"), 1800)
        self.assertEqual(nekopull._parse_interval("2h"), 7200)
        with self.assertRaises(ConfigError):
            nekopull._parse_interval("daily")

    def test_fetch_pages_until_a_short_page(self):
        seen_offsets = []

        def fake_page(apikey, media_id, **options):
            seen_offsets.append(options["offset"])
            if options["offset"] == 0:
                return "Title", [make_release(season=3, episode=2), make_release(season=3, episode=1)]
            return "Title", [make_release(season=2, episode=5)]

        with mock.patch("nekopull._fetch_page", side_effect=fake_page):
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

        with mock.patch("nekopull._fetch_page", side_effect=fake_page):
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

        with mock.patch("nekopull._fetch_page", side_effect=fake_page):
            nekopull.fetch_feed("k", "s1", limit=2, since=2000)
        self.assertEqual(seen_offsets, [0, 2])

    def test_poll_marker_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            with nekopull.State(Path(tmp) / "state.db") as state:
                self.assertIsNone(state.last_poll("s1"))
                state.mark_polled("s1", 123456)
                state.mark_polled("s1", 999999)
                self.assertEqual(state.last_poll("s1"), 999999)

    def test_newest_episode_comes_from_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            with nekopull.State(Path(tmp) / "state.db") as state:
                self.assertIsNone(state.newest_episode("s1"))
                state.record("s1", make_release(season=2, episode=7))
                state.record("s1", make_release(season=2, episode=9, infohash="b"))
                state.record("s9", make_release(season=9, episode=9, infohash="c"))
                self.assertEqual(state.newest_episode("s1"), (2, 9))

    def test_resolve_false_does_not_touch_the_keyring(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "libsecret"  # key\n\n[[show]]\nmedia_id = "s1"  # One\n'
            )
            with mock.patch("nekopull.read_secret") as read:
                config = load_config(path, migrate=False, resolve=False)
            read.assert_not_called()
            self.assertEqual(config.apikey, "")
            self.assertIn("not read", config.apikey_source)

    def test_list_never_asks_for_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "libsecret"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"  # One\n',
            )
            buffer = io.StringIO()
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list"])
            self.assertEqual(code, 0)
            self.assertIn("s1", buffer.getvalue())
            self.assertNotIn("One", buffer.getvalue())

    def test_dry_run_never_asks_for_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    mock.patch("nekopull._run_once", return_value=0):
                self.assertEqual(nekopull.main(["--config", str(path), "run", "--dry-run"]), 0)

    def test_run_still_resolves_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.read_secret", return_value="key") as read, \
                    mock.patch("nekopull._run_once", return_value=0) as run:
                self.assertEqual(nekopull.main(["--config", str(path), "run"]), 0)
            read.assert_called_once_with("apikey")
            self.assertEqual(run.call_count, 1)

    def test_secrets_are_reused_only_when_still_stubbed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            cache: dict[str, str] = {}
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.read_secret", return_value="first") as read:
                load_config(path, migrate=False, cache=cache)
                # a later reload must not hit the keyring again
                path.write_text('apikey = "libsecret"\n\n[[show]]\nmedia_id = "s2"\n')
                config = load_config(path, migrate=False, cache=cache)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(config.apikey, "first")
            self.assertEqual([s.media_id for s in config.shows], ["s2"])

    def test_a_new_literal_overrides_the_cached_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            cache: dict[str, str] = {}
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.read_secret", return_value="old"):
                load_config(path, migrate=False, cache=cache)
            path.write_text('apikey = "new"\n\n[[show]]\nmedia_id = "s1"\n')
            self.assertEqual(load_config(path, migrate=False, cache=cache).apikey, "new")
            self.assertEqual(cache["apikey"], "new")

    def test_daemon_reuses_the_secrets_main_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "libsecret"\n\n[client]\nusername = "libsecret"\n'
                'password = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            stored = {"apikey": "key", "client-username": "box", "client-password": "hunter2"}

            def fake_run(args, **kwargs):
                return SimpleNamespace(returncode=0, stdout=stored[args[-1]] + "\n", stderr="")

            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.subprocess.run", side_effect=fake_run) as run:
                config = load_config(path)
                lookups_before = run.call_count
                options = SimpleNamespace(interval="1h", dry_run=True, config=path)
                with mock.patch("nekopull._run_once"), \
                        mock.patch("nekopull.time.sleep", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        nekopull.command_daemon(config, options)
            self.assertEqual(lookups_before, 3)  # one per credential, no re-write
            self.assertEqual(run.call_count, 3)

    def test_daemon_runs_then_sleeps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            options = SimpleNamespace(interval="1h", dry_run=False, config=path)
            with mock.patch("nekopull._run_once") as run, \
                    mock.patch("nekopull.time.sleep", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    nekopull.command_daemon(config, options)
            self.assertEqual(run.call_count, 1)

    def test_state_path_expands_tilde(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\nstate_path = "~/custom/state.db"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.state_path, Path.home() / "custom/state.db")

    def test_daemon_debounces_rapid_config_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            options = SimpleNamespace(interval="1h", dry_run=False, config=path)
            now = [0.0]

            def fake_mtime(_path):
                if now[0] < 1.0:
                    return 100.0
                if now[0] < 3.0:
                    return 101.0
                return 102.0

            def fake_sleep(seconds):
                if run.call_count >= 2:
                    raise KeyboardInterrupt
                now[0] += seconds

            with mock.patch("nekopull.time.monotonic", side_effect=lambda: now[0]), \
                    mock.patch("nekopull.time.sleep", side_effect=fake_sleep), \
                    mock.patch("nekopull._config_mtime", side_effect=fake_mtime), \
                    mock.patch("nekopull.load_config", return_value=config) as reload_cfg, \
                    mock.patch("nekopull._run_once") as run:
                with self.assertRaises(KeyboardInterrupt):
                    nekopull.command_daemon(config, options)
            self.assertEqual(reload_cfg.call_count, 1)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(now[0], 8.0)

    def test_secret_tool_detection(self):
        with mock.patch("nekopull.shutil.which", return_value="/usr/bin/secret-tool"):
            self.assertTrue(nekopull.secret_tool_available())
        with mock.patch("nekopull.shutil.which", return_value=None):
            self.assertFalse(nekopull.secret_tool_available())

    def test_readonly_state_with_special_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "folder with space" / "state #1.db"
            with State(db_path) as state:
                state.record("s1", make_release(season=1, episode=2))
            with State(db_path, readonly=True) as ro:
                self.assertEqual(ro.episodes("s1"), [(1, 2)])

    def test_log_file_writes_timestamped_rotating_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            log_path = Path(tmp) / "logs" / "nekopull.log"

            def fake_run(*_args, **_kwargs):
                for idx in range(10):
                    nekopull.LOG.info("poll cycle entry %d with enough text to rotate", idx)
                return 0

            with mock.patch("nekopull.LOG_MAX_BYTES", 120), \
                    mock.patch("nekopull.secret_store_available", return_value=False), \
                    mock.patch("nekopull._run_once", side_effect=fake_run), \
                    contextlib.redirect_stderr(io.StringIO()):
                code = nekopull.main(
                    [
                        "--log-file",
                        str(log_path),
                        "--log-backups",
                        "2",
                        "--config",
                        str(cfg_path),
                        "run",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertTrue(log_path.exists())
            self.assertTrue(Path(f"{log_path}.1").exists())
            self.assertTrue(Path(f"{log_path}.2").exists())
            self.assertFalse(Path(f"{log_path}.3").exists())
            self.assertRegex(
                log_path.read_text(encoding="utf-8"),
                r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} INFO ",
            )

    def test_headless_stderr_none_auto_logs_to_default_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "nekopull.log"
            missing_cfg = Path(tmp) / "missing.toml"
            with mock.patch("nekopull.sys.stderr", None), \
                    mock.patch("nekopull._default_log_path", return_value=log_path):
                code = nekopull.main(["--config", str(missing_cfg), "daemon"])
            self.assertEqual(code, 2)
            self.assertTrue(log_path.exists())
            content = log_path.read_text(encoding="utf-8")
            self.assertIn("ERROR config not found:", content)

    def test_log_backups_rejects_negative(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            nekopull.build_parser().parse_args(["--log-backups", "-1", "verify"])


class AuditFixesTest(unittest.TestCase):
    def test_stub_config_handles_escaped_quotes_multiline_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "foo\\"bar"\n\n'
                '[client]\nusername = "user"\npassword = """line1\nline2"""\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            if sys.platform != "win32":
                os.chmod(path, 0o600)
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ):
                cfg = load_config(path)
            self.assertEqual(cfg.apikey, 'foo"bar')
            self.assertEqual(cfg.client.password, "line1\nline2")
            text = path.read_text(encoding="utf-8")
            self.assertIn('apikey = "keyring"', text)
            self.assertIn('password = "keyring"', text)
            self.assertNotIn("line2", text)
            self.assertNotIn("bar", text)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_run_once_does_not_record_client_add_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            fake_client = mock.MagicMock()
            fake_client.default_download_dir.return_value = "/downloads"
            fake_client.add.return_value = "error"
            with mock.patch("nekopull.fetch_feed", return_value=([make_release()], "Show Title")), \
                    mock.patch("nekopull.make_client", return_value=fake_client):
                code = nekopull._run_once(config)
            self.assertEqual(code, 1)
            with State(config.state_path) as state:
                self.assertFalse(state.has_episode("s1", 1, 1))
                self.assertIsNone(state.last_poll("s1"))

    def test_underscore_separated_titles_parse(self):
        r1 = nekopull.release_from_item(
            {"title": "Show_S01E03_1080p_WEB-DL.mkv {Tags:L2}", "infohash": "a" * 40}, {}
        )
        self.assertEqual((r1.season, r1.episode), (1, 3))
        self.assertEqual(r1.resolution, "1080p")

        self.assertEqual(nekopull.parse_episode("[Group]_Show_-_05_[1080p_10bit].mkv"), (0, 5, False))
        r2 = nekopull.release_from_item(
            {"title": "[Group]_Show_-_05_[1080p_10bit].mkv", "infohash": "b" * 40},
            {"ep5": {"season": 1, "episode": 5, "absolute": 5, "airDateUtc": "2020-01-01T00:00:00Z"}},
        )
        self.assertEqual((r2.season, r2.episode), (1, 5))
        self.assertEqual(r2.resolution, "1080p")

    def test_unmapped_release_rejected_when_no_episodes_have_aired(self):
        future = "2099-01-01T00:00:00Z"
        episodes = {
            "ep1": {"season": 1, "episode": 1, "absolute": 1, "airDateUtc": future},
        }
        rel = nekopull.release_from_item(
            {"title": "Show S01E02 1080p", "infohash": "c" * 40},
            episodes=episodes,
        )
        self.assertFalse(rel.aired)

    def test_unmapped_title_episode_inherits_absolute_number(self):
        past = "2020-01-01T00:00:00Z"
        episodes = {
            "ep55": {"season": 2, "episode": 7, "absolute": 55, "airDateUtc": past},
        }
        rel = nekopull.release_from_item(
            {"title": "Show S02E07 1080p", "infohash": "d" * 40},
            episodes=episodes,
        )
        self.assertEqual(rel.absolute, 55)
        self.assertTrue(passes_filters(rel, Defaults(), 55))
        self.assertFalse(passes_filters(rel, Defaults(), 56))

    def test_rank_respects_groups_preference_order(self):
        settings = Defaults(resolutions=["1080p"], groups=["FirstGroup", "SecondGroup"])
        first = make_release(group="firstgroup")
        second = make_release(group="secondgroup")
        other = make_release(group="other")
        self.assertLess(rank(first, settings), rank(second, settings))
        self.assertLess(rank(second, settings), rank(other, settings))

    def test_config_validates_and_normalizes_levels_resolutions_groups(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n'
                '[defaults]\nresolutions = "1080P"\ngroups = "Erai-raws"\nlevels = 2\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            cfg = load_config(path, migrate=False)
            self.assertEqual(cfg.defaults.resolutions, ["1080p"])
            self.assertEqual(cfg.defaults.groups, ["Erai-raws"])
            self.assertEqual(cfg.defaults.levels, [2])

            bad = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nlevels = "high"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            with self.assertRaises(ConfigError):
                load_config(bad, migrate=False)

    def test_network_timeout_retries_and_final_429_does_not_sleep(self):
        sleeps: list[float] = []
        with mock.patch("nekopull.urllib.request.urlopen", side_effect=TimeoutError("timed out")), \
                mock.patch("nekopull.time.sleep", side_effect=sleeps.append):
            with self.assertRaises(nekopull.NekobtError):
                nekopull.http_get("https://example.invalid/", attempts=2)
        self.assertEqual(len(sleeps), 1)

        sleeps.clear()
        hdrs = http.client.HTTPMessage()
        hdrs["Retry-After"] = "5"
        err = urllib.error.HTTPError("https://example.invalid/", 429, "Too Many Requests", hdrs, None)
        with mock.patch("nekopull.urllib.request.urlopen", side_effect=err), \
                mock.patch("nekopull.time.sleep", side_effect=sleeps.append):
            with self.assertRaises(nekopull.NekobtError):
                nekopull.http_get("https://example.invalid/", attempts=1)
        self.assertEqual(sleeps, [])

        client = Transmission(ClientConfig())
        with mock.patch("nekopull.urllib.request.urlopen", side_effect=TimeoutError("rpc timeout")):
            with self.assertRaises(ClientError):
                client.version()

    def test_command_forget_canonicalizes_media_id_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.db"
            cfg_path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(state_path))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            cfg = load_config(cfg_path, migrate=False)
            with State(state_path) as state:
                state.record("s1", make_release(season=1, episode=2))
                state.mark_polled("s1", 12345)
            with contextlib.redirect_stdout(io.StringIO()):
                code = nekopull.command_forget(
                    cfg, SimpleNamespace(shows=["S1"], episode=None, dry_run=False)
                )
            self.assertEqual(code, 0)
            with State(state_path) as state:
                self.assertFalse(state.has_episode("s1", 1, 2))
                self.assertIsNone(state.last_poll("s1"))

    def test_load_config_expands_tilde(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / "my.toml"
            cfg.write_text('apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
                loaded = load_config("~/my.toml", migrate=False)
            self.assertEqual(loaded.apikey, "k")

    def test_sqlite_readonly_uri_handles_unc(self):
        fake_unc = mock.MagicMock()
        fake_resolved = mock.MagicMock()
        fake_resolved.__str__ = lambda _self: "\\\\server\\share\\state.db"
        fake_resolved.as_uri.return_value = "file://server/share/state.db"
        fake_unc.resolve.return_value = fake_resolved
        self.assertEqual(
            nekopull._sqlite_readonly_uri(fake_unc),
            "file:////server/share/state.db?mode=ro",
        )

    def test_subdir_rejects_drive_prefix_and_trailing_dots(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("D:/evil", "C:rel", "folder.", "CON.txt"):
                path = write_config(
                    tmp, f'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nsubdir = "{bad}"\n'
                )
                with self.assertRaises(ConfigError):
                    load_config(path, migrate=False)
        self.assertEqual(nekopull._safe_subdir_name("Title. .", "s1"), "Title")

    def test_headless_unhandled_exception_logged_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "nekopull.log"
            cfg_path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.sys.stderr", None), \
                    mock.patch("nekopull._default_log_path", return_value=log_path), \
                    mock.patch("nekopull.secret_store_available", return_value=False), \
                    mock.patch("nekopull._run_once", side_effect=OSError("disk full")):
                code = nekopull.main(["--config", str(cfg_path), "run"])
            self.assertEqual(code, 2)
            content = log_path.read_text(encoding="utf-8")
            self.assertIn("ERROR unhandled error", content)
            self.assertIn("OSError: disk full", content)

    def test_completion_equals_forms(self):
        bash_script = nekopull._bash_completion()
        zsh_script = nekopull._zsh_completion()
        self.assertIn('printf \'%s\\n\' "${COMP_WORDS[i+2]}"', bash_script)
        self.assertIn('if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi', bash_script)
        self.assertIn("local prefix=${cur%%=*}", zsh_script)
        self.assertIn("compset -P '*='", zsh_script)
        self.assertIn("[[ -z $title || $title == $id ]]", zsh_script)
        self.assertIn("while IFS=$'\\t' read -r id title _; do", zsh_script)

    def test_unmapped_special_s00_does_not_hijack_season_one(self):
        episodes = {
            "ep1": {
                "id": 1,
                "season": 1,
                "episode": 1,
                "absolute": 1,
                "airDateUtc": "2020-01-01T00:00:00Z",
            },
            "sp1": {
                "id": 2,
                "season": 0,
                "episode": 1,
                "absolute": None,
                "airDateUtc": "2020-01-08T00:00:00Z",
            },
        }
        rel = nekopull.release_from_item(
            {"title": "[Group] Show S00E01 1080p.mkv", "infohash": "a" * 40},
            episodes,
        )
        self.assertEqual((rel.season, rel.episode), (0, 1))
        rel_cross = nekopull.release_from_item(
            {"title": "[Group] Show 0x01 1080p.mkv", "infohash": "b" * 40},
            episodes,
        )
        self.assertEqual((rel_cross.season, rel_cross.episode), (0, 1))

    def test_load_config_wraps_os_error_as_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config(tmp, migrate=False)

    def test_load_config_validates_before_migrating_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            no_shows = write_config(tmp, 'apikey = "plain"\n')
            with mock.patch("nekopull.secret_store_available", return_value=True), \
                    mock.patch("nekopull.store_secret") as store:
                with self.assertRaises(ConfigError):
                    load_config(no_shows, migrate=True)
            store.assert_not_called()

            bad_interval = write_config(
                tmp, 'apikey = "plain"\ninterval = "0m"\n\n[[show]]\nmedia_id = "s1"\n'
            )
            with mock.patch("nekopull.secret_store_available", return_value=True), \
                    mock.patch("nekopull.store_secret") as store:
                with self.assertRaises(ConfigError):
                    load_config(bad_interval, migrate=True)
            store.assert_not_called()
            self.assertIn('apikey = "plain"', bad_interval.read_text(encoding="utf-8"))

    def test_secret_reads_preserve_boundary_whitespace(self):
        with mock.patch("nekopull.sys.platform", "linux"), \
                mock.patch("nekopull.secret_tool_available", return_value=True), \
                mock.patch(
                    "nekopull.subprocess.run",
                    return_value=SimpleNamespace(returncode=0, stdout="  p@ss  \n", stderr=""),
                ):
            self.assertEqual(nekopull.read_secret("client-password"), "  p@ss  ")

        raw = "  w@ss  ".encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(raw))(*raw)
        cred = nekopull._CREDENTIALW(
            Type=nekopull._CRED_TYPE_GENERIC,
            TargetName="nekopull/client-password",
            CredentialBlobSize=len(raw),
            CredentialBlob=buf,
            UserName="client-password",
        )

        class FakeDll:
            def CredReadW(self, _target, _cred_type, _flags, out_ptr):  # noqa: N802
                out_ptr._obj.contents = cred
                return 1

            def CredFree(self, _ptr):  # noqa: N802
                pass

        with mock.patch("nekopull.sys.platform", "win32"), \
                mock.patch("nekopull._wincred_dll", return_value=FakeDll()):
            self.assertEqual(nekopull._wincred_read("client-password"), "  w@ss  ")

    def test_zero_interval_rejected(self):
        for bad in ("0s", "0m", "0h", "0d"):
            with self.assertRaises(ConfigError):
                nekopull._parse_interval(bad)

    def test_stub_config_four_quote_multiline_and_non_string_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = """foo""""\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.sys.platform", "linux"), \
                    mock.patch("nekopull.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ):
                cfg = load_config(path)
            self.assertEqual(cfg.apikey, 'foo"')
            self.assertEqual(load_config(path, migrate=False, resolve=False).apikey, "")

            non_str = write_config(
                tmp, 'apikey = "k"\n\n[client]\npassword = 123456\n\n[[show]]\nmedia_id = "s1"\n'
            )
            with mock.patch("nekopull.secret_store_available", return_value=True), \
                    mock.patch("nekopull.store_secret") as store:
                with self.assertRaises(ConfigError):
                    load_config(non_str, migrate=True)
            store.assert_not_called()

    def test_load_config_rejects_wrong_toml_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_configs = [
                'defaults = 1\n\n[[show]]\nmedia_id = "s1"\n',
                'show = [123]\n',
                'apikey = "k"\n\n[defaults]\ntype = 123\n\n[[show]]\nmedia_id = "s1"\n',
                'apikey = "k"\nstate_path = 123\n\n[[show]]\nmedia_id = "s1"\n',
                'apikey = "k"\n\n[client]\nurl = "localhost"\n\n[[show]]\nmedia_id = "s1"\n',
            ]
            for body in bad_configs:
                path = write_config(tmp, body)
                with self.assertRaises(ConfigError, msg=body):
                    load_config(path, migrate=False)


class ClientRegistryTest(unittest.TestCase):
    def test_transmission_is_registered(self):
        self.assertIsInstance(make_client(ClientConfig()), Transmission)

    def test_unknown_backend(self):
        with self.assertRaises(ConfigError):
            make_client(ClientConfig(type="rtorrent"))


class ShowManagementTest(unittest.TestCase):
    def test_dump_config_toml_round_trips_special_values(self):
        raw = {
            "apikey": "keyring",
            "interval": "6h",
            "client": {"type": "transmission", "url": "http://127.0.0.1:9091/transmission/rpc", "download_dir": 'D:\\Anime\\"Active"'},
            "defaults": {"levels": [0, 1], "codec": ["h265", "av1"], "batch": False, "groups": []},
            "show": [
                {
                    "media_id": "s1539",
                    "title": '薬屋のひとりごと — "第2期" \\ Test',
                    "begin": 55,
                    "levels": [0, 2],
                    "subdir": "Apothecary Diaries",
                    "hardsub": False,
                }
            ],
        }
        dumped = nekopull._dump_config_toml(raw)
        self.assertEqual(nekopull.tomllib.loads(dumped), raw)

    def test_show_title_parsed_and_displayed_by_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.db"
            path = write_config(
                tmp,
                f'state_path = {json.dumps(str(state_path))}\n\n'
                '[[show]]\nmedia_id = "s1"\ntitle = "Config Title One"\n\n'
                '[[show]]\nmedia_id = "s2"\ntitle = "  Config Title Two  "\n\n'
                '[[show]]\nmedia_id = "s3"\n',
            )
            with State(state_path) as state:
                state.record_media("s1", "State Polled Title")
            config = load_config(path, migrate=False)
            self.assertEqual(config.shows[0].title, "Config Title One")
            self.assertEqual(config.shows[1].title, "Config Title Two")
            self.assertIsNone(config.shows[2].title)
            self.assertNotIn("title", config.shows[0].overrides())

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(nekopull.command_list(config), 0)
            lines = out.getvalue().splitlines()
            self.assertEqual(lines[0], "s1\tState Polled Title")
            self.assertEqual(lines[1], "s2\tConfig Title Two")
            self.assertEqual(lines[2], "s3\ts3")

            bad = write_config(tmp, '[[show]]\nmedia_id = "s1"\ntitle = 123\n')
            with self.assertRaises(ConfigError):
                load_config(bad, migrate=False)

    def test_cli_add_creates_and_appends_without_keyring(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "sub" / "config.toml"
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = nekopull.main([
                    "--config", str(cfg_path),
                    "add", "s1539",
                    "--title", "薬屋のひとりごと",
                    "--levels", "0,1",
                    "--codec", "h265", "--codec", "av1",
                    "--audio", "ja",
                    "--subs", "en,enm",
                    "--begin", "S02E01",
                    "--batch",
                    "--no-mtl",
                    "--subdir", "false",
                ])
            self.assertEqual(code, 0)
            self.assertTrue(cfg_path.exists())
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(cfg_path.stat().st_mode), 0o600)
            loaded = load_config(cfg_path, migrate=False)
            show = loaded.shows[0]
            self.assertEqual(show.media_id, "s1539")
            self.assertEqual(show.title, "薬屋のひとりごと")
            self.assertEqual(show.levels, [0, 1])
            self.assertEqual(show.codecs, ["h265", "av1"])
            self.assertEqual(show.audio, ["ja"])
            self.assertEqual(show.subs, ["en", "enm"])
            self.assertEqual(show.begin, (2, 1))
            self.assertTrue(show.allow_batch)
            self.assertIs(show.mtl, False)
            self.assertIs(show.subdir, False)

            with mock.patch("nekopull.media_title", return_value="Fire Force") as fetch, \
                    contextlib.redirect_stdout(io.StringIO()):
                code2 = nekopull.main(["--config", str(cfg_path), "add", "s4147", "--fetch-title", "--begin", "55"])
            self.assertEqual(code2, 0)
            fetch.assert_called_once_with("", "s4147")
            loaded2 = load_config(cfg_path, migrate=False)
            self.assertEqual([s.media_id for s in loaded2.shows], ["s1539", "s4147"])
            self.assertEqual(loaded2.shows[1].title, "Fire Force")
            self.assertEqual(loaded2.shows[1].begin, 55)

    def test_cli_add_rejects_duplicates_and_invalid_values_without_touching_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "keyring"\n\n[[show]]\nmedia_id = "s1"\ntitle = "One"\n')
            before = path.read_text(encoding="utf-8")
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "add", "S1"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--levels", "abc"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--begin", "nope"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "bad id"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--dry-run"]), 0)
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_cli_edit_updates_unsets_and_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "keyring"\n\n[[show]]\nmedia_id = "s1"\ntitle = "Old"\nlevels = [0]\nmtl = false\n',
            )
            if sys.platform != "win32":
                os.chmod(path, 0o600)
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = nekopull.main([
                    "--config", str(path),
                    "edit", "S1",
                    "--title", "New Title",
                    "--groups", "",
                    "--subdir", "Custom Folder",
                    "--unset", "levels",
                    "--unset", "mtl",
                ])
            self.assertEqual(code, 0)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            show = load_config(path, migrate=False, resolve=False).shows[0]
            self.assertEqual(show.media_id, "s1")
            self.assertEqual(show.title, "New Title")
            self.assertEqual(show.groups, [])
            self.assertEqual(show.subdir, "Custom Folder")
            self.assertIsNone(show.levels)
            self.assertIsNone(show.mtl)

            before = path.read_text(encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "missing", "--title", "x"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1", "--title", "x", "--unset", "title"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1", "--type", "invalid"]), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_cli_remove_and_forget(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.db"
            path = write_config(
                tmp,
                'apikey = "keyring"\n'
                f'state_path = {json.dumps(str(state_path))}\n\n'
                '[[show]]\nmedia_id = "s1"\ntitle = "One"\n\n'
                '[[show]]\nmedia_id = "s2"\ntitle = "Two"\n',
            )
            with State(state_path) as state:
                state.record_media("s1", "One")
                state.record("s1", make_release(infohash="ih1", season=1, episode=1))
                state.mark_polled("s1", 1000)
                state.record("s2", make_release(infohash="ih2", season=1, episode=2))

            before = path.read_text(encoding="utf-8")
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                # Atomic: unknown id leaves s1 and state untouched
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "s1", "unknown", "--forget"]), 2)
                # Dry run leaves both untouched
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "s1", "--forget", "--dry-run"]), 0)
            self.assertEqual(path.read_text(encoding="utf-8"), before)
            with State(state_path, readonly=True) as state:
                self.assertEqual(state.episodes("s1"), [(1, 1)])

            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "S1", "--forget"]), 0)
            loaded = load_config(path, migrate=False, resolve=False)
            self.assertEqual([s.media_id for s in loaded.shows], ["s2"])
            with State(state_path, readonly=True) as state:
                self.assertEqual(state.episodes("s1"), [])
                self.assertIsNone(state.last_poll("s1"))
                self.assertEqual(state.episodes("s2"), [(1, 2)])

            # Removing the last show leaves valid TOML without `show = []`
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "s2"]), 0)
            parsed = nekopull.tomllib.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("show", parsed)

    def test_cli_edit_multiple_ids_and_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "keyring"\n\n'
                '[[show]]\nmedia_id = "s1"\n\n'
                '[[show]]\nmedia_id = "s2"\ntitle = "Existing"\n\n'
                '[[show]]\nmedia_id = "s3"\nlevels = [0]\n',
            )
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = nekopull.main([
                    "--config", str(path),
                    "edit", "S1", "s3", "s1",
                    "--codec", "h265",
                ])
            self.assertEqual(code, 0)
            cfg = load_config(path, migrate=False, resolve=False)
            self.assertEqual(cfg.shows[0].codecs, ["h265"])
            self.assertIsNone(cfg.shows[1].codecs)
            self.assertEqual(cfg.shows[2].codecs, ["h265"])

            titles = {"s1": "First Show", "s2": "Second Show", "s3": "Third Show"}
            with mock.patch("nekopull.read_secret", side_effect=AssertionError("keyring used")), \
                    mock.patch("nekopull.media_title", side_effect=lambda _k, mid: titles[mid]), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    nekopull.main(["--config", str(path), "edit", "--all", "--fetch-title"]),
                    0,
                )
            cfg2 = load_config(path, migrate=False, resolve=False)
            self.assertEqual([s.title for s in cfg2.shows], ["First Show", "Second Show", "Third Show"])

            # --dry-run leaves disk untouched
            before = path.read_text(encoding="utf-8")
            with mock.patch("nekopull.media_title", return_value="Changed"), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    nekopull.main(["--config", str(path), "edit", "--all", "--fetch-title", "--dry-run"]),
                    0,
                )
            self.assertEqual(path.read_text(encoding="utf-8"), before)

            # Partial lookup failure updates remaining shows and returns 1
            def partial(_k, mid):
                if mid == "s2":
                    raise nekopull.NekobtError("temporary failure")
                return f"Updated {mid}"

            with mock.patch("nekopull.media_title", side_effect=partial), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    nekopull.main(["--config", str(path), "edit", "--all", "--fetch-title"]),
                    1,
                )
            cfg3 = load_config(path, migrate=False, resolve=False)
            self.assertEqual([s.title for s in cfg3.shows], ["Updated s1", "Second Show", "Updated s3"])

            # Error rejections leave disk untouched
            before_err = path.read_text(encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "--codec", "av1"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1", "--all", "--codec", "av1"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1", "s2", "--title", "Same"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1", "missing", "--codec", "av1"]), 2)
                empty_path = Path(tmp) / "empty.toml"
                empty_path.write_text('apikey = "k"\n', encoding="utf-8")
                self.assertEqual(nekopull.main(["--config", str(empty_path), "edit", "--all", "--fetch-title"]), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), before_err)


if __name__ == "__main__":
    unittest.main()
