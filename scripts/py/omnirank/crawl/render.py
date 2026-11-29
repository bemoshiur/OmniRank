"""Optional JavaScript rendering (``omnirank crawl --render``).

The crawler only depends on the small ``Renderer`` interface below; unit tests use a fake.
The Playwright implementation is used ONLY if the ``playwright`` package happens to be
importable -- OmniRank does not depend on it -- and it has NOT been run against a real
browser in this repository's test suite (see docs/crawl.md, "Manual check: --render").

Safety of the Playwright path: the page HTML the crawler already fetched (robots-checked,
egress-checked) is served to the browser for the document itself, so the document is not
fetched twice. Every sub-request the page makes (scripts, XHR, images) is checked against
the same egress policy (no private, loopback, link-local or metadata addresses) and
aborted if refused. That is a request-time check only: the browser resolves names itself,
so the connect-time (DNS-rebinding) check of the HTTP client does not apply there.
"""
from __future__ import annotations

import importlib.util
from typing import Protocol

from ..fetch import USER_AGENT
from ..mcp_server import EgressPolicy, PolicyError

INSTALL_HINT = ("JavaScript rendering needs Playwright, which OmniRank does not install: "
                "pip install playwright && playwright install chromium "
                "(then re-run with --render). Without --render the crawl reads raw HTML.")
MAX_RENDERED_CHARS = 5_000_000


class RenderUnavailable(RuntimeError):
    pass


class Renderer(Protocol):
    def render(self, url: str, html: str) -> str: ...

    def close(self) -> None: ...


def playwright_renderer(policy: EgressPolicy, *, timeout: float = 15.0) -> Renderer:
    if importlib.util.find_spec("playwright") is None:
        raise RenderUnavailable(INSTALL_HINT)
    return PlaywrightRenderer(policy, timeout=timeout)


class PlaywrightRenderer:                       # pragma: no cover - NOT RUN (no browser)
    def __init__(self, policy: EgressPolicy, *, timeout: float = 15.0):
        from playwright.sync_api import sync_playwright

        self._policy = policy
        self._timeout_ms = int(timeout * 1000)
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch()
            self._context = self._browser.new_context(user_agent=USER_AGENT,
                                                      service_workers="block")
            self._context.route("**/*", self._guard)
        except Exception:
            self._pw.stop()
            raise

    def _guard(self, route) -> None:
        url = route.request.url
        if not url.startswith(("http://", "https://")):
            route.abort()
            return
        try:
            self._policy.check_url(url)
        except PolicyError:
            route.abort()
            return
        route.continue_()

    def render(self, url: str, html: str) -> str:
        page = self._context.new_page()
        try:
            page.route(url, lambda route: route.fulfill(
                status=200, body=html, content_type="text/html; charset=utf-8"))
            page.goto(url, wait_until="networkidle", timeout=self._timeout_ms)
            return page.content()[:MAX_RENDERED_CHARS]
        finally:
            page.close()

    def close(self) -> None:
        try:
            self._browser.close()
        finally:
            self._pw.stop()
