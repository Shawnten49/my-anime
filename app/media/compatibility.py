from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from app.repositories.site_repository import LibraryRepository


BROWSER_CONTAINERS = {".mp4", ".m4v", ".webm", ".mov"}
BROWSER_VIDEO_CODECS = {"h264", "vp8", "vp9", "av1"}


def is_browser_playable(episode: Dict[str, Any]) -> bool:
    extension = Path(episode["file_path"]).suffix.lower()
    codec = str(episode.get("codec_name") or "").lower()
    return extension in BROWSER_CONTAINERS and (
        not codec or codec in BROWSER_VIDEO_CODECS
    )


class MediaCompatibilityService:
    def __init__(
        self,
        cache_dir: Path,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        enabled: bool = True,
        repository: Optional[LibraryRepository] = None,
        media_root: Optional[Path] = None,
        replace_originals: bool = False,
        on_replaced: Optional[Callable[[], None]] = None,
    ):
        self.cache_dir = cache_dir
        self.ffmpeg = shutil.which(ffmpeg_path)
        self.ffprobe = shutil.which(ffprobe_path)
        self.enabled = enabled
        self.repository = repository
        self.media_root = media_root
        self.replace_originals = replace_originals
        self.on_replaced = on_replaced
        self._states: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._queued_ids = set()
        self._active_ids = set()
        self._episode_aliases: Dict[str, str] = {}

    def target_for(self, episode_id: str) -> Path:
        return self.cache_dir / f"{episode_id}.mp4"

    def resolve_episode_id(self, episode_id: str) -> str:
        with self._lock:
            return self._episode_aliases.get(episode_id, episode_id)

    def status(self, episode: Dict[str, Any]) -> Dict[str, Any]:
        episode_id = str(episode["id"])
        if is_browser_playable(episode):
            return {
                "state": "native",
                "progress": 100,
                "error": "",
                "source": f"/media/{episode_id}",
            }
        target = self.target_for(episode_id)
        if target.is_file() and target.stat().st_size > 0:
            return {
                "state": "ready",
                "progress": 100,
                "error": "",
                "source": f"/media/{episode_id}",
            }
        with self._lock:
            current = dict(self._states.get(episode_id) or {})
        if current:
            current.setdefault("source", f"/media/{episode_id}")
            return current
        return {
            "state": "pending",
            "progress": 0,
            "error": "",
            "source": f"/media/{episode_id}",
        }

    def schedule(self, episode: Dict[str, Any]) -> Dict[str, Any]:
        current = self.status(episode)
        if current["state"] in {"native", "ready", "queued", "processing"}:
            return current
        if not self.enabled or not self.ffmpeg:
            return {
                "state": "failed",
                "progress": 0,
                "error": "FFmpeg 不可用，无法生成兼容视频",
                "source": f"/media/{episode['id']}",
            }
        with self._lock:
            current = self._states.get(episode["id"])
            if current and current.get("state") in {"queued", "processing"}:
                return dict(current)
            self._states[episode["id"]] = {
                "state": "queued",
                "progress": 0,
                "error": "",
                "source": f"/media/{episode['id']}",
            }
            self._queued_ids.add(episode["id"])
            self._ensure_worker()
            self._queue.put(dict(episode))
        return dict(self._states[episode["id"]])

    def enqueue_all(self, episodes: list[Dict[str, Any]]) -> int:
        queued = 0
        for episode in episodes:
            state = self.schedule(episode)
            if state["state"] == "queued":
                queued += 1
        return queued

    def replace_ready_cached(self, episodes: list[Dict[str, Any]]) -> int:
        if not self.replace_originals or not self.repository or not self.media_root:
            return 0
        replaced = 0
        for episode in episodes:
            if is_browser_playable(episode):
                continue
            target = self.target_for(str(episode["id"]))
            if not target.is_file():
                continue
            try:
                replacement = self._replace_episode(episode, target)
                self._set_state(
                    str(episode["id"]),
                    state="ready",
                    progress=100,
                    error=replacement.get("warning", ""),
                    source=f"/media/{replacement['episode_id']}",
                    episode_id=replacement["episode_id"],
                )
                replaced += 1
            except Exception as exc:
                self._set_state(
                    str(episode["id"]),
                    state="failed",
                    progress=100,
                    error=str(exc),
                )
        if replaced and self.on_replaced:
            self.on_replaced()
        return replaced

    def wait_until_idle(self, timeout: Optional[float] = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                busy = bool(self._queued_ids or self._active_ids)
            if not busy:
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.25)

    def summary(self, episodes: list[Dict[str, Any]]) -> Dict[str, int]:
        counts = {
            "total": len(episodes),
            "native": 0,
            "ready": 0,
            "queued": 0,
            "processing": 0,
            "failed": 0,
            "pending": 0,
        }
        for episode in episodes:
            state = self.status(episode)["state"]
            counts[state] = counts.get(state, 0) + 1
        return counts

    def _ensure_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="media-transcode-worker",
            daemon=True,
        )
        self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            episode = self._queue.get()
            episode_id = str(episode["id"])
            with self._lock:
                self._queued_ids.discard(episode_id)
                self._active_ids.add(episode_id)
                self._states[episode_id] = {
                    "state": "processing",
                    "progress": 0,
                    "error": "",
                    "source": f"/media/{episode_id}",
                }
            try:
                self._convert(episode)
            finally:
                with self._lock:
                    self._active_ids.discard(episode_id)
                self._queue.task_done()

    def _set_state(self, state_id: str, **values: Any) -> None:
        with self._lock:
            current = self._states.get(state_id, {})
            current.update(values)
            current.setdefault("source", f"/media/{state_id}")
            self._states[state_id] = current

    def _convert(self, episode: Dict[str, Any]) -> None:
        episode_id = str(episode["id"])
        source = Path(episode["file_path"])
        target = self.target_for(episode_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".part.mp4")
        started = time.monotonic()
        try:
            self._run_ffmpeg(
                source=source,
                target=temporary,
                duration=float(episode.get("duration_seconds") or 0),
                episode_id=episode_id,
                height=int(episode.get("height") or 0),
                hardware=True,
            )
        except Exception:
            if temporary.exists():
                temporary.unlink()
            try:
                self._run_ffmpeg(
                    source=source,
                    target=temporary,
                    duration=float(episode.get("duration_seconds") or 0),
                    episode_id=episode_id,
                    height=int(episode.get("height") or 0),
                    hardware=False,
                )
            except Exception as exc:
                self._set_state(
                    episode_id,
                    state="failed",
                    progress=0,
                    error=str(exc),
                    elapsed_seconds=time.monotonic() - started,
                )
                return
        try:
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise RuntimeError("FFmpeg 未生成有效视频")
            self._verify_output(temporary)
            os.replace(temporary, target)
            if self.replace_originals and self.repository and self.media_root:
                replacement = self._replace_episode(episode, target)
                self._set_state(
                    episode_id,
                    state="ready",
                    progress=100,
                    error=replacement.get("warning", ""),
                    source=f"/media/{replacement['episode_id']}",
                    episode_id=replacement["episode_id"],
                    elapsed_seconds=time.monotonic() - started,
                )
                if self.on_replaced:
                    self.on_replaced()
            else:
                self._set_state(
                    episode_id,
                    state="ready",
                    progress=100,
                    error="",
                    elapsed_seconds=time.monotonic() - started,
                )
        except Exception as exc:
            if temporary.exists():
                temporary.unlink()
            self._set_state(
                episode_id,
                state="failed",
                progress=0,
                error=str(exc),
                elapsed_seconds=time.monotonic() - started,
            )

    def _replace_episode(
        self,
        episode: Dict[str, Any],
        cached_file: Path,
    ) -> Dict[str, str]:
        assert self.repository is not None
        assert self.media_root is not None
        source = Path(episode["file_path"])
        destination = source.with_suffix(".mp4")
        if destination.exists():
            raise RuntimeError(f"目标 MP4 已存在，未覆盖: {destination.name}")
        temporary = destination.with_name(
            f"{destination.stem}.replace.part{destination.suffix}"
        )
        warning = ""
        try:
            shutil.copy2(cached_file, temporary)
            self._verify_output(temporary)
            os.replace(temporary, destination)
            relative_path = destination.resolve().relative_to(
                self.media_root.resolve()
            ).as_posix()
            if getattr(self.repository, "preserve_episode_identity", False):
                new_id = str(episode["id"])
            else:
                new_id = hashlib.sha256(relative_path.encode("utf-8")).hexdigest()[:16]
                with self._lock:
                    self._episode_aliases[str(episode["id"])] = new_id
            stat = destination.stat()
            new_row = {
                "id": new_id,
                "series_id": episode["series_id"],
                "title": episode["title"],
                "episode_number": episode["episode_number"],
                "sort_key": destination.name.casefold(),
                "file_path": str(destination.resolve()),
                "relative_path": relative_path,
                "size_bytes": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "duration_seconds": episode.get("duration_seconds"),
                "width": episode.get("width"),
                "height": episode.get("height"),
                "codec_name": "h264",
            }
            self.repository.replace_episode_file(
                str(episode["id"]),
                new_row,
            )
            try:
                source.unlink()
            except OSError as exc:
                warning = f"原视频删除失败: {exc}"
            try:
                cached_file.unlink()
            except OSError as exc:
                warning = (
                    f"{warning}; " if warning else ""
                ) + f"转码缓存删除失败: {exc}"
            return {
                "episode_id": new_id,
                "file_path": str(destination.resolve()),
                "warning": warning,
            }
        finally:
            if temporary.exists():
                temporary.unlink()

    def _run_ffmpeg(
        self,
        source: Path,
        target: Path,
        duration: float,
        episode_id: str,
        height: int,
        hardware: bool,
    ) -> None:
        target_bitrate = "1000k" if height <= 480 else "2000k" if height <= 720 else "3500k"
        max_bitrate = "1300k" if height <= 480 else "2400k" if height <= 720 else "4000k"
        video_options = (
            [
                "-c:v",
                "h264_videotoolbox",
                "-b:v",
                target_bitrate,
                "-maxrate",
                max_bitrate,
                "-bufsize",
                max_bitrate,
            ]
            if hardware
            else [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "22",
                "-pix_fmt",
                "yuv420p",
            ]
        )
        command = [
            self.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            "-nostats",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-sn",
            *video_options,
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(target),
        ]
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        assert process.stdout is not None
        for line in process.stdout:
            key, _, value = line.strip().partition("=")
            if key in {"out_time_ms", "out_time_us"}:
                try:
                    seconds = int(value) / 1_000_000
                    if duration > 0:
                        progress = min(99, int(seconds / duration * 100))
                        self._set_state(episode_id, state="processing", progress=progress)
                except ValueError:
                    pass
            elif key == "progress" and value == "end":
                self._set_state(episode_id, state="processing", progress=99)
        return_code = process.wait()
        if return_code != 0:
            stderr = process.stderr.read().strip() if process.stderr else ""
            raise RuntimeError(stderr or f"FFmpeg 退出码 {return_code}")

    def _verify_output(self, path: Path) -> None:
        if not self.ffprobe:
            return
        try:
            result = subprocess.run(
                [
                    self.ffprobe,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_name",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            payload = json.loads(result.stdout or "{}")
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            raise RuntimeError(f"无法验证转换结果: {exc}") from exc
        streams = payload.get("streams") or []
        if result.returncode != 0 or not streams or streams[0].get("codec_name") != "h264":
            raise RuntimeError("转换结果不是有效的 H.264 视频")
