from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from downloader.catalog import SeriesCatalog, video_id_from_url
from downloader.models import PageSnapshot, PlaylistItem
from downloader.sites import default_site_registry
from downloader.sites.dm84 import Dm84Strategy


class _FakePage:
    url = "https://dm84.tv/p/6271-1-1.html"

    def evaluate(self, script):
        return {
            "title": "转生贵族凭鉴定技能扭转人生 第三季",
            "tags": ["奇幻", "冒险"],
            "items": [
                {"url": "/p/6271-1-3.html", "label": "3"},
                {"url": "/p/6271-1-1.html", "label": "1"},
                {"url": "/p/6271-1-2.html", "label": "2"},
            ],
        }


class SiteStrategyTests(unittest.TestCase):
    def test_registry_selects_dm84_and_parses_identity(self):
        strategy = default_site_registry().resolve(
            "https://dm84.tv/p/6271-1-1.html"
        )
        self.assertIsInstance(strategy, Dm84Strategy)
        self.assertEqual(
            strategy.source_series_id("https://dm84.tv/p/6271-1-10.html"),
            6271,
        )
        self.assertEqual(
            strategy.episode_id("https://dm84.tv/p/6271-1-10.html"),
            10,
        )
        self.assertIsNone(
            strategy.media_referer("https://dm84.tv/p/6271-1-10.html")
        )
        self.assertEqual(
            video_id_from_url("https://dm84.tv/p/6271-1-10.html"),
            10,
        )

    def test_dm84_playlist_is_sorted_and_labelled(self):
        strategy = Dm84Strategy()
        browser = SimpleNamespace(page=_FakePage())
        playlist = strategy.extract_playlist(
            browser,
            PageSnapshot(
                page_url="https://dm84.tv/p/6271-1-1.html",
                title="",
            ),
        )
        self.assertEqual(playlist.title, "转生贵族凭鉴定技能扭转人生 第三季")
        self.assertEqual(len(playlist.items), 3)
        self.assertEqual(
            [strategy.episode_id(item.url) for item in playlist.items],
            [1, 2, 3],
        )
        self.assertEqual(
            playlist.items[0].label,
            "转生贵族凭鉴定技能扭转人生 第三季 第1集",
        )

    def test_catalog_supports_external_series_id_separate_from_episode_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            items = [
                PlaylistItem(
                    "https://dm84.tv/p/6271-1-1.html",
                    "dm84 第1集",
                ),
                PlaylistItem(
                    "https://dm84.tv/p/6271-1-2.html",
                    "dm84 第2集",
                ),
            ]
            plan = catalog.prepare(
                items[0].url,
                items,
                "dm84 测试",
                root / "download",
                source_series_id=6271,
            )
            self.assertEqual(plan.series_id, 6271)
            self.assertEqual([episode.id for episode in plan.episodes], [1, 2])
            self.assertEqual(
                [episode.series_id for episode in plan.episodes],
                [6271, 6271],
            )


if __name__ == "__main__":
    unittest.main()
