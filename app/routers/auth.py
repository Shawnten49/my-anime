from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth_context import current_user, require_login, safe_next
from app.schemas import LoginPayload, PasswordChangePayload
from app.services.auth import AuthError, AuthService, COOKIE_NAME


def build_auth_router(
    auth_service: AuthService,
    templates: Jinja2Templates,
) -> APIRouter:
    router = APIRouter()

    @router.get("/login", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        if current_user(request):
            return RedirectResponse(safe_next(next), status_code=303)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "next_path": safe_next(next),
                "current_user": None,
            },
        )

    @router.post("/api/auth/login")
    def login(payload: LoginPayload, request: Request):
        try:
            token, user = auth_service.authenticate(
                payload.username,
                payload.password,
                client_ip=request.client.host if request.client else "",
                user_agent=request.headers.get("user-agent", ""),
            )
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        response = JSONResponse(
            {
                "user": user,
                "next": safe_next(payload.next),
            }
        )
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=int(auth_service.session_ttl.total_seconds()),
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path="/",
        )
        return response

    @router.post("/api/auth/logout")
    def logout(request: Request):
        auth_service.logout(getattr(request.state, "session_token", None))
        response = JSONResponse({"status": "ok"})
        response.delete_cookie(COOKIE_NAME, path="/")
        return response

    @router.get("/api/auth/me")
    def me(request: Request):
        return {"user": current_user(request)}

    @router.get("/account/password", response_class=HTMLResponse)
    def password_page(request: Request):
        user = current_user(request)
        if user is None:
            return RedirectResponse(
                "/login?next=/account/password",
                status_code=303,
            )
        return templates.TemplateResponse(
            request=request,
            name="password.html",
            context={"current_user": user},
        )

    @router.post("/api/auth/password")
    def change_password(payload: PasswordChangePayload, request: Request):
        user = require_login(request)
        try:
            auth_service.change_password(
                int(user["id"]),
                payload.current_password,
                payload.new_password,
                keep_token=getattr(request.state, "session_token", None),
            )
        except AuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok"}

    return router
