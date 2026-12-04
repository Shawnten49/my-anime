from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

from shared.paths import DEFAULT_MEDIA_ROOT

from . import __version__
from .services.series import DownloadSettings, SeriesDownloader


DEFAULT_DOWNLOAD_ROOT = DEFAULT_MEDIA_ROOT


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("必须是大于 0 的整数")
    return number


def _positive_float(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("不能小于 0")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chrome-series-downloader",
        description="从播放清单第一集开始，按数据库清单顺序下载整个视频系列。",
    )
    parser.add_argument("url", help="播放清单第一集的视频详情页 URL")
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=DEFAULT_DOWNLOAD_ROOT,
        help=f"下载根目录（默认: {DEFAULT_DOWNLOAD_ROOT}）",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        help="旧版 JSON 状态文件，仅用于首次导入（默认: data/legacy/）",
    )
    parser.add_argument(
        "--catalog-file",
        type=Path,
        help="SQLite 下载清单路径（默认: data/catalog/downloads.sqlite3）",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        help="本次运行详细日志路径（默认: data/logs/）",
    )
    parser.add_argument(
        "--progress-interval",
        type=_positive_float,
        default=2.0,
        help="下载进度日志间隔秒数，设为 0 可记录每次更新（默认: 2）",
    )
    parser.add_argument(
        "--profile-dir",
        type=Path,
        default=Path(".chrome-profile"),
        help="专用 Chrome 用户目录，用于保存登录态（默认: .chrome-profile）",
    )
    parser.add_argument(
        "--cdp-url",
        help=(
            "连接已由用户手动启动的 Chrome，例如 http://127.0.0.1:9222；"
            "用于复用已经通过正常访问验证的会话"
        ),
    )
    parser.add_argument(
        "--direction",
        choices=("next", "prev"),
        default="next",
        help="只支持 next；prev 已停用",
    )
    parser.add_argument(
        "--single-page",
        "--current-page-only",
        dest="single_page",
        action="store_true",
        help="只下载当前页面视频，不读取播放清单",
    )
    parser.add_argument(
        "--series-name",
        help="系列二级目录名；默认从首集页面标题自动提取",
    )
    parser.add_argument(
        "--episode-name",
        help="已停用：集数名称统一取自播放清单",
    )
    parser.add_argument(
        "--link-selector",
        help="已停用；下载顺序统一来自播放清单",
    )
    parser.add_argument(
        "--next-selector",
        help="已停用；下载顺序统一来自播放清单",
    )
    parser.add_argument(
        "--prev-selector",
        help="已停用；不支持从中间集向前下载",
    )
    parser.add_argument(
        "--play-selector",
        help="播放按钮的 CSS 选择器；用于触发视频请求",
    )
    parser.add_argument(
        "--max-pages",
        type=_positive_int,
        default=500,
        help="最多处理的页面数，防止循环或误抓（默认: 500）",
    )
    parser.add_argument(
        "--retries",
        type=_positive_int,
        default=3,
        help="每个视频及每次页面打开的最大尝试次数（默认: 3）",
    )
    parser.add_argument(
        "--retry-delay",
        type=_positive_float,
        default=3.0,
        help="重试间隔秒数（默认: 3）",
    )
    parser.add_argument(
        "--wait-media",
        type=_positive_float,
        default=15.0,
        help="每页等待视频源出现的秒数（默认: 15）",
    )
    parser.add_argument(
        "--navigation-timeout",
        type=_positive_float,
        default=45.0,
        help="页面导航超时秒数（默认: 45）",
    )
    parser.add_argument(
        "--chrome-executable",
        help="Chrome 可执行文件路径；默认自动查找 Google Chrome",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="无头运行；首次登录或部分站点建议保持有界面模式",
    )
    parser.add_argument(
        "--ignore-https-errors",
        action="store_true",
        help="忽略 HTTPS 证书错误，仅用于你信任的站点",
    )
    parser.add_argument(
        "--allow-cross-origin",
        action="store_true",
        help="已停用；下载 URL 统一来自播放清单",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略完成状态并重新下载",
    )
    parser.add_argument(
        "--proxy",
        help="Chrome 与下载器共用的代理，例如 http://127.0.0.1:7890",
    )
    parser.add_argument(
        "--download-engine",
        choices=("auto", "direct", "yt-dlp"),
        default="auto",
        help="MP4 默认直接下载，HLS/DASH 自动交给 yt-dlp（默认: auto）",
    )
    parser.add_argument(
        "--pause-on-first-page",
        action="store_true",
        help="首屏未发现视频时，暂停等待你在 Chrome 中登录和手动播放",
    )
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def _validated_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("URL 必须是完整的 http:// 或 https:// 地址")
    return value


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.direction != "next" and not args.single_page:
        parser.error("只支持从播放清单第一集向最后一集下载，--direction prev 已停用")
    if args.episode_name:
        parser.error("--episode-name 已停用；集数名称统一取自播放清单")
    try:
        start_url = _validated_url(args.url)
    except ValueError as exc:
        parser.error(str(exc))
        return 2

    selector = args.link_selector
    if not selector:
        selector = args.next_selector if args.direction == "next" else args.prev_selector
    settings = DownloadSettings(
        start_url=start_url,
        output_dir=args.output_dir,
        profile_dir=args.profile_dir,
        catalog_file=args.catalog_file,
        legacy_state_file=args.state_file,
        state_file=args.state_file,
        direction=args.direction,
        selector=selector,
        play_selector=args.play_selector,
        max_pages=args.max_pages,
        retries=args.retries,
        retry_delay=args.retry_delay,
        wait_media=args.wait_media,
        navigation_timeout_ms=int(args.navigation_timeout * 1000),
        headless=args.headless,
        chrome_executable=args.chrome_executable,
        ignore_https_errors=args.ignore_https_errors,
        allow_cross_origin=args.allow_cross_origin,
        force=args.force,
        proxy=args.proxy,
        download_engine=args.download_engine,
        pause_on_first_page=args.pause_on_first_page,
        series_name=args.series_name,
        log_file=args.log_file,
        progress_interval=args.progress_interval,
        cdp_url=args.cdp_url,
        episode_name=args.episode_name,
        single_page=args.single_page,
    )

    try:
        counts = SeriesDownloader(settings=settings).run()
    except KeyboardInterrupt:
        print("\n已由用户中断；状态文件已保留，可重新运行续传。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"运行失败: {exc}", file=sys.stderr)
        return 1
    return 0 if counts["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
