#!/usr/bin/env python3
"""Tests for episode, tag, and release parsing."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nekopull  # noqa: E402
from nekopull import Defaults, parse_episode, passes_filters, release_from_item, split_tags  # noqa: E402
from tests.helpers import EPISODES, ITEM  # noqa: E402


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
        self.assertEqual(release.covered_episodes, ((3, 6), (3, 7)))
        self.assertEqual(release_from_item(ITEM, EPISODES).covered_episodes, ())
        unmapped_pack = dict(ITEM, media_episode_ids=[], title="Show S04 Batch 1080p", batch=True)
        self.assertEqual(release_from_item(unmapped_pack, EPISODES).covered_episodes, ())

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

    def test_mapped_early_release_accepted_while_unmapped_announced_rejected(self):
        # Mapped releases are trusted even when airDateUtc is TBA or still in the future
        # (e.g. early streaming drops whose TV broadcast date has not arrived yet).
        announced = dict(ITEM, media_episode_ids=["546148"])
        self.assertTrue(release_from_item(announced, EPISODES).aired)
        future_eps = {
            "550836": {
                "id": 550836,
                "season": 1,
                "episode": 12,
                "absolute": 12,
                "airDateUtc": "2099-12-18T14:30:00Z",
            }
        }
        early_mapped = dict(ITEM, media_episode_ids=["550836"], title="Overgeared S01E12 1080p")
        self.assertTrue(release_from_item(early_mapped, future_eps).aired)
        # Unmapped title guesses matching an unaired episode are still rejected.
        unmapped_announced = dict(ITEM, media_episode_ids=[], title="[X] Show S03E08 1080p")
        self.assertFalse(release_from_item(unmapped_announced, EPISODES).aired)
        unmapped_abs = dict(ITEM, media_episode_ids=[], title="[X] Show - 56 [1080p]")
        self.assertFalse(release_from_item(unmapped_abs, EPISODES).aired)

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


if __name__ == "__main__":
    unittest.main()
