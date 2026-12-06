# nekopull

A small poller for nekoBT. It checks the shows you list for
new episodes and hands the magnet link to your torrent client — Transmission
today, others by adding a backend.

## Install

### Windows installer

Download `nekopull-<version>-setup.exe` from GitHub Releases (no Python
required). It installs `nekopull.exe` (CLI) and `nekopullw.exe` (windowless
daemon), optionally creates an initial `config.toml` from your chosen client
and filter defaults, adds `nekopull` to `PATH`, and registers logon startup by
default. Open a new terminal afterwards if `PATH` was updated.

### From source (Python 3.11+, stdlib only)

```sh
python3 -m venv .venv && .venv/bin/pip install .
source .venv/bin/activate    # or use .venv/bin/nekopull
```

## Set up

1. Enable RPC access in Transmission (*Edit → Preferences → Remote → Allow remote access* on Windows; *Preferences → Remote* on Linux).

2. Find the id of a show:

   ```sh
   nekopull lookup "towa no yuugure"
   #     s1539  2025  Dusk Beyond the End of the World
   ```

3. Edit `~/.config/nekopull/config.toml` (Linux) or `%APPDATA%\nekopull\config.toml`
   (Windows). The Windows installer can generate this file for you, or you can
   copy `config.example.toml` from the install folder / checkout, or write:

   ```toml
   # apikey = "..."   # optional, see "Where credentials live"

   [client]
   type = "transmission"
   url = "http://127.0.0.1:9091/transmission/rpc"

   [[show]]
   media_id = "s1539"  # Dusk Beyond the End of the World
   ```

4. Check the setup and try a dry run (or `nekopull run` for a one-off poll):

   ```sh
   nekopull verify
   nekopull run --dry-run
   ```

## Running as a daemon

`nekopull daemon` resolves the API key and client credentials once at start-up,
keeps them in memory, and polls every `interval` (default `1d`).

### Linux (systemd)

Copy `systemd/nekopull.service` to `~/.config/systemd/user/`, set `ExecStart`
to the installed `nekopull`, then enable and start it:

```sh
systemctl --user daemon-reload
systemctl --user enable --now nekopull.service
```

`nekopull.service` runs under `graphical-session.target` so a keyring prompt can
appear. On a headless machine, attach it to `default.target` and start it now:

```sh
systemctl --user add-wants default.target nekopull.service
systemctl --user start nekopull.service
```

(Add `loginctl enable-linger "$USER"` if it should also run before you log in.)
Logs go to `journalctl --user -u nekopull.service`.

### Windows

The Windows installer registers `nekopullw.exe daemon` to start at logon by
default (run `nekopullw daemon` once to start it right away without logging off).
When installed via `pip`, place a shortcut to `pythonw.exe -m nekopull daemon`
(from your venv's `Scripts` folder if using one) in `shell:startup`.

When running without a console (`nekopullw.exe` or `pythonw`), logs go
automatically to `%LOCALAPPDATA%\nekopull\nekopull.log` (rotated at 1 MB,
keeping 3 backups).

### Config reloads

Editing `config.toml` triggers a reload after 5 seconds and an immediate poll
across all shows; `last_poll` still skips episodes older than the previous poll,
so widening a filter only picks up older skipped episodes after `nekopull forget MEDIA_ID`.
Stubbed credentials stay cached in memory; replacing a stub with a literal value
updates the running daemon's cache, and `nekopull verify` or `nekopull run` moves
it back into the keyring afterwards.

## Configuration

Everything except `[[show]]` is optional. Override the default config or state
paths with `--config` / `NEKOPULL_CONFIG` and `NEKOPULL_STATE`.

| key | default | meaning |
| --- | --- | --- |
| `apikey` | — | optional nekoBT API key; without it searches run anonymously and magnets are public. Moved to libsecret / Windows Credential Manager automatically when available |
| `state_path` | `~/.local/state/nekopull/state.db` (`%LOCALAPPDATA%\nekopull\state.db` on Windows) | where added releases are recorded |
| `interval` | `1d` | time between daemon polls, e.g. `30m`, `6h`, `1d` |

### `[[show]]`

One block per show. Any key from `[defaults]` may be set here to override it.

| key | meaning |
| --- | --- |
| `media_id` | required; find it with `nekopull lookup` |
| `title` | optional decorative display label shown by `nekopull list` until a poll records nekoBT's title (never used for filtering) |
| `begin` | first episode to consider; e.g. `S03`, `S03E07`, `3x07` or an absolute number |

### `[defaults]`

| key | default | meaning |
| --- | --- | --- |
| `levels` | any | sub levels to accept, e.g. `[2, 3]` |
| `codec` | any | accepted codecs: `h264`, `h265`, `av1`, `vp9`, `mpeg2`, `xvid`, `wmv`, `vc1`; a string or a list |
| `type` | any | release type, e.g. `web_dl`, `bd_remux`, `dvd_raw`; a string or a list |
| `resolutions` | `["1080p"]` | accepted resolutions (`2160p`, `1440p`, `1080p`, `720p`, `576p`, `480p`), read from the title; `[]` accepts any |
| `groups` | `[]` | canonical group names to prefer, case-insensitive, including joint releases (a preference, not a filter; find with `nekopull lookup MEDIA_ID`) |
| `batch` | `false` | accept season batches, tracked per season |
| `private_magnet` | `true` | hand over your private magnet when available (falls back to public without `apikey`) |
| `subdir` | `false` | download into a per-show subdirectory (`true`/`false` here; `[[show]]` also accepts a folder name) |
| `audio` | `[]` | audio languages that must all be present, e.g. `["ja"]` |
| `subs` | `[]` | subtitle languages, official or fansub, matching at least one |
| `hardsub` | any | `true`/`false` to require the flag; unset accepts both |
| `mtl` | any | same for machine-translated subtitles |
| `otl` | any | same for "original translation" subtitles |

One release is taken per episode. When several match, the order of preference is
`groups`, then `resolutions`, then the highest accepted sub level (`-level`),
then `type`, then `codec`. Except for `levels`, each list doubles as a
preference order, so put the value you want first; anything still tied is the
newest release in the feed.

Only episodes that have aired are taken. A release whose episode nekoBT has not
mapped is accepted only up to the latest aired episode, so a mislabelled release
(`S05E14` for a 12-episode season) or a pre-air stays out.

**Sub levels** describe how much work went into the subtitles:

| level | meaning |
| --- | --- |
| 0 | official subtitles, untouched |
| 1 | official subtitles, lightly edited |
| 2 | small-scale fansubs |
| 3 | full-scale fansubs |

Leave `levels` unset to accept any. Only listed levels are eligible, and an
untagged release is skipped when the list is set.

**`type`** is where the release came from rather than what is in it:
`web_dl`, `web_encode`, `web_mini`, `bd_disc`, `bd_mini`, `bd_encode`,
`bd_remux`, `dvd_disc`, `dvd_raw`, `dvd_encode`, `tv_raw`, `tv_encode`, `vhs`,
`laserdisc`, `hybrid`, `other`.

**`audio` and `subs`** use nekoBT's language codes (`ja`, `en`, `fr-fr`,
`zh-hans`, `es-419`, …) and are matched from the release's own language fields.
`audio` requires *every* listed track — `["ja"]` accepts a dual-audio `ja,en`
release, but not an English-only dub. `subs` requires *any* listed language in
either the official or the fansub subtitle list, so a release whose English
subtitles came from a fansub still matches. A bare code also accepts its
regional variants (`zh` matches `zh-hans`), but `enm` (English (Weeb)) is its
own code. An unknown language is a config error, and a release without the
matching fields is skipped while the filter is set.

`hardsub`, `mtl` and `otl` are on/off flags taken from the same fields: leave
them unset to accept either value, or set `false` to reject those releases.

`levels`, `codec` and `type` are passed to nekoBT's search API, so each page
holds only matching releases.

`subdir` controls whether episodes go directly into the base directory
(`false`) or into a subdirectory (`true` uses a filesystem-safe version of the
show's nekoBT title, falling back to `media_id` if needed). A `[[show]]` entry
can also set `subdir = "Custom/Name"` using `/` separators (converted
automatically on Windows) regardless of `[defaults].subdir`. The base directory
comes from `[client].download_dir`, or from the torrent client's own default
download directory when `download_dir` is unset.

Releases are read newest-first, 100 at a time. The first poll for a show reads
back to its first release; later polls read only back to the previous poll, so a
normal poll costs one page. Paging follows upload time, which means a reupload
of an old episode is seen, and an add that fails is retried on the next poll.

### `[client]`

| key | default | meaning |
| --- | --- | --- |
| `type` | `transmission` | client backend |
| `url` | `http://127.0.0.1:9091/transmission/rpc` | client RPC endpoint |
| `username`, `password` | `""` | optional HTTP auth |
| `download_dir` | unset | optional base download location passed to the client |

To support another client, implement `version()`, `add(magnet, tags, download_dir=None)`,
and optionally `default_download_dir()` in a `TorrentClient` subclass and
register it in `CLIENTS`; nothing else changes.

### Where credentials live

If `secret-tool` (libsecret on Linux) is installed, or on Windows via Windows
Credential Manager, the first `run` or `verify` moves every credential it finds
into the OS secret store and leaves a `"keyring"` stub behind:

```toml
apikey = "keyring"

[client]
username = "keyring"
password = "keyring"
```

Entries are stored as `service nekopull username <name>` in libsecret, or
`nekopull/<name>` in Windows Credential Manager, where `<name>` is `apikey`,
`client-username` or `client-password`. From then on the values are read back at
start-up, so `config.toml` holds no secrets. Without a secret store the values
stay in the file and are used as is; `--dry-run` never rewrites anything.

Only `run` (not `--dry-run`), `verify`, and `daemon` resolve secrets.
`run --dry-run`, `list`, `add`, `remove`, `edit`, and `forget` work with a locked keyring.
Note that commands that rewrite `config.toml` (`add`, `remove`, `edit`, and
credential migration) serialize clean TOML without preserving hand-written comments.

If the keyring is reset, nekopull names the missing entry — put a real value
back in the file and `run`/`verify` will store it again.

## Commands

| command | what it does |
| --- | --- |
| `nekopull run` | poll every show once, add new episodes |
| `nekopull run --dry-run` | report only, add nothing |
| `nekopull run --show MEDIA_ID` | restrict to one show (repeatable) |
| `nekopull daemon` | poll continuously and watch the config (`--interval VALUE`, `--dry-run`) |
| `nekopull lookup TEXT\|MEDIA_ID` | find show ids (`--limit N`, default 10), or pass a media id / `--groups` / `--episodes` for release groups and episodes |
| `nekopull list` | show the configured shows, one per line: `media_id`, title, overrides |
| `nekopull list --episodes MEDIA_ID` | print the episodes already recorded for one show |
| `nekopull add MEDIA_ID [OPTIONS]` | add a `[[show]]` entry (`--title`, `--fetch-title`, `--begin`, `--levels`, `--codec`, `--type`, `--resolutions`, `--groups`, `--audio`, `--subs`, `--batch`/`--no-batch`, `--private-magnet`/`--no-private-magnet`, `--hardsub`/`--no-hardsub`, `--mtl`/`--no-mtl`, `--otl`/`--no-otl`, `--subdir`, `--dry-run`) |
| `nekopull edit MEDIA_ID ...\|--all [OPTIONS]` | update configured show(s) (`--all --fetch-title` populates every `title` in one write; `--unset KEY` removes keys back to defaults; same options as `add`) |
| `nekopull remove MEDIA_ID ...` | remove show(s) from `config.toml` (`--forget` also clears recorded state, `--dry-run`) |
| `nekopull forget MEDIA_ID ...` | drop recorded state so the next poll offers episodes again (`--episode S03E09`, `--dry-run`) |
| `nekopull verify` | check the API key, nekoBT and the client |
| `nekopull completion bash\|zsh\|powershell` | print a shell completion script |

`forget` only touches nekopull's own state. The torrent stays in the client, so
a forgotten episode comes back as `(duplicate)` unless you remove it there too.
It always clears the show's last-poll time, so the next run reads the whole
catalogue again; `--episode` only narrows which episode records are removed.

Global options go before the subcommand: `--config PATH`, `-v` / `--verbose`
(debug logging), `--log-file PATH` (timestamped rotating logs at 1 MB),
`--log-backups N` (default `3`), and `--version`.

### Shell completion

```sh
# bash: bash-completion picks this up on the next shell
mkdir -p ~/.local/share/bash-completion/completions
nekopull completion bash > ~/.local/share/bash-completion/completions/nekopull

# zsh: add ~/.zfunc to fpath before compinit runs, then start a new shell
mkdir -p ~/.zfunc
nekopull completion zsh > ~/.zfunc/_nekopull
# Ensure `fpath+=(~/.zfunc)` appears above `compinit` in ~/.zshrc
```

```powershell
# PowerShell: create $PROFILE if missing and load completion on shell start
if (!(Test-Path $PROFILE)) { New-Item -ItemType File -Path $PROFILE -Force | Out-Null }
Add-Content $PROFILE 'nekopull completion powershell | Out-String | Invoke-Expression'
```

Subcommands and their options complete, `--config` and `--log-file` complete
file paths, `completion` offers `bash`/`zsh`/`powershell`, and `forget`, `--show`,
and `list --episodes` complete the configured media ids. `--episode` completes
the episodes already recorded for the show named earlier on the line, in both
`--episode S03E09` and `--episode=S03E09` forms; `daemon --interval` offers
`30m`/`1h`/`6h`/`1d`. Both zsh and PowerShell display the title nekoBT reports
alongside each id (or the id alone if not polled yet).

The generated bash and zsh scripts bake in the command and option tables, so
regenerate them after upgrading (PowerShell generates on startup). Every shell
queries `nekopull list` dynamically for show ids and episodes.

Exit status: `0` success, `1` a lookup found nothing or a show/client operation
failed, `2` configuration or API/network problem, `130` interrupted (`Ctrl-C`).

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Licence

MIT.
