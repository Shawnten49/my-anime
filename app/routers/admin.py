from __future__ import annotations

from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from app.auth_context import require_admin


def build_admin_router(
    repository,
    resources,
    scanner,
    refresh_lock: Lock,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_admin)])

    @router.post("/api/library/refresh")
    def refresh_library(request: Request):
        if not refresh_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="媒体库正在刷新")
        try:
            result = scanner.scan("manual")
            request.app.state.last_scan_report = result
            request.app.state.last_scan_error = ""
        finally:
            refresh_lock.release()
        return JSONResponse(result.to_dict())

    @router.get("/api/library/scan-status")
    def scan_status():
        status = resources.read_scan_status()
        if status is None:
            return {
                "status": "unknown",
                "trigger": "",
                "errors": [],
            }
        return status

    @router.get("/health")
    def health():
        return {"status": "ok", **repository.counts()}

    return router
