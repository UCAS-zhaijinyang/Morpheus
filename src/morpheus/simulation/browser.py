"""Offline, read-only Playwright renderer for synthetic supplier notices."""

from contextlib import contextmanager
from hashlib import sha256
from html import escape
from .storage import service_data
from playwright.sync_api import Error as BrowserError


class _Browser:
    name = "Browser"

    def __init__(self, chromium, notices=None):
        self.chromium = chromium
        self.notices = service_data()["bulletins"] if notices is None else notices

    def tools(self, uid):
        def browse_page(page: str):
            """Read a simulated supplier bulletin by page ID 'status' or 'release-notes'."""
            try:
                return self._read(page)
            except BrowserError:
                raise OSError("Local browser action unavailable") from None

        return [browse_page]

    def _read(self, page):
        if not isinstance(page, str) or page not in self.notices:
            return {"error": "Unknown supplier bulletin. Use status or release-notes."}
        if not self.chromium.is_connected():
            return {"error": "Browser session has ended"}
        date, service, title, body = self.notices[page]
        html = (
            '<!doctype html><html lang="zh"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
            f"<title>{escape(title)}</title></head><body><main>"
            f"<h1>模拟供应商 · {escape(title)}</h1><time>{date}</time>"
            f"<h2>{escape(service)}</h2><p>{escape(body)}</p></main></body></html>"
        )
        # No URL navigation, persistent profile or shared state between employee calls.
        with self.chromium.new_context(
            offline=True,
            java_script_enabled=False,
            service_workers="block",
            accept_downloads=False,
        ) as context:
            context.route("**/*", lambda route: route.abort())
            tab = context.new_page()
            tab.set_content(html, wait_until="domcontentloaded")
            text = tab.locator("main").inner_text().strip()
        return {
            "page": page,
            "date": date,
            "service": service,
            "version": 1,
            "text": text,
            "sha256": sha256(text.encode("utf-8")).hexdigest(),
        }


@contextmanager
def local_browser(notices=None):
    """Use the Chromium installation matching this environment's Python Playwright."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        with playwright.chromium.launch(headless=True) as chromium:
            yield _Browser(chromium, notices)
