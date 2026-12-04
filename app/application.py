from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import LibraryConfig
from app.routers.auth import build_auth_router
from app.routers.admin_users import build_admin_users_router
from app.services.auth import AuthService, COOKIE_NAME
from app.media.compatibility import MediaCompatibilityService
from app.media.thumbnails import ThumbnailProvider
from app.presentation import format_duration, format_size, media_url, prepare_url, status_url
from app.repositories.admin_repository import AdminRepository
from app.repositories.catalog_repository import CatalogLibraryRepository
from app.repositories.migration_repository import MigrationRepository
from app.repositories.site_repository import LibraryRepository
from app.routers.admin import build_admin_router
from app.routers.admin_download_api import build_admin_download_api_router
from app.routers.admin_pages import build_admin_pages_router
from app.routers.admin_migration_api import build_admin_migration_api_router
from app.routers.covers import build_covers_router
from app.routers.library import build_library_router
from app.routers.media import build_media_router
from app.routers.pages import build_pages_router
from app.services.resources import LibraryResources
from app.services.scan import LibraryScanner
from app.services.download_tasks import AnalysisStore, DownloadTaskWorker
from app.services.migration_tasks import MigrationTaskWorker
from downloader.services.analysis import DEFAULT_ALLOWED_HOSTS, SeriesAnalyzer


logger = logging.getLogger("uvicorn.error")
WEB_DIR = Path(__file__).resolve().parent / "web"


def create_app(
    media_root: Optional[Path] = None,
    data_dir: Optional[Path] = None,
    scan_on_startup: bool = True,
    inspect_media: bool = True,
    generate_thumbnails_on_scan: bool = True,
    enable_transcoding: bool = True,
    catalog_file: Optional[Path] = None,
    enable_download_worker: bool = True,
) -> FastAPI:
    config = LibraryConfig.from_root(media_root, data_dir, catalog_file)
    auth_service = AuthService(config.database_path)
    repository = (
        CatalogLibraryRepository(config)
        if config.catalog_path.is_file()
        else LibraryRepository(config.database_path)
    )
    resources = LibraryResources(config.data_dir)
    thumbnails = ThumbnailProvider(
        config.thumbnail_dir,
        custom_dir=config.data_dir / "cache" / "custom-covers",
        ffmpeg_path=config.ffmpeg_path,
    )
    compatibility = MediaCompatibilityService(
        config.data_dir / "cache" / "transcoded",
        ffmpeg_path=config.ffmpeg_path,
        ffprobe_path=config.ffprobe_path,
        enabled=enable_transcoding,
        repository=repository,
        media_root=config.media_root,
        replace_originals=True,
        on_replaced=lambda: resources.write_catalog(repository),
    )
    scanner = LibraryScanner(
        config,
        repository,
        inspect_media=inspect_media,
        thumbnail_provider=thumbnails if generate_thumbnails_on_scan else None,
        resources=resources,
    )
    refresh_lock = threading.Lock()
    cover_lock = threading.Lock()
    catalog_mode = bool(getattr(repository, "catalog_mode", False))
    admin_repository = (
        AdminRepository(config.catalog_path)
        if catalog_mode
        else None
    )
    analysis_store = AnalysisStore()
    configured_hosts = {
        host.strip().lower()
        for host in os.getenv("DOWNLOAD_ALLOWED_HOSTS", "").split(",")
        if host.strip()
    }
    analyzer = SeriesAnalyzer(
        cdp_url=os.getenv("CHROME_CDP_URL") or None,
        profile_dir=Path(
            os.getenv("CHROME_PROFILE_DIR", str(Path.cwd() / ".chrome-profile"))
        ),
        allowed_hosts=configured_hosts or DEFAULT_ALLOWED_HOSTS,
    )
    download_worker = (
        DownloadTaskWorker(
            admin_repository,
            config,
            on_finished=lambda: scanner.scan("download-complete"),
        )
        if admin_repository and enable_download_worker
        else None
    )
    migration_repository = (
        MigrationRepository(config.catalog_path, config.media_root)
        if catalog_mode
        else None
    )
    migration_worker = (
        MigrationTaskWorker(
            migration_repository,
            on_finished=lambda: scanner.scan("migration-complete"),
        )
        if migration_repository and enable_download_worker
        else None
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        auth_service.initialize()
        repository.initialize()
        if scan_on_startup:
            logger.info("开始启动扫描媒体库: %s", config.media_root)
            try:
                application.state.last_scan_report = await run_in_threadpool(
                    scanner.scan,
                    "startup",
                )
                result = application.state.last_scan_report
                logger.info(
                    "媒体库扫描完成: %s 部动漫, %s 集 | "
                    "新增动漫 %s, 更新动漫 %s, 移除动漫 %s | "
                    "新增集数 %s, 更新集数 %s, 移除集数 %s | "
                    "缩略图 %s | 耗时 %.3f 秒",
                    result.series_count,
                    result.episode_count,
                    result.added_series,
                    result.updated_series,
                    result.removed_series,
                    result.added_episodes,
                    result.updated_episodes,
                    result.removed_episodes,
                    result.thumbnails_created,
                    result.elapsed_seconds,
                )
                if result.errors:
                    logger.warning(
                        "媒体库扫描完成，但有 %s 项警告: %s",
                        len(result.errors),
                        " | ".join(result.errors[:5]),
                    )
            except Exception as exc:
                application.state.last_scan_error = str(exc)
                logger.exception("媒体库启动扫描失败: %s", exc)
                resources.write_scan_status(
                    {
                        "status": "failed",
                        "trigger": "startup",
                        "finished_at": datetime.now().astimezone().isoformat(
                            timespec="seconds"
                        ),
                        "errors": [str(exc)],
                    }
                )
        if enable_transcoding:
            episodes = repository.all_episodes()
            replaced = compatibility.replace_ready_cached(episodes)
            queued = compatibility.enqueue_all(episodes)
            summary = compatibility.summary(episodes)
            logger.info(
                "兼容媒体预转换队列: 已替换源文件 %s 集, 新排队 %s 集 | "
                "已就绪 %s, 排队或转换中 %s, 失败 %s",
                replaced,
                queued,
                summary.get("ready", 0) + summary.get("native", 0),
                summary.get("queued", 0) + summary.get("processing", 0),
                summary.get("failed", 0),
            )
        if download_worker:
            download_worker.start()
        if migration_worker:
            migration_worker.start()
        try:
            yield
        finally:
            if migration_worker:
                migration_worker.stop()
            if download_worker:
                download_worker.stop()

    application = FastAPI(
        title="本地动漫库",
        version="0.14.5",
        lifespan=lifespan,
    )
    application.state.config = config
    application.state.auth_service = auth_service
    application.state.repository = repository
    application.state.scanner = scanner
    application.state.thumbnails = thumbnails
    application.state.compatibility = compatibility
    application.state.resources = resources
    application.state.last_scan_report = None
    application.state.last_scan_error = ""
    application.state.refresh_lock = refresh_lock
    application.state.cover_lock = cover_lock
    application.state.admin_repository = admin_repository
    application.state.analysis_store = analysis_store
    application.state.analyzer = analyzer
    application.state.download_worker = download_worker
    application.state.migration_repository = migration_repository
    application.state.migration_worker = migration_worker

    @application.middleware("http")
    async def load_current_user(request, call_next):
        token = request.cookies.get(COOKIE_NAME)
        request.state.session_token = token
        request.state.user = await run_in_threadpool(
            auth_service.user_from_token,
            token,
        )
        return await call_next(request)

    templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
    templates.env.filters["duration"] = format_duration
    templates.env.filters["filesize"] = format_size
    templates.env.globals["media_url"] = media_url
    templates.env.globals["status_url"] = status_url
    templates.env.globals["prepare_url"] = prepare_url
    application.mount(
        "/static",
        StaticFiles(directory=str(WEB_DIR / "static")),
        name="static",
    )

    application.include_router(
        build_pages_router(repository, templates, compatibility)
    )
    application.include_router(build_auth_router(auth_service, templates))
    application.include_router(build_library_router(repository))
    application.include_router(
        build_covers_router(repository, thumbnails, cover_lock)
    )
    application.include_router(
        build_media_router(
            config,
            repository,
            compatibility,
            thumbnails,
            enable_transcoding,
        )
    )
    application.include_router(
        build_admin_router(
            repository,
            resources,
            scanner,
            refresh_lock,
        )
    )
    application.include_router(
        build_admin_users_router(
            auth_service,
            admin_repository,
            templates,
        )
    )
    application.include_router(
        build_admin_pages_router(
            admin_repository,
            migration_repository,
            templates,
        )
    )
    if admin_repository and download_worker:
        application.include_router(
            build_admin_download_api_router(
                admin_repository,
                analyzer,
                analysis_store,
                download_worker,
            )
        )
    if migration_repository and migration_worker:
        application.include_router(
            build_admin_migration_api_router(
                migration_repository,
                migration_worker,
            )
        )
    return application


app = create_app()
