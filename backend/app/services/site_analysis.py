from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.agents.analysis import analyze_aeo, analyze_ai_crawler_access, analyze_geo
from app.agents.recommendations import attach_issue_solutions, generate_analysis_suggestions
from app.crawler.engine import WebsiteCrawler
from app.models.documents import CrawledPage, Project
from app.utils.urls import domain_from_url, normalize_url, validate_public_destination


def same_project_host(url: str, project: Project) -> bool:
    host = domain_from_url(url).removeprefix("www.")
    expected = project.domain.removeprefix("www.")
    return host == expected


async def fetch_robots_text(start_url: str) -> str:
    parsed = urlsplit(start_url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    validate_public_destination(robots_url)
    try:
        async with httpx.AsyncClient(timeout=12, trust_env=False, headers={"User-Agent": "SearchlightAudit/1.0"}) as client:
            response = await client.get(robots_url, follow_redirects=False)
        if response.status_code >= 400:
            return ""
        return response.text[:20000]
    except Exception:
        return ""


async def crawl_for_analysis(project: Project, start_url: str, max_pages: int) -> tuple[list[CrawledPage], list[dict[str, str]]]:
    normalized = normalize_url(start_url)
    validate_public_destination(normalized)
    if not same_project_host(normalized, project):
        raise ValueError("Enter a URL on the selected project's website.")
    crawler = WebsiteCrawler(max_pages=max_pages)
    return await crawler.crawl(str(project.id), f"analysis-{uuid.uuid4()}", normalized)


async def run_aeo_analysis(project: Project, url: str | None, max_pages: int) -> dict[str, Any]:
    start = url or project.website_url
    pages, errors = await crawl_for_analysis(project, start, max_pages)
    usable = [page for page in pages if not page.crawl_error]
    analyzed_pages = usable or pages
    result = analyze_aeo(analyzed_pages)
    result.update(await generate_analysis_suggestions("aeo", project, result, analyzed_pages))
    attach_issue_solutions(result)
    result.update({
        "available": True,
        "source": "live_crawl",
        "requested_url": normalize_url(start),
        "crawl_errors": errors[:20],
        "pages": [{"url": page.url, "title": page.title, "status_code": page.status_code} for page in pages],
    })
    return result


async def run_geo_analysis(project: Project, url: str | None, max_pages: int) -> dict[str, Any]:
    start = url or project.website_url
    pages, errors = await crawl_for_analysis(project, start, max_pages)
    usable = [page for page in pages if not page.crawl_error]
    analyzed_pages = usable or pages
    result = analyze_geo(analyzed_pages, project.domain)
    robots = await fetch_robots_text(normalize_url(start))
    crawler_access = analyze_ai_crawler_access(robots) if robots else {
        "robots_txt_checked": False,
        "blocked_agents": [],
        "ai_crawler_access": "robots.txt could not be read",
        "note": "AI crawler access could not be confirmed from robots.txt.",
    }
    if crawler_access.get("blocked_agents"):
        result.setdefault("issues", []).append({
            "title": "robots.txt blocks one or more crawlers",
            "category": "AI crawler accessibility",
            "severity": "High",
            "affected_pages": [normalize_url(start)],
            "explanation": "robots.txt disallows the site root for: " + ", ".join(crawler_access["blocked_agents"]),
            "why_it_matters": "A site-wide block can prevent crawlers from reading public pages.",
            "recommendation": "Allow the crawlers you want to access public pages, and keep private paths disallowed.",
        })
        result["score"] = max(0, int(result.get("score", 0)) - 12)
    result.update(await generate_analysis_suggestions("geo", project, result, analyzed_pages))
    attach_issue_solutions(result)
    result.update({
        "available": True,
        "source": "live_crawl",
        "requested_url": normalize_url(start),
        "crawl_errors": errors[:20],
        "ai_crawler_access": crawler_access,
        "pages": [{"url": page.url, "title": page.title, "status_code": page.status_code} for page in pages],
    })
    return result
