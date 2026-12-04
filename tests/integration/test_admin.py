from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.application import create_app
from app.repositories.admin_repository import AdminRepository
from app.services.download_tasks import DownloadTaskWorker
from downloader.catalog import SeriesCatalog
from downloader.services.analysis import AnalysisResult, AnalyzedEpisode


class AdminPagesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.media = root / "download"
        self.data = root / "data"
        series_dir = self.media / "管理测试"
        series_dir.mkdir(parents=True)
        files = [
            series_dir / "01-第一话.mp4",
            series_dir / "02-第二话.mp4",
            series_dir / "03-第三话.mp4",
        ]
        for path in files:
            path.write_bytes(path.stem.encode("utf-8"))
        self.catalog_path = root / "catalog" / "downloads.sqlite3"
        catalog = SeriesCatalog(self.catalog_path)
        catalog.replace_history_series(
            series_name="管理测试",
            storage_dir=series_dir,
            episodes=[
                {
                    "source_video_id": index,
                    "episode_number": index,
                    "title": f"第{index}话",
                    "page_url": f"https://hanime1.me/watch?v={index}",
                    "file_path": str(files[index - 1]),
                    "file_size_bytes": files[index - 1].stat().st_size,
                }
                for index in range(1, 4)
            ],
        )
        catalog.replace_series_tags("1", ["Action", "测试标签"])
        admin = AdminRepository(self.catalog_path)
        self.task_id = admin.create_download(
            {
                "source_url": "https://hanime1.me/watch?v=1",
                "source_site": "hanime1.me",
                "source_series_id": 1,
                "download_mode": "playlist",
                "title": "管理测试",
                "items": [
                    {
                        "index": index,
                        "title": f"第{index}话",
                        "url": f"https://hanime1.me/watch?v={index}",
                    }
                    for index in range(1, 4)
                ],
            }
        )
        self.app = create_app(
            media_root=self.media,
            data_dir=self.data,
            catalog_file=self.catalog_path,
            scan_on_startup=False,
            inspect_media=False,
            generate_thumbnails_on_scan=False,
            enable_transcoding=False,
            enable_download_worker=False,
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

    def test_homepage_has_admin_button_and_admin_pages(self):
        home = self.client.get("/")
        self.assertIn("管理后台", home.text)

        series_page = self.client.get("/admin/series")
        self.assertEqual(series_page.status_code, 200)
        self.assertIn("动漫管理", series_page.text)
        self.assertIn("管理测试", series_page.text)
        self.assertIn(">剧集</a>", series_page.text)

        episodes_page = self.client.get("/admin/series/1/episodes")
        self.assertEqual(episodes_page.status_code, 200)
        self.assertIn("第1话", episodes_page.text)
        self.assertIn("第2话", episodes_page.text)

    def test_admin_search_and_download_history(self):
        series_page = self.client.get("/admin/series?q=管理")
        self.assertIn("管理测试", series_page.text)
        missing = self.client.get("/admin/series?q=不存在")
        self.assertIn("没有找到匹配的动漫", missing.text)

        downloads = self.client.get("/admin/downloads")
        self.assertEqual(downloads.status_code, 200)
        self.assertIn("新建下载", downloads.text)
        self.assertIn("管理测试", downloads.text)
        self.assertIn("success", downloads.text)

        detail = self.client.get(f"/admin/downloads/{self.task_id}/episodes")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("下载详情", detail.text)
        self.assertIn("第1话", detail.text)
        self.assertIn("skipped", detail.text)

    def test_series_and_home_use_database_id_descending(self):
        series_dir = self.media / "最新动漫"
        series_dir.mkdir()
        video = series_dir / "01-第一集.mp4"
        video.write_bytes(b"new-series")
        SeriesCatalog(self.catalog_path).replace_history_series(
            series_name="最新动漫",
            storage_dir=series_dir,
            episodes=[
                {
                    "source_video_id": 8001,
                    "episode_number": 1,
                    "title": "第一集",
                    "page_url": "https://hanime1.me/watch?v=8001",
                    "file_path": str(video),
                    "file_size_bytes": video.stat().st_size,
                }
            ],
        )
        page = self.app.state.admin_repository.series_page("", 1, 30)
        self.assertEqual(page.items[0]["title"], "最新动漫")
        self.assertEqual(
            [item["id"] for item in page.items],
            sorted((item["id"] for item in page.items), reverse=True),
        )

        home = self.client.get("/")
        ordered_titles = re.findall(r'data-title="([^"]+)"', home.text)
        self.assertEqual(ordered_titles[0], "最新动漫")

    def test_anime_download_table_has_no_foreign_keys(self):
        connection = sqlite3.connect(self.catalog_path)
        try:
            self.assertEqual(
                connection.execute(
                    "PRAGMA foreign_key_list(anime_download)"
                ).fetchall(),
                [],
            )
            self.assertEqual(
                connection.execute(
                    "PRAGMA foreign_key_list(anime_download_episode)"
                ).fetchall(),
                [],
            )
        finally:
            connection.close()


class AdminDownloadApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.media = root / "download"
        self.media.mkdir()
        self.catalog_path = root / "catalog" / "downloads.sqlite3"
        SeriesCatalog(self.catalog_path)
        self.app = create_app(
            media_root=self.media,
            data_dir=root / "data",
            catalog_file=self.catalog_path,
            scan_on_startup=False,
            inspect_media=False,
            generate_thumbnails_on_scan=False,
            enable_transcoding=False,
            enable_download_worker=True,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_analyze_cancel_and_confirm_workflow(self):
        analysis = AnalysisResult(
            source_url="https://hanime1.me/watch?v=5001",
            source_site="hanime1.me",
            source_series_id=5001,
            title="预分析动漫",
            download_mode="playlist",
            declared_count=2,
            items=[
                AnalyzedEpisode(1, "第一话", "https://hanime1.me/watch?v=5001"),
                AnalyzedEpisode(2, "第二话", "https://hanime1.me/watch?v=5002"),
            ],
        )
        with (
            patch.object(
                self.app.state.admin_repository,
                "claim_next_download",
                return_value=None,
            ),
            TestClient(self.app) as client,
            patch.object(self.app.state.analyzer, "analyze", return_value=analysis),
        ):
            login = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "123456"},
            )
            self.assertEqual(login.status_code, 200)
            response = client.post(
                "/api/admin/downloads/analyze",
                json={"url": "https://hanime1.me/watch?v=5001"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(len(payload["items"]), 2)
            self.assertTrue(payload["analysis_token"])

            created = client.post(
                "/api/admin/downloads",
                json={"analysis_token": payload["analysis_token"]},
            )
            self.assertEqual(created.status_code, 201, created.text)
            task_id = created.json()["task_id"]
            episodes = self.app.state.admin_repository.download_episodes_all(task_id)
            self.assertEqual(len(episodes), 2)
            self.assertEqual(episodes[0]["status"], "pending")

            self.app.state.admin_repository.update_download_episode(
                task_id,
                1,
                status="failed",
                attempts=1,
                last_error="模拟下载失败",
            )
            retried = client.post(
                f"/api/admin/downloads/{task_id}/episodes/{episodes[0]['id']}/retry"
            )
            self.assertEqual(retried.status_code, 200, retried.text)
            self.assertEqual(retried.json()["status"], "queued")

            duplicate = client.post(
                "/api/admin/downloads",
                json={"analysis_token": payload["analysis_token"]},
            )
            self.assertEqual(duplicate.status_code, 400)

            cancelled = client.post(
                f"/api/admin/downloads/{task_id}/cancel"
            )
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual(cancelled.json()["status"], "cancelled")


class DownloadWorkerTests(unittest.TestCase):
    def test_worker_updates_task_progress_and_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog_path = root / "catalog" / "downloads.sqlite3"
            SeriesCatalog(catalog_path)
            repository = AdminRepository(catalog_path)
            repository.create_download(
                {
                    "source_url": "https://hanime1.me/watch?v=6001",
                    "source_site": "hanime1.me",
                    "source_series_id": 6001,
                    "download_mode": "playlist",
                    "title": "后台任务",
                    "items": [
                        {
                            "index": 1,
                            "title": "第一话",
                            "url": "https://hanime1.me/watch?v=6001",
                        },
                        {
                            "index": 2,
                            "title": "第二话",
                            "url": "https://hanime1.me/watch?v=6002",
                        },
                    ],
                }
            )
            task = repository.claim_next_download()
            self.assertIsNotNone(task)
            worker = DownloadTaskWorker(
                repository,
                create_app(
                    media_root=root / "download",
                    data_dir=root / "data",
                    catalog_file=catalog_path,
                    scan_on_startup=False,
                    inspect_media=False,
                    generate_thumbnails_on_scan=False,
                    enable_transcoding=False,
                    enable_download_worker=False,
                ).state.config,
            )
            class FakeDownloader:
                def __init__(self, **kwargs):
                    self.event = kwargs["on_episode_event"]

                def run(self):
                    for index, title in enumerate(["第一话", "第二话"], start=1):
                        self.event(
                            {
                                "phase": "started",
                                "index": index,
                                "total": 2,
                                "title": title,
                            }
                        )
                        self.event(
                            {
                                "phase": "progress",
                                "episode_index": index,
                                "downloaded_bytes": 500,
                                "total_bytes": 1000,
                                "percent": 50.0,
                                "speed_bytes_per_second": 100,
                                "eta_seconds": 5,
                                "media_url": "https://example.test/video.mp4",
                            }
                        )
                        self.event(
                            {
                                "phase": "finished",
                                "index": index,
                                "episode_index": index,
                                "total": 2,
                                "title": title,
                                "outcome": "success",
                                "file_size_bytes": 1000,
                                "file_path": f"/tmp/episode-{index}.mp4",
                                "engine": "direct",
                            }
                        )
                    return {"success": 2, "failed": 0, "skipped": 0}

            with patch("app.services.download_tasks.SeriesDownloader", FakeDownloader):
                worker._execute(task)

            page = repository.downloads_page("后台任务", 1, 30)
            row = page.items[0]
            self.assertEqual(row["status"], "success")
            self.assertEqual(row["completed_count"], 2)
            self.assertEqual(row["progress_percent"], 100.0)
            child_rows = repository.download_episodes_all(row["id"])
            self.assertEqual(
                [child["status"] for child in child_rows],
                ["success", "success"],
            )
            self.assertEqual(
                [child["file_size_bytes"] for child in child_rows],
                [1000, 1000],
            )


if __name__ == "__main__":
    unittest.main()
