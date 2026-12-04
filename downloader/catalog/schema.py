from __future__ import annotations


SCHEMA_VERSION = 6

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS anime_series (
    id                         INTEGER PRIMARY KEY AUTOINCREMENT,
    source_site                TEXT NOT NULL,
    source_series_id           INTEGER NOT NULL,
    download_mode              TEXT NOT NULL DEFAULT 'playlist'
        CHECK (download_mode IN ('playlist', 'single')),
    title                      TEXT NOT NULL,
    description                TEXT NOT NULL DEFAULT '',
    storage_dir                TEXT NOT NULL DEFAULT '',
    thumbnail_path             TEXT NOT NULL DEFAULT '',
    thumbnail_episode_id       TEXT,
    thumbnail_timestamp_seconds REAL,
    thumbnail_revision         INTEGER NOT NULL DEFAULT 0,
    episode_count              INTEGER NOT NULL DEFAULT 0,
    sort_order                 INTEGER NOT NULL DEFAULT 0,
    access_level               INTEGER NOT NULL DEFAULT 0
        CHECK (access_level IN (0, 1, 2)),
    active                     INTEGER NOT NULL DEFAULT 1
        CHECK (active IN (0, 1)),
    created_at                 TEXT NOT NULL,
    updated_at                 TEXT NOT NULL,
    UNIQUE (source_site, source_series_id, download_mode)
);

CREATE INDEX IF NOT EXISTS idx_anime_series_active
ON anime_series(active, sort_order, title);

CREATE INDEX IF NOT EXISTS idx_anime_series_source
ON anime_series(source_site, source_series_id);

CREATE TABLE IF NOT EXISTS anime_episode (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    series_id            INTEGER NOT NULL,
    source_video_id      INTEGER NOT NULL,
    episode_number       INTEGER NOT NULL,
    sort_order           INTEGER NOT NULL,
    title                TEXT NOT NULL,
    page_url             TEXT NOT NULL,
    media_url            TEXT NOT NULL DEFAULT '',
    file_path            TEXT NOT NULL DEFAULT '',
    file_size_bytes      INTEGER NOT NULL DEFAULT 0,
    download_status      TEXT NOT NULL DEFAULT 'pending'
        CHECK (download_status IN (
            'pending', 'downloading', 'success', 'failed'
        )),
    download_engine      TEXT NOT NULL DEFAULT '',
    attempts             INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT NOT NULL DEFAULT '',
    active               INTEGER NOT NULL DEFAULT 1
        CHECK (active IN (0, 1)),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    UNIQUE (series_id, source_video_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_anime_episode_active_order
ON anime_episode(series_id, sort_order)
WHERE active = 1;

CREATE INDEX IF NOT EXISTS idx_anime_episode_download
ON anime_episode(series_id, download_status, sort_order);

CREATE INDEX IF NOT EXISTS idx_anime_episode_source
ON anime_episode(source_video_id);

CREATE TABLE IF NOT EXISTS anime_tag (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tag_name    TEXT NOT NULL COLLATE NOCASE UNIQUE
        CHECK (length(trim(tag_name)) > 0),
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS anime_series_tag (
    series_id  INTEGER NOT NULL,
    tag_id     INTEGER NOT NULL,
    PRIMARY KEY (series_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_anime_series_tag_tag
ON anime_series_tag(tag_id, series_id);

CREATE TABLE IF NOT EXISTS anime_download (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    source_url            TEXT NOT NULL,
    source_site           TEXT NOT NULL,
    source_series_id      INTEGER NOT NULL,
    series_database_id    INTEGER,
    download_mode         TEXT NOT NULL DEFAULT 'playlist'
        CHECK (download_mode IN ('playlist', 'single')),
    title                 TEXT NOT NULL,
    output_dir            TEXT NOT NULL DEFAULT '',
    analysis_json         TEXT NOT NULL DEFAULT '[]',
    episode_count         INTEGER NOT NULL DEFAULT 0,
    completed_count       INTEGER NOT NULL DEFAULT 0,
    failed_count          INTEGER NOT NULL DEFAULT 0,
    current_episode_index INTEGER NOT NULL DEFAULT 0,
    current_episode_title TEXT NOT NULL DEFAULT '',
    progress_percent      REAL NOT NULL DEFAULT 0,
    status                TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN (
            'queued', 'running', 'cancel_requested',
            'success', 'partial', 'failed', 'cancelled'
        )),
    log_file              TEXT NOT NULL DEFAULT '',
    error_message         TEXT NOT NULL DEFAULT '',
    created_at            TEXT NOT NULL,
    started_at            TEXT NOT NULL DEFAULT '',
    finished_at           TEXT NOT NULL DEFAULT '',
    updated_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anime_download_history
ON anime_download(status, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_anime_download_source
ON anime_download(source_url, created_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS uq_anime_download_active_source
ON anime_download(source_url)
WHERE status IN ('queued', 'running', 'cancel_requested');

CREATE TABLE IF NOT EXISTS anime_download_episode (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    download_id            INTEGER NOT NULL,
    series_database_id     INTEGER,
    anime_episode_id       INTEGER,
    source_video_id        INTEGER NOT NULL,
    episode_index          INTEGER NOT NULL,
    title                  TEXT NOT NULL,
    page_url               TEXT NOT NULL,
    media_url              TEXT NOT NULL DEFAULT '',
    file_path              TEXT NOT NULL DEFAULT '',
    file_size_bytes        INTEGER NOT NULL DEFAULT 0,
    downloaded_bytes       INTEGER NOT NULL DEFAULT 0,
    progress_percent       REAL NOT NULL DEFAULT 0,
    speed_bytes_per_second REAL NOT NULL DEFAULT 0,
    eta_seconds            REAL,
    status                 TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN (
            'pending', 'queued', 'running',
            'success', 'failed', 'skipped', 'cancelled'
        )),
    download_engine        TEXT NOT NULL DEFAULT '',
    attempts               INTEGER NOT NULL DEFAULT 0,
    last_error             TEXT NOT NULL DEFAULT '',
    started_at             TEXT NOT NULL DEFAULT '',
    finished_at            TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    UNIQUE (download_id, episode_index)
);

CREATE INDEX IF NOT EXISTS idx_anime_download_episode_task
ON anime_download_episode(download_id, status, episode_index);

CREATE INDEX IF NOT EXISTS idx_anime_download_episode_status
ON anime_download_episode(status, updated_at);

CREATE TABLE IF NOT EXISTS anime_migration (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id               TEXT NOT NULL,
    anime_series_id        INTEGER NOT NULL,
    source_site            TEXT NOT NULL,
    source_series_id       INTEGER NOT NULL,
    title                  TEXT NOT NULL,
    source_dir             TEXT NOT NULL,
    destination_root       TEXT NOT NULL,
    destination_dir        TEXT NOT NULL,
    manifest_json          TEXT NOT NULL DEFAULT '[]',
    status                 TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN (
            'queued', 'running', 'success', 'partial',
            'failed', 'cancelled', 'cleanup_pending'
        )),
    phase                  TEXT NOT NULL DEFAULT '',
    episode_count          INTEGER NOT NULL DEFAULT 0,
    moved_episode_count    INTEGER NOT NULL DEFAULT 0,
    failed_episode_count   INTEGER NOT NULL DEFAULT 0,
    total_bytes            INTEGER NOT NULL DEFAULT 0,
    moved_bytes            INTEGER NOT NULL DEFAULT 0,
    current_episode_index  INTEGER NOT NULL DEFAULT 0,
    current_episode_title  TEXT NOT NULL DEFAULT '',
    verify_sha256          INTEGER NOT NULL DEFAULT 1
        CHECK (verify_sha256 IN (0, 1)),
    local_files_deleted    INTEGER NOT NULL DEFAULT 0
        CHECK (local_files_deleted IN (0, 1)),
    error_message          TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL,
    started_at             TEXT NOT NULL DEFAULT '',
    finished_at            TEXT NOT NULL DEFAULT '',
    updated_at             TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anime_migration_history
ON anime_migration(status, created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_anime_migration_batch
ON anime_migration(batch_id, id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_anime_migration_active_series
ON anime_migration(anime_series_id)
WHERE status IN ('queued', 'running', 'cleanup_pending');
"""
