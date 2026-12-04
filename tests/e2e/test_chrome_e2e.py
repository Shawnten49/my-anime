from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from downloader.browser import find_chrome_executable
from shared.paths import PROJECT_ROOT


ROOT = PROJECT_ROOT


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        return


class _RetryOnceHandler(_QuietHandler):
    failed_episode_two = False

    def do_GET(self):
        is_downloader_request = self.headers.get("Accept") == "video/*,*/*;q=0.8"
        if (
            self.path.endswith("/episode2.mp4")
            and is_downloader_request
            and not type(self).failed_episode_two
        ):
            type(self).failed_episode_two = True
            self.send_response(503)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"injected retry")
            return
        return super().do_GET()


@unittest.skipUnless(os.environ.get("RUN_CHROME_E2E") == "1", "set RUN_CHROME_E2E=1")
class ChromeEndToEndTests(unittest.TestCase):
    def test_chrome_downloads_catalog_in_order_and_resumes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / "site"
            media = site / "media"
            output = root / "output"
            profile = root / "profile"
            media.mkdir(parents=True)
            (media / "episode1.mp4").write_bytes(b"episode-one" * 20_000)
            (media / "episode2.mp4").write_bytes(b"episode-two" * 20_000)
            playlist = """
                <div class="video-playlist-wrapper">
                  <div class="video-playlist-top"><a href="#">测试动画</a></div>
                  <span>2 个视频</span>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page1.html?v=1001">第一集</a>
                  </h4></div>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page2.html?v=1002">第二集</a>
                  </h4></div>
                </div>
            """
            (site / "page1.html").write_text(
                f"""
                <!doctype html><html><head><meta charset="utf-8">
                <meta property="og:site_name" content="测试站">
                <title>测试动画 - 第01话 - 测试站</title></head>
                <body><video src="/media/episode1.mp4" preload="auto" muted></video>
                {playlist}</body></html>
                """,
                encoding="utf-8",
            )
            (site / "page2.html").write_text(
                f"""
                <!doctype html><html><head><meta charset="utf-8">
                <meta property="og:site_name" content="测试站">
                <title>测试动画 - 第02话 - 测试站</title></head>
                <body><video src="/media/episode2.mp4" preload="auto" muted></video>
                {playlist}</body></html>
                """,
                encoding="utf-8",
            )

            _RetryOnceHandler.failed_episode_two = False
            handler = partial(_RetryOnceHandler, directory=str(site))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/page1.html?v=1001"
                command = [
                    sys.executable,
                    "-m",
                    "downloader",
                    url,
                    "--output-dir",
                    str(output),
                    "--profile-dir",
                    str(profile),
                    "--headless",
                    "--retries",
                    "2",
                    "--retry-delay",
                    "0",
                    "--wait-media",
                    "3",
                ]
                env = os.environ.copy()
                env["PYTHONPATH"] = str(ROOT)
                first = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
                self.assertIn("重试 2/2", first.stdout)
                self.assertIn("[PROGRESS]", first.stdout)
                self.assertIn("下载汇总", first.stdout)

                series_directory = output / "测试动画"
                videos = sorted(series_directory.glob("*.mp4"))
                self.assertEqual(
                    [path.name for path in videos],
                    ["01-第一集.mp4", "02-第二集.mp4"],
                )
                self.assertEqual(videos[0].read_bytes(), b"episode-one" * 20_000)
                self.assertEqual(videos[1].read_bytes(), b"episode-two" * 20_000)

                connection = sqlite3.connect(output / ".catalog" / "downloads.sqlite3")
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
                        (1001, 1001, 1, "success", 220_000),
                        (1002, 1001, 2, "success", 220_000),
                    ],
                )

                first_mtime = videos[0].stat().st_mtime_ns
                second = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
                self.assertIn("已完成，跳过", second.stdout)
                self.assertEqual(first_mtime, videos[0].stat().st_mtime_ns)

                logs = sorted((output / "logs").glob("download-*.log"))
                self.assertEqual(len(logs), 2)
                self.assertIn("进度", logs[0].read_text(encoding="utf-8"))
                self.assertIn("下载汇总", logs[0].read_text(encoding="utf-8"))
                latest_summary = json.loads(
                    (output / "logs" / "latest-summary.json").read_text(encoding="utf-8")
                )
                self.assertEqual(latest_summary["status"], "success")
                self.assertEqual(latest_summary["counts"]["skipped"], 2)
                self.assertTrue((output / "logs" / "summary.log").is_file())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_chrome_rejects_middle_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / "site"
            media = site / "media"
            output = root / "output"
            profile = root / "profile"
            media.mkdir(parents=True)
            (media / "episode1.mp4").write_bytes(b"episode-one" * 10_000)
            (media / "episode2.mp4").write_bytes(b"episode-two" * 10_000)
            playlist = """
                <div class="video-playlist-wrapper">
                  <span>2 个视频</span>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page1.html?v=2001">测试动画 1</a>
                  </h4></div>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page2.html?v=2002">测试动画 2</a>
                  </h4></div>
                </div>
            """
            (site / "page2.html").write_text(
                f"""
                <!doctype html><html><head><meta charset="utf-8">
                <title>测试动画 ＃2</title></head><body>
                <video src="/media/episode2.mp4" preload="auto" muted></video>
                {playlist}</body></html>
                """,
                encoding="utf-8",
            )
            (site / "page1.html").write_text(
                f"""
                <!doctype html><html><head><meta charset="utf-8">
                <title>测试动画 ＃1</title></head><body>
                <video src="/media/episode1.mp4" preload="auto" muted></video>
                {playlist}</body></html>
                """,
                encoding="utf-8",
            )

            handler = partial(_QuietHandler, directory=str(site))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/page2.html?v=2002"
                command = [
                    sys.executable,
                    "-m",
                    "downloader",
                    url,
                    "--output-dir",
                    str(output),
                    "--profile-dir",
                    str(profile),
                    "--headless",
                    "--retries",
                    "1",
                    "--retry-delay",
                    "0",
                    "--wait-media",
                    "3",
                ]
                env = os.environ.copy()
                env["PYTHONPATH"] = str(ROOT)
                result = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("不是播放清单第一集", result.stderr)
                self.assertIn("page1.html?v=2001", result.stderr)
                self.assertFalse((output / "测试动画").exists())
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_chrome_single_page_downloads_only_current_video(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / "site"
            media = site / "media"
            output = root / "output"
            profile = root / "profile"
            media.mkdir(parents=True)
            (media / "episode1.mp4").write_bytes(b"episode-one" * 10_000)
            (media / "episode2.mp4").write_bytes(b"episode-two" * 10_000)
            playlist = """
                <div class="video-playlist-wrapper">
                  <span>2 个视频</span>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page1.html?v=2101">单页测试 1</a>
                  </h4></div>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page2.html?v=2102">单页测试 2</a>
                  </h4></div>
                </div>
            """
            (site / "page1.html").write_text(
                f"""
                <!doctype html><html><head><meta charset="utf-8">
                <title>单页测试 1</title></head><body>
                <video src="/media/episode1.mp4" preload="auto" muted></video>
                {playlist}</body></html>
                """,
                encoding="utf-8",
            )
            (site / "page2.html").write_text(
                f"""
                <!doctype html><html><head><meta charset="utf-8">
                <title>单页测试 2</title></head><body>
                <h1 id="shareBtn-title">[字幕组][日期]Current Video[中文字幕]</h1>
                <a class="single-video-tag" href="#">BDSM (6)</a>
                <a class="single-video-tag" href="#">中文字幕 (5)</a>
                <video src="/media/episode2.mp4" preload="auto" muted></video>
                {playlist}</body></html>
                """,
                encoding="utf-8",
            )
            handler = partial(_QuietHandler, directory=str(site))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/page2.html?v=2102"
                command = [
                    sys.executable,
                    "-m",
                    "downloader",
                    url,
                    "--single-page",
                    "--output-dir",
                    str(output),
                    "--profile-dir",
                    str(profile),
                    "--headless",
                    "--retries",
                    "1",
                    "--retry-delay",
                    "0",
                    "--wait-media",
                    "3",
                ]
                env = os.environ.copy()
                env["PYTHONPATH"] = str(ROOT)
                result = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("下载模式: 单页模式", result.stdout)
                videos = list(output.glob("单页视频/*/*.mp4"))
                self.assertEqual(len(videos), 1)
                self.assertEqual(videos[0].parent.name, "2102-Current Video")
                self.assertEqual(videos[0].name, "2102-Current Video.mp4")
                self.assertEqual(videos[0].read_bytes(), b"episode-two" * 10_000)
                connection = sqlite3.connect(output / ".catalog" / "downloads.sqlite3")
                try:
                    rows = connection.execute(
                        """
                        SELECT e.source_video_id, s.source_series_id,
                               s.download_mode, e.sort_order, e.file_path
                        FROM anime_episode AS e
                        JOIN anime_series AS s ON s.id = e.series_id
                        """
                    ).fetchall()
                finally:
                    connection.close()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][:4], (2102, 2102, "single", 1))
                connection = sqlite3.connect(output / ".catalog" / "downloads.sqlite3")
                try:
                    tags = connection.execute(
                        """
                        SELECT t.tag_name
                        FROM anime_series_tag AS st
                        JOIN anime_tag AS t ON t.id = st.tag_id
                        JOIN anime_series AS s ON s.id = st.series_id
                        WHERE s.source_series_id = 2102
                          AND s.download_mode = 'single'
                        ORDER BY t.tag_name
                        """
                    ).fetchall()
                finally:
                    connection.close()
                self.assertEqual(tags, [("BDSM",), ("中文字幕",)])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_chrome_can_attach_to_existing_cdp_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / "site"
            media = site / "media"
            output = root / "output"
            cdp_profile = root / "cdp-profile"
            media.mkdir(parents=True)
            (media / "episode1.mp4").write_bytes(b"cdp-episode" * 10_000)
            (site / "page1.html").write_text(
                """
                <!doctype html><html><head><meta charset="utf-8">
                <title>CDP测试 ＃1</title></head><body>
                <video src="/media/episode1.mp4" preload="auto" muted></video>
                <div class="video-playlist-wrapper">
                  <span>1 个视频</span>
                  <div class="playlist-video-card"><h4 class="video-title">
                    <a href="/page1.html?v=3001">CDP第一集</a>
                  </h4></div>
                </div>
                </body></html>
                """,
                encoding="utf-8",
            )
            handler = partial(_QuietHandler, directory=str(site))
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                cdp_port = probe.getsockname()[1]
            chrome_process = subprocess.Popen(
                [
                    find_chrome_executable(),
                    "--headless=new",
                    f"--remote-debugging-port={cdp_port}",
                    f"--user-data-dir={cdp_profile}",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(50):
                    try:
                        urllib.request.urlopen(
                            f"http://127.0.0.1:{cdp_port}/json/version",
                            timeout=0.2,
                        ).close()
                        break
                    except OSError:
                        time.sleep(0.1)
                else:
                    self.fail("Chrome CDP endpoint did not start")

                url = f"http://127.0.0.1:{server.server_port}/page1.html?v=3001"
                command = [
                    sys.executable,
                    "-m",
                    "downloader",
                    url,
                    "--output-dir",
                    str(output),
                    "--profile-dir",
                    str(root / "unused-profile"),
                    "--cdp-url",
                    f"http://127.0.0.1:{cdp_port}",
                    "--headless",
                    "--retries",
                    "1",
                    "--retry-delay",
                    "0",
                    "--wait-media",
                    "3",
                ]
                env = os.environ.copy()
                env["PYTHONPATH"] = str(ROOT)
                result = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                videos = sorted((output / "CDP测试").glob("*.mp4"))
                self.assertEqual([path.name for path in videos], ["01-CDP第一集.mp4"])
            finally:
                chrome_process.terminate()
                try:
                    chrome_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    chrome_process.kill()
                    chrome_process.wait(timeout=5)
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
