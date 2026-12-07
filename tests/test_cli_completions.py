#!/usr/bin/env python3
"""Tests for CLI parsing, daemon lifecycle, logging, and shell completions."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if sys.platform != "win32":
    import pty

_ROOT = str(Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import nekopull  # noqa: E402
from nekopull import (  # noqa: E402
    State,
    completions as nekopull_completions,
    constants as nekopull_constants,
    load_config,
)
from tests.helpers import make_release, write_config  # noqa: E402


class CliTest(unittest.TestCase):
    def test_parser_wires_commands(self):
        parser = nekopull.build_parser()
        self.assertEqual(parser.parse_args(["run", "--dry-run"]).dry_run, True)
        self.assertEqual(parser.parse_args(["run", "s1", "s2"]).shows, ["s1", "s2"])
        self.assertEqual(parser.parse_args(["list"]).media_id, None)
        self.assertEqual(parser.parse_args(["list", "s1"]).media_id, "s1")
        self.assertEqual(parser.parse_args(["lookup", "x"]).command, "lookup")
        self.assertEqual(parser.parse_args(["lookup", "foo", "bar"]).query, ["foo", "bar"])
        self.assertEqual(parser.parse_args(["add", "s1", "s2"]).shows, ["s1", "s2"])
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit_info:
            parser.parse_args(["--version"])
        self.assertEqual(exit_info.exception.code, 0)

    def test_list_never_asks_for_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp,
                'apikey = "libsecret"\n'
                f'state_path = {json.dumps(str(Path(tmp) / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"  # One\n',
            )
            buffer = io.StringIO()
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    contextlib.redirect_stdout(buffer):
                code = nekopull.main(["--config", str(path), "list"])
            self.assertEqual(code, 0)
            self.assertIn("s1", buffer.getvalue())
            self.assertNotIn("One", buffer.getvalue())

    def test_dry_run_never_asks_for_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.secrets.read_secret", side_effect=AssertionError("keyring used")), \
                    mock.patch("nekopull.commands.run._run_once", return_value=0):
                self.assertEqual(nekopull.main(["--config", str(path), "run", "--dry-run"]), 0)

    def test_run_still_resolves_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "libsecret"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.secrets.read_secret", return_value="key") as read, \
                    mock.patch("nekopull.commands.run._run_once", return_value=0) as run:
                self.assertEqual(nekopull.main(["--config", str(path), "run"]), 0)
            read.assert_called_once_with("apikey")
            self.assertEqual(run.call_count, 1)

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

            with mock.patch("nekopull.secrets.sys.platform", "linux"), \
                    mock.patch("nekopull.secrets.secret_tool_available", return_value=True), \
                    mock.patch("nekopull.secrets.subprocess.run", side_effect=fake_run) as run:
                config = load_config(path)
                lookups_before = run.call_count
                options = SimpleNamespace(interval="1h", dry_run=True, config=path)
                with mock.patch("nekopull.commands.run._run_once"), \
                        mock.patch("nekopull.commands.run.time.sleep", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        nekopull.command_daemon(config, options)
            self.assertEqual(lookups_before, 3)  # one per credential, no re-write
            self.assertEqual(run.call_count, 3)

    def test_daemon_runs_then_sleeps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            config = load_config(path, migrate=False)
            options = SimpleNamespace(interval="1h", dry_run=False, config=path)
            with mock.patch("nekopull.commands.run._run_once") as run, \
                    mock.patch("nekopull.commands.run.time.sleep", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    nekopull.command_daemon(config, options)
            self.assertEqual(run.call_count, 1)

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

            with mock.patch("nekopull.commands.run.time.monotonic", side_effect=lambda: now[0]), \
                    mock.patch("nekopull.commands.run.time.sleep", side_effect=fake_sleep), \
                    mock.patch("nekopull.commands.run._config_mtime", side_effect=fake_mtime), \
                    mock.patch("nekopull.config.load_config", return_value=config) as reload_cfg, \
                    mock.patch("nekopull.commands.run._run_once") as run:
                with self.assertRaises(KeyboardInterrupt):
                    nekopull.command_daemon(config, options)
            self.assertEqual(reload_cfg.call_count, 1)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(now[0], 8.0)

    def test_daemon_starts_idle_with_zero_shows_and_reloads_both_directions(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.db"
            cfg_path = write_config(
                tmp,
                f'apikey = "k"\ninterval = "10s"\nstate_path = {json.dumps(str(state_path))}\n',
            )
            now = [0.0]
            polled_shows: list[list[str]] = []

            def fake_run_once(cfg, **_kwargs):
                polled_shows.append([s.media_id for s in cfg.shows])
                return 0

            # Phase 1: 0 shows -> sits idle without polling or creating state.db
            # Phase 2: 0 -> 1 show at t=1 -> debounces 5s -> reloads and polls at t=6
            # Phase 3: 1 -> 0 shows after first poll -> debounces 5s -> reloads empty, does not poll stale show
            phase3_at: list[float | None] = [None]

            def fake_mtime(_path):
                if now[0] < 1.0:
                    return 10.0
                if phase3_at[0] is None:
                    return 20.0
                return 30.0

            def fake_sleep(seconds):
                now[0] += seconds
                if now[0] >= 1.0 and phase3_at[0] is None and cfg_path.read_text(encoding="utf-8").count("[[show]]") == 0:
                    cfg_path.write_text(
                        f'apikey = "k"\ninterval = "20s"\nstate_path = {json.dumps(str(state_path))}\n\n'
                        '[[show]]\nmedia_id = "s1"\n',
                        encoding="utf-8",
                    )
                elif polled_shows and phase3_at[0] is None:
                    phase3_at[0] = now[0]
                    cfg_path.write_text(
                        f'apikey = "k"\ninterval = "20s"\nstate_path = {json.dumps(str(state_path))}\n',
                        encoding="utf-8",
                    )
                if phase3_at[0] is not None and now[0] >= phase3_at[0] + 10.0:
                    raise KeyboardInterrupt

            with mock.patch("nekopull.commands.run.time.monotonic", side_effect=lambda: now[0]), \
                    mock.patch("nekopull.commands.run.time.sleep", side_effect=fake_sleep), \
                    mock.patch("nekopull.commands.run._config_mtime", side_effect=fake_mtime), \
                    mock.patch("nekopull.commands.run._run_once", side_effect=fake_run_once), \
                    self.assertLogs("nekopull", level="INFO") as logs:
                code = nekopull.main(["--config", str(cfg_path), "daemon"])

            self.assertEqual(code, 130)
            self.assertFalse(state_path.exists())
            self.assertEqual(polled_shows, [["s1"]])
            joined = "\n".join(logs.output)
            self.assertIn("no shows configured; watching", joined)
            self.assertIn("config changed; reloaded, polling now", joined)
            self.assertIn("config changed; no shows configured, waiting for changes to", joined)

    def test_log_file_writes_timestamped_rotating_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            log_path = Path(tmp) / "logs" / "nekopull.log"

            def fake_run(*_args, **_kwargs):
                for idx in range(10):
                    nekopull.LOG.info("poll cycle entry %d with enough text to rotate", idx)
                return 0

            with mock.patch("nekopull.constants.LOG_MAX_BYTES", 120), \
                    mock.patch("nekopull.secrets.secret_store_available", return_value=False), \
                    mock.patch("nekopull.commands.run._run_once", side_effect=fake_run), \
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
            with mock.patch("nekopull.cli.sys.stderr", None), \
                    mock.patch("nekopull.constants._default_log_path", return_value=log_path):
                code = nekopull.main(["--config", str(missing_cfg), "daemon"])
            self.assertEqual(code, 2)
            self.assertTrue(log_path.exists())
            content = log_path.read_text(encoding="utf-8")
            self.assertIn("ERROR config not found:", content)

    def test_log_backups_rejects_negative(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            nekopull.build_parser().parse_args(["--log-backups", "-1", "verify"])

    def test_headless_unhandled_exception_logged_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "nekopull.log"
            cfg_path = write_config(tmp, 'apikey = "k"\n\n[[show]]\nmedia_id = "s1"\n')
            with mock.patch("nekopull.cli.sys.stderr", None), \
                    mock.patch("nekopull.constants._default_log_path", return_value=log_path), \
                    mock.patch("nekopull.secrets.secret_store_available", return_value=False), \
                    mock.patch("nekopull.commands.run._run_once", side_effect=OSError("disk full")):
                code = nekopull.main(["--config", str(cfg_path), "run"])
            self.assertEqual(code, 2)
            content = log_path.read_text(encoding="utf-8")
            self.assertIn("ERROR unhandled error", content)
            self.assertIn("OSError: disk full", content)

    def test_cli_help_strings_and_metavars(self):
        parser = nekopull.build_parser()
        subparsers = next(
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        )
        # Python 3.14+ colorizes argparse help when stdout is a TTY (e.g. makepkg).
        plain_help = lambda p: re.sub(r"\x1b\[[0-9;]*m", "", p.format_help())
        top_help = plain_help(parser)
        self.assertIn("--config PATH", top_help)
        self.assertIn("--log-file PATH", top_help)

        add_help = " ".join(plain_help(subparsers.choices["add"]).split())
        self.assertIn("original translation", add_help)
        self.assertNotIn("AI/OCR TL", add_help)
        self.assertIn("priority order, not a filter", add_help)
        self.assertIn("0-3", add_help)
        self.assertIn("must all be present", add_help)
        self.assertIn("matching any", add_help)

        edit_help = " ".join(plain_help(subparsers.choices["edit"]).split())
        self.assertIn("private-magnet also accepted", edit_help)
        for key in nekopull_constants._SHOW_EDITABLE_KEYS:
            self.assertIn(key, edit_help)

        lookup_help = " ".join(plain_help(subparsers.choices["lookup"]).split())
        self.assertIn(">= 1", lookup_help)
        self.assertIn("--group NAME", lookup_help)
        self.assertNotIn("--groups", lookup_help)

        list_help = " ".join(plain_help(subparsers.choices["list"]).split())
        self.assertIn("MEDIA_ID", list_help)
        self.assertNotIn("--episodes", list_help)

        run_help = " ".join(plain_help(subparsers.choices["run"]).split())
        self.assertIn("MEDIA_ID", run_help)
        self.assertNotIn("--show", run_help)

        completion_help = " ".join(plain_help(subparsers.choices["completion"]).split())
        self.assertIn("target shell (bash, zsh, or powershell)", completion_help)


class CompletionTest(unittest.TestCase):
    def test_completions_cover_the_parser(self):
        parser = nekopull.build_parser()
        global_opts = {
            option
            for action in parser._actions
            if not isinstance(action, argparse._SubParsersAction)
            for option in action.option_strings
            if option not in {"-h", "--help"}
        }
        self.assertEqual(global_opts, set(nekopull_completions._COMPLETIONS["global"]))
        subparsers = next(
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        )
        self.assertEqual(
            set(subparsers.choices), set(nekopull_completions._COMPLETIONS["commands"])
        )
        for name, sub in subparsers.choices.items():
            offered = {
                option
                for action in sub._actions
                for option in action.option_strings
                if option not in {"-h", "--help"}
            }
            self.assertEqual(offered, set(nekopull_completions._COMPLETIONS["commands"][name]))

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
            for name in nekopull_completions._COMPLETIONS["commands"]:
                self.assertIn(name, text)

    def test_powershell_completion_script(self):
        script = nekopull_completions._powershell_completion()
        self.assertIn(
            "Register-ArgumentCompleter -Native -CommandName @('nekopull', 'nekopull.exe')", script
        )
        self.assertIn("CompleteFilename", script)
        self.assertIn("Invoke-NekopullList @($show)", script)
        self.assertIn("'30m', '1h', '6h', '1d'", script)
        self.assertIn("nekopull --config $cfg list", script)
        self.assertNotIn("??", script)
        self.assertNotIn("&&", script)
        self.assertNotIn("||", script)
        for sh_script in (
            nekopull_completions._bash_completion(),
            nekopull_completions._zsh_completion(),
            script,
        ):
            self.assertIn("powershell", sh_script)

    def test_completion_scripts_include_resolutions_levels_languages_and_all_guard(self):
        bash_script = nekopull_completions._bash_completion()
        zsh_script = nekopull_completions._zsh_completion()
        pwsh_script = nekopull_completions._powershell_completion()

        for res in ("2160p", "1440p", "1080p", "720p", "576p", "480p"):
            self.assertIn(res, bash_script)
            self.assertIn(res, zsh_script)
            self.assertIn(f"'{res}'", pwsh_script)

        self.assertIn(" 0 1 2 3;", bash_script)
        self.assertNotIn("0 1 2 3 4", bash_script)
        self.assertIn("compadd -- 0 1 2 3;", zsh_script)
        self.assertNotIn("0 1 2 3 4", zsh_script)
        self.assertIn("'0', '1', '2', '3'", pwsh_script)
        self.assertNotIn("'4'", pwsh_script)

        for lang in ("en", "ja", "enm", "zh-hans"):
            self.assertIn(lang, bash_script)
            self.assertIn(lang, zsh_script)
            self.assertIn(f"'{lang}'", pwsh_script)

        self.assertIn("(( has_all ))", bash_script)
        self.assertIn("(( has_all ))", zsh_script)
        self.assertIn("$hasAll", pwsh_script)
        self.assertIn("[[ $cur == -* ]]", zsh_script)
        self.assertEqual(zsh_script.count("< <(_nekopull_list)"), 1)

    def test_completions_list_titles_for_the_menu(self):
        bash_script = nekopull_completions._bash_completion()
        zsh_script = nekopull_completions._zsh_completion()
        self.assertNotIn("list --ids", bash_script)
        self.assertNotIn("list --ids", zsh_script)
        self.assertNotIn("list --episodes", bash_script)
        self.assertNotIn("list --episodes", zsh_script)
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

    def test_completion_equals_forms(self):
        bash_script = nekopull_completions._bash_completion()
        zsh_script = nekopull_completions._zsh_completion()
        self.assertIn('printf \'%s\\n\' "${COMP_WORDS[i+2]}"', bash_script)
        self.assertIn(
            'if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi',
            bash_script,
        )
        self.assertIn("compset -P '*='", zsh_script)
        self.assertIn("[[ -z $title || $title == $id ]]", zsh_script)
        self.assertIn("while IFS=$'\\t' read -r id title _; do", zsh_script)

    @unittest.skipUnless(
        shutil.which("bash") and sys.platform != "win32",
        "bash on POSIX required",
    )
    def test_bash_completion_live(self):
        bash_bin = shutil.which("bash")
        script = nekopull_completions._bash_completion()
        repo_root = Path(__file__).resolve().parents[1]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script_path = tmp_path / "nekopull.bash"
            script_path.write_text(script, encoding="utf-8")

            syntax = subprocess.run(
                [bash_bin, "-n", str(script_path)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(syntax.returncode, 0, msg=syntax.stderr)

            cfg_path = write_config(
                tmp_path,
                f'apikey = "k"\nstate_path = {json.dumps(str(tmp_path / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\ntitle = "Show One"\n\n'
                '[[show]]\nmedia_id = "s2"\ntitle = "Show Two"\n',
            )
            with State(tmp_path / "state.db") as state:
                state.record("s1", make_release(season=3, episode=9, title="Show S03E09"))
                state.record(
                    "s1",
                    make_release(
                        season=4,
                        episode=0,
                        batch=True,
                        infohash="pack1",
                        title="Show S04 Part 1",
                        covered_episodes=((4, 1), (4, 2)),
                    ),
                )
            custom_cfg = tmp_path / "custom.toml"
            custom_cfg.write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")

            shim_dir = tmp_path / "bin"
            shim_dir.mkdir()
            shim = shim_dir / "nekopull"
            shim.write_text(
                f'#!/bin/sh\nPYTHONPATH={json.dumps(str(repo_root))} exec "{sys.executable}" -m nekopull "$@"\n',
                encoding="utf-8",
            )
            shim.chmod(0o755)

            runner = f"""
source {json.dumps(str(script_path))}
run_case() {{
    local label=$1
    local cword=$2
    shift 2
    COMP_CWORD=$cword
    COMP_WORDS=("$@")
    COMPREPLY=()
    _nekopull
    printf '=== %s ===\\n' "$label"
    printf '%s\\n' "${{COMPREPLY[@]}}"
}}
run_case eq_empty 4 nekopull add s1 --codec "="
run_case eq_prefix 5 nekopull add s1 --codec "=" h2
run_case eq_combined 3 nekopull add s1 --codec=h2
run_case levels 4 nekopull add s1 --levels "="
run_case resolutions 4 nekopull add s1 --resolutions "="
run_case audio_empty 4 nekopull add s1 --audio "="
run_case audio_csv 5 nekopull add s1 --audio "=" ja,e
run_case subs_combined 3 nekopull add s1 --subs=ja,e
run_case batch_eq 4 nekopull add s1 --batch "="
run_case edit_all_pos 3 nekopull edit --all ""
run_case edit_all_flag 3 nekopull edit --all "--"
run_case edit_unset_eq 4 nekopull edit s1 --unset "="
run_case edit_unset_csv 3 nekopull edit s1 --unset=levels,p
run_case cfg_eq_run 3 nekopull --config={json.dumps(str(custom_cfg))} run ""
run_case list_first 2 nekopull list ""
run_case list_second 3 nekopull list s1 ""
run_case comp_third 4 nekopull completion bash extra ""
run_case forget_ep 4 nekopull forget s1 --episode ""
"""
            env = dict(os.environ)
            env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
            env["NEKOPULL_CONFIG"] = str(cfg_path)
            proc = subprocess.run(
                [bash_bin, "--noprofile", "--norc", "-c", runner],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")

            sections: dict[str, list[str]] = {}
            current: str | None = None
            for line in proc.stdout.splitlines():
                if line.startswith("=== ") and line.endswith(" ==="):
                    current = line[4:-4]
                    sections[current] = []
                elif current is not None and line:
                    sections[current].append(line)

            self.assertEqual(
                set(sections["eq_empty"]),
                {"h264", "h265", "av1", "vp9", "mpeg2", "xvid", "wmv", "vc1"},
            )
            self.assertEqual(set(sections["eq_prefix"]), {"h264", "h265"})
            self.assertEqual(set(sections["eq_combined"]), {"--codec=h264", "--codec=h265"})
            self.assertEqual(sections["levels"], ["0", "1", "2", "3"])
            self.assertNotIn("4", sections["levels"])
            self.assertIn("1440p", sections["resolutions"])
            self.assertIn("576p", sections["resolutions"])
            self.assertIn("ja", sections["audio_empty"])
            self.assertIn("en", sections["audio_empty"])
            self.assertIn("ja,en", sections["audio_csv"])
            self.assertNotIn("ja,ja", sections["audio_csv"])
            self.assertIn("--subs=ja,en", sections["subs_combined"])
            self.assertEqual(sections["batch_eq"], [])
            self.assertEqual(sections["edit_all_pos"], [])
            self.assertIn("--codec", sections["edit_all_flag"])
            self.assertIn("levels", sections["edit_unset_eq"])
            self.assertIn("private_magnet", sections["edit_unset_eq"])
            self.assertIn("--unset=levels,private_magnet", sections["edit_unset_csv"])
            self.assertEqual(sections["cfg_eq_run"], ["s1", "s2"])
            self.assertEqual(sections["list_first"], ["s1", "s2"])
            self.assertEqual(sections["list_second"], [])
            self.assertEqual(sections["comp_third"], [])
            self.assertEqual(sections["forget_ep"], ["S03E09", "S04E01-E02"])

    @unittest.skipUnless(
        shutil.which("zsh") and sys.platform != "win32",
        "zsh and pty required",
    )
    def test_zsh_completion_live(self):
        zsh_bin = shutil.which("zsh")
        script = nekopull_completions._zsh_completion()
        repo_root = Path(__file__).resolve().parents[1]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fpath = tmp_path / "fpath"
            fpath.mkdir()
            comp_file = fpath / "_nekopull"
            comp_file.write_text(script, encoding="utf-8")

            syntax = subprocess.run(
                [zsh_bin, "-n", str(comp_file)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(syntax.returncode, 0, msg=syntax.stderr)

            cfg_path = write_config(
                tmp_path,
                f'apikey = "k"\nstate_path = {json.dumps(str(tmp_path / "state.db"))}\n\n'
                '[[show]]\nmedia_id = "s1"\ntitle = "Show One"\n\n'
                '[[show]]\nmedia_id = "s2"\ntitle = "Show Two"\n',
            )
            with State(tmp_path / "state.db") as state:
                state.record("s1", make_release(season=3, episode=9, title="Show S03E09"))
                state.record(
                    "s1",
                    make_release(
                        season=4,
                        episode=0,
                        batch=True,
                        infohash="pack1",
                        title="Show S04 Part 1",
                        covered_episodes=((4, 1), (4, 2)),
                    ),
                )
            counter_file = tmp_path / "list_calls.log"
            shim_dir = tmp_path / "bin"
            shim_dir.mkdir()
            shim = shim_dir / "nekopull"
            shim.write_text(
                "#!/bin/sh\n"
                f'if printf "%s " "$@" | grep -q "list"; then echo call >> {json.dumps(str(counter_file))}; fi\n'
                f'PYTHONPATH={json.dumps(str(repo_root))} exec "{sys.executable}" -m nekopull "$@"\n',
                encoding="utf-8",
            )
            shim.chmod(0o755)

            zdot = tmp_path / "zdot"
            zdot.mkdir()
            zcompdump = tmp_path / "zcompdump"
            (zdot / ".zshrc").write_text(
                f"fpath=({json.dumps(str(fpath))} $fpath)\n"
                "autoload -Uz compinit\n"
                f"compinit -C -d {json.dumps(str(zcompdump))} -u\n"
                'zstyle ":completion:*" menu no\n'
                'zstyle ":completion:*" list-prompt ""\n'
                "setopt NO_BEEP\n"
                "unset zle_bracketed_paste\n"
                'PS1="PROMPT> "\n',
                encoding="utf-8",
            )

            env = dict(os.environ)
            env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
            env["HOME"] = str(tmp_path)
            env["ZDOTDIR"] = str(zdot)
            env["TERM"] = "xterm"
            env["NEKOPULL_CONFIG"] = str(cfg_path)

            master_fd, slave_fd = pty.openpty()
            proc = subprocess.Popen(
                [zsh_bin, "-i"],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=env,
                close_fds=True,
            )
            os.close(slave_fd)

            def read_until(marker: bytes, timeout: float = 5.0) -> str:
                buf = bytearray()
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    r, _, _ = select.select([master_fd], [], [], max(0.02, deadline - time.monotonic()))
                    if not r:
                        continue
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if marker in buf:
                        break
                return buf.decode("utf-8", errors="replace")

            def run_zsh_case(prefix: str, idx: int) -> str:
                sync = f"__SYNC_{idx}__"
                os.write(master_fd, prefix.encode("utf-8") + b"\x04")
                out = bytearray()
                deadline = time.monotonic() + 5.0
                got_data = False
                while time.monotonic() < deadline:
                    wait = 0.35 if got_data else max(0.05, deadline - time.monotonic())
                    r, _, _ = select.select([master_fd], [], [], wait)
                    if not r:
                        if got_data:
                            break
                        continue
                    try:
                        chunk = os.read(master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out.extend(chunk)
                    got_data = True
                os.write(master_fd, f"\x15echo {sync}\n".encode("utf-8"))
                read_until(f"{sync}\r\n".encode("utf-8"))
                read_until(b"PROMPT> ")
                raw = out.decode("utf-8", errors="replace")
                return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", raw)

            try:
                read_until(b"PROMPT> ", timeout=10.0)

                subcmds = run_zsh_case("nekopull ", 1)
                self.assertIn("daemon", subcmds)
                self.assertIn("completion", subcmds)
                self.assertNotIn("--config", subcmds)

                globals_out = run_zsh_case("nekopull -", 2)
                for flag in ("--config", "--log-file", "--version", "--verbose"):
                    self.assertIn(flag, globals_out)

                levels_out = run_zsh_case("nekopull add s1 --levels=", 3)
                for lvl in ("0", "1", "2", "3"):
                    self.assertIn(lvl, levels_out)
                self.assertNotRegex(levels_out, r"\b4\b")

                res_out = run_zsh_case("nekopull add s1 --resolutions=", 4)
                self.assertIn("1440p", res_out)
                self.assertIn("576p", res_out)

                audio_out = run_zsh_case("nekopull add s1 --audio=ja,e", 5)
                self.assertIn("en", audio_out)
                self.assertIn("enm", audio_out)

                subs_out = run_zsh_case("nekopull add s1 --subs=ja,e", 6)
                self.assertIn("en", subs_out)
                self.assertIn("enm", subs_out)

                counter_file.unlink(missing_ok=True)
                remove_out = run_zsh_case("nekopull remove ", 7)
                self.assertIn("s1", remove_out)
                self.assertIn("Show One", remove_out)
                self.assertIn("s2", remove_out)
                self.assertEqual(
                    len(counter_file.read_text(encoding="utf-8").splitlines()),
                    1,
                )

                edit_all_out = run_zsh_case("nekopull edit --all ", 8)
                self.assertNotIn("Show One", edit_all_out)
                self.assertNotIn("Show Two", edit_all_out)
                self.assertEqual(
                    len(counter_file.read_text(encoding="utf-8").splitlines()),
                    1,
                )

                ep_out = run_zsh_case("nekopull forget s1 --episode ", 9)
                self.assertIn("S03E09", ep_out)
                self.assertIn("S04E01-E02", ep_out)
                self.assertNotIn("Part 1", ep_out)

                list_out = run_zsh_case("nekopull list ", 10)
                self.assertIn("s1", list_out)
                self.assertIn("Show One", list_out)

                list_second_out = run_zsh_case("nekopull list s1 ", 11)
                self.assertNotIn("Show One", list_second_out)
                self.assertNotIn("Show Two", list_second_out)

                run_out = run_zsh_case("nekopull run --dry-run ", 12)
                self.assertIn("s1", run_out)
                self.assertIn("s2", run_out)
            finally:
                try:
                    os.write(master_fd, b"\x15exit\n")
                except OSError:
                    pass
                try:
                    os.close(master_fd)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)

    def test_powershell_completion_executes(self):
        candidates = [
            sh
            for sh in ("pwsh", "powershell")
            if (found := shutil.which(sh))
            and (sys.platform != "win32" or found.lower().endswith((".exe", ".cmd", ".bat")))
        ]
        if not candidates:
            self.skipTest("pwsh/powershell not installed")
        script = nekopull_completions._powershell_completion()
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
                '[[show]]\nmedia_id = "s1"\n\n'
                '[[show]]\nmedia_id = "s2"\ntitle = "Show Two"\n',
            )
            with State(tmp_path / "state.db") as state:
                state.record_media("s1", "Canonical One")
                state.record("s1", make_release(season=3, episode=9, title="Show S03E09"))
                state.record(
                    "s1",
                    make_release(
                        season=4,
                        episode=0,
                        batch=True,
                        infohash="pack1",
                        title="Show S04 Part 1",
                        covered_episodes=((4, 1), (4, 2)),
                    ),
                )

            shim_dir = tmp_path / "bin"
            shim_dir.mkdir()
            repo_root = str(Path(__file__).resolve().parents[1])
            if sys.platform == "win32":
                shim = shim_dir / "nekopull.cmd"
                shim.write_text(
                    f'@echo off\nset PYTHONPATH={repo_root}\n"{sys.executable}" -m nekopull %*\n',
                    encoding="utf-8",
                )
            else:
                shim = shim_dir / "nekopull"
                shim.write_text(
                    f'#!/bin/sh\nPYTHONPATH={json.dumps(repo_root)} exec "{sys.executable}" -m nekopull "$@"\n',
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
                "    'nekopull completion powershell extra ',\n"
                f"    'nekopull --config {cfg_quoted} run ',\n"
                f"    'nekopull --config {cfg_quoted} list ',\n"
                f"    'nekopull --config {cfg_quoted} list s1 ',\n"
                f"    'nekopull --config {cfg_quoted} forget s1 --episode ',\n"
                f"    'nekopull --config={cfg_quoted} forget s1 --episode=S03',\n"
                "    'nekopull edit s1 --unset ',\n"
                f"    'nekopull --config {cfg_quoted} remove ',\n"
                "    'nekopull add s1 --resolutions ',\n"
                "    'nekopull add s1 --levels ',\n"
                "    'nekopull add s1 --audio ja,e',\n"
                "    'nekopull add s1 --audio=ja,',\n"
                "    'nekopull add s1 --subs ',\n"
                f"    'nekopull --config {cfg_quoted} edit --all ',\n"
                "    'nekopull edit s1 --unset=levels,p'\n"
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
            shells: list[tuple[str, int]] = []
            for sh in candidates:
                probe = subprocess.run(
                    [sh, "-NoProfile", "-NonInteractive", "-Command", "Write-Output $PSVersionTable.PSVersion.Major"],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=15,
                )
                out = probe.stdout.strip()
                if probe.returncode == 0 and out.isdigit():
                    shells.append((sh, int(out)))
            if not shells:
                self.skipTest("pwsh/powershell not installed")
            for shell, major in shells:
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
                    msg=f"{shell} (PS {major}) failed:\nstdout={proc.stdout}\nstderr={proc.stderr}",
                )
                data = json.loads(proc.stdout)
                for subcmd in ("run", "daemon", "add", "remove", "edit", "forget", "completion"):
                    self.assertIn(subcmd, data["nekopull "]["texts"])
                if major >= 6:
                    # Windows PowerShell 5.1 does not invoke -Native completers for tokens starting with '-'
                    # (PowerShell/PowerShell#2912).
                    for flag in ("--config", "--log-file", "--log-backups", "--verbose", "-v", "--version"):
                        self.assertIn(flag, data["nekopull -"]["texts"])
                    self.assertEqual(data["nekopull run --"]["texts"], ["--dry-run"])
                    self.assertEqual(
                        data["nekopull daemon --interval=1"]["texts"],
                        ["--interval=1h", "--interval=1d"],
                    )
                self.assertEqual(
                    data["nekopull daemon --interval "]["texts"], ["30m", "1h", "6h", "1d"]
                )
                self.assertEqual(
                    data["nekopull completion "]["texts"], ["bash", "zsh", "powershell"]
                )
                for shell_name in ("bash", "zsh", "powershell"):
                    self.assertNotIn(shell_name, data["nekopull completion powershell "]["texts"])
                    self.assertNotIn(shell_name, data["nekopull completion powershell extra "]["texts"])
                run_case = f"nekopull --config {cfg_quoted} run "
                self.assertEqual(data[run_case]["texts"], ["s1", "s2"])
                self.assertEqual(
                    data[run_case]["labels"], ["s1 -- Canonical One", "s2 -- Show Two"]
                )
                list_case = f"nekopull --config {cfg_quoted} list "
                self.assertEqual(data[list_case]["texts"], ["s1", "s2"])
                self.assertEqual(
                    data[list_case]["labels"], ["s1 -- Canonical One", "s2 -- Show Two"]
                )
                list_second_case = f"nekopull --config {cfg_quoted} list s1 "
                self.assertNotIn("s1", data[list_second_case]["texts"])
                self.assertNotIn("s2", data[list_second_case]["texts"])
                ep_case = f"nekopull --config {cfg_quoted} forget s1 --episode "
                self.assertEqual(data[ep_case]["texts"], ["S03E09", "S04E01-E02"])
                self.assertIn("title", data["nekopull edit s1 --unset "]["texts"])
                rm_case = f"nekopull --config {cfg_quoted} remove "
                self.assertEqual(data[rm_case]["texts"], ["s1", "s2"])

                self.assertIn("1440p", data["nekopull add s1 --resolutions "]["texts"])
                self.assertIn("576p", data["nekopull add s1 --resolutions "]["texts"])
                self.assertEqual(data["nekopull add s1 --levels "]["texts"], ["0", "1", "2", "3"])
                self.assertNotIn("4", data["nekopull add s1 --levels "]["texts"])
                self.assertIn("en", data["nekopull add s1 --audio ja,e"]["texts"])
                self.assertIn("enm", data["nekopull add s1 --audio ja,e"]["texts"])
                self.assertIn("en", data["nekopull add s1 --subs "]["texts"])
                self.assertIn("ja", data["nekopull add s1 --subs "]["texts"])
                edit_all_case = f"nekopull --config {cfg_quoted} edit --all "
                self.assertNotIn("s1", data[edit_all_case]["texts"])
                self.assertNotIn("s2", data[edit_all_case]["texts"])
                if major >= 6:
                    ep_eq_case = f"nekopull --config={cfg_quoted} forget s1 --episode=S03"
                    self.assertEqual(data[ep_eq_case]["texts"], ["--episode=S03E09"])
                    self.assertIn("en", data["nekopull add s1 --audio=ja,"]["texts"])
                    self.assertNotIn("ja", data["nekopull add s1 --audio=ja,"]["texts"])
                    self.assertIn(
                        "private_magnet",
                        data["nekopull edit s1 --unset=levels,p"]["texts"],
                    )


if __name__ == "__main__":
    unittest.main()
