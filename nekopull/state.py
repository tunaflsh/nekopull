"""SQLite state persistence for grabbed releases, covered episodes, and poll markers."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import parsing
from .config import ConfigError
from .parsing import Release

LOG = logging.getLogger("nekopull")

_FORGET_SEASON_ONLY = re.compile(r"^S(\d+)$", re.IGNORECASE)
_FORGET_RANGE = re.compile(r"^S(\d+)E(\d+)(?:-(?:S(\d+))?E?(\d+))?$", re.IGNORECASE)
_FORGET_CONT = re.compile(r"^E(\d+)(?:-E?(\d+))?$", re.IGNORECASE)


def _parse_forget_spec(spec: str) -> tuple[str, tuple[int, int] | None]:
    text = str(spec).strip()
    bad = ConfigError(
        f"episode/pack spec must look like S03E09, S04E01-E16, or S04 (got {spec!r})"
    )
    if not text:
        raise bad
    season_only = _FORGET_SEASON_ONLY.fullmatch(text)
    if season_only:
        return f"S{int(season_only.group(1)):02d}", None

    last_season: int | None = None
    pairs: list[tuple[int, int]] = []
    for raw_part in text.split(","):
        part = raw_part.strip()
        if not part:
            raise bad
        m_range = _FORGET_RANGE.fullmatch(part)
        if m_range:
            season = int(m_range.group(1))
            start = int(m_range.group(2))
            if start <= 0:
                raise bad
            if m_range.group(4) is not None:
                if m_range.group(3) is not None and int(m_range.group(3)) != season:
                    raise bad
                end = int(m_range.group(4))
                if end < start:
                    raise bad
                pairs.extend((season, ep) for ep in range(start, end + 1))
            else:
                pairs.append((season, start))
            last_season = season
            continue
        m_cont = _FORGET_CONT.fullmatch(part)
        if m_cont and last_season is not None:
            start = int(m_cont.group(1))
            end = int(m_cont.group(2)) if m_cont.group(2) is not None else start
            if start <= 0 or end < start:
                raise bad
            pairs.extend((last_season, ep) for ep in range(start, end + 1))
            continue
        raise bad

    canonical = parsing._format_episode_span(pairs, 0)
    unique = set(pairs)
    single_pair = next(iter(unique)) if len(unique) == 1 else None
    return canonical, single_pair


def _normalize_state_spec(spec: str | tuple[int, int]) -> str:
    if isinstance(spec, tuple):
        season, episode = spec
        return f"S{season:02d}" if episode == 0 else f"S{season:02d}E{episode:02d}"
    return _parse_forget_spec(spec)[0]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS grabbed (
    infohash  TEXT PRIMARY KEY,
    media_id  TEXT NOT NULL,
    season    INTEGER NOT NULL,
    episode   INTEGER NOT NULL,
    title     TEXT NOT NULL,
    level     INTEGER,
    url       TEXT NOT NULL DEFAULT '',
    grabbed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS grabbed_episode ON grabbed (media_id, season, episode);
CREATE TABLE IF NOT EXISTS grabbed_episodes (
    media_id  TEXT NOT NULL,
    season    INTEGER NOT NULL,
    episode   INTEGER NOT NULL,
    infohash  TEXT NOT NULL,
    PRIMARY KEY (media_id, season, episode, infohash)
);
CREATE INDEX IF NOT EXISTS grabbed_episodes_lookup
    ON grabbed_episodes (media_id, season, episode);
CREATE TABLE IF NOT EXISTS polls (
    media_id  TEXT PRIMARY KEY,
    polled_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
    media_id   TEXT PRIMARY KEY,
    title      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _sqlite_readonly_uri(path: Path) -> str:
    resolved = path.resolve()
    raw = str(resolved)
    if raw.startswith("\\\\?\\UNC\\"):
        resolved = Path("\\\\" + raw[8:])
    elif raw.startswith("\\\\?\\"):
        resolved = Path(raw[4:])
    uri = resolved.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri[len("file://") :]
    return f"{uri}?mode=ro"


class State:
    """Remembers which releases and episodes were already handed off."""

    def __init__(self, path: Path | str, *, readonly: bool = False):
        path = Path(path)
        if readonly:
            self._connection = sqlite3.connect(_sqlite_readonly_uri(path), uri=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        creating = not path.exists()
        self._connection = sqlite3.connect(path)
        try:
            self._connection.executescript(_SCHEMA)
            if not self._has_url_column():
                self._connection.execute(
                    "ALTER TABLE grabbed ADD COLUMN url TEXT NOT NULL DEFAULT ''"
                )
            self._connection.execute(
                "INSERT OR IGNORE INTO grabbed_episodes (media_id, season, episode, infohash)"
                " SELECT media_id, season, episode, infohash FROM grabbed WHERE episode > 0"
            )
            self._connection.commit()
        except Exception:
            self._connection.close()
            raise
        if creating:
            LOG.info("creating state database at %s", path)

    def _has_url_column(self) -> bool:
        cols = {
            row[1]
            for row in self._connection.execute("PRAGMA table_info(grabbed)").fetchall()
        }
        return "url" in cols

    def _has_grabbed_episodes_table(self) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'grabbed_episodes'"
        ).fetchone()
        return row is not None

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> State:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def has_release(self, infohash: str) -> bool:
        if not infohash:
            return False
        row = self._connection.execute(
            "SELECT 1 FROM grabbed WHERE infohash = ?", (infohash,)
        ).fetchone()
        return row is not None

    def newest_episode(self, media_id: str) -> tuple[int, int] | None:
        row = self._connection.execute(
            "SELECT season, episode FROM grabbed WHERE media_id = ?"
            " ORDER BY season DESC, episode DESC LIMIT 1",
            (media_id,),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def last_poll(self, media_id: str) -> int | None:
        row = self._connection.execute(
            "SELECT polled_at FROM polls WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row[0] if row else None

    def mark_polled(self, media_id: str, when: int) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO polls (media_id, polled_at) VALUES (?, ?)",
            (media_id, when),
        )
        self._connection.commit()

    def forget(self, media_id: str, episode: str | tuple[int, int] | None = None) -> int:
        """Drop recorded releases for a show, or for one exact episode/pack spec."""
        has_ep_table = self._has_grabbed_episodes_table()
        if episode is None:
            cursor = self._connection.execute(
                "DELETE FROM grabbed WHERE media_id = ?", (media_id,)
            )
            if has_ep_table:
                self._connection.execute(
                    "DELETE FROM grabbed_episodes WHERE media_id = ?", (media_id,)
                )
            self._connection.commit()
            return cursor.rowcount
        target = _normalize_state_spec(episode)
        hashes = [
            infohash
            for infohash, spec, *_ in self._grabbed_specs(media_id)
            if spec == target
        ]
        if not hashes:
            return 0
        placeholders = ",".join("?" for _ in hashes)
        cursor = self._connection.execute(
            f"DELETE FROM grabbed WHERE media_id = ? AND infohash IN ({placeholders})",
            (media_id, *hashes),
        )
        if has_ep_table:
            self._connection.execute(
                f"DELETE FROM grabbed_episodes WHERE media_id = ? AND infohash IN ({placeholders})",
                (media_id, *hashes),
            )
        self._connection.commit()
        return cursor.rowcount

    def reset_poll(self, media_id: str) -> None:
        """Forget when the show was last polled, so the next poll reads it all."""
        self._connection.execute("DELETE FROM polls WHERE media_id = ?", (media_id,))
        self._connection.commit()

    def record_media(self, media_id: str, title: str) -> None:
        """Remember the title nekoBT uses for a show."""
        self._connection.execute(
            "INSERT OR REPLACE INTO media (media_id, title, updated_at) VALUES (?, ?, ?)",
            (media_id, title, datetime.now(timezone.utc).isoformat(timespec="seconds")),
        )
        self._connection.commit()

    def media_titles(self) -> dict[str, str]:
        rows = self._connection.execute("SELECT media_id, title FROM media").fetchall()
        return {row[0]: row[1] for row in rows}

    def count(self, media_id: str, episode: str | tuple[int, int] | None = None) -> int:
        if episode is None:
            row = self._connection.execute(
                "SELECT COUNT(*) FROM grabbed WHERE media_id = ?", (media_id,)
            ).fetchone()
            return row[0] if row else 0
        target = _normalize_state_spec(episode)
        return sum(1 for _ih, spec, *_ in self._grabbed_specs(media_id) if spec == target)

    def episodes(self, media_id: str) -> list[tuple[int, int]]:
        """Recorded episodes of a show, oldest first, packs excluded."""
        rows = self._connection.execute(
            "SELECT DISTINCT season, episode FROM grabbed"
            " WHERE media_id = ? AND episode > 0 ORDER BY season, episode",
            (media_id,),
        ).fetchall()
        return [(row[0], row[1]) for row in rows]

    def _grabbed_specs(
        self, media_id: str
    ) -> list[tuple[str, str, int, int, str, str]]:
        """Grabbed rows with canonical specs: (infohash, spec, season, episode, title, url)."""
        has_url = self._has_url_column()
        has_ep_table = self._has_grabbed_episodes_table()
        select_url = "url" if has_url else "''"
        rows = self._connection.execute(
            f"SELECT infohash, season, episode, title, {select_url} FROM grabbed WHERE media_id = ?",
            (media_id,),
        ).fetchall()
        covered_by_hash: dict[str, list[tuple[int, int]]] = {}
        if has_ep_table:
            for infohash, season, episode in self._connection.execute(
                "SELECT infohash, season, episode FROM grabbed_episodes"
                " WHERE media_id = ? ORDER BY season, episode",
                (media_id,),
            ).fetchall():
                covered_by_hash.setdefault(infohash, []).append((season, episode))
        items: list[tuple[tuple[int, int, int, str, str], tuple[str, str, int, int, str, str]]] = []
        for infohash, season, episode, title, url in rows:
            if episode > 0:
                spec = f"S{season:02d}E{episode:02d}"
                sort_key = (season, episode, 0, title, infohash)
            else:
                pairs = covered_by_hash.get(infohash, [])
                spec = parsing._format_episode_span(pairs, season)
                first_s, first_e = pairs[0] if pairs else (season, 0)
                sort_key = (first_s, first_e, -1, title, infohash)
            items.append((sort_key, (infohash, spec, season, episode, title, url or "")))
        items.sort(key=lambda entry: entry[0])
        return [entry[1] for entry in items]

    def episode_details(self, media_id: str) -> list[tuple[str, int, int, str, str]]:
        """Recorded episodes and packs of a show: (label, season, episode, title, url)."""
        return [
            (spec, season, episode, title, url)
            for _ih, spec, season, episode, title, url in self._grabbed_specs(media_id)
        ]

    def covering_packs(self, media_id: str, season: int, episode: int) -> list[str]:
        """Canonical specs of grabbed packs whose coverage includes (season, episode)."""
        if episode <= 0 or not self._has_grabbed_episodes_table():
            return []
        pack_hashes = {
            row[0]
            for row in self._connection.execute(
                "SELECT ge.infohash FROM grabbed_episodes ge"
                " JOIN grabbed g ON g.infohash = ge.infohash"
                " WHERE ge.media_id = ? AND ge.season = ? AND ge.episode = ? AND g.episode = 0",
                (media_id, season, episode),
            ).fetchall()
        }
        if not pack_hashes:
            return []
        return [
            spec
            for infohash, spec, *_ in self._grabbed_specs(media_id)
            if infohash in pack_hashes
        ]

    def covered_intervals(self, media_id: str) -> list[tuple[int, int, int]]:
        """Canonical merged (season, start_ep, end_ep) intervals across grabbed releases."""
        pairs = set(
            self._connection.execute(
                "SELECT season, episode FROM grabbed WHERE media_id = ? AND episode > 0",
                (media_id,),
            ).fetchall()
        )
        if self._has_grabbed_episodes_table():
            pairs.update(
                self._connection.execute(
                    "SELECT season, episode FROM grabbed_episodes"
                    " WHERE media_id = ? AND episode > 0",
                    (media_id,),
                ).fetchall()
            )
        return parsing._merge_intervals(pairs)

    def has_episode(self, media_id: str, season: int, episode: int) -> bool:
        row = self._connection.execute(
            "SELECT 1 FROM grabbed WHERE media_id = ? AND season = ? AND episode = ?",
            (media_id, season, episode),
        ).fetchone()
        if row is not None:
            return True
        if episode > 0 and self._has_grabbed_episodes_table():
            row = self._connection.execute(
                "SELECT 1 FROM grabbed_episodes WHERE media_id = ? AND season = ? AND episode = ?",
                (media_id, season, episode),
            ).fetchone()
            return row is not None
        return False

    def backfill_url(self, infohash: str, url: str) -> bool:
        """Fill in an empty torrent URL when matching an already-grabbed infohash."""
        if not infohash or not url:
            return False
        cursor = self._connection.execute(
            "UPDATE grabbed SET url = ? WHERE infohash = ? AND url = ''",
            (url, infohash),
        )
        if cursor.rowcount:
            self._connection.commit()
            return True
        return False

    def record(self, media_id: str, release: Release) -> None:
        self._connection.execute(
            "INSERT OR REPLACE INTO grabbed"
            " (infohash, media_id, season, episode, title, level, url, grabbed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                release.infohash,
                media_id,
                release.season,
                release.episode,
                release.title,
                release.level,
                release.url,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        self._connection.execute(
            "DELETE FROM grabbed_episodes WHERE infohash = ?", (release.infohash,)
        )
        pairs = (
            release.covered_episodes
            if release.covered_episodes
            else (((release.season, release.episode),) if release.episode > 0 else ())
        )
        if pairs:
            self._connection.executemany(
                "INSERT OR IGNORE INTO grabbed_episodes (media_id, season, episode, infohash)"
                " VALUES (?, ?, ?, ?)",
                [(media_id, season, episode, release.infohash) for season, episode in pairs],
            )
        self._connection.commit()
