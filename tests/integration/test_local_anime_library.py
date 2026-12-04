from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.application import create_app
from app.config import LibraryConfig
from app.media.compatibility import (
    MediaCompatibilityService,
    is_browser_playable,
)
from app.media.streaming import parse_range_header
from app.media.thumbnails import ThumbnailProvider, thumbnail_name
from app.repositories.site_repository import LibraryRepository
from app.services.resources import LibraryResources
from app.services.scan import (
    LibraryScanner,
    episode_number_from_name,
    natural_sort_text,
)
from app.services.server_control import server_pid_path, stop_server


class LibraryScannerTests(unittest.TestCase):
    def test_scan_groups_series_and_sorts_episode_numbers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            series_dir = root / "测试动画"
            logs_dir = root / "logs"
            series_dir.mkdir()
            logs_dir.mkdir()
            (series_dir / "第02话.mp4").write_bytes(b"episode-two")
            (series_dir / "01话.mp4").write_bytes(b"episode-one")
            (logs_dir / "ignore.mp4").write_bytes(b"log-video")
            (series_dir / "metadata.json").write_text(
                json.dumps(
                    {
                        "title": "显示名称",
                        "description": "测试简介",
                        "sort_order": 3,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            config = LibraryConfig.from_root(root)
            repository = LibraryRepository(config.database_path)
            scanner = LibraryScanner(config, repository, inspect_media=False)
            result = scanner.scan()

            self.assertEqual(result.series_count, 1)
            self.assertEqual(result.episode_count, 2)
            series = repository.list_series()[0]
            episodes = repository.list_episodes(series["id"])
            self.assertEqual(series["title"], "显示名称")
            self.assertEqual(series["description"], "测试简介")
            self.assertEqual([item["episode_number"] for item in episodes], [1, 2])
            self.assertEqual([item["size_bytes"] for item in episodes], [11, 11])

    def test_episode_parsing_handles_current_file_names(self):
        self.assertEqual(episode_number_from_name("01话"), 1)
        self.assertEqual(episode_number_from_name("04"), 4)
        self.assertEqual(episode_number_from_name("第12集"), 12)
        self.assertLess(natural_sort_text("2"), natural_sort_text("10"))

    def test_scan_recognizes_legacy_video_formats(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            series_dir = root / "旧格式动漫"
            series_dir.mkdir()
            (series_dir / "01.rmvb").write_bytes(b"legacy-realmedia")
            (series_dir / "02.wmv").write_bytes(b"legacy-asf")
            (series_dir / "03.avi").write_bytes(b"legacy-avi")
            config = LibraryConfig.from_root(root)
            repository = LibraryRepository(config.database_path)
            scanner = LibraryScanner(config, repository, inspect_media=False)

            result = scanner.scan()

            self.assertEqual(result.series_count, 1)
            self.assertEqual(result.episode_count, 3)
            episodes = repository.list_episodes(repository.list_series()[0]["id"])
            self.assertEqual([item["episode_number"] for item in episodes], [1, 2, 3])

    def test_incremental_scan_and_resource_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            series_dir = root / "增量动漫"
            series_dir.mkdir()
            (series_dir / "01话.mp4").write_bytes(b"first")
            config = LibraryConfig.from_root(root)
            repository = LibraryRepository(config.database_path)
            resources = LibraryResources(config.data_dir)
            scanner = LibraryScanner(
                config,
                repository,
                inspect_media=False,
                resources=resources,
            )

            first = scanner.scan("startup")
            self.assertEqual(first.added_series, 1)
            self.assertEqual(first.added_episodes, 1)
            self.assertTrue(resources.catalog_path.is_file())
            self.assertTrue(resources.scan_status_path.is_file())

            unchanged = scanner.scan("manual")
            self.assertEqual(unchanged.added_series, 0)
            self.assertEqual(unchanged.updated_series, 0)
            self.assertEqual(unchanged.updated_episodes, 0)

            (series_dir / "02话.mp4").write_bytes(b"second")
            added = scanner.scan("manual")
            self.assertEqual(added.added_episodes, 1)
            self.assertEqual(added.updated_series, 1)

            (series_dir / "01话.mp4").unlink()
            removed = scanner.scan("manual")
            self.assertEqual(removed.removed_episodes, 1)
            self.assertEqual(removed.updated_series, 1)

            catalog = json.loads(
                resources.catalog_path.read_text(encoding="utf-8")
            )
            self.assertEqual(catalog["counts"]["episodes"], 1)


class StreamingTests(unittest.TestCase):
    def test_parse_range_header(self):
        value = parse_range_header("bytes=10-19", 100)
        self.assertEqual((value.start, value.end, value.length), (10, 19, 10))
        suffix = parse_range_header("bytes=-20", 100)
        self.assertEqual((suffix.start, suffix.end), (80, 99))
        with self.assertRaises(ValueError):
            parse_range_header("bytes=100-", 100)

    def test_stop_command_cleans_stale_pid_file(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            pid_path = server_pid_path(data_dir)
            pid_path.write_text(
                json.dumps({"pid": 99999999, "host": "127.0.0.1", "port": 8765}),
                encoding="utf-8",
            )
            message = stop_server(data_dir)
            self.assertIn("未运行", message)
            self.assertFalse(pid_path.exists())

    def test_thumbnail_v2_scoring_rejects_dark_frame(self):
        from PIL import Image, ImageDraw

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dark = root / "dark.jpg"
            detailed = root / "detailed.jpg"
            Image.new("RGB", (320, 180), (2, 2, 2)).save(dark)
            image = Image.new("RGB", (320, 180), (180, 180, 180))
            draw = ImageDraw.Draw(image)
            draw.rectangle((30, 30, 280, 150), fill=(40, 120, 200))
            draw.line((0, 170, 320, 10), fill=(255, 210, 40), width=8)
            image.save(detailed)

            self.assertEqual(
                thumbnail_name("series", "episode"),
                "series-episode-v2.jpg",
            )
            self.assertLess(
                ThumbnailProvider._score_frame(dark),
                ThumbnailProvider._score_frame(detailed),
            )


class CompatibilityQueueTests(unittest.TestCase):
    def test_conversion_queue_runs_one_job_at_a_time(self):
        class FakeCompatibility(MediaCompatibilityService):
            def __init__(self, cache_dir):
                super().__init__(cache_dir, enabled=True)
                self.running = 0
                self.max_running = 0
                self.counter_lock = threading.Lock()

            def _run_ffmpeg(
                self,
                source,
                target,
                duration,
                episode_id,
                height,
                hardware,
            ):
                with self.counter_lock:
                    self.running += 1
                    self.max_running = max(self.max_running, self.running)
                try:
                    time.sleep(0.04)
                    target.write_bytes(b"converted")
                    self._set_state(episode_id, state="processing", progress=50)
                finally:
                    with self.counter_lock:
                        self.running -= 1

            def _verify_output(self, path):
                return

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episodes = [
                {
                    "id": f"episode-{index}",
                    "file_path": str(root / f"{index}.rmvb"),
                    "duration_seconds": 10,
                    "height": 480,
                }
                for index in range(2)
            ]
            service = FakeCompatibility(root / "transcoded")
            queued = service.enqueue_all(episodes)
            self.assertEqual(queued, 2)
            self.assertTrue(service.wait_until_idle(timeout=5))
            self.assertEqual(service.max_running, 1)
            summary = service.summary(episodes)
            self.assertEqual(summary["ready"], 2)
            self.assertEqual(summary["processing"], 0)

    def test_converted_video_replaces_source_and_removes_cache(self):
        class ReplacingCompatibility(MediaCompatibilityService):
            def _run_ffmpeg(
                self,
                source,
                target,
                duration,
                episode_id,
                height,
                hardware,
            ):
                target.write_bytes(b"converted-h264")

            def _verify_output(self, path):
                return

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            series_dir = root / "替换测试"
            series_dir.mkdir()
            source = series_dir / "01.rmvb"
            source.write_bytes(b"original-realmedia")
            config = LibraryConfig.from_root(root)
            repository = LibraryRepository(config.database_path)
            scanner = LibraryScanner(config, repository, inspect_media=False)
            scanner.scan()
            episode = repository.all_episodes()[0]
            callback_count = [0]
            compatibility = ReplacingCompatibility(
                config.data_dir / "cache" / "transcoded",
                enabled=True,
                repository=repository,
                media_root=config.media_root,
                replace_originals=True,
                on_replaced=lambda: callback_count.__setitem__(
                    0, callback_count[0] + 1
                ),
            )

            compatibility.enqueue_all([episode])
            self.assertTrue(compatibility.wait_until_idle(timeout=5))

            self.assertFalse(source.exists())
            destination = series_dir / "01.mp4"
            self.assertTrue(destination.is_file())
            self.assertFalse(
                compatibility.target_for(episode["id"]).exists()
            )
            self.assertIsNone(repository.get_episode(episode["id"]))
            replacements = repository.all_episodes()
            self.assertEqual(len(replacements), 1)
            self.assertEqual(replacements[0]["relative_path"], "替换测试/01.mp4")
            self.assertEqual(replacements[0]["codec_name"], "h264")
            self.assertEqual(callback_count[0], 1)


class LibraryAppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "media"
        self.data_dir = Path(self.temp.name) / "data"
        series_dir = self.root / "示例动漫"
        series_dir.mkdir(parents=True)
        (series_dir / "01话.mp4").write_bytes(b"0123456789")
        (series_dir / "02话.mp4").write_bytes(b"abcdefghij")
        self.app = create_app(
            self.root,
            self.data_dir,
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
        self.repository = self.app.state.repository
        self.series = self.repository.list_series()[0]
        self.episodes = self.repository.list_episodes(self.series["id"])

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        self.temp.cleanup()

    def test_site_tables_do_not_use_foreign_keys(self):
        connection = sqlite3.connect(self.data_dir / "library.db")
        try:
            self.assertEqual(
                connection.execute(
                    "PRAGMA foreign_key_list(episodes)"
                ).fetchall(),
                [],
            )
        finally:
            connection.close()

    def test_home_and_series_pages(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertNotIn("LOCAL ANIME LIBRARY", home.text)
        self.assertNotIn("<h1>本地动漫库</h1>", home.text)
        self.assertNotIn("<span>搜索</span>", home.text)
        self.assertIn('class="search-button" type="submit">搜索</button>', home.text)
        self.assertIn('name="per_page" value="48"', home.text)
        self.assertIn("我的收藏", home.text)
        self.assertIn("示例动漫", home.text)
        self.assertIn("2 话", home.text)
        self.assertIn('class="pagination"', home.text)
        self.assertIn("第 1 / 1 页", home.text)
        self.assertIn('id="page-size-select"', home.text)
        self.assertNotIn('<option value="50"', home.text)
        self.assertIn("首页", home.text)
        self.assertIn("尾页", home.text)
        self.assertNotIn("点击后从第一话开始播放", home.text)
        self.assertTrue((self.data_dir / "catalog.json").is_file())
        self.assertTrue((self.data_dir / "scan-status.json").is_file())
        scan_status = self.client.get("/api/library/scan-status")
        self.assertEqual(scan_status.status_code, 200)
        self.assertEqual(scan_status.json()["status"], "success")

        page = self.client.get(f"/series/{self.series['id']}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("01话", page.text)
        self.assertIn("添加收藏", page.text)
        self.assertIn("全部集数", page.text)

    def test_library_api_exposes_episode_order_without_file_paths(self):
        response = self.client.get("/api/library")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload[0]["episodes"][0]["episode_number"], 1)
        self.assertNotIn("file_path", payload[0]["episodes"][0])

    def test_media_range_and_head(self):
        episode = self.episodes[0]
        response = self.client.get(
            f"/media/{episode['id']}",
            headers={"Range": "bytes=2-5"},
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b"2345")
        self.assertEqual(response.headers["content-range"], "bytes 2-5/10")
        self.assertEqual(response.headers["accept-ranges"], "bytes")

        head = self.client.head(f"/media/{episode['id']}")
        self.assertEqual(head.status_code, 200)
        self.assertEqual(head.headers["content-length"], "10")
        self.assertEqual(head.content, b"")

        invalid = self.client.get(
            f"/media/{episode['id']}",
            headers={"Range": "bytes=20-30"},
        )
        self.assertEqual(invalid.status_code, 416)

    def test_thumbnail_falls_back_to_svg(self):
        response = self.client.get(f"/thumbnails/{self.series['id']}.jpg")
        self.assertEqual(response.status_code, 200)
        self.assertIn("image/svg+xml", response.headers["content-type"])

    def test_favorite_persists_across_library_rescan(self):
        series_id = self.series["id"]
        response = self.client.put(
            f"/api/favorites/{series_id}",
            json={"favorite": True},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["favorite"])
        self.assertEqual(response.json()["favorite_count"], 1)

        # Rebuilding series and episodes must not delete favorites.
        self.app.state.scanner.scan()
        self.assertTrue(self.repository.is_favorite(series_id))

        favorites_page = self.client.get("/favorites")
        self.assertEqual(favorites_page.status_code, 200)
        self.assertIn("示例动漫", favorites_page.text)
        self.assertIn("返回全部动漫", favorites_page.text)

        favorites_api = self.client.get("/api/favorites")
        self.assertEqual(favorites_api.status_code, 200)
        self.assertEqual(favorites_api.json()[0]["id"], series_id)

        detail = self.client.get(f"/series/{series_id}")
        self.assertIn("已收藏", detail.text)
        self.assertIn('aria-pressed="true"', detail.text)

        removed = self.client.put(
            f"/api/favorites/{series_id}",
            json={"favorite": False},
        )
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(removed.json()["favorite"])
        self.assertEqual(self.client.get("/api/favorites").json(), [])

    def test_favorite_rejects_unknown_series(self):
        response = self.client.put(
            "/api/favorites/not-a-series",
            json={"favorite": True},
        )
        self.assertEqual(response.status_code, 404)

    def test_legacy_video_shows_preparing_state_before_conversion(self):
        legacy_dir = self.root / "旧格式"
        legacy_dir.mkdir()
        (legacy_dir / "01.rmvb").write_bytes(b"realmedia")
        self.app.state.scanner.scan()
        legacy = next(
            item
            for item in self.repository.list_series()
            if item["title"] == "旧格式"
        )
        episode = self.repository.list_episodes(legacy["id"])[0]

        self.assertFalse(is_browser_playable(episode))
        page = self.client.get(f"/series/{legacy['id']}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("正在准备兼容视频", page.text)
        self.assertIn('data-playback-state="pending"', page.text)

        status = self.client.get(f"/api/media/{episode['id']}/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["state"], "pending")

        media = self.client.get(f"/media/{episode['id']}")
        self.assertEqual(media.status_code, 425)

    def test_home_pagination_and_search_across_pages(self):
        for index in range(1, 10):
            series_dir = self.root / f"分页动漫{index:02d}"
            series_dir.mkdir()
            (series_dir / "01话.mp4").write_bytes(f"page-{index}".encode())
        self.app.state.scanner.scan()

        first_page = self.client.get("/?page=1&per_page=8")
        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.text.count('class="series-card"'), 8)
        self.assertIn("第 1 / 2 页", first_page.text)
        self.assertIn("首页", first_page.text)
        self.assertIn("尾页", first_page.text)
        self.assertIn("下一页", first_page.text)
        self.assertIn('id="page-size-select"', first_page.text)
        self.assertIn('<option value="8" selected>', first_page.text)

        second_page = self.client.get("/?page=2&per_page=8")
        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(second_page.text.count('class="series-card"'), 2)
        self.assertIn("上一页", second_page.text)
        self.assertIn(
            "return_to=%2F%3Fpage%3D2%26per_page%3D8",
            second_page.text,
        )

        detail = self.client.get(
            f"/series/{self.series['id']}",
            params={"return_to": "/?page=2&per_page=8"},
        )
        self.assertEqual(detail.status_code, 200)
        self.assertIn('href="/?page=2&amp;per_page=8"', detail.text)

        external_return = self.client.get(
            f"/series/{self.series['id']}",
            params={"return_to": "https://example.com/"},
        )
        self.assertIn(
            'class="secondary-button back-link" href="/"',
            external_return.text,
        )

        search = self.client.get(
            "/",
            params={"q": "分页动漫09", "per_page": 8},
        )
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.text.count('class="series-card"'), 1)
        self.assertIn("分页动漫09", search.text)
        self.assertIn("共 1 部动漫", search.text)

        api_page = self.client.get(
            "/api/library/page",
            params={"page": 2, "per_page": 8},
        )
        self.assertEqual(api_page.status_code, 200)
        self.assertEqual(api_page.json()["total"], 10)
        self.assertEqual(api_page.json()["total_pages"], 2)
        self.assertEqual(len(api_page.json()["items"]), 2)

        invalid_page = self.client.get("/?page=3&per_page=8")
        self.assertEqual(invalid_page.status_code, 404)

        default_page = self.client.get("/api/library/page")
        self.assertEqual(default_page.status_code, 200)
        self.assertEqual(default_page.json()["page_size"], 48)
        self.assertEqual(default_page.json()["total_pages"], 1)

    def test_favorites_are_paginated(self):
        series_list = self.repository.list_series()
        for index in range(1, 9):
            series_dir = self.root / f"收藏动漫{index:02d}"
            series_dir.mkdir()
            (series_dir / "01话.mp4").write_bytes(f"favorite-{index}".encode())
        self.app.state.scanner.scan()
        for series in self.repository.list_series():
            self.repository.set_favorite(series["id"], True)

        page = self.client.get("/favorites?page=1&per_page=4")
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.text.count('class="series-card"'), 4)
        self.assertIn("共 9 部动漫", page.text)
        self.assertIn("第 1 / 3 页", page.text)
        self.assertIn('name="per_page" value="4"', page.text)


if __name__ == "__main__":
    unittest.main()
