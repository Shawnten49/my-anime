from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from shared.paths import DEFAULT_SITE_DATA_DIR

from .application import create_app
from .config import DEFAULT_HOST, DEFAULT_MEDIA_ROOT, DEFAULT_PORT, LibraryConfig
from .services.server_control import (
    ServerAlreadyRunningError,
    register_server,
    stop_server,
    unregister_server,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-anime-library",
        description="浏览和播放下载目录中的本地动漫视频。",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("serve", "stop", "close", "prepare"),
        default="serve",
        help="serve 启动网站，stop/close 关闭网站，prepare 批量准备兼容视频",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_MEDIA_ROOT,
        help=f"视频根目录（默认: {DEFAULT_MEDIA_ROOT}）",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_SITE_DATA_DIR,
        help=f"数据库和缓存目录（默认: {DEFAULT_SITE_DATA_DIR}）",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"监听地址（默认: {DEFAULT_HOST}）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"监听端口（默认: {DEFAULT_PORT}）",
    )
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="只扫描媒体库并退出，不启动网站",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="关闭正在运行的本地动漫库",
    )
    parser.add_argument(
        "--no-media-probe",
        action="store_true",
        help="跳过 FFprobe 媒体信息读取，适合快速建立索引",
    )
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    config = LibraryConfig.from_root(args.root, args.data_dir)
    if args.stop or args.command in {"stop", "close"}:
        try:
            message = stop_server(config.data_dir)
        except RuntimeError as exc:
            print(exc)
            return 1
        print(message)
        return 0

    application = create_app(
        media_root=args.root,
        data_dir=args.data_dir,
        scan_on_startup=not args.scan_only,
        inspect_media=not args.no_media_probe,
    )
    if args.scan_only:
        scanner = application.state.scanner
        result = scanner.scan("cli")
        print(
            f"扫描完成：{result.series_count} 个动漫，"
            f"{result.episode_count} 个视频，"
            f"耗时 {result.elapsed_seconds:.2f} 秒"
        )
        print(
            f"新增动漫 {result.added_series}，更新动漫 {result.updated_series}，"
            f"移除动漫 {result.removed_series}；新增集数 {result.added_episodes}，"
            f"更新集数 {result.updated_episodes}，移除集数 {result.removed_episodes}；"
            f"生成缩略图 {result.thumbnails_created}"
        )
        if result.errors:
            print(f"扫描警告：{len(result.errors)} 项")
            for error in result.errors:
                print(f"  - {error}")
        return 0
    if args.command == "prepare":
        scanner = application.state.scanner
        compatibility = application.state.compatibility
        result = scanner.scan("prepare")
        episodes = application.state.repository.all_episodes()
        queued = compatibility.enqueue_all(episodes)
        print(
            f"媒体准备开始：{result.series_count} 部动漫，"
            f"{result.episode_count} 集，新排队 {queued} 集"
        )
        last_progress = None
        while not compatibility.wait_until_idle(timeout=2):
            summary = compatibility.summary(episodes)
            progress = (
                summary.get("ready", 0) + summary.get("native", 0),
                summary.get("queued", 0) + summary.get("processing", 0),
                summary.get("failed", 0),
            )
            if progress != last_progress:
                print(
                    f"已就绪 {progress[0]} 集，"
                    f"排队或转换中 {progress[1]} 集，失败 {progress[2]} 集"
                )
                last_progress = progress
        summary = compatibility.summary(episodes)
        print(
            f"媒体准备完成：已就绪 "
            f"{summary.get('ready', 0) + summary.get('native', 0)} 集，"
            f"失败 {summary.get('failed', 0)} 集"
        )
        return 0 if summary.get("failed", 0) == 0 else 1
    try:
        pid_path = register_server(
            config.data_dir,
            host=args.host,
            port=args.port,
        )
    except ServerAlreadyRunningError as exc:
        print(exc)
        return 1
    try:
        print(f"本地动漫库: http://{args.host}:{args.port}")
        print("关闭网站: local-anime-library stop")
        uvicorn.run(application, host=args.host, port=args.port, log_level="info")
    finally:
        unregister_server(pid_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
