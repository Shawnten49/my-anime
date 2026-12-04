from __future__ import annotations

import json
import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlencode

from app.media.compatibility import is_browser_playable
from app.repositories.site_repository import LibraryPage, _like_pattern
from downloader.core import sanitize_filename


class MigrationError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MigrationRepository:
    def __init__(
        self,
        catalog_path: Path,
        media_root: Path,
        allowed_roots: Optional[Iterable[Path]] = None,
    ):
        self.catalog_path = catalog_path
        self.media_root = media_root.expanduser().resolve()
        self.allowed_roots = [
            path.expanduser().resolve()
            for path in (
                allowed_roots
                or [
                    Path(item)
                    for item in os.getenv(
                        "MIGRATION_ALLOWED_ROOTS",
                        "/Volumes",
                    ).split(":")
                    if item
                ]
            )
        ]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.catalog_path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def list_volumes(self) -> List[Dict[str, Any]]:
        volumes = []
        seen = set()
        for root in self.allowed_roots:
            candidates = []
            if root.name == "Volumes" and root.is_dir():
                candidates.extend(
                    path
                    for path in sorted(root.iterdir())
                    if path.is_dir() and not path.is_symlink()
                )
            elif root.is_dir():
                candidates.append(root)
            for path in candidates:
                resolved = path.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                try:
                    usage = shutil.disk_usage(resolved)
                    writable = os.access(resolved, os.W_OK)
                except OSError:
                    continue
                volumes.append(
                    {
                        "name": path.name,
                        "path": str(resolved),
                        "free_bytes": int(usage.free),
                        "total_bytes": int(usage.total),
                        "writable": writable,
                    }
                )
        return volumes

    def validate_destination(self, value: str) -> Path:
        destination = Path(value).expanduser().resolve(strict=False)
        if not any(
            destination == root or root in destination.parents
            for root in self.allowed_roots
        ):
            raise MigrationError("目标目录不在允许的移动硬盘根目录内")
        if destination.exists() and (
            not destination.is_dir() or destination.is_symlink()
        ):
            raise MigrationError("目标位置不是可写目录")
        destination.mkdir(parents=True, exist_ok=True)
        probe = destination / f".migration-write-test-{uuid.uuid4().hex}"
        try:
            probe.write_bytes(b"ok")
        except OSError as exc:
            raise MigrationError(f"目标目录不可写: {exc}") from exc
        finally:
            probe.unlink(missing_ok=True)
        return destination

    def _allowed_root_for(self, path: Path) -> Path:
        resolved = path.expanduser().resolve(strict=True)
        for root in self.allowed_roots:
            if resolved == root or root in resolved.parents:
                return root
        raise MigrationError("目录不在允许的移动硬盘范围内")

    def list_directories(self, value: str) -> Dict[str, Any]:
        current = Path(value).expanduser().resolve(strict=True)
        root = self._allowed_root_for(current)
        if not current.is_dir():
            raise MigrationError("当前路径不是目录")
        directories = []
        try:
            children = sorted(current.iterdir(), key=lambda item: item.name.casefold())
        except OSError as exc:
            raise MigrationError(f"无法读取目录: {exc}") from exc
        for child in children:
            if (
                child.name.startswith(".")
                or child.is_symlink()
                or not child.is_dir()
            ):
                continue
            try:
                writable = os.access(child, os.W_OK)
            except OSError:
                writable = False
            directories.append(
                {
                    "name": child.name,
                    "path": str(child.resolve()),
                    "writable": writable,
                }
            )
        return {
            "current": str(current),
            "root": str(root),
            "parent": str(current.parent) if current != root else "",
            "writable": os.access(current, os.W_OK),
            "directories": directories,
        }

    def create_directory(self, parent_value: str, name: str) -> Dict[str, Any]:
        parent = Path(parent_value).expanduser().resolve(strict=True)
        self._allowed_root_for(parent)
        clean_name = name.strip()
        if (
            not clean_name
            or clean_name in {".", ".."}
            or "/" in clean_name
            or "\\" in clean_name
        ):
            raise MigrationError("文件夹名称无效")
        target = parent / clean_name
        if target.exists() and not target.is_dir():
            raise MigrationError("同名文件已经存在")
        try:
            target.mkdir(parents=False, exist_ok=True)
        except OSError as exc:
            raise MigrationError(f"新建文件夹失败: {exc}") from exc
        return {
            "name": target.name,
            "path": str(target.resolve()),
        }

    def _download_active_series(self, connection: sqlite3.Connection) -> set[int]:
        rows = connection.execute(
            """
            SELECT DISTINCT series_database_id
            FROM anime_download
            WHERE status IN ('queued', 'running', 'cancel_requested')
              AND series_database_id IS NOT NULL
            """
        ).fetchall()
        return {int(row["series_database_id"]) for row in rows}

    def candidates_page(
        self,
        q: str,
        page: int,
        per_page: int,
    ) -> LibraryPage:
        pattern = q.strip()[:100].casefold()
        with self._connect() as connection:
            series_rows = connection.execute(
                "SELECT * FROM anime_series WHERE active = 1 ORDER BY sort_order, title"
            ).fetchall()
            active_downloads = self._download_active_series(connection)
            successful = {
                int(row["anime_series_id"])
                for row in connection.execute(
                    "SELECT DISTINCT anime_series_id FROM anime_migration WHERE status = 'success'"
                ).fetchall()
            }
            active_migrations = {
                int(row["anime_series_id"])
                for row in connection.execute(
                    """
                    SELECT anime_series_id FROM anime_migration
                    WHERE status IN ('queued', 'running', 'cleanup_pending')
                    """
                ).fetchall()
            }
            candidates = []
            for series in series_rows:
                if pattern and pattern not in str(series["title"]).casefold():
                    continue
                series_id = int(series["id"])
                if (
                    series_id in successful
                    or series_id in active_migrations
                    or series_id in active_downloads
                ):
                    continue
                episodes = connection.execute(
                    """
                    SELECT * FROM anime_episode
                    WHERE series_id = ? AND active = 1
                      AND download_status = 'success'
                    ORDER BY sort_order
                    """,
                    (series_id,),
                ).fetchall()
                local_episodes = []
                for episode in episodes:
                    path = Path(str(episode["file_path"] or "")).expanduser()
                    try:
                        path.resolve().relative_to(self.media_root)
                    except (OSError, ValueError):
                        continue
                    if path.is_file():
                        local_episodes.append(episode)
                if not local_episodes:
                    continue
                item = dict(series)
                item.update(
                    {
                        "candidate_episode_count": len(local_episodes),
                        "candidate_total_bytes": sum(
                            int(episode["file_size_bytes"] or 0)
                            for episode in local_episodes
                        ),
                    }
                )
                candidates.append(item)
        total = len(candidates)
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        start = (page - 1) * per_page
        return LibraryPage(
            items=candidates[start : start + per_page],
            total=total,
            page=page,
            page_size=per_page,
        )

    def preflight(
        self,
        series_ids: List[int],
        destination_base: str,
        verify_sha256: bool = True,
    ) -> Dict[str, Any]:
        if not series_ids:
            raise MigrationError("请至少选择一个需要迁移的系列")
        destination_root = self.validate_destination(destination_base)
        items = []
        total_bytes = 0
        with self._connect() as connection:
            active_downloads = self._download_active_series(connection)
            for series_id in sorted(set(int(value) for value in series_ids)):
                if series_id in active_downloads:
                    raise MigrationError(f"系列 {series_id} 正在下载，不能迁移")
                active = connection.execute(
                    """
                    SELECT 1 FROM anime_migration
                    WHERE anime_series_id = ?
                      AND status IN ('queued', 'running', 'cleanup_pending')
                    """,
                    (series_id,),
                ).fetchone()
                if active:
                    raise MigrationError(f"系列 {series_id} 已有活动迁移任务")
                successful = connection.execute(
                    """
                    SELECT 1 FROM anime_migration
                    WHERE anime_series_id = ? AND status = 'success'
                    """,
                    (series_id,),
                ).fetchone()
                if successful:
                    raise MigrationError(f"系列 {series_id} 已经迁移完成")
                series = connection.execute(
                    "SELECT * FROM anime_series WHERE id = ? AND active = 1",
                    (series_id,),
                ).fetchone()
                if series is None:
                    raise MigrationError(f"系列 {series_id} 不存在")
                episodes = connection.execute(
                    """
                    SELECT * FROM anime_episode
                    WHERE series_id = ? AND active = 1
                      AND download_status = 'success'
                    ORDER BY sort_order
                    """,
                    (series_id,),
                ).fetchall()
                if not episodes:
                    raise MigrationError(f"系列 {series['title']} 没有可迁移视频")
                destination_dir = destination_root / sanitize_filename(
                    f"{series_id}-{series['title']}",
                    fallback=f"series-{series_id}",
                    max_length=160,
                )
                if (
                    destination_dir.exists()
                    and any(destination_dir.iterdir())
                ):
                    raise MigrationError(
                        f"目标目录已存在且不为空: {destination_dir}"
                    )
                manifest = []
                for episode in episodes:
                    source = Path(str(episode["file_path"] or "")).expanduser()
                    try:
                        source.resolve(strict=True).relative_to(self.media_root)
                    except (OSError, ValueError) as exc:
                        raise MigrationError(
                            f"源视频不在电脑本地媒体目录: {source}"
                        ) from exc
                    if not source.is_file():
                        raise MigrationError(f"源视频不存在: {source}")
                    if not is_browser_playable(dict(episode)):
                        raise MigrationError(
                            f"视频尚未完成兼容转换，不能迁移: {source.name}"
                        )
                    size = source.stat().st_size
                    total_bytes += size
                    manifest.append(
                        {
                            "anime_episode_id": int(episode["id"]),
                            "episode_index": int(episode["sort_order"]),
                            "title": str(episode["title"]),
                            "source_path": str(source.resolve()),
                            "destination_path": str(
                                destination_dir / source.name
                            ),
                            "file_size_bytes": size,
                        }
                    )
                items.append(
                    {
                        "series": dict(series),
                        "source_dir": str(
                            Path(str(series["storage_dir"])).resolve()
                        ),
                        "destination_dir": str(destination_dir),
                        "manifest": manifest,
                        "total_bytes": sum(
                            item["file_size_bytes"] for item in manifest
                        ),
                    }
                )
        free = int(shutil.disk_usage(destination_root).free)
        required = int(total_bytes * 1.05)
        if free < required:
            raise MigrationError(
                f"目标磁盘空间不足：需要 {required} 字节，可用 {free} 字节"
            )
        return {
            "destination_root": str(destination_root),
            "verify_sha256": bool(verify_sha256),
            "series_count": len(items),
            "episode_count": sum(len(item["manifest"]) for item in items),
            "total_bytes": total_bytes,
            "free_bytes": free,
            "items": items,
        }

    def create_migrations(
        self,
        series_ids: List[int],
        destination_base: str,
        verify_sha256: bool = True,
    ) -> Dict[str, Any]:
        plan = self.preflight(series_ids, destination_base, verify_sha256)
        batch_id = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            ids = []
            for item in plan["items"]:
                series = item["series"]
                cursor = connection.execute(
                    """
                    INSERT INTO anime_migration (
                        batch_id, anime_series_id, source_site,
                        source_series_id, title, source_dir,
                        destination_root, destination_dir, manifest_json,
                        status, phase, episode_count, total_bytes,
                        verify_sha256, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued',
                              'waiting', ?, ?, ?, ?, ?)
                    """,
                    (
                        batch_id,
                        int(series["id"]),
                        str(series["source_site"]),
                        int(series["source_series_id"]),
                        str(series["title"]),
                        item["source_dir"],
                        plan["destination_root"],
                        item["destination_dir"],
                        json.dumps(item["manifest"], ensure_ascii=False),
                        len(item["manifest"]),
                        item["total_bytes"],
                        1 if verify_sha256 else 0,
                        now,
                        now,
                    ),
                )
                ids.append(int(cursor.lastrowid))
            connection.commit()
        return {
            "batch_id": batch_id,
            "migration_ids": ids,
            "series_count": plan["series_count"],
            "episode_count": plan["episode_count"],
            "total_bytes": plan["total_bytes"],
        }

    def history_page(self, q: str, page: int, per_page: int) -> LibraryPage:
        pattern = _like_pattern(q.strip()[:100])
        where = """
            WHERE (
                ? = '%%'
                OR title LIKE ? ESCAPE '!'
                OR batch_id LIKE ? ESCAPE '!'
                OR status LIKE ? ESCAPE '!'
                OR source_dir LIKE ? ESCAPE '!'
                OR destination_dir LIKE ? ESCAPE '!'
            )
        """
        parameters = [pattern, pattern, pattern, pattern, pattern, pattern]
        count_sql = f"SELECT COUNT(*) FROM anime_migration {where}"
        rows_sql = f"""
            SELECT * FROM anime_migration
            {where}
            ORDER BY created_at DESC, id DESC
        """
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        with self._connect() as connection:
            total = int(connection.execute(count_sql, parameters).fetchone()[0])
            rows = connection.execute(
                rows_sql + " LIMIT ? OFFSET ?",
                (*parameters, per_page, (page - 1) * per_page),
            ).fetchall()
        return LibraryPage([dict(row) for row in rows], total, page, per_page)

    def get(self, migration_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM anime_migration WHERE id = ?",
                (int(migration_id),),
            ).fetchone()
        return dict(row) if row else None

    def claim_next(self) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM anime_migration
                WHERE status = 'queued'
                ORDER BY created_at, id LIMIT 1
                """
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            connection.execute(
                """
                UPDATE anime_migration
                SET status = 'running', phase = 'checking', started_at = ?,
                    updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (now, now, int(row["id"])),
            )
            connection.commit()
            task = dict(row)
            task.update(status="running", phase="checking", started_at=now)
            return task

    def update(self, migration_id: int, **fields: Any) -> None:
        allowed = {
            "status",
            "phase",
            "moved_episode_count",
            "failed_episode_count",
            "moved_bytes",
            "current_episode_index",
            "current_episode_title",
            "local_files_deleted",
            "error_message",
            "finished_at",
        }
        values = {key: value for key, value in fields.items() if key in allowed}
        if not values:
            return
        values["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE anime_migration SET {assignments} WHERE id = ?",
                (*values.values(), int(migration_id)),
            )

    def commit_paths(
        self,
        migration: Dict[str, Any],
        files: List[Dict[str, Any]],
    ) -> None:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                for item in files:
                    connection.execute(
                        """
                        UPDATE anime_episode
                        SET file_path = ?, updated_at = ?
                        WHERE id = ? AND series_id = ?
                        """,
                        (
                            str(item["destination_path"]),
                            now,
                            int(item["anime_episode_id"]),
                            int(migration["anime_series_id"]),
                        ),
                    )
                connection.execute(
                    """
                    UPDATE anime_series
                    SET storage_dir = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(migration["destination_dir"]),
                        now,
                        int(migration["anime_series_id"]),
                    ),
                )
                connection.execute(
                    """
                    UPDATE anime_migration
                    SET phase = 'paths_updated', updated_at = ?
                    WHERE id = ?
                    """,
                    (now, int(migration["id"])),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def request_retry(self, migration_id: int) -> None:
        now = _now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM anime_migration WHERE id = ?",
                (int(migration_id),),
            ).fetchone()
            if row is None:
                raise MigrationError("迁移记录不存在")
            if row["status"] not in {"failed", "partial", "cancelled"}:
                raise MigrationError("当前状态不允许重试")
            connection.execute(
                """
                UPDATE anime_migration
                SET status = 'queued', phase = 'waiting', error_message = '',
                    finished_at = '', updated_at = ?
                WHERE id = ?
                """,
                (now, int(migration_id)),
            )

    def request_cancel(self, migration_id: int) -> str:
        now = _now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM anime_migration WHERE id = ?",
                (int(migration_id),),
            ).fetchone()
            if row is None:
                raise MigrationError("迁移记录不存在")
            if row["status"] not in {"queued", "running"}:
                raise MigrationError("当前状态不允许取消")
            connection.execute(
                """
                UPDATE anime_migration
                SET status = 'cancelled', phase = 'cancelled',
                    finished_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, now, int(migration_id)),
            )
            return "cancelled"

    def request_cleanup(self, migration_id: int) -> None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT status FROM anime_migration
                WHERE id = ?
                """,
                (int(migration_id),),
            ).fetchone()
            if row is None:
                raise MigrationError("迁移记录不存在")
            if row["status"] != "cleanup_pending":
                raise MigrationError("当前迁移不需要清理")

    def recover(self) -> int:
        now = _now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE anime_migration
                SET status = 'queued', phase = 'waiting',
                    error_message = '服务重启，迁移任务重新排队',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            return int(cursor.rowcount)
