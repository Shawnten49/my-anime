from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from shared.paths import DEFAULT_CATALOG_PATH

from . import __version__
from .browser import ChromeSeriesBrowser
from .catalog import SeriesCatalog


def sync_tags(
    catalog_path: Path,
    cdp_url: str,
    profile_dir: Path,
    retries: int,
    retry_delay: float,
    log_path: Path,
    headless: bool = False,
) -> Dict[str, Any]:
    catalog_path = catalog_path.expanduser().resolve()
    catalog = SeriesCatalog(catalog_path)
    roots = catalog.series_roots()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started_at = datetime.now().astimezone()
    results = []
    failures = 0

    def log(message: str) -> None:
        line = (
            datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")
            + " "
            + message
        )
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        print(line, flush=True)

    log(f"分类标签同步开始 | 动漫数量={len(roots)}")
    with ChromeSeriesBrowser(
        profile_dir=profile_dir,
        headless=headless,
        cdp_url=cdp_url,
    ) as browser:
        for index, item in enumerate(roots, start=1):
            tags: List[str] = []
            error = ""
            for attempt in range(1, retries + 1):
                try:
                    browser.goto(item["url"])
                    browser.page.wait_for_timeout(700)
                    tags = browser.read_site_tags()
                    if tags:
                        break
                except Exception as exc:
                    error = str(exc)
                if attempt < retries:
                    time.sleep(retry_delay)
            if tags:
                saved = catalog.replace_series_tags(item["series_key"], tags)
                log(
                    f"[{index:03d}/{len(roots):03d}] {item['title']} | "
                    f"{'、'.join(saved)}"
                )
                status = "success"
            else:
                failures += 1
                error = error or "页面没有找到 .single-video-tag"
                log(
                    f"[{index:03d}/{len(roots):03d}] 失败 | "
                    f"{item['url']} | {error}"
                )
                status = "failed"
            results.append({**item, "tags": tags, "status": status, "error": error})

    removed_tags = catalog.cleanup_unused_tags()
    finished_at = datetime.now().astimezone()
    summary = {
        "status": "success" if failures == 0 else "partial",
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "elapsed_seconds": round((finished_at - started_at).total_seconds(), 3),
        "counts": {
            "total": len(roots),
            "success": len(roots) - failures,
            "failed": failures,
        },
        "items": results,
        "log_file": str(log_path),
        "unused_tags_removed": removed_tags,
    }
    summary_path = log_path.with_suffix(".summary.json")
    summary["summary_file"] = str(summary_path)
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    log(
        f"分类标签同步结束 | 成功={summary['counts']['success']} | "
        f"失败={failures} | 摘要={summary_path}"
    )
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-series-tag-sync",
        description="使用真实 Chrome 同步动漫页面的分类标签。",
    )
    parser.add_argument(
        "--catalog-file",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
    )
    parser.add_argument(
        "--cdp-url",
        default="http://127.0.0.1:9222",
    )
    parser.add_argument(
        "--profile-dir",
        type=Path,
        default=Path(".chrome-profile"),
    )
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--retry-delay", type=float, default=2.0)
    parser.add_argument(
        "--log-file",
        type=Path,
        help="同步日志路径（默认 data/logs/tag-sync-时间.log）",
    )
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    catalog_path = args.catalog_file.expanduser().resolve()
    if not catalog_path.is_file():
        parser.error(f"下载清单数据库不存在: {catalog_path}")
    log_path = (
        args.log_file
        or catalog_path.parent.parent
        / "logs"
        / (
            "tag-sync-"
            + datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
            + ".log"
        )
    ).expanduser().resolve()
    try:
        summary = sync_tags(
            catalog_path=catalog_path,
            cdp_url=args.cdp_url,
            profile_dir=args.profile_dir,
            retries=max(1, args.retries),
            retry_delay=max(0.0, args.retry_delay),
            log_path=log_path,
            headless=args.headless,
        )
    except Exception as exc:
        print(f"分类标签同步失败: {exc}")
        return 1
    return 0 if summary["counts"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
