from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.application import create_app
from downloader.catalog import SeriesCatalog


class AuthAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.media = root / "download"
        self.media.mkdir()
        self.catalog_path = root / "catalog" / "downloads.sqlite3"
        catalog = SeriesCatalog(self.catalog_path)
        self.series_ids = []
        for index, (title, access_level) in enumerate(
            [
                ("公开动漫", 0),
                ("用户动漫", 1),
                ("管理动漫", 2),
            ],
            start=1,
        ):
            source_id = 9000 + index
            directory = self.media / title
            directory.mkdir()
            video = directory / f"01-{title}.mp4"
            video.write_bytes((title * 100).encode("utf-8"))
            catalog.replace_history_series(
                series_name=title,
                storage_dir=directory,
                episodes=[
                    {
                        "source_video_id": source_id,
                        "episode_number": 1,
                        "title": title,
                        "page_url": f"https://hanime1.me/watch?v={source_id}",
                        "file_path": str(video),
                        "file_size_bytes": video.stat().st_size,
                    }
                ],
            )
            with sqlite3.connect(self.catalog_path) as connection:
                row = connection.execute(
                    "SELECT id FROM anime_series WHERE title = ?",
                    (title,),
                ).fetchone()
                series_id = int(row[0])
                connection.execute(
                    "UPDATE anime_series SET access_level = ? WHERE id = ?",
                    (access_level, series_id),
                )
            self.series_ids.append(series_id)
        self.app = create_app(
            media_root=self.media,
            data_dir=root / "data",
            catalog_file=self.catalog_path,
            scan_on_startup=False,
            inspect_media=False,
            generate_thumbnails_on_scan=False,
            enable_transcoding=False,
            enable_download_worker=False,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_guest_user_and_admin_visibility_matrix(self):
        with TestClient(self.app) as client:
            home = client.get("/")
            self.assertIn("公开动漫", home.text)
            self.assertNotIn("用户动漫", home.text)
            self.assertNotIn("管理动漫", home.text)
            self.assertNotIn("管理员专属", home.text)
            self.assertEqual(
                client.get("/categories", follow_redirects=False).status_code,
                303,
            )
            self.assertEqual(
                client.get("/favorites", follow_redirects=False).status_code,
                303,
            )
            self.assertEqual(
                client.get("/admin/series", follow_redirects=False).status_code,
                303,
            )
            self.assertEqual(
                client.get(
                    "/admin-exclusive",
                    follow_redirects=False,
                ).status_code,
                303,
            )
            self.assertEqual(client.get("/api/favorites").status_code, 401)

            admin_login = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "123456"},
            )
            self.assertEqual(admin_login.status_code, 200)
            created = client.post(
                "/api/admin/users",
                json={
                    "username": "normaluser",
                    "password": "Password123",
                    "role": "user",
                    "active": True,
                    "must_change_password": False,
                },
            )
            self.assertEqual(created.status_code, 201, created.text)
            client.post("/api/auth/logout")

            normal_login = client.post(
                "/api/auth/login",
                json={"username": "normaluser", "password": "Password123"},
            )
            self.assertEqual(normal_login.status_code, 200)
            home = client.get("/")
            self.assertIn("公开动漫", home.text)
            self.assertIn("用户动漫", home.text)
            self.assertNotIn("管理动漫", home.text)
            self.assertNotIn("管理员专属", home.text)
            self.assertEqual(client.get("/categories").status_code, 200)
            self.assertEqual(client.get("/admin/series").status_code, 403)
            self.assertEqual(client.get("/admin-exclusive").status_code, 403)
            self.assertEqual(
                client.get("/media/9001/9001").status_code,
                200,
            )
            self.assertEqual(
                client.get("/media/9002/9002").status_code,
                200,
            )
            self.assertEqual(
                client.get("/media/9003/9003").status_code,
                404,
            )

            client.post("/api/auth/logout")
            client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "123456"},
            )
            home = client.get("/")
            self.assertNotIn("管理动漫", home.text)
            self.assertIn("管理员专属", home.text)
            self.assertGreater(
                home.text.index("管理员专属"),
                home.text.index("用户动漫"),
            )
            exclusive = client.get("/admin-exclusive")
            self.assertEqual(exclusive.status_code, 200)
            self.assertIn("管理动漫", exclusive.text)
            self.assertNotIn("公开动漫", exclusive.text)
            api = client.get("/api/library/page")
            self.assertEqual(api.status_code, 200)
            self.assertTrue(api.json()["admin_exclusive"]["visible"])
            updated = client.patch(
                f"/api/admin/series/{self.series_ids[2]}/access-level",
                json={"access_level": 0},
            )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["access_level"], 0)

    def test_admin_user_crud_and_password_reset(self):
        with TestClient(self.app) as client:
            client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "123456"},
            )
            created = client.post(
                "/api/admin/users",
                json={
                    "username": "cruduser",
                    "password": "Password123",
                    "role": "user",
                    "active": True,
                    "must_change_password": False,
                },
            )
            self.assertEqual(created.status_code, 201)
            user_id = created.json()["id"]
            listing = client.get("/api/admin/users?q=cruduser")
            self.assertEqual(listing.json()["total"], 1)
            updated = client.patch(
                f"/api/admin/users/{user_id}",
                json={
                    "username": "cruduser2",
                    "role": "user",
                    "active": True,
                    "must_change_password": False,
                },
            )
            self.assertEqual(updated.status_code, 200)
            reset = client.post(
                f"/api/admin/users/{user_id}/reset-password",
                json={
                    "password": "NewPassword123",
                    "must_change_password": False,
                },
            )
            self.assertEqual(reset.status_code, 200)
            deleted = client.delete(f"/api/admin/users/{user_id}")
            self.assertEqual(deleted.status_code, 200)

    def test_admin_card_only_appears_on_last_homepage(self):
        catalog = SeriesCatalog(self.catalog_path)
        for offset in (4, 5, 6):
            title = f"公开动漫{offset}"
            source_id = 9000 + offset
            directory = self.media / title
            directory.mkdir()
            video = directory / f"01-{title}.mp4"
            video.write_bytes((title * 100).encode("utf-8"))
            catalog.replace_history_series(
                series_name=title,
                storage_dir=directory,
                episodes=[
                    {
                        "source_video_id": source_id,
                        "episode_number": 1,
                        "title": title,
                        "page_url": f"https://hanime1.me/watch?v={source_id}",
                        "file_path": str(video),
                        "file_size_bytes": video.stat().st_size,
                    }
                ],
            )

        with TestClient(self.app) as client:
            client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "123456"},
            )
            first = client.get("/?page=1&per_page=4")
            self.assertNotIn("admin-exclusive-card", first.text)
            second = client.get("/?page=2&per_page=4")
            self.assertIn("admin-exclusive-card", second.text)
            self.assertGreater(
                second.text.index("admin-exclusive-card"),
                second.text.index("series-grid"),
            )
            api = client.get("/api/library/page?page=2&per_page=4").json()
            self.assertEqual(api["total_pages"], 2)
            self.assertTrue(api["admin_exclusive"]["visible"])


if __name__ == "__main__":
    unittest.main()
