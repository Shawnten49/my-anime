from __future__ import annotations

import math
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException

from app.auth_context import require_admin
from app.schemas import CoverPayload


def build_covers_router(
    repository,
    thumbnails,
    cover_lock: Lock,
) -> APIRouter:
    router = APIRouter(dependencies=[Depends(require_admin)])

    @router.post("/api/cover/{series_id}")
    def set_cover_api(series_id: str, payload: CoverPayload):
        if not hasattr(repository, "set_cover_override"):
            raise HTTPException(status_code=501, detail="当前媒体库不支持自定义封面")
        resolver = getattr(repository, "resolve_series_id", None)
        if resolver:
            series_id = resolver(series_id)
        series = repository.get_series(series_id)
        if not series:
            raise HTTPException(status_code=404, detail="动漫不存在")
        episode = repository.get_episode(payload.episode_id)
        if not episode or str(episode.get("series_id")) != str(series_id):
            raise HTTPException(status_code=400, detail="所选集数不属于当前动漫")
        timestamp = float(payload.timestamp)
        if not math.isfinite(timestamp) or timestamp < 0:
            raise HTTPException(status_code=400, detail="截帧时间点无效")
        duration = float(episode.get("duration_seconds") or 0)
        if duration > 0 and timestamp >= duration:
            raise HTTPException(status_code=400, detail="截帧时间点超出视频时长")
        source = Path(str(episode["file_path"]))
        if not source.is_file():
            raise HTTPException(status_code=409, detail="源视频文件不存在")
        with cover_lock:
            previous = repository.get_cover_override(series_id)
            revision = int((previous or {}).get("revision") or 0) + 1
            try:
                cover_path = thumbnails.extract_at(
                    source=source,
                    timestamp=timestamp,
                    series_id=series_id,
                    revision=revision,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"封面生成失败: {exc}",
                ) from exc
            result = repository.set_cover_override(
                series_id=series_id,
                source_episode_key=str(episode["id"]),
                timestamp_seconds=timestamp,
                cover_path=cover_path,
            )
            old_path = (previous or {}).get("cover_path")
            if old_path and Path(str(old_path)).resolve() != cover_path.resolve():
                try:
                    Path(str(old_path)).unlink(missing_ok=True)
                except OSError:
                    pass
        return {
            **result,
            "cover_url": f"/thumbnails/{series_id}.jpg?v={result['revision']}",
            "detail_path": series.get("detail_path", f"/series/{series_id}"),
        }

    @router.delete("/api/cover/{series_id}")
    def delete_cover_api(series_id: str):
        if not hasattr(repository, "delete_cover_override"):
            raise HTTPException(status_code=501, detail="当前媒体库不支持自定义封面")
        resolver = getattr(repository, "resolve_series_id", None)
        if resolver:
            series_id = resolver(series_id)
        series = repository.get_series(series_id)
        if not series:
            raise HTTPException(status_code=404, detail="动漫不存在")
        cover_path = repository.delete_cover_override(series_id)
        if cover_path:
            try:
                Path(cover_path).unlink(missing_ok=True)
            except OSError:
                pass
        return {
            "series_id": series_id,
            "cover_url": f"/thumbnails/{series_id}.jpg?v=0",
            "restored": True,
        }

    return router
