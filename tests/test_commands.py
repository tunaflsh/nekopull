#!/usr/bin/env python3
"""Tests for State and CLI commands (run, list, forget, verify, lookup, add, remove, edit)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nekopull  # noqa: E402
from nekopull import (  # noqa: E402
    ConfigError,
    State,
    cli as nekopull_cli,
    config as nekopull_config,
    load_config,
    state as nekopull_state,
)
from nekopull.commands import (  # noqa: E402
    lookup as nekopull_lookup,
    manage as nekopull_manage,
    run as nekopull_run,
)
from tests.helpers import make_release, state_config, write_config  # noqa: E402


class StateTest(unittest.TestCase):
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

    def test_readonly_state_with_special_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "folder with space" / "state #1.db"
            with State(db_path) as state:
                state.record("s1", make_release(season=1, episode=2))
            with State(db_path, readonly=True) as ro:
                self.assertEqual(ro.episodes("s1"), [(1, 2)])

    def test_sqlite_readonly_uri_handles_unc(self):
        fake_unc = mock.MagicMock()
        fake_resolved = mock.MagicMock()
        fake_resolved.__str__ = lambda _self: "\\\\server\\share\\state.db"
        fake_resolved.as_uri.return_value = "file://server/share/state.db"
        fake_unc.resolve.return_value = fake_resolved
        self.assertEqual(
            nekopull_state._sqlite_readonly_uri(fake_unc),
            "file:////server/share/state.db?mode=ro",
        )


class CommandsTest(unittest.TestCase):
    def _config(
        self,
        tmp: str,
        shows: str = '[[show]]\nmedia_id = "s1"\n',
        *,
        allow_empty_shows: bool = False,
    ):
        return state_config(tmp, shows, allow_empty_shows=allow_empty_shows)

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

            # Missing state.db is not created on dry-run.
            missing_buf = io.StringIO()
            with contextlib.redirect_stdout(missing_buf):
                self.assertEqual(nekopull.command_forget(config, options), 0)
            self.assertFalse(config.state_path.exists())
            missing_out = missing_buf.getvalue()
            self.assertIn("would forget s1: nothing recorded; last-poll time would be cleared", missing_out)
            self.assertIn("dry-run: state was not changed; the torrents themselves are untouched", missing_out)

            # Pre-existing state.db is opened read-only and remains unchanged.
            with State(config.state_path) as state:
                state.record("s1", make_release(season=1, episode=1))
                state.mark_polled("s1", 1234)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertEqual(nekopull.command_forget(config, options), 0)
            out = buffer.getvalue()
            self.assertIn("would forget s1: 1 episode(s); last-poll time would be cleared", out)
            self.assertIn("dry-run: state was not changed; the torrents themselves are untouched", out)
            with State(config.state_path) as state:
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertEqual(state.last_poll("s1"), 1234)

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
                state.record("s1", make_release(season=3, episode=9, title="Ep Nine", url="https://nekobt.to/torrents/9"))
                state.record("s1", make_release(season=3, episode=7, infohash="b", title="Ep Seven"))
                state.record(
                    "s1",
                    make_release(
                        season=4,
                        episode=0,
                        batch=True,
                        infohash="p1",
                        title="Season 4 Part 1",
                        covered_episodes=tuple((4, e) for e in range(1, 17)),
                        url="https://nekobt.to/torrents/41",
                    ),
                )
                state.record(
                    "s1",
                    make_release(
                        season=5,
                        episode=0,
                        batch=True,
                        infohash="p2",
                        title="Season 5 Batch",
                    ),
                )
                state.record(
                    "s1",
                    make_release(
                        season=1,
                        episode=0,
                        batch=True,
                        infohash="p3",
                        title="Dual Season Batch",
                        covered_episodes=((1, 1), (1, 2), (2, 1), (2, 2)),
                    ),
                )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list", "s1"])
            self.assertEqual(code, 0)
            self.assertEqual(
                buffer.getvalue().splitlines(),
                [
                    "S01E01-E02,S02E01-E02\tDual Season Batch",
                    "S03E07\tEp Seven",
                    "S03E09\tEp Nine",
                    "S04E01-E16\tSeason 4 Part 1",
                    "S05\tSeason 5 Batch",
                ],
            )

            tty_buf = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=True), \
                    mock.patch("nekopull.cli._supports_hyperlinks", return_value=True), \
                    contextlib.redirect_stdout(tty_buf):
                code = nekopull.main(["--config", str(path), "list", "s1"])
            self.assertEqual(code, 0)
            tty_lines = tty_buf.getvalue().splitlines()
            self.assertEqual(tty_lines[0], "S01E01-E02,S02E01-E02  Dual Season Batch")
            self.assertEqual(tty_lines[1], "S03E07                 Ep Seven")
            self.assertEqual(
                tty_lines[2],
                "S03E09                 \x1b]8;;https://nekobt.to/torrents/9\x1b\\Ep Nine\x1b]8;;\x1b\\",
            )
            self.assertEqual(
                tty_lines[3],
                "S04E01-E16             \x1b]8;;https://nekobt.to/torrents/41\x1b\\Season 4 Part 1\x1b]8;;\x1b\\",
            )
            self.assertEqual(tty_lines[4], "S05                    Season 5 Batch")

            # Dropped --episodes flag is rejected by the parser
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                nekopull.main(["--config", str(path), "list", "--episodes", "s1"])
            self.assertEqual(cm.exception.code, 2)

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
                code = nekopull.main(["--config", str(path), "list", "s1"])
            self.assertEqual(code, 0)
            self.assertEqual(buffer.getvalue(), "")
            self.assertFalse(state_path.exists())

    def test_list_episodes_is_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            with State(config.state_path) as state:
                state.record("s1", make_release(season=2, episode=4, title="Ep Four"))
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = nekopull.command_list(config, SimpleNamespace(media_id="S1"))
            self.assertEqual(code, 0)
            self.assertEqual(buffer.getvalue().splitlines(), ["S02E04\tEp Four"])

    def test_list_links_show_names_only_on_tty(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            with State(config.state_path) as state:
                state.record_media("s1", "Canonical One")
            tty_buf = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=True), \
                    mock.patch("nekopull.cli._supports_hyperlinks", return_value=True), \
                    contextlib.redirect_stdout(tty_buf):
                self.assertEqual(nekopull.command_list(config), 0)
            self.assertEqual(
                tty_buf.getvalue().splitlines(),
                ["s1  \x1b]8;;https://nekobt.to/media/s1\x1b\\Canonical One\x1b]8;;\x1b\\"],
            )
            plain_buf = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=False), \
                    mock.patch("nekopull.cli._supports_hyperlinks", return_value=False), \
                    contextlib.redirect_stdout(plain_buf):
                self.assertEqual(nekopull.command_list(config), 0)
            self.assertEqual(plain_buf.getvalue().splitlines(), ["s1\tCanonical One"])

    def test_list_aligns_columns_on_tty_with_cjk_and_osc8_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1381"\ntitle = "DAN DA DAN"\nbegin = "S03E01"\n\n'
                '[[show]]\nmedia_id = "s782"\ntitle = "The Detective Is Already Dead"\nbegin = "S02E08"\n\n'
                '[[show]]\nmedia_id = "s462"\ntitle = "葬送のフリーレン"\nlevels = [2, 3]\n\n'
                '[[show]]\nmedia_id = "s99"\ntitle = "Plain Show"\n',
            )
            config = load_config(path, migrate=False)

            # Piped / non-TTY stays tab-separated for shell completions and scripts
            piped_buf = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=False), \
                    mock.patch("nekopull.cli._supports_hyperlinks", return_value=False), \
                    contextlib.redirect_stdout(piped_buf):
                self.assertEqual(nekopull.command_list(config), 0)
            self.assertEqual(
                piped_buf.getvalue().splitlines(),
                [
                    "s1381\tDAN DA DAN\tbegin=S03E01",
                    "s782\tThe Detective Is Already Dead\tbegin=S02E08",
                    "s462\t葬送のフリーレン\tlevels=2,3",
                    "s99\tPlain Show",
                ],
            )

            # TTY without hyperlinks aligns by visual display width with no trailing spaces
            tty_plain = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=True), \
                    mock.patch("nekopull.cli._supports_hyperlinks", return_value=False), \
                    contextlib.redirect_stdout(tty_plain):
                self.assertEqual(nekopull.command_list(config), 0)
            lines = tty_plain.getvalue().splitlines()
            self.assertEqual(
                lines,
                [
                    "s1381  DAN DA DAN                     begin=S03E01",
                    "s782   The Detective Is Already Dead  begin=S02E08",
                    "s462   葬送のフリーレン               levels=2,3",
                    "s99    Plain Show",
                ],
            )
            # Check exact visual column of overrides across ASCII and CJK lines
            override_cols = [
                nekopull_cli.display_width(line.split("  ")[-2])
                for line in lines[:3]
            ]
            # Every line with an override starts the override at the same visual column
            visual_starts = [
                nekopull_cli.display_width(line[: line.index(token)])
                for line, token in zip(lines[:3], ("begin=S03E01", "begin=S02E08", "levels=2,3"))
            ]
            self.assertEqual(len(set(visual_starts)), 1, msg=(lines, override_cols))

            # TTY with OSC 8 hyperlinks places padding OUTSIDE escape sequences
            tty_links = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=True), \
                    mock.patch("nekopull.cli._supports_hyperlinks", return_value=True), \
                    contextlib.redirect_stdout(tty_links):
                self.assertEqual(nekopull.command_list(config), 0)
            link_lines = tty_links.getvalue().splitlines()
            self.assertEqual(
                link_lines[0],
                "s1381  \x1b]8;;https://nekobt.to/media/s1381\x1b\\DAN DA DAN\x1b]8;;\x1b\\                     begin=S03E01",
            )
            self.assertEqual(
                link_lines[2],
                "s462   \x1b]8;;https://nekobt.to/media/s462\x1b\\葬送のフリーレン\x1b]8;;\x1b\\               levels=2,3",
            )
            self.assertEqual(
                link_lines[3],
                "s99    \x1b]8;;https://nekobt.to/media/s99\x1b\\Plain Show\x1b]8;;\x1b\\",
            )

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

    def test_list_uses_config_key_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"  # Canonical One\n'
                'levels = [0, 2]\n'
                'codec = ["h265"]\n'
                'type = ["web_dl"]\n'
                'batch = true\nbegin = "S01E05"\n\n'
                '[[show]]\nmedia_id = "s2"\nbegin = "S03"\n',
            )
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                nekopull.command_list(load_config(path, migrate=False))
            output = buffer.getvalue()
            self.assertNotIn("Canonical One", output)
            self.assertIn("s1", output)
            self.assertIn("levels=0,2", output)
            self.assertIn("codec=h265", output)
            self.assertNotIn("codecs=", output)
            self.assertIn("type=web_dl", output)
            self.assertIn("batch=true", output)
            self.assertIn("begin=S01E05", output)
            self.assertIn("begin=S03", output)

    def test_display_width_unicode_and_list_edge_cases(self):
        self.assertEqual(nekopull_cli.display_width("⭐️"), 2)
        self.assertEqual(nekopull_cli.display_width("Show\u200bName"), 8)
        self.assertEqual(nekopull_cli.display_width("Show\u200eName\u200f"), 8)
        self.assertEqual(nekopull_cli.display_width("Show\u00adName"), 8)
        self.assertEqual(nekopull_cli.display_width("Show\x07Name"), 8)
        self.assertEqual(nekopull_cli.display_width("1\u20dd"), 1)
        self.assertEqual(nekopull_cli.display_width("\u1100\u1161"), 2)
        self.assertEqual(
            nekopull_cli.display_width("\U0001f468\u200d\U0001f469\u200d\U0001f467"), 2
        )

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.db"
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(state_path))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            with State(state_path) as state:
                state.record_media("s1", "Show\tOne\nLine")
                state.record("s99", make_release(season=1, episode=1, title="Ep\tOne\nSub"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(nekopull.command_list(config), 0)
            self.assertEqual(buf.getvalue().splitlines(), ["s1\tShow One Line"])

            # Unconfigured uppercase media id normalizes to lowercase and sanitizes title
            ep_buf = io.StringIO()
            with contextlib.redirect_stdout(ep_buf):
                self.assertEqual(nekopull.command_list(config, SimpleNamespace(media_id=" S99 ")), 0)
            self.assertEqual(ep_buf.getvalue().splitlines(), ["S01E01\tEp One Sub"])

            # Whitespace-only media_id is rejected
            with self.assertRaises(ConfigError):
                nekopull.command_list(config, SimpleNamespace(media_id="   "))

    def test_forget_rejects_a_bad_episode_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            for bad in ("later", "3x09", "S01E00", "S04E16-E01", "S01E01-S02E12", "S01,S02"):
                options = SimpleNamespace(shows=["s1"], episode=[bad], dry_run=False)
                with self.assertRaises(ConfigError, msg=bad):
                    nekopull.command_forget(config, options)

    def test_forget_pack_spec_and_middle_episode_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            with State(config.state_path) as state:
                state.record(
                    "s1",
                    make_release(
                        season=4,
                        episode=0,
                        batch=True,
                        infohash="pack4",
                        title="Show S04 Part 1",
                        covered_episodes=tuple((4, e) for e in range(1, 17)),
                    ),
                )
                state.record("s1", make_release(season=4, episode=17, infohash="ep17", title="Show S04E17"))
                state.record("s1", make_release(season=5, episode=0, batch=True, infohash="pack5", title="Show S05 Batch"))
                state.mark_polled("s1", 9999)

            # Forgetting a single episode covered by a pack is a no-op and preserves poll marker
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(
                    nekopull.command_forget(config, SimpleNamespace(shows=["s1"], episode=["S04E05"], dry_run=False)),
                    0,
                )
            self.assertIn("s1 S04E05: no recorded grab (covered by pack S04E01-E16)", buf.getvalue())
            with State(config.state_path, readonly=True) as state:
                self.assertTrue(state.has_episode("s1", 4, 5))
                self.assertEqual(state.last_poll("s1"), 9999)

            # Shorthand pack spec forgets the exact mapped pack and keeps S04E17 + S05
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                self.assertEqual(
                    nekopull.command_forget(config, SimpleNamespace(shows=["s1"], episode=["s4e1-16"], dry_run=False)),
                    0,
                )
            self.assertIn("forgot s1 S04E01-E16", buf2.getvalue())
            with State(config.state_path, readonly=True) as state:
                self.assertFalse(state.has_episode("s1", 4, 5))
                self.assertTrue(state.has_episode("s1", 4, 17))
                self.assertEqual(
                    [label for label, *_ in state.episode_details("s1")],
                    ["S04E17", "S05"],
                )
                self.assertIsNone(state.last_poll("s1"))

            # Unmapped pack spec S05 drops only the unmapped pack
            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                self.assertEqual(
                    nekopull.command_forget(config, SimpleNamespace(shows=["s1"], episode=["S05"], dry_run=False)),
                    0,
                )
            self.assertIn("forgot s1 S05", buf3.getvalue())
            with State(config.state_path, readonly=True) as state:
                self.assertEqual(
                    [label for label, *_ in state.episode_details("s1")],
                    ["S04E17"],
                )

    def test_forget_needs_no_keyring(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "libsecret"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "forget", "s1"]), 0)

    def test_command_forget_canonicalizes_and_deduplicates_media_id_case(self):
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
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = nekopull.command_forget(
                    cfg, SimpleNamespace(shows=["S1", "s1"], episode=None, dry_run=False)
                )
            self.assertEqual(code, 0)
            self.assertEqual(buf.getvalue().count("forgot s1:"), 1)
            with State(state_path) as state:
                self.assertFalse(state.has_episode("s1", 1, 2))
                self.assertIsNone(state.last_poll("s1"))

            # Duplicate --episode specs deduplicate, and unconfigured uppercase ids normalize
            with State(state_path) as state:
                state.record("s1", make_release(season=2, episode=3, infohash="ih23"))
                state.record("s99", make_release(season=1, episode=1, infohash="ih99"))
            dup_buf = io.StringIO()
            with contextlib.redirect_stdout(dup_buf):
                code = nekopull.command_forget(
                    cfg,
                    SimpleNamespace(
                        shows=["s1", " S99 "],
                        episode=["S02E03", "s02e03"],
                        dry_run=False,
                    ),
                )
            self.assertEqual(code, 0)
            self.assertEqual(dup_buf.getvalue().count("forgot s1 S02E03"), 1)
            self.assertNotIn("s1 S02E03: no recorded grab", dup_buf.getvalue())
            self.assertIn("s99 S02E03: no recorded grab (not in the config)", dup_buf.getvalue())
            with mock.patch("nekopull.commands.inspect.State", side_effect=AssertionError("state opened")):
                with self.assertRaises(ConfigError):
                    nekopull.command_forget(
                        cfg, SimpleNamespace(shows=["   "], episode=None, dry_run=False)
                    )

    def test_select_shows_by_media_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(
                tmp,
                '[[show]]\nmedia_id = "s1"\n\n[[show]]\nmedia_id = "s2"\n',
            )
            self.assertEqual([s.media_id for s in nekopull_run._select_shows(config, ["s2"])], ["s2"])
            self.assertEqual([s.media_id for s in nekopull_run._select_shows(config, ["S1", "s1"])], ["s1"])
            with self.assertRaises(ConfigError):
                nekopull_run._select_shows(config, ["nope"])

    def test_run_accepts_positional_shows_and_rejects_removed_show_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\n\n[[show]]\nmedia_id = "s2"\n',
            )
            with mock.patch("nekopull.secrets.secret_store_available", return_value=False), \
                    mock.patch("nekopull.commands.run._run_once", return_value=0) as run_once:
                code = nekopull.main(["--config", str(path), "run", "s2", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertEqual(run_once.call_args.kwargs["only"], ["s2"])
            self.assertTrue(run_once.call_args.kwargs["dry_run"])

            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                nekopull.main(["--config", str(path), "run", "--show", "s1"])
            self.assertEqual(cm.exception.code, 2)

    def test_dry_run_adds_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=True, shows=[])
            with mock.patch("nekopull.api.fetch_feed", return_value=([make_release()], "Canonical Title")), \
                    mock.patch("nekopull.clients.make_client", side_effect=AssertionError("client used")), \
                    self.assertLogs("nekopull", level="INFO") as logs:
                self.assertEqual(nekopull.command_run(config, options), 0)
            self.assertFalse(config.state_path.exists())
            joined = "\n".join(logs.output)
            self.assertIn("[dry-run] would add", joined)
            self.assertIn("[dry-run] done: 1 would be added, 0 failure(s)", joined)

            # Pre-populated state.db is read-only and remains untouched on dry-run.
            with State(config.state_path) as state:
                state.record("s1", make_release(season=1, episode=1, infohash="aaaa"))
                state.mark_polled("s1", 1234)
            with mock.patch(
                "nekopull.api.fetch_feed",
                return_value=([make_release(season=1, episode=2, infohash="bbbb")], "Canonical Title"),
            ), mock.patch("nekopull.clients.make_client", side_effect=AssertionError("client used")):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path, readonly=True) as state:
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertFalse(state.has_episode("s1", 1, 2))
                self.assertEqual(state.last_poll("s1"), 1234)

    def test_a_run_records_the_media_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=False, shows=[])
            client = SimpleNamespace(add=lambda magnet, tags: "added")
            with mock.patch(
                "nekopull.api.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.clients.make_client", return_value=client):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path) as state:
                self.assertEqual(state.media_titles(), {"s1": "Canonical Title"})

    def test_a_dry_run_does_not_record_the_media_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=True, shows=[])
            with mock.patch(
                "nekopull.api.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.clients.make_client", side_effect=AssertionError("client used")):
                self.assertEqual(nekopull.command_run(config, options), 0)
            self.assertFalse(config.state_path.exists())

            with State(config.state_path) as state:
                state.record_media("s1", "Earlier Title")
            with mock.patch(
                "nekopull.api.fetch_feed", return_value=([make_release()], "New Title")
            ), mock.patch("nekopull.clients.make_client", side_effect=AssertionError("client used")):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path, readonly=True) as state:
                self.assertEqual(state.media_titles(), {"s1": "Earlier Title"})

    def test_a_successful_run_records_the_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=False, shows=[])
            client = SimpleNamespace(add=lambda magnet, tags: "added")
            with mock.patch(
                "nekopull.api.fetch_feed", return_value=([make_release()], "s1")
            ), mock.patch("nekopull.clients.make_client", return_value=client):
                self.assertEqual(nekopull.command_run(config, options), 0)
            with State(config.state_path) as state:
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertIsNotNone(state.last_poll("s1"))

    def test_run_once_empty_feed_title_falls_back_to_show_title_and_media_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(
                tmp,
                '[[show]]\nmedia_id = "s1"\ntitle = "Config Show One"\nsubdir = true\n\n'
                '[[show]]\nmedia_id = "s2"\nsubdir = true\n',
            )
            added_calls: list[tuple[list[str], str | None]] = []

            def fake_add(magnet, tags=None, download_dir=None):
                added_calls.append((tags, download_dir))
                return "added"

            client = SimpleNamespace(
                name="fake",
                default_download_dir=lambda: "/downloads",
                add=fake_add,
            )

            def fake_feed(_apikey, media_id, **_kwargs):
                if media_id == "s1":
                    return [make_release(episode=1, infohash="aaaa")], None
                return [make_release(episode=2, infohash="bbbb")], "   "

            with mock.patch("nekopull.api.fetch_feed", side_effect=fake_feed), \
                    mock.patch("nekopull.clients.make_client", return_value=client):
                self.assertEqual(nekopull_run._run_once(config), 0)

            self.assertEqual(
                added_calls,
                [
                    (["Config Show One"], "/downloads/Config Show One"),
                    (["s2"], "/downloads/s2"),
                ],
            )
            with State(config.state_path, readonly=True) as state:
                self.assertEqual(state.media_titles(), {})
                self.assertTrue(state.has_episode("s1", 1, 1))
                self.assertTrue(state.has_episode("s2", 1, 2))

    def test_run_logs_details_and_keeps_clean_client_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            options = SimpleNamespace(dry_run=False, shows=[])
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
                "nekopull.api.fetch_feed", return_value=([release], "Canonical Title")
            ), mock.patch("nekopull.clients.make_client", return_value=client), self.assertLogs(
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

    def test_run_backfills_url_by_exact_infohash_without_regrabbing(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            with State(config.state_path) as state:
                state.record(
                    "s1",
                    make_release(season=1, episode=1, infohash="old1111", title="Ep 1", url=""),
                )
            fetched = [
                make_release(
                    season=1,
                    episode=1,
                    infohash="old1111",
                    title="Ep 1",
                    url="https://nekobt.to/torrents/777",
                ),
                make_release(
                    season=1,
                    episode=1,
                    infohash="other2222",
                    title="Ep 1 Other Torrent",
                    url="https://nekobt.to/torrents/888",
                ),
            ]
            client = SimpleNamespace(add=lambda *_a, **_kw: self.fail("should not re-grab"))
            with mock.patch("nekopull.api.fetch_feed", return_value=(fetched, "Show One")), \
                    mock.patch("nekopull.clients.make_client", return_value=client):
                self.assertEqual(nekopull_run._run_once(config), 0)
            with State(config.state_path, readonly=True) as state:
                self.assertEqual(
                    state.episode_details("s1"),
                    [("S01E01", 1, 1, "Ep 1", "https://nekobt.to/torrents/777")],
                )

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
                    "nekopull.api.fetch_feed",
                    return_value=([make_release()], "Frieren: Beyond Journey's End"),
                ), mock.patch("nekopull.clients.make_client", return_value=client):
                    self.assertEqual(
                        nekopull.command_run(config, SimpleNamespace(dry_run=False, shows=[])), 0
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
                "nekopull.api.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.clients.make_client", return_value=client):
                self.assertEqual(
                    nekopull.command_run(config, SimpleNamespace(dry_run=False, shows=[])), 0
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
                "nekopull.api.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch("nekopull.clients.make_client", return_value=client), self.assertLogs(
                "nekopull", level="ERROR"
            ):
                self.assertEqual(
                    nekopull.command_run(config, SimpleNamespace(dry_run=False, shows=[])), 1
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
                "nekopull.api.fetch_feed", return_value=([make_release()], "Canonical Title")
            ), mock.patch(
                "nekopull.clients.make_client", side_effect=AssertionError("client used")
            ), self.assertLogs("nekopull", level="INFO") as logs:
                self.assertEqual(
                    nekopull.command_run(config, SimpleNamespace(dry_run=True, shows=[])), 0
                )
            self.assertIn("-> /tv/Canonical Title", "\n".join(logs.output))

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
            with mock.patch("nekopull.api.fetch_feed", return_value=([make_release()], "Show Title")), \
                    mock.patch("nekopull.clients.make_client", return_value=fake_client):
                code = nekopull_run._run_once(config)
            self.assertEqual(code, 1)
            with State(config.state_path) as state:
                self.assertFalse(state.has_episode("s1", 1, 1))
                self.assertIsNone(state.last_poll("s1"))

    def test_verify_is_fine_without_a_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, '[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            client = SimpleNamespace(version=lambda: "4.0.6")
            with mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 0)

    def test_verify_rejects_a_bad_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            client = SimpleNamespace(version=lambda: "4.0.6")
            with mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=False), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 1)

    def test_verify_reports_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._config(tmp)
            client = SimpleNamespace(version=lambda: "4.0.6")
            with mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 0)
            with mock.patch("nekopull.api.fetch_releases", side_effect=nekopull.NekobtError("down")), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nekopull.command_verify(config), 1)

    def test_verify_prints_config_path_and_checked_show_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            config = load_config(cfg_path, migrate=False)
            client = SimpleNamespace(version=lambda: "4.0.6")
            out = io.StringIO()
            with mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(out):
                code = nekopull.command_verify(config, cfg_path)
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn(f"config: {cfg_path}", text)
            self.assertIn("nekoBT: reachable (checked s1)", text)
            self.assertIn("shows: 1", text)

            # On TTY, verify pads labels so values align at the same column
            tty_out = io.StringIO()
            with mock.patch("nekopull.cli._is_tty", return_value=True), \
                    mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(tty_out):
                self.assertEqual(nekopull.command_verify(config, cfg_path), 0)
            tty_lines = tty_out.getvalue().splitlines()
            value_starts = [
                line.index(token)
                for line, token in zip(
                    tty_lines,
                    (str(cfg_path), "accepted", "reachable", "OK", "1"),
                )
            ]
            self.assertEqual(len(set(value_starts)), 1, msg=tty_lines)

    def test_verify_with_zero_shows_probes_generic_and_reports_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = write_config(tmp, 'apikey = "k"\n')
            client = SimpleNamespace(version=lambda: "4.0.6")
            out = io.StringIO()
            with mock.patch("nekopull.secrets.secret_store_available", return_value=False), \
                    mock.patch("nekopull.api.lookup_media", return_value=[]) as lookup, \
                    mock.patch("nekopull.api.fetch_releases", side_effect=AssertionError("fetch_releases called")), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(out):
                code = nekopull.main(["--config", str(cfg_path), "verify"])
            self.assertEqual(code, 0)
            lookup.assert_called_once_with("a", limit=1)
            text = out.getvalue()
            self.assertIn(f"config: {cfg_path}", text)
            self.assertIn("nekoBT: reachable\n", text)
            self.assertIn("shows: 0", text)

            # Generic probe failure reports stderr and returns 1
            err = io.StringIO()
            with mock.patch("nekopull.secrets.secret_store_available", return_value=False), \
                    mock.patch("nekopull.api.lookup_media", side_effect=nekopull.NekobtError("offline")), \
                    mock.patch("nekopull.clients.make_client", return_value=client), \
                    mock.patch("nekopull.api.api_key_valid", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(err):
                code2 = nekopull.main(["--config", str(cfg_path), "verify"])
            self.assertEqual(code2, 1)
            self.assertIn("nekoBT: offline", err.getvalue())

    def test_empty_shows_list_forget_and_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.db"
            cfg_path = write_config(
                tmp,
                f'apikey = "k"\nstate_path = {json.dumps(str(state_path))}\n',
            )
            list_out = io.StringIO()
            with contextlib.redirect_stdout(list_out):
                self.assertEqual(nekopull.main(["--config", str(cfg_path), "list"]), 0)
            self.assertEqual(list_out.getvalue(), "")
            self.assertFalse(state_path.exists())

            forget_out = io.StringIO()
            with contextlib.redirect_stdout(forget_out):
                self.assertEqual(nekopull.main(["--config", str(cfg_path), "forget", "s1", "--dry-run"]), 0)
            self.assertIn("would forget s1 (not in the config): nothing recorded; last-poll time would be cleared", forget_out.getvalue())
            self.assertFalse(state_path.exists())

            with self.assertLogs("nekopull", level="ERROR") as logs:
                self.assertEqual(nekopull.main(["--config", str(cfg_path), "run"]), 2)
            self.assertIn("no [[show]] entries", "\n".join(logs.output))


class LookupCommandTest(unittest.TestCase):
    def test_lookup_command_prints_results_and_unquoted_multiword_query(self):
        options = SimpleNamespace(query="one", limit=5)
        buffer = io.StringIO()
        with mock.patch(
            "nekopull.api.lookup_media",
            return_value=[{"id": "s1", "year": 2025, "title": "One"}],
        ), contextlib.redirect_stdout(buffer):
            self.assertEqual(nekopull.command_lookup(options), 0)
        self.assertIn("s1", buffer.getvalue())

        multi_buf = io.StringIO()
        with mock.patch(
            "nekopull.api.lookup_media",
            return_value=[{"id": "s1539", "year": 2025, "title": "Dusk Beyond"}],
        ) as lookup_mock, contextlib.redirect_stdout(multi_buf):
            code = nekopull.main(["lookup", "towa", "no", "yuugure"])
        self.assertEqual(code, 0)
        lookup_mock.assert_called_once_with("towa no yuugure", limit=10)
        self.assertIn("s1539", multi_buf.getvalue())

    def test_lookup_command_without_matches(self):
        options = SimpleNamespace(query="nope", limit=5)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch("nekopull.api.lookup_media", return_value=[]), \
                contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            self.assertEqual(nekopull.command_lookup(options), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("no media matched", stderr.getvalue())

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
        releases = [
            make_release(group="9volt", groups=("9volt",), audio_lang=frozenset({"ja"})),
            make_release(
                group="toonshub",
                groups=("toonshub",),
                audio_lang=frozenset({"ar", "de", "en", "fr-fr", "ja", "es-419"}),
            ),
        ]
        buf = io.StringIO()
        with mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", return_value=releases) as fetch_mock, \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="S462", limit=5, group=None, episodes=False))
        self.assertEqual(code, 0)
        fetch_mock.assert_called_once_with(
            "", "s462", allow_batch=True, private_magnet=False, group_id=None
        )
        out = buf.getvalue()
        self.assertIn("s462  2023  Frieren: Beyond Journey's End", out)
        self.assertIn("S01  E01-E02    (1/2 aired, 1 available)", out)
        self.assertIn("9volt     L3    1 ep  audio: ja; fsub: en", out)
        self.assertIn(
            "toonshub  L0    1 ep  audio: ja, en, ar, de (+2); sub: en, ja, fr-fr, de (+1)",
            out,
        )

        # Graceful fallback when torrent search fails: still prints sub/fsub without crashing.
        buf = io.StringIO()
        with mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", side_effect=nekopull.NekobtError("HTTP 503")), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="S462", limit=5, group=None, episodes=False))
        self.assertEqual(code, 0)
        self.assertIn("9volt     L3    1 ep  fsub: en", buf.getvalue())
        self.assertIn("toonshub  L0    1 ep  sub: en, ja, fr-fr, de (+1)", buf.getvalue())

        buf = io.StringIO()
        with mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", side_effect=AssertionError("should not fetch")) , \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, group=None, episodes=True))
        self.assertEqual(code, 0)
        ep_out = buf.getvalue()
        self.assertIn("S01E01  #1     2023-09-29  2 groups     The Journey's End", ep_out)
        self.assertIn("S01E02  #2     2099-01-01  unaired      Future Ep", ep_out)
        self.assertNotIn("groups:", ep_out)

    def test_lookup_group_filter_and_id_fallback(self):
        sample = {
            "id": "s1",
            "year": 2025,
            "title": "One",
            "episodes": [
                {
                    "id": 10,
                    "season": 1,
                    "episode": 1,
                    "absolute": 1,
                    "title": "Ep One",
                    "airDateUtc": "2025-01-01T00:00:00Z",
                },
                {
                    "id": 11,
                    "season": 1,
                    "episode": 2,
                    "absolute": 2,
                    "title": "Ep Two",
                    "airDateUtc": "2025-01-08T00:00:00Z",
                },
            ],
            "groups": [
                {
                    "id": "g42",
                    "name": "erai-raws",
                    "display_name": "Erai-raws",
                    "tag": "ER",
                    "episodes": {"10": {"level": 1, "video_type": 9}},
                    "langs": {},
                }
            ],
        }
        buf = io.StringIO()
        er_rel = [make_release(group="erai-raws", groups=("erai-raws",), audio_lang=frozenset({"ja"}))]
        with mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", return_value=er_rel) as fetch_mock, \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="s1", limit=5, group="ER", episodes=False))
        self.assertEqual(code, 0)
        fetch_mock.assert_called_once_with(
            "", "s1", allow_batch=True, private_magnet=False, group_id="g42"
        )
        out = buf.getvalue()
        self.assertIn("langs:\n  audio: ja", out)
        self.assertIn("episodes (erai-raws):", out)
        self.assertIn("S01E01", out)
        self.assertIn("L1 web_dl", out)
        self.assertNotIn("S01E02", out)

        err = io.StringIO()
        with mock.patch("nekopull.api.media_info", return_value=sample), \
                contextlib.redirect_stderr(err):
            code = nekopull.command_lookup(SimpleNamespace(query="s1", limit=5, group="nope", episodes=False))
        self.assertEqual(code, 1)
        self.assertIn("no release group matched", err.getvalue())

        # Title search with --group keeps all title matches and shows (none) for non-matching shows.
        no_group_sample = {"id": "s2", "year": 2025, "title": "Two", "episodes": [], "groups": []}
        buf = io.StringIO()
        with mock.patch(
            "nekopull.api.lookup_media",
            return_value=[{"id": "s1", "year": 2025, "title": "One"}, {"id": "s2", "year": 2025, "title": "Two"}],
        ), mock.patch("nekopull.api.media_info", side_effect=lambda _k, mid: sample if mid == "s1" else no_group_sample), \
                mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="one", limit=5, group="Erai-raws", episodes=False))
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("episodes (erai-raws):", out)
        self.assertIn("episodes (Erai-raws):\n  (none)", out)
        self.assertNotIn("groups:", out)

        # An m-prefixed search term like "m3" falls back to title search when /media/m3 fails.
        buf = io.StringIO()
        with mock.patch("nekopull.api.media_info", side_effect=nekopull.NekobtError("HTTP 404")), \
                mock.patch("nekopull.api.lookup_media", return_value=[{"id": "s9", "year": 2024, "title": "M3"}]), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="m3", limit=5, group=None, episodes=False))
        self.assertEqual(code, 0)
        self.assertIn("s9", buf.getvalue())

    def test_lookup_emits_osc8_links_only_on_tty(self):
        sample = {
            "id": "s462",
            "year": 2023,
            "title": "Frieren",
            "episodes": [
                {"id": 1, "season": 1, "episode": 1, "title": "Ep1", "airDateUtc": "2023-09-29T14:00:00Z"},
                {"id": 2, "season": 1, "episode": 2, "title": "Ep2", "airDateUtc": "2023-10-06T14:00:00Z"},
            ],
            "groups": [
                {
                    "id": "4398244388404",
                    "name": "9volt",
                    "max_level": 3,
                    "episodes": {"1": {"level": 3, "video_type": 8}},
                    "langs": {},
                }
            ],
        }
        buf = io.StringIO()
        with mock.patch("nekopull.cli._supports_hyperlinks", return_value=True), \
                mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, group=None, episodes=False))
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("\x1b]8;;https://nekobt.to/media/s462\x1b\\s462  2023  Frieren\x1b]8;;\x1b\\", out)
        self.assertIn("\x1b]8;;https://nekobt.to/groups/4398244388404\x1b\\9volt\x1b]8;;\x1b\\", out)
        self.assertIn(
            "https://nekobt.to/search?media_id=s462&episode_ids=1,2&episode_match_any=true\x1b\\",
            out,
        )

        # Detailed episode links (with and without --group)
        buf = io.StringIO()
        with mock.patch("nekopull.cli._supports_hyperlinks", return_value=True), \
                mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, group="9volt", episodes=False))
        self.assertEqual(code, 0)
        self.assertIn(
            "https://nekobt.to/search?media_id=s462&group_id=4398244388404&episode_ids=1\x1b\\",
            buf.getvalue(),
        )

        buf = io.StringIO()
        with mock.patch("nekopull.cli._supports_hyperlinks", return_value=False), \
                mock.patch("nekopull.api.media_info", return_value=sample), \
                mock.patch("nekopull.api.fetch_releases", return_value=[]), \
                contextlib.redirect_stdout(buf):
            nekopull.command_lookup(SimpleNamespace(query="s462", limit=5, group=None, episodes=False))
        self.assertNotIn("\x1b]8;;", buf.getvalue())

        tty = SimpleNamespace(isatty=lambda: True)
        non_tty = SimpleNamespace(isatty=lambda: False)
        self.assertFalse(nekopull_cli._supports_hyperlinks(non_tty))
        with mock.patch("nekopull.cli.sys.platform", "linux"), mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=True):
            self.assertTrue(nekopull_cli._supports_hyperlinks(tty))
        with mock.patch("nekopull.cli.sys.platform", "linux"), mock.patch.dict(os.environ, {"TERM": "dumb"}, clear=True):
            self.assertFalse(nekopull_cli._supports_hyperlinks(tty))
        with mock.patch("nekopull.cli.sys.platform", "win32"), mock.patch.dict(os.environ, {"WT_SESSION": "1"}, clear=True):
            self.assertTrue(nekopull_cli._supports_hyperlinks(tty))
        with mock.patch("nekopull.cli.sys.platform", "win32"), mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(nekopull_cli._supports_hyperlinks(tty))

    def test_lookup_limit_positive_and_multi_result_spacing_and_alignment(self):
        parser = nekopull.build_parser()
        for bad_limit in ("0", "-1"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                parser.parse_args(["lookup", "one", "--limit", bad_limit])
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn("must be >= 1", err.getvalue())

        results = [
            {"id": "s1", "year": 2024, "title": "First"},
            {"id": "s2", "year": 2025, "title": "Second"},
        ]
        infos = {
            "s1": {
                "id": "s1",
                "year": 2024,
                "title": "First",
                "episodes": [
                    {"id": 1, "season": 1, "episode": 1, "airDateUtc": "2024-01-01T00:00:00Z"},
                ],
                "groups": [],
            },
            "s2": {
                "id": "s2",
                "year": 2025,
                "title": "Second",
                "episodes": [
                    {"id": 2, "season": 1, "episode": 1, "airDateUtc": "2025-01-01T00:00:00Z"},
                ],
                "groups": [],
            },
        }
        buf = io.StringIO()
        with mock.patch("nekopull.api.lookup_media", return_value=results), \
                mock.patch("nekopull.api.media_info", side_effect=lambda _k, mid: infos[mid]), \
                contextlib.redirect_stdout(buf):
            code = nekopull.command_lookup(
                SimpleNamespace(query="show", limit=5, group=None, episodes=True)
            )
        self.assertEqual(code, 0)
        lines = buf.getvalue().splitlines()
        self.assertIn("", lines)

        # Uniform alignment across wide episode numbers & 10+ group counts
        wide_info = {
            "episodes": [
                {
                    "id": 1,
                    "season": 1,
                    "episode": 1,
                    "absolute": 1000,
                    "title": "Ep1",
                    "airDateUtc": "2024-01-01T00:00:00Z",
                },
                {
                    "id": 2,
                    "season": 1,
                    "episode": 100,
                    "absolute": 1,
                    "title": "Ep100",
                    "airDateUtc": "2024-01-08T00:00:00Z",
                },
            ],
            "groups": [{"episodes": {"1": {}, "2": {}}} for _ in range(10)],
        }
        ep_buf = io.StringIO()
        with contextlib.redirect_stdout(ep_buf):
            nekopull_lookup._print_media_episodes(wide_info, detailed=True)
        ep_lines = ep_buf.getvalue().splitlines()[1:]
        self.assertEqual(len(ep_lines), 2)
        self.assertEqual(ep_lines[0].index("Ep1"), ep_lines[1].index("Ep100"))

        # CJK group names and 1000+ episode counts stay visually aligned
        grp_info = {
            "groups": [
                {"name": "日本語組", "max_level": 3, "episodes": {str(i): {} for i in range(1000)}, "langs": {"fsub": ["ja"]}},
                {"name": "ascii", "max_level": 2, "episodes": {"1": {}}, "langs": {"sub": ["en"]}},
            ]
        }
        grp_buf = io.StringIO()
        with contextlib.redirect_stdout(grp_buf):
            nekopull_lookup._print_media_groups(grp_info, links=False)
        grp_lines = grp_buf.getvalue().splitlines()[1:]
        self.assertEqual(len(grp_lines), 2)
        self.assertEqual(
            nekopull_cli.display_width(grp_lines[0][: grp_lines[0].index("L3")]),
            nekopull_cli.display_width(grp_lines[1][: grp_lines[1].index("L2")]),
        )
        self.assertEqual(
            nekopull_cli.display_width(grp_lines[0][: grp_lines[0].index("ep")]),
            nekopull_cli.display_width(grp_lines[1][: grp_lines[1].index("ep")]),
        )

        # Empty/whitespace lookup query is rejected without calling the API
        with mock.patch("nekopull.api.lookup_media") as lookup_mock, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(nekopull.main(["lookup", "   "]), 2)
        lookup_mock.assert_not_called()

        # Multiple episodes with id=None keep distinct statuses and trim whitespace-only titles
        unmapped_info = {
            "episodes": [
                {"id": None, "season": 1, "episode": 1, "title": "   ", "airDateUtc": "2020-01-01T00:00:00Z"},
                {"id": None, "season": 1, "episode": 2, "title": "Future", "airDateUtc": "2099-01-01T00:00:00Z"},
            ],
            "groups": [],
        }
        unmapped_buf = io.StringIO()
        with contextlib.redirect_stdout(unmapped_buf):
            nekopull_lookup._print_media_episodes(unmapped_info, detailed=True)
        unmapped_lines = unmapped_buf.getvalue().splitlines()[1:]
        self.assertEqual(len(unmapped_lines), 2)
        self.assertTrue(unmapped_lines[0].endswith("no releases"))
        self.assertIn("unaired", unmapped_lines[1])

        # _format_media_line aligns empty year as ???? and avoids trailing spaces for empty title
        self.assertEqual(
            nekopull_lookup._format_media_line("s1", "", "Title", links=False),
            "      s1  ????  Title",
        )
        self.assertEqual(
            nekopull_lookup._format_media_line("s1", 2025, "   ", links=False),
            "      s1  2025",
        )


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
        dumped = nekopull_config._dump_config_toml(raw)
        self.assertEqual(tomllib.loads(dumped), raw)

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
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    mock.patch("nekopull.api.media_title") as fetch_unused, \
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
            fetch_unused.assert_not_called()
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

            with mock.patch("nekopull.api.media_title", return_value="Fire Force") as fetch, \
                    contextlib.redirect_stdout(io.StringIO()):
                code2 = nekopull.main(["--config", str(cfg_path), "add", "s4147", "--begin", "55"])
            self.assertEqual(code2, 0)
            fetch.assert_called_once_with("", "s4147")
            loaded2 = load_config(cfg_path, migrate=False)
            self.assertEqual([s.media_id for s in loaded2.shows], ["s1539", "s4147"])
            self.assertEqual(loaded2.shows[1].title, "Fire Force")
            self.assertEqual(loaded2.shows[1].begin, 55)

            with mock.patch("nekopull.api.media_title") as skip_fetch, \
                    contextlib.redirect_stdout(io.StringIO()):
                code3 = nekopull.main(["--config", str(cfg_path), "add", "s99", "--title", ""])
            self.assertEqual(code3, 0)
            skip_fetch.assert_not_called()
            loaded3 = load_config(cfg_path, migrate=False)
            self.assertEqual(loaded3.shows[2].media_id, "s99")
            self.assertIsNone(loaded3.shows[2].title)

            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    nekopull.main(["--config", str(cfg_path), "add", "s100", "--fetch-title"])
            self.assertEqual(cm.exception.code, 2)

            with mock.patch("nekopull.api.media_title", side_effect=nekopull.NekobtError("offline")), \
                    self.assertLogs("nekopull", level="WARNING") as err_logs, \
                    contextlib.redirect_stdout(io.StringIO()):
                code4 = nekopull.main(["--config", str(cfg_path), "add", "s101"])
            self.assertEqual(code4, 0)
            self.assertIn("could not fetch title", "\n".join(err_logs.output))

            with mock.patch("nekopull.api.media_title", return_value=None), \
                    self.assertLogs("nekopull", level="WARNING") as none_logs, \
                    contextlib.redirect_stdout(io.StringIO()):
                code5 = nekopull.main(["--config", str(cfg_path), "add", "s102"])
            self.assertEqual(code5, 0)
            self.assertIn("no title found", "\n".join(none_logs.output))
            loaded4 = load_config(cfg_path, migrate=False)
            self.assertIsNone(loaded4.shows[3].title)
            self.assertIsNone(loaded4.shows[4].title)

    def test_cli_add_multiple_shows_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            titles = {"s10": "Ten", "s20": "Twenty"}
            with mock.patch("nekopull.api.media_title", side_effect=lambda _k, mid: titles[mid]), \
                    contextlib.redirect_stdout(io.StringIO()):
                code = nekopull.main(["--config", str(cfg_path), "add", "S10", "s20", "s10", "--levels", "2,3"])
            self.assertEqual(code, 0)
            loaded = load_config(cfg_path, migrate=False)
            self.assertEqual([(s.media_id, s.title, s.levels) for s in loaded.shows], [
                ("s10", "Ten", [2, 3]),
                ("s20", "Twenty", [2, 3]),
            ])

            # Rejects single --title across multiple shows and rejects already-configured show before fetching
            before = cfg_path.read_text(encoding="utf-8")
            with mock.patch("nekopull.api.media_title") as fetch, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(
                    nekopull.main(["--config", str(cfg_path), "add", "s30", "s40", "--title", "Same"]),
                    2,
                )
                self.assertEqual(
                    nekopull.main(["--config", str(cfg_path), "add", "s30", "s10"]),
                    2,
                )
            fetch.assert_not_called()
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), before)

    def test_cli_add_rejects_duplicates_and_invalid_values_without_touching_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "keyring"\n\n[[show]]\nmedia_id = "s1"\ntitle = "One"\n')
            before = path.read_text(encoding="utf-8")
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    mock.patch("nekopull.api.media_title", return_value="Two") as fetch, \
                    contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "add", "S1"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--levels", "abc"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--levels", "4"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--levels", "-1"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--begin", "nope"]), 2)
                self.assertEqual(nekopull.main(["--config", str(path), "add", "bad id"]), 2)
                fetch.assert_not_called()
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s2", "--dry-run"]), 0)
            fetch.assert_called_once_with("", "s2")
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_cli_add_lowercases_media_id_and_warns_on_unusual_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            with mock.patch("nekopull.api.media_title", return_value="Sample"), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "add", "S1539"]), 0)
                with self.assertLogs("nekopull", level="WARNING") as logs:
                    self.assertEqual(nekopull.main(["--config", str(path), "add", "custom-id"]), 0)
            loaded = load_config(path, migrate=False, resolve=False)
            self.assertEqual([s.media_id for s in loaded.shows], ["s1539", "custom-id"])
            self.assertIn("does not look like a nekoBT media id", "\n".join(logs.output))

    def test_cli_edit_updates_unsets_and_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "keyring"\n\n[[show]]\nmedia_id = "s1"\ntitle = "Old"\nlevels = [0]\nmtl = false\n',
            )
            if sys.platform != "win32":
                os.chmod(path, 0o600)
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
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
                self.assertEqual(nekopull.main(["--config", str(path), "edit", "s1", "--levels", "4"]), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_edit_unset_csv_hyphen_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nlevels = [1]\nprivate_magnet = false\n',
            )
            with contextlib.redirect_stdout(io.StringIO()):
                code = nekopull.main([
                    "--config", str(path),
                    "edit", "s1",
                    "--unset", "levels,private-magnet",
                ])
            self.assertEqual(code, 0)
            show = load_config(path, migrate=False, resolve=False).shows[0]
            self.assertIsNone(show.levels)
            self.assertIsNone(show.private_magnet)

            with self.assertRaises(ConfigError) as empty_err:
                nekopull_manage._unset_keys([""])
            self.assertIn("requires at least one key", str(empty_err.exception))

            with self.assertRaises(ConfigError) as bad_err:
                nekopull_manage._unset_keys(["bogus"])
            self.assertIn("unknown --unset key(s): bogus", str(bad_err.exception))
            self.assertIn("private_magnet", str(bad_err.exception))

    def test_edit_fetch_title_validates_before_calling_media_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n\n[[show]]\nmedia_id = "s2"\n',
            )
            bad_cases = [
                ["edit", "s1", "--fetch-title", "--unset", "title"],
                ["edit", "s1", "--fetch-title", "--title", "Explicit"],
                ["edit", "s1", "--fetch-title", "--levels", "4"],
                ["edit", "s1", "--fetch-title", "--begin", "bad"],
                ["edit", "--all", "--fetch-title", "--levels", "4"],
            ]
            for args in bad_cases:
                with mock.patch("nekopull.api.media_title") as fetch, \
                        contextlib.redirect_stderr(io.StringIO()):
                    code = nekopull.main(["--config", str(path), *args])
                self.assertEqual(code, 2, args)
                fetch.assert_not_called()

            # media_title strips whitespace and returns None for whitespace-only titles
            with mock.patch("nekopull.api.http_get", return_value=b'{"data": {"title": "  Stripped Title  "}}'):
                self.assertEqual(nekopull.media_title("", "s1"), "Stripped Title")
            with mock.patch("nekopull.api.http_get", return_value=b'{"data": {"title": "   "}}'):
                self.assertIsNone(nekopull.media_title("", "s1"))

    def test_add_remove_edit_write_errors_log_and_return_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.api.media_title", return_value="Two"):
                for argv in (
                    ["--config", str(path), "add", "s2"],
                    ["--config", str(path), "edit", "s1", "--title", "New"],
                    ["--config", str(path), "remove", "s1"],
                ):
                    with mock.patch("nekopull.config._atomic_write_text", side_effect=OSError("disk full")), \
                            self.assertLogs("nekopull", level="ERROR") as logs:
                        code = nekopull.main(argv)
                    self.assertEqual(code, 2, argv)
                    self.assertIn("cannot write", "\n".join(logs.output))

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
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                # Atomic: unknown id leaves s1 and state untouched
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "s1", "unknown", "--forget"]), 2)
                # Dry run leaves both untouched
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "s1", "--forget", "--dry-run"]), 0)
            self.assertEqual(path.read_text(encoding="utf-8"), before)
            with State(state_path, readonly=True) as state:
                self.assertEqual(state.episodes("s1"), [(1, 1)])

            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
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
            parsed = tomllib.loads(path.read_text(encoding="utf-8"))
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
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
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
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    mock.patch("nekopull.api.media_title", side_effect=lambda _k, mid: titles[mid]), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    nekopull.main(["--config", str(path), "edit", "--all", "--fetch-title"]),
                    0,
                )
            cfg2 = load_config(path, migrate=False, resolve=False)
            self.assertEqual([s.title for s in cfg2.shows], ["First Show", "Second Show", "Third Show"])

            # --dry-run leaves disk untouched
            before = path.read_text(encoding="utf-8")
            with mock.patch("nekopull.api.media_title", return_value="Changed"), \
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

            with mock.patch("nekopull.api.media_title", side_effect=partial), \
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
