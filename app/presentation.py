from __future__ import annotations

import html
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit


def format_duration(value: Any) -> str:
    try:
        total_seconds = int(float(value))
    except (TypeError, ValueError):
        return ""
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def format_size(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return ""


def public_series(value: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {
        "id",
        "title",
        "relative_path",
        "description",
        "episode_count",
        "available_episode_count",
        "total_episode_count",
        "kind",
        "detail_path",
        "catalog_id",
        "video_id",
        "cover_revision",
        "cover_url",
        "updated_at",
    }
    return {key: value.get(key) for key in allowed}


def public_episode(value: Dict[str, Any]) -> Dict[str, Any]:
    allowed = {
        "id",
        "video_id",
        "catalog_key",
        "series_id",
        "download_mode",
        "title",
        "episode_number",
        "size_bytes",
        "duration_seconds",
        "width",
        "height",
        "codec_name",
    }
    return {key: value.get(key) for key in allowed}


def placeholder_svg(title: str, series_id: str) -> str:
    initial = html.escape((title or "A").strip()[:1].upper())
    safe_title = html.escape(title[:60])
    hue = int(series_id[:4], 16) % 360 if len(series_id) >= 4 else 210
    return f"""
    <svg xmlns="http://www.w3.org/2000/svg" width="640" height="360" viewBox="0 0 640 360">
      <defs>
        <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stop-color="hsl({hue}, 45%, 26%)"/>
          <stop offset="1" stop-color="hsl({(hue + 45) % 360}, 42%, 12%)"/>
        </linearGradient>
      </defs>
      <rect width="640" height="360" fill="url(#g)"/>
      <circle cx="520" cy="72" r="120" fill="white" opacity=".05"/>
      <text x="48" y="175" fill="white" opacity=".9" font-size="110"
            font-family="system-ui, sans-serif" font-weight="700">{initial}</text>
      <text x="48" y="315" fill="white" opacity=".72" font-size="24"
            font-family="system-ui, sans-serif">{safe_title}</text>
    </svg>
    """.strip()


def page_links(current_page: int, total_pages: int) -> List[Dict[str, Any]]:
    if total_pages <= 7:
        numbers = list(range(1, total_pages + 1))
    else:
        selected = {1, total_pages, current_page}
        selected.update(
            number
            for number in (current_page - 1, current_page + 1)
            if 1 <= number <= total_pages
        )
        if current_page <= 4:
            selected.update(range(2, 6))
        if current_page >= total_pages - 3:
            selected.update(range(total_pages - 4, total_pages))
        numbers = sorted(selected)

    result: List[Dict[str, Any]] = []
    previous = None
    for number in numbers:
        if previous is not None and number > previous + 1:
            result.append({"gap": True})
        result.append(
            {
                "gap": False,
                "number": number,
                "current": number == current_page,
            }
        )
        previous = number
    return result


def safe_return_path(value: Optional[str], fallback: str = "/") -> str:
    if not value or not value.startswith("/") or value.startswith("//"):
        return fallback
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        return fallback
    return value


def media_url(series_id: str, episode: Dict[str, Any]) -> str:
    video_id = episode.get("video_id")
    if video_id:
        return f"/media/{series_id}/{video_id}"
    return f"/media/{episode['id']}"


def status_url(series_id: str, episode: Dict[str, Any]) -> str:
    video_id = episode.get("video_id")
    if video_id:
        return f"/api/media/{series_id}/{video_id}/status"
    return f"/api/media/{episode['id']}/status"


def prepare_url(series_id: str, episode: Dict[str, Any]) -> str:
    video_id = episode.get("video_id")
    if video_id:
        return f"/api/media/{series_id}/{video_id}/prepare"
    return f"/api/media/{episode['id']}/prepare"
