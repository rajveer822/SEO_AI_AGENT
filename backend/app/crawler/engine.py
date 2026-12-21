import asyncio
import logging
import time
from collections import deque
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
import httpx
from bs4 import BeautifulSoup
from app.core.config import settings
from app.models.documents import CrawledPage
from app.utils.urls import domain_from_url, normalize_url, validate_public_destination

logger = logging.getLogger(__name__)


class WebsiteCrawler:
    def __init__(self, max_pages: int | None = None):
        self.max_pages = max_pages or settings.crawler_max_pages
        self.semaphore = asyncio.Semaphore(max(1, settings.crawler_max_concurrency))

    async def _request(self, client: httpx.AsyncClient, url: str, method: str = "GET",
                       allowed_domain: str | None = None) -> tuple[httpx.Response | None, list[str], str | None]:
        chain: list[str] = []
        current = url
        for _ in range(6):
            try:
                validate_public_destination(current)
                if allowed_domain and domain_from_url(current) != allowed_domain:
                    raise ValueError("Redirect leaves the authorized project host")
                response = await client.request(method, current, follow_redirects=False)
            except Exception as exc:
                return None, chain, str(exc)
            if response.status_code not in {301, 302, 303, 307, 308}:
                return response, chain, None
            location = response.headers.get("location")
            if not location:
                return response, chain, None
            chain.append(str(response.url))
            try:
                current = normalize_url(location, str(response.url))
                validate_public_destination(current)
                if allowed_domain and domain_from_url(current) != allowed_domain:
                    raise ValueError("Redirect leaves the authorized project host")
            except ValueError as exc:
                return None, chain, str(exc)
        return None, chain, "Redirect limit exceeded"

    async def _robots(self, client: httpx.AsyncClient, start: str) -> tuple[RobotFileParser, float, str | None]:
        p = urlsplit(start)
        robots_url = f"{p.scheme}://{p.netloc}/robots.txt"
        parser = RobotFileParser(robots_url)
        response, _, error = await self._request(client, robots_url, allowed_domain=domain_from_url(start))
        if response is None or response.status_code >= 400:
            parser.parse([])
            return parser, settings.crawler_delay, error or f"robots.txt returned HTTP {response.status_code if response else 'error'}"
        parser.parse(response.text.splitlines())
        delay = parser.crawl_delay(settings.crawler_user_agent) or parser.crawl_delay("*") or settings.crawler_delay
        return parser, max(settings.crawler_delay, float(delay)), None

    async def crawl(self, project_id: str, crawl_id: str, start_url: str) -> tuple[list[CrawledPage], list[dict[str, str]]]:
        start_url = normalize_url(start_url)
        origin_domain = domain_from_url(start_url)
        validate_public_destination(start_url)
        headers = {"User-Agent": settings.crawler_user_agent, "Accept": "text/html,application/xhtml+xml"}
        timeout = httpx.Timeout(settings.crawler_timeout)
        pages: list[CrawledPage] = []
        errors: list[dict[str, str]] = []
        visited: set[str] = set()
        queue = deque([start_url])
        request_spacing_lock = asyncio.Lock()
        next_request_at = 0.0
        concurrency = max(1, settings.crawler_max_concurrency)
        async with httpx.AsyncClient(timeout=timeout, headers=headers, trust_env=False) as client:
            robots, delay, robots_error = await self._robots(client, start_url)
            if robots_error:
                errors.append({"url": start_url, "error": robots_error, "kind": "robots"})
            next_request_at = time.monotonic() + delay
            parsed_start = urlsplit(start_url)
            sitemap_url = f"{parsed_start.scheme}://{parsed_start.netloc}/sitemap.xml"
            try:
                sitemap_allowed = robots.can_fetch(settings.crawler_user_agent, sitemap_url)
            except Exception:
                sitemap_allowed = False
            if sitemap_allowed:
                await asyncio.sleep(max(0.0, next_request_at - time.monotonic()))
                sitemap_response, _, sitemap_error = await self._request(client, sitemap_url, allowed_domain=origin_domain)
                next_request_at = time.monotonic() + delay
                if sitemap_error or sitemap_response is None or sitemap_response.status_code >= 400 or not any(
                    marker in sitemap_response.text[:2000].lower() for marker in ("<urlset", "<sitemapindex")
                ):
                    errors.append({"url": sitemap_url, "error": sitemap_error or
                        f"Sitemap not found or not valid XML (HTTP {sitemap_response.status_code if sitemap_response else 'error'}).", "kind": "sitemap"})
            async def fetch_page(url: str) -> tuple[CrawledPage | None, list[dict[str, str]]]:
                nonlocal next_request_at
                try:
                    allowed = robots.can_fetch(settings.crawler_user_agent, url)
                except Exception:
                    allowed = False
                if not allowed:
                    return None, [{"url": url, "error": "Disallowed by robots.txt", "kind": "robots_disallowed"}]
                async with request_spacing_lock:
                    wait_for = max(0.0, next_request_at - time.monotonic())
                    if wait_for:
                        await asyncio.sleep(wait_for)
                    next_request_at = time.monotonic() + delay
                async with self.semaphore:
                    started = time.perf_counter()
                    response, redirects, request_error = await self._request(client, url, allowed_domain=origin_domain)
                    elapsed = int((time.perf_counter() - started) * 1000)
                if response is None:
                    page = CrawledPage(crawl_id=crawl_id, project_id=project_id, url=url, final_url=url,
                                       response_time_ms=elapsed, redirect_chain=redirects, crawl_error=request_error or "Request failed")
                    return page, [{"url": url, "error": page.crawl_error, "kind": "request"}]
                content_type = response.headers.get("content-type", "")
                page = self._extract(project_id, crawl_id, url, response, elapsed, content_type, redirects)
                if "html" in content_type.lower() and response.status_code < 400 and await self._looks_script_rendered(response.text):
                    rendered = await self._render_html(str(response.url), origin_domain)
                    if rendered:
                        rendered_html, rendered_url = rendered
                        rendered_response = httpx.Response(
                            status_code=response.status_code, text=rendered_html,
                            headers={"content-type": content_type},
                            request=httpx.Request("GET", rendered_url),
                        )
                        page = self._extract(project_id, crawl_id, url, rendered_response, elapsed, content_type, redirects)
                page_errors = ([{"url": url, "error": f"HTTP {response.status_code}", "kind": "http"}]
                               if response.status_code >= 400 else [])
                return page, page_errors

            while queue and len(pages) < self.max_pages:
                batch: list[str] = []
                while queue and len(batch) < concurrency and len(pages) + len(batch) < self.max_pages:
                    candidate = queue.popleft()
                    if candidate not in visited:
                        visited.add(candidate)
                        batch.append(candidate)
                if not batch:
                    break
                results = await asyncio.gather(*(fetch_page(url) for url in batch))
                for page, page_errors in results:
                    errors.extend(page_errors)
                    if page is None:
                        continue
                    pages.append(page)
                    if page.status_code is None or page.status_code >= 400 or "html" not in page.content_type.lower():
                        continue
                    for link in page.internal_links:
                        if link not in visited and link not in queue and len(visited) + len(queue) < self.max_pages:
                            queue.append(link)
        return pages, errors

    async def _looks_script_rendered(self, html: str) -> bool:
        soup = BeautifulSoup(html, "html.parser")
        visible = soup.get_text(" ", strip=True)
        scripts = soup.find_all("script")
        root = soup.find(id=lambda value: value and value.lower() in {"root", "app", "__next"})
        return len(visible) < 160 and (len(scripts) >= 2 or (root is not None and not root.get_text(strip=True)))

    async def _render_html(self, url: str, allowed_domain: str) -> tuple[str, str] | None:
        """Render low-content app shells when Playwright and its browser are installed."""
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return None
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
                page = await browser.new_page(user_agent=settings.crawler_user_agent)

                async def guard(route):
                    destination = route.request.url
                    if destination.startswith(("data:", "blob:", "about:")):
                        await route.continue_()
                        return
                    try:
                        validate_public_destination(destination)
                        if domain_from_url(destination) != allowed_domain:
                            raise ValueError("Browser request leaves the authorized project host")
                    except ValueError:
                        await route.abort("blockedbyclient")
                        return
                    await route.continue_()

                await page.route("**/*", guard)
                await page.goto(url, wait_until="domcontentloaded", timeout=settings.crawler_timeout * 1000)
                await page.wait_for_timeout(900)
                result = (await page.content(), page.url)
                await browser.close()
                return result
        except Exception as exc:
            logger.info("Optional JavaScript render unavailable for %s: %s", url, type(exc).__name__)
            return None

    def _extract(self, project_id: str, crawl_id: str, requested_url: str, response: httpx.Response,
                 elapsed: int, content_type: str, redirects: list[str]) -> CrawledPage:
        final_url = str(response.url)
        empty = dict(crawl_id=crawl_id, project_id=project_id, url=requested_url, final_url=final_url,
                     status_code=response.status_code, response_time_ms=elapsed, content_type=content_type,
                     redirect_chain=redirects)
        if "html" not in content_type.lower():
            return CrawledPage(**empty)
        soup = BeautifulSoup(response.text, "html.parser")
        base = soup.find("base", href=True)
        base_url = urljoin(final_url, base["href"]) if base else final_url
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        description_tag = soup.find("meta", attrs={"name": lambda value: value and value.lower() == "description"})
        robots_tag = soup.find("meta", attrs={"name": lambda value: value and value.lower() == "robots"})
        viewport_present = soup.find("meta", attrs={"name": lambda value: value and value.lower() == "viewport"}) is not None
        robots = str(robots_tag.get("content", "")) if robots_tag else ""
        header_robots = response.headers.get("x-robots-tag", "")
        if header_robots:
            robots = f"{robots}, {header_robots}" if robots else header_robots
        canonical_tag = soup.find("link", rel=lambda value: value and "canonical" in (value if isinstance(value, list) else [value]))
        canonical = urljoin(final_url, canonical_tag.get("href", "")) if canonical_tag and canonical_tag.get("href") else ""
        internal: set[str] = set()
        external: set[str] = set()
        own_domain = domain_from_url(final_url)
        for anchor in soup.find_all("a", href=True):
            href = str(anchor["href"]).strip()
            if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
                continue
            try:
                target = normalize_url(href, base_url)
            except ValueError:
                continue
            if domain_from_url(target) == own_domain:
                internal.add(target)
            else:
                external.add(target)
        json_ld = []
        import json
        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                json_ld.append(json.loads(script.string or script.get_text()))
            except (ValueError, TypeError):
                json_ld.append({"_invalid_json_ld": True, "evidence": (script.get_text() or "")[:200]})
        freshness_signals: list[str] = []
        last_modified = response.headers.get("last-modified")
        if last_modified:
            freshness_signals.append(f"HTTP Last-Modified: {last_modified}")
        for meta in soup.find_all("meta"):
            key = str(meta.get("property") or meta.get("name") or "").lower()
            value = str(meta.get("content") or "").strip()
            if value and any(marker in key for marker in ("published_time", "modified_time", "datepublished", "datemodified", "date", "last-modified")):
                freshness_signals.append(f"meta {key}: {value[:100]}")
        for time_node in soup.find_all("time", datetime=True)[:5]:
            freshness_signals.append(f"time element: {str(time_node.get('datetime'))[:100]}")
        for node in soup(["script", "style", "noscript", "svg"]):
            node.decompose()
        text_content = " ".join(soup.stripped_strings)
        return CrawledPage(**empty, title=title,
            meta_description=str(description_tag.get("content", "")).strip() if description_tag else "",
            canonical_url=canonical, h1=[n.get_text(" ", strip=True) for n in soup.find_all("h1")],
            h2=[n.get_text(" ", strip=True) for n in soup.find_all("h2")],
            h3=[n.get_text(" ", strip=True) for n in soup.find_all("h3")],
            image_alts=[image.get("alt") for image in soup.find_all("img")], viewport_present=viewport_present,
            internal_links=sorted(internal), external_links=sorted(external), robots_meta=robots,
            noindex="noindex" in robots.lower(), json_ld=json_ld, text_content=text_content[:100000],
            freshness_signals=freshness_signals[:10])

