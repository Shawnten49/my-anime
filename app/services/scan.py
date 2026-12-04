from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.config import LibraryConfig
from app.media.thumbnails import ThumbnailProvider, thumbnail_name
from app.repositories.site_repository import LibraryRepository
from app.services.resources import LibraryResources


VIDEO_EXTENSIONS = {
    ".mp4",
    ".webm",
    ".mkv",
    ".mov",
    ".m4v",
    ".rmvb",
    ".rm",
    ".wmv",
    ".avi",
    ".flv",
    ".mpeg",
    ".mpg",
    ".ts",
    ".m2ts",
}
IGNORED_DIRECTORY_NAMES = {".library", "logs"}
EPISODE_PATTERNS = (
    re.compile(r"第\s*0*(\d{1,4})\s*(?:话|話|集|回|期)", re.IGNORECASE),
    re.compile(r"(?i)\b(?:episode|ep)\s*0*(\d{1,4})\b"),
    re.compile(r"[#＃]\s*0*(\d{1,4})"),
    re.compile(r"(?<!\d)(\d{1,4})\s*(?:话|話|集|回|期)"),
    re.compile(r"^\s*0*(\d{1,4})\s*$"),
)


@dataclass(frozen=True)
class ScanResult:
    trigger: str
    started_at: str
    series_count: int
    episode_count: int
    added_series: int
    updated_series: int
    removed_series: int
    added_episodes: int
    updated_episodes: int
    removed_episodes: int
    thumbnails_created: int
    errors: Tuple[str, ...]
    elapsed_seconds: float

    @property
    def status(self) -> str:
        return "partial" if self.errors else "success"

    def to_dict(self) -> Dict[str, Any]:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        return {
            "status": self.status,
            "trigger": self.trigger,
            "started_at": self.started_at,
            "finished_at": now,
            "series": self.series_count,
            "episodes": self.episode_count,
            "added_series": self.added_series,
            "updated_series": self.updated_series,
            "removed_series": self.removed_series,
            "added_episodes": self.added_episodes,
            "updated_episodes": self.updated_episodes,
            "removed_episodes": self.removed_episodes,
            "thumbnails_created": self.thumbnails_created,
            "errors": list(self.errors),
            "elapsed_seconds": round(self.elapsed_seconds, 3),
        }


def stable_id(relative_path: str) -> str:
    return hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:16]


def natural_sort_text(value: str) -> str:
    parts = re.split(r"(\d+)", value.casefold())
    return "".join(
        f"{int(part):08d}" if part.isdigit() else part
        for part in parts
    )


def episode_number_from_name(value: str) -> Optional[int]:
    for pattern in EPISODE_PATTERNS:
        match = pattern.search(value)
        if match:
            return int(match.group(1))
    return None


def episode_display_title(path: Path, number: Optional[int]) -> str:
    stem = path.stem.strip()
    if number is not None and stem.isdigit():
        return f"第{number:02d}话"
    return stem or path.name


class LibraryScanner:
    def __init__(
        self,
        config: LibraryConfig,
        repository: LibraryRepository,
        inspect_media: bool = True,
        thumbnail_provider: Optional[ThumbnailProvider] = None,
        resources: Optional[LibraryResources] = None,
    ):
        self.config = config
        self.repository = repository
        self.inspect_media = inspect_media
        self.ffprobe = shutil.which(config.ffprobe_path)
        self.thumbnail_provider = thumbnail_provider
        self.resources = resources

    def scan(self, trigger: str = "startup") -> ScanResult:
        started = time.monotonic()
        started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self.config.media_root.mkdir(parents=True, exist_ok=True)
        self.repository.initialize()
        if getattr(self.repository, "catalog_mode", False):
            return self._scan_catalog(trigger, started, started_at)
        existing_series = {
            row["id"]: row for row in self.repository.list_series()
        }
        existing_episodes = {
            row["id"]: row for row in self.repository.all_episodes()
        }
        cached_metadata = self.repository.media_metadata_cache()
        groups = list(self._discover_groups())
        series_rows: List[Dict[str, Any]] = []
        episode_rows: List[Dict[str, Any]] = []
        errors: List[str] = []

        for group in groups:
            files = sorted(
                group["files"],
                key=lambda path: (
                    episode_number_from_name(path.stem) is None,
                    episode_number_from_name(path.stem) or 0,
                    natural_sort_text(path.name),
                ),
            )
            relative_series = group["relative_path"]
            series_id = stable_id(relative_series)
            metadata = self._read_metadata(group["folder"])
            title = str(metadata.get("title") or group["title"]).strip()
            description = str(metadata.get("description") or "").strip()
            try:
                sort_order = int(metadata.get("sort_order") or 0)
            except (TypeError, ValueError):
                sort_order = 0
            cover_source_path = self._cover_source_path(
                group["folder"],
                metadata.get("cover"),
            )

            group_episodes = []
            for video in files:
                relative_video = video.relative_to(self.config.media_root).as_posix()
                try:
                    stat = video.stat()
                except OSError as exc:
                    errors.append(f"{relative_video}: {exc}")
                    continue
                episode_id = stable_id(relative_video)
                number = episode_number_from_name(video.stem)
                cached = cached_metadata.get(episode_id)
                media_info: Dict[str, Any] = {}
                if (
                    cached
                    and cached["size_bytes"] == stat.st_size
                    and cached["mtime_ns"] == stat.st_mtime_ns
                ):
                    media_info = {
                        "duration_seconds": cached["duration_seconds"],
                        "width": cached["width"],
                        "height": cached["height"],
                        "codec_name": cached["codec_name"],
                    }
                elif self.inspect_media:
                    media_info = self._probe(video)
                episode = {
                    "id": episode_id,
                    "series_id": series_id,
                    "title": episode_display_title(video, number),
                    "episode_number": number,
                    "sort_key": natural_sort_text(video.name),
                    "file_path": str(video.resolve()),
                    "relative_path": relative_video,
                    "size_bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "duration_seconds": media_info.get("duration_seconds"),
                    "width": media_info.get("width"),
                    "height": media_info.get("height"),
                    "codec_name": media_info.get("codec_name", ""),
                }
                group_episodes.append(episode)

            if not group_episodes:
                continue
            first_episode = group_episodes[0]
            updated_at = datetime.fromtimestamp(
                max(file.stat().st_mtime for file in files)
            ).astimezone().isoformat(timespec="seconds")
            series_rows.append(
                {
                    "id": series_id,
                    "title": title,
                    "folder_path": str(group["folder"].resolve()),
                    "relative_path": relative_series,
                    "description": description,
                    "cover_name": thumbnail_name(series_id, first_episode["id"]),
                    "cover_source_path": cover_source_path,
                    "sort_order": sort_order,
                    "episode_count": len(group_episodes),
                    "updated_at": updated_at,
                }
            )
            episode_rows.extend(group_episodes)

        series_ids = {row["id"] for row in series_rows}
        episode_ids = {row["id"] for row in episode_rows}
        added_series = len(series_ids - set(existing_series))
        removed_series = len(set(existing_series) - series_ids)
        added_episodes = len(episode_ids - set(existing_episodes))
        removed_episodes = len(set(existing_episodes) - episode_ids)
        updated_series = sum(
            1
            for row in series_rows
            if row["id"] in existing_series
            and self._series_changed(existing_series[row["id"]], row)
        )
        updated_episodes = sum(
            1
            for row in episode_rows
            if row["id"] in existing_episodes
            and self._episode_changed(existing_episodes[row["id"]], row)
        )

        self.repository.apply_library_changes(series_rows, episode_rows)

        thumbnails_created = 0
        changed_series_ids = {
            row["id"]
            for row in series_rows
            if row["id"] not in existing_series
            or self._series_changed(existing_series[row["id"]], row)
        }
        if self.thumbnail_provider:
            first_episodes = {}
            for episode in episode_rows:
                first_episodes.setdefault(episode["series_id"], episode)
            for series in series_rows:
                if series["id"] not in changed_series_ids:
                    continue
                first_episode = first_episodes.get(series["id"])
                target = self.config.thumbnail_dir / series["cover_name"]
                existed = (
                    target.is_file()
                    and first_episode
                    and target.stat().st_mtime_ns >= first_episode["mtime_ns"]
                )
                try:
                    image = self.thumbnail_provider.ensure(series, first_episode)
                    if image and not existed:
                        thumbnails_created += 1
                except Exception as exc:
                    errors.append(f"缩略图 {series['title']}: {exc}")

        if self.resources:
            try:
                self.resources.cleanup_thumbnails(
                    (row["cover_name"] for row in series_rows),
                    self.config.thumbnail_dir,
                )
                self.resources.write_catalog(self.repository)
            except Exception as exc:
                errors.append(f"资源文件生成失败: {exc}")

        result = ScanResult(
            trigger=trigger,
            started_at=started_at,
            series_count=len(series_rows),
            episode_count=len(episode_rows),
            added_series=added_series,
            updated_series=updated_series,
            removed_series=removed_series,
            added_episodes=added_episodes,
            updated_episodes=updated_episodes,
            removed_episodes=removed_episodes,
            thumbnails_created=thumbnails_created,
            errors=tuple(errors),
            elapsed_seconds=time.monotonic() - started,
        )
        if self.resources:
            try:
                self.resources.write_scan_status(result.to_dict())
            except Exception:
                pass
        return result

    def _scan_catalog(
        self,
        trigger: str,
        started: float,
        started_at: str,
    ) -> ScanResult:
        errors: List[str] = []
        cached = self.repository.media_metadata_cache()
        metadata_rows: List[Dict[str, Any]] = []
        for episode in self.repository.all_episodes():
            source = Path(str(episode["file_path"]))
            try:
                stat = source.stat()
            except OSError as exc:
                errors.append(f"{episode['relative_path']}: {exc}")
                continue
            previous = cached.get(str(episode["id"]), {})
            if (
                int(previous.get("size_bytes") or 0) == stat.st_size
                and int(previous.get("mtime_ns") or 0) == stat.st_mtime_ns
            ):
                media_info = previous
            elif self.inspect_media:
                media_info = self._probe(source)
            else:
                media_info = {}
            metadata_rows.append(
                {
                    **episode,
                    "size_bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "duration_seconds": media_info.get("duration_seconds"),
                    "width": media_info.get("width"),
                    "height": media_info.get("height"),
                    "codec_name": media_info.get("codec_name", ""),
                }
            )
        self.repository.update_media_metadata(metadata_rows)

        series_rows = self.repository.list_series()
        episodes = self.repository.all_episodes()
        first_episodes: Dict[str, Dict[str, Any]] = {}
        for episode in episodes:
            first_episodes.setdefault(str(episode["series_id"]), episode)
        thumbnails_created = 0
        if self.thumbnail_provider:
            for series in series_rows:
                first_episode = first_episodes.get(series["id"])
                if not first_episode:
                    continue
                target = self.config.thumbnail_dir / series["cover_name"]
                existed = (
                    target.is_file()
                    and target.stat().st_mtime_ns >= first_episode["mtime_ns"]
                )
                try:
                    image = self.thumbnail_provider.ensure(series, first_episode)
                    if image and not existed:
                        thumbnails_created += 1
                except Exception as exc:
                    errors.append(f"缩略图 {series['title']}: {exc}")

        if self.resources:
            try:
                self.resources.cleanup_thumbnails(
                    (row["cover_name"] for row in series_rows),
                    self.config.thumbnail_dir,
                )
                self.resources.write_catalog(self.repository)
            except Exception as exc:
                errors.append(f"资源文件生成失败: {exc}")

        result = ScanResult(
            trigger=trigger,
            started_at=started_at,
            series_count=len(series_rows),
            episode_count=len(episodes),
            added_series=0,
            updated_series=0,
            removed_series=0,
            added_episodes=0,
            updated_episodes=len(metadata_rows),
            removed_episodes=0,
            thumbnails_created=thumbnails_created,
            errors=tuple(errors),
            elapsed_seconds=time.monotonic() - started,
        )
        if self.resources:
            try:
                self.resources.write_scan_status(result.to_dict())
            except Exception:
                pass
        return result

    @staticmethod
    def _series_changed(
        existing: Dict[str, Any],
        desired: Dict[str, Any],
    ) -> bool:
        fields = (
            "title",
            "folder_path",
            "relative_path",
            "description",
            "cover_name",
            "cover_source_path",
            "sort_order",
            "episode_count",
            "updated_at",
        )
        return any(existing.get(field) != desired.get(field) for field in fields)

    @staticmethod
    def _episode_changed(
        existing: Dict[str, Any],
        desired: Dict[str, Any],
    ) -> bool:
        fields = (
            "series_id",
            "title",
            "episode_number",
            "sort_key",
            "file_path",
            "relative_path",
            "size_bytes",
            "mtime_ns",
            "duration_seconds",
            "width",
            "height",
            "codec_name",
        )
        return any(existing.get(field) != desired.get(field) for field in fields)

    def _discover_groups(self) -> Iterable[Dict[str, Any]]:
        root = self.config.media_root
        for entry in sorted(root.iterdir(), key=lambda path: natural_sort_text(path.name)):
            if entry.name.startswith(".") or entry.name in IGNORED_DIRECTORY_NAMES:
                continue
            if entry.is_file() and entry.suffix.lower() in VIDEO_EXTENSIONS:
                relative = entry.relative_to(root).as_posix()
                yield {
                    "folder": root,
                    "relative_path": relative,
                    "title": entry.stem,
                    "files": [entry],
                }
            elif entry.is_dir():
                files = self._video_files(entry)
                if files:
                    yield {
                        "folder": entry,
                        "relative_path": entry.relative_to(root).as_posix(),
                        "title": entry.name,
                        "files": files,
                    }

    def _video_files(self, folder: Path) -> List[Path]:
        files = []
        for root, directory_names, file_names in os.walk(folder):
            directory_names[:] = sorted(
                [
                    name
                    for name in directory_names
                    if not name.startswith(".") and name not in IGNORED_DIRECTORY_NAMES
                ],
                key=natural_sort_text,
            )
            for file_name in sorted(file_names, key=natural_sort_text):
                path = Path(root) / file_name
                if path.suffix.lower() in VIDEO_EXTENSIONS:
                    files.append(path)
        return files

    def _read_metadata(self, folder: Path) -> Dict[str, Any]:
        metadata_path = folder / "metadata.json"
        if not metadata_path.is_file():
            return {}
        try:
            value = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _cover_source_path(self, folder: Path, value: Any) -> str:
        if not value:
            return ""
        candidate = (folder / str(value)).resolve()
        try:
            candidate.relative_to(folder.resolve())
        except ValueError:
            return ""
        return str(candidate) if candidate.is_file() else ""

    def _probe(self, path: Path) -> Dict[str, Any]:
        if not self.ffprobe:
            return {}
        command = [
            self.ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,codec_name",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            payload = json.loads(result.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return {}
        streams = payload.get("streams") or []
        stream = streams[0] if streams else {}
        duration_value = (payload.get("format") or {}).get("duration")
        try:
            duration = float(duration_value) if duration_value else None
        except (TypeError, ValueError):
            duration = None
        return {
            "duration_seconds": duration,
            "width": stream.get("width"),
            "height": stream.get("height"),
            "codec_name": str(stream.get("codec_name") or ""),
        }
