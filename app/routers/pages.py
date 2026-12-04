from __future__ import annotations

from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.presentation import (
    media_url,
    page_links,
    prepare_url,
    safe_return_path,
    status_url,
)
from app.services.library import build_library_page
from app.auth_context import current_user, home_levels, visible_levels


def build_pages_router(
    repository,
    templates: Jinja2Templates,
    compatibility,
) -> APIRouter:
    router = APIRouter()

    def render_library(
        request: Request,
        q: str,
        page: int,
        per_page: int,
        favorites_only: bool,
        category_id: Optional[int] = None,
        levels: Optional[set[int]] = None,
        exclusive_view: bool = False,
    ):
        user = current_user(request)
        category = None
        if category_id is not None:
            get_category = getattr(repository, "get_category", None)
            category = get_category(category_id) if get_category else None
            if not category:
                raise HTTPException(status_code=404, detail="分类不存在")
        try:
            result = build_library_page(
                repository,
                q,
                page,
                per_page,
                favorites_only,
                tag_id=category_id,
                visible_levels=levels,
                user_id=user["id"] if user else None,
            )
        except TypeError:
            result = build_library_page(
                repository,
                q,
                page,
                per_page,
                favorites_only,
                tag_id=category_id,
            )
        return_to = request.url.path
        if request.url.query:
            return_to += f"?{request.url.query}"
        return_query = urlencode({"return_to": return_to})
        for item in result.items:
            detail_path = item.get("detail_path") or f"/series/{item['id']}"
            separator = "&" if "?" in detail_path else "?"
            item["detail_href"] = f"{detail_path}{separator}{return_query}"
            item["cover_select_href"] = (
                f"{detail_path}{separator}cover=select&{return_query}"
            )
        base_path = (
            f"/categories/{category_id}"
            if category_id is not None
            else "/favorites"
            if favorites_only
            else "/admin-exclusive"
            if exclusive_view
            else "/"
        )

        def page_url(target_page: int) -> str:
            parameters = {"page": target_page, "per_page": result.page_size}
            if q.strip():
                parameters["q"] = q.strip()[:100]
            return f"{base_path}?{urlencode(parameters)}"

        links = page_links(result.page, result.total_pages)
        for link in links:
            if not link["gap"]:
                link["url"] = page_url(link["number"])
        page_size_options = [24, 30, 48, 60]
        if result.page_size not in page_size_options:
            page_size_options.append(result.page_size)
            page_size_options.sort()
        if levels is not None:
            try:
                counts = repository.counts(
                    user["id"] if user else None,
                    levels,
                )
            except TypeError:
                counts = repository.counts()
        else:
            counts = repository.counts()
        admin_exclusive = {
            "visible": False,
            "count": 0,
            "url": "/admin-exclusive",
        }
        if (
            user
            and user["role"] == "admin"
            and not exclusive_view
            and category_id is None
            and not favorites_only
            and result.page == result.total_pages
        ):
            try:
                hidden_series = repository.list_series({2})
            except TypeError:
                hidden_series = []
            admin_exclusive = {
                "visible": True,
                "count": len(hidden_series),
                "url": "/admin-exclusive",
            }
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "series_list": result.items,
                "counts": counts,
                "pagination": result,
                "favorites_view": favorites_only,
                "category_view": category is not None,
                "active_category": category,
                "search_query": q.strip()[:100],
                "base_path": base_path,
                "page_links": links,
                "previous_url": page_url(result.page - 1) if result.page > 1 else "",
                "next_url": (
                    page_url(result.page + 1)
                    if result.page < result.total_pages
                    else ""
                ),
                "first_url": page_url(1),
                "last_url": page_url(result.total_pages),
                "page_size_options": page_size_options,
                "current_user": user,
                "can_manage": bool(user and user["role"] == "admin"),
                "exclusive_view": exclusive_view,
                "admin_exclusive": admin_exclusive,
            },
        )

    @router.get("/", response_class=HTMLResponse)
    def index(
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
    ):
        return render_library(
            request,
            q=q,
            page=page,
            per_page=per_page,
            favorites_only=False,
            levels=home_levels(request),
        )

    @router.get("/admin-exclusive", response_class=HTMLResponse)
    def admin_exclusive_page(
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
    ):
        user = current_user(request)
        if user is None:
            return RedirectResponse(
                "/login?next=/admin-exclusive",
                status_code=303,
            )
        if user["role"] != "admin":
            return templates.TemplateResponse(
                request=request,
                name="forbidden.html",
                context={"current_user": user},
                status_code=403,
            )
        return render_library(
            request,
            q=q,
            page=page,
            per_page=per_page,
            favorites_only=False,
            levels={2},
            exclusive_view=True,
        )

    @router.get("/favorites", response_class=HTMLResponse)
    def favorites_page(
        request: Request,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
    ):
        if current_user(request) is None:
            return RedirectResponse(
                "/login?next=/favorites",
                status_code=303,
            )
        return render_library(
            request,
            q=q,
            page=page,
            per_page=per_page,
            favorites_only=True,
            levels=visible_levels(request),
        )

    @router.get("/categories", response_class=HTMLResponse)
    def categories_page(request: Request):
        if current_user(request) is None:
            return RedirectResponse(
                "/login?next=/categories",
                status_code=303,
            )
        list_categories = getattr(repository, "list_categories", None)
        levels = visible_levels(request)
        categories = (
            list_categories(levels)
            if list_categories
            else []
        )
        try:
            counts = repository.counts(
                current_user(request)["id"],
                levels,
            )
        except TypeError:
            counts = repository.counts()
        return templates.TemplateResponse(
            request=request,
            name="categories.html",
            context={
                "categories": categories,
                "counts": counts,
                "current_user": current_user(request),
            },
        )

    @router.get("/categories/{tag_id}", response_class=HTMLResponse)
    def category_page(
        request: Request,
        tag_id: int,
        page: int = Query(1, ge=1),
        per_page: int = Query(48, ge=4, le=100),
        q: str = "",
    ):
        if current_user(request) is None:
            return RedirectResponse(
                f"/login?next={request.url.path}",
                status_code=303,
            )
        return render_library(
            request,
            q=q,
            page=page,
            per_page=per_page,
            favorites_only=False,
            category_id=tag_id,
            levels=visible_levels(request),
        )

    @router.get("/series/{series_id}", response_class=HTMLResponse)
    def series_page(
        request: Request,
        series_id: str,
        episode: Optional[str] = None,
        cover: str = "",
        return_to: Optional[str] = None,
    ):
        resolver = getattr(repository, "resolve_series_id", None)
        if resolver:
            resolved_series_id = resolver(series_id)
            if resolved_series_id != series_id:
                parameters = {}
                if episode:
                    parameters["episode"] = episode
                if cover:
                    parameters["cover"] = cover
                if return_to:
                    parameters["return_to"] = return_to
                target = f"/series/{resolved_series_id}"
                if parameters:
                    target += f"?{urlencode(parameters)}"
                return RedirectResponse(target, status_code=308)
            series_id = resolved_series_id
            episode_resolver = getattr(repository, "resolve_episode_route_id", None)
            if episode and episode_resolver:
                episode = episode_resolver(series_id, episode)
        user = current_user(request)
        levels = visible_levels(request)
        try:
            series = repository.get_series(series_id, levels)
        except TypeError:
            series = repository.get_series(series_id)
        if not series:
            raise HTTPException(status_code=404, detail="动漫不存在")
        try:
            episodes = repository.list_episodes(series_id, levels)
        except TypeError:
            episodes = repository.list_episodes(series_id)
        if not episodes:
            raise HTTPException(status_code=404, detail="该动漫没有视频")
        for item in episodes:
            item["route_episode_id"] = str(item.get("video_id") or item["id"])
        selected_index = 0
        if episode:
            for index, item in enumerate(episodes):
                if item["route_episode_id"] == episode:
                    selected_index = index
                    break
        playable_episodes = []
        for item in episodes:
            enriched = dict(item)
            enriched["playback"] = compatibility.status(item)
            playable_episodes.append(enriched)
        episodes = playable_episodes
        selected = episodes[selected_index]
        selected_playback = selected["playback"]
        previous_episode = episodes[selected_index - 1] if selected_index > 0 else None
        next_episode = (
            episodes[selected_index + 1]
            if selected_index + 1 < len(episodes)
            else None
        )
        safe_back_url = safe_return_path(return_to)
        detail_path = series.get("detail_path", f"/series/{series_id}")
        cancel_cover_url = detail_path
        if return_to:
            cancel_cover_url += "?" + urlencode({"return_to": return_to})
        return templates.TemplateResponse(
            request=request,
            name="series.html",
            context={
                "series": series,
                "episodes": episodes,
                "selected": selected,
                "selected_index": selected_index,
                "previous_episode": previous_episode,
                "next_episode": next_episode,
                "previous_url": (
                    f"/series/{series_id}?episode={previous_episode['route_episode_id']}"
                    if previous_episode
                    else ""
                ),
                "next_url": (
                    f"/series/{series_id}?episode={next_episode['route_episode_id']}"
                    if next_episode
                    else ""
                ),
                "is_favorite": (
                    repository.is_favorite(
                        series_id,
                        user["id"] if user else None,
                    )
                    if hasattr(repository, "is_favorite")
                    and getattr(repository, "catalog_mode", False)
                    else repository.is_favorite(series_id)
                    if user and hasattr(repository, "is_favorite")
                    else False
                ),
                "selected_playback": selected_playback,
                "selected_media_url": (
                    media_url(series_id, selected)
                    if selected_playback["state"] in {"native", "ready"}
                    else ""
                ),
                "selected_status_url": status_url(series_id, selected),
                "selected_prepare_url": prepare_url(series_id, selected),
                "cover_select_mode": bool(
                    cover == "select"
                    and user
                    and user["role"] == "admin"
                ),
                "cover_api_url": f"/api/cover/{series_id}",
                "series_detail_path": detail_path,
                "cancel_cover_url": cancel_cover_url,
                "back_url": safe_back_url,
                "cover_return_url": safe_back_url,
                "current_user": user,
                "can_manage": bool(user and user["role"] == "admin"),
                "can_favorite": bool(user),
            },
        )

    @router.get("/single/{video_id}", response_class=HTMLResponse)
    def single_page(
        request: Request,
        video_id: str,
        cover: str = "",
        return_to: Optional[str] = None,
    ):
        return series_page(
            request=request,
            series_id=f"single-{video_id}",
            episode=video_id,
            cover=cover,
            return_to=return_to,
        )

    return router
