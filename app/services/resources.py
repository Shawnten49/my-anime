from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from app.repositories.site_repository import LibraryRepository


class LibraryResources:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.catalog_path = data_dir / "catalog.json"
        self.scan_status_path = data_dir / "scan-status.json"

    def write_catalog(self, repository: LibraryRepository) -> Path:
        series_list = repository.list_series()
        catalog_series = []
        for series in series_list:
            episodes = [
                {
                    "id": episode["id"],
                    "video_id": episode.get("video_id", ""),
                    "catalog_key": episode.get("catalog_key"),
                    "download_mode": episode.get("download_mode", "playlist"),
                    "title": episode["title"],
                    "number": episode["episode_number"],
                    "duration_seconds": episode["duration_seconds"],
                    "width": episode["width"],
                    "height": episode["height"],
                    "codec_name": episode["codec_name"],
                    "size_bytes": episode["size_bytes"],
                    "relative_path": episode["relative_path"],
                    "media_url": (
                        f"/media/{series['id']}/{episode['video_id']}"
                        if episode.get("video_id")
                        else f"/media/{episode['id']}"
                    ),
                }
                for episode in repository.list_episodes(series["id"])
            ]
            catalog_series.append(
                {
                    "id": series["id"],
                    "title": series["title"],
                    "description": series["description"],
                    "episode_count": series["episode_count"],
                    "kind": series.get("kind", "playlist"),
                    "detail_path": series.get(
                        "detail_path",
                        f"/series/{series['id']}",
                    ),
                    "updated_at": series["updated_at"],
                    "cover_url": f"/thumbnails/{series['id']}.jpg",
                    "episodes": episodes,
                }
            )
        payload = {
            "version": 2,
            "source": "anime_series + anime_episode",
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "counts": {
                "series": len(catalog_series),
                "episodes": sum(len(item["episodes"]) for item in catalog_series),
            },
            "series": catalog_series,
        }
        self._write_json_atomic(self.catalog_path, payload)
        return self.catalog_path

    def write_scan_status(self, status: Dict[str, Any]) -> Path:
        self._write_json_atomic(self.scan_status_path, status)
        return self.scan_status_path

    def read_scan_status(self) -> Optional[Dict[str, Any]]:
        if not self.scan_status_path.is_file():
            return None
        try:
            payload = json.loads(
                self.scan_status_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def cleanup_thumbnails(
        self,
        valid_names: Iterable[str],
        thumbnail_dir: Path,
    ) -> int:
        if not thumbnail_dir.is_dir():
            return 0
        allowed = {name for name in valid_names if name}
        removed = 0
        for path in thumbnail_dir.glob("*.jpg"):
            if path.name not in allowed:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    continue
        return removed

    @staticmethod
    def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=path.name + ".",
            suffix=".tmp",
            dir=str(path.parent),
            text=True,
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
