from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, TextIO
from urllib.parse import urlsplit

from shared.paths import DEFAULT_LOG_DIR, default_log_dir_for_output

from . import __version__
from .cli import DEFAULT_DOWNLOAD_ROOT
from .core import normalize_page_url
from .run_logging import format_duration


@dataclass(frozen=True)
class UrlEntry:
    line_number: int
    url: str
    normalized_url: str
    error: str = ""


@dataclass
class BatchItem:
    index: int
    line_number: int
    url: str
    status: str = "pending"
    exit_code: Optional[int] = None
    attempts: int = 0
    started_at: str = ""
    finished_at: str = ""
    elapsed_seconds: float = 0.0
    error: str = ""
    log_tail: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "line": self.line_number,
            "url": self.url,
            "status": self.status,
            "exit_code": self.exit_code,
            "attempts": self.attempts,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "error": self.error,
            "log_tail": self.log_tail,
        }


def load_urls(path: Path) -> List[UrlEntry]:
    entries: List[UrlEntry] = []
    seen = set()
    with path.expanduser().resolve().open("r", encoding="utf-8-sig") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            value = raw_line.strip()
            if not value or value.startswith("#"):
                continue
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in {"'", '"'}
            ):
                value = value[1:-1].strip()
            parts = urlsplit(value)
            error = ""
            normalized = ""
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                error = "不是有效的 http:// 或 https:// URL"
            else:
                normalized = normalize_page_url(value)
                if normalized in seen:
                    continue
                seen.add(normalized)
            entries.append(
                UrlEntry(
                    line_number=line_number,
                    url=value,
                    normalized_url=normalized,
                    error=error,
                )
            )
    return entries


class BatchLogger:
    def __init__(
        self,
        path: Path,
        echo: bool = True,
        stream: Optional[TextIO] = None,
    ):
        self.path = path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.summary_json_path = self.path.with_suffix(".summary.json")
        self.summary_text_path = self.path.with_suffix(".summary.log")
        self.latest_summary_path = self.path.parent / "latest-batch-summary.json"
        self.summary_log_path = self.path.parent / "batch-summary.log"
        self.echo = echo
        self.stream = stream or sys.stdout
        self.handle = self.path.open("a", encoding="utf-8", buffering=1)

    def _timestamp(self) -> str:
        return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")

    def log(self, message: str, level: str = "INFO") -> None:
        line = f"{self._timestamp()} [{level}] {message}"
        self.handle.write(line + "\n")
        self.handle.flush()
        if self.echo:
            print(line, file=self.stream, flush=True)

    def child_line(self, index: int, total: int, line: str) -> None:
        message = f"[{index:03d}/{total:03d}] {line.rstrip()}"
        self.handle.write(message + "\n")
        self.handle.flush()
        if self.echo:
            print(message, file=self.stream, flush=True)

    def write_summary(self, summary: Dict[str, Any]) -> None:
        summary = dict(summary)
        summary.update(
            {
                "log_file": str(self.path),
                "summary_file": str(self.summary_json_path),
                "summary_report": str(self.summary_text_path),
                "summary_log": str(self.summary_log_path),
            }
        )
        _write_json_atomic(self.summary_json_path, summary)
        _write_json_atomic(self.latest_summary_path, summary)
        report = format_batch_summary(summary)
        self.summary_text_path.write_text(report + "\n", encoding="utf-8")
        with self.summary_log_path.open("a", encoding="utf-8") as handle:
            handle.write(report)
            handle.write("\n\n")
        self.log(report)

    def close(self) -> None:
        if not self.handle.closed:
            self.handle.flush()
            self.handle.close()


def _write_json_atomic(path: Path, value: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def format_batch_summary(summary: Dict[str, Any]) -> str:
    counts = summary.get("counts") or {}
    status_labels = {
        "success": "成功",
        "partial": "部分失败",
        "failed": "失败",
        "interrupted": "已中断",
    }
    lines = [
        "==================== 批量下载汇总 ====================",
        f"运行状态: {status_labels.get(str(summary.get('status')), summary.get('status', ''))}",
        f"URL 文件: {summary.get('urls_file', '')}",
        f"下载模式: {'单页模式' if summary.get('single_page') else '播放清单模式'}",
        f"开始时间: {summary.get('started_at', '')}",
        f"结束时间: {summary.get('finished_at', '')}",
        f"总耗时: {format_duration(summary.get('elapsed_seconds'))}",
        f"总条目: {counts.get('total', 0)}",
        f"成功: {counts.get('success', 0)}",
        f"失败: {counts.get('failed', 0)}",
        (
            "成功率: "
            f"{int(counts.get('success', 0)) / max(1, int(counts.get('total', 0))) * 100:.1f}%"
        ),
        f"中断: {counts.get('interrupted', 0)}",
        f"未执行: {counts.get('pending', 0)}",
    ]
    items = summary.get("items") or []
    successes = [item for item in items if item.get("status") == "success"]
    failures = [
        item
        for item in items
        if item.get("status") in {"failed", "invalid", "interrupted"}
    ]
    if successes:
        lines.append("成功列表:")
        for item in successes:
            lines.append(
                f"  [OK] 第 {item.get('line')} 行 | {item.get('url')} | "
                f"{format_duration(item.get('elapsed_seconds'))}"
            )
    if failures:
        lines.append("失败列表:")
        for item in failures:
            lines.append(
                f"  [FAIL] 第 {item.get('line')} 行 | {item.get('url')} | "
                f"{item.get('error') or '未知错误'}"
            )
    lines.extend(
        [
            f"详细日志: {summary.get('log_file', '')}",
            f"JSON 摘要: {summary.get('summary_file', '')}",
            f"批次汇总日志: {summary.get('summary_report', '')}",
            f"累计汇总: {summary.get('summary_log', '')}",
            "======================================================",
        ]
    )
    return "\n".join(lines)


def _command_prefix(value: str) -> List[str]:
    parts = shlex.split(value)
    return parts or ["chrome-series-downloader"]


def build_download_command(
    command_prefix: Sequence[str],
    url: str,
    args: argparse.Namespace,
) -> List[str]:
    command = [*command_prefix, url, "--direction", "next"]
    if args.cdp_url:
        command.extend(["--cdp-url", args.cdp_url])
    if args.output_dir:
        command.extend(["--output-dir", str(args.output_dir)])
    if args.catalog_file:
        command.extend(["--catalog-file", str(args.catalog_file)])
    command.extend(["--retries", str(args.retries)])
    command.extend(["--retry-delay", str(args.retry_delay)])
    command.extend(["--wait-media", str(args.wait_media)])
    command.extend(["--progress-interval", str(args.progress_interval)])
    if args.headless:
        command.append("--headless")
    if args.force:
        command.append("--force")
    if args.single_page:
        command.append("--single-page")
    if args.proxy:
        command.extend(["--proxy", args.proxy])
    command.extend(["--download-engine", args.download_engine])
    command.extend(args.extra_arg or [])
    return command


def _run_one(
    item: BatchItem,
    command: List[str],
    logger: BatchLogger,
    total: int,
    attempts: int,
    working_dir: Path,
) -> None:
    item.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    started = time.monotonic()
    tail: List[str] = []
    last_error = ""
    for attempt in range(1, attempts + 1):
        item.attempts = attempt
        logger.log(
            f"[{item.index:03d}/{total:03d}] 开始第 {attempt}/{attempts} 次 | "
            f"第 {item.line_number} 行 | {item.url}",
            "START",
        )
        logger.log("命令: " + shlex.join(command), "CMD")
        try:
            process = subprocess.Popen(
                command,
                cwd=str(working_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError:
            item.status = "failed"
            item.error = f"下载命令不存在: {command[0]}"
            logger.log(item.error, "ERROR")
            break
        assert process.stdout is not None
        try:
            for line in process.stdout:
                logger.child_line(item.index, total, line)
                tail.append(line.rstrip())
                tail = tail[-30:]
                if "运行失败:" in line or "[ERROR]" in line:
                    last_error = line.strip()
            item.exit_code = process.wait()
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            item.status = "interrupted"
            item.error = "用户中断"
            item.exit_code = 130
            raise
        finally:
            process.stdout.close()
        if item.exit_code == 0:
            item.status = "success"
            item.error = ""
            break
        item.status = "failed"
        item.error = last_error or f"下载命令退出码 {item.exit_code}"
        logger.log(
            f"[{item.index:03d}/{total:03d}] 第 {attempt}/{attempts} 次失败: "
            f"{item.error}",
            "ERROR",
        )
        if attempt < attempts:
            logger.log(
                f"[{item.index:03d}/{total:03d}] 将重新执行整个命令",
                "WARN",
            )
    item.finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
    item.elapsed_seconds = time.monotonic() - started
    item.log_tail = tail
    logger.log(
        f"[{item.index:03d}/{total:03d}] 完成状态={item.status} | "
        f"耗时 {format_duration(item.elapsed_seconds)} | {item.url}",
        "DONE" if item.status == "success" else "ERROR",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-series-batch-downloader",
        description="从文本文件逐条读取 URL，并调用系列下载器顺序下载。",
    )
    parser.add_argument("urls_file", type=Path, help="每行一个网页 URL 的文本文件")
    parser.add_argument(
        "--command",
        default="chrome-series-downloader",
        help="要调用的下载命令（默认: chrome-series-downloader）",
    )
    parser.add_argument(
        "--cdp-url",
        default="http://127.0.0.1:9222",
        help="Chrome CDP 地址（默认: http://127.0.0.1:9222）",
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--catalog-file", type=Path)
    parser.add_argument(
        "--log-dir",
        type=Path,
        help=f"批量日志目录（默认: {DEFAULT_LOG_DIR}）",
    )
    parser.add_argument(
        "--batch-attempts",
        type=int,
        default=1,
        help="每条 URL 最多执行几次完整命令（默认: 1）",
    )
    parser.add_argument(
        "--sleep-min",
        type=float,
        default=1.0,
        help="每个 URL 完成后随机等待的最小秒数（默认: 1）",
    )
    parser.add_argument(
        "--sleep-max",
        type=float,
        default=10.0,
        help="每个 URL 完成后随机等待的最大秒数（默认: 10）",
    )
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--retry-delay", type=float, default=3.0)
    parser.add_argument("--wait-media", type=float, default=15.0)
    parser.add_argument("--progress-interval", type=float, default=2.0)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--single-page",
        action="store_true",
        help="对每个 URL 使用单页模式，不读取播放清单",
    )
    parser.add_argument("--proxy")
    parser.add_argument(
        "--download-engine",
        choices=("auto", "direct", "yt-dlp"),
        default="auto",
    )
    parser.add_argument(
        "--extra-arg",
        action="append",
        help="传给单条下载命令的附加参数，可重复使用",
    )
    parser.add_argument(
        "--working-dir",
        type=Path,
        default=Path.cwd(),
        help="执行下载命令的工作目录（默认: 当前目录）",
    )
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def main(
    argv=None,
    stream: Optional[TextIO] = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.batch_attempts < 1:
        parser.error("--batch-attempts 必须大于 0")
    if args.sleep_min < 0 or args.sleep_max < args.sleep_min:
        parser.error("随机等待参数必须满足 0 <= sleep-min <= sleep-max")
    urls_file = args.urls_file.expanduser().resolve()
    if not urls_file.is_file():
        parser.error(f"URL 文件不存在: {urls_file}")
    try:
        entries = load_urls(urls_file)
    except OSError as exc:
        parser.error(f"无法读取 URL 文件: {exc}")
    if not entries:
        parser.error("URL 文件中没有有效条目")

    if args.log_dir:
        log_root = args.log_dir
    elif args.output_dir:
        log_root = default_log_dir_for_output(args.output_dir)
    else:
        log_root = default_log_dir_for_output(DEFAULT_DOWNLOAD_ROOT)
    log_root = log_root.expanduser().resolve()
    timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    log_path = log_root / f"batch-{timestamp}.log"
    logger = BatchLogger(log_path, stream=stream)
    command_prefix = _command_prefix(args.command)
    started_at = datetime.now().astimezone()
    started_monotonic = time.monotonic()
    items: List[BatchItem] = []
    interrupted = False
    invalid = [entry for entry in entries if entry.error]
    valid = [entry for entry in entries if not entry.error]
    total = len(entries)
    logger.log(f"批量下载开始 | 文件={urls_file} | 总条目={total}")
    logger.log(f"有效 URL={len(valid)} | 无效行={len(invalid)}")
    for entry in invalid:
        item = BatchItem(
            index=len(items) + 1,
            line_number=entry.line_number,
            url=entry.url,
            status="invalid",
            error=entry.error,
        )
        items.append(item)
        logger.log(
            f"[{item.index:03d}/{total:03d}] 无效 URL | "
            f"第 {entry.line_number} 行 | {entry.url} | {entry.error}",
            "ERROR",
        )

    for valid_position, entry in enumerate(valid):
        item = BatchItem(
            index=len(items) + 1,
            line_number=entry.line_number,
            url=entry.url,
        )
        items.append(item)
        command = build_download_command(command_prefix, entry.url, args)
        try:
            _run_one(
                item,
                command,
                logger,
                total,
                args.batch_attempts,
                args.working_dir.expanduser().resolve(),
            )
            if valid_position < len(valid) - 1:
                wait_seconds = random.uniform(args.sleep_min, args.sleep_max)
                logger.log(
                    f"[{item.index:03d}/{total:03d}] "
                    f"随机等待 {wait_seconds:.1f} 秒后处理下一个 URL",
                    "WAIT",
                )
                time.sleep(wait_seconds)
        except KeyboardInterrupt:
            interrupted = True
            logger.log("批量下载被用户中断", "WARN")
            break

    counts = {
        "total": total,
        "success": sum(item.status == "success" for item in items),
        "failed": sum(item.status == "failed" for item in items),
        "invalid": sum(item.status == "invalid" for item in items),
        "interrupted": sum(item.status == "interrupted" for item in items),
        "pending": sum(item.status == "pending" for item in items),
    }
    if interrupted or counts["interrupted"]:
        status = "interrupted"
    elif counts["failed"] or counts["invalid"]:
        status = "partial" if counts["success"] else "failed"
    else:
        status = "success"
    summary = {
        "status": status,
        "urls_file": str(urls_file),
        "command": list(command_prefix),
        "cdp_url": args.cdp_url,
        "single_page": bool(args.single_page),
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "elapsed_seconds": round(time.monotonic() - started_monotonic, 3),
        "counts": counts,
        "items": [item.to_dict() for item in items],
    }
    try:
        logger.write_summary(summary)
    finally:
        logger.close()
    if interrupted:
        return 130
    return 0 if status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
