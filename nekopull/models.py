"""Core data models and exception types."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .constants import DEFAULT_CLIENT_TYPE, DEFAULT_CLIENT_URL, STATE_PATH


class NekobtError(RuntimeError):
    """Raised when nekoBT cannot be queried."""


class ConfigError(RuntimeError):
    """Raised when config.toml is unusable."""


class ClientError(RuntimeError):
    """Raised when the torrent client cannot be reached or refuses a request."""


@dataclass(slots=True)
class Release:
    """A single release from a feed."""

    title: str
    magnet: str
    infohash: str
    size: int = 0
    level: int | None = None
    resolution: str | None = None
    codec: str | None = None
    video_type: str | None = None
    group: str | None = None
    groups: tuple[str, ...] = ()
    season: int = 0
    episode: int = 0
    absolute: int | None = None
    batch: bool = False
    aired: bool = True
    uploaded_at: int = 0
    audio_lang: frozenset[str] = frozenset()
    sub_lang: frozenset[str] = frozenset()
    fsub_lang: frozenset[str] = frozenset()
    hardsub: bool = False
    mtl: bool = False
    otl: bool = False
    episode_source: str = ""
    url: str = ""
    covered_episodes: tuple[tuple[int, int], ...] = ()

    @property
    def episode_key(self) -> tuple[int, int]:
        return (self.season, self.episode)


@dataclass(slots=True)
class Defaults:
    levels: list[int] = field(default_factory=list)
    codecs: list[str] = field(default_factory=list)
    video_types: list[str] = field(default_factory=list)
    resolutions: list[str] = field(default_factory=lambda: ["1080p"])
    allow_batch: bool = False
    private_magnet: bool = True
    subdir: bool | str = False
    groups: list[str] = field(default_factory=list)
    audio: list[str] = field(default_factory=list)
    subs: list[str] = field(default_factory=list)
    hardsub: bool | None = None
    mtl: bool | None = None
    otl: bool | None = None

    def merged(self, overrides: dict) -> Defaults:
        data = {
            "levels": list(self.levels),
            "codecs": list(self.codecs),
            "video_types": list(self.video_types),
            "resolutions": list(self.resolutions),
            "allow_batch": self.allow_batch,
            "private_magnet": self.private_magnet,
            "subdir": self.subdir,
            "groups": list(self.groups),
            "audio": list(self.audio),
            "subs": list(self.subs),
            "hardsub": self.hardsub,
            "mtl": self.mtl,
            "otl": self.otl,
        }
        for key, value in overrides.items():
            if value is not None:
                data[key] = value
        return Defaults(**data)


@dataclass(slots=True)
class Show:
    media_id: str
    title: str | None = None
    levels: list[int] | None = None
    codecs: list[str] | None = None
    video_types: list[str] | None = None
    resolutions: list[str] | None = None
    groups: list[str] | None = None
    allow_batch: bool | None = None
    private_magnet: bool | None = None
    subdir: bool | str | None = None
    audio: list[str] | None = None
    subs: list[str] | None = None
    hardsub: bool | None = None
    mtl: bool | None = None
    otl: bool | None = None
    begin: tuple[int, int] | int | None = None

    def overrides(self) -> dict:
        return {
            "levels": None if self.levels is None else list(self.levels),
            "codecs": None if self.codecs is None else list(self.codecs),
            "video_types": None if self.video_types is None else list(self.video_types),
            "resolutions": None if self.resolutions is None else list(self.resolutions),
            "allow_batch": self.allow_batch,
            "private_magnet": self.private_magnet,
            "subdir": self.subdir,
            "groups": None if self.groups is None else list(self.groups),
            "audio": None if self.audio is None else list(self.audio),
            "subs": None if self.subs is None else list(self.subs),
            "hardsub": self.hardsub,
            "mtl": self.mtl,
            "otl": self.otl,
        }


@dataclass(slots=True)
class ClientConfig:
    """Connection settings handed to a torrent client backend."""

    type: str = DEFAULT_CLIENT_TYPE
    url: str = DEFAULT_CLIENT_URL
    username: str = ""
    password: str = ""
    download_dir: str | None = None


@dataclass(slots=True)
class Config:
    apikey: str
    apikey_source: str
    defaults: Defaults
    shows: list[Show]
    client: ClientConfig = field(default_factory=ClientConfig)
    state_path: Path = STATE_PATH
    interval: str = "1d"
