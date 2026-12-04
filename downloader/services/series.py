from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import urlsplit

from shared.paths import (
    default_catalog_for_output,
    default_legacy_state_for_output,
    default_log_dir_for_output,
)

from downloader.browser import ChromeSeriesBrowser, MediaNotFoundError
from downloader.catalog import SeriesCatalog
from downloader.core import (
    derive_series_name,
    normalize_page_url,
    sanitize_filename,
    single_page_title,
)
from downloader.download.transfer import download_candidate
from downloader.models import CatalogEpisode, PageSnapshot, PlaylistItem
from downloader.run_logging import RunLogger, format_bytes
from downloader.sites import default_site_registry


class BlockedPageError(RuntimeError):
    pass


class DownloadCancelled(RuntimeError):
    pass


@dataclass
class DownloadSettings:
    start_url: str
    output_dir: Path
    state_file: Optional[Path] = None
    profile_dir: Path = Path(".chrome-profile")
    catalog_file: Optional[Path] = None
    legacy_state_file: Optional[Path] = None
    direction: str = "next"
    selector: Optional[str] = None
    play_selector: Optional[str] = None
    max_pages: int = 500
    retries: int = 3
    retry_delay: float = 3.0
    wait_media: float = 15.0
    navigation_timeout_ms: int = 45_000
    headless: bool = False
    chrome_executable: Optional[str] = None
    ignore_https_errors: bool = False
    allow_cross_origin: bool = False
    force: bool = False
    proxy: Optional[str] = None
    download_engine: str = "auto"
    pause_on_first_page: bool = False
    series_name: Optional[str] = None
    log_file: Optional[Path] = None
    progress_interval: float = 2.0
    cdp_url: Optional[str] = None
    episode_name: Optional[str] = None
    single_page: bool = False
    playlist_items: Optional[List[PlaylistItem]] = None
    selected_episode_indexes: Optional[set[int]] = None


class SeriesDownloader:
    def __init__(
        self,
        settings: DownloadSettings,
        log: Optional[Callable[[str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        on_episode_event: Optional[Callable[[Dict[str, object]], None]] = None,
    ):
        self.settings = settings
        self.external_log = log
        self.cancel_check = cancel_check
        self.on_episode_event = on_episode_event
        self.logger: Optional[RunLogger] = None
        self.catalog: Optional[SeriesCatalog] = None
        self._series_name = ""
        self._series_directory: Optional[Path] = None
        self.site_strategy = default_site_registry().find(settings.start_url)

    def _check_cancelled(self) -> None:
        if self.cancel_check and self.cancel_check():
            raise DownloadCancelled("下载任务已取消")

    def _emit_episode_event(self, event: Dict[str, object]) -> None:
        if self.on_episode_event:
            self.on_episode_event(event)

    def log(self, message: str, level: str = "INFO") -> None:
        if self.logger:
            self.logger.log(message, level)
        else:
            print(message, flush=True)
        if self.external_log:
            self.external_log(message)

    def progress(self, message: str) -> None:
        if self.logger:
            self.logger.progress(message)
        else:
            print(message, flush=True)
        if self.external_log:
            self.external_log(message)

    def _open_page(
        self,
        browser: ChromeSeriesBrowser,
        url: str,
        capture_playlist: bool = True,
    ) -> PageSnapshot:
        last_error: Optional[Exception] = None
        for attempt in range(1, self.settings.retries + 1):
            self._check_cancelled()
            try:
                browser.goto(url)
                snapshot = browser.capture_media(
                    self.settings.wait_media,
                    self.settings.play_selector,
                    capture_playlist=capture_playlist,
                )
                self._ensure_page_accessible(snapshot)
                return snapshot
            except BlockedPageError:
                raise
            except Exception as exc:
                last_error = exc
                self.log(f"页面打开失败（第 {attempt}/{self.settings.retries} 次）: {exc}")
                if attempt < self.settings.retries:
                    time.sleep(self.settings.retry_delay)
        raise RuntimeError(f"无法打开页面: {url}") from last_error

    def _ensure_page_accessible(self, snapshot: PageSnapshot) -> None:
        if not snapshot.blocked_reason:
            return
        raise BlockedPageError(
            f"页面被访问挑战拦截（{snapshot.blocked_reason}）。"
            "请用 --cdp-url http://127.0.0.1:9222 连接一个由你手动启动、"
            "已能在普通 Chrome 中正常访问该页面的会话。"
        )

    def _manual_media_wait(
        self,
        browser: ChromeSeriesBrowser,
        snapshot: PageSnapshot,
    ) -> PageSnapshot:
        if snapshot.candidates or not self.settings.pause_on_first_page:
            return snapshot
        self.log("未自动发现视频。请在 Chrome 中完成登录并播放视频，然后回到终端按 Enter。")
        try:
            input()
        except EOFError:
            pass
        updated = browser.wait_for_media(5.0, self.settings.play_selector)
        if not updated.candidates:
            time.sleep(2)
            updated = browser.wait_for_media(10.0, self.settings.play_selector)
        return updated

    def _semantic_playlist_items(self, snapshot: PageSnapshot) -> List[PlaylistItem]:
        items = list(snapshot.playlist_items)
        host = (urlsplit(snapshot.page_url).hostname or "").lower()
        if host.endswith("hanime1.me"):
            items.reverse()
        return items

    def _download_episode(
        self,
        browser: ChromeSeriesBrowser,
        snapshot: PageSnapshot,
        episode: CatalogEpisode,
        display_index: int,
        total: int,
        was_complete: bool,
    ) -> bool:
        if self.catalog is None:
            raise RuntimeError("下载清单数据库尚未初始化")
        output_base = episode.output_base()

        if was_complete and not self.settings.force:
            self.log(
                f"[{display_index:03d}/{total:03d}] 已完成，跳过: "
                f"{episode.existing_file()}"
            )
            return True

        last_error: Optional[Exception] = None
        base_attempts = episode.attempts
        for attempt in range(1, self.settings.retries + 1):
            self._check_cancelled()
            cumulative_attempt = base_attempts + attempt
            if attempt > 1:
                self.log(
                    f"[{display_index:03d}/{total:03d}] 重试 "
                    f"{attempt}/{self.settings.retries}，"
                    f"{self.settings.retry_delay:g} 秒后重新加载页面"
                )
                time.sleep(self.settings.retry_delay)
                try:
                    browser.reload()
                    snapshot = browser.capture_media(
                        self.settings.wait_media,
                        self.settings.play_selector,
                        capture_playlist=False,
                    )
                except Exception as exc:
                    last_error = exc
                    self.catalog.record(
                        episode.id,
                        "failed",
                        episode.series_id,
                        episode.download_mode,
                        attempts=cumulative_attempt,
                        last_error=f"页面刷新失败: {exc}",
                    )
                    self.log(f"[{display_index:03d}/{total:03d}] 页面刷新失败: {exc}")
                    continue

            if not snapshot.candidates:
                last_error = MediaNotFoundError("页面没有发现可下载的视频源")
                self.catalog.record(
                    episode.id,
                    "failed",
                    episode.series_id,
                    episode.download_mode,
                    attempts=cumulative_attempt,
                    last_error=str(last_error),
                )
                continue

            candidate = snapshot.candidates[(attempt - 1) % len(snapshot.candidates)]
            effective_proxy = self.settings.proxy or browser.detected_proxy() or None
            self.catalog.record(
                episode.id,
                "downloading",
                episode.series_id,
                episode.download_mode,
                attempts=cumulative_attempt,
                media_url=candidate.url,
                last_error="",
            )
            self.log(
                f"[{display_index:03d}/{total:03d}] 下载 "
                f"{episode.title} | {snapshot.title or snapshot.page_url}"
            )
            self.log(f"[{display_index:03d}/{total:03d}] 媒体: {candidate.url}")
            if effective_proxy and not self.settings.proxy:
                self.log(
                    f"[{display_index:03d}/{total:03d}] "
                    f"自动使用 Chrome 本地代理: {effective_proxy}"
                )

            cookie_file = None
            attempt_started = time.monotonic()
            try:
                cookie_file = browser.write_netscape_cookie_file()
                output_file, engine = download_candidate(
                    candidate=candidate,
                    output_base=output_base,
                    cookies=browser.download_cookies(),
                    cookie_file=cookie_file,
                    user_agent=browser.user_agent(),
                    referer=(
                        self.site_strategy.media_referer(snapshot.page_url)
                        if self.site_strategy
                        else snapshot.page_url
                    ),
                    retries=self.settings.retries,
                    proxy=effective_proxy,
                    force=self.settings.force,
                    engine=self.settings.download_engine,
                    on_progress_data=lambda data: self._emit_episode_event(
                        {
                            "phase": "progress",
                            "episode_index": episode.episode_index,
                            "anime_episode_id": episode.catalog_key,
                            "media_url": candidate.url,
                            **data,
                        }
                    ),
                    progress=lambda message: self.progress(
                        f"[{display_index:03d}/{total:03d}] {message}"
                    ),
                    progress_interval=self.settings.progress_interval,
                )
                elapsed = time.monotonic() - attempt_started
                file_size = output_file.stat().st_size if output_file.exists() else 0
                self.catalog.record(
                    episode.id,
                    "success",
                    episode.series_id,
                    episode.download_mode,
                    attempts=cumulative_attempt,
                    media_url=candidate.url,
                    output_file=output_file,
                    file_size_bytes=file_size,
                    engine=engine,
                    last_error="",
                )
                self.log(
                    f"[{display_index:03d}/{total:03d}] 完成: {output_file} | "
                    f"{format_bytes(file_size)} | 用时 {elapsed:.1f} 秒"
                )
                return True
            except Exception as exc:
                last_error = exc
                self.catalog.record(
                    episode.id,
                    "failed",
                    episode.series_id,
                    episode.download_mode,
                    attempts=cumulative_attempt,
                    media_url=candidate.url,
                    last_error=str(exc),
                )
                self.log(f"[{display_index:03d}/{total:03d}] 失败: {exc}")
            finally:
                if cookie_file and cookie_file.exists():
                    cookie_file.unlink()

        self.catalog.record(
            episode.id,
            "failed",
            episode.series_id,
            episode.download_mode,
            attempts=base_attempts + self.settings.retries,
            last_error=str(last_error or "未知错误"),
        )
        return False

    def _run_loop(self, counts: Dict[str, int], episodes) -> str:
        settings = self.settings
        if self.catalog is None:
            raise RuntimeError("下载清单数据库尚未初始化")
        if settings.single_page:
            return self._run_single_page(counts, episodes)
        source_series_id = (
            self.site_strategy.source_series_id(settings.start_url)
            if self.site_strategy
            else None
        )
        self.catalog.inspect_start(
            settings.start_url,
            source_series_id=source_series_id,
        )

        with ChromeSeriesBrowser(
            profile_dir=settings.profile_dir,
            chrome_executable=settings.chrome_executable,
            headless=settings.headless,
            navigation_timeout_ms=settings.navigation_timeout_ms,
            ignore_https_errors=settings.ignore_https_errors,
            proxy=settings.proxy,
            cdp_url=settings.cdp_url,
        ) as browser:
            self.log(f"\n[001] 打开第一集: {settings.start_url}")
            first_snapshot = self._open_page(
                browser,
                settings.start_url,
                capture_playlist=True,
            )
            strategy_playlist = (
                self.site_strategy.extract_playlist(browser, first_snapshot)
                if self.site_strategy
                else None
            )
            playlist_items = (
                list(settings.playlist_items)
                if settings.playlist_items is not None
                else (
                    strategy_playlist.items
                    if strategy_playlist is not None
                    else self._semantic_playlist_items(first_snapshot)
                )
            )
            fallback_name = urlsplit(settings.start_url).hostname or "未命名系列"
            series_name = (
                settings.series_name
                or (strategy_playlist.title if strategy_playlist else "")
                or first_snapshot.playlist_name
            )
            if not series_name:
                series_name = derive_series_name(
                    first_snapshot.title,
                    first_snapshot.site_name,
                    fallback=fallback_name,
                )
            plan = self.catalog.prepare(
                input_url=settings.start_url,
                playlist_items=playlist_items,
                series_name=series_name,
                output_root=settings.output_dir,
                declared_count=(
                    strategy_playlist.declared_count
                    if strategy_playlist
                    else first_snapshot.playlist_declared_count
                ),
                force=settings.force,
                source_series_id=source_series_id,
            )
            self._series_name = plan.series_name
            self._series_directory = plan.download_dir
            self.catalog.replace_series_tags(
                str(plan.series_id),
                (
                    strategy_playlist.tags
                    if strategy_playlist
                    else first_snapshot.tags
                ),
            )
            report = plan.sync_report
            self.log(
                f"清单校验: 页面 {len(playlist_items)} 项，"
                f"数据库活动项 {len(plan.episodes)} 项"
            )
            self.log(
                f"清单同步: 新增 {report.added}，更新 {report.updated}，"
                f"失效 {report.deactivated}，旧状态导入 {report.legacy_imported}"
            )
            self.log(f"系列 ID: {plan.series_id}")
            self.log(f"系列目录: {plan.download_dir}")
            tags = (
                strategy_playlist.tags
                if strategy_playlist
                else first_snapshot.tags
            )
            if tags:
                self.log("分类标签: " + "、".join(tags))

            process_episodes = [
                episode
                for episode in plan.episodes
                if (
                    settings.selected_episode_indexes is None
                    or episode.episode_index in settings.selected_episode_indexes
                )
            ]
            total = len(process_episodes)
            stop_reason = ""
            first_snapshot_available = True
            for position, episode in enumerate(process_episodes, start=1):
                self._check_cancelled()
                if position > settings.max_pages:
                    stop_reason = f"达到最大清单项限制 {settings.max_pages}"
                    break
                counts["pages"] += 1
                existing = episode.existing_file()
                output_matches = bool(
                    existing
                    and existing.parent == episode.output_base().parent
                    and existing.stem == episode.output_base().name
                )
                was_complete = (
                    episode.status == "success"
                    and existing is not None
                    and output_matches
                    and not settings.force
                )
                self._emit_episode_event(
                    {
                        "phase": "started",
                        "index": position,
                        "episode_index": episode.episode_index,
                        "anime_episode_id": episode.catalog_key,
                        "total": total,
                        "title": episode.title,
                    }
                )

                snapshot = None
                if not was_complete:
                    try:
                        if (
                            normalize_page_url(episode.url)
                            == normalize_page_url(settings.start_url)
                            and first_snapshot_available
                        ):
                            snapshot = first_snapshot
                            if position == 1:
                                snapshot = self._manual_media_wait(browser, snapshot)
                                self._ensure_page_accessible(snapshot)
                        else:
                            self.log(
                                f"\n[{position:03d}/{total:03d}] "
                                f"打开: {episode.url}"
                            )
                            snapshot = self._open_page(
                                browser,
                                episode.url,
                                capture_playlist=False,
                            )
                    except BlockedPageError:
                        raise
                    except Exception as exc:
                        self.catalog.record(
                            episode.id,
                            "failed",
                            episode.series_id,
                            episode.download_mode,
                            attempts=episode.attempts + 1,
                            last_error=str(exc),
                        )
                        counts["failed"] += 1
                        episodes.append(
                            self._summary_episode(
                                episode,
                                "failed",
                                str(exc),
                            )
                        )
                        self._emit_episode_event(
                            {
                                "phase": "finished",
                                "index": position,
                                "episode_index": episode.episode_index,
                                "anime_episode_id": episode.catalog_key,
                                "total": total,
                                "title": episode.title,
                                "outcome": "failed",
                                "last_error": str(exc),
                                "attempts": episode.attempts + 1,
                            }
                        )
                        continue
                    first_snapshot_available = False

                completed = self._download_episode(
                    browser=browser,
                    snapshot=snapshot or first_snapshot,
                    episode=episode,
                    display_index=position,
                    total=total,
                    was_complete=was_complete,
                )
                if completed and was_complete:
                    counts["skipped"] += 1
                    outcome = "skipped"
                elif completed:
                    counts["success"] += 1
                    outcome = "success"
                else:
                    counts["failed"] += 1
                    outcome = "failed"
                current = self.catalog.get(
                    episode.id,
                    series_id=episode.series_id,
                    download_mode=episode.download_mode,
                ) or episode
                episodes.append(
                    self._summary_episode(
                        current,
                        outcome,
                        current.last_error,
                    )
                )
                self._emit_episode_event(
                    {
                        "phase": "finished",
                        "index": position,
                        "episode_index": episode.episode_index,
                        "anime_episode_id": episode.catalog_key,
                        "total": total,
                        "title": episode.title,
                        "outcome": outcome,
                        "media_url": current.media_url,
                        "file_path": current.output_file,
                        "file_size_bytes": current.file_size_bytes,
                        "engine": current.engine,
                        "attempts": current.attempts,
                        "last_error": current.last_error,
                    }
                )
            else:
                stop_reason = "下载清单已全部处理"
        return stop_reason

    def _run_single_page(self, counts: Dict[str, int], episodes) -> str:
        settings = self.settings
        if self.catalog is None:
            raise RuntimeError("下载清单数据库尚未初始化")
        self._check_cancelled()
        with ChromeSeriesBrowser(
            profile_dir=settings.profile_dir,
            chrome_executable=settings.chrome_executable,
            headless=settings.headless,
            navigation_timeout_ms=settings.navigation_timeout_ms,
            ignore_https_errors=settings.ignore_https_errors,
            proxy=settings.proxy,
            cdp_url=settings.cdp_url,
        ) as browser:
            self.log(f"\n[001] 打开单页视频: {settings.start_url}")
            snapshot = self._open_page(
                browser,
                settings.start_url,
                capture_playlist=False,
            )
            snapshot = self._manual_media_wait(browser, snapshot)
            self._ensure_page_accessible(snapshot)
            raw_single_title = snapshot.share_title or snapshot.title
            cleaned_single_title = single_page_title(raw_single_title)
            plan = self.catalog.prepare_single(
                input_url=settings.start_url,
                page_title=cleaned_single_title,
                output_root=settings.output_dir,
                series_name=settings.series_name or "",
                force=settings.force,
            )
            self._series_name = plan.series_name
            self._series_directory = plan.download_dir
            self.catalog.replace_series_tags(
                f"single-{plan.series_id}",
                snapshot.tags,
            )
            episode = plan.episodes[0]
            self.log("下载模式: 单页模式")
            self.log("特殊标识: download_mode=single")
            self.log(f"单页标题元素: {raw_single_title}")
            if raw_single_title != cleaned_single_title:
                self.log(f"标题清理结果: {cleaned_single_title}")
            self.log(f"单页目录: {plan.download_dir}")
            if snapshot.tags:
                self.log("分类标签: " + "、".join(snapshot.tags))
            counts["pages"] = 1
            existing = episode.existing_file()
            was_complete = (
                episode.status == "success"
                and existing is not None
                and not settings.force
            )
            self._emit_episode_event(
                {
                    "phase": "started",
                    "index": 1,
                    "episode_index": episode.episode_index,
                    "anime_episode_id": episode.catalog_key,
                    "total": 1,
                    "title": episode.title,
                }
            )
            completed = self._download_episode(
                browser=browser,
                snapshot=snapshot,
                episode=episode,
                display_index=1,
                total=1,
                was_complete=was_complete,
            )
            if completed and was_complete:
                counts["skipped"] += 1
                outcome = "skipped"
            elif completed:
                counts["success"] += 1
                outcome = "success"
            else:
                counts["failed"] += 1
                outcome = "failed"
            current = self.catalog.get(
                episode.id,
                series_id=episode.series_id,
                download_mode="single",
            ) or episode
            episodes.append(
                self._summary_episode(
                    current,
                    outcome,
                    current.last_error,
                )
            )
            self._emit_episode_event(
                {
                    "phase": "finished",
                    "index": 1,
                    "episode_index": episode.episode_index,
                    "anime_episode_id": episode.catalog_key,
                    "total": 1,
                    "title": episode.title,
                    "outcome": outcome,
                    "media_url": current.media_url,
                    "file_path": current.output_file,
                    "file_size_bytes": current.file_size_bytes,
                    "engine": current.engine,
                    "attempts": current.attempts,
                    "last_error": current.last_error,
                }
            )
        return "单页视频下载完成"

    def _summary_episode(
        self,
        episode: CatalogEpisode,
        outcome: str,
        error: str,
    ) -> Dict[str, object]:
        return {
            "id": episode.id,
            "series_id": episode.series_id,
            "download_mode": episode.download_mode,
            "episode": (
                f"{episode.episode_index:02d}-{episode.title}"
            ),
            "title": episode.title,
            "page_url": episode.url,
            "outcome": outcome,
            "media_url": episode.media_url,
            "output_file": episode.output_file,
            "file_size_bytes": episode.file_size_bytes,
            "engine": episode.engine,
            "attempts": episode.attempts,
            "error": error,
        }

    def run(self) -> Dict[str, int]:
        settings = self.settings
        settings.output_dir = settings.output_dir.expanduser().resolve()
        settings.profile_dir = settings.profile_dir.expanduser().resolve()
        settings.output_dir.mkdir(parents=True, exist_ok=True)

        legacy_state_file = (
            settings.legacy_state_file
            or settings.state_file
            or default_legacy_state_for_output(settings.output_dir)
        ).expanduser().resolve()
        catalog_file = (
            settings.catalog_file
            or default_catalog_for_output(settings.output_dir)
        ).expanduser().resolve()
        self.catalog = SeriesCatalog(
            catalog_file,
            legacy_state_file=legacy_state_file,
        )

        timestamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
        log_file = settings.log_file or (
            default_log_dir_for_output(settings.output_dir)
            / f"download-{timestamp}.log"
        )
        settings.log_file = log_file.expanduser().resolve()
        self.logger = RunLogger(
            settings.log_file,
            echo=self.external_log is None,
        )
        started_at = datetime.now().astimezone()
        started_monotonic = time.monotonic()
        counts = {"success": 0, "failed": 0, "skipped": 0, "pages": 0}
        episodes = []
        stop_reason = "运行未完成"
        status = "failed"
        self._series_name = ""
        self._series_directory = None

        self.log("下载任务开始")
        self.log(f"起始链接: {settings.start_url}")
        self.log(f"输出根目录: {settings.output_dir}")
        self.log(f"下载清单数据库: {catalog_file}")
        self.log(f"运行日志: {settings.log_file}")
        self.log(f"重试次数: {settings.retries}")
        self.log(
            "启动规则: 单页模式（不读取播放清单）"
            if settings.single_page
            else "启动规则: 只允许从播放清单第一集开始"
        )

        try:
            stop_reason = self._run_loop(counts, episodes)
        except KeyboardInterrupt:
            status = "interrupted"
            stop_reason = "用户中断"
            self.log("下载任务被用户中断，下载清单状态已保留", "WARN")
            raise
        except Exception as exc:
            status = "failed"
            stop_reason = f"运行异常: {exc}"
            self.log(stop_reason, "ERROR")
            raise
        else:
            status = "partial" if counts["failed"] else "success"
            self.log(f"下载结束: {stop_reason}")
        finally:
            finished_at = datetime.now().astimezone()
            summary = {
                "status": status,
                "started_at": started_at.isoformat(timespec="seconds"),
                "finished_at": finished_at.isoformat(timespec="seconds"),
                "elapsed_seconds": round(time.monotonic() - started_monotonic, 3),
                "start_url": settings.start_url,
                "direction": "first-to-last",
                "download_mode": "single" if settings.single_page else "playlist",
                "retries": settings.retries,
                "progress_interval_seconds": settings.progress_interval,
                "series_name": self._series_name,
                "series_directory": (
                    str(self._series_directory) if self._series_directory else ""
                ),
                "catalog_file": str(catalog_file),
                "counts": counts,
                "stop_reason": stop_reason,
                "episodes": episodes,
                "log_file": str(settings.log_file),
            }
            try:
                self.logger.write_summary(summary)
            except Exception as exc:
                self.logger.error(f"写入汇总日志失败: {exc}")
            finally:
                self.logger.close()
                self.logger = None
        return counts
