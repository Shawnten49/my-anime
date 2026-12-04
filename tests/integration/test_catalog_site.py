from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from app.application import create_app
from downloader.catalog import SeriesCatalog


def _history_episode(video_id: int, title: str, path: Path, index: int):
    return {
        "source_video_id": video_id,
        "episode_number": index,
        "title": title,
        "page_url": f"https://hanime1.me/watch?v={video_id}",
        "file_path": str(path),
        "file_size_bytes": path.stat().st_size,
    }


class CatalogSiteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "download"
        self.root.mkdir()
        first_dir = self.root / "第一动漫"
        second_dir = self.root / "第二动漫"
        single_dir = self.root / "单页视频" / "1001-单页视频"
        first_dir.mkdir()
        second_dir.mkdir()
        single_dir.mkdir(parents=True)
        self.files = {
            "1001": first_dir / "01.mp4",
            "1002": first_dir / "02.mp4",
            "2001": second_dir / "01.mp4",
            "duplicate": second_dir / "02.mp4",
            "single": single_dir / "01-单页视频.mp4",
        }
        for value, path in self.files.items():
            path.write_bytes((value * 100).encode("utf-8"))

        self.catalog_path = self.root / ".catalog" / "downloads.sqlite3"
        catalog = SeriesCatalog(self.catalog_path)
        catalog.replace_history_series(
            series_name="第一动漫",
            storage_dir=first_dir,
            episodes=[
                _history_episode(1001, "第一话", self.files["1001"], 1),
                _history_episode(1002, "第二话", self.files["1002"], 2),
            ],
        )
        catalog.replace_history_series(
            series_name="第二动漫",
            storage_dir=second_dir,
            episodes=[
                _history_episode(2001, "另一部第一话", self.files["2001"], 1),
                _history_episode(1002, "另一部第二话", self.files["duplicate"], 2),
            ],
        )
        catalog.prepare_single(
            input_url="https://hanime1.me/watch?v=1001",
            page_title="单页视频",
            output_root=self.root,
        )
        catalog.record(
            1001,
            "success",
            series_id=1001,
            download_mode="single",
            output_file=self.files["single"],
            engine="legacy",
        )
        tag_catalog = SeriesCatalog(self.catalog_path)
        tag_catalog.replace_series_tags("1001", ["Action", "BDSM (6)"])
        tag_catalog.replace_series_tags("2001", ["Action"])
        tag_catalog.replace_series_tags("single-1001", ["单页"])

        self.app = create_app(
            media_root=self.root,
            scan_on_startup=True,
            inspect_media=False,
            generate_thumbnails_on_scan=False,
            enable_transcoding=False,
        )
        self.client_context = TestClient(self.app)
        self.client = self.client_context.__enter__()
        login = self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "123456"},
        )
        self.assertEqual(login.status_code, 200)

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        self.temp.cleanup()

    def test_homepage_uses_catalog_roots_and_series_uses_catalog_episodes(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("第一动漫", home.text)
        self.assertIn("第二动漫", home.text)
        self.assertEqual(home.text.count('class="series-card"'), 3)
        self.assertIn("更换封面", home.text)
        ordered_titles = re.findall(r'data-title="([^"]+)"', home.text)
        self.assertEqual(
            ordered_titles,
            ["单页视频", "第二动漫", "第一动漫"],
        )

        first = self.client.get("/series/1001")
        self.assertEqual(first.status_code, 200)
        self.assertIn("第一话", first.text)
        self.assertIn("第二话", first.text)
        self.assertIn("/media/1001/1001", first.text)
        self.assertIn("?episode=1002", first.text)
        cover_mode = self.client.get("/series/1001?cover=select")
        self.assertIn("使用当前画面作为封面", cover_mode.text)

        second = self.client.get("/series/2001")
        self.assertEqual(second.status_code, 200)
        self.assertIn("/media/2001/1002", second.text)

        single = self.client.get("/single/1001")
        self.assertEqual(single.status_code, 200)
        self.assertIn("单页视频", single.text)
        self.assertIn("/media/single-1001/1001", single.text)

    def test_media_and_favorites_use_catalog_series_identity(self):
        media = self.client.get(
            "/media/1001/1002",
            headers={"Range": "bytes=0-9"},
        )
        self.assertEqual(media.status_code, 206)
        self.assertEqual(media.content, b"1002100210")

        response = self.client.put(
            "/api/favorites/1001",
            json={"favorite": True},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["series_id"], "1001")
        favorites = self.client.get("/favorites")
        self.assertIn("第一动漫", favorites.text)
        self.assertNotIn("第二动漫", favorites.text)

    def test_categories_show_counts_and_filter_series(self):
        response = self.client.get("/api/categories")
        self.assertEqual(response.status_code, 200)
        categories = response.json()
        self.assertEqual(
            [(item["tag_name"], item["series_count"]) for item in categories],
            [("Action", 2), ("BDSM", 1), ("单页", 1)],
        )
        action = next(item for item in categories if item["tag_name"] == "Action")

        page = self.client.get("/categories")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Action", page.text)
        self.assertIn('category-count">2</span>', page.text)

        filtered = self.client.get(f"/categories/{action['id']}")
        self.assertEqual(filtered.status_code, 200)
        self.assertIn("第一动漫", filtered.text)
        self.assertIn("第二动漫", filtered.text)
        api = self.client.get(f"/api/categories/{action['id']}/series")
        self.assertEqual(
            [item["id"] for item in api.json()["items"]],
            ["2001", "1001"],
        )

    def test_custom_cover_updates_revision_and_thumbnail(self):
        def extract_at(source, timestamp, series_id, revision):
            target = (
                Path(self.temp.name)
                / "custom-cover.jpg"
            )
            Image.new("RGB", (1280, 720), "orange").save(target, "JPEG")
            return target

        with patch.object(
            self.app.state.thumbnails,
            "extract_at",
            side_effect=extract_at,
        ):
            response = self.client.post(
                "/api/cover/1001",
                json={
                    "episode_id": "1001-1001",
                    "timestamp": 12.5,
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["revision"], 1)
        self.assertEqual(payload["cover_url"], "/thumbnails/1001.jpg?v=1")

        image = self.client.get(payload["cover_url"])
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/jpeg")
        self.assertIn("immutable", image.headers["cache-control"])
        home = self.client.get("/")
        self.assertIn("/thumbnails/1001.jpg?v=1", home.text)

        deleted = self.client.delete("/api/cover/1001")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["restored"])


if __name__ == "__main__":
    unittest.main()
