from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.auth_context import require_admin
from app.repositories.migration_repository import MigrationError
from app.routers.admin_download_api import _require_same_origin
from app.schemas import MigrationCreatePayload, MigrationDirectoryPayload


def build_admin_migration_api_router(
    repository,
    worker,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_admin)])

    @router.get("/api/admin/migrations/volumes")
    def migration_volumes():
        return repository.list_volumes()

    @router.get("/api/admin/migrations/candidates")
    def migration_candidates(
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        result = repository.candidates_page(q, page, per_page)
        return {
            "items": result.items,
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/admin/migrations/directories")
    def migration_directories(path: str):
        try:
            return repository.list_directories(path)
        except MigrationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/admin/migrations/directories")
    def create_migration_directory(
        payload: MigrationDirectoryPayload,
        request: Request,
    ):
        _require_same_origin(request)
        try:
            return repository.create_directory(payload.parent, payload.name)
        except MigrationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/admin/migrations")
    def migration_history(
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        result = repository.history_page(q, page, per_page)
        return {
            "items": result.items,
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/admin/migrations/{migration_id}")
    def migration_detail(migration_id: int):
        migration = repository.get(migration_id)
        if migration is None:
            raise HTTPException(status_code=404, detail="迁移记录不存在")
        return migration

    @router.post("/api/admin/migrations/preflight")
    def migration_preflight(payload: MigrationCreatePayload, request: Request):
        _require_same_origin(request)
        try:
            return repository.preflight(
                payload.series_ids,
                payload.destination_base,
                payload.verify_sha256,
            )
        except MigrationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/admin/migrations", status_code=201)
    def create_migration(payload: MigrationCreatePayload, request: Request):
        _require_same_origin(request)
        try:
            result = repository.create_migrations(
                payload.series_ids,
                payload.destination_base,
                payload.verify_sha256,
            )
        except MigrationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        worker.wake()
        return result

    @router.post("/api/admin/migrations/{migration_id}/retry")
    def retry_migration(migration_id: int, request: Request):
        _require_same_origin(request)
        try:
            repository.request_retry(migration_id)
        except MigrationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        worker.wake()
        return {"migration_id": migration_id, "status": "queued"}

    @router.post("/api/admin/migrations/{migration_id}/cancel")
    def cancel_migration(migration_id: int, request: Request):
        _require_same_origin(request)
        try:
            status = repository.request_cancel(migration_id)
        except MigrationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        worker.cancel(migration_id)
        return {"migration_id": migration_id, "status": status}

    @router.post("/api/admin/migrations/{migration_id}/cleanup")
    def cleanup_migration(migration_id: int, request: Request):
        _require_same_origin(request)
        try:
            worker.cleanup(migration_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"migration_id": migration_id, "status": "success"}

    return router
