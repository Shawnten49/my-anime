from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from PIL import Image, ImageFilter, ImageStat


def thumbnail_name(series_id: str, episode_id: str) -> str:
    return f"{series_id}-{episode_id}-v2.jpg"


class ThumbnailProvider:
    def __init__(
        self,
        cache_dir: Path,
        custom_dir: Optional[Path] = None,
        ffmpeg_path: str = "ffmpeg",
    ):
        self.cache_dir = cache_dir
        self.custom_dir = custom_dir or cache_dir.parent / "custom-covers"
        self.ffmpeg = shutil.which(ffmpeg_path)
        self._lock = threading.Lock()

    def extract_at(
        self,
        source: Path,
        timestamp: float,
        series_id: str,
        revision: int,
    ) -> Path:
        if not self.ffmpeg:
            raise RuntimeError("FFmpeg 不可用，无法生成自定义封面")
        self.custom_dir.mkdir(parents=True, exist_ok=True)
        safe_series_id = "".join(
            character
            for character in series_id
            if character.isalnum() or character in {"-", "_"}
        )
        target = self.custom_dir / f"{safe_series_id}-{revision}.jpg"
        temporary = target.with_name(f".{target.stem}.tmp.jpg")
        command = [
            self.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, timestamp):.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-vf",
            (
                "scale=1280:720:force_original_aspect_ratio=increase,"
                "crop=1280:720"
            ),
            "-q:v",
            "2",
            "-y",
            str(temporary),
        ]
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode != 0 or not temporary.is_file():
                raise RuntimeError(
                    result.stderr.strip() or "FFmpeg 未能截取封面"
                )
            with Image.open(temporary) as image:
                image.verify()
            os.replace(temporary, target)
            return target
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"生成封面失败: {exc}") from exc
        finally:
            if temporary.exists():
                temporary.unlink()

    def ensure(
        self,
        series: Dict[str, Any],
        first_episode: Optional[Dict[str, Any]],
    ) -> Optional[Path]:
        source_cover = series.get("cover_source_path")
        if source_cover:
            source_path = Path(source_cover)
            if source_path.is_file():
                return source_path

        cover_name = series.get("cover_name")
        if not cover_name or not first_episode:
            return None
        target = self.cache_dir / cover_name
        source = Path(first_episode["file_path"])
        if not source.is_file():
            return None
        if (
            target.is_file()
            and target.stat().st_mtime_ns >= first_episode["mtime_ns"]
        ):
            return target
        if not self.ffmpeg:
            return None

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        duration = float(first_episode.get("duration_seconds") or 20.0)
        temporary = target.with_suffix(".tmp.jpg")
        with self._lock:
            if target.is_file() and target.stat().st_mtime_ns >= first_episode["mtime_ns"]:
                return target
            candidates = []
            for fraction in (0.12, 0.2, 0.4, 0.6):
                seek_value = min(max(duration * fraction, 1.0), max(duration - 1, 1))
                candidate = target.with_name(
                    f".{target.stem}-candidate-{len(candidates)}.jpg"
                )
                if self._extract_frame(source, seek_value, candidate):
                    candidates.append(candidate)
            if candidates:
                best = max(candidates, key=self._score_frame)
                os.replace(best, target)
                for candidate in candidates:
                    if candidate.exists():
                        candidate.unlink()
                return target
            if self._extract_frame(source, 0.0, temporary):
                os.replace(temporary, target)
                return target
            if temporary.exists():
                temporary.unlink()
        return None

    def _extract_frame(self, source: Path, seek: float, target: Path) -> bool:
        command = [
            self.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{seek:.2f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-vf",
            "scale=640:-2",
            "-q:v",
            "3",
            "-y",
            str(target),
        ]
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and target.is_file()

    @staticmethod
    def _score_frame(path: Path) -> float:
        try:
            with Image.open(path) as image:
                rgb = image.convert("RGB")
                gray = rgb.convert("L")
                gray_stats = ImageStat.Stat(gray)
                edge_stats = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES))
                color_stats = ImageStat.Stat(rgb)
        except (OSError, ValueError):
            return -1000
        brightness = gray_stats.mean[0]
        contrast = gray_stats.stddev[0]
        edge = edge_stats.stddev[0]
        color = sum(color_stats.stddev)
        if brightness < 12 or edge < 5:
            return -500
        return (
            brightness * 0.25
            + contrast * 0.75
            + edge * 1.2
            + color * 0.15
            - abs(brightness - 120) * 0.35
        )
