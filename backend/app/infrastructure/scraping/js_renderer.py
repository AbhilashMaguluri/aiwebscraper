from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from playwright.async_api import Browser, Page, Playwright, async_playwright


logger = logging.getLogger(__name__)


class JSRenderer:
    """Renders JS-heavy pages with headless Chromium. Singleton per ingestion."""

    def __init__(
        self,
        *,
        headless: bool = True,
        timeout_seconds: int = 30,
        user_agent: str = "Mozilla/5.0 (compatible; RAGBot/1.0)",
    ):
        self._headless = headless
        self._timeout_ms = max(1, int(timeout_seconds * 1000))
        self._user_agent = user_agent
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._browser is not None:
            return

        async with self._lock:
            if self._browser is not None:
                return

            try:
                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=self._headless,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
                )
            except Exception:
                logger.exception("playwright_launch_failed")
                await self.stop()
                raise

    async def stop(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                logger.exception("playwright_browser_close_failed")
            finally:
                self._browser = None

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                logger.exception("playwright_stop_failed")
            finally:
                self._playwright = None

    @asynccontextmanager
    async def _page(self):
        await self.start()
        if self._browser is None:
            yield None
            return

        context = await self._browser.new_context(
            user_agent=self._user_agent,
            viewport={"width": 1280, "height": 800},
            java_script_enabled=True,
            ignore_https_errors=True,
        )

        async def _route_handler(route):
            if route.request.resource_type in {"image", "media", "font", "stylesheet"}:
                await route.abort()
                return
            await route.continue_()

        await context.route("**/*", _route_handler)
        page: Page = await context.new_page()

        try:
            yield page
        finally:
            try:
                await context.close()
            except Exception:
                logger.exception("playwright_context_close_failed")

    async def fetch_html(self, url: str) -> tuple[str, str]:
        async with self._page() as page:
            if page is None:
                return url, ""

            try:
                await page.goto(url, wait_until="networkidle", timeout=self._timeout_ms)
            except Exception as first_error:
                logger.warning(
                    "playwright_networkidle_failed",
                    extra={"url": url, "error": str(first_error)},
                )
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
                except Exception as second_error:
                    logger.warning(
                        "playwright_domcontentloaded_failed",
                        extra={"url": url, "error": str(second_error)},
                    )
                    return url, ""

            try:
                await page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                logger.debug("playwright_post_wait_networkidle_timeout", extra={"url": url})

            try:
                await page.evaluate(
                    """async () => {
                        const step = 500;
                        const delay = 120;
                        const maxSteps = 40;
                        let previousHeight = -1;

                        for (let i = 0; i < maxSteps; i++) {
                            window.scrollBy(0, step);
                            await new Promise((resolve) => setTimeout(resolve, delay));
                            const currentHeight = document.body ? document.body.scrollHeight : 0;
                            if (currentHeight === previousHeight) {
                                break;
                            }
                            previousHeight = currentHeight;
                        }
                    }"""
                )
            except Exception:
                logger.debug("playwright_scroll_failed", extra={"url": url})

            try:
                html = await page.content()
                return page.url, html
            except Exception:
                logger.exception("playwright_content_failed", extra={"url": url})
                return page.url, ""
