from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from typing import Any
from pymongo.errors import DuplicateKeyError
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from app.agents.ai import ai_manager
from app.core.config import settings
from app.models.documents import (
    AuditIssue, AuditReport, CrawlRun, CrawledPage, GoogleConnection, IndexingIssue, Project,
    ProjectSearchConsole, SEORecommendation, SearchPerformanceSnapshot,
    SitemapRecord, SitemapSubmission, URLInspection,
)
from app.services.google_search_console import (
    GoogleAPIError, READ_SCOPE, WRITE_SCOPE, google_request, site_api_url,
)
from app.utils.urls import domain_from_url, normalize_url, validate_public_destination

logger = logging.getLogger(__name__)


def property_type(site_url: str) -> str:
    return "domain" if site_url.startswith("sc-domain:") else "url_prefix"


def property_contains_url(site_url: str, url: str) -> bool:
    try:
        target = urlsplit(url)
        if target.scheme not in {"http", "https"} or not target.hostname:
            return False
        if site_url.startswith("sc-domain:"):
            domain = site_url.removeprefix("sc-domain:").lower().rstrip(".")
            host = target.hostname.lower().rstrip(".")
            return host == domain or host.endswith("." + domain)
        root = urlsplit(site_url)
        if not root.hostname or target.scheme.lower() != root.scheme.lower() or target.hostname.lower() != root.hostname.lower():
            return False
        if (target.port or (443 if target.scheme == "https" else 80)) != (root.port or (443 if root.scheme == "https" else 80)):
            return False
        return target.path.startswith(root.path or "/")
    except ValueError:
        return False


def project_contains_url(project_url: str, url: str) -> bool:
    try:
        return (urlsplit(project_url).hostname or "").lower().rstrip(".") == (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False


def date_range(period: str, start: date | None = None, end: date | None = None) -> tuple[date, date]:
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    yesterday = today - timedelta(days=1)
    if period == "custom":
        if start is None or end is None:
            raise ValueError("Custom date ranges require start_date and end_date")
        if end >= today:
            end = yesterday
        if start > end:
            raise ValueError("The end date must be today or earlier and on or after the start date")
        return start, end
    days = {"7d": 7, "28d": 28, "3m": 90, "6m": 180}.get(period)
    if not days:
        raise ValueError("Unsupported Search Console date range")
    return yesterday - timedelta(days=days - 1), yesterday


def _rows(response: dict[str, Any], dimensions: list[str]) -> list[dict[str, Any]]:
    result = []
    for row in response.get("rows", []):
        keys = row.get("keys", [])
        item = {key: keys[index] for index, key in enumerate(dimensions) if index < len(keys)}
        item.update({field: row.get(field, 0) if row.get(field) is not None else 0
                     for field in ("clicks", "impressions", "ctr", "position")})
        result.append(item)
    return result


async def sync_performance(user_id: str, project: Project, connection: GoogleConnection,
                           association: ProjectSearchConsole, start: date, end: date,
                           *, force: bool = False) -> SearchPerformanceSnapshot:
    cached = await SearchPerformanceSnapshot.find_one(
        SearchPerformanceSnapshot.user_id == user_id,
        SearchPerformanceSnapshot.project_id == str(project.id),
        SearchPerformanceSnapshot.site_url == association.site_url,
        SearchPerformanceSnapshot.start_date == start.isoformat(),
        SearchPerformanceSnapshot.end_date == end.isoformat(),
    )
    cached_synced_at = cached.synced_at if cached and cached.synced_at.tzinfo else (
        cached.synced_at.replace(tzinfo=timezone.utc) if cached else None)
    if cached and not force and cached_synced_at > datetime.now(timezone.utc) - timedelta(hours=6):
        return cached

    async def query(dimensions: list[str], limit: int = 1000) -> dict[str, Any]:
        return await google_request(connection, "POST", site_api_url(association.site_url, "searchAnalytics/query"),
                                    body={"startDate": start.isoformat(), "endDate": end.isoformat(),
                                          "dimensions": dimensions, "rowLimit": limit, "startRow": 0,
                                          "dataState": "final"})

    # The Search Analytics API returns top rows and can omit data. Each dimension is
    # queried independently so its rows are never misrepresented as a complete census.
    # Search Console has per-user/property quotas. Running seven large queries
    # concurrently makes transient 429/5xx failures much more likely and used
    # to surface as a generic 502 in the dashboard. Keep the requests bounded
    # and deterministic; each response is still real Google data.
    aggregate = await query([])
    trend = await query(["date"], 1000)
    queries = await query(["query"], 1000)
    pages = await query(["page"], 1000)
    countries = await query(["country"], 300)
    devices = await query(["device"], 20)
    query_pages = await query(["query", "page"], 1000)
    totals = (_rows(aggregate, [])[0] if _rows(aggregate, []) else
              {"clicks": 0, "impressions": 0, "ctr": 0, "position": 0})
    trend_rows = _rows(trend, ["date"])
    actual_dates = [item["date"] for item in trend_rows if item.get("date")]
    data = {
        "totals": totals,
        "trend": trend_rows,
        "queries": _rows(queries, ["query"]),
        "pages": _rows(pages, ["page"]),
        "countries": _rows(countries, ["country"]),
        "devices": _rows(devices, ["device"]),
        "query_pages": _rows(query_pages, ["query", "page"]),
        "metadata": {"incomplete": False, "limited_rows": True,
                     "note": "Search Console may omit anonymized and lower-ranked rows. Results contain the rows Google returned."},
    }
<<<<<<< HEAD
    synced_at = datetime.now(timezone.utc)
    snapshot_filter = {"user_id": user_id, "project_id": str(project.id),
                       "start_date": start.isoformat(), "end_date": end.isoformat()}
    snapshot_values = {
        "connection_id": str(connection.id), "site_url": association.site_url,
        "requested_start_date": start.isoformat(), "requested_end_date": end.isoformat(),
        "actual_start_date": min(actual_dates) if actual_dates else None,
        "actual_end_date": max(actual_dates) if actual_dates else None,
        "synced_at": synced_at, "data": data,
    }
    # The compound unique index is the identity. Atomic upsert avoids the
    # find-then-insert race when API and Celery syncs overlap.
    collection = SearchPerformanceSnapshot.get_pymongo_collection()
    await collection.update_one(snapshot_filter, {"$set": snapshot_values,
                                                   "$setOnInsert": {"user_id": user_id,
                                                                     "project_id": str(project.id),
                                                                     "start_date": start.isoformat(),
                                                                     "end_date": end.isoformat()}}, upsert=True)
    snapshot = await SearchPerformanceSnapshot.find_one(*[
        getattr(SearchPerformanceSnapshot, key) == value for key, value in snapshot_filter.items()
    ])
    if not snapshot:
        raise RuntimeError("Performance snapshot upsert completed without a readable snapshot")
=======
    snapshot = cached or SearchPerformanceSnapshot(
        user_id=user_id, project_id=str(project.id), connection_id=str(connection.id),
        site_url=association.site_url, start_date=start.isoformat(), end_date=end.isoformat(),
        requested_start_date=start.isoformat(), requested_end_date=end.isoformat(),
    )
    snapshot.data = data
    snapshot.actual_start_date = min(actual_dates) if actual_dates else None
    snapshot.actual_end_date = max(actual_dates) if actual_dates else None
    snapshot.synced_at = datetime.now(timezone.utc)
    snapshot.connection_id = str(connection.id)
    snapshot.site_url = association.site_url
    if cached:
        await snapshot.save()
    else:
        try:
            await snapshot.insert()
        except DuplicateKeyError:
            # The page can request the same date range concurrently (summary,
            # trend and table views). Another request may win the unique
            # snapshot insert between our initial lookup and this insert.
            # Reuse that canonical snapshot instead of turning a harmless race
            # into a 502 response.
            existing = await SearchPerformanceSnapshot.find_one(
                SearchPerformanceSnapshot.user_id == user_id,
                SearchPerformanceSnapshot.project_id == str(project.id),
                SearchPerformanceSnapshot.site_url == association.site_url,
                SearchPerformanceSnapshot.start_date == start.isoformat(),
                SearchPerformanceSnapshot.end_date == end.isoformat(),
            )
            if not existing:
                raise
            snapshot = existing
>>>>>>> 7ee7e3073816b6842b2ed07626c8b324dd4aa4c8
    association.last_successful_sync = datetime.now(timezone.utc)
    association.updated_at = association.last_successful_sync
    await association.save()
    return snapshot


def map_inspection(result: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    index = result.get("indexStatusResult") or {}
    verdict = str(index.get("verdict") or "VERDICT_UNSPECIFIED").upper()
    coverage = str(index.get("coverageState") or "")
    robots = str(index.get("robotsTxtState") or "").upper()
    indexing = str(index.get("indexingState") or "").upper()
    text = coverage.lower()
    if robots == "DISALLOWED" or "blocked by robots" in text:
        status = "Blocked by robots.txt"
    elif indexing in {"BLOCKED_BY_META_TAG", "BLOCKED_BY_HTTP_HEADER"} or "noindex" in text:
        status = "Excluded by noindex"
    elif "duplicate" in text or "canonical" in text:
        status = "Duplicate or canonical-related issue"
    elif "crawled - currently not indexed" in text:
        status = "Crawled – Currently Not Indexed"
    elif "discovered - currently not indexed" in text:
        status = "Discovered – Currently Not Indexed"
    elif verdict == "PASS":
        status = "Indexed"
    elif verdict == "FAIL":
        status = "Not Indexed"
    else:
        status = "Unknown or inspection unavailable"
    return status, index


async def inspect_url(user_id: str, project: Project, connection: GoogleConnection,
                      association: ProjectSearchConsole, url: str, *, force: bool = False) -> URLInspection:
    normalized = normalize_url(url)
    if (not property_contains_url(association.site_url, normalized)
            or not property_contains_url(association.site_url, project.website_url)
            or not project_contains_url(project.website_url, normalized)):
        raise ValueError("The URL must be inside both the selected Search Console property and this project website")
    validate_public_destination(normalized)
    previous = await URLInspection.find(URLInspection.user_id == user_id,
                                        URLInspection.project_id == str(project.id),
                                        URLInspection.url == normalized).sort("-inspected_at").first_or_none()
    if previous and not force and previous.inspected_at > datetime.now(timezone.utc) - timedelta(hours=24):
        return previous
    response = await google_request(connection, "POST", "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",
                                    body={"inspectionUrl": normalized, "siteUrl": association.site_url, "languageCode": "en-US"},
                                    inspection_site=association.site_url)
    inspection = response.get("inspectionResult") or {}
    status, index = map_inspection(inspection)
    record = URLInspection(user_id=user_id, project_id=str(project.id), site_url=association.site_url,
                           url=normalized, status=status, verdict=str(index.get("verdict") or "VERDICT_UNSPECIFIED"),
                           coverage_state=str(index.get("coverageState") or ""), inspection_result=inspection)
    await record.insert()
    return record


def inspection_out(item: URLInspection) -> dict[str, Any]:
    index = item.inspection_result.get("indexStatusResult", item.inspection_result)
    return {"id": str(item.id), "url": item.url, "status": item.status, "verdict": item.verdict,
            "coverage_state": item.coverage_state, "last_crawl_time": index.get("lastCrawlTime"),
            "crawled_as": index.get("crawledAs"), "google_canonical": index.get("googleCanonical"),
            "user_canonical": index.get("userCanonical"), "robots_txt_state": index.get("robotsTxtState"),
            "indexing_state": index.get("indexingState"), "page_fetch_state": index.get("pageFetchState"),
            "sitemaps": index.get("sitemap", []), "referring_urls": index.get("referringUrls", []),
            "rich_results_result": item.inspection_result.get("richResultsResult"),
            "mobile_usability_result": item.inspection_result.get("mobileUsabilityResult"),
            "inspected_at": item.inspected_at}


async def _get_public_text(url: str, max_bytes: int = 5_000_000) -> tuple[int, str, str]:
    current = url
    async with httpx.AsyncClient(timeout=settings.google_api_timeout, trust_env=False, follow_redirects=False,
                                 headers={"User-Agent": settings.crawler_user_agent}) as client:
        for _ in range(4):
            validate_public_destination(current)
            async with client.stream("GET", current) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location:
                        return response.status_code, "", current
                    current = normalize_url(location, str(response.url))
                    continue
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        return response.status_code, "", str(response.url)
                text = bytes(body).decode(response.encoding or "utf-8", errors="replace")
                return response.status_code, text, str(response.url)
    return 310, "", current


def parse_sitemap_xml(content: str) -> tuple[list[str], bool]:
    if not content or len(content.encode("utf-8", "ignore")) > 5_000_000:
        raise ValueError("Sitemap is empty or exceeds the 5 MB validation limit")
    if "<!doctype" in content.lower() or "<!entity" in content.lower():
        raise ValueError("Sitemap XML cannot contain a document type or entity declaration")
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ValueError("Sitemap XML is malformed") from exc
    kind = root.tag.rsplit("}", 1)[-1].lower()
    if kind not in {"urlset", "sitemapindex"}:
        raise ValueError("XML root must be urlset or sitemapindex")
    tag = "loc"
    values = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1].lower() == tag and node.text and node.text.strip():
            values.append(node.text.strip())
    return values, kind == "sitemapindex"


async def discover_sitemaps(project: Project, site_url: str) -> list[str]:
    parts = urlsplit(project.website_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    found: list[str] = []
    status, text, _ = await _get_public_text(origin + "/robots.txt", 1_000_000)
    if 200 <= status < 300:
        for line in text.splitlines():
            if line.lower().startswith("sitemap:"):
                candidate = line.split(":", 1)[1].strip()
                try:
                    candidate = normalize_url(candidate)
                    if property_contains_url(site_url, candidate):
                        found.append(candidate)
                except ValueError:
                    continue
    standard = origin + "/sitemap.xml"
    if standard not in found:
        found.append(standard)
    return list(dict.fromkeys(found))


async def sync_sitemaps(user_id: str, project: Project, connection: GoogleConnection,
                        association: ProjectSearchConsole) -> list[SitemapRecord]:
    google_data = await google_request(connection, "GET", site_api_url(association.site_url, "sitemaps"))
    entries: dict[str, dict[str, Any]] = {}
    for item in google_data.get("sitemap", []):
        loc = item.get("path")
        if isinstance(loc, str):
            entries[loc] = item
    for url in await discover_sitemaps(project, association.site_url):
        entries.setdefault(url, {})
    processed: dict[str, dict[str, Any]] = {}
    request_budget = 100
    visiting: set[str] = set()

    async def inspect_sitemap(url: str, google_info: dict[str, Any] | None = None, depth: int = 0) -> dict[str, Any]:
        nonlocal request_budget
        if url in processed:
            return processed[url]
        if url in visiting:
            return {"status": "error", "metadata": {}, "urls": []}
        visiting.add(url)
        google_info = google_info or {}
        is_google = bool(google_info)
        base_status = ("pending" if google_info.get("isPending") else "submitted") if is_google else "discovered"
        metadata: dict[str, Any] = {"google": google_info, "validation": {"checked": False}}
        if request_budget <= 0:
            outcome = {"status": base_status, "metadata": metadata, "urls": []}
            visiting.discard(url)
            processed[url] = outcome
            return outcome
        request_budget -= 1
        try:
            if not property_contains_url(association.site_url, url):
                raise ValueError("Sitemap is outside the selected Search Console property")
            http_status, content, resolved = await _get_public_text(url)
            if not property_contains_url(association.site_url, resolved):
                raise ValueError("The sitemap redirects outside the selected Search Console property")
            if not 200 <= http_status < 300:
                raise ValueError(f"Sitemap returned HTTP {http_status}")
            locations, is_index = parse_sitemap_xml(content)
            valid_locations = [item for item in locations if property_contains_url(association.site_url, item)]
            invalid_count = len(locations) - len(valid_locations)
            page_urls = [] if is_index else valid_locations
            child_sitemaps = valid_locations if is_index else []
            if is_index and depth < 2:
                for child in child_sitemaps[:50]:
                    child_result = await inspect_sitemap(child, entries.get(child), depth + 1)
                    page_urls.extend(child_result.get("urls", []))
            metadata["validation"] = {"checked": True, "http_status": http_status, "valid": invalid_count == 0,
                                       "is_index": is_index, "location_count": len(locations),
                                       "outside_property_count": invalid_count,
                                       "child_sitemaps": child_sitemaps[:100], "urls": list(dict.fromkeys(page_urls))[:5000]}
            status = "error" if invalid_count else (base_status if is_google else "valid")
            errors = google_info.get("errors")
            if isinstance(errors, (int, float)) and errors > 0:
                status = "google_error"
            outcome = {"status": status, "metadata": metadata, "urls": metadata["validation"]["urls"]}
        except (ValueError, httpx.HTTPError) as exc:
            metadata["validation"] = {"checked": True, "valid": False, "error": str(exc)[:300]}
            outcome = {"status": "error", "metadata": metadata, "urls": []}
        visiting.discard(url)
        processed[url] = outcome
        return outcome

    for url, google_info in list(entries.items())[:100]:
        await inspect_sitemap(url, google_info)

    records: list[SitemapRecord] = []
    for url, outcome in processed.items():
        google_info = outcome["metadata"].get("google", {})
        is_google = bool(google_info)
        status = outcome["status"]
        metadata = outcome["metadata"]
        record = await SitemapRecord.find_one(SitemapRecord.user_id == user_id,
                                              SitemapRecord.project_id == str(project.id),
                                              SitemapRecord.sitemap_url == url)
        if record:
            record.source = "google" if is_google else "discovered"
            record.status = status
            record.metadata = metadata
            record.checked_at = datetime.now(timezone.utc)
            await record.save()
        else:
            record = SitemapRecord(user_id=user_id, project_id=str(project.id), site_url=association.site_url,
                                   sitemap_url=url, source="google" if is_google else "discovered",
                                   status=status, metadata=metadata)
            await record.insert()
        records.append(record)
    return records


async def validate_sitemap_for_submit(site_url: str, sitemap_url: str) -> dict[str, Any]:
    normalized = normalize_url(sitemap_url)
    if not property_contains_url(site_url, normalized):
        raise ValueError("Sitemap URL must be within the selected Search Console property")
    status, content, resolved = await _get_public_text(normalized)
    if not property_contains_url(site_url, resolved):
        raise ValueError("Sitemap redirects outside the selected Search Console property")
    if not 200 <= status < 300:
        raise ValueError(f"Sitemap returned HTTP {status}")
    locations, is_index = parse_sitemap_xml(content)
    outside = [location for location in locations if not property_contains_url(site_url, location)]
    if outside:
        raise ValueError("Sitemap contains URLs outside the selected Search Console property")
    return {"url": normalized, "http_status": status, "is_index": is_index, "location_count": len(locations)}


class RecommendationDraft(BaseModel):
    title: str = Field(min_length=4, max_length=180)
    evidence_ids: list[str] = Field(min_length=1, max_length=5)
    expected_benefit: str = Field(min_length=4, max_length=400)
    priority: str = Field(pattern="^(High|Medium|Low)$")
    affected_urls: list[str] = Field(default_factory=list, max_length=10)
    suggested_action: str = Field(min_length=5, max_length=1200)
    automatable: bool = False


async def generate_recommendations(user_id: str, project: Project, snapshot: SearchPerformanceSnapshot | None,
                                   inspections: list[URLInspection], issues: list[IndexingIssue]) -> list[SEORecommendation]:
    evidence: dict[str, dict[str, Any]] = {}
    urls: set[str] = set()
    if snapshot:
        for row in snapshot.data.get("pages", [])[:30]:
            url = row.get("page")
            if not url:
                continue
            key = f"page_{len(evidence) + 1}"
            evidence[key] = {"kind": "Google-reported page metrics", "url": url,
                             "clicks": row.get("clicks"), "impressions": row.get("impressions"),
                             "ctr": row.get("ctr"), "position": row.get("position")}
            urls.add(url)
        for row in snapshot.data.get("queries", [])[:30]:
            key = f"query_{len(evidence) + 1}"
            evidence[key] = {"kind": "Google-reported query metrics", "query": row.get("query"),
                             "clicks": row.get("clicks"), "impressions": row.get("impressions"),
                             "ctr": row.get("ctr"), "position": row.get("position")}
    for issue in issues[:30]:
        key = f"issue_{len(evidence) + 1}"
        evidence[key] = {"kind": "Indexing issue record", "url": issue.url, "title": issue.title,
                         "severity": issue.severity, "evidence": issue.evidence}
        urls.add(issue.url)
    for report in inspections[:20]:
        if report.status in {"Indexed", "Unknown or inspection unavailable"}:
            continue
        key = f"inspection_{len(evidence) + 1}"
        evidence[key] = {"kind": "Google URL Inspection result", "url": report.url,
                         "status": report.status, "coverage_state": report.coverage_state}
        urls.add(report.url)
    latest_crawl = await CrawlRun.find(CrawlRun.project_id == str(project.id), CrawlRun.status == "completed").sort("-completed_at").first_or_none()
    crawl_pages = (await CrawledPage.find(CrawledPage.project_id == str(project.id),
                                          CrawledPage.crawl_id == str(latest_crawl.id)).sort("-crawled_at").limit(100).to_list()) if latest_crawl else []
    latest_pages: dict[str, CrawledPage] = {}
    for page in crawl_pages:
        latest_pages.setdefault(page.url, page)
    for page in list(latest_pages.values())[:20]:
        key = f"crawl_{len(evidence) + 1}"
        evidence[key] = {"kind": "Latest website crawl", "url": page.url, "http_status": page.status_code,
                         "title": page.title, "meta_description": page.meta_description,
                         "canonical_url": page.canonical_url, "noindex": page.noindex,
                         "internal_link_count": len(page.internal_links), "crawl_error": page.crawl_error or None}
        urls.add(page.url)
    latest_report = await AuditReport.find(AuditReport.project_id == str(project.id),
                                           AuditReport.status == "completed").sort("-created_at").first_or_none()
    if latest_report:
        audit_rows = await AuditIssue.find(AuditIssue.audit_id == str(latest_report.id)).limit(30).to_list()
        for row in audit_rows:
            key = f"seo_audit_{len(evidence) + 1}"
            evidence[key] = {"kind": "Existing SEO audit finding", "url": row.affected_url,
                             "title": row.title, "severity": row.severity, "rule": row.rule,
                             "evidence": row.evidence, "recommendation": row.recommendation}
            if row.affected_url:
                urls.add(row.affected_url)
        for category, report_data in (("AEO", latest_report.aeo), ("GEO", latest_report.geo)):
            if report_data:
                key = f"{category.lower()}_{len(evidence) + 1}"
                evidence[key] = {"kind": f"Existing {category} audit summary", "report_created_at": latest_report.created_at.isoformat(),
                                 "signals": {name: value[:10] if isinstance(value, list) else value
                                             for name, value in list(report_data.items())[:20]}}
    from app.models.documents import KeywordResearch
    research_runs = await KeywordResearch.find(KeywordResearch.project_id == str(project.id)).sort("-created_at").limit(3).to_list()
    for run in research_runs:
        for idea in run.suggestions[:10]:
            keyword = idea.get("keyword")
            if not keyword:
                continue
            key = f"keyword_{len(evidence) + 1}"
            evidence[key] = {"kind": "Existing keyword research suggestion", "keyword": keyword,
                             "intent": idea.get("intent"), "content_topic": idea.get("content_topic"),
                             "metrics_verified": run.metrics_verified}
    if not evidence:
        return []
    prompt = ("Create up to five practical SEO recommendations from the supplied evidence only. "
              "Use only evidence_ids present in the evidence object; do not repeat or infer metrics. "
              "Treat expected benefit as a hypothesis and never promise ranking gains. "
              "Return JSON with a recommendations array; each item follows the requested schema.\nEVIDENCE:\n" +
              json.dumps(evidence, ensure_ascii=False))
    class RecommendationsPayload(BaseModel):
        recommendations: list[RecommendationDraft] = Field(default_factory=list, max_length=5)
    generated = await ai_manager.generate(
        "You are an SEO analyst. Search Console values are Google-reported facts; suggested actions and benefit are hypotheses. Do not invent facts.",
        prompt, RecommendationsPayload,
    )
    items: list[SEORecommendation] = []
    for draft in generated.content.get("recommendations", []):
        ids = [item for item in draft.get("evidence_ids", []) if item in evidence]
        if not ids:
            continue
        supported_urls = list(dict.fromkeys(evidence[item].get("url") for item in ids if evidence[item].get("url")))
        allowed_urls = [url for url in draft.get("affected_urls", []) if url in urls]
        affected = list(dict.fromkeys([*supported_urls, *allowed_urls]))[:10]
        item = SEORecommendation(user_id=user_id, project_id=str(project.id), title=draft["title"],
                                 evidence=[{"id": key, **evidence[key]} for key in ids],
                                 expected_benefit="AI hypothesis: " + draft["expected_benefit"],
                                 priority=draft["priority"], affected_urls=affected,
                                 suggested_action=draft["suggested_action"], automatable=bool(draft["automatable"]), source="ai")
        await item.insert()
        items.append(item)
    return items


async def detect_indexing_issues(user_id: str, project: Project, association: ProjectSearchConsole) -> list[IndexingIssue]:
    crawl = await CrawlRun.find(CrawlRun.project_id == str(project.id), CrawlRun.status == "completed").sort("-completed_at").first_or_none()
    pages = (await CrawledPage.find(CrawledPage.project_id == str(project.id), CrawledPage.crawl_id == str(crawl.id))
             .sort("-crawled_at").limit(1000).to_list()) if crawl else []
    latest_pages: dict[str, CrawledPage] = {}
    for page in pages:
        latest_pages.setdefault(page.url, page)
    inspections = await URLInspection.find(URLInspection.user_id == user_id,
                                           URLInspection.project_id == str(project.id)).sort("-inspected_at").limit(1000).to_list()
    latest_inspections: dict[str, URLInspection] = {}
    for item in inspections:
        latest_inspections.setdefault(item.url, item)
    records = await SitemapRecord.find(SitemapRecord.user_id == user_id, SitemapRecord.project_id == str(project.id)).to_list()
    sitemap_urls = {url for record in records for url in record.metadata.get("validation", {}).get("urls", [])}
    findings: list[dict[str, Any]] = []

    for url, item in latest_inspections.items():
        if item.status == "Indexed":
            continue
        page = latest_pages.get(url)
        index = item.inspection_result.get("indexStatusResult", item.inspection_result)
        evidence = {"google_status": item.status, "coverage_state": item.coverage_state,
                    "robots_txt_state": index.get("robotsTxtState"), "indexing_state": index.get("indexingState"),
                    "page_fetch_state": index.get("pageFetchState"), "last_crawl_time": index.get("lastCrawlTime"),
                    "crawl_status_code": page.status_code if page else None, "crawl_error": page.crawl_error if page else None}
        findings.append({"url": url, "rule": "gsc_not_indexed", "title": item.status,
                         "severity": "High" if item.status not in {"Unknown or inspection unavailable"} else "Informational",
                         "evidence": evidence, "cause": item.coverage_state or item.status,
                         "recommendation": "Review the Google inspection details with the current crawl signals and correct the reported blocking, fetch, or canonical issue before requesting another inspection."})
        if "soft 404" in item.coverage_state.lower():
            findings.append({"url": url, "rule": "soft_404", "title": "Google reports a Soft 404",
                             "severity": "High", "evidence": {"coverage_state": item.coverage_state},
                             "cause": "Google considers the page content or response similar to a not-found page.",
                             "recommendation": "Return a genuine not-found response for removed content, or provide useful page content and a successful response if the URL should remain available."})

    for url, page in latest_pages.items():
        if page.noindex and url in sitemap_urls:
            findings.append({"url": url, "rule": "noindex_in_sitemap", "title": "Noindex page appears in a sitemap",
                             "severity": "High", "evidence": {"noindex": page.noindex, "sitemap_included": True},
                             "cause": "The crawler found a noindex directive on a URL listed in the sitemap.",
                             "recommendation": "Remove this URL from the sitemap or remove the noindex directive if the page should be indexed."})
        if page.status_code and page.status_code >= 400:
            findings.append({"url": url, "rule": "crawl_http_error", "title": "Crawled page returned an HTTP error",
                             "severity": "High", "evidence": {"http_status": page.status_code, "crawl_error": page.crawl_error},
                             "cause": page.crawl_error or f"The crawler received HTTP {page.status_code}.",
                             "recommendation": "Restore the page or update internal links and sitemap entries to the intended destination."})
        if page.canonical_url and page.canonical_url.rstrip("/") != url.rstrip("/"):
            google = latest_inspections.get(url)
            google_canonical = (google.inspection_result.get("indexStatusResult", {}).get("googleCanonical") if google else None)
            findings.append({"url": url, "rule": "canonical_mismatch", "title": "Canonical URL points to a different page",
                             "severity": "Medium", "evidence": {"user_declared_canonical": page.canonical_url,
                                                                    "google_selected_canonical": google_canonical},
                             "cause": "The current crawl found a canonical URL different from the crawled URL.",
                             "recommendation": "Confirm that the canonical target is intentional and consistent with internal links and sitemap URLs."})
        if page.redirect_chain:
            findings.append({"url": url, "rule": "redirect_chain", "title": "Page uses a redirect chain",
                             "severity": "Medium", "evidence": {"redirect_chain": page.redirect_chain, "final_url": page.final_url},
                             "cause": "The crawl followed one or more redirects before reaching the page.",
                             "recommendation": "Update internal links and sitemap entries to point directly to the final canonical URL."})
        if not page.noindex and page.status_code and 200 <= page.status_code < 300 and sitemap_urls and url not in sitemap_urls and page.internal_links:
            findings.append({"url": url, "rule": "missing_from_sitemap", "title": "Crawled page is missing from the sitemap",
                             "severity": "Medium", "evidence": {"http_status": page.status_code, "internal_link_count": len(page.internal_links),
                                                                    "validated_sitemap_count": len(sitemap_urls)},
                             "cause": "The page is crawlable and linked internally but was not present in the validated sitemap URLs.",
                             "recommendation": "Add the canonical page URL to the sitemap if it is an important indexable page."})
        if not page.canonical_url:
            findings.append({"url": url, "rule": "missing_canonical", "title": "No canonical URL was found by the crawler",
                             "severity": "Low", "evidence": {"canonical_url": page.canonical_url},
                             "cause": "The current crawl did not find a rel=canonical link for this URL.",
                             "recommendation": "Review whether the page needs a canonical link and add one only when its preferred URL is clear."})

    canonical_groups: dict[str, list[str]] = {}
    by_url = latest_pages
    for page in latest_pages.values():
        if page.canonical_url:
            canonical_groups.setdefault(page.canonical_url.rstrip("/"), []).append(page.url)
    for canonical, members in canonical_groups.items():
        if len(members) > 1:
            for url in members:
                findings.append({"url": url, "rule": "duplicate_canonical", "title": "Several pages declare the same canonical URL",
                                 "severity": "Medium", "evidence": {"canonical_url": canonical, "affected_urls": members[:20]},
                                 "cause": "The crawl found multiple URLs with the same canonical destination.",
                                 "recommendation": "Confirm that these pages are intentional duplicates; otherwise set a self-referencing canonical on each distinct page."})
    for page in latest_pages.values():
        for target_url in page.internal_links:
            target = by_url.get(target_url)
            if target and target.status_code and target.status_code >= 400:
                findings.append({"url": page.url, "rule": "broken_internal_link", "title": "Internal link points to an HTTP error",
                                 "severity": "High", "evidence": {"target_url": target_url, "http_status": target.status_code},
                                 "cause": "The latest crawl found an internal link whose destination returned an HTTP error.",
                                 "recommendation": "Repair the destination or update the link to a valid page."})

    if crawl:
        for error in crawl.errors:
            if error.get("kind") == "robots_disallowed" and error.get("url"):
                findings.append({"url": error["url"], "rule": "robots_blocked", "title": "URL is blocked by robots.txt",
                                 "severity": "High", "evidence": {"crawl_error": error.get("error")},
                                 "cause": "The crawler's robots.txt parser disallowed this URL.",
                                 "recommendation": "Review the matching robots.txt rule if Google should be allowed to crawl this page."})

    report = await AuditReport.find(AuditReport.project_id == str(project.id), AuditReport.status == "completed").sort("-created_at").first_or_none()
    if report:
        relevant = {"http_status", "redirect_chain", "broken_internal_link", "canonical_missing", "canonical_duplicate", "noindex", "robots_txt", "sitemap"}
        for audit in await AuditIssue.find(AuditIssue.audit_id == str(report.id)).to_list():
            if audit.rule not in relevant:
                continue
            mapped = {"http_status": "crawl_http_error", "canonical_missing": "missing_canonical",
                      "canonical_duplicate": "duplicate_canonical", "noindex": "noindex_directive",
                      "robots_txt": "robots_status", "sitemap": "sitemap_status"}.get(audit.rule, audit.rule)
            evidence = {"audit_id": str(report.id), "rule": audit.rule, "evidence": audit.evidence}
            if not any(item["url"] == audit.affected_url and item["rule"] == mapped for item in findings):
                findings.append({"url": audit.affected_url or project.website_url, "rule": mapped,
                                 "title": audit.title, "severity": audit.severity, "evidence": evidence,
                                 "cause": audit.description, "recommendation": audit.recommendation})

    active_keys = {(item["url"], item["rule"]) for item in findings}
    existing_open = await IndexingIssue.find(IndexingIssue.user_id == user_id,
                                             IndexingIssue.project_id == str(project.id),
                                             IndexingIssue.status == "open").to_list()
    for existing in existing_open:
        if (existing.url, existing.rule) not in active_keys:
            existing.status = "resolved"
            existing.updated_at = existing.last_checked_at = datetime.now(timezone.utc)
            await existing.save()

    for item in findings:
        existing = await IndexingIssue.find_one(IndexingIssue.user_id == user_id,
                                                IndexingIssue.project_id == str(project.id),
                                                IndexingIssue.url == item["url"], IndexingIssue.rule == item["rule"])
        if existing:
            existing.title = item["title"]
            existing.severity = item["severity"]
            existing.evidence = item["evidence"]
            existing.probable_cause = item["cause"]
            existing.recommendation = item["recommendation"]
            existing.status = "open"
            existing.last_checked_at = existing.updated_at = datetime.now(timezone.utc)
            await existing.save()
            continue
        existing = IndexingIssue(user_id=user_id, project_id=str(project.id), url=item["url"], rule=item["rule"],
                                 title=item["title"], severity=item["severity"], evidence=item["evidence"],
                                 probable_cause=item["cause"], recommendation=item["recommendation"],
                                 code_fix_possible=item["rule"] in {"canonical_mismatch", "noindex_in_sitemap", "missing_from_sitemap",
                                                                     "missing_canonical", "duplicate_canonical", "noindex_directive",
                                                                     "robots_blocked", "broken_internal_link"})
        await existing.insert()
    return await IndexingIssue.find(IndexingIssue.user_id == user_id,
                                    IndexingIssue.project_id == str(project.id),
                                    IndexingIssue.status == "open").sort("-last_checked_at").limit(500).to_list()
