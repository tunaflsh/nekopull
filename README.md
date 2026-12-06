# nekopull

A small poller for nekoBT. It checks the shows you list for
new episodes and hands the magnet link to your torrent client — Transmission
today, others by adding a backend.

## Dependencies

Python 3.11+

## Install

```sh
python3 -m venv .venv && .venv/bin/pip install .
source .venv/bin/activate    # or use .venv/bin/nekopull
```

On Windows, you can also download `nekopull-<version>-setup.exe` from
GitHub Releases (no Python required; installs `nekopull.exe` and
`nekopullw.exe`, with optional `PATH` and logon startup).

## Set up

1. Find the id of a show:

   ```sh
   nekopull lookup "towa no yuugure"
   #     s1539  2025  Dusk Beyond the End of the World
   ```

2. Copy `config.example.toml` from the checkout to
   `~/.config/nekopull/config.toml` (on Windows, `%APPDATA%\nekopull\config.toml`),
   or write:

   ```toml
   # apikey = "..."   # optional, see "Where credentials live"

   [client]
   type = "transmission"
   url = "http://127.0.0.1:9091/transmission/rpc"

   [[show]]
   media_id = "s1539"  # Dusk Beyond the End of the World
   ```

3. Check it, then start the service:

   ```sh
   nekopull verify
   nekopull run --dry-run
   ```

   A packaged build installs the unit. From a source install, copy
   `systemd/nekopull.service` to `~/.config/systemd/user/`, set its
   `ExecStart` to the installed `nekopull`, then enable it:

   ```sh
   systemctl --user daemon-reload
   systemctl --user enable --now nekopull.service
   ```

   `nekopull.service` runs `nekopull daemon` under `graphical-session.target`
   so a keyring prompt can appear; on a headless machine, enable it with
   `systemctl --user add-wants default.target nekopull.service`. It resolves
   the API key and client credentials once at start-up and keeps them in
   memory, then polls every `interval` (default `1d`).

   It watches `config.toml`: editing the file takes effect at once — a new
   show is polled immediately, filter changes apply to the next poll, and
   changing `interval` reschedules without a restart. Credentials are the
   exception: a stubbed value stays cached until you put a literal value in
   the file or restart the service.

   A one-off poll is just `nekopull run`.

   On Windows, the installer can register `nekopullw.exe daemon` to start at
   logon automatically (no admin required). When installed via `pip`, launch
   `pythonw -m nekopull daemon` at logon (for example via `shell:startup`, or an
   elevated `schtasks` command):

   ```powershell
   schtasks /Create /TN nekopull /SC ONLOGON /TR "pythonw -m nekopull daemon" /F
   ```

   When running without a console (`nekopullw.exe` or `pythonw`), logs go
   automatically to `%LOCALAPPDATA%\nekopull\nekopull.log` (rotated at 1 MB,
   keeping 3 backups).

## Configuration

Everything except `[[show]]` is optional.

| key | default | meaning |
| --- | --- | --- |
| `apikey` | — | optional nekoBT API key; without it searches run anonymously and magnets are public. Moved to libsecret / Windows Credential Manager automatically when available |
| `state_path` | `~/.local/state/nekopull/state.db` (`%LOCALAPPDATA%\nekopull\state.db` on Windows) | where added releases are recorded |
| `interval` | `1d` | time between daemon polls, e.g. `30m`, `6h`, `1d` |

### `[[show]]`

One block per show.

| key | meaning |
| --- | --- |
| `media_id` | required; find it with `nekopull lookup` (`annotate` comments the title next to it) |
| `begin` | first episode to consider; e.g. `S03`, `S03E07`, `3x07` or an absolute number |

Keys from `[defaults]` may be set here too; they win over the defaults.

### `[defaults]` and per-show overrides

Any key here can also be set on a single `[[show]]` to override it.

| key | default | meaning |
| --- | --- | --- |
| `levels` | any | sub levels to accept, e.g. `[2, 3]` |
| `codec` | any | accepted codecs: `h264`, `h265`, `av1`, `vp9`, `mpeg2`, `xvid`, `wmv`, `vc1`; a string or a list |
| `type` | any | release type, e.g. `web_dl`, `bd_remux`, `dvd_raw`; a string or a list |
| `resolutions` | `["1080p"]` | accepted resolutions, read from the title; a release without one is skipped |
| `groups` | `[]` | release groups to prefer (a preference, not a filter) |
| `batch` | `false` | accept season batches, tracked per season |
| `private_magnet` | `true` | hand over your private magnet (carries your passkey) |
| `subdir` | `false` | download into a per-show subdirectory (`true`, `false`, or per-show folder name) |
| `audio` | `[]` | audio languages that must all be present, e.g. `["ja"]` |
| `subs` | `[]` | subtitle languages, official or fansub, matching at least one |
| `hardsub` | any | `true`/`false` to require the flag; unset accepts both |
| `mtl` | any | same for machine-translated subtitles |
| `otl` | any | same for "original translation" subtitles |

One release is taken per episode. When several match, the order of preference is
`groups`, then `resolutions`, then the highest accepted sub level, then `type`,
then `codec`. Each list doubles as a preference order, so put the value you want
first; anything still tied is the newest release in the feed.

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
can also set `subdir = "Custom Name"` to use a specific relative folder name
regardless of `[defaults].subdir`. The base directory comes from
`[client].download_dir`, or from the torrent client's own default download
directory when `download_dir` is unset.

Releases are read newest-first, 100 at a time. The first poll for a show reads
back to its first release; later polls read only back to the previous poll, so a
normal poll costs one page. Paging follows upload time, which means a reupload
of an old episode is seen, and an add that fails is retried on the next poll.

### `[client]`

| key | meaning |
| --- | --- |
| `type` | client backend; currently `transmission` |
| `url` | client RPC endpoint; in Transmission, enable *Preferences → Remote* first |
| `username`, `password` | optional HTTP auth |
| `download_dir` | optional base download location passed to the client |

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

Only the commands that need the secrets read them: `run` (not a dry run),
`verify` and `daemon`. `list`, `annotate` and `--dry-run` work with a locked
keyring.

If the keyring is reset, nekopull names the missing entry — put a real value
back in the file and it will be stored again.

## Commands

| command | what it does |
| --- | --- |
| `nekopull run` | poll every show once, add new episodes |
| `nekopull daemon` | poll continuously and watch the config (used by the service) |
| `nekopull run --dry-run` | report only, add nothing |
| `nekopull run --show MEDIA_ID` | restrict to one show (repeatable) |
| `nekopull lookup TEXT` | find show ids (`--limit N`, default 5) |
| `nekopull list` | show the configured shows, one per line: `media_id`, title, overrides |
| `nekopull list --episodes MEDIA_ID` | print the episodes already recorded for one show |
| `nekopull annotate` | write nekoBT's title beside each `media_id` (`--dry-run` to preview) |
| `nekopull forget MEDIA_ID [--episode S03E09]` | drop recorded state so the next poll offers an episode again |
| `nekopull verify` | check the API key, nekoBT and the client |
| `nekopull completion bash\|zsh\|powershell` | print a shell completion script |

`forget` only touches nekopull's own state. The torrent stays in the client, so
a forgotten episode comes back as `torrent-duplicate` unless you remove it
there too. It always clears the show's last-poll time, so the next run reads the whole
catalogue again; `--episode` only narrows which episode records are removed.

Pass `-v` / `--verbose` before a command for debug logging (state path,
paging, title-fallback parsing, filter rejections and candidate ranking), or
`--log-file PATH` (with optional `--log-backups N`, default `3`) to also write
timestamped rotating logs to a file.

### Shell completion

```sh
# bash: bash-completion picks this up on the next shell
mkdir -p ~/.local/share/bash-completion/completions
nekopull completion bash > ~/.local/share/bash-completion/completions/nekopull

# zsh: add to fpath, then start a new shell
mkdir -p ~/.zfunc
nekopull completion zsh > ~/.zfunc/_nekopull
echo 'fpath+=(~/.zfunc)' >> ~/.zshrc
```

```powershell
# PowerShell: add to $PROFILE
Add-Content $PROFILE 'nekopull completion powershell | Out-String | Invoke-Expression'
```

Subcommands and their options complete, `--config` and `--log-file` complete file paths,
`completion` offers `bash`/`zsh`/`powershell`, and `forget`/`--show` complete the configured
media ids. `--episode` completes the episodes already recorded for the show
named earlier on the line, in both `--episode S03E09` and `--episode=S03E09`
forms; `daemon --interval` offers `30m`/`1h`/`6h`/`1d`. In zsh each id is shown
with the title nekoBT reports; a show that has not been polled yet appears as
its id alone.

The generated script bakes in the command and option tables, so regenerate it
after upgrading; it asks the installed `nekopull` for show ids and episodes each
time.

Exit status: `0` success, `1` a lookup found nothing or a show/client operation
failed, `2` configuration problem.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Licence

MIT.
