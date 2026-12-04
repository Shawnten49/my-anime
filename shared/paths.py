from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_ROOT = PROJECT_ROOT / "data"
DEFAULT_MEDIA_ROOT = PROJECT_ROOT / "download"
DEFAULT_CATALOG_PATH = DEFAULT_DATA_ROOT / "catalog" / "downloads.sqlite3"
DEFAULT_SITE_DATA_DIR = DEFAULT_DATA_ROOT / "site"
DEFAULT_LOG_DIR = DEFAULT_DATA_ROOT / "logs"
DEFAULT_LEGACY_STATE_FILE = (
    DEFAULT_DATA_ROOT / "legacy" / "series-downloader-state.json"
)


def default_catalog_for_output(output_dir: Path) -> Path:
    """Use project data for the default library, isolated output otherwise."""
    resolved = output_dir.expanduser().resolve()
    if resolved == DEFAULT_MEDIA_ROOT.resolve():
        return DEFAULT_CATALOG_PATH
    return resolved / ".catalog" / "downloads.sqlite3"


def default_log_dir_for_output(output_dir: Path) -> Path:
    resolved = output_dir.expanduser().resolve()
    if resolved == DEFAULT_MEDIA_ROOT.resolve():
        return DEFAULT_LOG_DIR
    return resolved / "logs"


def default_legacy_state_for_output(output_dir: Path) -> Path:
    resolved = output_dir.expanduser().resolve()
    if resolved == DEFAULT_MEDIA_ROOT.resolve():
        return DEFAULT_LEGACY_STATE_FILE
    return resolved / ".series-downloader-state.json"
