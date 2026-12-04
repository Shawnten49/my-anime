from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.application import create_app
from app.repositories.migration_repository import MigrationRepository
from app.services.migration_tasks import MigrationTaskWorker
from downloader.catalog import SeriesCatalog


class MigrationTests(unittest.TestCase):
    def test_migrates_series_updates_paths_deletes_source_and_streams_external_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "download"
            series_dir = media / "迁移测试"
            series_dir.mkdir(parents=True)
            source = series_dir / "01-第一集.mp4"
            payload = b"migration-video-data" * 1024
            source.write_bytes(payload)
            catalog_path = root / "catalog" / "downloads.sqlite3"
            catalog = SeriesCatalog(catalog_path)
            catalog.replace_history_series(
                series_name="迁移测试",
                storage_dir=series_dir,
                episodes=[
                    {
                        "source_video_id": 7001,
                        "episode_number": 1,
                        "title": "第一集",
                        "page_url": "https://hanime1.me/watch?v=7001",
                        "file_path": str(source),
                        "file_size_bytes": len(payload),
                    }
                ],
            )
            with sqlite3.connect(catalog_path) as connection:
                series_id = connection.execute(
                    "SELECT id FROM anime_series WHERE title='迁移测试'"
                ).fetchone()[0]

            destination_root = root / "external"
            destination_root.mkdir()
            repository = MigrationRepository(
                catalog_path,
                media,
                allowed_roots=[destination_root],
            )
            directory_listing = repository.list_directories(str(destination_root))
            self.assertEqual(
                directory_listing["current"],
                str(destination_root.resolve()),
            )
            created_directory = repository.create_directory(
                str(destination_root),
                "anime-library",
            )
            self.assertEqual(
                Path(created_directory["path"]).name,
                "anime-library",
            )
            candidates = repository.candidates_page("迁移", 1, 30)
            self.assertEqual(candidates.total, 1)
            plan = repository.preflight(
                [series_id],
                str(destination_root / "anime-library"),
                verify_sha256=True,
            )
            self.assertEqual(plan["episode_count"], 1)
            created = repository.create_migrations(
                [series_id],
                str(destination_root / "anime-library"),
                verify_sha256=True,
            )
            task = repository.claim_next()
            self.assertIsNotNone(task)
            MigrationTaskWorker(repository)._execute(task)

            migration = repository.get(created["migration_ids"][0])
            self.assertEqual(migration["status"], "success")
            self.assertEqual(migration["local_files_deleted"], 1)
            self.assertFalse(source.exists())
            destination = Path(migration["destination_dir"]) / source.name
            self.assertEqual(destination.read_bytes(), payload)

            with sqlite3.connect(catalog_path) as connection:
                file_path, storage_dir = connection.execute(
                    """
                    SELECT e.file_path, s.storage_dir
                    FROM anime_episode AS e
                    JOIN anime_series AS s ON s.id = e.series_id
                    WHERE s.id = ?
                    """,
                    (series_id,),
                ).fetchone()
            self.assertEqual(file_path, str(destination.resolve()))
            self.assertEqual(storage_dir, str(Path(migration["destination_dir"])))

            app = create_app(
                media_root=media,
                data_dir=root / "data",
                catalog_file=catalog_path,
                scan_on_startup=False,
                inspect_media=False,
                generate_thumbnails_on_scan=False,
                enable_transcoding=False,
                enable_download_worker=False,
            )
            with TestClient(app) as client:
                login = client.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "123456"},
                )
                self.assertEqual(login.status_code, 200)
                response = client.get(
                    "/media/7001/7001",
                    headers={"Range": "bytes=0-99"},
                )
                history_page = client.get("/admin/migrations")
                new_page = client.get("/admin/migrations/new")
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.content, payload[:100])
            self.assertEqual(history_page.status_code, 200)
            self.assertIn("数据迁移", history_page.text)
            self.assertEqual(new_page.status_code, 200)
            self.assertIn("选择目录", new_page.text)
            self.assertIn('id="migration-confirm-modal"', new_page.text)
            self.assertIn('id="confirm-migration-destination"', new_page.text)
            self.assertIn('id="confirm-migration-files"', new_page.text)
            self.assertIn('id="confirm-migration-size"', new_page.text)

    def test_migration_table_has_no_foreign_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            SeriesCatalog(path)
            with sqlite3.connect(path) as connection:
                self.assertEqual(
                    connection.execute(
                        "PRAGMA foreign_key_list(anime_migration)"
                    ).fetchall(),
                    [],
                )


if __name__ == "__main__":
    unittest.main()
