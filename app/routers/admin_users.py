from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.auth_context import require_admin
from app.presentation import page_links
from app.routers.admin_download_api import _require_same_origin
from app.schemas import (
    AccessLevelPayload,
    AdminPasswordResetPayload,
    AdminUserCreatePayload,
    AdminUserUpdatePayload,
)
from app.services.auth import AuthError, AuthService


def build_admin_users_router(
    auth_service: AuthService,
    admin_repository,
    templates: Jinja2Templates,
) -> APIRouter:
    router = APIRouter()

    @router.get("/admin/users", response_class=HTMLResponse)
    def users_page(
        request: Request,
        q: str = "",
        role: str = "",
        status: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        try:
            require_admin(request)
        except HTTPException as exc:
            if exc.status_code == 401:
                from fastapi.responses import RedirectResponse

                return RedirectResponse(
                    "/login?next=/admin/users",
                    status_code=303,
                )
            raise
        active_value = (
            True
            if status == "active"
            else False
            if status == "disabled"
            else None
        )
        result = auth_service.list_users(
            q,
            role,
            active_value,
            page,
            per_page,
        )
        page_map = page_links(result["page"], result["total_pages"])
        for link in page_map:
            if link["gap"]:
                continue
            parameters = {
                "page": link["number"],
                "per_page": result["page_size"],
            }
            if q:
                parameters["q"] = q
            if role:
                parameters["role"] = role
            if status:
                parameters["status"] = status
            link["url"] = "/admin/users?" + urlencode(parameters)

        def page_url(target: int) -> str:
            parameters = {"page": target, "per_page": result["page_size"]}
            if q:
                parameters["q"] = q
            if role:
                parameters["role"] = role
            if status:
                parameters["status"] = status
            return "/admin/users?" + urlencode(parameters)

        return templates.TemplateResponse(
            request=request,
            name="admin_users.html",
            context={
                "request": request,
                "active_menu": "users",
                "users": result["items"],
                "user_total": result["total"],
                "search_query": q,
                "role_filter": role,
                "status_filter": status,
                "pagination": type(
                    "UserPagination",
                    (),
                    {
                        "page": result["page"],
                        "total_pages": result["total_pages"],
                        "total": result["total"],
                        "page_size": result["page_size"],
                    },
                )(),
                "page_links": page_map,
                "base_path": "/admin/users",
                "first_url": page_url(1),
                "previous_url": page_url(result["page"] - 1),
                "next_url": page_url(result["page"] + 1),
                "last_url": page_url(result["total_pages"]),
                "page_size_options": [20, 30, 50, 100],
                "current_user": request.state.user,
            },
        )

    @router.get("/api/admin/users")
    def list_users(
        request: Request,
        q: str = "",
        role: str = "",
        status: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        require_admin(request)
        active_value = (
            True
            if status == "active"
            else False
            if status == "disabled"
            else None
        )
        return auth_service.list_users(
            q,
            role,
            active_value,
            page,
            per_page,
        )

    @router.get("/api/admin/users/{user_id}")
    def get_user(user_id: int, request: Request):
        require_admin(request)
        user = auth_service.get_user(user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        return user

    @router.post("/api/admin/users", status_code=201)
    def create_user(
        payload: AdminUserCreatePayload,
        request: Request,
    ):
        _require_same_origin(request)
        operator = require_admin(request)
        try:
            return auth_service.create_user(
                operator,
                username=payload.username,
                password=payload.password,
                role=payload.role,
                active=payload.active,
                must_change_password=payload.must_change_password,
            )
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.patch("/api/admin/users/{user_id}")
    def update_user(
        user_id: int,
        payload: AdminUserUpdatePayload,
        request: Request,
    ):
        _require_same_origin(request)
        operator = require_admin(request)
        try:
            return auth_service.update_user(
                operator,
                user_id,
                username=payload.username,
                role=payload.role,
                active=payload.active,
                must_change_password=payload.must_change_password,
            )
        except AuthError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/admin/users/{user_id}/reset-password")
    def reset_password(
        user_id: int,
        payload: AdminPasswordResetPayload,
        request: Request,
    ):
        _require_same_origin(request)
        operator = require_admin(request)
        try:
            auth_service.reset_password(
                operator,
                user_id,
                payload.password,
                payload.must_change_password,
            )
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok"}

    @router.delete("/api/admin/users/{user_id}")
    def delete_user(user_id: int, request: Request):
        _require_same_origin(request)
        operator = require_admin(request)
        try:
            auth_service.delete_user(operator, user_id)
        except AuthError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": "deleted"}

    @router.patch("/api/admin/series/{series_id}/access-level")
    def update_access_level(
        series_id: int,
        payload: AccessLevelPayload,
        request: Request,
    ):
        _require_same_origin(request)
        require_admin(request)
        try:
            result = admin_repository.update_series_access_level(
                series_id,
                payload.access_level,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "id": series_id,
            "access_level": int(result["access_level"]),
        }

    return router
