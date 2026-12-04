from __future__ import annotations

from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.services.auth import levels_for_role


def current_user(request: Request) -> Optional[Dict[str, Any]]:
    return getattr(request.state, "user", None)


def visible_levels(request: Request) -> set[int]:
    user = current_user(request)
    return levels_for_role(user["role"] if user else "guest")


def home_levels(request: Request) -> set[int]:
    user = current_user(request)
    return {0} if user is None else {0, 1}


def require_login(request: Request) -> Dict[str, Any]:
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(request: Request) -> Dict[str, Any]:
    user = require_login(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def safe_next(value: Optional[str], fallback: str = "/") -> str:
    if not value or not value.startswith("/") or value.startswith("//"):
        return fallback
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return fallback
    return value
