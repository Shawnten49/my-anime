from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.repositories.site_repository import LibraryPage, _like_pattern
from downloader.catalog import video_id_from_url


class DuplicateDownloadError(RuntimeError):
    pass


class DownloadTaskNotFoundError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AdminRepository:
    def __init__(self, catalog_path: Path):
        self.catalog_path = catalog_path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.catalog_path), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @staticmethod
    def _page(
        connection: sqlite3.Connection,
        count_sql: str,
        rows_sql: str,
        parameters: List[Any],
        page: int,
        per_page: int,
    ) -> LibraryPage:
        total = int(connection.execute(count_sql, parameters).fetchone()[0])
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        offset = (page - 1) * per_page
        rows = connection.execute(
            rows_sql + " LIMIT ? OFFSET ?",
            (*parameters, per_page, offset),
        ).fetchall()
        return LibraryPage(
            items=[dict(row) for row in rows],
            total=total,
            page=page,
            page_size=per_page,
        )

    def series_page(self, q: str, page: int, per_page: int) -> LibraryPage:
        pattern = _like_pattern(
            unicodedata.normalize("NFC", q.strip()[:100])
        )
        where = """
            WHERE s.active = 1
              AND (
                ? = '%%'
                OR s.title LIKE ? ESCAPE '!'
                OR s.storage_dir LIKE ? ESCAPE '!'
                OR CAST(s.source_series_id AS TEXT) LIKE ? ESCAPE '!'
              )
        """
        parameters = [pattern, pattern, pattern, pattern]
        count_sql = f"SELECT COUNT(*) FROM anime_series AS s {where}"
        rows_sql = f"""
            SELECT
                s.*,
                (SELECT COUNT(*) FROM anime_episode AS e
                 WHERE e.series_id = s.id AND e.active = 1) AS current_episode_count,
                (SELECT COUNT(*) FROM anime_episode AS e
                 WHERE e.series_id = s.id AND e.active = 1
                   AND e.download_status = 'success') AS downloaded_count,
                (SELECT COUNT(*) FROM anime_episode AS e
                 WHERE e.series_id = s.id AND e.active = 1
                   AND e.download_status = 'failed') AS failed_count,
                (SELECT GROUP_CONCAT(t.tag_name, '、')
                 FROM anime_series_tag AS st
                 JOIN anime_tag AS t ON t.id = st.tag_id
                 WHERE st.series_id = s.id) AS tag_names
            FROM anime_series AS s
            {where}
            ORDER BY s.id DESC
        """
        with self._connect() as connection:
            return self._page(
                connection,
                count_sql,
                rows_sql,
                parameters,
                page,
                per_page,
            )

    def get_series(self, series_database_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM anime_series WHERE id = ?",
                (int(series_database_id),),
            ).fetchone()
        return dict(row) if row else None

    def update_series_access_level(
        self,
        series_database_id: int,
        access_level: int,
    ) -> Dict[str, Any]:
        if access_level not in {0, 1, 2}:
            raise ValueError("访问级别必须是 0、1 或 2")
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE anime_series
                SET access_level = ?, updated_at = ?
                WHERE id = ?
                """,
                (int(access_level), _now(), int(series_database_id)),
            )
            if cursor.rowcount != 1:
                raise ValueError("动漫系列不存在")
            row = connection.execute(
                "SELECT * FROM anime_series WHERE id = ?",
                (int(series_database_id),),
            ).fetchone()
        return dict(row)

    def episodes_page(
        self,
        series_database_id: int,
        q: str,
        page: int,
        per_page: int,
    ) -> LibraryPage:
        pattern = _like_pattern(q.strip()[:100])
        where = """
            WHERE e.series_id = ? AND e.active = 1
              AND (
                ? = '%%'
                OR e.title LIKE ? ESCAPE '!'
                OR e.page_url LIKE ? ESCAPE '!'
                OR e.file_path LIKE ? ESCAPE '!'
                OR CAST(e.episode_number AS TEXT) LIKE ? ESCAPE '!'
                OR CAST(e.source_video_id AS TEXT) LIKE ? ESCAPE '!'
                OR e.download_status LIKE ? ESCAPE '!'
              )
        """
        parameters = [
            int(series_database_id),
            pattern,
            pattern,
            pattern,
            pattern,
            pattern,
            pattern,
            pattern,
        ]
        count_sql = f"SELECT COUNT(*) FROM anime_episode AS e {where}"
        rows_sql = f"""
            SELECT e.*
            FROM anime_episode AS e
            {where}
            ORDER BY e.sort_order, e.id
        """
        with self._connect() as connection:
            return self._page(
                connection,
                count_sql,
                rows_sql,
                parameters,
                page,
                per_page,
            )

    def downloads_page(self, q: str, page: int, per_page: int) -> LibraryPage:
        pattern = _like_pattern(q.strip()[:100])
        where = """
            WHERE (
                ? = '%%'
                OR title LIKE ? ESCAPE '!'
                OR source_url LIKE ? ESCAPE '!'
                OR status LIKE ? ESCAPE '!'
                OR current_episode_title LIKE ? ESCAPE '!'
            )
        """
        parameters = [pattern, pattern, pattern, pattern, pattern]
        count_sql = f"SELECT COUNT(*) FROM anime_download {where}"
        rows_sql = f"""
            SELECT * FROM anime_download
            {where}
            ORDER BY created_at DESC, id DESC
        """
        with self._connect() as connection:
            return self._page(
                connection,
                count_sql,
                rows_sql,
                parameters,
                page,
                per_page,
            )

    def create_download(self, analysis: Dict[str, Any]) -> int:
        source_url = str(analysis["source_url"])
        now = _now()
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT id, status FROM anime_download
                WHERE source_url = ?
                  AND status IN ('queued', 'running', 'cancel_requested')
                ORDER BY id DESC LIMIT 1
                """,
                (source_url,),
            ).fetchone()
            if existing:
                raise DuplicateDownloadError(
                    f"该 URL 已有活动任务 #{int(existing['id'])}"
                )
            existing_series = connection.execute(
                """
                SELECT id FROM anime_series
                WHERE source_series_id = ? AND download_mode = ?
                ORDER BY active DESC, id DESC LIMIT 1
                """,
                (
                    int(analysis["source_series_id"]),
                    str(analysis["download_mode"]),
                ),
            ).fetchone()
            if existing_series is not None:
                migration = connection.execute(
                    """
                    SELECT id FROM anime_migration
                    WHERE anime_series_id = ?
                      AND status IN ('queued', 'running', 'cleanup_pending')
                    LIMIT 1
                    """,
                    (int(existing_series["id"]),),
                ).fetchone()
                if migration:
                    raise DuplicateDownloadError(
                        f"该系列正在迁移，迁移任务 #{int(migration['id'])}"
                    )
            cursor = connection.execute(
                """
                INSERT INTO anime_download (
                    source_url, source_site, source_series_id,
                    download_mode, title, analysis_json, episode_count,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    source_url,
                    str(analysis["source_site"]),
                    int(analysis["source_series_id"]),
                    str(analysis["download_mode"]),
                    str(analysis["title"]),
                    json.dumps(analysis["items"], ensure_ascii=False),
                    len(analysis["items"]),
                    now,
                    now,
                ),
            )
            download_id = int(cursor.lastrowid)
            series = connection.execute(
                """
                SELECT id FROM anime_series
                WHERE source_series_id = ? AND download_mode = ?
                ORDER BY active DESC, id DESC LIMIT 1
                """,
                (
                    int(analysis["source_series_id"]),
                    str(analysis["download_mode"]),
                ),
            ).fetchone()
            series_database_id = int(series["id"]) if series else None
            for index, item in enumerate(analysis["items"], start=1):
                episode_index = int(item.get("index") or index)
                source_video_id = video_id_from_url(str(item["url"]))
                episode = None
                if series_database_id is not None:
                    episode = connection.execute(
                        """
                        SELECT * FROM anime_episode
                        WHERE series_id = ? AND sort_order = ?
                        ORDER BY active DESC, id LIMIT 1
                        """,
                        (series_database_id, episode_index),
                    ).fetchone()
                status = "pending"
                file_path = ""
                file_size = 0
                if (
                    episode is not None
                    and episode["download_status"] == "success"
                    and episode["file_path"]
                    and Path(str(episode["file_path"])).is_file()
                ):
                    status = "skipped"
                    file_path = str(episode["file_path"])
                    file_size = int(episode["file_size_bytes"] or 0)
                now = _now()
                connection.execute(
                    """
                    INSERT INTO anime_download_episode (
                        download_id, series_database_id, anime_episode_id,
                        source_video_id, episode_index, title, page_url,
                        file_path, file_size_bytes, downloaded_bytes,
                        progress_percent, status, finished_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        download_id,
                        series_database_id,
                        int(episode["id"]) if episode is not None else None,
                        source_video_id,
                        episode_index,
                        str(item.get("title") or f"第{episode_index}集"),
                        str(item["url"]),
                        file_path,
                        file_size,
                        file_size if status == "skipped" else 0,
                        100.0 if status == "skipped" else 0.0,
                        status,
                        now if status == "skipped" else "",
                        now,
                        now,
                    ),
                )
            self._recalculate_download(connection, download_id)
            return download_id

    def claim_next_download(self) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM anime_download
                WHERE status = 'queued'
                ORDER BY created_at, id
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            connection.execute(
                """
                UPDATE anime_download
                SET status = 'running', started_at = ?, updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (now, now, int(row["id"])),
            )
            connection.commit()
            task = dict(row)
            task["status"] = "running"
            task["started_at"] = now
            task["updated_at"] = now
            return task

    def update_download(self, task_id: int, **fields: Any) -> None:
        allowed = {
            "series_database_id",
            "output_dir",
            "completed_count",
            "failed_count",
            "current_episode_index",
            "current_episode_title",
            "progress_percent",
            "status",
            "log_file",
            "error_message",
            "started_at",
            "finished_at",
        }
        values = {
            key: value
            for key, value in fields.items()
            if key in allowed
        }
        if not values:
            return
        values["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE anime_download SET {assignments} WHERE id = ?",
                (*values.values(), int(task_id)),
            )

    @staticmethod
    def _recalculate_download(
        connection: sqlite3.Connection,
        download_id: int,
    ) -> Dict[str, int]:
        rows = connection.execute(
            """
            SELECT status, COUNT(*) AS amount
            FROM anime_download_episode
            WHERE download_id = ?
            GROUP BY status
            """,
            (int(download_id),),
        ).fetchall()
        counts = {str(row["status"]): int(row["amount"]) for row in rows}
        total = sum(counts.values())
        completed = counts.get("success", 0) + counts.get("skipped", 0)
        failed = counts.get("failed", 0)
        cancelled = counts.get("cancelled", 0)
        running = counts.get("running", 0)
        queued = counts.get("queued", 0) + counts.get("pending", 0)
        if running:
            status = "running"
        elif queued:
            status = "queued"
        elif failed and (completed or cancelled):
            status = "partial"
        elif failed:
            status = "failed"
        elif cancelled and not completed:
            status = "cancelled"
        elif cancelled:
            status = "partial"
        else:
            status = "success"
        progress = round((completed / total) * 100, 1) if total else 0.0
        current = connection.execute(
            """
            SELECT episode_index, title FROM anime_download_episode
            WHERE download_id = ? AND status = 'running'
            ORDER BY episode_index DESC LIMIT 1
            """,
            (int(download_id),),
        ).fetchone()
        finished_at = (
            _now()
            if status in {"success", "partial", "failed", "cancelled"}
            else ""
        )
        connection.execute(
            """
            UPDATE anime_download
            SET status = ?, completed_count = ?, failed_count = ?,
                progress_percent = ?, current_episode_index = ?,
                current_episode_title = ?, finished_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                status,
                completed,
                failed,
                progress,
                int(current["episode_index"]) if current else 0,
                str(current["title"]) if current else "",
                finished_at,
                _now(),
                int(download_id),
            ),
        )
        return {
            "total": total,
            "completed": completed,
            "failed": failed,
            "cancelled": cancelled,
            "status": status,
        }

    def get_download(self, download_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM anime_download WHERE id = ?",
                (int(download_id),),
            ).fetchone()
        return dict(row) if row else None

    def refresh_download_status(self, download_id: int) -> Dict[str, int]:
        with self._connect() as connection:
            return self._recalculate_download(connection, download_id)

    def download_episodes_page(
        self,
        download_id: int,
        q: str,
        page: int,
        per_page: int,
    ) -> LibraryPage:
        pattern = _like_pattern(q.strip()[:100])
        where = """
            WHERE download_id = ?
              AND (
                ? = '%%'
                OR title LIKE ? ESCAPE '!'
                OR status LIKE ? ESCAPE '!'
                OR last_error LIKE ? ESCAPE '!'
                OR page_url LIKE ? ESCAPE '!'
              )
        """
        parameters = [
            int(download_id),
            pattern,
            pattern,
            pattern,
            pattern,
            pattern,
        ]
        count_sql = (
            f"SELECT COUNT(*) FROM anime_download_episode {where}"
        )
        rows_sql = f"""
            SELECT * FROM anime_download_episode
            {where}
            ORDER BY episode_index, id
        """
        with self._connect() as connection:
            return self._page(
                connection,
                count_sql,
                rows_sql,
                parameters,
                page,
                per_page,
            )

    def download_episodes_all(self, download_id: int) -> List[Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM anime_download_episode
                WHERE download_id = ?
                ORDER BY episode_index, id
                """,
                (int(download_id),),
            ).fetchall()
        return [dict(row) for row in rows]

    def pending_episode_indexes(self, download_id: int) -> List[int]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT episode_index FROM anime_download_episode
                WHERE download_id = ? AND status IN ('pending', 'queued')
                ORDER BY episode_index
                """,
                (int(download_id),),
            ).fetchall()
        return [int(row["episode_index"]) for row in rows]

    def update_download_episode(
        self,
        download_id: int,
        episode_index: int,
        **fields: Any,
    ) -> None:
        allowed = {
            "anime_episode_id",
            "media_url",
            "file_path",
            "file_size_bytes",
            "downloaded_bytes",
            "progress_percent",
            "speed_bytes_per_second",
            "eta_seconds",
            "status",
            "download_engine",
            "attempts",
            "last_error",
            "started_at",
            "finished_at",
        }
        values = {
            key: value
            for key, value in fields.items()
            if key in allowed
        }
        if not values:
            return
        values["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in values)
        with self._connect() as connection:
            connection.execute(
                f"""
                UPDATE anime_download_episode
                SET {assignments}
                WHERE download_id = ? AND episode_index = ?
                """,
                (
                    *values.values(),
                    int(download_id),
                    int(episode_index),
                ),
            )
            self._recalculate_download(connection, download_id)

    def request_episode_retry(
        self,
        download_id: int,
        episode_row_id: int,
    ) -> None:
        now = _now()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM anime_download_episode
                WHERE id = ? AND download_id = ?
                """,
                (int(episode_row_id), int(download_id)),
            ).fetchone()
            if row is None:
                raise DownloadTaskNotFoundError("下载集数不存在")
            if row["status"] not in {"failed", "cancelled"}:
                raise ValueError("只有失败或已取消的集数可以重试")
            connection.execute(
                """
                UPDATE anime_download_episode
                SET status = 'queued', speed_bytes_per_second = 0,
                    eta_seconds = NULL, last_error = '', finished_at = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (now, int(episode_row_id)),
            )
            connection.execute(
                """
                UPDATE anime_download
                SET status = 'queued', error_message = '', finished_at = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (now, int(download_id)),
            )

    def resolve_active_episodes(
        self,
        download_id: int,
        *,
        status: str,
        error_message: str = "",
        include_pending: bool = False,
    ) -> None:
        now = _now()
        statuses = ["running"]
        if include_pending:
            statuses.extend(["pending", "queued"])
        placeholders = ", ".join("?" for _ in statuses)
        with self._connect() as connection:
            connection.execute(
                f"""
                UPDATE anime_download_episode
                SET status = ?, last_error = ?, finished_at = ?, updated_at = ?
                WHERE download_id = ? AND status IN ({placeholders})
                """,
                (
                    status,
                    error_message,
                    now if status != "queued" else "",
                    now,
                    int(download_id),
                    *statuses,
                ),
            )
            self._recalculate_download(connection, download_id)

    def request_cancel(self, task_id: int) -> str:
        now = _now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT status FROM anime_download WHERE id = ?",
                (int(task_id),),
            ).fetchone()
            if row is None:
                raise DownloadTaskNotFoundError("下载任务不存在")
            status = str(row["status"])
            if status == "queued":
                connection.execute(
                    """
                    UPDATE anime_download
                    SET status = 'cancelled', finished_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, int(task_id)),
                )
                connection.execute(
                    """
                    UPDATE anime_download_episode
                    SET status = 'cancelled', finished_at = ?, updated_at = ?
                    WHERE download_id = ? AND status IN ('pending', 'queued')
                    """,
                    (now, now, int(task_id)),
                )
                return "cancelled"
            if status == "running":
                connection.execute(
                    """
                    UPDATE anime_download
                    SET status = 'cancel_requested', updated_at = ?
                    WHERE id = ?
                    """,
                    (now, int(task_id)),
                )
                return "cancel_requested"
            raise ValueError("当前任务状态不允许取消")

    def cancel_queued(self, task_id: int) -> None:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE anime_download
                SET status = 'cancelled', finished_at = ?, updated_at = ?
                WHERE id = ? AND status IN ('queued', 'cancel_requested')
                """,
                (now, now, int(task_id)),
            )
            connection.execute(
                """
                UPDATE anime_download_episode
                SET status = 'cancelled', finished_at = ?, updated_at = ?
                WHERE download_id = ? AND status IN ('pending', 'queued')
                """,
                (now, now, int(task_id)),
            )

    def finish_download(
        self,
        task_id: int,
        *,
        status: str,
        completed_count: int,
        failed_count: int,
        error_message: str = "",
    ) -> None:
        total = completed_count + failed_count
        progress = 100.0 if total else 0.0
        self.update_download(
            task_id,
            status=status,
            completed_count=completed_count,
            failed_count=failed_count,
            progress_percent=progress,
            current_episode_title="",
            error_message=error_message,
            finished_at=_now(),
        )

    def recover_downloads(self) -> Dict[str, int]:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE anime_download_episode
                SET status = 'queued', updated_at = ?
                WHERE status = 'running'
                  AND download_id IN (
                      SELECT id FROM anime_download WHERE status = 'running'
                  )
                """,
                (now,),
            )
            queued = connection.execute(
                """
                UPDATE anime_download
                SET status = 'queued',
                    error_message = '服务重启，任务重新排队',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now,),
            ).rowcount
            cancelled = connection.execute(
                """
                UPDATE anime_download
                SET status = 'cancelled', finished_at = ?, updated_at = ?
                WHERE status = 'cancel_requested'
                """,
                (now, now),
            ).rowcount
            connection.execute(
                """
                UPDATE anime_download_episode
                SET status = 'cancelled', finished_at = ?, updated_at = ?
                WHERE status IN ('pending', 'queued', 'running')
                  AND download_id IN (
                      SELECT id FROM anime_download
                      WHERE status = 'cancelled'
                  )
                """,
                (now, now),
            )
            return {
                "requeued": int(queued),
                "cancelled": int(cancelled),
            }
