from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, TextIO


def format_bytes(value: Optional[float]) -> str:
    if value is None or value < 0:
        return "未知"
    size = float(value)
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TiB"


def format_duration(value: Optional[float]) -> str:
    if value is None or value < 0:
        return "未知"
    seconds = int(value)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_progress(
    downloaded: float,
    total: Optional[float],
    speed: Optional[float] = None,
    eta: Optional[float] = None,
) -> str:
    if total and total > 0:
        percentage = min(100.0, max(0.0, downloaded / total * 100))
        message = f"进度 {percentage:5.1f}% | {format_bytes(downloaded)} / {format_bytes(total)}"
    else:
        message = f"进度 {format_bytes(downloaded)} / 未知大小"
    if speed is not None and speed > 0:
        message += f" | {format_bytes(speed)}/s"
    if eta is not None and eta > 0:
        message += f" | 剩余 {format_duration(eta)}"
    return message


class RunLogger:
    def __init__(
        self,
        path: Path,
        echo: bool = True,
        stream: Optional[TextIO] = None,
    ):
        self.path = path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.summary_json_path = self.path.with_suffix(".summary.json")
        self.latest_summary_path = self.path.parent / "latest-summary.json"
        self.summary_log_path = self.path.parent / "summary.log"
        self.stream = stream if stream is not None else sys.stdout
        self.echo = echo
        self._lock = threading.Lock()
        self._handle = self.path.open("a", encoding="utf-8", buffering=1)

    def _format_line(self, level: str, message: str) -> str:
        timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
        return f"{timestamp} [{level}] {message}"

    def log(self, message: str, level: str = "INFO") -> None:
        line = self._format_line(level, message)
        with self._lock:
            self._handle.write(line + "\n")
            self._handle.flush()
            if self.echo:
                print(line, file=self.stream, flush=True)

    def info(self, message: str) -> None:
        self.log(message, "INFO")

    def warning(self, message: str) -> None:
        self.log(message, "WARN")

    def error(self, message: str) -> None:
        self.log(message, "ERROR")

    def progress(self, message: str) -> None:
        self.log(message, "PROGRESS")

    def write_summary(self, summary: Dict[str, Any]) -> None:
        summary = dict(summary)
        summary["log_file"] = str(self.path)
        summary["summary_file"] = str(self.summary_json_path)
        summary["summary_log"] = str(self.summary_log_path)
        _write_json_atomic(self.summary_json_path, summary)
        _write_json_atomic(self.latest_summary_path, summary)

        report = format_summary_report(summary)
        with self._lock:
            with self.summary_log_path.open("a", encoding="utf-8") as handle:
                handle.write(report)
                handle.write("\n\n")
        self.info(report)

    def close(self) -> None:
        with self._lock:
            if not self._handle.closed:
                self._handle.flush()
                self._handle.close()

    def __enter__(self) -> "RunLogger":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def _write_json_atomic(path: Path, value: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def format_summary_report(summary: Dict[str, Any]) -> str:
    counts = summary.get("counts") or {}
    status_labels = {
        "success": "成功",
        "partial": "部分失败",
        "failed": "失败",
        "interrupted": "已中断",
    }
    status = status_labels.get(str(summary.get("status")), str(summary.get("status") or "未知"))
    lines = [
        "==================== 下载汇总 ====================",
        f"运行状态: {status}",
        f"开始时间: {summary.get('started_at', '未知')}",
        f"结束时间: {summary.get('finished_at', '未知')}",
        f"总耗时: {format_duration(summary.get('elapsed_seconds'))}",
        f"起始链接: {summary.get('start_url', '')}",
        f"遍历方向: {summary.get('direction', '')}",
        f"下载模式: {summary.get('download_mode', 'playlist')}",
        f"系列名称: {summary.get('series_name', '未知')}",
        f"系列目录: {summary.get('series_directory', '')}",
        f"下载清单: {summary.get('catalog_file', '')}",
        f"处理清单项: {int(counts.get('pages', 0))}",
        f"新完成: {int(counts.get('success', 0))}",
        f"已跳过: {int(counts.get('skipped', 0))}",
        f"下载失败: {int(counts.get('failed', 0))}",
        f"停止原因: {summary.get('stop_reason', '')}",
    ]

    episodes: List[Dict[str, Any]] = summary.get("episodes") or []
    failures = [episode for episode in episodes if episode.get("outcome") == "failed"]
    if failures:
        lines.append("失败列表:")
        for episode in failures:
            lines.append(
                f"  - {episode.get('episode', '')} | {episode.get('title', '')} | "
                f"{episode.get('error', '')}"
            )

    lines.extend(
        [
            f"详细日志: {summary.get('log_file', '')}",
            f"JSON 摘要: {summary.get('summary_file', '')}",
            f"累计汇总: {summary.get('summary_log', '')}",
            "==================================================",
        ]
    )
    return "\n".join(lines)
