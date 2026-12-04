from __future__ import annotations

import sqlite3
import tempfile
import unittest
import unicodedata
from pathlib import Path

from downloader.history_import import initialize_history


class HistoryImportTests(unittest.TestCase):
    def test_imports_known_files_and_deletes_only_unmapped_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            medical = root / "医辱"
            medical.mkdir()
            (medical / "01.mp4").write_bytes(b"episode-one")
            (medical / "02.mp4").write_bytes(b"episode-two")
            unknown = root / "unknown-anime"
            unknown.mkdir()
            (unknown / "01.mp4").write_bytes(b"unknown")

            report = initialize_history(root, delete_unmapped=True)

            self.assertFalse(unknown.exists())
            self.assertEqual(len(report["inserted"]), 2)
            self.assertEqual(report["deleted_directories"], [str(unknown.resolve())])
            connection = sqlite3.connect(root / ".catalog" / "downloads.sqlite3")
            try:
                rows = connection.execute(
                    """
                    SELECT e.source_video_id, s.source_series_id,
                           e.sort_order, e.download_status,
                           e.file_size_bytes
                    FROM anime_episode AS e
                    JOIN anime_series AS s ON s.id = e.series_id
                    ORDER BY e.sort_order
                    """
                ).fetchall()
            finally:
                connection.close()
            self.assertEqual(
                rows,
                [
                    (22537, 22537, 1, "success", 11),
                    (22536, 22537, 2, "success", 11),
                ],
            )

    def test_existing_directory_record_prevents_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            anime = root / "custom-anime"
            anime.mkdir()
            (anime / "01.mp4").write_bytes(b"video")
            catalog_path = root / ".catalog" / "downloads.sqlite3"
            catalog_path.parent.mkdir(parents=True)
            connection = sqlite3.connect(catalog_path)
            try:
                connection.execute(
                    """
                    CREATE TABLE download_episode (
                        id INTEGER PRIMARY KEY,
                        series_id INTEGER NOT NULL,
                        previous_id INTEGER NOT NULL,
                        next_id INTEGER NOT NULL,
                        download_dir TEXT NOT NULL,
                        title TEXT NOT NULL,
                        file_size_bytes INTEGER NOT NULL,
                        episode_index INTEGER NOT NULL,
                        url TEXT NOT NULL UNIQUE,
                        status TEXT NOT NULL,
                        output_file TEXT NOT NULL,
                        media_url TEXT NOT NULL,
                        engine TEXT NOT NULL,
                        attempts INTEGER NOT NULL,
                        last_error TEXT NOT NULL,
                        active INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO download_episode VALUES (
                        1, 1, 0, 0, ?, 'custom', 5, 1,
                        'https://example.com/watch?v=1', 'success',
                        ?, '', 'legacy', 0, '', 1, 'now', 'now'
                    )
                    """,
                    (str(anime), str(anime / "01.mp4")),
                )
                connection.commit()
            finally:
                connection.close()

            report = initialize_history(root, delete_unmapped=True)

            self.assertTrue(anime.exists())
            self.assertEqual(report["deleted_directories"], [])
            self.assertTrue(report["skipped_series"])

    def test_matches_nfd_japanese_directory_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            anime = root / unicodedata.normalize("NFD", "ドロップアウト")
            anime.mkdir()
            (anime / "01话.mp4").write_bytes(b"first")
            (anime / "02话.mp4").write_bytes(b"second")

            report = initialize_history(root, delete_unmapped=True)

            self.assertTrue(anime.exists())
            self.assertEqual(report["deleted_directories"], [])
            self.assertEqual(
                [item["id"] for item in report["inserted"]],
                [13078, 13653],
            )


if __name__ == "__main__":
    unittest.main()
