from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from downloader.run_logging import (
    RunLogger,
    format_bytes,
    format_duration,
    format_progress,
)


class RunLoggingTests(unittest.TestCase):
    def test_progress_formatting(self):
        self.assertEqual(format_bytes(1536), "1.5 KiB")
        self.assertEqual(format_duration(3725), "01:02:05")
        message = format_progress(5 * 1024 * 1024, 10 * 1024 * 1024, 1024 * 1024, 5)
        self.assertIn("50.0%", message)
        self.assertIn("5.0 MiB / 10.0 MiB", message)
        self.assertIn("剩余 00:05", message)

    def test_run_logger_writes_detailed_summary_and_json_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stream = io.StringIO()
            logger = RunLogger(root / "logs" / "run.log", echo=True, stream=stream)
            logger.info("下载任务开始")
            logger.progress("进度 50.0% | 5.0 MiB / 10.0 MiB")
            summary = {
                "status": "success",
                "started_at": "2026-10-27T20:00:00+08:00",
                "finished_at": "2026-10-27T20:01:00+08:00",
                "elapsed_seconds": 60,
                "start_url": "https://example.com/1",
                "direction": "next",
                "series_name": "测试动画",
                "series_directory": str(root / "测试动画"),
                "counts": {"pages": 2, "success": 2, "skipped": 0, "failed": 0},
                "stop_reason": "没有下一话",
                "episodes": [],
            }
            logger.write_summary(summary)
            logger.close()

            detailed = (root / "logs" / "run.log").read_text(encoding="utf-8")
            self.assertIn("[INFO]", detailed)
            self.assertIn("[PROGRESS]", detailed)
            self.assertIn("下载汇总", detailed)
            self.assertIn("新完成: 2", stream.getvalue())

            summary_json = json.loads(
                (root / "logs" / "run.summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary_json["status"], "success")
            self.assertTrue((root / "logs" / "latest-summary.json").is_file())
            self.assertIn(
                "测试动画",
                (root / "logs" / "summary.log").read_text(encoding="utf-8"),
            )


if __name__ == "__main__":
    unittest.main()
