from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from app.auth_context import require_admin
from app.repositories.admin_repository import (
    DuplicateDownloadError,
    DownloadTaskNotFoundError,
)
from app.schemas import AnalyzeDownloadPayload, CreateDownloadPayload


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in {"same-origin", "same-site"}:
        raise HTTPException(status_code=403, detail="拒绝跨站管理操作")
    if origin and urlsplit(origin).netloc != request.url.netloc:
        raise HTTPException(status_code=403, detail="拒绝跨站管理操作")


def build_admin_download_api_router(
    repository,
    analyzer,
    analysis_store,
    worker,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_admin)])

    @router.get("/api/admin/series")
    def admin_series_api(
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        result = repository.series_page(q, page, per_page)
        return {
            "items": result.items,
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/admin/series/{series_database_id}/episodes")
    def admin_episodes_api(
        series_database_id: int,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        if repository.get_series(series_database_id) is None:
            raise HTTPException(status_code=404, detail="系列不存在")
        result = repository.episodes_page(
            series_database_id,
            q,
            page,
            per_page,
        )
        return {
            "items": result.items,
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/admin/downloads")
    def admin_downloads_api(
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        result = repository.downloads_page(q, page, per_page)
        return {
            "items": result.items,
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/admin/downloads/{download_id}/episodes")
    def admin_download_episodes_api(
        download_id: int,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(100, ge=1, le=100),
    ):
        download = repository.get_download(download_id)
        if download is None:
            raise HTTPException(status_code=404, detail="下载任务不存在")
        result = repository.download_episodes_page(
            download_id,
            q,
            page,
            per_page,
        )
        return {
            "download": download,
            "items": result.items,
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.post("/api/admin/downloads/analyze")
    async def analyze_download(payload: AnalyzeDownloadPayload, request: Request):
        _require_same_origin(request)
        try:
            result = await run_in_threadpool(analyzer.analyze, payload.url)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        data = result.to_dict()
        token = analysis_store.create(data)
        return {
            "analysis_token": token,
            "expires_in": analysis_store.ttl_seconds,
            **data,
        }

    @router.post("/api/admin/downloads", status_code=201)
    def create_download(payload: CreateDownloadPayload, request: Request):
        _require_same_origin(request)
        analysis = analysis_store.consume(payload.analysis_token)
        if analysis is None:
            raise HTTPException(
                status_code=400,
                detail="分析结果已过期，请重新分析",
            )
        try:
            task_id = repository.create_download(analysis)
        except DuplicateDownloadError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        worker.wake()
        return {"task_id": task_id, "status": "queued"}

    @router.post("/api/admin/downloads/{task_id}/cancel")
    def cancel_download(task_id: int, request: Request):
        _require_same_origin(request)
        try:
            status = repository.request_cancel(task_id)
        except DownloadTaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if status == "cancel_requested":
            worker.cancel(task_id)
        return {"task_id": task_id, "status": status}

    @router.post(
        "/api/admin/downloads/{download_id}/episodes/{episode_row_id}/retry"
    )
    def retry_download_episode(
        download_id: int,
        episode_row_id: int,
        request: Request,
    ):
        _require_same_origin(request)
        try:
            repository.request_episode_retry(download_id, episode_row_id)
        except DownloadTaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        worker.wake()
        return {"download_id": download_id, "status": "queued"}

    return router
