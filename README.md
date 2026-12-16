# nekopull

A small poller for nekoBT. It checks the shows you list for
new episodes and hands the magnet link to your torrent client — Transmission
today, others by adding a backend.

## Install

### Windows installer

Download `nekopull-<version>-setup.exe` from GitHub Releases (no Python
required). It installs `nekopull.exe` (CLI) and `nekopullw.exe` (windowless
daemon), adds `nekopull` to `PATH`, and registers logon startup by default. On a
fresh install, the wizard can create `%APPDATA%\nekopull\config.toml` from your
client and default filter settings (`resolutions = ["1080p"]`, `Sub levels`
blank for any level `0=official..3=fansub`, and no `[[show]]` entries yet);
upgrades stop any running `nekopullw.exe`, replace the bundle cleanly, keep your
existing `config.toml`, and restart the daemon automatically. Open a new
terminal afterwards if `PATH` was updated.

### From source (Python 3.11+)

```sh
python3 -m venv .venv && .venv/bin/pip install .
source .venv/bin/activate    # or use .venv/bin/nekopull
```

## Set up

1. Enable RPC access in Transmission (*Edit → Preferences → Remote → Allow remote access* on Windows; *Preferences → Remote* on Linux).

2. Find a show's id, then inspect its episodes and release groups:

   ```sh
   nekopull lookup "towa no yuugure"
   #     s1539  2025  Dusk Beyond the End of the World

   nekopull lookup s1539
   # lists aired seasons and available release groups (e.g. erai-raws, toonshub)
   ```

   Pass `--group NAME` to inspect one group's episodes, sub levels, and release types (`nekopull lookup s1539 --group toonshub`).

3. Add the show, optionally restricting it to specific release groups in priority order:

   ```sh
   nekopull add s1539
   nekopull add s1539 --groups toonshub,erai-raws
   ```

   This creates `~/.config/nekopull/config.toml` (Linux) or
   `%APPDATA%\nekopull\config.toml` (Windows) with default Transmission settings
   if missing, or appends to an existing config. Change groups or other
   overrides later with `nekopull edit s1539 --groups ...`. Alternatively, copy
   `config.example.toml` or edit the file manually — see
   [Where credentials live](#where-credentials-live) for `apikey`:

   ```toml
   # apikey = "..."   # optional

   [client]
   type = "transmission"
   url = "http://127.0.0.1:9091/transmission/rpc"

   [[show]]
   media_id = "s1539"
   title = "Dusk Beyond the End of the World"
   # groups = ["toonshub", "erai-raws"]   # optional; restricts to these uploading groups
   ```

4. Check the setup, preview a poll, and run once (or see
   [Running as a daemon](#running-as-a-daemon)):

   ```sh
   nekopull verify
   nekopull run --dry-run
   nekopull run
   ```

## Running as a daemon

`nekopull daemon` resolves the API key and client credentials once at start-up,
keeps them in memory, and polls every `interval` (default `1d`). If no shows are
configured yet, it starts cleanly and sits idle watching `config.toml` until a
show is added.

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
default, offers to start it on a fresh install, and restarts it automatically on
upgrades. When installed via `pip`, place a shortcut to `pythonw.exe -m nekopull daemon`
(from your venv's `Scripts` folder if using one) in your Startup folder
(`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`).

When running without a console (`nekopullw.exe` or `pythonw`), logs go
automatically to `%LOCALAPPDATA%\nekopull\nekopull.log` (rotated at 1 MB,
keeping 3 backups).

### Config reloads

Editing `config.toml` triggers a reload after 5 seconds and an immediate poll
across all shows (or leaves the daemon idle watching `config.toml` if no shows
remain). Because later polls stop paging once they reach uploads older than the
previous poll rather than filtering items on fetched pages, widening a filter
only picks up older episodes from earlier pages after `nekopull forget MEDIA_ID`.
Credentials already resolved from the keyring stay cached in memory; replacing a
`"keyring"` placeholder in `config.toml` with a literal value updates the
daemon's cache, and `nekopull verify` or `nekopull run` moves it back into the
keyring afterwards (see [Where credentials live](#where-credentials-live)).

## Configuration

Everything except `[[show]]` is optional. Override the default config path with
`--config` / `NEKOPULL_CONFIG`; `NEKOPULL_STATE` sets the default state path
when `state_path` is unset in `config.toml`.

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
| `title` | optional display label shown by `nekopull list` until a poll records nekoBT's title (never used for filtering) |
| `begin` | first episode to consider; e.g. `S03`, `S03E07`, or an absolute number |

### `[defaults]`

| key | default | meaning |
| --- | --- | --- |
| `levels` | any | sub levels `0`–`3` (`0=official..3=fansub`); filter only, single integer or list; `[]` or unset accepts any |
| `codec` | any | accepted codecs (`h264`, `h265`, `av1`, `vp9`, `mpeg2`, `xvid`, `wmv`, `vc1`); filter and preference order |
| `type` | any | release types, e.g. `web_dl`, `bd_remux`, `dvd_raw` (more below); filter and preference order |
| `resolutions` | `["1080p"]` | accepted resolutions (`2160p`, `1440p`, `1080p`, `720p`, `576p`, `480p`), read from the title; filter and preference order; `[]` accepts any |
| `groups` | `[]` | accepted uploading group names, case-insensitive, ignoring credited source groups; filter and preference order; `[]` accepts any; find with `nekopull lookup MEDIA_ID` |
| `batch` | `false` | accept season batches; mapped packs track exact covered episodes so split-cour parts stay independent |
| `private_magnet` | `true` | hand over your private magnet when available (falls back to public without `apikey`) |
| `subdir` | `false` | download into a per-show subdirectory (`true`/`false` here; `[[show]]` also accepts a folder name) |
| `audio` | `[]` | audio languages that must all be present, e.g. `["ja"]` (filter only) |
| `subs` | `[]` | subtitle languages, official or fansub, matching at least one (filter only) |
| `hardsub` | any | `true`/`false` to require or reject hardsubs; unset accepts both |
| `mtl` | any | same for machine-translated subtitles |
| `otl` | any | same for `"original translation"` subtitles |

#### Selection and preference order

One release is taken per episode. When several match, the tie-breaking order is
`groups`, then `resolutions`, then the highest accepted sub level, then `type`,
then `codec`; anything still tied is the newest release in the feed. Only
`groups`, `resolutions`, `type`, and `codec` act as preference orders (put your
preferred value first); `levels`, `audio`, and `subs` are filters only.

All list keys (`levels`, `codec`, `type`, `resolutions`, `groups`, `audio`,
`subs`) accept either a single value or a list. Setting any list key to `[]` on
a `[[show]]` entry clears the inherited `[defaults]` list.

Releases that nekoBT maps to an episode are accepted even if the site's listed
air date is still in the future, such as early streaming drops. A release whose
episode nekoBT has not mapped is accepted only if that episode has aired or
falls within the latest aired episode, keeping mislabelled titles like `S05E14`
for a 12-episode season out.

#### Sub levels

| level | meaning |
| --- | --- |
| 0 | official subtitles, untouched |
| 1 | official subtitles, lightly edited |
| 2 | small-scale fansubs |
| 3 | full-scale fansubs |

Leave `levels` unset or `[]` to accept any. Only listed levels are eligible, and
an untagged release is skipped when the list is set.

#### Release types

`type` matches where the release came from rather than what is in it:
`web_dl`, `web_encode`, `web_mini`, `bd_disc`, `bd_mini`, `bd_encode`,
`bd_remux`, `dvd_disc`, `dvd_raw`, `dvd_encode`, `tv_raw`, `tv_encode`, `vhs`,
`laserdisc`, `hybrid`, `other`.

#### Languages and flags

`audio` and `subs` use nekoBT's language codes (`ja`, `en`, `fr-fr`, `zh-hans`,
`es-419`, …) and are matched from the release's own language fields. `audio`
requires *every* listed track — `["ja"]` accepts a dual-audio `ja,en` release,
but not an English-only dub. `subs` requires *any* listed language in either the
official or the fansub subtitle list, so a release whose English subtitles came
from a fansub still matches. A bare code also accepts its regional variants
(`zh` matches `zh-hans`), but `enm` (English (Weeb)) is its own code. An unknown
language is a config error, and a release without the matching fields is skipped
while the filter is set.

`hardsub`, `mtl`, and `otl` (`"original translation"`) are boolean filters taken
from the same fields: leave them unset to accept either value, or set
`true`/`false` to require or reject those releases.

#### API filtering and paging

`levels`, `codec`, `type`, and `batch = false` (when `batch` is `false`) are
passed to nekoBT's search API, so each page holds only matching releases; the
remaining filters apply locally.

Releases are read newest-first, 100 at a time. The first poll for a show reads
back to its first release; later polls stop paging once a page contains an
upload older than the previous poll (items already on fetched pages are not
filtered by poll time, so reuploads of old episodes are still seen, and an add
that fails is retried on the next poll).

#### Download folders

`subdir` controls whether episodes go directly into the base directory
(`false`) or into a subdirectory (`true` uses a filesystem-safe version of the
show's nekoBT title, falling back to `media_id` if needed). A `[[show]]` entry
can also set `subdir = "Custom/Name"` using `/` separators (converted
automatically on Windows) regardless of `[defaults].subdir`. The base directory
comes from `[client].download_dir`, or from the torrent client's own default
download directory when `download_dir` is unset.

### `[client]`

| key | default | meaning |
| --- | --- | --- |
| `type` | `transmission` | client backend |
| `url` | `http://127.0.0.1:9091/transmission/rpc` | client RPC endpoint |
| `username`, `password` | `""` | optional HTTP auth |
| `download_dir` | unset | optional base download location passed to the client |

To support another client, define a `TorrentClient` subclass with `name = "..."`,
implement `version()`, `add(magnet, tags, download_dir=None)`, and optionally
`default_download_dir()`, and register `cls.name: cls` in `CLIENTS`; nothing
else changes.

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
`client-username`, or `client-password`. From then on the values are read back
at start-up, so `config.toml` holds no secrets. Without a secret store the values
stay in the file and are used as is; `--dry-run` never rewrites `config.toml`
and does not create `state.db` if missing.

Only `run` (not `--dry-run`), `verify`, and `daemon` resolve secrets.
`run --dry-run`, `lookup`, `list`, `add`, `remove`, `edit`, `forget`, and
`completion` work with a locked keyring; `lookup` and `completion` also work
without a config file (`add` creates one if missing). Commands that rewrite
`config.toml` (`add`, `remove`, `edit`, and credential migration) preserve
hand-written comments and formatting.

If the keyring is reset, nekopull names the missing entry — put a real value
back in the file and `run`/`verify` will store it again.

## Commands

| command | what it does |
| --- | --- |
| `nekopull run [MEDIA_ID ...]` | poll all configured shows once, or only the listed show(s) (`--dry-run` reports without adding anything or creating `state.db`) |
| `nekopull daemon` | poll continuously and watch `config.toml` (`--interval VALUE`, `--dry-run`; idles with 0 shows) |
| `nekopull lookup TEXT\|MEDIA_ID` | find show ids (`--limit N`, `>= 1`, default `10`), or pass a media id / `--group NAME` / `--episodes` for release groups and clickable episodes |
| `nekopull list` | show configured shows, aligned on TTY (with clickable titles) and tab-separated when piped: `media_id`, title, overrides |
| `nekopull list MEDIA_ID` | print recorded episodes and packs for one show, aligned on TTY (with clickable torrent links) and tab-separated when piped |
| `nekopull add MEDIA_ID ... [OPTIONS]` | add `[[show]]` entry/entries (fetches `title` from nekoBT unless `--title` overrides it; `--title ""` skips it; `--begin`, `--dry-run`, plus any `[defaults]` override flag) |
| `nekopull edit MEDIA_ID ...\|--all [OPTIONS]` | update configured show(s) (`--fetch-title` or `--all --fetch-title` looks up `title` from nekoBT; `--unset KEY` clears overrides back to defaults; `--dry-run`; same options as `add`) |
| `nekopull remove MEDIA_ID ...` | remove show(s) from `config.toml` (`--forget` also clears recorded state, `--dry-run`) |
| `nekopull forget MEDIA_ID ...` | drop recorded state so the next poll offers matching torrents again (`--episode SPEC` matches exact specs like `S03E09`, `S04E01-E16`, or `S04` from `list MEDIA_ID`, repeatable; `--dry-run`) |
| `nekopull verify` | check the API key, nekoBT, and the client (works with 0 shows) |
| `nekopull completion bash\|zsh\|powershell` | print a shell completion script |

**`add` / `edit` flag conventions:** Filter and preference flags (`--levels`, `--codec`, `--type`, `--resolutions`, `--groups`, `--audio`, `--subs`) accept comma-separated values or repeated flags; boolean flags (`--hardsub`, `--mtl`, `--otl`, `--batch`, `--private-magnet`) have `--no-*` opposites, and `--subdir` accepts `true`, `false`, or a relative folder name.
`edit --unset` takes comma-separated or repeatable keys (any `[[show]]` key except `media_id`, including hyphenated `private-magnet`).

`forget` only touches nekopull's own state. The torrent stays in the client, so
a forgotten episode or pack comes back as `(duplicate)` unless you remove it
there too. Forgetting a whole show or a matched release clears the show's
last-poll time so the next run reads the catalogue again; `--episode SPEC`
matches exact grabbed releases from `list MEDIA_ID`, so forgetting an
episode inside a pack is a no-op unless you name the pack's own spec (e.g.
`S04E01-E16`).

Global options go before the subcommand: `--config PATH`, `-v` / `--verbose`
(debug logging), `--log-file PATH` (timestamped rotating logs at 1 MB),
`--log-backups N` (default `3`), and `--version`.

### Exit status

- `0`: success
- `1`: `lookup` matched nothing (or `--group` matched no group on a media id), `run` or `verify` failed an API/network/client/key check, or bulk `edit --fetch-title` failed on one or more shows
- `2`: CLI usage error, configuration or file I/O error, or single-target `lookup` / `edit --fetch-title` API/network error
- `130`: interrupted (`Ctrl-C`)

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

Completions cover subcommands, options, file paths (`--config`, `--log-file`),
`completion` shells (`bash`, `zsh`, `powershell`), `daemon --interval`
(`30m`/`1h`/`6h`/`1d`), configured show ids (`run`, `list`,
`remove`, `forget`, and `edit` unless `--all` is given), `forget --episode`
(recorded episode and pack specs for the show named earlier on the line, in
`--episode SPEC` and `--episode=SPEC` forms), and `add`/`edit` option values (`--levels` `0`–`3`,
`--codec`, `--type`, `--resolutions` including `1440p`/`576p`, `--audio`/`--subs`
language codes, `--subdir`, and `edit --unset` keys, including `--flag=` and
comma-separated forms). Both `zsh` and PowerShell show nekoBT's reported title
alongside each id, falling back to `[[show]].title` before the first poll; all
shells query `nekopull list` dynamically, while bash and zsh bake in command
and option tables (regenerate after upgrading; PowerShell generates on startup).

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Licence

MIT.
