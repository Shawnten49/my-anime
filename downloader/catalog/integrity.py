from __future__ import annotations

import sqlite3
from typing import Dict, List


class CatalogIntegrityError(RuntimeError):
    pass


def orphan_report(connection: sqlite3.Connection) -> Dict[str, List[dict]]:
    queries = {
        "episodes_without_series": """
            SELECT e.id, e.series_id
            FROM anime_episode AS e
            LEFT JOIN anime_series AS s ON s.id = e.series_id
            WHERE s.id IS NULL
        """,
        "series_tags_without_series": """
            SELECT st.series_id, st.tag_id
            FROM anime_series_tag AS st
            LEFT JOIN anime_series AS s ON s.id = st.series_id
            WHERE s.id IS NULL
        """,
        "series_tags_without_tag": """
            SELECT st.series_id, st.tag_id
            FROM anime_series_tag AS st
            LEFT JOIN anime_tag AS t ON t.id = st.tag_id
            WHERE t.id IS NULL
        """,
    }
    return {
        name: [dict(row) for row in connection.execute(sql).fetchall()]
        for name, sql in queries.items()
    }


def validate_integrity(connection: sqlite3.Connection) -> None:
    report = orphan_report(connection)
    failures = {
        name: rows
        for name, rows in report.items()
        if rows
    }
    if failures:
        details = ", ".join(
            f"{name}={len(rows)}"
            for name, rows in failures.items()
        )
        raise CatalogIntegrityError(f"动漫清单关联数据不完整: {details}")
