#!/usr/bin/env python3
"""Tests for configuration loading, TOML writing, atomic writes, and secret storage."""

from __future__ import annotations

import contextlib
import ctypes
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
    ClientConfig,
    ConfigError,
    Transmission,
    config as nekopull_config,
    load_config,
    make_client,
    secrets as nekopull_secrets,
)
from nekopull.commands import run as nekopull_run  # noqa: E402
from tests.helpers import write_config  # noqa: E402


def _make_fake_advapi32(store: dict[str, tuple[str, bytes]], freed: list[bool], last_err: list[int]):
    kept: list[tuple] = []

    class FakeAdvapi32:
        def CredWriteW(self, cred_ptr, flags):  # noqa: N802
            cred = cred_ptr._obj
            blob = bytes(cred.CredentialBlob[: cred.CredentialBlobSize])
            store[cred.TargetName] = (cred.UserName, blob)
            return 1

        def CredReadW(self, target, cred_type, flags, out_ptr):  # noqa: N802
            if target not in store:
                last_err[0] = nekopull_secrets._WIN_ERROR_NOT_FOUND
                return 0
            username, blob = store[target]
            buf = (ctypes.c_ubyte * len(blob))(*blob)
            cred = nekopull_secrets._CREDENTIALW(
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

    return FakeAdvapi32()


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
                '[[show]]\nmedia_id = "s2"\nbegin = "S03E07"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.shows[0].begin, 55)
            self.assertEqual(config.shows[1].begin, (3, 7))

    def test_invalid_begin_rejected(self):
        for bad in ("later", "3x07"):
            with tempfile.TemporaryDirectory() as tmp:
                path = write_config(
                    tmp, f'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nbegin = "{bad}"\n'
                )
                with self.assertRaises(ConfigError, msg=bad):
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
            nekopull_run._resolve_download_dir(r"C:\Downloads", True, "Show: Name?", "s1"),
            r"C:\Downloads\Show Name",
        )
        self.assertEqual(
            nekopull_run._resolve_download_dir("C:/Downloads", "Anime/Show", "Ignored", "s1"),
            r"C:\Downloads\Anime\Show",
        )
        self.assertEqual(
            nekopull_run._resolve_download_dir(r"\\server\share\tv", True, "CON", "s1"),
            r"\\server\share\tv\s1",
        )
        self.assertEqual(nekopull_config._safe_subdir_name("NUL", "s1"), "s1")
        self.assertEqual(nekopull_config._safe_subdir_name("com1.2", "s1"), "s1")

    def test_default_paths_on_windows(self):
        env = {
            "APPDATA": r"C:\Users\me\AppData\Roaming",
            "LOCALAPPDATA": r"C:\Users\me\AppData\Local",
        }
        with mock.patch("nekopull.config.sys.platform", "win32"), \
                mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                nekopull_config._default_config_path(),
                Path(r"C:\Users\me\AppData\Roaming") / "nekopull/config.toml",
            )
            self.assertEqual(
                nekopull_config._default_state_path(),
                Path(r"C:\Users\me\AppData\Local") / "nekopull/state.db",
            )
        with mock.patch("nekopull.config.sys.platform", "win32"), mock.patch.dict(
            os.environ,
            {
                "USERPROFILE": str(Path.home()),
                "NEKOPULL_CONFIG": "~/alt/cfg.toml",
                "NEKOPULL_STATE": "~/alt/st.db",
            },
            clear=True,
        ):
            self.assertEqual(nekopull_config._default_config_path(), Path.home() / "alt/cfg.toml")
            self.assertEqual(nekopull_config._default_state_path(), Path.home() / "alt/st.db")

    def test_safe_subdir_name(self):
        self.assertEqual(nekopull_config._safe_subdir_name("Normal Title", "s1"), "Normal Title")
        self.assertEqual(
            nekopull_config._safe_subdir_name("Frieren: Beyond Journey's End", "s1"),
            "Frieren Beyond Journey's End",
        )
        self.assertEqual(nekopull_config._safe_subdir_name("Fate/stay night", "s1"), "Fate stay night")
        self.assertEqual(
            nekopull_config._safe_subdir_name("Kaguya-sama: Love Is War?", "s1"),
            "Kaguya-sama Love Is War",
        )
        self.assertEqual(nekopull_config._safe_subdir_name(".hack//SIGN", "s1"), "hack SIGN")
        self.assertEqual(nekopull_config._safe_subdir_name('.. / : * ? " < > | ..', "s99"), "s99")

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

    def test_unknown_show_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nbogus = "x"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_interval_comes_from_the_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\ninterval = "6h"\n\n[[show]]\nmedia_id = "s1"\n'
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.interval, "6h")
            self.assertEqual(
                nekopull_run._daemon_interval(config, SimpleNamespace(interval=None)), 21600
            )
            self.assertEqual(
                nekopull_run._daemon_interval(config, SimpleNamespace(interval="30m")), 1800
            )

    def test_bad_interval_in_the_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "k"\ninterval = "daily"\n\n[[show]]\nmedia_id = "s1"\n'
            )
            with self.assertRaises(ConfigError):
                load_config(path, migrate=False)

    def test_interval_parsing(self):
        self.assertEqual(nekopull_config._parse_interval("1d"), 86400)
        self.assertEqual(nekopull_config._parse_interval("30m"), 1800)
        self.assertEqual(nekopull_config._parse_interval("2h"), 7200)
        with self.assertRaises(ConfigError):
            nekopull_config._parse_interval("daily")

    def test_state_path_expands_tilde(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\nstate_path = "~/custom/state.db"\n\n[[show]]\nmedia_id = "s1"\n',
            )
            config = load_config(path, migrate=False)
            self.assertEqual(config.state_path, Path.home() / "custom/state.db")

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

    def test_load_config_expands_tilde(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = home / "my.toml"
            cfg.write_text('apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n', encoding="utf-8")
            with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
                loaded = load_config("~/my.toml", migrate=False)
            self.assertEqual(loaded.apikey, "k")

    def test_subdir_rejects_drive_prefix_and_trailing_dots(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("D:/evil", "C:rel", "folder.", "CON.txt"):
                path = write_config(
                    tmp, f'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nsubdir = "{bad}"\n'
                )
                with self.assertRaises(ConfigError):
                    load_config(path, migrate=False)
        self.assertEqual(nekopull_config._safe_subdir_name("Title. .", "s1"), "Title")

    def test_load_config_wraps_os_error_as_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_config(tmp, migrate=False)

    def test_zero_interval_rejected(self):
        for bad in ("0s", "0m", "0h", "0d"):
            with self.assertRaises(ConfigError):
                nekopull_config._parse_interval(bad)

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

    def test_load_config_allow_empty_shows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n')
            with self.assertRaises(ConfigError) as caught:
                load_config(path, migrate=False)
            self.assertIn("no [[show]] entries", str(caught.exception))

            loaded = load_config(path, migrate=False, allow_empty_shows=True)
            self.assertEqual(loaded.shows, [])
            self.assertEqual(loaded.apikey, "k")

    def test_levels_rejects_out_of_range_and_booleans(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad_levels in ("[-1]", "[4]", "[0, 4]", "[true]"):
                for section in (
                    f'apikey = "k"\n\n[defaults]\nlevels = {bad_levels}\n\n[[show]]\nmedia_id = "s1"\n',
                    f'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\nlevels = {bad_levels}\n',
                ):
                    path = write_config(tmp, section)
                    with self.assertRaises(ConfigError, msg=section):
                        load_config(path, migrate=False)

            valid = write_config(
                tmp,
                'apikey = "k"\n\n[defaults]\nlevels = [0, 1, 2, 3]\n\n[[show]]\nmedia_id = "s1"\n',
            )
            self.assertEqual(load_config(valid, migrate=False).defaults.levels, [0, 1, 2, 3])

    def test_missing_config_error_includes_prefix_and_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.toml"
            with self.assertRaises(ConfigError) as caught:
                load_config(missing, migrate=False)
            msg = str(caught.exception)
            self.assertTrue(msg.startswith("config not found:"), msg)
            self.assertIn(str(missing), msg)
            self.assertIn("nekopull add", msg)
            self.assertIn("config.example.toml", msg)


class TomlAndAtomicWriteTest(unittest.TestCase):
    def test_toml_dump_round_trips_special_strings(self):
        value = 'line1\n"quoted"\\slash\t\x7f日本語'
        raw = {
            "apikey": "k",
            "show": [
                {
                    "media_id": "s1",
                    "title": value,
                    "subdir": "Show\x7fDir",
                }
            ],
        }
        dumped = nekopull_config._dump_config_toml(raw)
        parsed = tomllib.loads(dumped)
        self.assertEqual(parsed, raw)

    def test_tomlkit_preserves_comments_across_mutations_and_migration(self):
        initial = (
            "# top-level comment\n"
            'apikey = "secret-key"  # inline key comment\n'
            "\n"
            "[client]\n"
            "# client comment\n"
            'type = "transmission"\n'
            'url = "http://127.0.0.1:9091/transmission/rpc"\n'
            "\n"
            "[[show]]\n"
            "# first show comment\n"
            'media_id = "s1"  # keep me\n'
            'title = "Show One"\n'
            "\n"
            "[[show]]\n"
            "# second show comment\n"
            'media_id = "s2"\n'
            'title = "Show Two"\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, initial)
            # Credential migration preserves comments
            self.assertTrue(nekopull_config._stub_config(path, ["apikey"]))
            after_stub = path.read_text(encoding="utf-8")
            self.assertIn("# top-level comment", after_stub)
            self.assertIn("# inline key comment", after_stub)
            self.assertIn("# first show comment", after_stub)
            self.assertIn('apikey = "keyring"', after_stub)

            # add, edit, and remove preserve surviving comments
            with mock.patch("nekopull.api.media_title", return_value="Show Three"), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nekopull.main(["--config", str(path), "add", "s3"]), 0)
                self.assertEqual(
                    nekopull.main(["--config", str(path), "edit", "s1", "--levels", "3"]), 0
                )
                self.assertEqual(nekopull.main(["--config", str(path), "remove", "s2"]), 0)
            final = path.read_text(encoding="utf-8")
            self.assertIn("# top-level comment", final)
            self.assertIn("# client comment", final)
            self.assertIn("# first show comment", final)
            self.assertIn("# keep me", final)
            self.assertNotIn('media_id = "s2"', final)
            loaded = load_config(path, migrate=False, resolve=False)
            self.assertEqual([s.media_id for s in loaded.shows], ["s1", "s3"])
            self.assertEqual(loaded.shows[0].levels, [3])

    def test_atomic_write_text_permissions_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sub" / "config.toml"
            nekopull_config._atomic_write_text(target, "first\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "first\n")
            self.assertEqual([p.name for p in target.parent.iterdir()], ["config.toml"])
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                os.chmod(target, 0o640)

            nekopull_config._atomic_write_text(target, "second\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "second\n")
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

            with mock.patch("nekopull.config.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    nekopull_config._atomic_write_text(target, "corrupt\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "second\n")
            self.assertEqual([p.name for p in target.parent.iterdir()], ["config.toml"])


class SecretsTest(unittest.TestCase):
    def test_load_config_validates_before_migrating_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            no_shows = write_config(tmp, 'apikey = "plain"\n')
            with mock.patch("nekopull.secrets.secret_store_available", return_value=True), \
                    mock.patch("nekopull.secrets.store_secret") as store:
                with self.assertRaises(ConfigError):
                    load_config(no_shows, migrate=True)
            store.assert_not_called()

            bad_interval = write_config(
                tmp, 'apikey = "plain"\ninterval = "0m"\n\n[[show]]\nmedia_id = "s1"\n'
            )
            with mock.patch("nekopull.secrets.secret_store_available", return_value=True), \
                    mock.patch("nekopull.secrets.store_secret") as store:
                with self.assertRaises(ConfigError):
                    load_config(bad_interval, migrate=True)
            store.assert_not_called()
            self.assertIn('apikey = "plain"', bad_interval.read_text(encoding="utf-8"))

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
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.secrets.subprocess.run",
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

    def test_key_migrated_to_libsecret(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "secret-value"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.secrets.subprocess.run",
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

    def test_migration_preserves_inline_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "secret-value"  # inline\n\n[[show]]\nmedia_id = "s1"\ntitle = "Show One"\n'
            )
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.secrets.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ):
                load_config(path)
            text = path.read_text(encoding="utf-8")
            self.assertIn('apikey = "keyring"', text)
            self.assertIn("# inline", text)
            parsed = tomllib.loads(text)
            self.assertEqual(parsed["apikey"], "keyring")
            self.assertEqual(parsed["show"], [{"media_id": "s1", "title": "Show One"}])

    def test_client_credentials_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "k"\n\n[client]\nusername = "box"\npassword = "hunter2"\n\n'
                '[[show]]\nmedia_id = "s1"\n',
            )
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.secrets.subprocess.run",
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

            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.secrets.subprocess.run", side_effect=fake_run):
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

            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.secrets.subprocess.run", side_effect=fake_run):
                with self.assertRaises(ConfigError) as caught:
                    load_config(path)
            self.assertIn("client-password", str(caught.exception))

    def test_stub_without_stored_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.secrets.subprocess.run",
                        return_value=SimpleNamespace(returncode=1, stdout="", stderr=""),
                    ):
                with self.assertRaises(ConfigError):
                    load_config(path)

    def test_wincred_round_trip_and_migration(self):
        store: dict[str, tuple[str, bytes]] = {}
        freed: list[bool] = []
        last_err = [0]
        fake_dll = _make_fake_advapi32(store, freed, last_err)

        with mock.patch("nekopull.secrets.sys.platform", "win32"), \
                mock.patch("nekopull.secrets._wincred_dll", return_value=fake_dll), \
                mock.patch(
                    "nekopull.secrets.ctypes.get_last_error",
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

    def test_wincred_unicode_round_trip(self):
        store: dict[str, tuple[str, bytes]] = {}
        freed: list[bool] = []
        last_err = [0]
        fake_dll = _make_fake_advapi32(store, freed, last_err)
        name = "unicode-key"

        with mock.patch("nekopull.secrets.sys.platform", "win32"), \
                mock.patch("nekopull.secrets._wincred_dll", return_value=fake_dll), \
                mock.patch(
                    "nekopull.secrets.ctypes.get_last_error",
                    side_effect=lambda: last_err[0],
                    create=True,
                ):
            self.assertIsNone(nekopull.read_secret(name))
            self.assertTrue(nekopull.store_secret(name, "secret-日本語-123"))
            self.assertEqual(
                store[f"{nekopull.SECRET_SERVICE}/{name}"][1],
                "secret-日本語-123".encode("utf-16-le"),
            )
            self.assertEqual(nekopull.read_secret(name), "secret-日本語-123")
            self.assertEqual(len(freed), 1)

    def test_resolve_false_does_not_touch_the_keyring(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, 'apikey = "libsecret"  # key\n\n[[show]]\nmedia_id = "s1"  # One\n'
            )
            with mock.patch("nekopull.secrets.read_secret") as read:
                config = load_config(path, migrate=False, resolve=False)
            read.assert_not_called()
            self.assertEqual(config.apikey, "")
            self.assertIn("not read", config.apikey_source)

    def test_secrets_are_reused_only_when_still_stubbed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            cache: dict[str, str] = {}
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.secrets.read_secret", return_value="first") as read:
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
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.secrets.read_secret", return_value="old"):
                load_config(path, migrate=False, cache=cache)
            path.write_text('apikey = "new"\n\n[[show]]\nmedia_id = "s1"\n')
            self.assertEqual(load_config(path, migrate=False, cache=cache).apikey, "new")
            self.assertEqual(cache["apikey"], "new")

    def test_secret_tool_detection(self):
        with mock.patch("nekopull.secrets.shutil.which", return_value="/usr/bin/secret-tool"):
            self.assertTrue(nekopull.secret_tool_available())
        with mock.patch("nekopull.secrets.shutil.which", return_value=None):
            self.assertFalse(nekopull.secret_tool_available())

    def test_secret_reads_preserve_boundary_whitespace(self):
        with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                mock.patch(
                    "nekopull.secrets.subprocess.run",
                    return_value=SimpleNamespace(returncode=0, stdout="  p@ss  \n", stderr=""),
                ):
            self.assertEqual(nekopull.read_secret("client-password"), "  p@ss  ")

        raw = "  w@ss  ".encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(raw))(*raw)
        cred = nekopull_secrets._CREDENTIALW(
            Type=nekopull_secrets._CRED_TYPE_GENERIC,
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

        with mock.patch("nekopull.secrets.sys.platform", "win32"), \
                mock.patch("nekopull.secrets._wincred_dll", return_value=FakeDll()):
            self.assertEqual(nekopull_secrets._wincred_read("client-password"), "  w@ss  ")

    def test_stub_config_four_quote_multiline_and_non_string_credential(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = """foo""""\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch(
                        "nekopull.secrets.subprocess.run",
                        return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
                    ):
                cfg = load_config(path)
            self.assertEqual(cfg.apikey, 'foo"')
            self.assertEqual(load_config(path, migrate=False, resolve=False).apikey, "")

            non_str = write_config(
                tmp, 'apikey = "k"\n\n[client]\npassword = 123456\n\n[[show]]\nmedia_id = "s1"\n'
            )
            with mock.patch("nekopull.secrets.secret_store_available", return_value=True), \
                    mock.patch("nekopull.secrets.store_secret") as store:
                with self.assertRaises(ConfigError):
                    load_config(non_str, migrate=True)
            store.assert_not_called()


class ClientRegistryTest(unittest.TestCase):
    def test_transmission_is_registered(self):
        self.assertIsInstance(make_client(ClientConfig()), Transmission)

    def test_unknown_backend(self):
        with self.assertRaises(ConfigError):
            make_client(ClientConfig(type="rtorrent"))


if __name__ == "__main__":
    unittest.main()
