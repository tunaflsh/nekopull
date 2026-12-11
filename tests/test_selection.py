#!/usr/bin/env python3
"""Tests for release filtering, ranking, and episode selection."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nekopull  # noqa: E402
from nekopull import Defaults, State, passes_filters, rank, select  # noqa: E402
from tests.helpers import HASH, make_release  # noqa: E402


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

    def test_begin_skips_older_episodes(self):
        settings = Defaults()
        begin = (3, 7)
        self.assertFalse(passes_filters(make_release(season=3, episode=6), settings, begin))
        self.assertTrue(passes_filters(make_release(season=3, episode=7), settings, begin))
        self.assertTrue(passes_filters(make_release(season=4, episode=1), settings, begin))

    def test_absolute_begin_filters_by_absolute_number(self):
        settings = Defaults()
        self.assertFalse(passes_filters(make_release(absolute=54), settings, 55))
        self.assertTrue(passes_filters(make_release(absolute=55), settings, 55))
        # releases without an absolute episode number must not bypass an integer begin
        self.assertFalse(passes_filters(make_release(absolute=None), settings, 55))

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

    def test_rank_respects_groups_preference_order(self):
        settings = Defaults(resolutions=["1080p"], groups=["FirstGroup", "SecondGroup"])
        first = make_release(group="firstgroup")
        second = make_release(group="secondgroup")
        other = make_release(group="other")
        self.assertLess(rank(first, settings), rank(second, settings))
        self.assertLess(rank(second, settings), rank(other, settings))

    def test_groups_acts_as_hard_filter_when_set(self):
        settings = Defaults(resolutions=["1080p"], groups=["ToonsHub"])
        self.assertTrue(passes_filters(make_release(group="toonshub"), settings))
        self.assertFalse(passes_filters(make_release(group="lbe3l"), settings))
        self.assertFalse(passes_filters(make_release(group=None), settings))
        self.assertTrue(passes_filters(make_release(group="lbe3l"), Defaults(resolutions=["1080p"])))

    def test_uploading_group_ignores_credited_source_groups(self):
        # Credited source groups carry uploading_group=False and must not match a group filter.
        lbe3l_item = {
            "title": "[LbE3L] Overgeared S01E11 [1080p CUSTOM WEBRip AV1]",
            "infohash": "a" * 40,
            "groups": [
                {"name": "lbe3l", "display_name": "LbE3L", "uploading_group": True},
                {"name": "toonshub", "display_name": "ToonsHub", "uploading_group": False},
                {"name": "varyg", "display_name": "VARYG", "uploading_group": False},
            ],
        }
        toonshub_item = {
            "title": "[ToonsHub] Overgeared S01E11 1080p CR WEB-DL H.264",
            "infohash": "b" * 40,
            "groups": [
                {"name": "toonshub", "display_name": "ToonsHub", "uploading_group": True},
            ],
        }
        credited_only_item = {
            "title": "[Anon] Overgeared S01E11 1080p",
            "infohash": "c" * 40,
            "groups": [
                {"name": "toonshub", "display_name": "ToonsHub", "uploading_group": False},
            ],
        }
        lbe3l = nekopull.release_from_item(lbe3l_item, {})
        toonshub = nekopull.release_from_item(toonshub_item, {})
        credited_only = nekopull.release_from_item(credited_only_item, {})
        self.assertEqual(lbe3l.groups, ("lbe3l",))
        self.assertEqual(lbe3l.group, "lbe3l")
        self.assertEqual(toonshub.groups, ("toonshub",))
        self.assertEqual(credited_only.groups, ())
        self.assertIsNone(credited_only.group)

        settings = Defaults(resolutions=["1080p"], groups=["toonshub"])
        self.assertFalse(passes_filters(lbe3l, settings))
        self.assertFalse(passes_filters(credited_only, settings))
        self.assertTrue(passes_filters(toonshub, settings))
        # Even when LbE3L is newer (earlier in the feed), select() rejects it and picks ToonsHub.
        picks = select([lbe3l, credited_only, toonshub], settings)
        self.assertEqual([r.infohash for r in picks], [toonshub.infohash])
        # When no ToonsHub release is available, select() waits rather than falling back to LbE3L.
        self.assertEqual(select([lbe3l, credited_only], settings), [])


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

    def test_split_cour_packs_stay_independent_and_cover_exact_episodes(self):
        settings = Defaults(resolutions=["1080p"], allow_batch=True, groups=["pref", "other"])
        p1_cov = tuple((4, e) for e in range(1, 17))
        p2_cov = tuple((4, e) for e in range(17, 29))
        part1 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="pack1111",
            title="Show S04 Part 1",
            group="pref",
            covered_episodes=p1_cov,
            url="https://nekobt.to/torrents/1001",
        )
        part2 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="pack2222",
            title="Show S04 Part 2",
            group="pref",
            covered_episodes=p2_cov,
            url="https://nekobt.to/torrents/1002",
        )
        full_lower = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="pack3333",
            title="Show S04 Full",
            group="other",
            covered_episodes=p1_cov + p2_cov,
        )
        ep10 = make_release(
            season=4, episode=10, infohash="ep100000", title="Show S04E10", group="pref"
        )
        ep29 = make_release(
            season=4, episode=29, infohash="ep290000", title="Show S04E29", group="pref"
        )

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "state.db"
            with State(db_path) as state:
                # Both preferred split-cour parts win over lower-ranked full pack,
                # and ep10 (inside Part 1) is skipped while ep29 (uncovered) is picked.
                picks = select(
                    [ep10, ep29, full_lower, part2, part1],
                    settings,
                    media_id="s824",
                    state=state,
                )
                self.assertEqual([r.infohash for r in picks], ["pack1111", "pack2222", "ep290000"])

                # Record only Part 1: E01..E16 are now blocked, Part 2 and E29 stay eligible.
                state.record("s824", part1)
                self.assertTrue(state.has_episode("s824", 4, 1))
                self.assertTrue(state.has_episode("s824", 4, 16))
                self.assertFalse(state.has_episode("s824", 4, 17))
                picks2 = select(
                    [ep10, ep29, part2, part1],
                    settings,
                    media_id="s824",
                    state=state,
                )
                self.assertEqual([r.infohash for r in picks2], ["pack2222", "ep290000"])

    def test_weekly_episode_blocks_overlapping_pack_but_not_other_cour(self):
        settings = Defaults(resolutions=["1080p"], allow_batch=True)
        part1 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p1hash",
            title="S04 Part 1",
            covered_episodes=tuple((4, e) for e in range(1, 17)),
        )
        part2 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p2hash",
            title="S04 Part 2",
            covered_episodes=tuple((4, e) for e in range(17, 29)),
        )
        with tempfile.TemporaryDirectory() as tmp:
            with State(Path(tmp) / "state.db") as state:
                state.record("s824", make_release(season=4, episode=5, infohash="single05"))
                picks = select([part1, part2], settings, media_id="s824", state=state)
                self.assertEqual([r.infohash for r in picks], ["p2hash"])

    def test_begin_tuple_accepts_part2_pack_and_rejects_part1_pack(self):
        settings = Defaults(resolutions=["1080p"], allow_batch=True)
        part1 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p1hash",
            covered_episodes=tuple((4, e) for e in range(1, 17)),
        )
        part2 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p2hash",
            covered_episodes=tuple((4, e) for e in range(17, 29)),
        )
        self.assertFalse(passes_filters(part1, settings, begin=(4, 17)))
        self.assertTrue(passes_filters(part2, settings, begin=(4, 17)))

    def test_state_legacy_migration_readonly_backfill_and_forget(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE grabbed (
                    infohash   TEXT PRIMARY KEY,
                    media_id   TEXT NOT NULL,
                    season     INTEGER NOT NULL,
                    episode    INTEGER NOT NULL,
                    title      TEXT NOT NULL,
                    level      INTEGER,
                    grabbed_at TEXT NOT NULL
                );
                CREATE TABLE polls (
                    media_id  TEXT PRIMARY KEY,
                    polled_at INTEGER NOT NULL
                );
                CREATE TABLE media (
                    media_id   TEXT PRIMARY KEY,
                    title      TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT INTO grabbed (infohash, media_id, season, episode, title, level, grabbed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("oldhash1", "s1", 3, 9, "Show S03E09", 3, "2026-01-01T00:00:00+00:00"),
            )
            conn.commit()
            conn.close()

            # Readonly works on an un-migrated DB without modifying it
            with State(db_path, readonly=True) as ro:
                self.assertEqual(ro.episode_details("s1"), [("S03E09", 3, 9, "Show S03E09", "")])
                self.assertTrue(ro.has_episode("s1", 3, 9))
                self.assertEqual(ro.count("s1", (3, 9)), 1)

            # Read-write migrates url + grabbed_episodes and backfills url by exact infohash
            with State(db_path) as rw:
                self.assertTrue(rw.backfill_url("oldhash1", "https://nekobt.to/torrents/555"))
                # Does not overwrite an already populated URL or unmatched infohash
                self.assertFalse(rw.backfill_url("oldhash1", "https://nekobt.to/torrents/999"))
                self.assertFalse(rw.backfill_url("missing", "https://nekobt.to/torrents/777"))
                self.assertEqual(
                    rw.episode_details("s1"),
                    [("S03E09", 3, 9, "Show S03E09", "https://nekobt.to/torrents/555")],
                )
                pack = make_release(
                    season=4,
                    episode=0,
                    batch=True,
                    infohash="packhash",
                    title="Show S04 Part 1",
                    covered_episodes=((4, 1), (4, 2), (4, 5)),
                    url="https://nekobt.to/torrents/888",
                )
                rw.record("s1", pack)
                # Forgetting a middle/covered episode inside a pack is a strict no-op.
                self.assertEqual(rw.count("s1", "S04E05"), 0)
                self.assertEqual(rw.forget("s1", "S04E05"), 0)
                self.assertTrue(rw.has_episode("s1", 4, 5))
                self.assertEqual(rw.covering_packs("s1", 4, 5), ["S04E01-E02,S04E05"])
                # Forgetting the exact canonical pack spec removes both grabbed & grabbed_episodes.
                self.assertEqual(rw.count("s1", "S04E01-E02,S04E05"), 1)
                self.assertEqual(rw.forget("s1", "S04E01-E02,S04E05"), 1)
                self.assertFalse(rw.has_episode("s1", 4, 1))
                self.assertFalse(rw.has_episode("s1", 4, 2))
                self.assertFalse(rw.has_episode("s1", 4, 5))
                self.assertEqual(
                    rw.episode_details("s1"),
                    [("S03E09", 3, 9, "Show S03E09", "https://nekobt.to/torrents/555")],
                )

    def test_select_compares_against_canonical_merged_intervals_and_pulls_gaps(self):
        settings = Defaults(resolutions=["1080p"], allow_batch=True)
        part1 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p1hash",
            title="S04 Part 1",
            covered_episodes=tuple((4, e) for e in range(1, 17)),
        )
        ep18 = make_release(season=4, episode=18, infohash="ep18", title="S04E18")
        ep29 = make_release(season=4, episode=29, infohash="ep29", title="S04E29")
        part2 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p2hash",
            title="S04 Part 2",
            covered_episodes=tuple((4, e) for e in range(17, 29)),
        )
        unmapped_s4 = make_release(season=4, episode=0, batch=True, infohash="unmap4", title="S04 Unmapped")

        with tempfile.TemporaryDirectory() as tmp:
            with State(Path(tmp) / "state.db") as state:
                state.record("s824", part1)
                state.record("s824", ep18)
                self.assertEqual(state.covered_intervals("s824"), [(4, 1, 16), (4, 18, 18)])

                feed = [make_release(season=4, episode=e, infohash=f"e{e}") for e in range(1, 21)]
                picks = select(feed, settings, media_id="s824", state=state)
                self.assertEqual([r.episode for r in picks], [17, 19, 20])

                # Any recorded episode or pack in season 4 blocks an incoming unmapped S04 pack
                self.assertEqual(select([unmapped_s4], settings, media_id="s824", state=state), [])

                # Forgetting Part 1 re-opens E01..E16, while Part 2 in state stays untouched
                state.forget("s824", "S04E18")
                state.record("s824", ep29)
                self.assertEqual(
                    [r.infohash for r in select([part2], settings, media_id="s824", state=state)],
                    ["p2hash"],
                )
                state.record("s824", part2)
                self.assertEqual(state.covered_intervals("s824"), [(4, 1, 29)])
                self.assertEqual(state.forget("s824", "S04E01-E16"), 1)
                self.assertEqual(state.covered_intervals("s824"), [(4, 17, 29)])
                picks_after_forget = select([part1, part2], settings, media_id="s824", state=state)
                self.assertEqual([r.infohash for r in picks_after_forget], ["p1hash"])

    def test_unmapped_pack_covers_whole_season_both_directions(self):
        settings = Defaults(resolutions=["1080p"], allow_batch=True)
        unmapped_s4 = make_release(
            season=4, episode=0, batch=True, infohash="u4a", title="S04 Pack A"
        )
        unmapped_s4_b = make_release(
            season=4, episode=0, batch=True, infohash="u4b", title="S04 Pack B"
        )
        mapped_p1 = make_release(
            season=4,
            episode=0,
            batch=True,
            infohash="p1",
            title="S04 Part 1",
            covered_episodes=((4, 1), (4, 2)),
        )
        ep4_1 = make_release(season=4, episode=1, infohash="e41", title="S04E01")
        ep5_1 = make_release(season=5, episode=1, infohash="e51", title="S05E01")
        unmapped_s0 = make_release(
            season=0, episode=0, batch=True, infohash="u0a", title="S00 Pack A"
        )
        unmapped_s0_b = make_release(
            season=0, episode=0, batch=True, infohash="u0b", title="S00 Pack B"
        )
        ep1_1 = make_release(season=1, episode=1, infohash="e11", title="S01E01")

        # Within the same run: unmapped S04 blocks mapped S04E01-E02 and single S04E01,
        # while still allowing S05E01.
        same_run = select([unmapped_s4, mapped_p1, ep4_1, ep5_1], settings)
        self.assertEqual([r.infohash for r in same_run], ["u4a", "e51"])

        with tempfile.TemporaryDirectory() as tmp:
            with State(Path(tmp) / "state.db") as state:
                # Recorded unmapped S04 pack blocks S04 singles, S04 mapped packs, and other S04 packs
                state.record("s824", unmapped_s4)
                picks = select([unmapped_s4_b, mapped_p1, ep4_1, ep5_1], settings, media_id="s824", state=state)
                self.assertEqual([r.infohash for r in picks], ["e51"])

                # Forgetting S04 unblocks season 4
                self.assertEqual(state.forget("s824", "S04"), 1)
                self.assertEqual(state.count("s824", "S04"), 0)
                self.assertEqual(
                    [r.infohash for r in select([ep4_1], settings, media_id="s824", state=state)],
                    ["e41"],
                )

                # Unmapped S00 pack only deduplicates against S00 and does not block S01E01
                state.record("s824", unmapped_s0)
                picks_s0 = select([unmapped_s0_b, ep1_1], settings, media_id="s824", state=state)
                self.assertEqual([r.infohash for r in picks_s0], ["e11"])


if __name__ == "__main__":
    unittest.main()
