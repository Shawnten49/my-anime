from __future__ import annotations

from downloader.browser import ChromeSeriesBrowser
from downloader.catalog import NotFirstEpisodeError, video_id_from_url
from downloader.core import derive_series_name, normalize_page_url, single_page_title
from downloader.models import PageSnapshot

from .base import (
    AnalysisResult,
    AnalyzedEpisode,
    SiteAnalysisError,
    SitePlaylist,
    SiteStrategy,
)


class HanimeStrategy(SiteStrategy):
    name = "hanime"
    allowed_hosts = ("hanime1.me",)

    def source_series_id(self, url: str) -> int:
        return video_id_from_url(url)

    def episode_id(self, url: str) -> int:
        return video_id_from_url(url)

    def analyze(
        self,
        browser: ChromeSeriesBrowser,
        url: str,
    ) -> AnalysisResult:
        browser.goto(url)
        snapshot = browser.capture_media(15.0, None, capture_playlist=True)
        if snapshot.blocked_reason:
            raise SiteAnalysisError(
                f"页面被访问挑战拦截（{snapshot.blocked_reason}）"
            )
        playlist = self.extract_playlist(browser, snapshot)
        source_series_id = self.source_series_id(url)
        if playlist.items:
            if self.episode_id(playlist.items[0].url) != self.episode_id(url):
                raise NotFirstEpisodeError(
                    self.episode_id(url),
                    playlist.items[0].url,
                )
            return AnalysisResult(
                source_url=normalize_page_url(url),
                source_site="hanime1.me",
                source_series_id=source_series_id,
                title=playlist.title,
                download_mode="playlist",
                declared_count=max(
                    playlist.declared_count,
                    len(playlist.items),
                ),
                items=[
                    AnalyzedEpisode(
                        index=index,
                        title=item.label,
                        url=item.url,
                    )
                    for index, item in enumerate(playlist.items, start=1)
                ],
            )
        title = single_page_title(snapshot.share_title or snapshot.title)
        return AnalysisResult(
            source_url=normalize_page_url(url),
            source_site="hanime1.me",
            source_series_id=source_series_id,
            title=title,
            download_mode="single",
            declared_count=1,
            items=[AnalyzedEpisode(1, title, normalize_page_url(url))],
        )

    def extract_playlist(
        self,
        browser: ChromeSeriesBrowser,
        snapshot: PageSnapshot,
    ) -> SitePlaylist:
        items = list(snapshot.playlist_items)
        items.reverse()
        title = snapshot.playlist_name or derive_series_name(
            snapshot.title,
            snapshot.site_name,
            fallback=snapshot.playlist_name or "未命名系列",
        )
        return SitePlaylist(
            title=title,
            items=items,
            declared_count=snapshot.playlist_declared_count or len(items),
            tags=list(snapshot.tags),
        )
