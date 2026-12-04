from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class MediaCandidate:
    url: str
    mime: str = ""
    source: str = "network"
    score: int = 0

    def identity(self) -> str:
        return self.url

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PlaylistItem:
    url: str
    label: str


@dataclass
class PageSnapshot:
    page_url: str
    title: str
    share_title: str = ""
    tags: List[str] = field(default_factory=list)
    candidates: List[MediaCandidate] = field(default_factory=list)
    site_name: str = ""
    proxy_hint: str = ""
    blocked_reason: str = ""
    playlist_name: str = ""
    playlist_title: str = ""
    playlist_index: Optional[int] = None
    playlist_count: int = 0
    playlist_declared_count: int = 0
    playlist_items: List[PlaylistItem] = field(default_factory=list)


@dataclass
class AdjacentLink:
    url: str
    label: str
    clicked: bool = False


@dataclass
class CatalogEpisode:
    catalog_key: Optional[int]
    id: int
    series_id: int
    series_database_id: int
    previous_id: int
    next_id: int
    download_dir: str
    title: str
    file_size_bytes: int = 0
    episode_index: int = 1
    sort_order: int = 1
    url: str = ""
    status: str = "pending"
    output_file: str = ""
    media_url: str = ""
    engine: str = ""
    attempts: int = 0
    last_error: str = ""
    download_mode: str = "playlist"
    active: bool = True
    created_at: str = ""
    updated_at: str = ""

    def existing_file(self) -> Optional[Path]:
        if not self.output_file:
            return None
        path = Path(self.output_file)
        if path.is_file() and path.stat().st_size > 0:
            return path
        return None

    def output_base(self) -> Path:
        label = (
            f"{self.id}-{self.title}"
            if self.download_mode == "single"
            else f"{max(1, self.episode_index):02d}-{self.title}"
        )
        return Path(self.download_dir) / label


@dataclass
class CatalogSyncReport:
    added: int = 0
    updated: int = 0
    deactivated: int = 0
    legacy_imported: int = 0


@dataclass
class SeriesDownloadPlan:
    series_id: int
    series_name: str
    download_dir: Path
    episodes: List[CatalogEpisode] = field(default_factory=list)
    sync_report: CatalogSyncReport = field(default_factory=CatalogSyncReport)


@dataclass
class EpisodeRecord:
    page_url: str
    title: str = ""
    media_url: str = ""
    status: str = "pending"
    attempts: int = 0
    output_file: str = ""
    engine: str = ""
    error: str = ""
    updated_at: str = ""

    def touch(self) -> None:
        self.updated_at = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Dict[str, Any]) -> "EpisodeRecord":
        allowed = {field_name for field_name in cls.__dataclass_fields__}
        return cls(**{key: val for key, val in value.items() if key in allowed})

    def existing_file(self) -> Optional[Path]:
        if not self.output_file:
            return None
        path = Path(self.output_file)
        if path.is_file() and path.stat().st_size > 0:
            return path
        return None
