from __future__ import annotations

import asyncio
import logging
import random
import re
import xml.etree.ElementTree as ET
from collections import Counter, deque
from contextlib import suppress
from dataclasses import dataclass, field
from html import unescape
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup
from bs4.element import Tag

try:
    from playwright.async_api import Browser, Playwright, TimeoutError as PlaywrightTimeoutError
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover - lets static-only deployments disable rendering cleanly.
    Browser = Any  # type: ignore[misc, assignment]
    Playwright = Any  # type: ignore[misc, assignment]
    PlaywrightTimeoutError = TimeoutError  # type: ignore[assignment]
    async_playwright = None  # type: ignore[assignment]

from app.application.interfaces.scraper import ScraperPort
from app.core.security import is_public_hostname, normalize_url
from app.domain.entities import CrawledPage


logger = logging.getLogger(__name__)


NOISE_SELECTORS = (
    "header",
    "footer",
    "nav",
    "aside",
    "form",
    "[role='navigation']",
    "[role='banner']",
    "[role='complementary']",
    ".cookie",
    "#cookie",
    ".cookie-banner",
    ".newsletter",
    ".advertisement",
    ".ads",
    ".ad",
    ".sidebar",
    ".breadcrumbs",
    ".breadcrumb",
    ".popup",
    ".modal",
)

STRUCTURED_TAGS = (
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "p",
    "li",
    "dt",
    "dd",
    "blockquote",
)

MAIN_SELECTORS = [
    "main",
    "article",
    "[role='main']",
    "#content",
    "#main",
    "#primary",
    "#main-content",
    "#page-content",
    ".content",
    ".main-content",
    ".site-content",
    ".page-content",
    ".entry-content",
    ".post-content",
    ".article-content",
    ".elementor",
    ".elementor-section-wrap",
    ".fl-builder-content",
    ".fusion-builder-row",
    ".vc_row",
    ".et_pb_section",
    ".wp-block-group",
    "#wrapper",
    "#wrap",
    ".wrapper",
]

USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.4; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Edg/124.0.0.0 Safari/537.36",
)

BROWSER_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate, br",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

DEFAULT_SKIP_BINARY_CONTENT_TYPES = (
    "application/pdf",
    "image/",
    "video/",
    "audio/",
    "application/zip",
    "application/octet-stream",
)

HTML_CONTENT_TYPES = {
    "text/html",
    "application/xhtml+xml",
}

XML_CONTENT_TYPES = {
    "application/xml",
    "text/xml",
    "application/rss+xml",
    "application/atom+xml",
    "application/rdf+xml",
}

PAGE_EXTENSIONS = (
    "",
    ".html",
    ".htm",
    ".php",
    ".jsp",
    ".jspx",
    ".asp",
    ".aspx",
    ".cfm",
)

SKIP_EXTENSIONS = (
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".avif",
    ".svg",
    ".ico",
    ".css",
    ".js",
    ".mjs",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".mp4",
    ".mp3",
    ".mov",
    ".avi",
    ".webm",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
)

MIN_PAGE_TEXT_CHARS = 30
MIN_PAGE_WORD_COUNT = 8
DEFAULT_JS_CONTENT_THRESHOLD = 200
DEFAULT_PLAYWRIGHT_TIMEOUT_MS = 30_000
DEFAULT_PLAYWRIGHT_WAIT_AFTER_LOAD_MS = 2_000
DEFAULT_AIOHTTP_PAGE_TIMEOUT_SECONDS = 20.0
PLAYWRIGHT_PAGE_BUDGET_SECONDS = 35.0

SECOND_LEVEL_TLDS = {"co", "ac", "org", "gov", "net", "edu", "sch"}


@dataclass
class CrawlState:
    skip_reasons: Counter[str] = field(default_factory=Counter)
    visited_count: int = 0
    kept_count: int = 0


@dataclass(frozen=True)
class AioHttpFetch:
    url: str
    status: int
    content_type: str
    body: str
    kind: str
    blocked_by_status: bool = False


@dataclass(frozen=True)
class RenderedPage:
    url: str
    html: str


@dataclass(frozen=True)
class ExtractedResult:
    page: CrawledPage | None
    links: list[str]
    links_keep_depth: bool = False


class _PlaywrightRenderSession:
    """Lazy Playwright browser reused for one crawl job and closed afterward."""

    def __init__(
        self,
        *,
        enabled: bool,
        headless: bool,
        timeout_ms: int,
        wait_after_load_ms: int,
    ):
        self._enabled = enabled
        self._headless = headless
        self._timeout_ms = max(1_000, int(timeout_ms))
        self._wait_after_load_ms = max(0, int(wait_after_load_ms))
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def start(self) -> bool:
        if not self._enabled:
            return False
        if async_playwright is None:
            logger.warning("playwright_unavailable")
            self._enabled = False
            return False
        if self._browser is not None:
            return True

        async with self._lock:
            if self._browser is not None:
                return True
            try:
                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=self._headless,
                    args=[
                        "--no-sandbox",
                        "--disable-setuid-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-gpu",
                    ],
                )
                logger.info("playwright_browser_started")
                return True
            except Exception:
                logger.warning("playwright_launch_failed", exc_info=True)
                await self.close()
                self._enabled = False
                return False

    async def close(self) -> None:
        if self._browser is not None:
            with suppress(Exception):
                await self._browser.close()
            self._browser = None

        if self._playwright is not None:
            with suppress(Exception):
                await self._playwright.stop()
            self._playwright = None

    async def fetch_html(self, url: str, *, user_agent: str) -> RenderedPage | None:
        if not await self.start():
            return None
        if self._browser is None:
            return None

        context = None
        try:
            context = await self._browser.new_context(
                user_agent=user_agent,
                viewport={"width": 1365, "height": 900},
                java_script_enabled=True,
                ignore_https_errors=True,
                extra_http_headers={
                    "Accept-Language": "en-US,en;q=0.5",
                    "DNT": "1",
                    "Upgrade-Insecure-Requests": "1",
                },
            )

            async def route_handler(route):
                if route.request.resource_type in {"image", "media", "font"}:
                    await route.abort()
                    return
                await route.continue_()

            await context.route("**/*", route_handler)
            page = await context.new_page()
            page.set_default_timeout(max(self._timeout_ms + self._wait_after_load_ms + 5_000, 35_000))

            async def render() -> RenderedPage | None:
                try:
                    await page.goto(url, wait_until="networkidle", timeout=self._timeout_ms)
                except PlaywrightTimeoutError as exc:
                    logger.warning(
                        "playwright_networkidle_timeout",
                        extra={"url": url, "error": str(exc)[:200]},
                    )
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=self._timeout_ms)
                    except Exception as second_exc:
                        logger.warning(
                            "playwright_domcontentloaded_failed",
                            extra={"url": url, "error": str(second_exc)[:200]},
                        )
                        return None
                except Exception as exc:
                    logger.warning(
                        "playwright_goto_failed",
                        extra={"url": url, "error": str(exc)[:200]},
                    )
                    return None

                if self._wait_after_load_ms:
                    await page.wait_for_timeout(self._wait_after_load_ms)

                with suppress(Exception):
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(500)

                html = await page.content()
                return RenderedPage(url=page.url, html=html)

            return await asyncio.wait_for(render(), timeout=PLAYWRIGHT_PAGE_BUDGET_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("playwright_page_timeout", extra={"url": url})
            return None
        except Exception:
            logger.warning("playwright_render_failed", extra={"url": url}, exc_info=True)
            return None
        finally:
            if context is not None:
                with suppress(Exception):
                    await context.close()


class AsyncWebsiteScraper(ScraperPort):
    def __init__(
        self,
        *,
        timeout_seconds: float,
        max_concurrency: int,
        user_agent: str,
        max_retries: int,
        enable_playwright: bool = True,
        playwright_timeout_ms: int = DEFAULT_PLAYWRIGHT_TIMEOUT_MS,
        playwright_wait_after_load_ms: int = DEFAULT_PLAYWRIGHT_WAIT_AFTER_LOAD_MS,
        js_content_threshold: int = DEFAULT_JS_CONTENT_THRESHOLD,
        skip_binary_content_types: list[str] | None = None,
        playwright_headless: bool = True,
        js_renderer: Any | None = None,
    ):
        self._timeout_seconds = timeout_seconds
        self._max_concurrency = max(1, int(max_concurrency))
        self._configured_user_agent = user_agent
        self._max_retries = max(0, int(max_retries))
        self._enable_playwright = enable_playwright
        self._playwright_timeout_ms = playwright_timeout_ms
        self._playwright_wait_after_load_ms = playwright_wait_after_load_ms
        self._js_content_threshold = max(1, int(js_content_threshold))
        self._skip_binary_content_types = tuple(skip_binary_content_types or DEFAULT_SKIP_BINARY_CONTENT_TYPES)
        self._playwright_headless = playwright_headless
        self._legacy_js_renderer = js_renderer
        self._last_summary: dict[str, Any] = {
            "visited": 0,
            "kept": 0,
            "skipped": 0,
            "top_reasons": {},
        }

    def get_crawl_summary(self) -> dict[str, Any]:
        return dict(self._last_summary)

    async def crawl(self, *, url: str, max_pages: int, max_depth: int) -> list[CrawledPage]:
        state = CrawlState()
        seed = normalize_url(url)
        root_host = urlparse(seed).hostname
        if not root_host or not is_public_hostname(root_host):
            state.skip_reasons["invalid_or_private_host"] += 1
            self._set_last_summary(state)
            logger.warning("crawl_rejected", extra={"url": url, "reason": "invalid_or_private_host"})
            return []

        aiohttp_timeout = aiohttp.ClientTimeout(
            total=min(max(float(self._timeout_seconds), 1.0), DEFAULT_AIOHTTP_PAGE_TIMEOUT_SECONDS),
            sock_connect=min(10.0, DEFAULT_AIOHTTP_PAGE_TIMEOUT_SECONDS),
            sock_read=DEFAULT_AIOHTTP_PAGE_TIMEOUT_SECONDS,
        )
        connector = aiohttp.TCPConnector(limit=self._max_concurrency, ssl=False)
        render_session = _PlaywrightRenderSession(
            enabled=self._enable_playwright,
            headless=self._playwright_headless,
            timeout_ms=self._playwright_timeout_ms,
            wait_after_load_ms=self._playwright_wait_after_load_ms,
        )

        pages: list[CrawledPage] = []
        visited: set[str] = set()
        queue: deque[tuple[str, int]] = deque()

        try:
            async with aiohttp.ClientSession(timeout=aiohttp_timeout, connector=connector) as session:
                sitemap_urls = await self._discover_sitemap_urls(session, seed, state)
                same_site_sitemap_urls = [
                    sitemap_url
                    for sitemap_url in sitemap_urls
                    if _hostname_is_same_site(root_host, sitemap_url)
                ][: max_pages * 3]

                queue.append((seed, 0))
                for sitemap_url in same_site_sitemap_urls:
                    if sitemap_url != seed:
                        queue.append((sitemap_url, 0))

                while queue and len(pages) < max_pages:
                    current_url, depth = queue.popleft()
                    if current_url in visited or depth > max_depth:
                        continue

                    visited.add(current_url)
                    state.visited_count += 1

                    result = await self._fetch_and_extract(session, current_url, render_session, state)
                    if result is None:
                        continue

                    if result.page is not None:
                        if _has_meaningful_content(result.page.text):
                            pages.append(result.page)
                            state.kept_count += 1
                            logger.info(
                                "page_kept",
                                extra={
                                    "url": result.page.url,
                                    "title": result.page.title[:80],
                                    "text_len": len(result.page.text),
                                },
                            )
                        else:
                            state.skip_reasons["text_too_short"] += 1
                            logger.warning(
                                "page_skipped",
                                extra={
                                    "url": current_url,
                                    "reason": "text_too_short",
                                    "text_len": len(result.page.text),
                                },
                            )

                    if depth <= max_depth and result.links:
                        next_depth = depth if result.links_keep_depth else depth + 1
                        if next_depth <= max_depth:
                            added = self._enqueue_links(
                                queue=queue,
                                links=result.links,
                                base_url=current_url,
                                root_host=root_host,
                                visited=visited,
                                depth=next_depth,
                                queue_limit=max_pages * 5,
                            )
                            if added:
                                logger.info(
                                    "links_extracted",
                                    extra={"url": current_url, "same_domain": added},
                                )

        finally:
            await render_session.close()
            if self._legacy_js_renderer is not None:
                with suppress(Exception):
                    await self._legacy_js_renderer.stop()
            self._set_last_summary(state)

        logger.info("crawl_summary", extra=self._last_summary)
        return pages[:max_pages]

    async def _fetch_and_extract(
        self,
        session: aiohttp.ClientSession,
        url: str,
        render_session: _PlaywrightRenderSession,
        state: CrawlState,
    ) -> ExtractedResult | None:
        fetch = await self._fetch_with_aiohttp(session, url, state)
        if fetch is None:
            return None

        if fetch.kind == "xml" and not fetch.blocked_by_status:
            return self._extract_xml_page(fetch.url, fetch.body)

        if fetch.kind == "unsupported" and not fetch.blocked_by_status:
            state.skip_reasons["non_html_xml"] += 1
            logger.warning(
                "page_skipped",
                extra={"url": fetch.url, "reason": "non_html_xml", "content_type": fetch.content_type},
            )
            return None

        html = fetch.body
        final_url = fetch.url
        needs_playwright = fetch.blocked_by_status
        fallback_reason = f"http_{fetch.status}" if fetch.blocked_by_status else ""

        if not needs_playwright and fetch.kind == "html":
            meaningful_text = _extract_tier1_meaningful_text(html)
            has_js_indicators = _has_js_rendering_indicators(html)
            if len(meaningful_text) <= self._js_content_threshold:
                needs_playwright = True
                fallback_reason = "thin_content"
            elif has_js_indicators:
                needs_playwright = True
                fallback_reason = "js_indicators"

        if needs_playwright:
            rendered = await self._render_with_playwright(
                render_session,
                url,
                state,
                reason=fallback_reason,
            )
            if rendered is not None and rendered.html.strip():
                html = rendered.html
                final_url = rendered.url
            elif self._enable_playwright:
                logger.warning(
                    "playwright_fallback_to_aiohttp",
                    extra={"url": url, "reason": fallback_reason},
                )
            else:
                logger.warning(
                    "playwright_disabled_fallback_to_aiohttp",
                    extra={"url": url, "reason": fallback_reason},
                )

        if not html:
            state.skip_reasons["empty_html"] += 1
            logger.warning("page_skipped", extra={"url": url, "reason": "empty_html"})
            return None

        kind = _classify_markup(fetch.content_type, html, final_url)
        try:
            if kind == "xml":
                return self._extract_xml_page(final_url, html)
            return self._extract_html_page(final_url, html)
        except Exception as exc:
            state.skip_reasons["parse_failed"] += 1
            logger.warning(
                "page_skipped",
                extra={"url": url, "reason": "parse_failed", "error": str(exc)[:200]},
            )
            return None

    async def _fetch_with_aiohttp(
        self,
        session: aiohttp.ClientSession,
        url: str,
        state: CrawlState,
    ) -> AioHttpFetch | None:
        for attempt in range(self._max_retries + 1):
            try:
                async with session.get(
                    url,
                    allow_redirects=True,
                    headers=self._request_headers(),
                ) as response:
                    status = response.status
                    final_url = str(response.url)
                    content_type = response.headers.get("Content-Type", "")
                    blocked_by_status = status in {403, 429}

                    logger.info(
                        "fetch_attempt",
                        extra={
                            "url": url,
                            "status": status,
                            "content_type": content_type[:80],
                            "attempt": attempt + 1,
                        },
                    )

                    if _is_binary_content_type(content_type, self._skip_binary_content_types):
                        state.skip_reasons["binary_content"] += 1
                        logger.warning(
                            "page_skipped",
                            extra={"url": final_url, "reason": "binary_content", "content_type": content_type},
                        )
                        return None

                    if not _should_read_content_type(content_type):
                        state.skip_reasons["non_html_xml"] += 1
                        logger.warning(
                            "page_skipped",
                            extra={"url": final_url, "reason": "non_html_xml", "content_type": content_type},
                        )
                        return None

                    body = await response.text(errors="ignore")
                    kind = _classify_markup(content_type, body, final_url)

                    if blocked_by_status:
                        state.skip_reasons[f"http_{status}_playwright_fallback"] += 1
                        logger.info(
                            "http_blocked_try_playwright",
                            extra={"url": final_url, "status": status},
                        )
                        return AioHttpFetch(
                            url=final_url,
                            status=status,
                            content_type=content_type,
                            body=body,
                            kind=kind,
                            blocked_by_status=True,
                        )

                    if 400 <= status < 500:
                        state.skip_reasons["http_4xx"] += 1
                        logger.warning(
                            "page_skipped",
                            extra={"url": final_url, "reason": "http_4xx", "status": status},
                        )
                        return None

                    if status >= 500:
                        state.skip_reasons["http_5xx"] += 1
                        logger.warning(
                            "page_skipped",
                            extra={"url": final_url, "reason": "http_5xx", "status": status},
                        )
                        return None

                    if kind == "unsupported":
                        state.skip_reasons["non_html_xml"] += 1
                        logger.warning(
                            "page_skipped",
                            extra={"url": final_url, "reason": "non_html_xml", "content_type": content_type},
                        )
                        return None

                    return AioHttpFetch(
                        url=final_url,
                        status=status,
                        content_type=content_type,
                        body=body,
                        kind=kind,
                    )
            except (aiohttp.ClientConnectionError, aiohttp.ServerDisconnectedError, aiohttp.ClientPayloadError, asyncio.TimeoutError) as exc:
                if attempt >= self._max_retries:
                    state.skip_reasons["fetch_exception"] += 1
                    logger.warning(
                        "page_skipped",
                        extra={"url": url, "reason": "fetch_exception", "error": str(exc)[:200]},
                    )
                    return None
                await asyncio.sleep(0.4 * (2**attempt))
            except Exception as exc:
                state.skip_reasons["fetch_exception"] += 1
                logger.warning(
                    "page_skipped",
                    extra={"url": url, "reason": "fetch_exception", "error": str(exc)[:200]},
                )
                return None

        return None

    async def _render_with_playwright(
        self,
        render_session: _PlaywrightRenderSession,
        url: str,
        state: CrawlState,
        *,
        reason: str,
    ) -> RenderedPage | None:
        if not render_session.enabled:
            state.skip_reasons["playwright_disabled"] += 1
            return None

        logger.info("playwright_fallback", extra={"url": url, "reason": reason})
        rendered = await render_session.fetch_html(url, user_agent=self._choose_user_agent())
        if rendered is None or not rendered.html.strip():
            state.skip_reasons["playwright_failed"] += 1
            return None

        state.skip_reasons["playwright_used"] += 1
        logger.info(
            "playwright_rendered",
            extra={"url": url, "final_url": rendered.url, "html_len": len(rendered.html)},
        )
        return rendered

    def _extract_html_page(self, url: str, html: str) -> ExtractedResult:
        soup = BeautifulSoup(html, "html.parser")
        meta_text = _extract_meta_text(soup)

        links = _extract_html_links(soup)

        for tag in soup(["script", "style", "noscript", "iframe", "svg", "canvas"]):
            tag.decompose()
        for selector in NOISE_SELECTORS:
            for node in soup.select(selector):
                node.decompose()

        title = (soup.title.string or "").strip() if soup.title else ""
        if not title:
            h1 = soup.find("h1")
            if h1:
                title = h1.get_text(strip=True)

        content_root = self._find_content_root(soup)
        text = self._extract_structured_text(content_root, title)
        if not text:
            text = " ".join(content_root.get_text(separator=" ", strip=True).split())

        if not text or len(text.strip()) < MIN_PAGE_TEXT_CHARS:
            text = _force_extract_any_text(soup, title)

        if meta_text:
            text = f"{meta_text}\n{text}" if text else meta_text

        return ExtractedResult(page=CrawledPage(url=url, title=title, text=text), links=links)

    def _extract_xml_page(self, url: str, xml_text: str) -> ExtractedResult:
        root = _parse_xml_root(xml_text)
        if root is None:
            return self._extract_malformed_xml_page(url, xml_text)

        root_name = _strip_namespace(root.tag)
        links = _extract_xml_links(root)

        if root_name in {"urlset", "sitemapindex"}:
            sitemap_urls = _parse_sitemap_locations(root)
            return ExtractedResult(page=None, links=sitemap_urls, links_keep_depth=True)

        if _is_feed_root(root):
            title, text, feed_links = _extract_feed_text(root)
            all_links = list(dict.fromkeys([*feed_links, *links]))
            return ExtractedResult(page=CrawledPage(url=url, title=title, text=text), links=all_links)

        title, text = _extract_generic_xml_text(root)
        return ExtractedResult(page=CrawledPage(url=url, title=title, text=text), links=links)

    def _extract_malformed_xml_page(self, url: str, xml_text: str) -> ExtractedResult:
        soup = BeautifulSoup(xml_text, "html.parser")
        links = [node.get_text(strip=True) for node in soup.find_all("loc") if node.get_text(strip=True)]
        text = " ".join(soup.get_text(separator=" ", strip=True).split())
        title = ""
        title_node = soup.find("title")
        if title_node:
            title = title_node.get_text(" ", strip=True)
        return ExtractedResult(page=CrawledPage(url=url, title=title, text=text), links=links)

    def _find_content_root(self, soup: BeautifulSoup) -> Tag:
        for selector in MAIN_SELECTORS:
            try:
                node = soup.select_one(selector)
                if isinstance(node, Tag) and len(node.get_text(strip=True)) > self._js_content_threshold:
                    return node
            except Exception:
                continue

        densest = _extract_densest_block(soup)
        if densest is not None:
            return densest

        if isinstance(soup.body, Tag):
            return soup.body
        return soup  # type: ignore[return-value]

    def _extract_structured_text(self, content_root: Tag, title: str) -> str:
        blocks: list[str] = []
        seen: set[str] = set()
        pending_question = False

        if title:
            blocks.append(f"# {title}")

        for element in content_root.find_all(STRUCTURED_TAGS):
            tag_name = element.name.lower()
            text = " ".join(element.get_text(separator=" ", strip=True).split())
            if not text:
                continue
            normalized = text.lower()
            if normalized in seen:
                continue

            if tag_name.startswith("h"):
                level = int(tag_name[1]) if len(tag_name) > 1 and tag_name[1].isdigit() else 2
                block = f"{'#' * min(level, 3)} {text}"
                pending_question = False
            elif tag_name == "li":
                block = f"A: {text}" if pending_question else f"- {text}"
                pending_question = False
            elif tag_name == "dt":
                block = f"Q: {text}"
                pending_question = True
            elif tag_name == "dd":
                block = f"A: {text}"
                pending_question = False
            elif tag_name == "blockquote":
                block = f"Quote: {text}"
                pending_question = False
            elif text.endswith("?") and len(text.split()) <= 28:
                block = f"Q: {text}"
                pending_question = True
            elif pending_question:
                block = f"A: {text}"
                pending_question = False
            else:
                block = text

            blocks.append(block)
            seen.add(normalized)

        return "\n".join(blocks)

    async def _discover_sitemap_urls(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        state: CrawlState,
    ) -> list[str]:
        parsed = urlparse(base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        candidates = [
            urljoin(origin, "/sitemap.xml"),
            urljoin(origin, "/sitemap_index.xml"),
            urljoin(origin, "/sitemap-index.xml"),
            urljoin(origin, "/wp-sitemap.xml"),
            urljoin(origin, "/sitemap/sitemap.xml"),
        ]

        discovered: list[str] = []
        seen_sitemaps: set[str] = set()

        for sitemap_url in candidates:
            urls = await self._fetch_sitemap_tree(session, sitemap_url, state, seen_sitemaps, depth=0)
            if urls:
                discovered.extend(urls)
                logger.info(
                    "sitemap_found",
                    extra={"sitemap_url": sitemap_url, "url_count": len(discovered)},
                )
                break

        return list(dict.fromkeys(discovered))

    async def _fetch_sitemap_tree(
        self,
        session: aiohttp.ClientSession,
        sitemap_url: str,
        state: CrawlState,
        seen_sitemaps: set[str],
        *,
        depth: int,
    ) -> list[str]:
        if depth > 2 or sitemap_url in seen_sitemaps:
            return []
        seen_sitemaps.add(sitemap_url)

        fetch = await self._fetch_with_aiohttp(session, sitemap_url, state)
        if fetch is None or fetch.kind != "xml":
            return []

        root = _parse_xml_root(fetch.body)
        if root is None:
            return []

        root_name = _strip_namespace(root.tag)
        locs = _parse_sitemap_locations(root)
        if root_name == "sitemapindex":
            urls: list[str] = []
            for child_sitemap in locs[:25]:
                urls.extend(
                    await self._fetch_sitemap_tree(
                        session,
                        child_sitemap,
                        state,
                        seen_sitemaps,
                        depth=depth + 1,
                    )
                )
            return urls
        if root_name == "urlset":
            return locs
        return []

    def _enqueue_links(
        self,
        *,
        queue: deque[tuple[str, int]],
        links: list[str],
        base_url: str,
        root_host: str,
        visited: set[str],
        depth: int,
        queue_limit: int,
    ) -> int:
        added = 0
        queued_urls = {queued_url for queued_url, _ in queue}
        for link in links:
            next_url = self._normalize_and_filter(link, base_url, root_host)
            if not next_url or next_url in visited or next_url in queued_urls:
                continue
            if len(queue) >= queue_limit:
                break
            queue.append((next_url, depth))
            queued_urls.add(next_url)
            added += 1
        return added

    def _normalize_and_filter(self, href: str, base_url: str, root_host: str) -> str | None:
        if not href:
            return None
        joined = urljoin(base_url, href)
        clean_link, _ = urldefrag(joined)

        try:
            normalized = normalize_url(clean_link)
        except ValueError:
            return None

        parsed = urlparse(normalized)
        if not parsed.hostname:
            return None
        if not _same_site(root_host, parsed.hostname):
            return None
        if not is_public_hostname(parsed.hostname):
            return None

        path_lower = parsed.path.lower()
        if any(path_lower.endswith(ext) for ext in SKIP_EXTENSIONS):
            return None
        return normalized

    def _request_headers(self) -> dict[str, str]:
        return {"User-Agent": self._choose_user_agent(), **BROWSER_HEADERS}

    def _choose_user_agent(self) -> str:
        candidates = [ua for ua in USER_AGENTS if ua]
        if self._configured_user_agent:
            candidates.append(self._configured_user_agent)
        return random.choice(candidates)

    def _set_last_summary(self, state: CrawlState) -> None:
        self._last_summary = {
            "visited": state.visited_count,
            "kept": state.kept_count,
            "skipped": max(0, state.visited_count - state.kept_count),
            "top_reasons": dict(state.skip_reasons.most_common(8)),
        }


def _get_registered_domain(host: str) -> str:
    parts = host.lower().strip().split(".")
    if len(parts) <= 2:
        return host.lower()
    if len(parts) >= 3 and parts[-2] in SECOND_LEVEL_TLDS and len(parts[-1]) <= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _same_site(seed_host: str, candidate_host: str) -> bool:
    return _get_registered_domain(seed_host) == _get_registered_domain(candidate_host)


def _hostname_is_same_site(root_host: str, url: str) -> bool:
    host = urlparse(url).hostname
    return bool(host and _same_site(root_host, host))


def _clean_content_type(content_type: str) -> str:
    return content_type.split(";", 1)[0].strip().lower()


def _is_html_content_type(content_type: str) -> bool:
    return _clean_content_type(content_type) in HTML_CONTENT_TYPES


def _is_xml_content_type(content_type: str) -> bool:
    cleaned = _clean_content_type(content_type)
    return cleaned in XML_CONTENT_TYPES or cleaned.endswith("+xml")


def _is_binary_content_type(content_type: str, skip_types: tuple[str, ...]) -> bool:
    cleaned = _clean_content_type(content_type)
    if not cleaned:
        return False
    return any(cleaned == pattern or cleaned.startswith(pattern) for pattern in skip_types)


def _should_read_content_type(content_type: str) -> bool:
    cleaned = _clean_content_type(content_type)
    if not cleaned:
        return True
    if _is_html_content_type(cleaned) or _is_xml_content_type(cleaned):
        return True
    return cleaned.startswith("text/")


def _classify_markup(content_type: str, body: str, url: str) -> str:
    if _is_html_content_type(content_type):
        return "html"
    if _is_xml_content_type(content_type):
        return "xml"

    stripped = body.lstrip()
    probe = stripped[:500].lower()
    if probe.startswith("<!doctype html") or "<html" in probe or "<body" in probe:
        return "html"
    if (
        probe.startswith("<?xml")
        or probe.startswith("<urlset")
        or probe.startswith("<sitemapindex")
        or probe.startswith("<rss")
        or probe.startswith("<feed")
        or probe.startswith("<rdf")
    ):
        return "xml"

    path = urlparse(url).path.lower()
    if path.endswith((".xml", ".rss", ".atom")):
        return "xml"
    if path.endswith(PAGE_EXTENSIONS) and "<" in stripped[:500]:
        return "html"
    return "unsupported"


def _has_js_rendering_indicators(html: str) -> bool:
    if not html:
        return True

    low = html.lower()
    if any(
        marker in low
        for marker in (
            "data-reactroot",
            "__next_data__",
            "__nuxt__",
            "window.__initial_state__",
            "ng-version",
            "data-v-app",
            "/_next/static/",
            "/_nuxt/",
        )
    ):
        return True

    soup = BeautifulSoup(html, "html.parser")
    if soup.find(id="root") or soup.find(id="app") or soup.find(id="__next") or soup.find(id="__nuxt"):
        return True
    if soup.find(attrs={"ng-version": True}) or soup.find(attrs={"data-reactroot": True}):
        return True
    return False


def _extract_tier1_meaningful_text(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "iframe", "svg", "canvas"]):
        tag.decompose()
    candidates = soup.find_all(["p", "article", "main"])
    text = " ".join(node.get_text(" ", strip=True) for node in candidates)
    return " ".join(text.split())


def _has_meaningful_content(text: str) -> bool:
    if len(text) < MIN_PAGE_TEXT_CHARS:
        return False
    words = text.split()
    if len(words) < MIN_PAGE_WORD_COUNT:
        return False
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines:
        return False
    avg_line_len = sum(len(line) for line in lines) / len(lines)
    return avg_line_len >= 6


def _extract_meta_text(soup: BeautifulSoup) -> str:
    chunks: list[str] = []
    description = soup.find("meta", attrs={"name": "description"})
    if description and description.get("content"):
        chunks.append("Description: " + description["content"].strip())

    for prop in ("og:title", "og:description", "og:site_name"):
        tag = soup.find("meta", attrs={"property": prop})
        if tag and tag.get("content"):
            chunks.append(f"{prop}: {tag['content'].strip()}")

    for name in ("twitter:title", "twitter:description"):
        tag = soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            chunks.append(f"{name}: {tag['content'].strip()}")

    return "\n".join(chunks)


def _extract_html_links(soup: BeautifulSoup) -> list[str]:
    links: list[str] = []
    search_root = soup.body if soup.body else soup
    for anchor in search_root.find_all("a", href=True):
        href = anchor.get("href")
        if href:
            links.append(href)
    return links


def _extract_densest_block(soup: BeautifulSoup) -> Tag | None:
    body = soup.body
    if not body:
        return None
    candidates = body.find_all(["div", "section"], recursive=True)
    best: Tag | None = None
    best_score = 0.0
    for candidate in candidates:
        text = candidate.get_text(" ", strip=True)
        text_len = len(text)
        if text_len < 200:
            continue
        tag_count = len(candidate.find_all(True))
        score = text_len / max(1, tag_count) * (text_len**0.5)
        if score > best_score:
            best = candidate
            best_score = score
    return best


def _force_extract_any_text(soup: BeautifulSoup, title: str) -> str:
    blocks: list[str] = []
    seen: set[str] = set()
    if title:
        blocks.append(f"# {title}")
        seen.add(title.lower())

    body = soup.body if soup.body else soup
    for element in body.find_all(
        [
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "p",
            "li",
            "span",
            "div",
            "td",
            "th",
            "a",
            "label",
            "figcaption",
            "summary",
            "dt",
            "dd",
            "blockquote",
            "pre",
            "code",
        ],
    ):
        text = " ".join(element.get_text(" ", strip=True).split())
        normalized = text.lower()
        if text and len(text) > 5 and normalized not in seen:
            blocks.append(text)
            seen.add(normalized)

    return "\n".join(blocks)


def _parse_xml_root(xml_text: str) -> ET.Element | None:
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        return None


def _strip_namespace(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _direct_text(element: ET.Element) -> str:
    values = []
    if element.text and element.text.strip():
        values.append(element.text.strip())
    for child in element:
        if child.tail and child.tail.strip():
            values.append(child.tail.strip())
    return _clean_extracted_text(" ".join(values))


def _element_text(element: ET.Element) -> str:
    return _clean_extracted_text(" ".join(part.strip() for part in element.itertext() if part and part.strip()))


def _clean_extracted_text(value: str) -> str:
    value = unescape(value or "")
    if "<" in value and ">" in value:
        soup = BeautifulSoup(value, "html.parser")
        value = soup.get_text(" ", strip=True)
    return " ".join(value.split())


def _parse_sitemap_locations(root: ET.Element) -> list[str]:
    urls: list[str] = []
    for element in root.iter():
        if _strip_namespace(element.tag) == "loc":
            text = _element_text(element)
            if text:
                urls.append(text)
    return list(dict.fromkeys(urls))


def _extract_xml_links(root: ET.Element) -> list[str]:
    links: list[str] = []
    for element in root.iter():
        tag_name = _strip_namespace(element.tag)
        href = element.attrib.get("href")
        if href:
            links.append(href.strip())
        elif tag_name in {"link", "loc", "url"}:
            text = _element_text(element)
            if text and re.match(r"^https?://", text, flags=re.IGNORECASE):
                links.append(text)
    return list(dict.fromkeys(links))


def _is_feed_root(root: ET.Element) -> bool:
    root_name = _strip_namespace(root.tag)
    if root_name in {"rss", "feed", "rdf"}:
        return True
    return any(_strip_namespace(child.tag) in {"channel", "item", "entry"} for child in root)


def _extract_feed_text(root: ET.Element) -> tuple[str, str, list[str]]:
    title = ""
    blocks: list[str] = []
    links: list[str] = []
    seen_blocks: set[str] = set()

    wanted_tags = {
        "title": "Title",
        "description": "Description",
        "summary": "Summary",
        "content": "Content",
        "encoded": "Content",
    }

    for element in root.iter():
        tag_name = _strip_namespace(element.tag)
        if tag_name == "link":
            href = element.attrib.get("href") or _element_text(element)
            if href:
                links.append(href.strip())

        label = wanted_tags.get(tag_name)
        if not label:
            continue

        text = _element_text(element)
        if not text:
            continue
        if not title and tag_name == "title":
            title = text

        block = f"{label}: {text}"
        normalized = block.lower()
        if normalized in seen_blocks:
            continue
        blocks.append(block)
        seen_blocks.add(normalized)

    return title, "\n".join(blocks), list(dict.fromkeys(links))


def _extract_generic_xml_text(root: ET.Element) -> tuple[str, str]:
    title = ""
    blocks: list[str] = []
    seen: set[str] = set()

    for element in root.iter():
        tag_name = _strip_namespace(element.tag)
        if tag_name in {"script", "style"}:
            continue

        text = _direct_text(element)
        if not text and len(element) == 0:
            text = _element_text(element)
        if not text:
            continue

        if not title and tag_name in {"title", "name", "headline"}:
            title = text

        block = f"{tag_name}: {text}" if tag_name else text
        normalized = block.lower()
        if normalized in seen:
            continue
        blocks.append(block)
        seen.add(normalized)

    return title, "\n".join(blocks)
