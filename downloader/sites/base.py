from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from typing import List
from urllib.parse import urlsplit

from downloader.browser import ChromeSeriesBrowser
from downloader.models import PageSnapshot, PlaylistItem


class SiteAnalysisError(RuntimeError):
    pass


@dataclass(frozen=True)
class AnalyzedEpisode:
    index: int
    title: str
    url: str


@dataclass(frozen=True)
class AnalysisResult:
    source_url: str
    source_site: str
    source_series_id: int
    title: str
    download_mode: str
    declared_count: int
    items: List[AnalyzedEpisode]

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class SitePlaylist:
    title: str
    items: List[PlaylistItem]
    declared_count: int
    tags: List[str]


class SiteStrategy(ABC):
    name = ""
    allowed_hosts: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return any(
            host == item or host.endswith(f".{item}")
            for item in self.allowed_hosts
        )

    def media_referer(self, page_url: str) -> str | None:
        return page_url

    @abstractmethod
    def source_series_id(self, url: str) -> int:
        raise NotImplementedError

    @abstractmethod
    def episode_id(self, url: str) -> int:
        raise NotImplementedError

    @abstractmethod
    def analyze(
        self,
        browser: ChromeSeriesBrowser,
        url: str,
    ) -> AnalysisResult:
        raise NotImplementedError

    @abstractmethod
    def extract_playlist(
        self,
        browser: ChromeSeriesBrowser,
        snapshot: PageSnapshot,
    ) -> SitePlaylist:
        raise NotImplementedError
