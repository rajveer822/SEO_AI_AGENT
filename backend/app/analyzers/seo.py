from collections import Counter
from datetime import datetime, timezone
from typing import Any
from app.models.documents import CrawledPage


def issue(title: str, description: str, severity: str, url: str, evidence: str, recommendation: str, rule: str) -> dict[str, Any]:
    return {"title": title, "description": description, "severity": severity, "affected_url": url,
            "evidence": evidence, "recommendation": recommendation, "rule": rule,
            "detected_at": datetime.now(timezone.utc).isoformat()}


def analyze_seo(pages: list[CrawledPage], robots_problem: str = "", sitemap_problem: str = "") -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    titles = Counter(p.title.strip().lower() for p in pages if p.title.strip())
    descriptions = Counter(p.meta_description.strip().lower() for p in pages if p.meta_description.strip())
    canonicals = Counter(p.canonical_url.strip() for p in pages if p.canonical_url.strip())
    for page in pages:
        url = page.url
        add = found.append
        if page.crawl_error:
            add(issue("Page could not be crawled", "The crawler could not retrieve page content.", "High", url,
                      page.crawl_error, "Check that the URL is available to visitors and that server rules allow respectful crawling.", "crawl_request"))
            continue
        if page.status_code is not None and page.status_code >= 400:
            add(issue("HTTP error page", "This URL returned an error response.", "High", url,
                      f"HTTP status {page.status_code}", "Fix the response or update internal links to a valid destination.", "http_status"))
        if len(page.redirect_chain) > 1:
            add(issue("Redirect chain", "The URL passed through multiple redirects before reaching its destination.", "Medium", url,
                      "Redirect hops: " + " → ".join(page.redirect_chain), "Update links and redirects to point directly to the final URL.", "redirect_chain"))
        title = page.title.strip()
        if not title:
            add(issue("Missing title tag", "Search engines and browsers have no page title from this document.", "High", url,
                      "No <title> element was found.", "Add a distinct title that accurately describes the page.", "title_missing"))
        else:
            if titles[title.lower()] > 1:
                add(issue("Duplicate title", "The same title appears on multiple crawled pages.", "Medium", url,
                          f"Title appears {titles[title.lower()]} times: {title}", "Write a unique title for this page.", "title_duplicate"))
            if len(title) < 20:
                add(issue("Short title tag", "The title is unusually short and may not explain the page topic.", "Low", url,
                          f"Title has {len(title)} characters.", "Add enough specific wording to identify the page clearly.", "title_length_short"))
            elif len(title) > 60:
                add(issue("Long title tag", "The title is longer than a typical search result display.", "Low", url,
                          f"Title has {len(title)} characters.", "Consider shortening it while preserving the page topic.", "title_length_long"))
        desc = page.meta_description.strip()
        if not desc:
            add(issue("Missing meta description", "No meta description was extracted for this page.", "Medium", url,
                      "No meta description meta tag was found.", "Add a concise summary that matches the page content.", "description_missing"))
        else:
            if descriptions[desc.lower()] > 1:
                add(issue("Duplicate meta description", "The same description appears on multiple crawled pages.", "Low", url,
                          f"Description appears {descriptions[desc.lower()]} times.", "Write a distinct summary for this page.", "description_duplicate"))
            if len(desc) < 70:
                add(issue("Short meta description", "The description may not provide enough context in search results.", "Informational", url,
                          f"Description has {len(desc)} characters.", "Expand the summary with useful page-specific information.", "description_length_short"))
            elif len(desc) > 160:
                add(issue("Long meta description", "The description may be truncated in search results.", "Low", url,
                          f"Description has {len(desc)} characters.", "Consider a more concise summary.", "description_length_long"))
        if not page.h1:
            add(issue("Missing H1 heading", "No H1 heading was found in the page content.", "Medium", url,
                      "The document contains zero H1 elements.", "Add one descriptive main heading.", "h1_missing"))
        elif len(page.h1) > 1:
            add(issue("Multiple H1 headings", "Multiple H1 headings were found and should be reviewed for page structure.", "Informational", url,
                      f"Found {len(page.h1)} H1 headings: {page.h1[:5]}", "Confirm one heading represents the primary topic and the hierarchy remains clear.", "h1_multiple"))
        heading_levels = [(1, page.h1), (2, page.h2), (3, page.h3)]
        previous = 0
        for level, values in heading_levels:
            if values and previous and level > previous + 1:
                add(issue("Heading hierarchy gap", "Heading levels skip a level in the extracted document outline.", "Low", url,
                          f"Heading level {previous} is followed by level {level}.", "Use heading levels in a logical order where possible.", "heading_hierarchy"))
            if values:
                previous = level
        missing_alt = sum(1 for value in page.image_alts if not value or not value.strip())
        if missing_alt:
            add(issue("Images missing alt text", "Some images do not have a non-empty alt attribute.", "Medium", url,
                      f"{missing_alt} of {len(page.image_alts)} images have missing or empty alt text.", "Add concise alt text to informative images; use empty alt for decorative images.", "image_alt_missing"))
        for link in page.internal_links:
            target = next((item for item in pages if item.url == link), None)
            if target and target.status_code is not None and target.status_code >= 400:
                add(issue("Broken internal link", "An internal link points to a page that returned an HTTP error.", "High", url,
                          f"{link} returned HTTP {target.status_code}.", "Repair the destination or update this link.", "broken_internal_link"))
        if not page.canonical_url:
            add(issue("Missing canonical tag", "No canonical link was found in the page head.", "Low", url,
                      "No <link rel=canonical> was found.", "Add a canonical URL when this page has a preferred indexable URL.", "canonical_missing"))
        elif canonicals[page.canonical_url] > 1:
            add(issue("Duplicate canonical URL", "Several pages declare the same canonical destination.", "Medium", url,
                      f"Canonical {page.canonical_url} is used by {canonicals[page.canonical_url]} pages.", "Review whether those pages should consolidate or have distinct canonical URLs.", "canonical_duplicate"))
        if page.noindex:
            add(issue("Noindex directive", "The page includes a directive asking crawlers not to index it.", "Medium", url,
                      f"Robots meta content: {page.robots_meta}", "Confirm the page should remain out of search indexes; remove the directive if it is unintended.", "noindex"))
        if page.final_url.startswith("http://"):
            add(issue("Page served over HTTP", "This page resolved to an unencrypted HTTP URL.", "High", url,
                      f"Final URL: {page.final_url}", "Enable HTTPS and redirect HTTP requests to the secure URL.", "https"))
        if page.content_type and "html" in page.content_type.lower() and not page.viewport_present:
            add(issue("Missing viewport meta tag", "No viewport meta tag was detected in the HTML document.", "Low", url,
                      "No <meta name=viewport> element was found.", "Add a suitable viewport declaration for responsive layouts.", "viewport_missing"))
        for item in page.json_ld:
            if isinstance(item, dict) and item.get("_invalid_json_ld"):
                add(issue("Invalid structured data JSON", "A JSON-LD block could not be parsed as JSON.", "Medium", url,
                          str(item.get("evidence", "Invalid JSON-LD block")), "Correct the JSON syntax and validate the structured data vocabulary.", "jsonld_invalid"))
            elif isinstance(item, dict):
                nodes = item.get("@graph", []) if isinstance(item.get("@graph", []), list) else []
                if not item.get("@context"):
                    add(issue("Structured data is missing its context", "A JSON-LD object was found without an @context declaration.", "Medium", url,
                              "JSON-LD object does not include @context.", "Add the correct structured data context and validate the markup against the type used.", "jsonld_context"))
                if not item.get("@type") and not nodes:
                    add(issue("Structured data is missing type information", "A JSON-LD object was found without a top-level @type or @graph.", "Low", url,
                              "JSON-LD object does not include @type or @graph.", "Add the correct schema type for the visible page content, or remove unrelated JSON-LD.", "jsonld_shape"))
        if not page.json_ld:
            add(issue("No structured data found", "No JSON-LD structured data was found on this page.", "Informational", url,
                      "No application/ld+json script blocks were extracted.", "Consider adding valid structured data where it accurately describes page content.", "jsonld_missing"))
        if not page.h1 and not page.title:
            add(issue("Important page topic is hard to identify", "The page has neither a document title nor an H1 heading.", "Medium", url,
                      "No title and no H1 were extracted.", "Add a clear title and primary heading that describe the page purpose.", "topic_discoverability"))
    if robots_problem:
        found.append(issue("Robots.txt accessibility problem", "The crawler could not confirm robots.txt access and policy.", "Low", pages[0].url if pages else "", robots_problem,
                           "Review robots.txt availability and syntax. The crawler recorded this condition and avoided disallowed paths it could identify.", "robots_txt"))
    if sitemap_problem:
        found.append(issue("Sitemap availability problem", "A sitemap could not be confirmed at the conventional location.", "Informational", pages[0].url if pages else "", sitemap_problem,
                           "Publish a valid XML sitemap and reference it from robots.txt where appropriate.", "sitemap"))
    return found

