from __future__ import annotations

import argparse
import json
import re
import shutil
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from shared.paths import (
    default_catalog_for_output,
    default_legacy_state_for_output,
)

from .catalog import SeriesCatalog
from .state import StateStore


# Historical folders were manually renamed. The list order matches the episode
# number extracted from each local filename.
HISTORY_SERIES_IDS: Dict[str, List[int]] = {
    "euphoria": [23207, 23206, 23209, 23205, 13779, 13662],
    "りんかん倶楽部": [22597, 22596, 22848, 22130],
    "エルフィ淫夜へ国": [25323, 25322, 25321],
    "ドロップアウト": [13078, 13653],
    "ビッチな淫姉さまぁ": [27342, 36277, 37379, 37762],
    "医辱": [22537, 22536],
    "妻ネトリ": [12617, 13313, 39425, 87022],
    "姫騎士リリア": [23056, 23055, 23054, 23053, 23052, 23051],
    "新体操": [22989, 22988, 22987, 22986],
    "王女&女騎士": [13268, 37763],
    "続・王女&女騎士": [37523, 37763],
    "輪姦媚薬中毒": [13795, 13768],
}

HISTORY_TITLES = {
    25323: "愛爾菲娜 ～身處賤賣給淫夜的王國...～ 1",
    25322: "愛爾菲娜 ～身處賤賣給淫夜的王國...～ 2",
    25321: "愛爾菲娜 ～身處賤賣給淫夜的王國...～ 3",
    22537: "醫辱 1",
    22536: "醫辱 2",
    22989: "新體操(假) ～妖精們的輪舞曲～ Lesson 1",
    22988: "新體操(假) ～妖精們的輪舞曲～ Lesson 2",
    22987: "新體操(假) ～妖精們的輪舞曲～ Lesson 3",
    22986: "新體操(假) ～妖精們的輪舞曲～ Lesson 4",
}

RESERVED_DIRECTORIES = {"logs"}


def _normalize_directory_name(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _episode_sort_key(path: Path):
    match = re.search(r"(\d+(?:\.\d+)?)", path.stem)
    if not match:
        return (float("inf"), path.name)
    return (float(match.group(1)), path.name)


def _video_files(directory: Path) -> List[Path]:
    return sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in {".mp4", ".webm", ".mkv", ".mov", ".m4v"}
        ),
        key=_episode_sort_key,
    )


def _legacy_titles(path: Path) -> Dict[int, str]:
    if not path.is_file():
        return {}
    store = StateStore(path)
    titles = {}
    for url, value in (store.data.get("records") or {}).items():
        match = re.search(r"[?&]v=(\d+)", str(url))
        if not match or not isinstance(value, dict):
            continue
        title = str(value.get("title") or "").strip()
        if title:
            titles[int(match.group(1))] = title
    return titles


def _clean_title(video_id: int, legacy_titles: Dict[int, str]) -> str:
    if video_id in HISTORY_TITLES:
        return HISTORY_TITLES[video_id]
    title = legacy_titles.get(video_id, "")
    title = re.split(r"\s+-\s+H動漫", title, maxsplit=1)[0]
    title = title.replace("[中文字幕]", "").strip(" -")
    return title or f"历史视频 {video_id}"


def initialize_history(
    download_root: Path,
    catalog_path: Path | None = None,
    legacy_state_path: Path | None = None,
    delete_unmapped: bool = False,
) -> Dict[str, object]:
    download_root = download_root.expanduser().resolve()
    catalog_path = (
        catalog_path
        or default_catalog_for_output(download_root)
    ).expanduser().resolve()
    legacy_state_path = (
        legacy_state_path
        or default_legacy_state_for_output(download_root)
    ).expanduser().resolve()
    catalog = SeriesCatalog(catalog_path, legacy_state_file=legacy_state_path)
    legacy_titles = _legacy_titles(legacy_state_path)
    now = _now()
    report = {
        "catalog_file": str(catalog_path),
        "inserted": [],
        "updated": [],
        "skipped_series": [],
        "duplicate_ids": [],
        "unmapped_directories": [],
        "deleted_directories": [],
        "errors": [],
    }

    directories = sorted(
        path
        for path in download_root.iterdir()
        if path.is_dir()
        and not path.name.startswith(".")
        and path.name not in RESERVED_DIRECTORIES
    )
    normalized_ids = {
        _normalize_directory_name(name): ids
        for name, ids in HISTORY_SERIES_IDS.items()
    }

    for directory in directories:
        existing_series = catalog.series_for_storage_dir(directory)
        ids = normalized_ids.get(_normalize_directory_name(directory.name))
        files = _video_files(directory)
        if ids is None:
            if existing_series:
                report["skipped_series"].append(
                    {
                        "series_id": int(existing_series["source_series_id"]),
                        "directory": str(directory),
                        "item_count": int(existing_series["episode_count"]),
                    }
                )
                continue
            report["unmapped_directories"].append(str(directory))
            if delete_unmapped:
                shutil.rmtree(directory)
                report["deleted_directories"].append(str(directory))
            continue
        if len(files) != len(ids):
            report["errors"].append(
                f"{directory}: 视频文件 {len(files)} 个，ID 映射 {len(ids)} 个"
            )
            continue
        series_id = ids[0]
        if (
            existing_series
            and int(existing_series["source_series_id"]) != series_id
        ):
            report["errors"].append(
                f"{directory}: 已有系列 ID {existing_series['source_series_id']}，"
                f"映射 ID {series_id}"
            )
            continue

        episodes = []
        existing_ids = set()
        for index, (video_id, video_file) in enumerate(
            zip(ids, files),
            start=1,
        ):
            if catalog.get(video_id, series_id, "playlist") is not None:
                existing_ids.add(video_id)
            title = _clean_title(video_id, legacy_titles)
            file_path = video_file.resolve()
            episodes.append(
                {
                    "source_video_id": video_id,
                    "episode_number": index,
                    "title": title,
                    "page_url": f"https://hanime1.me/watch?v={video_id}",
                    "file_path": str(file_path),
                    "file_size_bytes": file_path.stat().st_size,
                    "created_at": now,
                }
            )
        changes = catalog.replace_history_series(
            series_name=directory.name,
            storage_dir=directory,
            episodes=episodes,
        )
        for index, item in enumerate(episodes, start=1):
            detail = {
                "id": item["source_video_id"],
                "series_id": series_id,
                "episode_index": index,
                "directory": str(directory),
                "file": item["file_path"],
                "file_size_bytes": item["file_size_bytes"],
            }
            if item["source_video_id"] in existing_ids:
                report["updated"].append(detail)
            else:
                report["inserted"].append(detail)
        if changes["deactivated"]:
            report.setdefault("deactivated", []).append(
                {"series_id": series_id, "count": changes["deactivated"]}
            )
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="初始化历史动漫下载清单")
    parser.add_argument(
        "--download-root",
        type=Path,
        default=Path("/Users/shawn/codexwork/comic2/download"),
    )
    parser.add_argument("--catalog-file", type=Path)
    parser.add_argument("--legacy-state-file", type=Path)
    parser.add_argument(
        "--delete-unmapped",
        action="store_true",
        help="删除无法恢复视频 ID 的动漫目录",
    )
    args = parser.parse_args(argv)
    report = initialize_history(
        download_root=args.download_root,
        catalog_path=args.catalog_file,
        legacy_state_path=args.legacy_state_file,
        delete_unmapped=args.delete_unmapped,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
