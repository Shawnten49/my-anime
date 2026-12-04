from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit

from .models import MediaCandidate


NEXT_LABELS = (
    "下一话",
    "下一集",
    "下一回",
    "下一章",
    "下一期",
    "后一话",
    "下一部",
    "next",
    "next episode",
)
PREV_LABELS = (
    "上一话",
    "上一集",
    "上一回",
    "上一章",
    "上一期",
    "前一话",
    "上一部",
    "previous",
    "prev",
    "previous episode",
)
DISABLED_MARKERS = (
    "disabled",
    "is-disabled",
    "unavailable",
    "不可用",
    "没有了",
    "不存在",
)
MEDIA_EXTENSIONS = (".m3u8", ".mpd", ".mp4", ".webm", ".m4v", ".mov", ".mkv")
SEGMENT_EXTENSIONS = (".ts", ".m4s", ".aac", ".vtt", ".key")
HTML_MIME_TYPES = {
    "text/html",
    "application/xhtml+xml",
    "application/json",
    "text/plain",
}
BLOCKED_PAGE_MARKERS = (
    "attention required! | cloudflare",
    "sorry, you have been blocked",
    "you are unable to access",
    "checking if the site connection is secure",
    "just a moment...",
    "verify you are human",
)
CHINESE_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
CHINESE_UNITS = {"十": 10, "百": 100, "千": 1000}
EPISODE_PATTERNS = (
    re.compile(
        r"第\s*(?P<num>\d{1,4}|[零〇一二两三四五六七八九十百千]+)\s*"
        r"(?P<suffix>话|集|回|章|期)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<!\d)(?P<num>\d{1,4})\s*(?P<suffix>话|集|回|章|期)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:#|＃)\s*(?P<num>\d{1,4})(?=\D|$)"),
    re.compile(
        r"\b(?:episode|ep)\s*(?P<num>0*\d{1,4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bS\d{1,2}E(?P<num>0*\d{1,3})\b", re.IGNORECASE),
)
SEPARATOR_EDGE_PATTERN = r"^[\s\-_|—:：·•>»→/]+|[\s\-_|—:：·•>»→/]+$"


def normalize_page_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def sanitize_filename(value: str, fallback: str = "video", max_length: int = 140) -> str:
    value = unicodedata.normalize("NFKC", value or "")
    value = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if not value:
        value = fallback
    return value[:max_length].rstrip(" .")


def normalize_episode_name(value: str) -> str:
    cleaned = sanitize_filename(value, fallback="01话", max_length=100)
    suffix = Path(cleaned).suffix.lower()
    if suffix in MEDIA_EXTENSIONS:
        cleaned = cleaned[: -len(suffix)].rstrip(" .")
    return cleaned or "01话"


def detect_blocked_page(title: str, body_text: str = "") -> str:
    title_lower = compact_label(title).lower()
    body_lower = compact_label(body_text).lower()
    if "cloudflare" in title_lower and (
        "attentionrequired" in title_lower or "justamoment" in title_lower
    ):
        return "Cloudflare 访问挑战"
    for marker in BLOCKED_PAGE_MARKERS:
        compact_marker = compact_label(marker).lower()
        if compact_marker in title_lower:
            return marker
        if compact_marker in body_lower:
            return marker
    return ""


def _chinese_number_to_int(value: str) -> Optional[int]:
    if not value:
        return None
    if not any(character in CHINESE_UNITS for character in value):
        digits = "".join(str(CHINESE_DIGITS[character]) for character in value)
        return int(digits) if digits else None

    total = 0
    section = 0
    number = 0
    for character in value:
        if character in CHINESE_DIGITS:
            number = CHINESE_DIGITS[character]
            continue
        unit = CHINESE_UNITS.get(character)
        if unit is None:
            return None
        if unit == 10 and section == 0 and number == 0:
            number = 1
        section += number * unit
        number = 0
    return total + section + number


def _numbers_to_int(value: str) -> Optional[int]:
    if not value:
        return None
    if value.isdigit():
        return int(value)
    return _chinese_number_to_int(value)


def _find_episode(title: str):
    for pattern in EPISODE_PATTERNS:
        match = pattern.search(title)
        if match:
            return match
    return None


def _strip_site_name(value: str, site_name: str) -> str:
    if not site_name:
        return value
    separators = r"[\s\-_|—:：·•>»→/]+"
    pattern = re.compile(
        rf"(?:^|{separators}){re.escape(site_name)}(?:$|{separators})",
        re.IGNORECASE,
    )
    return pattern.sub(" ", value)


def _clean_title_fragment(value: str) -> str:
    value = re.sub(SEPARATOR_EDGE_PATTERN, "", value or "")
    value = re.sub(r"\s+", " ", value).strip()
    return re.sub(SEPARATOR_EDGE_PATTERN, "", value).strip()


def extract_episode_label(title: str, sequence_index: int) -> str:
    number = extract_episode_number(title)
    match = _find_episode(title or "")
    if number is None or match is None:
        return f"{max(1, sequence_index):02d}话"

    suffix = match.groupdict().get("suffix") or "话"
    width = max(2, len(str(number)))
    return f"{number:0{width}d}{suffix}"


def extract_episode_number(
    title: str,
    allow_trailing_number: bool = False,
) -> Optional[int]:
    match = _find_episode(title or "")
    if not match:
        if allow_trailing_number:
            trailing = re.search(r"(?<!\d)(\d{1,4})\s*$", title or "")
            return int(trailing.group(1)) if trailing else None
        return None
    return _numbers_to_int(match.group("num"))


def derive_series_name(
    title: str,
    site_name: str = "",
    fallback: str = "未命名系列",
) -> str:
    cleaned_title = _clean_title_fragment(_strip_site_name(title or "", site_name))
    if not cleaned_title:
        return sanitize_filename(fallback, fallback="未命名系列", max_length=100)

    match = _find_episode(cleaned_title)
    if match:
        before = _clean_title_fragment(cleaned_title[: match.start()])
        after = _clean_title_fragment(cleaned_title[match.end() :])
        series_name = before or after
    else:
        series_name = cleaned_title

    series_name = _clean_title_fragment(series_name)
    if not series_name:
        series_name = fallback
    return sanitize_filename(series_name, fallback="未命名系列", max_length=100)


def compact_label(value: str) -> str:
    return re.sub(r"[\s\u00a0:：·•\-—>»→]+", "", value or "").lower()


def labels_for_direction(direction: str) -> Tuple[str, ...]:
    if direction == "next":
        return NEXT_LABELS
    if direction == "prev":
        return PREV_LABELS
    raise ValueError("direction must be 'next' or 'prev'")


def is_matching_label(
    label: str,
    direction: str,
    disabled: bool = False,
    extra_labels: Optional[Sequence[str]] = None,
) -> bool:
    if disabled:
        return False
    compact = compact_label(label)
    if not compact or any(marker in compact for marker in DISABLED_MARKERS):
        return False
    labels = labels_for_direction(direction)
    if extra_labels:
        labels = tuple(extra_labels) + labels
    return any(compact_label(candidate) in compact for candidate in labels)


def media_score(url: str, mime: str = "", source: str = "network") -> int:
    lower_url = url.lower()
    lower_mime = (mime or "").lower()
    path = urlsplit(lower_url).path
    if not lower_url.startswith(("http://", "https://")):
        return -1000
    if lower_url.startswith("blob:") or path.endswith(SEGMENT_EXTENSIONS):
        return -1000

    score = 10 if source == "dom" else 0
    if path.endswith(".m3u8") or "mpegurl" in lower_mime:
        score += 100
    elif path.endswith(".mpd") or "dash+xml" in lower_mime:
        score += 90
    elif path.endswith(".mp4") or lower_mime == "video/mp4":
        score += 110
    elif path.endswith((".webm", ".mkv", ".mov")) or lower_mime.startswith("video/"):
        score += 100
    elif lower_mime.startswith("audio/") or path.endswith((".mp3", ".m4a")):
        score += 20
    else:
        score -= 50

    quality_points = {
        "2160": 60,
        "4k": 60,
        "1080": 40,
        "720": 20,
        "480": 10,
        "360": 5,
        "240": 0,
    }
    for quality in ("2160", "4k", "1080", "720", "480", "360", "240"):
        if quality in lower_url:
            score += quality_points[quality]
            break
    return score


def is_media_candidate(url: str, mime: str = "", resource_type: str = "") -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    lower_url = url.lower()
    path = urlsplit(lower_url).path
    if path.endswith(SEGMENT_EXTENSIONS):
        return False
    if resource_type in {"media", "xhr", "fetch"}:
        if any(path.endswith(ext) for ext in MEDIA_EXTENSIONS):
            return True
    if (mime or "").lower().startswith(("video/", "audio/")):
        return True
    if path.endswith((".m3u8", ".mpd")):
        return True
    return False


def rank_candidates(candidates: Iterable[MediaCandidate]) -> List[MediaCandidate]:
    unique = {}
    for candidate in candidates:
        score = candidate.score or media_score(candidate.url, candidate.mime, candidate.source)
        current = unique.get(candidate.identity())
        upgraded = MediaCandidate(
            url=candidate.url,
            mime=candidate.mime or (current.mime if current else ""),
            source=candidate.source,
            score=score,
        )
        if current is None or upgraded.score >= current.score:
            unique[candidate.identity()] = upgraded
    ranked = sorted(unique.values(), key=lambda item: item.score, reverse=True)
    has_video = any(
        item.score >= 60
        or item.mime.lower().startswith("video/")
        or urlsplit(item.url).path.lower().endswith((".m3u8", ".mpd", ".mp4", ".webm", ".mkv"))
        for item in ranked
    )
    if has_video:
        ranked = [
            item
            for item in ranked
            if not (
                item.mime.lower().startswith("audio/")
                or urlsplit(item.url).path.lower().endswith((".mp3", ".m4a", ".aac"))
            )
        ]
    return ranked


def media_url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]


def absolute_output_base(
    output_root: Path,
    series_name: str,
    episode_label: str,
) -> Path:
    series_directory = output_root / sanitize_filename(
        series_name,
        fallback="未命名系列",
        max_length=100,
    )
    episode_name = sanitize_filename(episode_label, fallback="01话", max_length=100)
    return series_directory / episode_name


def playlist_episode_label(sequence_index: int, playlist_title: str) -> str:
    title = sanitize_filename(playlist_title, fallback="未命名视频", max_length=120)
    return f"{max(1, sequence_index):02d}-{title}"


def single_page_title(value: str) -> str:
    raw_title = (value or "").strip()
    bracket_pattern = re.compile(r"\[[^\]]*\]")
    bracket_contents = [
        match.group(0)[1:-1].strip()
        for match in bracket_pattern.finditer(raw_title)
        if match.group(0)[1:-1].strip()
    ]
    without_brackets = bracket_pattern.sub(" ", raw_title)
    cleaned = sanitize_filename(
        without_brackets,
        fallback="",
        max_length=120,
    )
    if cleaned:
        return cleaned
    if bracket_contents:
        middle = bracket_contents[(len(bracket_contents) - 1) // 2]
        return sanitize_filename(
            middle,
            fallback="未命名视频",
            max_length=120,
        )
    return "未命名视频"


def normalize_tag_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    normalized = re.sub(r"[\x00-\x1f\x7f]+", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = re.sub(r"\s*\(\s*\d+\s*\)\s*$", "", normalized).strip()
    normalized = re.sub(r"^[#＃]+\s*", "", normalized)
    if normalized.casefold() in {"add", "remove"}:
        return ""
    return normalized


def normalize_tag_names(values: Iterable[str]) -> List[str]:
    result = []
    seen = set()
    for value in values:
        name = normalize_tag_name(str(value))
        if not name:
            continue
        key = unicodedata.normalize("NFC", name).casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(name)
    return result
