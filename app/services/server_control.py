from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional


class ServerAlreadyRunningError(RuntimeError):
    pass


def server_pid_path(data_dir: Path) -> Path:
    return data_dir / "library.pid"


def _read_pid_data(path: Path) -> Optional[Dict[str, object]]:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    state = result.stdout.strip().upper()
    return bool(state) and not state.startswith("Z")


def _process_command(pid: int) -> str:
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def _is_library_process(pid: int) -> bool:
    command = _process_command(pid)
    if not command:
        return True
    lowered = command.lower()
    return "local-anime-library" in lowered or "local_anime_library" in lowered


def register_server(data_dir: Path, host: str, port: int) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    pid_path = server_pid_path(data_dir)
    existing = _read_pid_data(pid_path)
    if existing:
        try:
            existing_pid = int(existing.get("pid") or 0)
        except (TypeError, ValueError):
            existing_pid = 0
        if process_exists(existing_pid) and _is_library_process(existing_pid):
            raise ServerAlreadyRunningError(
                f"本地动漫库已经运行，PID {existing_pid}"
            )
        pid_path.unlink(missing_ok=True)

    payload = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    fd, temporary = tempfile.mkstemp(
        prefix="library.pid.",
        suffix=".tmp",
        dir=str(data_dir),
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, pid_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return pid_path


def unregister_server(pid_path: Path) -> None:
    data = _read_pid_data(pid_path)
    if not data:
        return
    try:
        registered_pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        registered_pid = 0
    if registered_pid == os.getpid():
        pid_path.unlink(missing_ok=True)


def stop_server(data_dir: Path, timeout_seconds: float = 10.0) -> str:
    pid_path = server_pid_path(data_dir)
    data = _read_pid_data(pid_path)
    if not data:
        raise RuntimeError("没有发现正在运行的本地动漫库")
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    if pid <= 0 or not process_exists(pid):
        pid_path.unlink(missing_ok=True)
        return "本地动漫库未运行，已清理过期 PID 文件"
    if not _is_library_process(pid):
        raise RuntimeError(
            f"PID {pid} 不属于本地动漫库，已拒绝关闭。"
            f"请检查 {pid_path}"
        )
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        raise RuntimeError(f"关闭本地动漫库失败: {exc}") from exc

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not process_exists(pid):
            pid_path.unlink(missing_ok=True)
            return f"本地动漫库已关闭（PID {pid}）"
        time.sleep(0.1)
    raise RuntimeError(
        f"已向 PID {pid} 发送关闭信号，但进程尚未退出；"
        "请检查终端窗口或稍后重试"
    )
