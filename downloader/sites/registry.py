from __future__ import annotations

from typing import Iterable, Optional

from .base import SiteAnalysisError, SiteStrategy
from .dm84 import Dm84Strategy
from .hanime import HanimeStrategy


class SiteStrategyRegistry:
    def __init__(self, strategies: Iterable[SiteStrategy]):
        self.strategies = list(strategies)

    def resolve(self, url: str) -> SiteStrategy:
        for strategy in self.strategies:
            if strategy.matches(url):
                return strategy
        raise SiteAnalysisError("当前没有适用于该 URL 的站点策略")

    @property
    def allowed_hosts(self) -> tuple[str, ...]:
        return tuple(
            host
            for strategy in self.strategies
            for host in strategy.allowed_hosts
        )

    def find(self, url: str) -> Optional[SiteStrategy]:
        try:
            return self.resolve(url)
        except SiteAnalysisError:
            return None


def default_site_registry() -> SiteStrategyRegistry:
    return SiteStrategyRegistry([HanimeStrategy(), Dm84Strategy()])
