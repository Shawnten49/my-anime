from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from shared.paths import (
    DEFAULT_CATALOG_PATH,
    DEFAULT_LEGACY_STATE_FILE,
    DEFAULT_MEDIA_ROOT,
    DEFAULT_SITE_DATA_DIR,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


@dataclass(frozen=True)
class LibraryConfig:
    media_root: Path
    data_dir: Path
    catalog_file: Path
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"

    @classmethod
    def from_root(
        cls,
        root: Path | None = None,
        data_dir: Path | None = None,
        catalog_file: Path | None = None,
    ) -> "LibraryConfig":
        resolved_root = (root or DEFAULT_MEDIA_ROOT).expanduser().resolve()
        if data_dir:
            resolved_data = data_dir.expanduser().resolve()
        elif resolved_root == DEFAULT_MEDIA_ROOT.resolve():
            resolved_data = DEFAULT_SITE_DATA_DIR
        else:
            resolved_data = resolved_root / ".library"

        if catalog_file:
            resolved_catalog = catalog_file.expanduser().resolve()
        elif (
            resolved_root == DEFAULT_MEDIA_ROOT.resolve()
            and DEFAULT_CATALOG_PATH.is_file()
        ):
            resolved_catalog = DEFAULT_CATALOG_PATH
        else:
            resolved_catalog = resolved_root / ".catalog" / "downloads.sqlite3"
        return cls(
            media_root=resolved_root,
            data_dir=resolved_data,
            catalog_file=resolved_catalog,
        )

    @property
    def database_path(self) -> Path:
        return self.data_dir / "library.db"

    @property
    def catalog_path(self) -> Path:
        return self.catalog_file

    @property
    def thumbnail_dir(self) -> Path:
        return self.data_dir / "cache" / "thumbnails"

    @property
    def legacy_state_path(self) -> Path:
        if self.media_root == DEFAULT_MEDIA_ROOT.resolve():
            return DEFAULT_LEGACY_STATE_FILE
        return self.media_root / ".series-downloader-state.json"
