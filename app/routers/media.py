from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from app.media.streaming import build_media_response
from app.presentation import placeholder_svg
from app.auth_context import require_admin, visible_levels


def build_media_router(
    config,
    repository,
    compatibility,
    thumbnails,
    enable_transcoding: bool,
) -> APIRouter:
    router = APIRouter()

    def catalog_episode(series_id: str, video_id: str) -> Dict[str, Any] | None:
        resolver = getattr(repository, "get_episode_in_series", None)
        return (
            resolver(series_id, video_id)
            if resolver
            else repository.get_episode(f"{series_id}-{video_id}")
        )

    def resolve_legacy_episode_id(episode_id: str) -> str:
        resolver = getattr(repository, "resolve_episode_id", None)
        if resolver:
            episode_id = resolver(episode_id)
        return compatibility.resolve_episode_id(episode_id)

    def stream_episode(episode: Dict[str, Any], request: Request):
        series_id = episode.get("series_id")
        get_series = getattr(repository, "get_series", None)
        if series_id and get_series and not get_series(
            str(series_id),
            visible_levels(request),
        ):
            raise HTTPException(status_code=404, detail="集数不存在")
        episode_id = compatibility.resolve_episode_id(str(episode["id"]))
        episode = repository.get_episode(episode_id) or episode
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        playback = compatibility.status(episode)
        file_path = Path(episode["file_path"])
        if playback["state"] not in {"native", "ready"}:
            return JSONResponse(
                {
                    "detail": "视频正在转换为浏览器兼容格式",
                    "episode_id": episode_id,
                    "state": playback["state"],
                    "progress": playback["progress"],
                },
                status_code=425,
                headers={"Retry-After": "2"},
            )
        if playback["state"] == "ready":
            file_path = compatibility.target_for(episode_id)
            media_root = compatibility.cache_dir
        else:
            roots = [config.media_root]
            series_id = episode.get("series_id")
            if series_id:
                get_series = getattr(repository, "get_series", None)
                series = get_series(str(series_id)) if get_series else None
                storage_dir = (series or {}).get("folder_path")
                if storage_dir:
                    external_root = Path(str(storage_dir)).expanduser()
                    if external_root.is_dir():
                        roots.append(external_root)
            media_root = roots
        return build_media_response(
            file_path=file_path,
            media_root=media_root,
            range_header=request.headers.get("range"),
            head_only=request.method == "HEAD",
        )

    @router.api_route(
        "/media/{series_id}/{video_id}",
        methods=["GET", "HEAD"],
    )
    def stream_catalog_media(
        series_id: str,
        video_id: str,
        request: Request,
    ):
        episode = catalog_episode(series_id, video_id)
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        return stream_episode(episode, request)

    @router.api_route(
        "/media/{episode_id}",
        methods=["GET", "HEAD"],
    )
    def stream_media(episode_id: str, request: Request):
        episode_id = resolve_legacy_episode_id(episode_id)
        episode = repository.get_episode(episode_id)
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        return stream_episode(episode, request)

    @router.get("/api/media/{episode_id}/status")
    def media_status(episode_id: str, request: Request):
        episode_id = resolve_legacy_episode_id(episode_id)
        episode = repository.get_episode(episode_id)
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        if not repository.get_series(
            str(episode.get("series_id")),
            visible_levels(request),
        ):
            raise HTTPException(status_code=404, detail="集数不存在")
        return compatibility.status(episode)

    @router.post("/api/media/{episode_id}/prepare")
    def prepare_media(episode_id: str, request: Request):
        episode_id = resolve_legacy_episode_id(episode_id)
        episode = repository.get_episode(episode_id)
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        if not repository.get_series(
            str(episode.get("series_id")),
            visible_levels(request),
        ):
            raise HTTPException(status_code=404, detail="集数不存在")
        if not enable_transcoding:
            raise HTTPException(status_code=503, detail="视频转码未启用")
        state = compatibility.schedule(episode)
        return JSONResponse(state, status_code=202)

    @router.get("/api/media/{series_id}/{video_id}/status")
    def catalog_media_status(
        series_id: str,
        video_id: str,
        request: Request,
    ):
        if not repository.get_series(series_id, visible_levels(request)):
            raise HTTPException(status_code=404, detail="集数不存在")
        episode = catalog_episode(series_id, video_id)
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        return compatibility.status(episode)

    @router.post("/api/media/{series_id}/{video_id}/prepare")
    def prepare_catalog_media(
        series_id: str,
        video_id: str,
        request: Request,
    ):
        if not repository.get_series(series_id, visible_levels(request)):
            raise HTTPException(status_code=404, detail="集数不存在")
        episode = catalog_episode(series_id, video_id)
        if not episode:
            raise HTTPException(status_code=404, detail="集数不存在")
        if not enable_transcoding:
            raise HTTPException(status_code=503, detail="视频转码未启用")
        state = compatibility.schedule(episode)
        return JSONResponse(state, status_code=202)

    @router.get("/api/media/transcode-status")
    def transcode_status(request: Request):
        require_admin(request)
        return compatibility.summary(repository.all_episodes())

    @router.get("/thumbnails/{series_id}.jpg")
    def thumbnail(series_id: str, request: Request):
        series = repository.get_series(series_id, visible_levels(request))
        if not series:
            raise HTTPException(status_code=404, detail="动漫不存在")
        cover_getter = getattr(repository, "get_cover_override", None)
        if cover_getter:
            override = cover_getter(series_id)
            custom_path = Path(str(override["cover_path"])) if override else None
            if custom_path and custom_path.is_file():
                return FileResponse(
                    custom_path,
                    media_type="image/jpeg",
                    headers={
                        "Cache-Control": "public, max-age=31536000, immutable",
                        "ETag": f'"cover-{override["revision"]}"',
                    },
                )
        episodes = repository.list_episodes(series_id)
        image = thumbnails.ensure(series, episodes[0] if episodes else None)
        if image and image.is_file():
            record_thumbnail = getattr(repository, "record_generated_thumbnail", None)
            if record_thumbnail:
                record_thumbnail(series_id, image)
            return FileResponse(
                image,
                media_type="image/jpeg",
                headers={"Cache-Control": "private, max-age=86400"},
            )
        return Response(
            content=placeholder_svg(series["title"], series_id),
            media_type="image/svg+xml",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    return router
