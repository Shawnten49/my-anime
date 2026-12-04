from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from downloader.services.series import (
    DownloadCancelled,
    DownloadSettings,
    SeriesDownloader,
)
from downloader.models import PlaylistItem

from app.config import LibraryConfig
from app.repositories.admin_repository import AdminRepository


logger = logging.getLogger("uvicorn.error")


class AnalysisStore:
    def __init__(self, ttl_seconds: int = 600):
        self.ttl_seconds = ttl_seconds
        self._items: Dict[str, tuple[float, Dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def create(self, payload: Dict[str, Any]) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge()
            self._items[token] = (
                time.monotonic() + self.ttl_seconds,
                payload,
            )
        return token

    def consume(self, token: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            self._purge()
            item = self._items.pop(token, None)
        return item[1] if item else None

    def _purge(self) -> None:
        now = time.monotonic()
        expired = [
            token
            for token, (deadline, _) in self._items.items()
            if deadline <= now
        ]
        for token in expired:
            self._items.pop(token, None)


class DownloadTaskWorker:
    def __init__(
        self,
        repository: AdminRepository,
        config: LibraryConfig,
        on_finished=None,
    ):
        self.repository = repository
        self.config = config
        self.on_finished = on_finished
        self._thread: Optional[threading.Thread] = None
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._cancel_event = threading.Event()
        self._active_task_id: Optional[int] = None
        self._state_lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        recovery = self.repository.recover_downloads()
        if recovery["requeued"] or recovery["cancelled"]:
            logger.info(
                "下载任务恢复: 重新排队 %s，标记取消 %s",
                recovery["requeued"],
                recovery["cancelled"],
            )
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="anime-download-worker",
            daemon=True,
        )
        self._thread.start()
        self.wake()

    def stop(self, timeout: float = 8.0) -> None:
        self._stop_event.set()
        self._cancel_event.set()
        self._wake_event.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def wake(self) -> None:
        self._wake_event.set()

    def cancel(self, task_id: int) -> bool:
        with self._state_lock:
            if self._active_task_id == int(task_id):
                self._cancel_event.set()
                return True
        return False

    def _run(self) -> None:
        while not self._stop_event.is_set():
            task = self.repository.claim_next_download()
            if task is None:
                self._wake_event.wait(2.0)
                self._wake_event.clear()
                continue
            with self._state_lock:
                self._active_task_id = int(task["id"])
                self._cancel_event.clear()
            try:
                self._execute(task)
            except Exception as exc:
                logger.exception("下载任务 #%s 执行失败", task["id"])
                self.repository.resolve_active_episodes(
                    int(task["id"]),
                    status="failed",
                    error_message=str(exc),
                )
                self.repository.update_download(
                    int(task["id"]),
                    status="failed",
                    error_message=str(exc),
                    finished_at=datetime.now().astimezone().isoformat(
                        timespec="seconds"
                    ),
                )
            finally:
                with self._state_lock:
                    self._active_task_id = None
                    self._cancel_event.clear()

    def _execute(self, task: Dict[str, Any]) -> None:
        task_id = int(task["id"])
        analysis = json.loads(str(task.get("analysis_json") or "[]"))
        pending_indexes = self.repository.pending_episode_indexes(task_id)
        if not pending_indexes:
            self.repository.refresh_download_status(task_id)
            return
        episodes_by_index = {
            int(row["episode_index"]): row
            for row in self.repository.download_episodes_all(task_id)
        }
        total = len(pending_indexes)
        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        log_file = self.config.data_dir.parent / "logs" / (
            f"download-task-{task_id}-{timestamp}.log"
        )
        log_file.parent.mkdir(parents=True, exist_ok=True)

        cdp_url = os.getenv("CHROME_CDP_URL") or None
        profile_dir = Path(
            os.getenv("CHROME_PROFILE_DIR", str(Path.cwd() / ".chrome-profile"))
        ).expanduser().resolve()
        settings = DownloadSettings(
            start_url=str(task["source_url"]),
            output_dir=self.config.media_root,
            profile_dir=profile_dir,
            catalog_file=self.config.catalog_path,
            cdp_url=cdp_url,
            log_file=log_file,
            series_name=str(task.get("title") or ""),
            single_page=str(task["download_mode"]) == "single",
            selected_episode_indexes=set(pending_indexes),
            progress_interval=1.0,
            playlist_items=(
                [
                    PlaylistItem(
                        url=str(item["url"]),
                        label=str(item["title"]),
                    )
                    for item in analysis
                ]
                if str(task["download_mode"]) == "playlist"
                else None
            ),
        )

        def update_progress(event: Dict[str, object]) -> None:
            phase = str(event.get("phase") or "")
            episode_index = int(
                event.get("episode_index") or event.get("index") or 0
            )
            if not episode_index:
                return
            row = episodes_by_index.get(episode_index, {})
            if phase == "started":
                self.repository.update_download_episode(
                    task_id,
                    episode_index,
                    status="running",
                    attempts=int(row.get("attempts") or 0) + 1,
                    started_at=(
                        str(row.get("started_at") or "")
                        or datetime.now().astimezone().isoformat(
                            timespec="seconds"
                        )
                    ),
                )
                return
            if phase == "progress":
                total_bytes = event.get("total_bytes")
                self.repository.update_download_episode(
                    task_id,
                    episode_index,
                    status="running",
                    media_url=str(event.get("media_url") or ""),
                    downloaded_bytes=int(event.get("downloaded_bytes") or 0),
                    file_size_bytes=int(total_bytes or 0),
                    progress_percent=float(event.get("percent") or 0.0),
                    speed_bytes_per_second=float(
                        event.get("speed_bytes_per_second") or 0.0
                    ),
                    eta_seconds=event.get("eta_seconds"),
                )
                return
            outcome = str(event.get("outcome") or "")
            status = (
                "skipped"
                if outcome == "skipped"
                else "success"
                if outcome == "success"
                else "failed"
            )
            self.repository.update_download_episode(
                task_id,
                episode_index,
                status=status,
                media_url=str(event.get("media_url") or ""),
                file_path=str(event.get("file_path") or ""),
                file_size_bytes=int(event.get("file_size_bytes") or 0),
                downloaded_bytes=(
                    int(event.get("file_size_bytes") or 0)
                    if status in {"success", "skipped"}
                    else int(row.get("downloaded_bytes") or 0)
                ),
                progress_percent=(
                    100.0 if status in {"success", "skipped"} else 0.0
                ),
                speed_bytes_per_second=0.0,
                eta_seconds=0.0 if status in {"success", "skipped"} else None,
                download_engine=str(event.get("engine") or ""),
                attempts=int(event.get("attempts") or row.get("attempts") or 0),
                last_error=str(event.get("last_error") or ""),
                finished_at=datetime.now().astimezone().isoformat(
                    timespec="seconds"
                ),
            )

        self.repository.update_download(
            task_id,
            log_file=str(log_file),
            output_dir=str(self.config.media_root),
        )
        downloader = SeriesDownloader(
            settings=settings,
            cancel_check=lambda: (
                self._cancel_event.is_set() or self._stop_event.is_set()
            ),
            on_episode_event=update_progress,
        )
        try:
            downloader.run()
        except DownloadCancelled:
            if self._stop_event.is_set():
                self.repository.resolve_active_episodes(
                    task_id,
                    status="queued",
                    error_message="服务停止，任务重新排队",
                )
                self.repository.update_download(
                    task_id,
                    status="queued",
                    error_message="服务停止，任务重新排队",
                    finished_at="",
                )
            else:
                self.repository.resolve_active_episodes(
                    task_id,
                    status="cancelled",
                    error_message="用户取消下载",
                    include_pending=True,
                )
                self.repository.update_download(
                    task_id,
                    status="cancelled",
                    error_message="用户取消下载",
                    finished_at=datetime.now().astimezone().isoformat(
                        timespec="seconds"
                    ),
                )
            return

        series = self._find_series(task)
        if series:
            self.repository.update_download(
                task_id,
                series_database_id=int(series["id"]),
                output_dir=str(series["storage_dir"]),
            )
        self.repository.refresh_download_status(task_id)
        if self.on_finished:
            self.on_finished()

    def _find_series(self, task: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        connection = self.repository._connect()
        try:
            row = connection.execute(
                """
                SELECT id, storage_dir FROM anime_series
                WHERE source_series_id = ? AND download_mode = ?
                ORDER BY active DESC, id DESC LIMIT 1
                """,
                (
                    int(task["source_series_id"]),
                    str(task["download_mode"]),
                ),
            ).fetchone()
            return dict(row) if row else None
        finally:
            connection.close()
