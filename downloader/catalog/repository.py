from __future__ import annotations

import sqlite3
import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlsplit

from downloader.core import normalize_page_url, normalize_tag_names, sanitize_filename
from downloader.models import (
    CatalogEpisode,
    CatalogSyncReport,
    EpisodeRecord,
    PlaylistItem,
    SeriesDownloadPlan,
)
from downloader.state import StateStore

from .integrity import orphan_report, validate_integrity
from .migration import MigrationReport, migrate_legacy_catalog
from .schema import SCHEMA_SQL, SCHEMA_VERSION


class CatalogError(RuntimeError):
    pass


class NotFirstEpisodeError(CatalogError):
    def __init__(self, input_id: int, first_url: str):
        self.input_id = input_id
        self.first_url = first_url
        super().__init__(
            f"视频 {input_id} 不是播放清单第一集。请从第一集开始下载：{first_url}"
        )


class IncompletePlaylistError(CatalogError):
    pass


VALID_STATUSES = {"pending", "downloading", "success", "failed"}
MEDIA_SUFFIXES = (".mp4", ".webm", ".mov", ".mkv", ".m4v")


def video_id_from_url(url: str) -> int:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host == "dm84.tv" or host.endswith(".dm84.tv"):
        match = re.match(
            r"^/p/\d+-\d+-(\d+)\.html$",
            parts.path,
            re.IGNORECASE,
        )
        if match:
            video_id = int(match.group(1))
            if video_id > 0:
                return video_id
        raise CatalogError(f"无法识别 dm84 播放地址: {url}")
    values = parse_qs(urlsplit(url).query).get("v") or []
    if not values:
        raise CatalogError(f"播放清单 URL 缺少 v 参数: {url}")
    try:
        video_id = int(values[0])
    except ValueError as exc:
        raise CatalogError(f"视频 ID 必须是整数: {values[0]}") from exc
    if video_id <= 0:
        raise CatalogError(f"视频 ID 必须大于 0: {video_id}")
    return video_id


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _source_site(url: str) -> str:
    return (urlsplit(url).netloc or "unknown").lower()


def _find_existing_media(base: Path) -> Optional[Path]:
    for suffix in MEDIA_SUFFIXES:
        path = Path(str(base) + suffix)
        if path.is_file() and path.stat().st_size > 0:
            return path
    return None


class SeriesCatalog:
    def __init__(
        self,
        path: Path,
        legacy_state_file: Optional[Path] = None,
    ):
        self.path = path.expanduser().resolve()
        self.legacy_state_file = (
            legacy_state_file.expanduser().resolve() if legacy_state_file else None
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migration_report = MigrationReport()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA journal_mode = WAL")
        return connection

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.executescript(SCHEMA_SQL)
            self._ensure_access_level_column(connection)
            connection.execute("BEGIN IMMEDIATE")
            self.migration_report = migrate_legacy_catalog(connection)
            validate_integrity(connection)
            self._backfill_download_history(connection)
            self._backfill_download_episodes(connection)
            self._reconcile_download_summaries(connection)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _ensure_access_level_column(connection: sqlite3.Connection) -> None:
        columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(anime_series)"
            ).fetchall()
        }
        if "access_level" not in columns:
            connection.execute(
                """
                ALTER TABLE anime_series
                ADD COLUMN access_level INTEGER NOT NULL DEFAULT 0
                CHECK (access_level IN (0, 1, 2))
                """
            )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_anime_series_access
            ON anime_series(active, access_level, id DESC)
            """
        )

    @staticmethod
    def _backfill_download_history(connection: sqlite3.Connection) -> None:
        existing = int(
            connection.execute(
                "SELECT COUNT(*) FROM anime_download"
            ).fetchone()[0]
        )
        if existing:
            return
        series_rows = connection.execute(
            "SELECT * FROM anime_series ORDER BY id"
        ).fetchall()
        for series in series_rows:
            episodes = connection.execute(
                """
                SELECT * FROM anime_episode
                WHERE series_id = ? AND active = 1
                ORDER BY sort_order, id
                """,
                (int(series["id"]),),
            ).fetchall()
            if not episodes:
                continue
            completed = sum(
                1
                for episode in episodes
                if episode["download_status"] == "success"
            )
            failed = sum(
                1
                for episode in episodes
                if episode["download_status"] == "failed"
            )
            if completed == 0:
                continue
            status = "success" if completed == len(episodes) else "partial"
            first = episodes[0]
            progress = round((completed / len(episodes)) * 100, 1)
            created_at = str(series["created_at"])
            finished_at = max(
                str(episode["updated_at"]) for episode in episodes
            )
            items = [
                {
                    "index": int(episode["sort_order"]),
                    "title": str(episode["title"]),
                    "url": str(episode["page_url"]),
                }
                for episode in episodes
            ]
            connection.execute(
                """
                INSERT INTO anime_download (
                    source_url, source_site, source_series_id,
                    series_database_id, download_mode, title, output_dir,
                    analysis_json, episode_count, completed_count,
                    failed_count, progress_percent, status, created_at,
                    started_at, finished_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(first["page_url"]),
                    str(series["source_site"]),
                    int(series["source_series_id"]),
                    int(series["id"]),
                    str(series["download_mode"]),
                    str(series["title"]),
                    str(series["storage_dir"]),
                    json.dumps(items, ensure_ascii=False),
                    len(episodes),
                    completed,
                    failed,
                    progress,
                    status,
                    created_at,
                    created_at,
                    finished_at,
                    finished_at,
                ),
            )

    @staticmethod
    def _backfill_download_episodes(connection: sqlite3.Connection) -> None:
        downloads = connection.execute(
            """
            SELECT d.*
            FROM anime_download AS d
            WHERE NOT EXISTS (
                SELECT 1 FROM anime_download_episode AS de
                WHERE de.download_id = d.id
            )
            ORDER BY d.id
            """
        ).fetchall()
        for download in downloads:
            try:
                items = json.loads(str(download["analysis_json"] or "[]"))
            except (TypeError, json.JSONDecodeError):
                items = []
            if not isinstance(items, list) or not items:
                continue
            series_id = download["series_database_id"]
            if series_id is None:
                series = connection.execute(
                    """
                    SELECT id FROM anime_series
                    WHERE source_series_id = ? AND download_mode = ?
                    ORDER BY active DESC, id DESC LIMIT 1
                    """,
                    (
                        int(download["source_series_id"]),
                        str(download["download_mode"]),
                    ),
                ).fetchone()
                series_id = int(series["id"]) if series else None
            for index, item in enumerate(items, start=1):
                episode_index = int(item.get("index") or index)
                page_url = str(item.get("url") or "")
                title = str(item.get("title") or f"第{episode_index}集")
                episode = None
                if series_id is not None:
                    episode = connection.execute(
                        """
                        SELECT * FROM anime_episode
                        WHERE series_id = ? AND sort_order = ?
                        ORDER BY active DESC, id LIMIT 1
                        """,
                        (int(series_id), episode_index),
                    ).fetchone()
                status = "pending"
                file_path = ""
                file_size = 0
                source_video_id = episode_index
                if episode is not None:
                    source_video_id = int(episode["source_video_id"])
                    file_path = str(episode["file_path"] or "")
                    file_size = int(episode["file_size_bytes"] or 0)
                    if episode["download_status"] == "success":
                        status = (
                            "success"
                            if file_path and Path(file_path).is_file()
                            else "failed"
                        )
                    elif episode["download_status"] == "failed":
                        status = "failed"
                if str(download["status"]) == "success" and status == "pending":
                    status = "success"
                finished_at = (
                    str(download["finished_at"] or "")
                    if status in {"success", "failed"}
                    else ""
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO anime_download_episode (
                        download_id, series_database_id, anime_episode_id,
                        source_video_id, episode_index, title, page_url,
                        file_path, file_size_bytes, downloaded_bytes,
                        progress_percent, status, finished_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(download["id"]),
                        series_id,
                        int(episode["id"]) if episode is not None else None,
                        source_video_id,
                        episode_index,
                        title,
                        page_url,
                        file_path,
                        file_size,
                        file_size if status == "success" else 0,
                        100.0 if status == "success" else 0.0,
                        status,
                        finished_at,
                        str(download["created_at"]),
                        str(download["updated_at"]),
                    ),
                )

    @staticmethod
    def _reconcile_download_summaries(connection: sqlite3.Connection) -> None:
        downloads = connection.execute(
            """
            SELECT d.id
            FROM anime_download AS d
            WHERE EXISTS (
                SELECT 1 FROM anime_download_episode AS de
                WHERE de.download_id = d.id
            )
            """
        ).fetchall()
        for download in downloads:
            rows = connection.execute(
                """
                SELECT status, COUNT(*) AS amount
                FROM anime_download_episode
                WHERE download_id = ?
                GROUP BY status
                """,
                (int(download["id"]),),
            ).fetchall()
            counts = {
                str(row["status"]): int(row["amount"])
                for row in rows
            }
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
            finished_at = (
                _now()
                if status in {"success", "partial", "failed", "cancelled"}
                else ""
            )
            connection.execute(
                """
                UPDATE anime_download
                SET status = ?, completed_count = ?, failed_count = ?,
                    progress_percent = ?, finished_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    completed,
                    failed,
                    progress,
                    finished_at,
                    _now(),
                    int(download["id"]),
                ),
            )

    def integrity_report(self) -> Dict[str, List[dict]]:
        connection = self._connect()
        try:
            return orphan_report(connection)
        finally:
            connection.close()

    def _series_by_public_key(
        self,
        connection: sqlite3.Connection,
        series_key: str,
    ) -> Optional[sqlite3.Row]:
        mode = "single" if series_key.startswith("single-") else "playlist"
        raw_id = series_key.split("-", 1)[1] if mode == "single" else series_key
        try:
            source_series_id = int(raw_id)
        except ValueError:
            return None
        return connection.execute(
            """
            SELECT * FROM anime_series
            WHERE source_series_id = ? AND download_mode = ?
            ORDER BY active DESC, id
            LIMIT 1
            """,
            (source_series_id, mode),
        ).fetchone()

    def _series_by_identity(
        self,
        connection: sqlite3.Connection,
        source_series_id: int,
        download_mode: str,
        source_site: Optional[str] = None,
    ) -> Optional[sqlite3.Row]:
        if source_site is None:
            return connection.execute(
                """
                SELECT * FROM anime_series
                WHERE source_series_id = ? AND download_mode = ?
                ORDER BY active DESC, id
                LIMIT 1
                """,
                (source_series_id, download_mode),
            ).fetchone()
        return connection.execute(
            """
            SELECT * FROM anime_series
            WHERE source_site = ? AND source_series_id = ?
              AND download_mode = ?
            LIMIT 1
            """,
            (source_site, source_series_id, download_mode),
        ).fetchone()

    def _episode_select(self) -> str:
        return """
            SELECT
                e.id AS catalog_key,
                e.source_video_id AS id,
                s.id AS series_database_id,
                s.source_series_id AS series_id,
                COALESCE((
                    SELECT previous.source_video_id
                    FROM anime_episode AS previous
                    WHERE previous.series_id = e.series_id
                      AND previous.active = 1
                      AND previous.sort_order < e.sort_order
                    ORDER BY previous.sort_order DESC
                    LIMIT 1
                ), 0) AS previous_id,
                COALESCE((
                    SELECT following.source_video_id
                    FROM anime_episode AS following
                    WHERE following.series_id = e.series_id
                      AND following.active = 1
                      AND following.sort_order > e.sort_order
                    ORDER BY following.sort_order
                    LIMIT 1
                ), 0) AS next_id,
                s.storage_dir AS download_dir,
                e.title,
                e.file_size_bytes,
                e.episode_number AS episode_index,
                e.sort_order,
                e.page_url AS url,
                e.download_status AS status,
                e.file_path AS output_file,
                e.media_url,
                e.download_engine AS engine,
                e.attempts,
                e.last_error,
                s.download_mode,
                e.active,
                e.created_at,
                e.updated_at
            FROM anime_episode AS e
            JOIN anime_series AS s ON s.id = e.series_id
        """

    def _row_to_episode(self, row: sqlite3.Row) -> CatalogEpisode:
        return CatalogEpisode(
            catalog_key=int(row["catalog_key"]),
            id=int(row["id"]),
            series_id=int(row["series_id"]),
            series_database_id=int(row["series_database_id"]),
            previous_id=int(row["previous_id"]),
            next_id=int(row["next_id"]),
            download_dir=str(row["download_dir"]),
            title=str(row["title"]),
            file_size_bytes=int(row["file_size_bytes"]),
            episode_index=int(row["episode_index"]),
            sort_order=int(row["sort_order"]),
            url=str(row["url"]),
            status=str(row["status"]),
            output_file=str(row["output_file"]),
            media_url=str(row["media_url"]),
            engine=str(row["engine"]),
            attempts=int(row["attempts"]),
            last_error=str(row["last_error"]),
            download_mode=str(row["download_mode"]),
            active=bool(row["active"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def get(
        self,
        video_id: int,
        series_id: Optional[int] = None,
        download_mode: Optional[str] = None,
    ) -> Optional[CatalogEpisode]:
        connection = self._connect()
        try:
            where = ["e.source_video_id = ?"]
            parameters: List[object] = [video_id]
            if series_id is not None:
                where.append("s.source_series_id = ?")
                parameters.append(series_id)
            if download_mode is not None:
                where.append("s.download_mode = ?")
                parameters.append(download_mode)
            row = connection.execute(
                self._episode_select()
                + " WHERE "
                + " AND ".join(where)
                + """
                  ORDER BY CASE WHEN s.download_mode = 'playlist' THEN 0 ELSE 1 END,
                           e.active DESC, e.id
                  LIMIT 1
                """,
                parameters,
            ).fetchone()
            return self._row_to_episode(row) if row else None
        finally:
            connection.close()

    def inspect_start(
        self,
        input_url: str,
        source_series_id: Optional[int] = None,
    ) -> Optional[CatalogEpisode]:
        input_id = video_id_from_url(input_url)
        episode = self.get(
            input_id,
            series_id=source_series_id,
            download_mode="playlist",
        )
        if episode is None:
            return None
        episodes = self.active_episodes(episode.series_id, "playlist")
        if episodes and episodes[0].id != input_id:
            raise NotFirstEpisodeError(input_id, episodes[0].url)
        return episode

    def active_episodes(
        self,
        series_id: int,
        download_mode: str = "playlist",
    ) -> List[CatalogEpisode]:
        connection = self._connect()
        try:
            rows = connection.execute(
                self._episode_select()
                + """
                  WHERE s.source_series_id = ? AND s.download_mode = ?
                    AND e.active = 1
                  ORDER BY e.sort_order
                """,
                (series_id, download_mode),
            ).fetchall()
            return [self._row_to_episode(row) for row in rows]
        finally:
            connection.close()

    def replace_series_tags(
        self,
        series_key: str,
        tags: List[str],
    ) -> List[str]:
        normalized_tags = normalize_tag_names(tags)
        connection = self._connect()
        try:
            series = self._series_by_public_key(connection, series_key)
            if series is None:
                raise CatalogError(f"动漫系列不存在: {series_key}")
            connection.execute("BEGIN IMMEDIATE")
            tag_ids = []
            now = _now()
            for tag_name in normalized_tags:
                connection.execute(
                    """
                    INSERT INTO anime_tag(tag_name, created_at)
                    VALUES (?, ?)
                    ON CONFLICT(tag_name) DO NOTHING
                    """,
                    (tag_name, now),
                )
                row = connection.execute(
                    "SELECT id FROM anime_tag WHERE tag_name = ? COLLATE NOCASE",
                    (tag_name,),
                ).fetchone()
                if row:
                    tag_ids.append(int(row["id"]))
            connection.execute(
                "DELETE FROM anime_series_tag WHERE series_id = ?",
                (int(series["id"]),),
            )
            connection.executemany(
                """
                INSERT OR IGNORE INTO anime_series_tag(series_id, tag_id)
                VALUES (?, ?)
                """,
                [(int(series["id"]), tag_id) for tag_id in tag_ids],
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return self.get_series_tags(series_key)

    def get_series_tags(self, series_key: str) -> List[str]:
        connection = self._connect()
        try:
            series = self._series_by_public_key(connection, series_key)
            if series is None:
                return []
            rows = connection.execute(
                """
                SELECT t.tag_name
                FROM anime_series_tag AS st
                JOIN anime_tag AS t ON t.id = st.tag_id
                WHERE st.series_id = ?
                ORDER BY t.tag_name COLLATE NOCASE
                """,
                (int(series["id"]),),
            ).fetchall()
            return [str(row["tag_name"]) for row in rows]
        finally:
            connection.close()

    def cleanup_unused_tags(self) -> int:
        connection = self._connect()
        try:
            cursor = connection.execute(
                """
                DELETE FROM anime_tag
                WHERE id NOT IN (
                    SELECT DISTINCT tag_id FROM anime_series_tag
                )
                """
            )
            connection.commit()
            return int(cursor.rowcount)
        finally:
            connection.close()

    def _upsert_series(
        self,
        connection: sqlite3.Connection,
        *,
        source_site: str,
        source_series_id: int,
        download_mode: str,
        title: str,
        storage_dir: Path,
        episode_count: int,
        now: str,
    ) -> int:
        title = unicodedata.normalize("NFC", title)
        connection.execute(
            """
            INSERT INTO anime_series (
                source_site, source_series_id, download_mode, title,
                storage_dir, episode_count, sort_order, active,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(source_site, source_series_id, download_mode)
            DO UPDATE SET
                title = excluded.title,
                storage_dir = excluded.storage_dir,
                episode_count = excluded.episode_count,
                sort_order = excluded.sort_order,
                active = 1,
                updated_at = excluded.updated_at
            """,
            (
                source_site,
                source_series_id,
                download_mode,
                title,
                str(storage_dir.resolve()),
                episode_count,
                source_series_id,
                now,
                now,
            ),
        )
        row = connection.execute(
            """
            SELECT id FROM anime_series
            WHERE source_site = ? AND source_series_id = ?
              AND download_mode = ?
            """,
            (source_site, source_series_id, download_mode),
        ).fetchone()
        if row is None:
            raise CatalogError("动漫系列写入后无法读取")
        return int(row["id"])

    def prepare(
        self,
        input_url: str,
        playlist_items: List[PlaylistItem],
        series_name: str,
        output_root: Path,
        declared_count: int = 0,
        force: bool = False,
        source_series_id: Optional[int] = None,
    ) -> SeriesDownloadPlan:
        if not playlist_items:
            raise IncompletePlaylistError("页面没有可用的下载清单")
        if declared_count > 0 and len(playlist_items) < declared_count:
            raise IncompletePlaylistError(
                f"播放清单尚未完整加载：页面声明 {declared_count} 项，实际取得 "
                f"{len(playlist_items)} 项"
            )

        normalized_items = []
        seen_ids = set()
        seen_urls = set()
        for position, item in enumerate(playlist_items, start=1):
            video_id = video_id_from_url(item.url)
            if video_id in seen_ids:
                raise IncompletePlaylistError(f"播放清单包含重复视频 ID: {video_id}")
            if item.url in seen_urls:
                raise IncompletePlaylistError(f"播放清单包含重复 URL: {item.url}")
            seen_ids.add(video_id)
            seen_urls.add(item.url)
            normalized_items.append(
                {
                    "id": video_id,
                    "url": item.url,
                    "title": sanitize_filename(
                        item.label,
                        fallback=f"{position:02d}话",
                        max_length=120,
                    ),
                }
            )

        input_id = video_id_from_url(input_url)
        first_episode_id = normalized_items[0]["id"]
        if input_id != first_episode_id:
            raise NotFirstEpisodeError(input_id, normalized_items[0]["url"])
        series_external_id = source_series_id or first_episode_id

        safe_series_name = sanitize_filename(
            series_name,
            fallback=f"系列-{series_external_id}",
            max_length=100,
        )
        download_dir = output_root.expanduser().resolve() / safe_series_name
        download_dir.mkdir(parents=True, exist_ok=True)
        source_site = _source_site(normalized_items[0]["url"])
        legacy_records = self._legacy_state_records()
        now = _now()
        report = CatalogSyncReport()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            internal_series_id = self._upsert_series(
                connection,
                source_site=source_site,
                source_series_id=int(series_external_id),
                download_mode="playlist",
                title=safe_series_name,
                storage_dir=download_dir,
                episode_count=len(normalized_items),
                now=now,
            )
            existing_rows = connection.execute(
                "SELECT * FROM anime_episode WHERE series_id = ?",
                (internal_series_id,),
            ).fetchall()
            existing_by_source = {
                int(row["source_video_id"]): row for row in existing_rows
            }
            previous_active_ids = {
                int(row["source_video_id"])
                for row in existing_rows
                if int(row["active"])
            }
            connection.execute(
                "UPDATE anime_episode SET active = 0, updated_at = ? WHERE series_id = ?",
                (now, internal_series_id),
            )

            for index, item in enumerate(normalized_items, start=1):
                video_id = int(item["id"])
                title = str(item["title"])
                output_base = download_dir / f"{index:02d}-{title}"
                existing = existing_by_source.get(video_id)
                legacy = legacy_records.get(str(item["url"]))
                created_at = str(existing["created_at"]) if existing else now
                attempts = int(existing["attempts"]) if existing else 0
                media_url = str(existing["media_url"]) if existing else ""
                engine = str(existing["download_engine"]) if existing else ""
                last_error = str(existing["last_error"]) if existing else ""
                status = str(existing["download_status"]) if existing else "pending"
                output_file = str(existing["file_path"]) if existing else ""
                file_size_bytes = int(existing["file_size_bytes"]) if existing else 0

                if existing is None and legacy is not None:
                    legacy_file = legacy.existing_file()
                    if legacy.status == "success" and legacy_file is not None:
                        status = "success"
                        output_file = str(legacy_file.resolve())
                        file_size_bytes = legacy_file.stat().st_size
                        media_url = legacy.media_url
                        engine = legacy.engine
                        last_error = ""
                        attempts = legacy.attempts
                        report.legacy_imported += 1

                if force:
                    status = "pending"
                    output_file = ""
                    file_size_bytes = 0
                    attempts = 0
                    last_error = ""

                completed_path = Path(output_file) if output_file else None
                if (
                    completed_path is None
                    or not completed_path.is_file()
                    or completed_path.stat().st_size <= 0
                ):
                    completed_path = _find_existing_media(output_base)

                if status == "downloading":
                    status = "pending"
                    output_file = ""
                    file_size_bytes = 0
                    last_error = "上次运行在下载中中断"
                elif status == "success":
                    if completed_path is None:
                        status = "pending"
                        output_file = ""
                        file_size_bytes = 0
                    else:
                        desired = Path(str(output_base) + completed_path.suffix)
                        if completed_path.resolve() != desired.resolve():
                            if desired.exists():
                                completed_path = desired
                            else:
                                completed_path.replace(desired)
                                completed_path = desired
                        output_file = str(completed_path.resolve())
                        file_size_bytes = completed_path.stat().st_size
                elif completed_path is not None and not force:
                    status = "success"
                    output_file = str(completed_path.resolve())
                    file_size_bytes = completed_path.stat().st_size
                    last_error = ""

                connection.execute(
                    """
                    INSERT INTO anime_episode (
                        series_id, source_video_id, episode_number, sort_order,
                        title, page_url, media_url, file_path, file_size_bytes,
                        download_status, download_engine, attempts, last_error,
                        active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    ON CONFLICT(series_id, source_video_id) DO UPDATE SET
                        episode_number = excluded.episode_number,
                        sort_order = excluded.sort_order,
                        title = excluded.title,
                        page_url = excluded.page_url,
                        media_url = excluded.media_url,
                        file_path = excluded.file_path,
                        file_size_bytes = excluded.file_size_bytes,
                        download_status = excluded.download_status,
                        download_engine = excluded.download_engine,
                        attempts = excluded.attempts,
                        last_error = excluded.last_error,
                        active = 1,
                        updated_at = excluded.updated_at
                    """,
                    (
                        internal_series_id,
                        video_id,
                        index,
                        index,
                        title,
                        str(item["url"]),
                        media_url,
                        output_file,
                        file_size_bytes,
                        status,
                        engine,
                        attempts,
                        last_error,
                        created_at,
                        now,
                    ),
                )
                if existing is None:
                    report.added += 1
                else:
                    report.updated += 1

            report.deactivated = len(previous_active_ids - seen_ids)
            connection.execute(
                "UPDATE anime_series SET episode_count = ?, updated_at = ? WHERE id = ?",
                (len(normalized_items), now, internal_series_id),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

        episodes = self.active_episodes(int(series_external_id), "playlist")
        self._validate_chain(int(series_external_id), episodes)
        return SeriesDownloadPlan(
            series_id=int(series_external_id),
            series_name=safe_series_name,
            download_dir=download_dir,
            episodes=episodes,
            sync_report=report,
        )

    def prepare_single(
        self,
        input_url: str,
        page_title: str,
        output_root: Path,
        series_name: str = "",
        force: bool = False,
    ) -> SeriesDownloadPlan:
        video_id = video_id_from_url(input_url)
        input_url = normalize_page_url(input_url)
        safe_title = sanitize_filename(
            page_title,
            fallback=f"单页视频-{video_id}",
            max_length=120,
        )
        folder_title = sanitize_filename(
            series_name or safe_title,
            fallback=str(video_id),
            max_length=100,
        )
        download_dir = (
            output_root.expanduser().resolve()
            / "单页视频"
            / f"{video_id}-{folder_title}"
        )
        download_dir.mkdir(parents=True, exist_ok=True)
        output_base = download_dir / f"{video_id}-{safe_title}"
        now = _now()
        source_site = _source_site(input_url)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            internal_series_id = self._upsert_series(
                connection,
                source_site=source_site,
                source_series_id=video_id,
                download_mode="single",
                title=safe_title,
                storage_dir=download_dir,
                episode_count=1,
                now=now,
            )
            existing = connection.execute(
                """
                SELECT * FROM anime_episode
                WHERE series_id = ? AND source_video_id = ?
                """,
                (internal_series_id, video_id),
            ).fetchone()
            created_at = str(existing["created_at"]) if existing else now
            status = str(existing["download_status"]) if existing else "pending"
            output_file = str(existing["file_path"]) if existing else ""
            file_size_bytes = int(existing["file_size_bytes"]) if existing else 0
            media_url = str(existing["media_url"]) if existing else ""
            engine = str(existing["download_engine"]) if existing else ""
            attempts = int(existing["attempts"]) if existing else 0
            last_error = str(existing["last_error"]) if existing else ""

            if force:
                status = "pending"
                output_file = ""
                file_size_bytes = 0
                attempts = 0
                last_error = ""
            elif status == "downloading":
                status = "pending"
                output_file = ""
                file_size_bytes = 0
                last_error = "上次运行在下载中中断"

            completed_path = Path(output_file) if output_file else None
            if (
                completed_path is None
                or not completed_path.is_file()
                or completed_path.stat().st_size <= 0
            ):
                completed_path = _find_existing_media(output_base)
            if status == "success":
                if completed_path is None:
                    status = "pending"
                    output_file = ""
                    file_size_bytes = 0
                else:
                    desired = Path(str(output_base) + completed_path.suffix)
                    if completed_path.resolve() != desired.resolve():
                        if desired.exists():
                            completed_path = desired
                        else:
                            completed_path.replace(desired)
                            completed_path = desired
                    output_file = str(completed_path.resolve())
                    file_size_bytes = completed_path.stat().st_size
            elif completed_path is not None and not force:
                status = "success"
                output_file = str(completed_path.resolve())
                file_size_bytes = completed_path.stat().st_size
                last_error = ""

            connection.execute(
                """
                INSERT INTO anime_episode (
                    series_id, source_video_id, episode_number, sort_order,
                    title, page_url, media_url, file_path, file_size_bytes,
                    download_status, download_engine, attempts, last_error,
                    active, created_at, updated_at
                ) VALUES (?, ?, 1, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(series_id, source_video_id) DO UPDATE SET
                    title = excluded.title,
                    page_url = excluded.page_url,
                    media_url = excluded.media_url,
                    file_path = excluded.file_path,
                    file_size_bytes = excluded.file_size_bytes,
                    download_status = excluded.download_status,
                    download_engine = excluded.download_engine,
                    attempts = excluded.attempts,
                    last_error = excluded.last_error,
                    active = 1,
                    updated_at = excluded.updated_at
                """,
                (
                    internal_series_id,
                    video_id,
                    safe_title,
                    input_url,
                    media_url,
                    output_file,
                    file_size_bytes,
                    status,
                    engine,
                    attempts,
                    last_error,
                    created_at,
                    now,
                ),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        episode = self.get(video_id, series_id=video_id, download_mode="single")
        if episode is None:
            raise CatalogError(f"无法读取单页视频 {video_id} 的清单记录")
        return SeriesDownloadPlan(
            series_id=video_id,
            series_name=f"单页视频/{video_id}-{folder_title}",
            download_dir=download_dir,
            episodes=[episode],
        )

    def _legacy_state_records(self):
        if not self.legacy_state_file or not self.legacy_state_file.is_file():
            return {}
        store = StateStore(self.legacy_state_file)
        records = store.data.get("records") or {}
        if not isinstance(records, dict):
            return {}
        return {
            url: EpisodeRecord.from_dict(value)
            for url, value in records.items()
            if isinstance(value, dict)
        }

    def _validate_chain(
        self,
        series_id: int,
        episodes: List[CatalogEpisode],
    ) -> None:
        if not episodes:
            raise IncompletePlaylistError("数据库中没有活动清单")
        for expected_index, episode in enumerate(episodes, start=1):
            if episode.series_id != series_id:
                raise CatalogError(f"视频 {episode.id} 的系列 ID 不一致")
            if episode.sort_order != expected_index:
                raise CatalogError(f"视频 {episode.id} 的播放顺序不连续")
            expected_previous = episodes[expected_index - 2].id if expected_index > 1 else 0
            expected_next = (
                episodes[expected_index].id
                if expected_index < len(episodes)
                else 0
            )
            if episode.previous_id != expected_previous:
                raise CatalogError(f"视频 {episode.id} 的上一集 ID 不正确")
            if episode.next_id != expected_next:
                raise CatalogError(f"视频 {episode.id} 的下一集 ID 不正确")

    def record(
        self,
        video_id: int,
        status: str,
        series_id: Optional[int] = None,
        download_mode: str = "playlist",
        *,
        attempts: Optional[int] = None,
        media_url: Optional[str] = None,
        output_file: Optional[Path] = None,
        file_size_bytes: Optional[int] = None,
        engine: Optional[str] = None,
        last_error: Optional[str] = None,
    ) -> CatalogEpisode:
        if status not in VALID_STATUSES:
            raise ValueError(f"未知下载状态: {status}")
        updates = {
            "download_status": status,
            "updated_at": _now(),
        }
        if attempts is not None:
            updates["attempts"] = int(attempts)
        if media_url is not None:
            updates["media_url"] = media_url
        if output_file is not None:
            resolved = output_file.expanduser().resolve()
            updates["file_path"] = str(resolved)
            if file_size_bytes is None and resolved.is_file():
                file_size_bytes = resolved.stat().st_size
        if file_size_bytes is not None:
            updates["file_size_bytes"] = max(0, int(file_size_bytes))
        if engine is not None:
            updates["download_engine"] = engine
        if last_error is not None:
            updates["last_error"] = last_error

        connection = self._connect()
        try:
            series = self._series_by_identity(
                connection,
                int(series_id if series_id is not None else video_id),
                download_mode,
            )
            if series is None:
                raise CatalogError(f"动漫系列不存在: {series_id}/{download_mode}")
            assignments = ", ".join(f"{column} = ?" for column in updates)
            cursor = connection.execute(
                f"""
                UPDATE anime_episode
                SET {assignments}
                WHERE series_id = ? AND source_video_id = ?
                """,
                (*updates.values(), int(series["id"]), video_id),
            )
            if cursor.rowcount != 1:
                raise CatalogError(
                    f"数据库中没有视频 {video_id} 在系列 {series_id}/"
                    f"{download_mode} 中的集数记录"
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        episode = self.get(
            video_id,
            series_id=series_id,
            download_mode=download_mode,
        )
        if episode is None:
            raise CatalogError(f"无法读取视频 {video_id} 的清单记录")
        return episode

    def series_roots(self) -> List[Dict[str, Any]]:
        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT s.id AS series_database_id, s.source_series_id,
                       s.download_mode, s.title, e.page_url AS url
                FROM anime_series AS s
                JOIN anime_episode AS e
                  ON e.series_id = s.id AND e.active = 1
                WHERE s.active = 1
                  AND e.sort_order = (
                      SELECT MIN(e2.sort_order)
                      FROM anime_episode AS e2
                      WHERE e2.series_id = s.id AND e2.active = 1
                  )
                ORDER BY s.download_mode, s.source_series_id
                """
            ).fetchall()
            return [
                {
                    "series_key": (
                        f"single-{int(row['source_series_id'])}"
                        if row["download_mode"] == "single"
                        else str(int(row["source_series_id"]))
                    ),
                    "url": str(row["url"]),
                    "title": str(row["title"]),
                    "series_database_id": int(row["series_database_id"]),
                }
                for row in rows
            ]
        finally:
            connection.close()

    def series_for_storage_dir(self, storage_dir: Path) -> Optional[Dict[str, Any]]:
        resolved = storage_dir.expanduser().resolve()
        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT id, source_series_id, download_mode, title, storage_dir,
                       episode_count, active
                FROM anime_series
                ORDER BY active DESC, id
                """
            ).fetchall()
            for row in rows:
                try:
                    candidate = Path(str(row["storage_dir"])).expanduser().resolve()
                except OSError:
                    continue
                if candidate == resolved:
                    return dict(row)
            return None
        finally:
            connection.close()

    def replace_history_series(
        self,
        *,
        series_name: str,
        storage_dir: Path,
        episodes: List[Dict[str, Any]],
        source_site: str = "hanime1.me",
    ) -> Dict[str, int]:
        if not episodes:
            return {"inserted": 0, "updated": 0, "deactivated": 0}
        first_id = int(episodes[0]["source_video_id"])
        now = _now()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            internal_series_id = self._upsert_series(
                connection,
                source_site=source_site,
                source_series_id=first_id,
                download_mode="playlist",
                title=series_name,
                storage_dir=storage_dir,
                episode_count=len(episodes),
                now=now,
            )
            existing_ids = {
                int(row["source_video_id"])
                for row in connection.execute(
                    """
                    SELECT source_video_id FROM anime_episode
                    WHERE series_id = ?
                    """,
                    (internal_series_id,),
                ).fetchall()
            }
            connection.execute(
                "UPDATE anime_episode SET active = 0, updated_at = ? WHERE series_id = ?",
                (now, internal_series_id),
            )
            for index, item in enumerate(episodes, start=1):
                connection.execute(
                    """
                    INSERT INTO anime_episode (
                        series_id, source_video_id, episode_number, sort_order,
                        title, page_url, media_url, file_path, file_size_bytes,
                        download_status, download_engine, attempts, last_error,
                        active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, 'success', 'legacy',
                              0, '', 1, ?, ?)
                    ON CONFLICT(series_id, source_video_id) DO UPDATE SET
                        episode_number = excluded.episode_number,
                        sort_order = excluded.sort_order,
                        title = excluded.title,
                        page_url = excluded.page_url,
                        file_path = excluded.file_path,
                        file_size_bytes = excluded.file_size_bytes,
                        download_status = 'success',
                        download_engine = 'legacy',
                        last_error = '',
                        active = 1,
                        updated_at = excluded.updated_at
                    """,
                    (
                        internal_series_id,
                        int(item["source_video_id"]),
                        int(item.get("episode_number") or index),
                        index,
                        str(item["title"]),
                        str(item["page_url"]),
                        str(item["file_path"]),
                        int(item["file_size_bytes"]),
                        str(item.get("created_at") or now),
                        now,
                    ),
                )
            connection.execute(
                "UPDATE anime_series SET episode_count = ?, updated_at = ? WHERE id = ?",
                (len(episodes), now, internal_series_id),
            )
            connection.commit()
            current_ids = {int(item["source_video_id"]) for item in episodes}
            return {
                "inserted": len(current_ids - existing_ids),
                "updated": len(current_ids & existing_ids),
                "deactivated": len(existing_ids - current_ids),
            }
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def delete_series(self, series_key: str) -> bool:
        connection = self._connect()
        try:
            series = self._series_by_public_key(connection, series_key)
            if series is None:
                return False
            internal_id = int(series["id"])
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM anime_series_tag WHERE series_id = ?",
                (internal_id,),
            )
            connection.execute(
                "DELETE FROM anime_episode WHERE series_id = ?",
                (internal_id,),
            )
            connection.execute(
                "DELETE FROM anime_series WHERE id = ?",
                (internal_id,),
            )
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
