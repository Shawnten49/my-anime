from __future__ import annotations

import json
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from downloader.catalog import SeriesCatalog

from app.config import LibraryConfig
from app.repositories.site_repository import (
    LibraryPage,
    LibraryQuery,
    LibraryRepository,
    _like_pattern,
)


SITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_favorites (
    series_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_series_alias (
    legacy_id TEXT PRIMARY KEY,
    series_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_episode_alias (
    legacy_id TEXT PRIMARY KEY,
    episode_key TEXT NOT NULL,
    series_id TEXT NOT NULL,
    video_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog_episode_meta (
    episode_key TEXT PRIMARY KEY,
    series_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    duration_seconds REAL,
    width INTEGER,
    height INTEGER,
    codec_name TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_catalog_episode_meta_series
    ON catalog_episode_meta(series_id, video_id);

"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _path_key(path: Path) -> str:
    return unicodedata.normalize("NFC", str(path.resolve()))


class CatalogLibraryRepository:
    """Read-only catalog view plus local site metadata and favorites."""

    catalog_mode = True
    preserve_episode_identity = True

    def __init__(self, config: LibraryConfig):
        self.config = config
        self.catalog_path = config.catalog_path
        self.site_database_path = config.database_path

    def _catalog_connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.catalog_path), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def _site_connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.site_database_path), timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        self.site_database_path.parent.mkdir(parents=True, exist_ok=True)
        SeriesCatalog(
            self.catalog_path,
            legacy_state_file=self.config.legacy_state_path,
        )
        with self._site_connect() as connection:
            connection.executescript(SITE_SCHEMA)
            LibraryRepository._migrate_episode_foreign_key(connection)
        self._migrate_legacy_metadata()
        self._migrate_cover_overrides()

    def _migrate_cover_overrides(self) -> None:
        with self._site_connect() as connection:
            table = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'catalog_cover_override'
                """
            ).fetchone()
            if not table:
                return
            rows = connection.execute(
                "SELECT * FROM catalog_cover_override"
            ).fetchall()
        for row in rows:
            series_id = str(row["series_id"])
            mode = "single" if series_id.startswith("single-") else "playlist"
            raw_id = series_id.split("-", 1)[1] if mode == "single" else series_id
            try:
                source_series_id = int(raw_id)
            except ValueError:
                continue
            with self._catalog_connect() as catalog:
                catalog.execute(
                    """
                    UPDATE anime_series
                    SET thumbnail_path = ?, thumbnail_episode_id = ?,
                        thumbnail_timestamp_seconds = ?,
                        thumbnail_revision = ?, updated_at = ?
                    WHERE source_series_id = ? AND download_mode = ?
                    """,
                    (
                        str(row["cover_path"]),
                        str(row["source_episode_key"]),
                        float(row["timestamp_seconds"]),
                        int(row["revision"]),
                        _now(),
                        source_series_id,
                        mode,
                    ),
                )
        with self._site_connect() as connection:
            connection.execute("DROP TABLE catalog_cover_override")

    def _migrate_legacy_metadata(self) -> None:
        with self._site_connect() as connection:
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "series" not in tables:
                return
            catalog_rows = self._series_rows_by_directory()
            old_series = connection.execute(
                "SELECT id, folder_path FROM series"
            ).fetchall()
            for row in old_series:
                folder = Path(str(row["folder_path"])).expanduser().resolve()
                series = catalog_rows.get(_path_key(folder))
                if not series:
                    continue
                connection.execute(
                    """
                    INSERT OR IGNORE INTO catalog_series_alias (legacy_id, series_id)
                    VALUES (?, ?)
                    """,
                    (str(row["id"]), str(series["series_id"])),
                )
            if "favorites" in tables:
                favorite_rows = connection.execute(
                    """
                    SELECT favorites.series_id, favorites.created_at,
                           series.folder_path
                    FROM favorites
                    JOIN series ON series.id = favorites.series_id
                    """
                ).fetchall()
                for row in favorite_rows:
                    folder = Path(str(row["folder_path"])).expanduser().resolve()
                    series = catalog_rows.get(_path_key(folder))
                    if series:
                        connection.execute(
                            """
                            INSERT OR IGNORE INTO catalog_favorites (
                                series_id, created_at
                            ) VALUES (?, ?)
                            """,
                            (str(series["series_id"]), str(row["created_at"])),
                        )
            if "episodes" in tables:
                old_episodes = connection.execute(
                    """
                    SELECT episodes.id, episodes.series_id,
                           episodes.episode_number, episodes.relative_path,
                           series.folder_path
                    FROM episodes
                    JOIN series ON series.id = episodes.series_id
                    """
                ).fetchall()
                catalog_by_series = {}
                for episode in self._catalog_rows(download_mode="playlist"):
                    catalog_by_series.setdefault(
                        str(episode["series_id"]), []
                    ).append(episode)
                for row in old_episodes:
                    folder = Path(str(row["folder_path"])).expanduser().resolve()
                    series = catalog_rows.get(_path_key(folder))
                    if not series:
                        continue
                    candidates = catalog_by_series.get(str(series["series_id"]), [])
                    old_name = Path(str(row["relative_path"])).name
                    matched = next(
                        (
                            episode
                            for episode in candidates
                            if Path(str(episode["output_file"])).name == old_name
                        ),
                        None,
                    )
                    if matched is None and row["episode_number"] is not None:
                        matched = next(
                            (
                                episode
                                for episode in candidates
                                if int(episode["episode_index"])
                                == int(row["episode_number"])
                            ),
                            None,
                        )
                    if matched is None:
                        continue
                    connection.execute(
                        """
                        INSERT OR REPLACE INTO catalog_episode_alias (
                            legacy_id, episode_key, series_id, video_id
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            str(row["id"]),
                            f"{series['series_id']}-{matched['id']}",
                            str(series["series_id"]),
                            str(matched["id"]),
                        ),
                    )

    def _series_rows_by_directory(self) -> Dict[str, Dict[str, Any]]:
        result = {}
        for series in self._build_series_rows(include_unavailable=True):
            result[_path_key(Path(series["folder_path"]))] = {
                "series_id": series["id"],
                "title": series["title"],
            }
        return result

    def _catalog_rows(
        self,
        series_id: Optional[int] = None,
        download_mode: Optional[str] = None,
        internal_series_id: Optional[int] = None,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        query = """
            SELECT
                s.id AS series_database_id,
                s.source_series_id,
                s.source_series_id AS series_id,
                s.download_mode,
                s.title AS series_title,
                s.description,
                s.storage_dir AS download_dir,
                s.thumbnail_path,
                s.thumbnail_episode_id,
                s.thumbnail_timestamp_seconds,
                s.thumbnail_revision,
                s.episode_count,
                s.sort_order,
                s.access_level,
                e.id AS catalog_key,
                e.source_video_id AS id,
                e.episode_number,
                e.sort_order AS episode_index,
                e.title,
                e.page_url AS url,
                e.media_url,
                e.file_path AS output_file,
                e.file_size_bytes,
                e.download_status AS status,
                e.download_engine AS engine,
                e.attempts,
                e.last_error,
                e.active,
                e.created_at,
                e.updated_at
            FROM anime_series AS s
            JOIN anime_episode AS e ON e.series_id = s.id
            WHERE s.active = 1 AND e.active = 1
        """
        parameters: List[Any] = []
        if internal_series_id is not None:
            query += " AND s.id = ?"
            parameters.append(internal_series_id)
        if series_id is not None:
            query += " AND s.source_series_id = ?"
            parameters.append(series_id)
        if download_mode is not None:
            query += " AND s.download_mode = ?"
            parameters.append(download_mode)
        if visible_levels is not None:
            levels = sorted(int(level) for level in visible_levels)
            placeholders = ", ".join("?" for _ in levels)
            query += f" AND s.access_level IN ({placeholders})"
            parameters.extend(levels)
        query += " ORDER BY s.download_mode, s.source_series_id, e.sort_order"
        with self._catalog_connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def _metadata_for_series(self, folder: Path) -> Dict[str, Any]:
        metadata_path = folder / "metadata.json"
        if not metadata_path.is_file():
            return {}
        try:
            value = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _playable_rows(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        playable = []
        for row in rows:
            file_path = Path(str(row.get("output_file") or ""))
            if row.get("status") == "success" and file_path.is_file():
                playable.append(row)
        return playable

    def _build_series_rows(
        self,
        include_unavailable: bool = False,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        parameters: List[Any] = []
        access_clause = ""
        if visible_levels is not None:
            levels = sorted(int(level) for level in visible_levels)
            placeholders = ", ".join("?" for _ in levels)
            access_clause = f" AND access_level IN ({placeholders})"
            parameters.extend(levels)
        with self._catalog_connect() as connection:
            series_records = [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT * FROM anime_series
                    WHERE active = 1
                    {access_clause}
                    ORDER BY id DESC
                    """,
                    parameters,
                ).fetchall()
            ]
        series_rows = []
        for series in series_records:
            download_mode = str(series["download_mode"])
            source_series_id = int(series["source_series_id"])
            rows = self._catalog_rows(
                source_series_id,
                download_mode,
                internal_series_id=int(series["id"]),
                visible_levels=visible_levels,
            )
            playable = self._playable_rows(rows)
            if not playable and not include_unavailable:
                continue
            folder = Path(str(series["storage_dir"])).expanduser().resolve()
            metadata = self._metadata_for_series(folder)
            if download_mode == "single":
                public_id = f"single-{source_series_id}"
                detail_path = f"/single/{source_series_id}"
            else:
                public_id = str(source_series_id)
                detail_path = f"/series/{source_series_id}"
            title = str(series.get("title") or metadata.get("title") or folder.name)
            try:
                sort_order = int(series["sort_order"] or source_series_id)
            except (TypeError, ValueError):
                sort_order = source_series_id
            thumbnail_value = str(series.get("thumbnail_path") or "")
            cover_source = ""
            if thumbnail_value:
                candidate = Path(thumbnail_value).expanduser().resolve()
                if candidate.is_file():
                    cover_source = str(candidate)
            cover_value = metadata.get("cover")
            if not cover_source and cover_value:
                candidate = (folder / str(cover_value)).resolve()
                try:
                    candidate.relative_to(folder)
                    if candidate.is_file():
                        cover_source = str(candidate)
                except ValueError:
                    pass
            first_episode = playable[0] if playable else rows[0] if rows else None
            first_id = (
                int(first_episode["id"])
                if first_episode is not None
                else source_series_id
            )
            revision = int(series.get("thumbnail_revision") or 0)
            try:
                relative = folder.relative_to(self.config.media_root).as_posix()
            except ValueError:
                relative = folder.name
            series_rows.append(
                {
                    "id": public_id,
                    "database_id": int(series["id"]),
                    "catalog_id": source_series_id,
                    "access_level": int(series.get("access_level") or 0),
                    "kind": download_mode,
                    "video_id": str(first_id) if download_mode == "single" else "",
                    "detail_path": detail_path,
                    "title": title or str(series_id),
                    "folder_path": str(folder),
                    "relative_path": relative,
                    "description": str(
                        series.get("description")
                        or metadata.get("description")
                        or ""
                    ),
                    "cover_name": (
                        f"single-{first_id}-v3.jpg"
                        if download_mode == "single"
                        else f"{source_series_id}-{first_id}-v3.jpg"
                    ),
                    "cover_source_path": cover_source,
                    "sort_order": sort_order,
                    "episode_count": len(playable),
                    "total_episode_count": int(series["episode_count"]),
                    "available_episode_count": len(playable),
                    "cover_revision": revision,
                    "cover_url": f"/thumbnails/{public_id}.jpg?v={revision}",
                    "updated_at": str(series["updated_at"]),
                }
            )
        return sorted(
            series_rows,
            key=lambda row: int(row["database_id"]),
            reverse=True,
        )

    def list_series(
        self,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        return self._build_series_rows(visible_levels=visible_levels)

    def browse_library(
        self,
        query: LibraryQuery,
        visible_levels: Optional[set[int]] = None,
        user_id: Optional[int] = None,
    ) -> LibraryPage:
        rows = self._build_series_rows(visible_levels=visible_levels)
        if query.favorites_only:
            favorites = set(self._favorite_ids(user_id))
            rows = [row for row in rows if row["id"] in favorites]
        if query.tag_id is not None:
            tagged = set(
                self._series_keys_for_tag(
                    query.tag_id,
                    visible_levels,
                )
            )
            rows = [row for row in rows if row["id"] in tagged]
        text = query.text.strip()
        if text:
            pattern = unicodedata.normalize(
                "NFC",
                _like_pattern(text).strip("%"),
            ).casefold()
            rows = [
                row
                for row in rows
                if pattern in unicodedata.normalize(
                    "NFC",
                    str(row["title"]),
                ).casefold()
                or pattern in unicodedata.normalize(
                    "NFC",
                    str(row["description"]),
                ).casefold()
                or pattern in unicodedata.normalize(
                    "NFC",
                    str(row["relative_path"]),
                ).casefold()
            ]
        if query.favorites_only:
            favorite_order = {
                series_id: index
                for index, (series_id, _) in enumerate(
                    self._favorite_timestamps(user_id)
                )
            }
            rows.sort(
                key=lambda row: (
                    favorite_order.get(row["id"], len(favorite_order)),
                    str(row["title"]).casefold(),
                ),
            )
        page = max(1, int(query.page))
        page_size = max(1, min(100, int(query.page_size)))
        start = (page - 1) * page_size
        return LibraryPage(
            items=rows[start : start + page_size],
            total=len(rows),
            page=page,
            page_size=page_size,
        )

    def _tag_rows(
        self,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        access_clause = ""
        parameters: List[Any] = []
        if visible_levels is not None:
            levels = sorted(int(level) for level in visible_levels)
            placeholders = ", ".join("?" for _ in levels)
            access_clause = f" AND s.access_level IN ({placeholders})"
            parameters.extend(levels)
        with self._catalog_connect() as connection:
            rows = connection.execute(
                f"""
                SELECT t.id, t.tag_name, s.source_series_id, s.download_mode
                FROM anime_tag AS t
                JOIN anime_series_tag AS st ON st.tag_id = t.id
                JOIN anime_series AS s ON s.id = st.series_id
                WHERE s.active = 1
                {access_clause}
                ORDER BY t.tag_name COLLATE NOCASE
                """,
                parameters,
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "tag_name": str(row["tag_name"]),
                "series_key": (
                    f"single-{int(row['source_series_id'])}"
                    if row["download_mode"] == "single"
                    else str(int(row["source_series_id"]))
                ),
            }
            for row in rows
        ]

    def list_categories(
        self,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        valid_series = {
            row["id"] for row in self.list_series(visible_levels)
        }
        categories: Dict[int, Dict[str, Any]] = {}
        for row in self._tag_rows(visible_levels):
            if row["series_key"] not in valid_series:
                continue
            category = categories.setdefault(
                int(row["id"]),
                {
                    "id": int(row["id"]),
                    "tag_name": str(row["tag_name"]),
                    "series_count": 0,
                    "series_keys": set(),
                },
            )
            category["series_keys"].add(str(row["series_key"]))
        result = []
        for category in categories.values():
            category["series_count"] = len(category.pop("series_keys"))
            result.append(category)
        return sorted(
            result,
            key=lambda row: (
                -int(row["series_count"]),
                str(row["tag_name"]).casefold(),
            ),
        )

    def get_category(
        self,
        tag_id: int,
        visible_levels: Optional[set[int]] = None,
    ) -> Optional[Dict[str, Any]]:
        return next(
            (
                category
                for category in self.list_categories(visible_levels)
                if int(category["id"]) == int(tag_id)
            ),
            None,
        )

    def _series_keys_for_tag(
        self,
        tag_id: int,
        visible_levels: Optional[set[int]] = None,
    ) -> List[str]:
        return sorted(
            {
                str(row["series_key"])
                for row in self._tag_rows(visible_levels)
                if int(row["id"]) == int(tag_id)
            }
        )

    def get_series(
        self,
        series_id: str,
        visible_levels: Optional[set[int]] = None,
    ) -> Optional[Dict[str, Any]]:
        resolved = self.resolve_series_id(series_id)
        return next(
            (
                row
                for row in self.list_series(visible_levels)
                if row["id"] == resolved
            ),
            None,
        )

    def resolve_series_id(self, series_id: str) -> str:
        with self._site_connect() as connection:
            row = connection.execute(
                """
                SELECT series_id FROM catalog_series_alias
                WHERE legacy_id = ?
                """,
                (series_id,),
            ).fetchone()
        return str(row["series_id"]) if row else series_id

    def resolve_episode_id(self, episode_id: str) -> str:
        with self._site_connect() as connection:
            row = connection.execute(
                """
                SELECT episode_key FROM catalog_episode_alias
                WHERE legacy_id = ?
                """,
                (episode_id,),
            ).fetchone()
        return str(row["episode_key"]) if row else episode_id

    def resolve_episode_route_id(self, series_id: str, episode_id: str) -> str:
        with self._site_connect() as connection:
            row = connection.execute(
                """
                SELECT video_id FROM catalog_episode_alias
                WHERE legacy_id = ? AND series_id = ?
                """,
                (episode_id, series_id),
            ).fetchone()
        return str(row["video_id"]) if row else episode_id

    def _metadata_by_file_path(self) -> Dict[str, Dict[str, Any]]:
        if not self.site_database_path.is_file():
            return {}
        with self._site_connect() as connection:
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "episodes" not in tables:
                return {}
            rows = connection.execute(
                """
                SELECT file_path, duration_seconds, width, height, codec_name
                FROM episodes
                """
            ).fetchall()
        return {
            str(Path(str(row["file_path"])).resolve()): dict(row)
            for row in rows
        }

    def _catalog_episode_metadata(self) -> Dict[str, Dict[str, Any]]:
        with self._site_connect() as connection:
            rows = connection.execute(
                "SELECT * FROM catalog_episode_meta"
            ).fetchall()
        return {str(row["episode_key"]): dict(row) for row in rows}

    def _cover_override_map(self) -> Dict[str, Dict[str, Any]]:
        with self._catalog_connect() as connection:
            rows = connection.execute(
                """
                SELECT source_series_id, download_mode, thumbnail_path,
                       thumbnail_episode_id, thumbnail_timestamp_seconds,
                       thumbnail_revision, updated_at
                FROM anime_series
                WHERE thumbnail_path <> ''
                """
            ).fetchall()
        result = {}
        for row in rows:
            public_id = (
                f"single-{int(row['source_series_id'])}"
                if row["download_mode"] == "single"
                else str(int(row["source_series_id"]))
            )
            result[public_id] = {
                "series_id": public_id,
                "source_episode_key": row["thumbnail_episode_id"],
                "timestamp_seconds": row["thumbnail_timestamp_seconds"],
                "cover_path": row["thumbnail_path"],
                "revision": int(row["thumbnail_revision"]),
                "updated_at": row["updated_at"],
            }
        return result

    def get_cover_override(self, series_id: str) -> Optional[Dict[str, Any]]:
        series_id = self.resolve_series_id(series_id)
        return self._cover_override_map().get(series_id)

    def set_cover_override(
        self,
        series_id: str,
        source_episode_key: str,
        timestamp_seconds: float,
        cover_path: Path,
    ) -> Dict[str, Any]:
        series_id = self.resolve_series_id(series_id)
        mode = "single" if series_id.startswith("single-") else "playlist"
        raw_id = series_id.split("-", 1)[1] if mode == "single" else series_id
        source_series_id = int(raw_id)
        updated_at = _now()
        with self._catalog_connect() as connection:
            previous = connection.execute(
                """
                SELECT thumbnail_revision FROM anime_series
                WHERE source_series_id = ? AND download_mode = ?
                """,
                (source_series_id, mode),
            ).fetchone()
            if previous is None:
                raise ValueError("动漫系列不存在")
            revision = int(previous["thumbnail_revision"] or 0) + 1
            connection.execute(
                """
                UPDATE anime_series
                SET thumbnail_path = ?, thumbnail_episode_id = ?,
                    thumbnail_timestamp_seconds = ?, thumbnail_revision = ?,
                    updated_at = ?
                WHERE source_series_id = ? AND download_mode = ?
                """,
                (
                    str(cover_path.resolve()),
                    source_episode_key,
                    float(timestamp_seconds),
                    revision,
                    updated_at,
                    source_series_id,
                    mode,
                ),
            )
        return {
            "series_id": series_id,
            "source_episode_key": source_episode_key,
            "timestamp_seconds": float(timestamp_seconds),
            "cover_path": str(cover_path.resolve()),
            "revision": revision,
            "updated_at": updated_at,
        }

    def delete_cover_override(self, series_id: str) -> Optional[str]:
        series_id = self.resolve_series_id(series_id)
        mode = "single" if series_id.startswith("single-") else "playlist"
        raw_id = series_id.split("-", 1)[1] if mode == "single" else series_id
        source_series_id = int(raw_id)
        with self._catalog_connect() as connection:
            row = connection.execute(
                """
                SELECT thumbnail_path, thumbnail_revision
                FROM anime_series
                WHERE source_series_id = ? AND download_mode = ?
                """,
                (source_series_id, mode),
            ).fetchone()
            connection.execute(
                """
                UPDATE anime_series
                SET thumbnail_path = '', thumbnail_episode_id = NULL,
                    thumbnail_timestamp_seconds = NULL,
                    thumbnail_revision = thumbnail_revision + 1,
                    updated_at = ?
                WHERE source_series_id = ? AND download_mode = ?
                """,
                (_now(), source_series_id, mode),
            )
        return str(row["thumbnail_path"]) if row and row["thumbnail_path"] else None

    def record_generated_thumbnail(self, series_id: str, image_path: Path) -> None:
        series_id = self.resolve_series_id(series_id)
        mode = "single" if series_id.startswith("single-") else "playlist"
        raw_id = series_id.split("-", 1)[1] if mode == "single" else series_id
        try:
            source_series_id = int(raw_id)
        except ValueError:
            return
        with self._catalog_connect() as connection:
            connection.execute(
                """
                UPDATE anime_series
                SET thumbnail_path = ?, updated_at = ?
                WHERE source_series_id = ? AND download_mode = ?
                  AND thumbnail_path = ''
                """,
                (str(image_path.resolve()), _now(), source_series_id, mode),
            )

    def list_episodes(
        self,
        series_id: str,
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        if series_id.startswith("single-"):
            try:
                video_id = int(series_id.split("-", 1)[1])
            except ValueError:
                return []
            rows = self._catalog_rows(
                video_id,
                "single",
                visible_levels=visible_levels,
            )
            download_mode = "single"
            public_series_id = series_id
        else:
            try:
                numeric_series = int(series_id)
            except ValueError:
                return []
            rows = self._catalog_rows(
                numeric_series,
                "playlist",
                visible_levels=visible_levels,
            )
            download_mode = "playlist"
            public_series_id = str(numeric_series)
        playable = self._playable_rows(rows)
        metadata_by_path = self._metadata_by_file_path()
        metadata_by_key = self._catalog_episode_metadata()
        episodes = []
        for row in playable:
            video_id = int(row["id"])
            episode_key = (
                f"single-{video_id}"
                if download_mode == "single"
                else f"{public_series_id}-{video_id}"
            )
            file_path = Path(str(row["output_file"])).expanduser().resolve()
            try:
                relative_path = file_path.relative_to(self.config.media_root).as_posix()
            except ValueError:
                relative_path = file_path.name
            stat = file_path.stat()
            cached = metadata_by_key.get(episode_key, {})
            if not cached or int(cached.get("size_bytes") or 0) != stat.st_size:
                cached = metadata_by_path.get(str(file_path), cached)
            episodes.append(
                {
                    "id": episode_key,
                    "catalog_key": int(row["catalog_key"]),
                    "video_id": str(video_id),
                    "series_id": public_series_id,
                    "download_mode": download_mode,
                    "title": str(row["title"]),
                    "episode_number": int(row["episode_index"]),
                    "sort_key": f"{int(row['episode_index']):08d}",
                    "file_path": str(file_path),
                    "relative_path": relative_path,
                    "size_bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "duration_seconds": cached.get("duration_seconds"),
                    "width": cached.get("width"),
                    "height": cached.get("height"),
                    "codec_name": str(cached.get("codec_name") or ""),
                    "download_status": str(row["status"]),
                }
            )
        return episodes

    def all_episodes(self) -> List[Dict[str, Any]]:
        episodes = []
        for series in self.list_series():
            episodes.extend(self.list_episodes(series["id"]))
        return episodes

    def get_episode(self, episode_id: str) -> Optional[Dict[str, Any]]:
        if episode_id.startswith("single-"):
            series_id = episode_id
            video_id = episode_id.split("-", 1)[1]
        else:
            try:
                series_id, video_id = episode_id.split("-", 1)
            except ValueError:
                return None
        return self.get_episode_in_series(series_id, video_id)

    def get_episode_in_series(
        self,
        series_id: str,
        video_id: str,
        visible_levels: Optional[set[int]] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            int(video_id)
        except ValueError:
            return None
        return next(
            (
                episode
                for episode in self.list_episodes(series_id, visible_levels)
                if episode["video_id"] == video_id
            ),
            None,
        )

    def media_metadata_cache(self) -> Dict[str, Dict[str, Any]]:
        return self._catalog_episode_metadata()

    def update_media_metadata(self, rows: List[Dict[str, Any]]) -> None:
        now = _now()
        with self._site_connect() as connection:
            connection.executemany(
                """
                INSERT INTO catalog_episode_meta (
                    episode_key, series_id, video_id, size_bytes, mtime_ns,
                    duration_seconds, width, height, codec_name, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_key) DO UPDATE SET
                    series_id = excluded.series_id,
                    video_id = excluded.video_id,
                    size_bytes = excluded.size_bytes,
                    mtime_ns = excluded.mtime_ns,
                    duration_seconds = excluded.duration_seconds,
                    width = excluded.width,
                    height = excluded.height,
                    codec_name = excluded.codec_name,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        row["id"],
                        row["series_id"],
                        row["video_id"],
                        row["size_bytes"],
                        row["mtime_ns"],
                        row.get("duration_seconds"),
                        row.get("width"),
                        row.get("height"),
                        row.get("codec_name", ""),
                        now,
                    )
                    for row in rows
                ],
            )

    def replace_episode_file(
        self,
        old_episode_id: str,
        new_row: Dict[str, Any],
    ) -> None:
        episode = self.get_episode(old_episode_id)
        if not episode:
            raise ValueError("原集数记录不存在")
        file_path = Path(str(new_row["file_path"])).resolve()
        with self._catalog_connect() as connection:
            connection.execute(
                """
                UPDATE anime_episode
                SET file_path = ?, file_size_bytes = ?, download_engine = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    str(file_path),
                    file_path.stat().st_size,
                    "ffmpeg",
                    _now(),
                    int(episode["catalog_key"]),
                ),
            )
        self.update_media_metadata(
            [
                {
                    **episode,
                    "file_path": str(file_path),
                    "size_bytes": file_path.stat().st_size,
                    "mtime_ns": file_path.stat().st_mtime_ns,
                    "codec_name": str(new_row.get("codec_name") or "h264"),
                }
            ]
        )

    def _favorite_timestamps(self, user_id: Optional[int]):
        if user_id is None:
            return []
        with self._site_connect() as connection:
            rows = connection.execute(
                """
                SELECT series_id, created_at
                FROM user_favorite
                WHERE user_id = ?
                ORDER BY created_at DESC, series_id DESC
                """,
                (int(user_id),),
            ).fetchall()
        return [(str(row["series_id"]), str(row["created_at"])) for row in rows]

    def _favorite_ids(self, user_id: Optional[int]) -> List[str]:
        return [
            series_id
            for series_id, _ in self._favorite_timestamps(user_id)
        ]

    def is_favorite(self, series_id: str, user_id: Optional[int]) -> bool:
        if user_id is None:
            return False
        series_id = self.resolve_series_id(series_id)
        with self._site_connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM user_favorite
                WHERE user_id = ? AND series_id = ?
                """,
                (int(user_id), series_id),
            ).fetchone()
        return row is not None

    def set_favorite(
        self,
        series_id: str,
        enabled: bool,
        user_id: int,
    ) -> bool:
        series_id = self.resolve_series_id(series_id)
        with self._site_connect() as connection:
            if enabled:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO user_favorite (
                        user_id, series_id, created_at
                    ) VALUES (?, ?, ?)
                    """,
                    (int(user_id), series_id, _now()),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM user_favorite
                    WHERE user_id = ? AND series_id = ?
                    """,
                    (int(user_id), series_id),
                )
        return enabled

    def list_favorite_series(
        self,
        user_id: Optional[int],
        visible_levels: Optional[set[int]] = None,
    ) -> List[Dict[str, Any]]:
        favorites = set(self._favorite_ids(user_id))
        return [
            series
            for series in self.list_series(visible_levels)
            if series["id"] in favorites
        ]

    def favorite_count(
        self,
        user_id: Optional[int] = None,
        visible_levels: Optional[set[int]] = None,
    ) -> int:
        valid = {
            series["id"]
            for series in self.list_series(visible_levels)
        }
        return len(valid.intersection(self._favorite_ids(user_id)))

    def counts(
        self,
        user_id: Optional[int] = None,
        visible_levels: Optional[set[int]] = None,
    ) -> Dict[str, int]:
        series = self.list_series(visible_levels)
        return {
            "series": len(series),
            "episodes": sum(int(row["episode_count"]) for row in series),
            "favorites": self.favorite_count(user_id, visible_levels),
        }
