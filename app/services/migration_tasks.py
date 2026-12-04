from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from app.repositories.migration_repository import MigrationRepository


logger = logging.getLogger("uvicorn.error")
CHUNK_SIZE = 8 * 1024 * 1024


class MigrationCancelled(RuntimeError):
    pass


class MigrationTaskWorker:
    def __init__(
        self,
        repository: MigrationRepository,
        on_finished=None,
    ):
        self.repository = repository
        self.on_finished = on_finished
        self._thread: Optional[threading.Thread] = None
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._cancel_event = threading.Event()
        self._active_id: Optional[int] = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        recovered = self.repository.recover()
        if recovered:
            logger.info("迁移任务恢复: %s 条重新排队", recovered)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="anime-migration-worker",
            daemon=True,
        )
        self._thread.start()
        self.wake()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        self._cancel_event.set()
        self._wake_event.set()
        if self._thread:
            self._thread.join(timeout=timeout)

    def wake(self) -> None:
        self._wake_event.set()

    def cancel(self, migration_id: int) -> bool:
        with self._lock:
            if self._active_id == int(migration_id):
                self._cancel_event.set()
                return True
        return False

    def cleanup(self, migration_id: int) -> None:
        migration = self.repository.get(migration_id)
        if migration is None:
            raise RuntimeError("迁移记录不存在")
        if migration["status"] != "cleanup_pending":
            raise RuntimeError("当前迁移不需要清理")
        manifest = json.loads(str(migration["manifest_json"] or "[]"))
        errors = []
        for item in manifest:
            try:
                source = self._verified_source(migration, item)
                source.unlink(missing_ok=True)
            except (OSError, ValueError) as exc:
                errors.append(f"{item['source_path']}: {exc}")
        try:
            Path(str(migration["source_dir"])).rmdir()
        except OSError:
            pass
        if errors:
            self.repository.update(
                migration_id,
                status="cleanup_pending",
                phase="cleanup_pending",
                error_message="; ".join(errors[:5]),
            )
            raise RuntimeError("部分本地文件删除失败")
        self.repository.update(
            migration_id,
            status="success",
            phase="completed",
            local_files_deleted=1,
            error_message="",
            finished_at=datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
        )
        if self.on_finished:
            self.on_finished()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            task = self.repository.claim_next()
            if task is None:
                self._wake_event.wait(2.0)
                self._wake_event.clear()
                continue
            with self._lock:
                self._active_id = int(task["id"])
                self._cancel_event.clear()
            try:
                self._execute(task)
            except MigrationCancelled:
                if self._stop_event.is_set():
                    self.repository.update(
                        int(task["id"]),
                        status="queued",
                        phase="waiting",
                        error_message="服务停止，迁移任务重新排队",
                        finished_at="",
                    )
                    continue
                self.repository.update(
                    int(task["id"]),
                    status="cancelled",
                    phase="cancelled",
                    error_message="用户取消迁移",
                    finished_at=datetime.now().astimezone().isoformat(
                        timespec="seconds"
                    ),
                )
            except Exception as exc:
                logger.exception("迁移任务 #%s 失败", task["id"])
                self.repository.update(
                    int(task["id"]),
                    status="failed",
                    phase="failed",
                    error_message=str(exc),
                    finished_at=datetime.now().astimezone().isoformat(
                        timespec="seconds"
                    ),
                )
            finally:
                with self._lock:
                    self._active_id = None
                    self._cancel_event.clear()

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set() or self._stop_event.is_set():
            raise MigrationCancelled("迁移任务已取消")

    def _execute(self, migration: Dict[str, Any]) -> None:
        migration_id = int(migration["id"])
        manifest = json.loads(str(migration["manifest_json"] or "[]"))
        if not manifest:
            raise RuntimeError("迁移清单为空")
        destination_root = self.repository.validate_destination(
            str(migration["destination_root"])
        )
        final_dir = Path(str(migration["destination_dir"])).resolve()
        if destination_root not in final_dir.parents:
            raise RuntimeError("迁移目标目录超出目标根目录")
        total_bytes = int(migration["total_bytes"] or 0)
        moved_bytes = 0
        moved_count = 0
        last_update = 0.0

        if final_dir.exists() and final_dir.is_dir() and not any(final_dir.iterdir()):
            final_dir.rmdir()
        if not final_dir.exists():
            staging = final_dir.parent / f".{final_dir.name}.migrating-{migration_id}"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True)
            try:
                for index, item in enumerate(manifest, start=1):
                    self._check_cancelled()
                    source = self._verified_source(migration, item)
                    target = staging / Path(str(item["destination_path"])).name
                    self.repository.update(
                        migration_id,
                        phase="copying",
                        current_episode_index=int(item["episode_index"]),
                        current_episode_title=str(item["title"]),
                        moved_episode_count=moved_count,
                        moved_bytes=moved_bytes,
                    )

                    def on_bytes(copied: int) -> None:
                        nonlocal moved_bytes, last_update
                        moved_bytes = (
                            sum(
                                int(previous["file_size_bytes"])
                                for previous in manifest[: index - 1]
                            )
                            + copied
                        )
                        now = time.monotonic()
                        if now - last_update >= 0.75:
                            last_update = now
                            self.repository.update(
                                migration_id,
                                phase="copying",
                                moved_bytes=moved_bytes,
                                current_episode_index=int(item["episode_index"]),
                                current_episode_title=str(item["title"]),
                            )

                    self._copy_file(
                        source,
                        target,
                        verify_sha256=bool(migration["verify_sha256"]),
                        on_bytes=on_bytes,
                    )
                    moved_count += 1
                    moved_bytes = sum(
                        int(previous["file_size_bytes"])
                        for previous in manifest[:index]
                    )
                    self.repository.update(
                        migration_id,
                        moved_episode_count=moved_count,
                        moved_bytes=moved_bytes,
                    )
                self._check_cancelled()
                self.repository.update(migration_id, phase="verifying")
                if final_dir.exists():
                    raise RuntimeError(f"目标目录已存在: {final_dir}")
                staging.rename(final_dir)
            except Exception:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                raise
        else:
            self._verify_existing(final_dir, manifest)
            moved_count = len(manifest)
            moved_bytes = total_bytes

        self._check_cancelled()
        self.repository.update(migration_id, phase="updating_database")
        self.repository.commit_paths(migration, manifest)

        self._check_cancelled()
        self.repository.update(migration_id, phase="deleting_local")
        delete_errors = []
        for item in manifest:
            try:
                source = self._verified_source(migration, item)
                source.unlink(missing_ok=True)
            except (OSError, ValueError) as exc:
                delete_errors.append(f"{item['source_path']}: {exc}")
        source_dir = Path(str(migration["source_dir"]))
        try:
            source_dir.rmdir()
        except OSError:
            pass

        if delete_errors:
            self.repository.update(
                migration_id,
                status="cleanup_pending",
                phase="cleanup_pending",
                moved_episode_count=moved_count,
                moved_bytes=moved_bytes,
                local_files_deleted=0,
                error_message="; ".join(delete_errors[:5]),
            )
        else:
            self.repository.update(
                migration_id,
                status="success",
                phase="completed",
                moved_episode_count=moved_count,
                moved_bytes=moved_bytes,
                local_files_deleted=1,
                error_message="",
                finished_at=datetime.now().astimezone().isoformat(
                    timespec="seconds"
                ),
            )
        if self.on_finished:
            self.on_finished()

    def _verified_source(
        self,
        migration: Dict[str, Any],
        item: Dict[str, Any],
    ) -> Path:
        source = Path(str(item["source_path"])).expanduser().resolve(strict=True)
        source.relative_to(Path(str(migration["source_dir"])).resolve())
        source.relative_to(self.repository.media_root)
        return source

    def _copy_file(
        self,
        source: Path,
        target: Path,
        *,
        verify_sha256: bool,
        on_bytes,
    ) -> None:
        if not source.is_file():
            raise RuntimeError(f"源视频不存在: {source}")
        expected_size = source.stat().st_size
        part = target.with_name(target.name + ".part")
        source_hash = hashlib.sha256()
        copied = 0
        with source.open("rb") as reader, part.open("wb") as writer:
            while True:
                self._check_cancelled()
                chunk = reader.read(CHUNK_SIZE)
                if not chunk:
                    break
                writer.write(chunk)
                source_hash.update(chunk)
                copied += len(chunk)
                on_bytes(copied)
            writer.flush()
            os.fsync(writer.fileno())
        if copied != expected_size:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"复制大小不一致: {source}")
        if verify_sha256:
            destination_hash = hashlib.sha256()
            with part.open("rb") as handle:
                while True:
                    self._check_cancelled()
                    chunk = handle.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    destination_hash.update(chunk)
            if source_hash.digest() != destination_hash.digest():
                part.unlink(missing_ok=True)
                raise RuntimeError(f"SHA-256 校验失败: {source}")
        os.replace(part, target)

    @staticmethod
    def _verify_existing(final_dir: Path, manifest) -> None:
        for item in manifest:
            target = final_dir / Path(str(item["destination_path"])).name
            if not target.is_file():
                raise RuntimeError(f"目标文件不完整: {target}")
            if target.stat().st_size != int(item["file_size_bytes"]):
                raise RuntimeError(f"目标文件大小不一致: {target}")
