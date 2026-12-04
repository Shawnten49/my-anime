from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


SCHEMA = """
CREATE TABLE IF NOT EXISTS series (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    folder_path TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    cover_name TEXT NOT NULL DEFAULT '',
    cover_source_path TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    episode_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY,
    series_id TEXT NOT NULL,
    title TEXT NOT NULL,
    episode_number REAL,
    sort_key TEXT NOT NULL,
    file_path TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    duration_seconds REAL,
    width INTEGER,
    height INTEGER,
    codec_name TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_episodes_series
    ON episodes(series_id, episode_number, sort_key);

CREATE TABLE IF NOT EXISTS favorites (
    series_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_favorites_created_at
    ON favorites(created_at DESC);
"""


@dataclass(frozen=True)
class LibraryQuery:
    favorites_only: bool = False
    text: str = ""
    page: int = 1
    page_size: int = 48
    tag_id: Optional[int] = None


@dataclass(frozen=True)
class LibraryPage:
    items: List[Dict[str, Any]]
    total: int
    page: int
    page_size: int

    @property
    def total_pages(self) -> int:
        return max(1, (self.total + self.page_size - 1) // self.page_size)


def _like_pattern(value: str) -> str:
    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{escaped}%"


class LibraryRepository:
    def __init__(self, database_path: Path):
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.database_path), timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(SCHEMA)
            self._migrate_episode_foreign_key(connection)

    @staticmethod
    def _migrate_episode_foreign_key(connection: sqlite3.Connection) -> None:
        foreign_keys = connection.execute(
            "PRAGMA foreign_key_list(episodes)"
        ).fetchall()
        if not foreign_keys:
            return
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "ALTER TABLE episodes RENAME TO episodes_foreign_key_legacy"
            )
            connection.execute("DROP INDEX IF EXISTS idx_episodes_series")
            connection.execute(
                """
                CREATE TABLE episodes (
                    id TEXT PRIMARY KEY,
                    series_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    episode_number REAL,
                    sort_key TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    duration_seconds REAL,
                    width INTEGER,
                    height INTEGER,
                    codec_name TEXT NOT NULL DEFAULT ''
                )
                """
            )
            connection.execute(
                """
                INSERT INTO episodes (
                    id, series_id, title, episode_number, sort_key,
                    file_path, relative_path, size_bytes, mtime_ns,
                    duration_seconds, width, height, codec_name
                )
                SELECT
                    id, series_id, title, episode_number, sort_key,
                    file_path, relative_path, size_bytes, mtime_ns,
                    duration_seconds, width, height, codec_name
                FROM episodes_foreign_key_legacy
                """
            )
            connection.execute("DROP TABLE episodes_foreign_key_legacy")
            connection.execute(
                """
                CREATE INDEX idx_episodes_series
                ON episodes(series_id, episode_number, sort_key)
                """
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    def replace_library(
        self,
        series_rows: Iterable[Dict[str, Any]],
        episode_rows: Iterable[Dict[str, Any]],
    ) -> None:
        with self._connect() as connection:
            connection.execute("DELETE FROM episodes")
            connection.execute("DELETE FROM series")
            connection.executemany(
                """
                INSERT INTO series (
                    id, title, folder_path, relative_path, description,
                    cover_name, cover_source_path, sort_order,
                    episode_count, updated_at
                ) VALUES (
                    :id, :title, :folder_path, :relative_path, :description,
                    :cover_name, :cover_source_path, :sort_order,
                    :episode_count, :updated_at
                )
                """,
                list(series_rows),
            )
            connection.executemany(
                """
                INSERT INTO episodes (
                    id, series_id, title, episode_number, sort_key,
                    file_path, relative_path, size_bytes, mtime_ns,
                    duration_seconds, width, height, codec_name
                ) VALUES (
                    :id, :series_id, :title, :episode_number, :sort_key,
                    :file_path, :relative_path, :size_bytes, :mtime_ns,
                    :duration_seconds, :width, :height, :codec_name
                )
                """,
                list(episode_rows),
            )

    def apply_library_changes(
        self,
        series_rows: Iterable[Dict[str, Any]],
        episode_rows: Iterable[Dict[str, Any]],
    ) -> None:
        series_values = list(series_rows)
        episode_values = list(episode_rows)
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO series (
                    id, title, folder_path, relative_path, description,
                    cover_name, cover_source_path, sort_order,
                    episode_count, updated_at
                ) VALUES (
                    :id, :title, :folder_path, :relative_path, :description,
                    :cover_name, :cover_source_path, :sort_order,
                    :episode_count, :updated_at
                )
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    folder_path = excluded.folder_path,
                    relative_path = excluded.relative_path,
                    description = excluded.description,
                    cover_name = excluded.cover_name,
                    cover_source_path = excluded.cover_source_path,
                    sort_order = excluded.sort_order,
                    episode_count = excluded.episode_count,
                    updated_at = excluded.updated_at
                """,
                series_values,
            )
            connection.executemany(
                """
                INSERT INTO episodes (
                    id, series_id, title, episode_number, sort_key,
                    file_path, relative_path, size_bytes, mtime_ns,
                    duration_seconds, width, height, codec_name
                ) VALUES (
                    :id, :series_id, :title, :episode_number, :sort_key,
                    :file_path, :relative_path, :size_bytes, :mtime_ns,
                    :duration_seconds, :width, :height, :codec_name
                )
                ON CONFLICT(id) DO UPDATE SET
                    series_id = excluded.series_id,
                    title = excluded.title,
                    episode_number = excluded.episode_number,
                    sort_key = excluded.sort_key,
                    file_path = excluded.file_path,
                    relative_path = excluded.relative_path,
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    duration_seconds = excluded.duration_seconds,
                    width = excluded.width,
                    height = excluded.height,
                    codec_name = excluded.codec_name
                """,
                episode_values,
            )
            connection.execute("CREATE TEMP TABLE desired_series_ids (id TEXT PRIMARY KEY)")
            connection.execute("CREATE TEMP TABLE desired_episode_ids (id TEXT PRIMARY KEY)")
            connection.executemany(
                "INSERT INTO desired_series_ids (id) VALUES (?)",
                [(row["id"],) for row in series_values],
            )
            connection.executemany(
                "INSERT INTO desired_episode_ids (id) VALUES (?)",
                [(row["id"],) for row in episode_values],
            )
            connection.execute(
                """
                DELETE FROM episodes
                WHERE id NOT IN (SELECT id FROM desired_episode_ids)
                """
            )
            connection.execute(
                """
                DELETE FROM series
                WHERE id NOT IN (SELECT id FROM desired_series_ids)
                """
            )

    def list_series(
        self,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM series
                ORDER BY sort_order ASC, title COLLATE NOCASE ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def browse_library(
        self,
        query: LibraryQuery,
        visible_levels: Optional[set[int]] = None,
        user_id: Optional[int] = None,
    ) -> LibraryPage:
        text = query.text.strip()
        page = max(1, int(query.page))
        page_size = max(1, min(100, int(query.page_size)))
        source = (
            "favorites JOIN series ON series.id = favorites.series_id"
            if query.favorites_only
            else "series"
        )
        conditions: List[str] = []
        parameters: List[Any] = []
        if text:
            pattern = _like_pattern(text)
            conditions.append(
                "(series.title LIKE ? ESCAPE '!' COLLATE NOCASE "
                "OR series.description LIKE ? ESCAPE '!' COLLATE NOCASE)"
            )
            parameters.extend((pattern, pattern))
        where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        order_clause = (
            "favorites.created_at DESC, series.title COLLATE NOCASE ASC, series.id ASC"
            if query.favorites_only
            else "series.sort_order ASC, series.title COLLATE NOCASE ASC, series.id ASC"
        )

        with self._connect() as connection:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM {source}{where_clause}",
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""
                SELECT series.*
                FROM {source}
                {where_clause}
                ORDER BY {order_clause}
                LIMIT ? OFFSET ?
                """,
                [*parameters, page_size, (page - 1) * page_size],
            ).fetchall()
        return LibraryPage(
            items=[dict(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_series(
        self,
        series_id: str,
        visible_levels: Optional[set[int]] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM series WHERE id = ?",
                (series_id,),
            ).fetchone()
        return dict(row) if row else None

    def is_favorite(
        self,
        series_id: str,
        user_id: Optional[int] = None,
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM favorites WHERE series_id = ?",
                (series_id,),
            ).fetchone()
        return row is not None

    def set_favorite(
        self,
        series_id: str,
        enabled: bool,
        user_id: Optional[int] = None,
    ) -> bool:
        with self._connect() as connection:
            if enabled:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO favorites (series_id, created_at)
                    VALUES (?, ?)
                    """,
                    (
                        series_id,
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    ),
                )
            else:
                connection.execute(
                    "DELETE FROM favorites WHERE series_id = ?",
                    (series_id,),
                )
        return enabled

    def list_favorite_series(
        self,
        user_id: Optional[int] = None,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT series.*
                FROM favorites
                JOIN series ON series.id = favorites.series_id
                ORDER BY favorites.created_at DESC, series.title COLLATE NOCASE ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def favorite_count(
        self,
        user_id: Optional[int] = None,
        visible_levels: Optional[set[int]] = None,
    ) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*)
                FROM favorites
                JOIN series ON series.id = favorites.series_id
                """
            ).fetchone()
        return int(row[0])

    def list_episodes(
        self,
        series_id: str,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM episodes
                WHERE series_id = ?
                ORDER BY
                    CASE WHEN episode_number IS NULL THEN 1 ELSE 0 END,
                    episode_number ASC,
                    sort_key ASC
                """,
                (series_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_episode(self, episode_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM episodes WHERE id = ?",
                (episode_id,),
            ).fetchone()
        return dict(row) if row else None

    def replace_episode_file(
        self,
        old_episode_id: str,
        new_row: Dict[str, Any],
    ) -> None:
        with self._connect() as connection:
            previous = connection.execute(
                "SELECT id FROM episodes WHERE id = ?",
                (old_episode_id,),
            ).fetchone()
            if not previous:
                raise ValueError("原集数记录不存在")
            conflict = connection.execute(
                "SELECT id FROM episodes WHERE id = ?",
                (new_row["id"],),
            ).fetchone()
            if conflict and new_row["id"] != old_episode_id:
                raise ValueError("替换后的集数 ID 已存在")
            connection.execute(
                """
                UPDATE episodes SET
                    id = :id,
                    series_id = :series_id,
                    title = :title,
                    episode_number = :episode_number,
                    sort_key = :sort_key,
                    file_path = :file_path,
                    relative_path = :relative_path,
                    size_bytes = :size_bytes,
                    mtime_ns = :mtime_ns,
                    duration_seconds = :duration_seconds,
                    width = :width,
                    height = :height,
                    codec_name = :codec_name
                WHERE id = :old_episode_id
                """,
                {**new_row, "old_episode_id": old_episode_id},
            )

    def media_metadata_cache(self) -> Dict[str, Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, size_bytes, mtime_ns, duration_seconds,
                       width, height, codec_name
                FROM episodes
                """
            ).fetchall()
        return {row["id"]: dict(row) for row in rows}

    def all_episodes(self) -> List[Dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM episodes").fetchall()
        return [dict(row) for row in rows]

    def counts(
        self,
        user_id: Optional[int] = None,
        visible_levels: Optional[set[int]] = None,
    ) -> Dict[str, int]:
        with self._connect() as connection:
            series_count = connection.execute(
                "SELECT COUNT(*) FROM series"
            ).fetchone()[0]
            episode_count = connection.execute(
                "SELECT COUNT(*) FROM episodes"
            ).fetchone()[0]
            favorite_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM favorites
                JOIN series ON series.id = favorites.series_id
                """
            ).fetchone()[0]
        return {
            "series": int(series_count),
            "episodes": int(episode_count),
            "favorites": int(favorite_count),
        }
