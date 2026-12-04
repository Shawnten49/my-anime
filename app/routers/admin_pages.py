from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.presentation import page_links
from app.auth_context import current_user


def _pagination_context(
    *,
    base_path: str,
    query: str,
    page: int,
    page_size: int,
    total_pages: int,
) -> dict:
    def page_url(target: int) -> str:
        parameters = {"page": target, "per_page": page_size}
        if query:
            parameters["q"] = query
        return f"{base_path}?{urlencode(parameters)}"

    links = page_links(page, total_pages)
    for link in links:
        if not link["gap"]:
            link["url"] = page_url(link["number"])
    options = [20, 30, 50, 100]
    if page_size not in options:
        options.append(page_size)
        options.sort()
    return {
        "page_links": links,
        "base_path": base_path,
        "search_query": query,
        "first_url": page_url(1),
        "previous_url": page_url(page - 1) if page > 1 else "",
        "next_url": page_url(page + 1) if page < total_pages else "",
        "last_url": page_url(total_pages),
        "page_size_options": options,
    }


def build_admin_pages_router(
    repository,
    migration_repository,
    templates: Jinja2Templates,
) -> APIRouter:
    router = APIRouter()

    def admin_guard(request: Request):
        user = current_user(request)
        if user is None:
            next_path = request.url.path
            if request.url.query:
                next_path += f"?{request.url.query}"
            return RedirectResponse(
                "/login?" + urlencode({"next": next_path}),
                status_code=303,
            )
        if user["role"] != "admin":
            return templates.TemplateResponse(
                request=request,
                name="forbidden.html",
                context={"current_user": user},
                status_code=403,
            )
        return None

    @router.get("/admin", include_in_schema=False)
    def admin_index():
        # This route has no Request parameter; redirects to the guarded page.
        return RedirectResponse("/admin/series", status_code=307)

    @router.get("/admin/series", response_class=HTMLResponse)
    def admin_series(
        request: Request,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        guard = admin_guard(request)
        if guard:
            return guard
        if repository is None:
            result = None
        else:
            result = repository.series_page(q, page, per_page)
        if result is None:
            raise HTTPException(status_code=503, detail="动漫管理仅支持下载清单模式")
        context = {
            "request": request,
            "active_menu": "series",
            "series_list": result.items,
            "pagination": result,
            "counts": {
                "series": result.total,
                "episodes": sum(
                    int(item.get("current_episode_count") or 0)
                    for item in result.items
                ),
            },
            **_pagination_context(
                base_path="/admin/series",
                query=q.strip()[:100],
                page=result.page,
                page_size=result.page_size,
                total_pages=result.total_pages,
            ),
        }
        return templates.TemplateResponse(
            request=request,
            name="admin_series.html",
            context=context,
        )

    @router.get(
        "/admin/series/{series_database_id}/episodes",
        response_class=HTMLResponse,
    )
    def admin_episodes(
        request: Request,
        series_database_id: int,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        guard = admin_guard(request)
        if guard:
            return guard
        if repository is None:
            raise HTTPException(status_code=503, detail="动漫管理仅支持下载清单模式")
        series = repository.get_series(series_database_id)
        if not series:
            raise HTTPException(status_code=404, detail="系列不存在")
        result = repository.episodes_page(
            series_database_id,
            q,
            page,
            per_page,
        )
        context = {
            "request": request,
            "active_menu": "series",
            "series": series,
            "episodes": result.items,
            "pagination": result,
            **_pagination_context(
                base_path=f"/admin/series/{series_database_id}/episodes",
                query=q.strip()[:100],
                page=result.page,
                page_size=result.page_size,
                total_pages=result.total_pages,
            ),
        }
        return templates.TemplateResponse(
            request=request,
            name="admin_episodes.html",
            context=context,
        )

    @router.get("/admin/downloads", response_class=HTMLResponse)
    def admin_downloads(
        request: Request,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        guard = admin_guard(request)
        if guard:
            return guard
        if repository is None:
            raise HTTPException(status_code=503, detail="下载管理仅支持下载清单模式")
        result = repository.downloads_page(q, page, per_page)
        context = {
            "request": request,
            "active_menu": "downloads",
            "downloads": result.items,
            "pagination": result,
            **_pagination_context(
                base_path="/admin/downloads",
                query=q.strip()[:100],
                page=result.page,
                page_size=result.page_size,
                total_pages=result.total_pages,
            ),
        }
        return templates.TemplateResponse(
            request=request,
            name="admin_downloads.html",
            context=context,
        )

    @router.get(
        "/admin/downloads/{download_id}/episodes",
        response_class=HTMLResponse,
    )
    def admin_download_episodes(
        request: Request,
        download_id: int,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        guard = admin_guard(request)
        if guard:
            return guard
        if repository is None:
            raise HTTPException(status_code=503, detail="下载管理仅支持下载清单模式")
        download = repository.get_download(download_id)
        if not download:
            raise HTTPException(status_code=404, detail="下载任务不存在")
        result = repository.download_episodes_page(
            download_id,
            q,
            page,
            per_page,
        )
        context = {
            "request": request,
            "active_menu": "downloads",
            "download": download,
            "episodes": result.items,
            "pagination": result,
            **_pagination_context(
                base_path=f"/admin/downloads/{download_id}/episodes",
                query=q.strip()[:100],
                page=result.page,
                page_size=result.page_size,
                total_pages=result.total_pages,
            ),
        }
        return templates.TemplateResponse(
            request=request,
            name="admin_download_episodes.html",
            context=context,
        )

    @router.get("/admin/migrations", response_class=HTMLResponse)
    def admin_migrations(
        request: Request,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        guard = admin_guard(request)
        if guard:
            return guard
        if migration_repository is None:
            raise HTTPException(status_code=503, detail="数据迁移仅支持下载清单模式")
        result = migration_repository.history_page(q, page, per_page)
        context = {
            "request": request,
            "active_menu": "migrations",
            "migrations": result.items,
            "pagination": result,
            **_pagination_context(
                base_path="/admin/migrations",
                query=q.strip()[:100],
                page=result.page,
                page_size=result.page_size,
                total_pages=result.total_pages,
            ),
        }
        return templates.TemplateResponse(
            request=request,
            name="admin_migrations.html",
            context=context,
        )

    @router.get("/admin/migrations/new", response_class=HTMLResponse)
    def admin_migration_new(
        request: Request,
        q: str = "",
        page: int = Query(1, ge=1),
        per_page: int = Query(30, ge=1, le=100),
    ):
        guard = admin_guard(request)
        if guard:
            return guard
        if migration_repository is None:
            raise HTTPException(status_code=503, detail="数据迁移仅支持下载清单模式")
        result = migration_repository.candidates_page(q, page, per_page)
        context = {
            "request": request,
            "active_menu": "migrations",
            "candidates": result.items,
            "volumes": migration_repository.list_volumes(),
            "pagination": result,
            **_pagination_context(
                base_path="/admin/migrations/new",
                query=q.strip()[:100],
                page=result.page,
                page_size=result.page_size,
                total_pages=result.total_pages,
            ),
        }
        return templates.TemplateResponse(
            request=request,
            name="admin_migration_new.html",
            context=context,
        )

    return router
