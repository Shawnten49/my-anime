from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from downloader.catalog import (
    IncompletePlaylistError,
    NotFirstEpisodeError,
    SeriesCatalog,
)
from downloader.models import PlaylistItem
from downloader.state import StateStore


def _item(video_id: int, title: str) -> PlaylistItem:
    return PlaylistItem(
        url=f"https://hanime1.me/watch?v={video_id}",
        label=title,
    )


class SeriesCatalogTests(unittest.TestCase):
    def test_initializes_complete_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            items = [
                _item(22194, "夜勤病棟 Karte.1"),
                _item(22193, "夜勤病棟 Karte.2"),
                _item(22192, "夜勤病棟 Karte.3"),
            ]

            plan = catalog.prepare(
                input_url=items[0].url,
                playlist_items=items,
                series_name="夜勤病棟",
                output_root=root / "download",
                declared_count=3,
            )

            self.assertEqual(plan.series_id, 22194)
            self.assertEqual(
                [
                    (episode.id, episode.previous_id, episode.next_id)
                    for episode in plan.episodes
                ],
                [
                    (22194, 0, 22193),
                    (22193, 22194, 22192),
                    (22192, 22193, 0),
                ],
            )
            self.assertEqual(plan.sync_report.added, 3)
            self.assertEqual(
                plan.episodes[0].output_base(),
                (root / "download" / "夜勤病棟" / "01-夜勤病棟 Karte.1").resolve(),
            )

            connection = sqlite3.connect(root / "catalog.sqlite3")
            try:
                rows = connection.execute(
                    """
                    SELECT e.source_video_id, s.source_series_id,
                           e.episode_number, e.sort_order, e.download_status
                    FROM anime_episode AS e
                    JOIN anime_series AS s ON s.id = e.series_id
                    ORDER BY e.sort_order
                    """
                ).fetchall()
            finally:
                connection.close()
            self.assertEqual(
                rows,
                [
                    (22194, 22194, 1, 1, "pending"),
                    (22193, 22194, 2, 2, "pending"),
                    (22192, 22194, 3, 3, "pending"),
                ],
            )

    def test_rejects_middle_episode_and_incomplete_playlist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            items = [
                _item(1001, "第一集"),
                _item(1002, "第二集"),
                _item(1003, "第三集"),
            ]
            catalog.prepare(items[0].url, items, "测试动画", root / "download")

            with self.assertRaises(NotFirstEpisodeError) as raised:
                catalog.inspect_start(items[1].url)
            self.assertEqual(raised.exception.first_url, items[0].url)

            with self.assertRaises(NotFirstEpisodeError):
                catalog.prepare(
                    items[1].url,
                    items,
                    "测试动画",
                    root / "download",
                )
            with self.assertRaises(IncompletePlaylistError):
                catalog.prepare(
                    items[0].url,
                    items[:2],
                    "测试动画",
                    root / "download",
                    declared_count=3,
                )

    def test_reconciles_add_remove_and_preserves_completed_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            initial = [
                _item(1001, "第一集"),
                _item(1002, "第二集"),
                _item(1003, "第三集"),
            ]
            plan = catalog.prepare(
                initial[0].url,
                initial,
                "测试动画",
                root / "download",
            )
            first_path = Path(str(plan.episodes[0].output_base()) + ".mp4")
            first_path.parent.mkdir(parents=True, exist_ok=True)
            first_path.write_bytes(b"completed")
            catalog.record(
                1001,
                "success",
                attempts=1,
                output_file=first_path,
            )

            updated = [initial[0], initial[2], _item(1004, "第四集")]
            plan = catalog.prepare(
                updated[0].url,
                updated,
                "测试动画",
                root / "download",
            )
            self.assertEqual([episode.id for episode in plan.episodes], [1001, 1003, 1004])
            self.assertEqual(plan.sync_report.added, 1)
            self.assertEqual(plan.sync_report.deactivated, 1)
            self.assertTrue(first_path.is_file())
            self.assertEqual(plan.episodes[0].status, "success")
            self.assertEqual(plan.episodes[0].file_size_bytes, len(b"completed"))
            removed = catalog.get(1002)
            self.assertIsNotNone(removed)
            self.assertFalse(removed.active)

    def test_imports_legacy_json_success_record(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy_path = root / ".series-downloader-state.json"
            url = "https://hanime1.me/watch?v=1001"
            series_dir = root / "download" / "测试动画"
            series_dir.mkdir(parents=True)
            video = series_dir / "01-第一集.mp4"
            video.write_bytes(b"legacy-video")
            state = StateStore(legacy_path)
            record = state.get(url)
            record.status = "success"
            record.output_file = str(video)
            state.put(record)

            catalog = SeriesCatalog(root / "catalog.sqlite3", legacy_state_file=legacy_path)
            plan = catalog.prepare(
                url,
                [_item(1001, "第一集")],
                "测试动画",
                root / "download",
            )
            self.assertEqual(plan.sync_report.legacy_imported, 1)
            self.assertEqual(plan.episodes[0].status, "success")
            self.assertEqual(plan.episodes[0].output_file, str(video.resolve()))

    def test_force_resets_success_to_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            items = [_item(1001, "第一集")]
            plan = catalog.prepare(items[0].url, items, "测试动画", root / "download")
            video = Path(str(plan.episodes[0].output_base()) + ".mp4")
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(b"video")
            catalog.record(1001, "success", output_file=video)

            forced = catalog.prepare(
                items[0].url,
                items,
                "测试动画",
                root / "download",
                force=True,
            )
            self.assertEqual(forced.episodes[0].status, "pending")
            self.assertEqual(forced.episodes[0].file_size_bytes, 0)

    def test_missing_success_file_and_interrupted_download_are_recovered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            items = [_item(1001, "第一集")]
            plan = catalog.prepare(items[0].url, items, "测试动画", root / "download")
            video = Path(str(plan.episodes[0].output_base()) + ".mp4")
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(b"video")
            catalog.record(1001, "success", output_file=video)
            video.unlink()

            recovered = catalog.prepare(
                items[0].url,
                items,
                "测试动画",
                root / "download",
            )
            self.assertEqual(recovered.episodes[0].status, "pending")

            catalog.record(1001, "downloading", attempts=1)
            interrupted = catalog.prepare(
                items[0].url,
                items,
                "测试动画",
                root / "download",
            )
            self.assertEqual(interrupted.episodes[0].status, "pending")
            self.assertIn("中断", interrupted.episodes[0].last_error)

    def test_migrates_legacy_table_to_separate_series_and_episode_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """
                    CREATE TABLE download_episode (
                        id INTEGER PRIMARY KEY,
                        series_id INTEGER NOT NULL,
                        previous_id INTEGER NOT NULL,
                        next_id INTEGER NOT NULL,
                        download_dir TEXT NOT NULL,
                        title TEXT NOT NULL,
                        file_size_bytes INTEGER NOT NULL,
                        episode_index INTEGER NOT NULL,
                        url TEXT NOT NULL UNIQUE,
                        status TEXT NOT NULL,
                        output_file TEXT NOT NULL,
                        media_url TEXT NOT NULL,
                        engine TEXT NOT NULL,
                        attempts INTEGER NOT NULL,
                        last_error TEXT NOT NULL,
                        active INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    """
                    INSERT INTO download_episode VALUES (
                        37763, 13268, 13268, 0, '/tmp/first',
                        'duplicate', 10, 2,
                        'https://hanime1.me/watch?v=37763', 'success',
                        '/tmp/first/02.mp4', '', 'legacy', 0, '', 1,
                        'now', 'now'
                    )
                    """
                )
                connection.commit()
            finally:
                connection.close()

            catalog = SeriesCatalog(path)
            migrated = catalog.get(37763, series_id=13268)
            self.assertIsNotNone(migrated)
            self.assertIsNotNone(migrated.catalog_key)
            self.assertEqual(migrated.episode_index, 2)

            connection = sqlite3.connect(path)
            try:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                self.assertNotIn("download_episode", tables)
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM anime_series"
                    ).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM anime_episode"
                    ).fetchone()[0],
                    1,
                )
            finally:
                connection.close()

    def test_single_page_record_is_independent_and_reuses_completed_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            playlist = [_item(1001, "清单一")]
            catalog.prepare(
                playlist[0].url,
                playlist,
                "清单动漫",
                root / "download",
            )

            single = catalog.prepare_single(
                "https://hanime1.me/watch?v=1001",
                "单页标题",
                root / "download",
            )
            self.assertEqual(single.episodes[0].download_mode, "single")
            self.assertEqual(single.episodes[0].series_id, 1001)
            self.assertEqual(single.episodes[0].previous_id, 0)
            self.assertEqual(single.episodes[0].next_id, 0)
            self.assertEqual(
                single.download_dir,
                (root / "download" / "单页视频" / "1001-单页标题").resolve(),
            )
            self.assertEqual(
                single.episodes[0].output_base().name,
                "1001-单页标题",
            )

            video = Path(str(single.episodes[0].output_base()) + ".mp4")
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(b"single-video")
            catalog.record(
                1001,
                "success",
                1001,
                "single",
                output_file=video,
            )
            reused = catalog.prepare_single(
                "https://hanime1.me/watch?v=1001",
                "单页标题",
                root / "download",
            )
            self.assertEqual(reused.episodes[0].status, "success")
            self.assertEqual(reused.episodes[0].file_size_bytes, len(b"single-video"))
            self.assertEqual(len(catalog.active_episodes(1001, "playlist")), 1)
            self.assertEqual(len(catalog.active_episodes(1001, "single")), 1)

    def test_tags_are_unique_and_unused_tags_can_be_cleaned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = SeriesCatalog(root / "catalog.sqlite3")
            catalog.prepare(
                _item(1001, "第一集").url,
                [_item(1001, "第一集")],
                "测试一",
                root / "download",
            )
            catalog.prepare(
                _item(1002, "第一集").url,
                [_item(1002, "第一集")],
                "测试二",
                root / "download",
            )
            catalog.replace_series_tags("1001", ["Action", "action", "BDSM (6)"])
            self.assertEqual(catalog.get_series_tags("1001"), ["Action", "BDSM"])
            catalog.replace_series_tags("1002", ["Temporary"])
            catalog.replace_series_tags("1002", ["Action"])
            self.assertEqual(catalog.cleanup_unused_tags(), 1)
            self.assertEqual(catalog.get_series_tags("1002"), ["Action"])

    def test_new_tables_do_not_define_foreign_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            SeriesCatalog(path)
            connection = sqlite3.connect(path)
            try:
                for table in (
                    "anime_series",
                    "anime_episode",
                    "anime_tag",
                    "anime_series_tag",
                    "anime_download",
                    "anime_download_episode",
                ):
                    self.assertEqual(
                        connection.execute(
                            f"PRAGMA foreign_key_list({table})"
                        ).fetchall(),
                        [],
                    )
                self.assertEqual(
                    catalog_report := SeriesCatalog(path).integrity_report(),
                    {
                        "episodes_without_series": [],
                        "series_tags_without_series": [],
                        "series_tags_without_tag": [],
                    },
                )
                self.assertTrue(catalog_report)
            finally:
                connection.close()

    def test_application_delete_cleans_episodes_and_tag_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "catalog.sqlite3"
            catalog = SeriesCatalog(path)
            items = [_item(1001, "第一集"), _item(1002, "第二集")]
            catalog.prepare(
                items[0].url,
                items,
                "测试动画",
                root / "download",
            )
            catalog.replace_series_tags("1001", ["Action"])

            self.assertTrue(catalog.delete_series("1001"))

            connection = sqlite3.connect(path)
            try:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM anime_series"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM anime_episode"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM anime_series_tag"
                    ).fetchone()[0],
                    0,
                )
            finally:
                connection.close()
            self.assertEqual(
                catalog.integrity_report(),
                {
                    "episodes_without_series": [],
                    "series_tags_without_series": [],
                    "series_tags_without_tag": [],
                },
            )

    def test_integrity_report_detects_orphan_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.sqlite3"
            catalog = SeriesCatalog(path)
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    """
                    INSERT INTO anime_episode (
                        series_id, source_video_id, episode_number, sort_order,
                        title, page_url, created_at, updated_at
                    ) VALUES (999, 1, 1, 1, '孤立集数',
                              'https://example.com/watch?v=1', 'now', 'now')
                    """
                )
                connection.commit()
            finally:
                connection.close()
            report = catalog.integrity_report()
            self.assertEqual(len(report["episodes_without_series"]), 1)


if __name__ == "__main__":
    unittest.main()
