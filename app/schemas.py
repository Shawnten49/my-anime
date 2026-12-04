from __future__ import annotations

from pydantic import BaseModel


class FavoritePayload(BaseModel):
    favorite: bool


class CoverPayload(BaseModel):
    episode_id: str
    timestamp: float


class AnalyzeDownloadPayload(BaseModel):
    url: str


class CreateDownloadPayload(BaseModel):
    analysis_token: str


class MigrationCreatePayload(BaseModel):
    series_ids: list[int]
    destination_base: str
    verify_sha256: bool = True


class MigrationDirectoryPayload(BaseModel):
    parent: str
    name: str


class LoginPayload(BaseModel):
    username: str
    password: str
    next: str = "/"


class PasswordChangePayload(BaseModel):
    current_password: str
    new_password: str


class AdminUserCreatePayload(BaseModel):
    username: str
    password: str
    role: str = "user"
    active: bool = True
    must_change_password: bool = True


class AdminUserUpdatePayload(BaseModel):
    username: str
    role: str
    active: bool
    must_change_password: bool


class AdminPasswordResetPayload(BaseModel):
    password: str
    must_change_password: bool = True


class AccessLevelPayload(BaseModel):
    access_level: int
