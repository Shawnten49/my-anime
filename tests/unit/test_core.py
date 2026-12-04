from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from downloader.core import (
    absolute_output_base,
    detect_blocked_page,
    derive_series_name,
    extract_episode_label,
    extract_episode_number,
    is_media_candidate,
    is_matching_label,
    normalize_episode_name,
    normalize_page_url,
    normalize_tag_names,
    playlist_episode_label,
    rank_candidates,
    sanitize_filename,
    single_page_title,
)
from downloader.cli import DEFAULT_DOWNLOAD_ROOT, build_parser
from downloader.models import MediaCandidate
from downloader.proxy_detection import (
    chrome_proxy_argument,
    is_loopback_host,
    local_proxy_url,
)
from downloader.state import StateStore


class CoreTests(unittest.TestCase):
    def test_normalize_page_url_keeps_query_and_drops_fragment(self):
        self.assertEqual(
            normalize_page_url("HTTPS://Example.com:443/episode/1/?id=2#player"),
            "https://example.com:443/episode/1?id=2",
        )

    def test_sanitize_filename_removes_path_characters(self):
        self.assertEqual(sanitize_filename('第 1 话: A/B?.'), "第 1 话 A B")
        self.assertEqual(normalize_episode_name("02"), "02")
        self.assertEqual(normalize_episode_name("02话"), "02话")
        self.assertEqual(normalize_episode_name("02.mp4"), "02")

    def test_matching_adjacent_labels(self):
        self.assertTrue(is_matching_label("下一话 »", "next"))
        self.assertTrue(is_matching_label("Previous Episode", "prev"))
        self.assertFalse(is_matching_label("下一话", "next", disabled=True))
        self.assertFalse(is_matching_label("下一话不存在", "next"))

    def test_media_recognition_rejects_segments_and_accepts_manifest(self):
        self.assertTrue(is_media_candidate("https://cdn.example/v/master.m3u8", "application/vnd.apple.mpegurl"))
        self.assertTrue(is_media_candidate("https://cdn.example/v/1.mp4", "video/mp4", "media"))
        self.assertFalse(is_media_candidate("https://cdn.example/v/chunk-1.m4s", "video/iso.segment", "media"))
        self.assertFalse(is_media_candidate("blob:https://example/123", "video/mp4"))

    def test_rank_prefers_direct_video_and_deduplicates(self):
        candidates = [
            MediaCandidate("https://cdn.example/audio.mp3", "audio/mpeg"),
            MediaCandidate("https://cdn.example/master.m3u8", "application/vnd.apple.mpegurl"),
            MediaCandidate("https://cdn.example/master.m3u8", "application/vnd.apple.mpegurl"),
            MediaCandidate("https://cdn.example/video.mp4", "video/mp4"),
        ]
        ranked = rank_candidates(candidates)
        self.assertEqual(len(ranked), 2)
        self.assertTrue(ranked[0].url.endswith(".mp4"))

    def test_rank_prefers_1080p_mp4_over_240p_hls(self):
        ranked = rank_candidates(
            [
                MediaCandidate(
                    "https://cdn.example/video_240p.m3u8",
                    "application/vnd.apple.mpegurl",
                ),
                MediaCandidate("https://cdn.example/video_1080p.mp4", "video/mp4"),
            ]
        )
        self.assertTrue(ranked[0].url.endswith("1080p.mp4"))

    def test_output_path_has_series_directory_and_episode_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = absolute_output_base(Path(directory), "测试动画", "07话")
            self.assertEqual(path.parent.name, "测试动画")
            self.assertEqual(path.name, "07话")

    def test_playlist_episode_label_uses_sequence_and_list_title(self):
        self.assertEqual(
            playlist_episode_label(1, "夜勤病棟 Karte.1"),
            "01-夜勤病棟 Karte.1",
        )

    def test_single_page_title_removes_brackets_and_keeps_middle_when_empty(self):
        self.assertEqual(
            single_page_title(
                "[夜桜字幕组][181214][Studio Fow]Kunoichi 3 Dark Butterfly[中文字幕]"
            ),
            "Kunoichi 3 Dark Butterfly",
        )
        self.assertEqual(single_page_title("[中文字幕]"), "中文字幕")
        self.assertEqual(single_page_title("[A][B][C]"), "B")
        self.assertEqual(single_page_title("[A][B][C][D]"), "B")
        self.assertEqual(single_page_title("[ ][中文字幕][ ]"), "中文字幕")

    def test_tag_normalization_removes_page_counts_and_deduplicates(self):
        self.assertEqual(
            normalize_tag_names(
                ["BDSM (6)", " bdsm ", "中文字幕 (5)", "", "add", "remove", "# 雷火劍"]
            ),
            ["BDSM", "中文字幕", "雷火劍"],
        )
        self.assertEqual(
            playlist_episode_label(2, "夜勤病棟 Karte.2"),
            "02-夜勤病棟 Karte.2",
        )

    def test_series_and_episode_names_are_extracted_from_page_title(self):
        title = "测试动画 - 第01话 - 示例站点"
        self.assertEqual(derive_series_name(title, "示例站点"), "测试动画")
        self.assertEqual(extract_episode_label(title, 1), "01话")
        self.assertEqual(extract_episode_label("作品 第十二集", 2), "12集")
        self.assertEqual(extract_episode_label("作品 Episode 8", 3), "08话")
        self.assertEqual(extract_episode_label("作品 ＃4[TYPE.90]", 4), "04话")
        self.assertEqual(extract_episode_number("作品 ＃4[TYPE.90]"), 4)
        self.assertEqual(extract_episode_number("播放列表标题 3", allow_trailing_number=True), 3)
        self.assertEqual(extract_episode_label("没有集数", 4), "04话")

    def test_default_download_root(self):
        args = build_parser().parse_args(["https://example.com/1"])
        self.assertEqual(args.output_dir, DEFAULT_DOWNLOAD_ROOT)
        self.assertEqual(str(args.output_dir), "/Users/shawn/codexwork/comic2/download")

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            store = StateStore(state_path)
            record = store.get("https://example.com/1")
            record.status = "success"
            record.output_file = "/tmp/1.mp4"
            store.put(record)

            reloaded = StateStore(state_path).get("https://example.com/1")
            self.assertEqual(reloaded.status, "success")
            self.assertEqual(reloaded.output_file, "/tmp/1.mp4")

    def test_local_proxy_detection_and_chrome_proxy_format(self):
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertFalse(is_loopback_host("example.com"))
        with patch("downloader.proxy_detection._supports_socks5", return_value=True):
            self.assertEqual(local_proxy_url("127.0.0.1", 1086), "socks5h://127.0.0.1:1086")
        with patch("downloader.proxy_detection._supports_socks5", return_value=False):
            self.assertEqual(local_proxy_url("127.0.0.1", 7890), "http://127.0.0.1:7890")
        self.assertEqual(
            chrome_proxy_argument("socks5h://127.0.0.1:1086"),
            "socks5://127.0.0.1:1086",
        )

    def test_blocked_page_detection(self):
        self.assertEqual(
            detect_blocked_page("Attention Required! | Cloudflare"),
            "Cloudflare 访问挑战",
        )
        self.assertEqual(
            detect_blocked_page("Access denied", "Sorry, you have been blocked"),
            "sorry, you have been blocked",
        )
        self.assertEqual(detect_blocked_page("正常视频页面", "可以正常播放"), "")


if __name__ == "__main__":
    unittest.main()
