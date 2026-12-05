# nekopull

A small poller for nekoBT. It checks the shows you list for
new episodes and hands the magnet link to your torrent client — Transmission
today, others by adding a backend.

## Dependencies

Python 3.11+

## Install

```sh
python3 -m venv .venv && .venv/bin/pip install .
```

## Set up

1. Find the id of a show:

   ```sh
   nekopull lookup "towa no yuugure"
   #     s1539  2025  Dusk Beyond the End of the World
   ```

2. Create `~/.config/nekopull/config.toml` (start from
   `/usr/share/doc/nekopull/config.example.toml`):

   ```toml
   apikey = "YOUR-API-KEY"   # optional, see below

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
   systemctl --user enable --now nekopull.service
   ```

   `nekopull.service` runs `nekopull daemon` under `graphical-session.target`
   so keyring prompts have a display; on a headless machine, enable it with
   `systemctl --user add-wants default.target nekopull.service`. It resolves
   the API key and client credentials once at start-up and keeps them in
   memory, then polls every `interval` (default `1d`).

   It watches `config.toml`: editing the file takes effect at once — a new
   show is polled immediately, filter changes apply to the next poll, and
   changing `interval` reschedules without a restart. Credentials are the
   exception: a stubbed value stays cached until you put a literal value in
   the file or restart the service.

   A one-off poll is just `nekopull run`.

## Configuration

Everything except `[[show]]` is optional.

| key | default | meaning |
| --- | --- | --- |
| `apikey` | — | optional nekoBT API key; without it searches run anonymously and magnets are public. Moved to libsecret automatically when available |
| `state_path` | `~/.local/state/nekopull/state.db` | where grabbed episodes are recorded |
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

`levels`, `codec` and `type` are also sent to nekoBT, so each page holds
matching releases instead of whatever was uploaded last. A `codec` or `type`
list containing a value the API does not know stays a local filter.

Releases are read newest-first, 100 at a time. A poll walks back only until it
reaches uploads from before the previous poll — normally just the first page —
while a show that has never been polled is read back to its first release.
Because the marker is upload time and not episode numbers, a reupload of an old
episode is still seen, and nothing is skipped just because that season was
already watched. The marker only moves for a poll that handed every episode to
the client, so a failed add is retried rather than forgotten.

### `[client]`

| key | meaning |
| --- | --- |
| `type` | client backend; currently `transmission` |
| `url` | RPC endpoint |
| `username`, `password` | optional HTTP auth |
| `download_dir` | optional download location passed to the client |

To support another client, implement `version()` and `add(magnet, tags)` in a
`TorrentClient` subclass and register it in `CLIENTS`; nothing else changes.

### Where credentials live

If `secret-tool` (libsecret) is installed, the first `run` or `verify` moves
every credential it finds into the Secret Service and leaves the stub behind:

```toml
apikey = "libsecret"

[client]
username = "libsecret"
password = "libsecret"
```

Entries are stored as `service nekopull username <name>`, where `<name>` is
`apikey`, `client-username` or `client-password`. From then on the values are
read back at start-up, so `config.toml` holds no secrets. Without libsecret the
values stay in the file and are used as is; `--dry-run` never rewrites anything.

Only commands that need the secrets read them: `run` (not a dry run),
`verify` and `daemon`. `list`, `annotate` and `--dry-run` work with a locked
keyring, because nekoBT's public endpoints need no key.

If the keyring is reset, nekopull names the missing entry — put a real value
back in the file and it will be stored again.

## Commands

| command | what it does |
| --- | --- |
| `nekopull run` | poll every show once, add new episodes |
| `nekopull daemon` | poll continuously and watch the config (used by the service) |
| `nekopull run --dry-run` | report only, add nothing |
| `nekopull run --show MEDIA_ID` | restrict to one show (repeatable) |
| `nekopull lookup TEXT` | find show ids |
| `nekopull list` | show configuration and overrides (`media_id<TAB>title<TAB>overrides`); `--episodes MEDIA_ID` feeds completion |
| `nekopull annotate` | write nekoBT's title beside each `media_id` (`--dry-run` to preview) |
| `nekopull forget MEDIA_ID [--episode S03E09]` | drop recorded state so the next poll offers an episode again |
| `nekopull verify` | check the API key, nekoBT and the client |
| `nekopull completion bash\|zsh` | print a shell completion script |

`forget` only touches nekopull's own state. The torrent stays in the client, so
a forgotten episode comes back as `torrent-duplicate` unless you remove it
there too; forgetting a whole show also clears its poll marker, so the next run
reads that show's catalogue from the start.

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

Subcommands and their options complete, `--config` completes file paths,
`completion` offers `bash`/`zsh`, and `forget`/`--show` offer the configured
media ids (read from the first column of `nekopull list`). In zsh each id is
shown as `s1381 -- DAN DA DAN` through `_describe`, using the title nekoBT
reports — the second field of `nekopull list`, filled from the state on every
poll. Config comments are never parsed by anything except `annotate`, which
owns them; a show that has not been polled yet shows only its id. `--episode` completes the episodes recorded for the show named earlier on
the line (`nekopull list --episodes`), in both forms `--episode S03E09` and
`--episode=S03E09`; `list --episodes` completes media ids and `--interval`
offers `30m`/`1h`/`6h`/`1d`. An explicit `--config PATH` before the
subcommand is honoured for the id and episode lookups, and the queries never
write to the state file — completion only reads it.

The scripts and the binary must come from the same build. Regenerate them after
upgrading (`nekopull completion bash|zsh` again): the option table and the
`list`/`list --episodes` output is versioned with it, and completion runs
whatever `nekopull` is on `PATH`.

Exit status: `0` success, `1` a show or the client failed, `2` configuration
problem.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Licence

MIT.
