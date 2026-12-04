from __future__ import annotations

import os
import platform
import shutil
import tempfile
import time
from asyncio import CancelledError
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Response,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from .core import (
    detect_blocked_page,
    extract_episode_number,
    is_media_candidate,
    is_matching_label,
    media_score,
    normalize_page_url,
    normalize_tag_names,
    rank_candidates,
)
from .models import AdjacentLink, MediaCandidate, PageSnapshot, PlaylistItem
from .proxy_detection import (
    chrome_proxy_argument,
    is_loopback_host,
    local_proxy_url,
)


class ChromeNotFoundError(RuntimeError):
    pass


class MediaNotFoundError(RuntimeError):
    pass


def find_chrome_executable(explicit: Optional[str] = None) -> str:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("CHROME_PATH"):
        candidates.append(os.environ["CHROME_PATH"])

    system = platform.system()
    if system == "Darwin":
        candidates.extend(
            [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
            ]
        )
    elif system == "Windows":
        for root in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")):
            if root:
                candidates.append(str(Path(root) / "Google/Chrome/Application/chrome.exe"))
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(str(Path(local_app_data) / "Google/Chrome/Application/chrome.exe"))
    else:
        for command in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            found = shutil.which(command)
            if found:
                candidates.append(found)

    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    raise ChromeNotFoundError(
        "未找到可执行的真实 Chrome。请安装 Google Chrome，或通过 --chrome-executable 指定路径。"
    )


class ChromeSeriesBrowser:
    def __init__(
        self,
        profile_dir: Path,
        chrome_executable: Optional[str] = None,
        headless: bool = False,
        navigation_timeout_ms: int = 45_000,
        ignore_https_errors: bool = False,
        proxy: Optional[str] = None,
        cdp_url: Optional[str] = None,
    ):
        self.profile_dir = profile_dir.expanduser().resolve()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.chrome_executable = find_chrome_executable(chrome_executable)
        self.navigation_timeout_ms = navigation_timeout_ms
        self.playwright = sync_playwright().start()
        self.connected_over_cdp = bool(cdp_url)
        self.browser = None
        if cdp_url:
            try:
                self.browser = self.playwright.chromium.connect_over_cdp(cdp_url)
            except PlaywrightError as exc:
                self.playwright.stop()
                raise RuntimeError(
                    f"无法连接现有 Chrome（{cdp_url}）。请确认 Chrome 已使用 "
                    "--remote-debugging-port=9222 启动。"
                ) from exc
            if not self.browser.contexts:
                self.browser.close()
                self.playwright.stop()
                raise RuntimeError("现有 Chrome 没有可用浏览器上下文")
            self.context: BrowserContext = self.browser.contexts[0]
            self.page: Page = self.context.new_page()
        else:
            launch_args = [
                "--no-first-run",
                "--no-default-browser-check",
                "--autoplay-policy=no-user-gesture-required",
            ]
            if proxy:
                launch_args.append(f"--proxy-server={chrome_proxy_argument(proxy)}")
            self.context = self.playwright.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                executable_path=self.chrome_executable,
                headless=headless,
                accept_downloads=True,
                ignore_https_errors=ignore_https_errors,
                args=launch_args,
            )
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.context.set_default_timeout(15_000)
        self._candidates: Dict[str, MediaCandidate] = {}
        self._proxy_hint = ""
        self._inspected_server_addresses = set()
        self._playlist_cache = None
        self._attach_network_listener(self.page)

    def _attach_network_listener(self, page: Page) -> None:
        page.on("response", self._on_response)

    def _on_response(self, response: Response) -> None:
        try:
            url = response.url
            self._capture_proxy_hint(response, url)
            headers = response.headers
            mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            resource_type = response.request.resource_type
            if not is_media_candidate(url, mime, resource_type):
                return
            candidate = MediaCandidate(
                url=url,
                mime=mime,
                source="network",
                score=media_score(url, mime, "network"),
            )
            if candidate.score > -1000:
                self._candidates[url] = candidate
        except (Exception, CancelledError):
            return

    def _capture_proxy_hint(self, response: Response, url: str) -> None:
        target_host = urlsplit(url).hostname or ""
        if not target_host or is_loopback_host(target_host):
            return
        try:
            address = response.server_addr()
        except (Exception, CancelledError):
            return
        if not address:
            return
        ip_address = str(address.get("ipAddress") or "")
        port = address.get("port")
        key = (ip_address, port)
        if not ip_address or key in self._inspected_server_addresses:
            return
        self._inspected_server_addresses.add(key)
        detected = local_proxy_url(ip_address, int(port) if port else None)
        if detected:
            self._proxy_hint = detected

    def detected_proxy(self) -> str:
        return self._proxy_hint

    def _set_page(self, page: Page) -> None:
        if page is self.page:
            return
        self.page = page
        self._playlist_cache = None
        self._attach_network_listener(page)

    def goto(self, url: str) -> None:
        self._playlist_cache = None
        self.page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=self.navigation_timeout_ms,
        )

    def reload(self) -> None:
        self._playlist_cache = None
        self.page.reload(
            wait_until="domcontentloaded",
            timeout=self.navigation_timeout_ms,
        )

    def _collect_dom_candidates(self) -> None:
        script = """
        () => {
          const output = [];
          const add = (raw) => {
            if (!raw) return;
            try {
              const absolute = new URL(raw, document.baseURI).href;
              if (absolute.startsWith("http://") || absolute.startsWith("https://")) {
                output.push(absolute);
              }
            } catch (_) {}
          };
          for (const video of document.querySelectorAll("video")) {
            add(video.currentSrc);
            add(video.getAttribute("src"));
            for (const source of video.querySelectorAll("source")) add(source.src || source.getAttribute("src"));
          }
          for (const source of document.querySelectorAll("video source, audio source")) {
            add(source.src || source.getAttribute("src"));
          }
          return output;
        }
        """
        frames = [self.page.main_frame] + [
            frame for frame in self.page.frames if frame != self.page.main_frame
        ]
        for frame in frames:
            try:
                urls = frame.evaluate(script)
            except PlaywrightError:
                continue
            for url in urls:
                candidate = MediaCandidate(
                    url=url,
                    source="dom",
                    score=media_score(url, "", "dom"),
                )
                if candidate.score > -1000:
                    existing = self._candidates.get(url)
                    if existing is None or candidate.score >= existing.score:
                        self._candidates[url] = candidate
            if self._candidates:
                break

    def _start_media(self, play_selector: Optional[str]) -> None:
        if play_selector:
            try:
                locator = self.page.locator(play_selector).first
                if locator.count():
                    locator.click(timeout=3_000)
            except PlaywrightError:
                pass

        main_has_video = False
        try:
            main_has_video = bool(
                self.page.main_frame.evaluate(
                    """
                    () => {
                      const videos = document.querySelectorAll("video");
                      for (const video of videos) {
                        video.muted = true;
                        const result = video.play();
                        if (result && result.catch) result.catch(() => {});
                      }
                      return videos.length > 0;
                    }
                    """
                )
            )
        except PlaywrightError:
            pass

        if main_has_video:
            return

        for frame in self.page.frames:
            if frame == self.page.main_frame:
                continue
            try:
                frame.evaluate(
                    """
                    () => {
                      for (const video of document.querySelectorAll("video")) {
                        video.muted = true;
                        const result = video.play();
                        if (result && result.catch) result.catch(() => {});
                      }
                    }
                    """
                )
            except PlaywrightError:
                continue

        if not self._candidates:
            try:
                video = self.page.locator("video").first
                if video.count() and video.is_visible():
                    video.click(timeout=2_000, position={"x": 8, "y": 8})
            except PlaywrightError:
                pass

    def capture_media(
        self,
        wait_seconds: float,
        play_selector: Optional[str] = None,
        capture_playlist: bool = True,
    ) -> PageSnapshot:
        self._candidates.clear()
        self.page.wait_for_timeout(700)
        self._start_media(play_selector)
        self._collect_dom_candidates()

        deadline = time.monotonic() + max(0.0, wait_seconds)
        while time.monotonic() < deadline and not self._candidates:
            self.page.wait_for_timeout(500)
            self._collect_dom_candidates()

        return PageSnapshot(
            page_url=normalize_page_url(self.page.url),
            title=(self.page.title() or "").strip(),
            share_title=self._share_title(),
            tags=self.read_site_tags(),
            candidates=rank_candidates(self._candidates.values()),
            site_name=self._site_name(),
            proxy_hint=self.detected_proxy(),
            blocked_reason=self._blocked_reason(),
            **self._playlist_snapshot_fields(capture_playlist),
        )

    def wait_for_media(
        self,
        wait_seconds: float,
        play_selector: Optional[str] = None,
        capture_playlist: bool = True,
    ) -> PageSnapshot:
        self._collect_dom_candidates()
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while time.monotonic() < deadline and not self._candidates:
            self.page.wait_for_timeout(500)
            self._collect_dom_candidates()
            if not self._candidates:
                self._start_media(play_selector)
        return PageSnapshot(
            page_url=normalize_page_url(self.page.url),
            title=(self.page.title() or "").strip(),
            share_title=self._share_title(),
            tags=self.read_site_tags(),
            candidates=rank_candidates(self._candidates.values()),
            site_name=self._site_name(),
            proxy_hint=self.detected_proxy(),
            blocked_reason=self._blocked_reason(),
            **self._playlist_snapshot_fields(capture_playlist),
        )

    def _playlist_context(self):
        if self._playlist_cache is not None:
            return self._playlist_cache
        scroll_nodes = self.page.locator(".playlist-scroll-node")
        for index in range(scroll_nodes.count()):
            try:
                scroll_nodes.nth(index).evaluate(
                    """
                    (element) => {
                      element.scrollTop = 0;
                      element.dispatchEvent(new Event("scroll", {bubbles: true}));
                    }
                    """
                )
            except PlaywrightError:
                continue
        payloads = []
        previous_count = -1
        stable_rounds = 0
        for attempt in range(12):
            if attempt:
                for index in range(scroll_nodes.count()):
                    try:
                        scroll_nodes.nth(index).evaluate(
                            """
                            (element) => {
                              element.scrollTop = 0;
                              element.dispatchEvent(new Event("scroll", {bubbles: true}));
                            }
                            """
                        )
                    except PlaywrightError:
                        continue
            self.page.wait_for_timeout(350)
            payloads = self.page.locator(".video-playlist-wrapper").evaluate_all(
                """
                (wrappers) => wrappers.map((wrapper) => {
                  const items = Array.from(
                    wrapper.querySelectorAll(".playlist-video-card h4.video-title a[href]")
                  ).map((link) => ({
                    label: (link.innerText || link.textContent || "").trim(),
                    href: link.href || link.getAttribute("href") || ""
                  }));
                  const topLinks = Array.from(
                    wrapper.querySelectorAll("#playlist-top-block a, .video-playlist-top a")
                  ).map((link) => (link.innerText || link.textContent || "").trim())
                    .filter(Boolean);
                  const countMatch = (wrapper.innerText || "").match(
                    /(\\d+)\\s*(?:个视频|個視頻|videos?)/i
                  );
                  return {
                    items,
                    topLinks,
                    declaredCount: countMatch ? Number(countMatch[1]) : 0
                  };
                })
                """
            )
            best_count = max(
                (len(payload.get("items") or []) for payload in payloads),
                default=0,
            )
            declared_count = max(
                (int(payload.get("declaredCount") or 0) for payload in payloads),
                default=0,
            )
            if declared_count and best_count >= declared_count:
                break
            stable_rounds = stable_rounds + 1 if best_count == previous_count else 0
            previous_count = best_count
            if not declared_count and stable_rounds >= 2:
                break
        if not payloads:
            self._playlist_cache = ([], "", None, 0)
            return self._playlist_cache
        best = max(payloads, key=lambda payload: len(payload.get("items") or []))
        unique_items = []
        seen = set()
        current_url = normalize_page_url(self.page.url)
        current_index = None
        for item in best.get("items") or []:
            target = normalize_page_url(urljoin(self.page.url, str(item.get("href") or "")))
            if not target or target in seen:
                continue
            seen.add(target)
            if target == current_url:
                current_index = len(unique_items)
            unique_items.append(
                {
                    "url": target,
                    "label": str(item.get("label") or "").strip(),
                }
            )
        top_links = [str(value).strip() for value in best.get("topLinks") or []]
        playlist_name = top_links[0] if top_links else ""
        declared_count = max(
            (int(payload.get("declaredCount") or 0) for payload in payloads),
            default=0,
        )
        self._playlist_cache = (
            unique_items,
            playlist_name,
            current_index,
            declared_count,
        )
        return self._playlist_cache

    def _playlist_snapshot_fields(self, capture_playlist: bool) -> Dict[str, object]:
        if not capture_playlist:
            return {
                "playlist_name": "",
                "playlist_title": "",
                "playlist_index": None,
                "playlist_count": 0,
                "playlist_declared_count": 0,
                "playlist_items": [],
            }
        items, playlist_name, current_index, declared_count = self._playlist_context()
        current_title = ""
        if current_index is not None and 0 <= current_index < len(items):
            current_title = str(items[current_index].get("label") or "")
        return {
            "playlist_name": playlist_name,
            "playlist_title": current_title,
            "playlist_index": current_index,
            "playlist_count": len(items),
            "playlist_declared_count": declared_count,
            "playlist_items": [
                PlaylistItem(url=str(item["url"]), label=str(item["label"]))
                for item in items
            ],
        }

    def _site_name(self) -> str:
        try:
            return str(
                self.page.evaluate(
                    """
                    () => {
                      const meta = document.querySelector(
                        'meta[property="og:site_name"], meta[name="application-name"]'
                      );
                      return meta ? (meta.getAttribute("content") || "").trim() : "";
                    }
                    """
                )
                or ""
            )
        except PlaywrightError:
            return ""

    def _share_title(self) -> str:
        try:
            return str(
                self.page.evaluate(
                    """
                    () => {
                      const element = document.querySelector("#shareBtn-title");
                      if (!element) return "";
                      return (element.innerText || element.textContent || "").trim();
                    }
                    """
                )
                or ""
            ).strip()
        except PlaywrightError:
            return ""

    def read_site_tags(self) -> List[str]:
        try:
            values = self.page.evaluate(
                """
                () => Array.from(
                  document.querySelectorAll(".single-video-tag")
                ).map((element) => (
                  element.innerText || element.textContent || ""
                ).trim())
                """
            )
        except PlaywrightError:
            return []
        return normalize_tag_names(values or [])

    def _blocked_reason(self) -> str:
        try:
            body_text = self.page.locator("body").inner_text(timeout=2_000)
        except PlaywrightError:
            body_text = ""
        return detect_blocked_page(self.page.title() or "", body_text)

    def _element_state(self, selector: str, index: int = 0) -> Dict[str, object]:
        locator = self.page.locator(selector).nth(index)
        return locator.evaluate(
            """
            (element) => {
              const text = (element.innerText || element.textContent || "").trim();
              const className = typeof element.className === "string" ? element.className : "";
              const rect = element.getBoundingClientRect();
              return {
                text,
                href: element.getAttribute("href") || "",
                disabled: Boolean(element.disabled)
                  || element.getAttribute("aria-disabled") === "true"
                  || /disabled|is-disabled/i.test(className),
                visible: rect.width > 0 && rect.height > 0
              };
            }
            """
        )

    def _same_origin_page(self, url: str, allow_cross_origin: bool) -> bool:
        if allow_cross_origin:
            return True
        return normalize_page_url(url).split("/", 3)[2] == normalize_page_url(self.page.url).split("/", 3)[2]

    def _click_for_navigation(self, selector: str, index: int = 0) -> str:
        before_url = self.page.url
        before_pages = len(self.context.pages)
        locator = self.page.locator(selector).nth(index)
        locator.click(timeout=10_000)
        self.page.wait_for_timeout(1_000)

        if len(self.context.pages) > before_pages:
            self._set_page(self.context.pages[-1])
        elif self.page.url == before_url:
            try:
                self.page.wait_for_load_state("domcontentloaded", timeout=8_000)
            except PlaywrightTimeoutError:
                pass
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=8_000)
        except PlaywrightTimeoutError:
            pass
        return normalize_page_url(self.page.url)

    def find_adjacent(
        self,
        direction: str,
        selector: Optional[str],
        allow_cross_origin: bool = False,
    ) -> Optional[AdjacentLink]:
        if selector:
            locator = self.page.locator(selector).first
            if not locator.count():
                return None
            state = self._element_state(selector, 0)
            if state["disabled"]:
                return None
            href = str(state["href"] or "")
            label = str(state["text"] or "")
            if href:
                target = normalize_page_url(urljoin(self.page.url, href))
                if not self._same_origin_page(target, allow_cross_origin):
                    return None
                return AdjacentLink(url=target, label=label)
            target = self._click_for_navigation(selector, 0)
            if not self._same_origin_page(target, allow_cross_origin):
                return None
            return AdjacentLink(url=target, label=label, clicked=True)

        interactive_selector = "a, button, [role='button']"
        elements = self.page.locator(interactive_selector).evaluate_all(
            """
            (nodes) => nodes.slice(0, 1500).map((element) => {
              const text = (element.innerText || element.textContent || "").trim();
              const className = typeof element.className === "string" ? element.className : "";
              const rect = element.getBoundingClientRect();
              return {
                text,
                href: element.getAttribute("href") || "",
                disabled: Boolean(element.disabled)
                  || element.getAttribute("aria-disabled") === "true"
                  || /disabled|is-disabled/i.test(className),
                visible: rect.width > 0 && rect.height > 0
              };
            })
            """
        )
        for index, state in enumerate(elements):
            label = str(state.get("text") or "")
            if not is_matching_label(label, direction, bool(state.get("disabled"))):
                continue
            if state.get("disabled") or (not state.get("visible") and not state.get("href")):
                continue
            href = str(state.get("href") or "")
            if href:
                target = normalize_page_url(urljoin(self.page.url, href))
                if not self._same_origin_page(target, allow_cross_origin):
                    continue
                return AdjacentLink(url=target, label=label)
            target = self._click_for_navigation(interactive_selector, index)
            if not self._same_origin_page(target, allow_cross_origin):
                return None
            return AdjacentLink(url=target, label=label, clicked=True)
        return self._find_playlist_adjacent(direction, allow_cross_origin)

    def _find_playlist_adjacent(
        self,
        direction: str,
        allow_cross_origin: bool,
    ) -> Optional[AdjacentLink]:
        items, _, current_index, _ = self._playlist_context()
        if not items:
            return None

        host = (urlsplit(self.page.url).hostname or "").lower()
        if host.endswith("hanime1.me") and current_index is not None:
            target_index = current_index - 1 if direction == "next" else current_index + 1
            if 0 <= target_index < len(items):
                item = items[target_index]
                return AdjacentLink(
                    url=str(item["url"]),
                    label=str(item["label"]),
                )

        current_number = extract_episode_number(
            self.page.title(),
            allow_trailing_number=True,
        )
        candidates = []
        seen = set()
        for item in items:
            target = str(item.get("url") or "")
            if not target or target in seen:
                continue
            if not self._same_origin_page(target, allow_cross_origin):
                continue
            label = str(item.get("label") or "")
            number = extract_episode_number(label, allow_trailing_number=True)
            if number is None:
                continue
            seen.add(target)
            candidates.append((number, target, label))

        if current_number is None:
            current_url = normalize_page_url(self.page.url)
            for number, target, _ in candidates:
                if target == current_url:
                    current_number = number
                    break
        if current_number is None:
            return None

        if direction == "prev":
            eligible = [item for item in candidates if item[0] < current_number]
            selected = max(eligible, key=lambda item: item[0]) if eligible else None
        else:
            eligible = [item for item in candidates if item[0] > current_number]
            selected = min(eligible, key=lambda item: item[0]) if eligible else None
        if selected is None:
            return None
        return AdjacentLink(url=selected[1], label=selected[2])

    def context_cookies(self) -> List[Dict[str, object]]:
        return self.context.cookies()

    def download_cookies(self) -> List[Dict[str, object]]:
        if self.connected_over_cdp:
            return []
        return self.context_cookies()

    def user_agent(self) -> str:
        try:
            return self.page.evaluate("() => navigator.userAgent")
        except PlaywrightError:
            return "Mozilla/5.0"

    def write_netscape_cookie_file(self) -> Optional[Path]:
        if self.connected_over_cdp:
            return None
        fd, name = tempfile.mkstemp(prefix="chrome-series-cookies-", suffix=".txt")
        os.chmod(name, 0o600)
        path = Path(name)
        lines = [
            "# Netscape HTTP Cookie File",
            "# Generated from the active Chrome browser context.",
            "",
        ]
        expires_by_cookie = {
            (cookie["name"], cookie["domain"], cookie["path"]): cookie.get("expires", -1)
            for cookie in self.context_cookies()
        }
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
            for cookie in self.context_cookies():
                domain = str(cookie["domain"])
                key = (cookie["name"], domain, cookie["path"])
                expires = expires_by_cookie.get(key, -1)
                if expires is None:
                    expires = -1
                include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
                secure = "TRUE" if cookie.get("secure") else "FALSE"
                name_value = str(cookie["name"]).replace("\t", "").replace("\n", "")
                value = str(cookie["value"]).replace("\t", "").replace("\n", "")
                handle.write(
                    f"{domain}\t{include_subdomains}\t{cookie['path']}\t{secure}\t"
                    f"{int(expires)}\t{name_value}\t{value}\n"
                )
        return path

    def close(self) -> None:
        try:
            try:
                self.page.remove_listener("response", self._on_response)
            except (Exception, CancelledError):
                pass
            if self.connected_over_cdp:
                if not self.page.is_closed():
                    self.page.close()
            else:
                self.context.close()
        finally:
            self.playwright.stop()

    def __enter__(self) -> "ChromeSeriesBrowser":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
