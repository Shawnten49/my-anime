from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from downloader.batch import (
    build_download_command,
    build_parser,
    load_urls,
    main,
)


class BatchDownloadTests(unittest.TestCase):
    def test_load_urls_skips_comments_duplicates_and_reports_invalid_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "urls.txt"
            path.write_text(
                """
                # comment
                https://example.com/watch?v=1001
                "https://example.com/watch?v=1002#player"
                https://example.com/watch?v=1002
                not-a-url
                """,
                encoding="utf-8",
            )

            entries = load_urls(path)

            self.assertEqual(len(entries), 3)
            self.assertEqual(entries[0].line_number, 3)
            self.assertEqual(entries[1].url, "https://example.com/watch?v=1002#player")
            self.assertTrue(entries[2].error)

    def test_download_command_matches_single_downloader_interface(self):
        args = build_parser().parse_args(
            [
                "urls.txt",
                "--cdp-url",
                "http://127.0.0.1:9222",
                "--retries",
                "4",
                "--single-page",
            ]
        )
        command = build_download_command(
            ["chrome-series-downloader"],
            "https://example.com/watch?v=1001",
            args,
        )
        self.assertEqual(command[:4], [
            "chrome-series-downloader",
            "https://example.com/watch?v=1001",
            "--direction",
            "next",
        ])
        self.assertIn("--cdp-url", command)
        self.assertIn("--single-page", command)
        self.assertEqual(command[command.index("--retries") + 1], "4")

    def test_batch_continues_after_failure_and_writes_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "fake_downloader.py"
            fake.write_text(
                """#!/usr/bin/env python3
import sys
url = sys.argv[1]
print(f"下载 {url}")
print("[PROGRESS] 进度 50.0%")
if "fail" in url:
    print("运行失败: simulated failure", file=sys.stderr)
    raise SystemExit(1)
print("下载汇总: 成功")
""",
                encoding="utf-8",
            )
            fake.chmod(0o755)
            urls = root / "urls.txt"
            urls.write_text(
                """
                # 批量测试
                https://example.com/ok
                https://example.com/fail
                invalid-url
                """,
                encoding="utf-8",
            )
            log_dir = root / "logs"
            output = io.StringIO()

            with (
                patch(
                    "downloader.batch.random.uniform",
                    return_value=4.2,
                ) as random_uniform,
                patch("downloader.batch.time.sleep") as sleep,
            ):
                code = main(
                    [
                        str(urls),
                        "--command",
                        str(fake),
                        "--cdp-url",
                        "http://127.0.0.1:9222",
                        "--log-dir",
                        str(log_dir),
                        "--working-dir",
                        str(root),
                    ],
                    stream=output,
                )

            self.assertEqual(code, 1)
            self.assertIn("批量下载开始", output.getvalue())
            self.assertIn("进度 50.0%", output.getvalue())
            self.assertIn("完成状态=success", output.getvalue())
            self.assertIn("随机等待 4.2 秒后处理下一个 URL", output.getvalue())
            random_uniform.assert_called_once_with(1.0, 10.0)
            sleep.assert_called_once_with(4.2)
            self.assertIn("运行失败: simulated failure", output.getvalue())
            summary = json.loads(
                (log_dir / "latest-batch-summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                summary["counts"],
                {
                    "total": 3,
                    "success": 1,
                    "failed": 1,
                    "invalid": 1,
                    "interrupted": 0,
                    "pending": 0,
                },
            )
            self.assertEqual(summary["status"], "partial")
            self.assertTrue(Path(summary["summary_file"]).is_file())
            self.assertTrue(Path(summary["summary_report"]).is_file())
            self.assertTrue((log_dir / "batch-summary.log").is_file())


if __name__ == "__main__":
    unittest.main()
