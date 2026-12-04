from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, Iterator, Optional, Tuple, Union
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse


VIDEO_MIME_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".rmvb": "application/vnd.rn-realmedia-vbr",
    ".rm": "application/vnd.rn-realmedia",
    ".wmv": "video/x-ms-wmv",
    ".avi": "video/x-msvideo",
    ".flv": "video/x-flv",
    ".mpeg": "video/mpeg",
    ".mpg": "video/mpeg",
    ".ts": "video/mp2t",
    ".m2ts": "video/mp2t",
}
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


def parse_range_header(value: Optional[str], file_size: int) -> Optional[ByteRange]:
    if not value:
        return None
    if file_size <= 0 or not value.lower().startswith("bytes="):
        raise ValueError("invalid range")
    raw = value[6:].strip()
    if not raw or "," in raw or "-" not in raw:
        raise ValueError("invalid range")
    start_text, end_text = raw.split("-", 1)
    try:
        if not start_text:
            suffix_length = int(end_text)
            if suffix_length <= 0:
                raise ValueError
            start = max(file_size - suffix_length, 0)
            end = file_size - 1
        else:
            start = int(start_text)
            end = int(end_text) if end_text else file_size - 1
    except ValueError as exc:
        raise ValueError("invalid range") from exc
    if start < 0 or start >= file_size or end < start:
        raise ValueError("range not satisfiable")
    return ByteRange(start=start, end=min(end, file_size - 1))


def media_content_type(path: Path) -> str:
    return VIDEO_MIME_TYPES.get(
        path.suffix.lower(),
        mimetypes.guess_type(path.name)[0] or "application/octet-stream",
    )


def _file_chunks(
    handle: BinaryIO,
    length: int,
) -> Iterator[bytes]:
    remaining = length
    while remaining > 0:
        chunk = handle.read(min(CHUNK_SIZE, remaining))
        if not chunk:
            break
        remaining -= len(chunk)
        yield chunk


def build_media_response(
    file_path: Path,
    media_root: Union[Path, Iterable[Path]],
    range_header: Optional[str] = None,
    head_only: bool = False,
) -> Response:
    try:
        resolved = file_path.expanduser().resolve(strict=True)
        roots = (
            [media_root]
            if isinstance(media_root, Path)
            else list(media_root)
        )
        authorized = False
        for value in roots:
            root = value.expanduser().resolve(strict=True)
            try:
                resolved.relative_to(root)
                authorized = True
                break
            except ValueError:
                continue
        if not authorized:
            raise ValueError("outside media roots")
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="视频文件不存在")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="视频文件不存在")

    file_size = resolved.stat().st_size
    try:
        requested = parse_range_header(range_header, file_size)
    except ValueError:
        return Response(
            status_code=416,
            headers={
                "Content-Range": f"bytes */{file_size}",
                "Accept-Ranges": "bytes",
            },
        )

    start = requested.start if requested else 0
    end = requested.end if requested else file_size - 1
    length = requested.length if requested else file_size
    status_code = 206 if requested else 200
    ascii_name = resolved.name.encode("ascii", "ignore").decode("ascii") or "video"
    headers: Dict[str, str] = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Content-Disposition": (
            f'inline; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(resolved.name)}"
        ),
        "Cache-Control": "private, max-age=3600",
    }
    if requested:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    media_type = media_content_type(resolved)
    if head_only:
        return Response(status_code=status_code, headers=headers, media_type=media_type)

    def iterator() -> Iterator[bytes]:
        with resolved.open("rb") as handle:
            handle.seek(start)
            yield from _file_chunks(handle, length)

    return StreamingResponse(
        iterator(),
        status_code=status_code,
        headers=headers,
        media_type=media_type,
    )
