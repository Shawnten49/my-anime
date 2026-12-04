from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from downloader.browser import ChromeSeriesBrowser
from downloader.services.series import DownloadSettings
from downloader.sites import (
    AnalysisResult,
    AnalyzedEpisode,
    SiteAnalysisError,
    SiteStrategyRegistry,
    default_site_registry,
)


_DEFAULT_REGISTRY = default_site_registry()
DEFAULT_ALLOWED_HOSTS = set(_DEFAULT_REGISTRY.allowed_hosts)
AnalysisError = SiteAnalysisError


def _is_private_address(host: str) -> bool:
    try:
        addresses = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for address in addresses:
        try:
            value = ipaddress.ip_address(address[4][0])
        except ValueError:
            continue
        if (
            value.is_private
            or value.is_loopback
            or value.is_link_local
            or value.is_reserved
        ):
            return True
    return False


def validate_download_url(url: str, allowed_hosts: Optional[set[str]] = None) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise AnalysisError("下载地址必须是完整的 http:// 或 https:// URL")
    host = parts.hostname.lower()
    if host in {"localhost", "localhost.localdomain"} or _is_private_address(host):
        raise AnalysisError("不允许分析本机、内网或保留地址")
    hosts = allowed_hosts or DEFAULT_ALLOWED_HOSTS
    if hosts and not any(host == item or host.endswith(f".{item}") for item in hosts):
        raise AnalysisError(f"当前不允许分析站点: {host}")
    return url


class SeriesAnalyzer:
    def __init__(
        self,
        *,
        cdp_url: Optional[str] = None,
        profile_dir: Path | None = None,
        allowed_hosts: Optional[set[str]] = None,
        registry: SiteStrategyRegistry | None = None,
    ):
        profile = Path(profile_dir or ".").expanduser()
        self.settings = DownloadSettings(
            start_url="",
            output_dir=profile,
            profile_dir=profile,
            cdp_url=cdp_url,
            headless=False,
        )
        self.allowed_hosts = allowed_hosts
        self.registry = registry or default_site_registry()

    def analyze(self, input_url: str) -> AnalysisResult:
        input_url = validate_download_url(input_url, self.allowed_hosts)
        strategy = self.registry.resolve(input_url)
        with ChromeSeriesBrowser(
            profile_dir=self.settings.profile_dir,
            chrome_executable=self.settings.chrome_executable,
            headless=self.settings.headless,
            navigation_timeout_ms=self.settings.navigation_timeout_ms,
            ignore_https_errors=self.settings.ignore_https_errors,
            proxy=self.settings.proxy,
            cdp_url=self.settings.cdp_url,
        ) as browser:
            return strategy.analyze(browser, input_url)


__all__ = [
    "AnalysisError",
    "AnalysisResult",
    "AnalyzedEpisode",
    "DEFAULT_ALLOWED_HOSTS",
    "SeriesAnalyzer",
    "validate_download_url",
]
