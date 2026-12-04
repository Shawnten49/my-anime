from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

from app.repositories.site_repository import LibraryPage, LibraryQuery


def build_library_page(
    repository,
    q: str,
    page: int,
    per_page: int,
    favorites_only: bool,
    tag_id: Optional[int] = None,
    visible_levels: Optional[set[int]] = None,
    user_id: Optional[int] = None,
) -> LibraryPage:
    query = LibraryQuery(
        favorites_only=favorites_only,
        text=q.strip()[:100],
        page=page,
        page_size=per_page,
        tag_id=tag_id,
    )
    try:
        result = repository.browse_library(
            query,
            visible_levels=visible_levels,
            user_id=user_id,
        )
    except TypeError:
        result = repository.browse_library(query)
    if result.total and page > result.total_pages:
        raise HTTPException(
            status_code=404,
            detail=f"页码不存在，共 {result.total_pages} 页",
        )
    return result
