from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.presentation import public_episode, public_series
from app.schemas import FavoritePayload
from app.services.library import build_library_page
from app.auth_context import (
    current_user,
    home_levels,
    require_admin,
    require_login,
    visible_levels,
)


def build_library_router(repository) -> APIRouter:
    router = APIRouter()

    @router.get("/api/library")
    def library_api(request: Request):
        levels = visible_levels(request)
        try:
            series_list = repository.list_series(levels)
        except TypeError:
            series_list = repository.list_series()
        response: List[Dict[str, Any]] = []
        for series in series_list:
            item = public_series(series)
            item["episodes"] = [
                public_episode(episode)
                for episode in repository.list_episodes(series["id"], levels)
            ]
            response.append(item)
        return JSONResponse(response)

    @router.get("/api/library/page")
    def library_page_api(
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
        favorites: bool = False,
        tag_id: Optional[int] = None,
    ):
        user = current_user(request)
        try:
            result = build_library_page(
                repository,
                q,
                page,
                per_page,
                favorites,
                tag_id=tag_id,
                visible_levels=home_levels(request),
                user_id=user["id"] if user else None,
            )
        except TypeError:
            result = build_library_page(
                repository,
                q,
                page,
                per_page,
                favorites,
                tag_id=tag_id,
            )
        admin_exclusive = {"visible": False, "count": 0}
        if (
            user
            and user["role"] == "admin"
            and result.page == result.total_pages
        ):
            try:
                hidden = repository.list_series({2})
            except TypeError:
                hidden = []
            admin_exclusive = {"visible": True, "count": len(hidden)}
        return {
            "items": [public_series(item) for item in result.items],
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
            "admin_exclusive": admin_exclusive,
        }

    @router.get("/api/library/admin-exclusive")
    def admin_exclusive_api(
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
    ):
        require_admin(request)
        result = build_library_page(
            repository,
            q,
            page,
            per_page,
            False,
            visible_levels={2},
            user_id=current_user(request)["id"],
        )
        return {
            "items": [public_series(item) for item in result.items],
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/categories")
    def categories_api(request: Request):
        require_login(request)
        list_categories = getattr(repository, "list_categories", None)
        return (
            list_categories(visible_levels(request))
            if list_categories
            else []
        )

    @router.get("/api/categories/{tag_id}/series")
    def category_series_api(
        request: Request,
        tag_id: int,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
    ):
        require_login(request)
        result = build_library_page(
            repository,
            q,
            page,
            per_page,
            False,
            tag_id=tag_id,
            visible_levels=visible_levels(request),
            user_id=current_user(request)["id"],
        )
        get_category = getattr(repository, "get_category", None)
        return {
            "category": (
                get_category(tag_id, visible_levels(request))
                if get_category
                else None
            ),
            "items": [public_series(item) for item in result.items],
            "total": result.total,
            "page": result.page,
            "page_size": result.page_size,
            "total_pages": result.total_pages,
        }

    @router.get("/api/favorites")
    def favorites_api(request: Request):
        user = require_login(request)
        return JSONResponse(
            [
                public_series(series)
                for series in repository.list_favorite_series(
                    user["id"],
                    visible_levels(request),
                )
            ]
        )

    @router.put("/api/favorites/{series_id}")
    def set_favorite_api(
        series_id: str,
        payload: FavoritePayload,
        request: Request,
    ):
        user = require_login(request)
        resolver = getattr(repository, "resolve_series_id", None)
        if resolver:
            series_id = resolver(series_id)
        series = repository.get_series(
            series_id,
            visible_levels(request),
        )
        if not series:
            raise HTTPException(status_code=404, detail="动漫不存在")
        repository.set_favorite(
            series_id,
            payload.favorite,
            user["id"],
        )
        return {
            "series_id": series_id,
            "favorite": repository.is_favorite(series_id, user["id"]),
            "favorite_count": repository.favorite_count(
                user["id"],
                visible_levels(request),
            ),
        }

    return router
