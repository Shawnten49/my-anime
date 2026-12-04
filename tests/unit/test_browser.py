from __future__ import annotations

import unittest
from asyncio import CancelledError
from unittest.mock import Mock

from downloader.browser import ChromeSeriesBrowser


class BrowserTests(unittest.TestCase):
    def test_cancelled_server_address_does_not_escape_response_callback(self):
        browser = object.__new__(ChromeSeriesBrowser)
        browser._candidates = {}
        browser._inspected_server_addresses = set()
        browser._proxy_hint = ""

        response = Mock()
        response.url = "https://cdn.example/video.mp4"
        response.server_addr.side_effect = CancelledError()
        response.headers = {"content-type": "video/mp4"}
        response.request.resource_type = "media"

        browser._on_response(response)

        self.assertEqual(browser.detected_proxy(), "")
        self.assertIn(response.url, browser._candidates)


if __name__ == "__main__":
    unittest.main()
