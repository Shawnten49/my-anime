from __future__ import annotations

import re
from typing import Dict, List
from urllib.parse import urljoin, urlsplit

from downloader.browser import ChromeSeriesBrowser
from downloader.core import normalize_page_url
from downloader.models import PageSnapshot, PlaylistItem

from .base import (
    AnalysisResult,
    AnalyzedEpisode,
    SiteAnalysisError,
    SitePlaylist,
    SiteStrategy,
)


DM84_PATH = re.compile(
    r"^/p/(?P<series>\d+)-(?P<line>\d+)-(?P<episode>\d+)\.html$",
    re.IGNORECASE,
)


class Dm84Strategy(SiteStrategy):
    name = "dm84"
    allowed_hosts = ("dm84.tv",)

    @staticmethod
    def _identity(url: str) -> Dict[str, int]:
        match = DM84_PATH.match(urlsplit(url).path)
        if not match:
            raise SiteAnalysisError(f"无法识别 dm84 播放地址: {url}")
        return {
            key: int(value)
            for key, value in match.groupdict().items()
        }

    def source_series_id(self, url: str) -> int:
        return self._identity(url)["series"]

    def episode_id(self, url: str) -> int:
        return self._identity(url)["episode"]

    def media_referer(self, page_url: str) -> str | None:
        return None

    def analyze(
        self,
        browser: ChromeSeriesBrowser,
        url: str,
    ) -> AnalysisResult:
        browser.goto(url)
        browser.page.wait_for_timeout(1200)
        playlist = self.extract_playlist(browser, PageSnapshot(page_url=url, title=""))
        if not playlist.items:
            raise SiteAnalysisError("dm84 页面没有找到可下载的分集列表")
        identity = self._identity(url)
        first_identity = self._identity(playlist.items[0].url)
        if first_identity["episode"] != identity["episode"]:
            raise SiteAnalysisError("请从当前线路的第一集开始分析")
        return AnalysisResult(
            source_url=normalize_page_url(url),
            source_site="dm84.tv",
            source_series_id=identity["series"],
            title=playlist.title,
            download_mode="playlist",
            declared_count=max(playlist.declared_count, len(playlist.items)),
            items=[
                AnalyzedEpisode(
                    index=index,
                    title=item.label,
                    url=item.url,
                )
                for index, item in enumerate(playlist.items, start=1)
            ],
        )

    def extract_playlist(
        self,
        browser: ChromeSeriesBrowser,
        snapshot: PageSnapshot,
    ) -> SitePlaylist:
        payload = browser.page.evaluate(
            """
            () => {
              const titleLink = document.querySelector(".v_title a");
              const tabs = Array.from(document.querySelectorAll(
                ".tab_control.play_from li"
              ));
              let activeLine = tabs.findIndex((item) =>
                item.classList.contains("current")
              );
              if (activeLine < 0) activeLine = 0;
              const lists = Array.from(document.querySelectorAll(
                "#play_list ul.play_list"
              ));
              const selected = lists[activeLine] || lists[0] || null;
              const items = selected
                ? Array.from(selected.querySelectorAll("a[href]")).map((link) => ({
                    url: link.href || link.getAttribute("href") || "",
                    label: (link.innerText || link.textContent || "").trim()
                  }))
                : [];
              const tags = Array.from(document.querySelectorAll(
                ".v_desc a[href*='show-']"
              )).map((link) =>
                (link.innerText || link.textContent || "").trim()
              ).filter(Boolean);
              return {
                title: titleLink
                  ? (titleLink.innerText || titleLink.textContent || "").trim()
                  : (document.title || "").split("-")[0].trim(),
                items,
                tags
              };
            }
            """
        )
        normalized = []
        for item in payload.get("items") or []:
            url = normalize_page_url(
                urljoin(browser.page.url, str(item.get("url") or ""))
            )
            try:
                episode = self._identity(url)["episode"]
            except SiteAnalysisError:
                continue
            normalized.append(
                {
                    "episode": episode,
                    "url": url,
                    "label": str(item.get("label") or episode),
                }
            )
        normalized.sort(key=lambda item: item["episode"])
        title = str(payload.get("title") or "未命名dm84系列").strip()
        items = [
            PlaylistItem(
                url=str(item["url"]),
                label=f"{title} 第{item['episode']}集",
            )
            for item in normalized
        ]
        return SitePlaylist(
            title=title,
            items=items,
            declared_count=len(items),
            tags=[
                str(tag).strip()
                for tag in payload.get("tags") or []
                if str(tag).strip()
            ],
        )
