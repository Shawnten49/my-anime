from __future__ import annotations

import ipaddress
import socket
from typing import Optional


def is_loopback_host(value: str) -> bool:
    host = (value or "").strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _supports_socks5(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(b"\x05\x01\x00")
            return connection.recv(2) == b"\x05\x00"
    except OSError:
        return False


def local_proxy_url(address: Optional[str], port: Optional[int]) -> Optional[str]:
    if not address or not port or not is_loopback_host(address):
        return None
    host = "127.0.0.1" if address.strip("[]") == "::1" else address.strip("[]")
    scheme = "socks5h" if _supports_socks5(host, int(port)) else "http"
    return f"{scheme}://{host}:{port}"


def chrome_proxy_argument(proxy: Optional[str]) -> Optional[str]:
    if not proxy:
        return None
    if proxy.startswith("socks5h://"):
        return "socks5://" + proxy[len("socks5h://") :]
    return proxy
