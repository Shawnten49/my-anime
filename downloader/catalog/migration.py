from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlsplit

from .integrity import validate_integrity


@dataclass
class MigrationReport:
    series: int = 0
    episodes: int = 0
    tags: int = 0
    series_tags: int = 0


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone() is not None


def _source_site(url: str) -> str:
    return (urlsplit(url).netloc or "unknown").lower()


def _metadata(folder: Path) -> Dict[str, Any]:
    path = folder / "metadata.json"
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _series_identity(rows: List[dict], mode: str) -> Tuple[dict, str]:
    if mode == "single":
        root = rows[0]
    else:
        roots = [
            row for row in rows
            if int(row["id"]) == int(row["series_id"])
            or int(row.get("previous_id") or 0) == 0
        ]
        root = sorted(
            roots or rows,
            key=lambda row: (
                0 if int(row["id"]) == int(row["series_id"]) else 1,
                int(row.get("episode_index") or 0),
            ),
        )[0]
    storage_dir = Path(str(root.get("download_dir") or "")).expanduser()
    metadata = _metadata(storage_dir) if storage_dir else {}
    if mode == "single":
        title = str(root.get("title") or storage_dir.name or root["series_id"])
    else:
        title = str(metadata.get("title") or storage_dir.name or root["series_id"])
    return root, title


def migrate_legacy_catalog(connection: sqlite3.Connection) -> MigrationReport:
    report = MigrationReport()
    if not _table_exists(connection, "download_episode"):
        return report

    new_count = int(
        connection.execute("SELECT COUNT(*) FROM anime_series").fetchone()[0]
    )
    if new_count:
        raise RuntimeError(
            "检测到旧表 download_episode 与新表同时存在。"
            "为避免重复迁移，请先使用备份核对后手工清理旧表。"
        )

    rows = [dict(row) for row in connection.execute(
        "SELECT * FROM download_episode ORDER BY series_id, episode_index, id"
    ).fetchall()]
    if not rows:
        connection.execute("DROP TABLE download_episode")
        return report

    groups: Dict[Tuple[int, str], List[dict]] = {}
    for row in rows:
        row["download_mode"] = str(row.get("download_mode") or "playlist")
        mode = row["download_mode"]
        groups.setdefault((int(row["series_id"]), mode), []).append(row)

    series_id_map: Dict[Tuple[str, int, str], int] = {}
    for (source_series_id, mode), group in sorted(groups.items()):
        group.sort(key=lambda row: int(row.get("episode_index") or 0))
        root, title = _series_identity(group, mode)
        source_site = _source_site(str(root.get("url") or ""))
        created_at = min(
            (str(row.get("created_at") or "") for row in group),
            default=_now(),
        ) or _now()
        updated_at = max(
            (str(row.get("updated_at") or "") for row in group),
            default=_now(),
        ) or _now()
        active_count = sum(int(row.get("active") or 0) for row in group)
        cursor = connection.execute(
            """
            INSERT INTO anime_series (
                source_site, source_series_id, download_mode, title,
                description, storage_dir, episode_count, sort_order,
                active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, '', ?, ?, ?, 1, ?, ?)
            """,
            (
                source_site,
                source_series_id,
                mode,
                title,
                str(root.get("download_dir") or ""),
                active_count,
                source_series_id,
                created_at,
                updated_at,
            ),
        )
        internal_series_id = int(cursor.lastrowid)
        series_id_map[(source_site, source_series_id, mode)] = internal_series_id
        report.series += 1

        for row in group:
            episode_id = int(row["id"])
            index = int(row.get("episode_index") or 1)
            connection.execute(
                """
                INSERT INTO anime_episode (
                    series_id, source_video_id, episode_number, sort_order,
                    title, page_url, media_url, file_path, file_size_bytes,
                    download_status, download_engine, attempts, last_error,
                    active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    internal_series_id,
                    episode_id,
                    index,
                    index,
                    str(row.get("title") or f"{index:02d}话"),
                    str(row.get("url") or ""),
                    str(row.get("media_url") or ""),
                    str(row.get("output_file") or ""),
                    int(row.get("file_size_bytes") or 0),
                    str(row.get("status") or "pending"),
                    str(row.get("engine") or ""),
                    int(row.get("attempts") or 0),
                    str(row.get("last_error") or ""),
                    int(row.get("active") or 0),
                    str(row.get("created_at") or created_at),
                    str(row.get("updated_at") or updated_at),
                ),
            )
            report.episodes += 1

    if _table_exists(connection, "download_tag"):
        tag_rows = connection.execute(
            "SELECT id, tag_name FROM download_tag ORDER BY id"
        ).fetchall()
        tag_id_map: Dict[int, int] = {}
        for row in tag_rows:
            cursor = connection.execute(
                """
                INSERT INTO anime_tag(tag_name, created_at)
                VALUES (?, ?)
                ON CONFLICT(tag_name) DO NOTHING
                """,
                (str(row["tag_name"]), _now()),
            )
            target = connection.execute(
                "SELECT id FROM anime_tag WHERE tag_name = ? COLLATE NOCASE",
                (str(row["tag_name"]),),
            ).fetchone()
            if target:
                tag_id_map[int(row["id"])] = int(target["id"])
        report.tags = len(tag_id_map)

    if _table_exists(connection, "download_series_tag"):
        links = connection.execute(
            "SELECT series_key, tag_id FROM download_series_tag"
        ).fetchall()
        for link in links:
            series_key = str(link["series_key"])
            mode = "single" if series_key.startswith("single-") else "playlist"
            raw_id = series_key.split("-", 1)[1] if mode == "single" else series_key
            try:
                source_series_id = int(raw_id)
            except ValueError:
                continue
            candidates = [
                internal_id
                for (site, external_id, candidate_mode), internal_id in series_id_map.items()
                if external_id == source_series_id and candidate_mode == mode
            ]
            target_tag_id = tag_id_map.get(int(link["tag_id"]))
            if not candidates or target_tag_id is None:
                continue
            connection.execute(
                """
                INSERT OR IGNORE INTO anime_series_tag(series_id, tag_id)
                VALUES (?, ?)
                """,
                (candidates[0], target_tag_id),
            )
            report.series_tags += 1

    validate_integrity(connection)
    for table, index_name in (
        ("download_series_tag", "idx_series_tag_tag"),
        ("download_tag", None),
        ("download_episode", None),
    ):
        if not _table_exists(connection, table):
            continue
        if index_name:
            connection.execute(f"DROP INDEX IF EXISTS {index_name}")
        connection.execute(f"DROP TABLE {table}")
    connection.execute("PRAGMA user_version = 2")
    return report
