from typing import Any
from app.models.documents import CrawledPage


def analyze_aeo(pages: list[CrawledPage]) -> dict[str, Any]:
    question_words = ("who", "what", "when", "where", "why", "how", "which", "can", "does", "is ")
    headings = [h for page in pages for h in page.h1 + page.h2 + page.h3]
    question_headings = [h for h in headings if h.strip().lower().rstrip("?").startswith(question_words) or "?" in h]
    faq_pages = [p.url for p in pages if any("faq" in (h + " " + p.url).lower() for h in p.h2 + p.h3)]
    answer_signals = sum(1 for page in pages if any(len(s.split()) <= 55 and (" is " in f" {s.lower()} " or " means " in s.lower()) for s in page.text_content.split(".")))
    sentences = [part.strip() for page in pages for part in page.text_content.replace("!", ".").replace("?", ".").split(".") if len(part.split()) >= 4]
    average_sentence_words = round(sum(len(sentence.split()) for sentence in sentences) / len(sentences), 1) if sentences else 0
    faq_schema_pages = []
    structured_data_pages = 0
    for page in pages:
        types = []
        for item in page.json_ld:
            nodes = item if isinstance(item, list) else [item]
            for node in nodes:
                if isinstance(node, dict) and not node.get("_invalid_json_ld"):
                    kind = node.get("@type", [])
                    types.extend(kind if isinstance(kind, list) else [kind])
        if types:
            structured_data_pages += 1
        if any(str(kind).lower() == "faqpage" for kind in types):
            faq_schema_pages.append(page.url)
    faq_content_without_markup = [url for url in faq_pages if url not in faq_schema_pages]
    pages_without_main_heading = [page.url for page in pages if not page.h1]
    recommendations = []
    if not question_headings:
        recommendations.append("Add question-led headings for common questions your audience asks, then answer each directly beneath the heading.")
    if not faq_pages:
        recommendations.append("Where users repeatedly ask related questions, consider a clearly organized FAQ section with concise answers.")
    if answer_signals < max(1, len(pages) // 3):
        recommendations.append("Make key definitions and direct answers easier to find near the relevant section heading.")
    if average_sentence_words > 24:
        recommendations.append("Review long sentences and split dense explanations into shorter, clearer statements.")
    if not structured_data_pages:
        recommendations.append("Where it accurately matches visible content, use structured data consistently and validate the markup.")
    elif faq_content_without_markup:
        recommendations.append("Check that structured data matches the visible page content; FAQ-related sections were found without FAQPage JSON-LD.")
    if not recommendations:
        recommendations.append("Keep the question and answer structure clear and ensure each response is supported by the surrounding page content.")
    return {"pages_analyzed": len(pages), "question_headings": question_headings[:100], "faq_pages": faq_pages,
            "direct_answer_signals": answer_signals, "average_sentence_words": average_sentence_words,
            "structured_data_pages": structured_data_pages, "faq_schema_pages": faq_schema_pages,
            "faq_content_without_faq_schema": faq_content_without_markup,
            "pages_without_primary_heading": pages_without_main_heading,
            "recommendations": recommendations,
            "limitations": "Heuristic content signals only; no search engine selection or answer inclusion is guaranteed.",
            **_aeo_assessment(pages, question_headings, faq_pages, answer_signals, average_sentence_words,
                              structured_data_pages, faq_content_without_markup, pages_without_main_heading)}


def analyze_geo(pages: list[CrawledPage], project_domain: str) -> dict[str, Any]:
    text = " ".join(p.text_content for p in pages).lower()
    organization_signals = any(key in text for key in ("about us", "our company", "founded", "headquarters", "contact us"))
    author_signals = any(key in text for key in ("author", "written by", "reviewed by", "editor"))
    source_signals = sum(p.text_content.lower().count("source:") + p.text_content.lower().count("according to") for p in pages)
    entity_schema = []
    organization_names: set[str] = set()
    specific_fact_signals = 0
    for page in pages:
        for item in page.json_ld:
            values = item if isinstance(item, list) else [item]
            for node in values:
                if not isinstance(node, dict):
                    continue
                kind = node.get("@type", "")
                if isinstance(kind, list):
                    kind = " ".join(kind)
                if any(k in str(kind).lower() for k in ("organization", "person", "localbusiness", "article")):
                    entity_schema.append({"url": page.url, "type": kind, "name": node.get("name", "")})
                    if any(k in str(kind).lower() for k in ("organization", "localbusiness")) and node.get("name"):
                        organization_names.add(str(node["name"]).strip().lower())
    topical_pages = sum(1 for p in pages if len(p.text_content.split()) >= 250)
    well_structured_pages = sum(1 for page in pages if page.h1 and (page.h2 or page.h3))
    freshness_pages = [p.url for p in pages if p.freshness_signals]
    specific_fact_signals = sum(1 for page in pages for sentence in page.text_content.replace("!", ".").replace("?", ".").split(".")
                                if any(char.isdigit() for char in sentence) and len(sentence.split()) > 6)
    recommendations = []
    if not organization_signals:
        recommendations.append("Make the organization or brand identity clear on an about or contact page, including consistent naming.")
    if not author_signals:
        recommendations.append("Show relevant author or reviewer credentials on content where expertise affects interpretation.")
    if source_signals == 0:
        recommendations.append("Attribute factual claims to primary sources and link readers to supporting evidence.")
    if not entity_schema:
        recommendations.append("Add accurate Organization, Person, or Article structured data where it matches visible page content.")
    if not topical_pages:
        recommendations.append("Expand priority pages with specific, well-organized explanations that answer the topic comprehensively.")
    if not well_structured_pages:
        recommendations.append("Organize priority pages with a clear main heading and descriptive section headings so topics are easier to follow.")
    if not freshness_pages:
        recommendations.append("Where content changes over time, show a clear publication or update date and keep it aligned with the actual content revision.")
    if len(organization_names) > 1:
        recommendations.append("Review Organization names in structured data for consistent brand naming across pages.")
    if not recommendations:
        recommendations.append("Keep brand details, source attribution, authorship, and structured data consistent as pages change.")
    return {"domain": project_domain, "pages_analyzed": len(pages), "organization_signals_detected": organization_signals,
            "authorship_signals_detected": author_signals, "source_attribution_signals": source_signals,
            "entity_structured_data": entity_schema[:100], "substantial_content_pages": topical_pages,
            "well_structured_pages": well_structured_pages,
            "freshness_signal_pages": freshness_pages, "factual_specificity_signals": specific_fact_signals,
            "organization_entity_name_variants": sorted(organization_names),
            "recommendations": recommendations,
            "limitations": "Heuristic content and markup signals only; no AI search visibility or citations are guaranteed.",
            **_geo_assessment(pages, organization_signals, author_signals, source_signals, entity_schema,
                              topical_pages, well_structured_pages, freshness_pages, organization_names)}


def _issue(title: str, category: str, severity: str, pages: list[str], explanation: str, why: str, recommendation: str) -> dict[str, Any]:
    return {"title": title, "category": category, "severity": severity, "affected_pages": pages[:20],
            "explanation": explanation, "why_it_matters": why, "recommendation": recommendation}


def _score(deductions: list[tuple[int, bool]]) -> int:
    value = 100
    for points, failed in deductions:
        if failed:
            value -= points
    return max(0, min(100, value))


def _aeo_assessment(pages: list[CrawledPage], question_headings: list[str], faq_pages: list[str], answer_signals: int,
                    average_sentence_words: float, structured_data_pages: int, faq_content_without_markup: list[str],
                    pages_without_main_heading: list[str]) -> dict[str, Any]:
    issues = []
    if not question_headings:
        issues.append(_issue("Few question-led headings", "Question-based content", "High",
                             [page.url for page in pages],
                             "The crawled pages do not use headings that match common user questions.",
                             "Answer engines look for a clear question and a nearby direct answer.",
                             "Add headings that match real questions, then answer each one in the next paragraph."))
    if not faq_pages:
        issues.append(_issue("No FAQ-style sections found", "FAQ structure", "Medium",
                             [page.url for page in pages],
                             "No heading or URL on the crawled pages indicated FAQ content.",
                             "FAQ sections make repeated questions easier to extract.",
                             "Where users ask related questions, add a clearly labeled FAQ with concise answers."))
    if answer_signals < max(1, len(pages) // 3):
        issues.append(_issue("Direct answers are hard to find", "Direct-answer formatting", "Medium",
                             [page.url for page in pages],
                             "Few short definition-style sentences were found near the crawled content.",
                             "Answer engines prefer a concise statement before longer explanation.",
                             "Place a one- or two-sentence answer immediately under the relevant heading."))
    if average_sentence_words > 24:
        issues.append(_issue("Sentences are dense", "Content clarity", "Low",
                             [page.url for page in pages],
                             f"Average sentence length is {average_sentence_words} words.",
                             "Long sentences make answers harder to extract and read.",
                             "Split dense explanations into shorter statements."))
    if not structured_data_pages:
        issues.append(_issue("No structured data found", "Schema markup", "Medium",
                             [page.url for page in pages],
                             "None of the crawled pages included JSON-LD structured data.",
                             "Structured data can describe questions, answers, and page type in a machine-readable form.",
                             "Add accurate JSON-LD that matches visible page content."))
    elif faq_content_without_markup:
        issues.append(_issue("FAQ content is missing FAQPage markup", "Schema markup", "Medium",
                             faq_content_without_markup,
                             "FAQ-related sections were found without FAQPage JSON-LD.",
                             "Markup should match the visible questions and answers.",
                             "Add FAQPage structured data only where the same questions and answers are visible."))
    if pages_without_main_heading:
        issues.append(_issue("Pages are missing a main heading", "Semantic HTML", "Medium",
                             pages_without_main_heading,
                             "These pages have no H1 heading.",
                             "A main heading tells readers and crawlers what the page answers.",
                             "Add one descriptive H1 that matches the page topic."))
    score = _score([
        (18, not question_headings),
        (12, not faq_pages),
        (14, answer_signals < max(1, len(pages) // 3)),
        (8, average_sentence_words > 24),
        (12, not structured_data_pages),
        (10, bool(faq_content_without_markup)),
        (10, bool(pages_without_main_heading)),
        (8, not pages),
    ])
    return {
        "score": score,
        "score_methodology": "The AEO score starts at 100 and subtracts points for missing question headings, FAQ structure, direct answers, dense sentences, structured data, FAQ markup gaps, and missing main headings. It measures on-page answer readiness, not inclusion in any answer engine.",
        "issues": issues,
        "assessment": "Strong answer-ready structure" if score >= 80 else "Partial answer-ready structure" if score >= 55 else "Limited answer-ready structure",
    }


def _geo_assessment(pages: list[CrawledPage], organization_signals: bool, author_signals: bool, source_signals: int,
                    entity_schema: list[dict[str, Any]], topical_pages: int, well_structured_pages: int,
                    freshness_pages: list[str], organization_names: set[str]) -> dict[str, Any]:
    issues = []
    urls = [page.url for page in pages]
    if not organization_signals:
        issues.append(_issue("Organization identity is unclear", "Entity recognition", "High", urls,
                             "The crawled text did not show common about, company, or contact language.",
                             "Generative systems need a consistent brand or organization to cite.",
                             "Publish a clear about or contact page with the official organization name."))
    if not author_signals:
        issues.append(_issue("Author or reviewer signals are missing", "Author expertise", "Medium", urls,
                             "No author, reviewer, or editor language was found in the crawled text.",
                             "Expertise and review signals help systems judge whether content is trustworthy.",
                             "Show who wrote or reviewed important pages and what qualifies them."))
    if source_signals == 0:
        issues.append(_issue("Factual claims lack source attribution", "Citation-worthiness", "High", urls,
                             "No 'source:' or 'according to' attribution phrases were found.",
                             "Cited claims are easier for generative systems to reuse accurately.",
                             "Attribute important facts to primary sources and link to the evidence."))
    if not entity_schema:
        issues.append(_issue("Entity structured data is missing", "Structured data", "Medium", urls,
                             "No Organization, Person, LocalBusiness, or Article JSON-LD was found.",
                             "Entity markup helps machines identify who published the content.",
                             "Add accurate entity markup that matches visible names and page type."))
    if not topical_pages:
        issues.append(_issue("Pages lack substantial topical content", "Topical authority", "Medium", urls,
                             "No crawled page contained at least 250 words of extracted text.",
                             "Thin pages give generative systems less material to summarize.",
                             "Expand priority pages with specific, well-organized explanations."))
    if not well_structured_pages:
        issues.append(_issue("Content structure is weak", "Content structure", "Medium", urls,
                             "No crawled page combined a main heading with section headings.",
                             "Clear structure makes topics easier to discover and quote.",
                             "Use one main heading and descriptive section headings."))
    if not freshness_pages:
        issues.append(_issue("No freshness signals found", "Content quality", "Low", urls,
                             "No publication or update dates were extracted from the crawled pages.",
                             "Dates help readers and systems judge whether information is current.",
                             "Show a publication or update date where the content changes over time."))
    if len(organization_names) > 1:
        issues.append(_issue("Organization names are inconsistent", "Entity consistency", "Medium", urls,
                             "Structured data used more than one organization name: " + ", ".join(sorted(organization_names)),
                             "Inconsistent names make the publisher harder to identify.",
                             "Use one official organization name across pages and markup."))
    score = _score([
        (16, not organization_signals),
        (12, not author_signals),
        (14, source_signals == 0),
        (12, not entity_schema),
        (12, not topical_pages),
        (10, not well_structured_pages),
        (6, not freshness_pages),
        (8, len(organization_names) > 1),
        (8, not pages),
    ])
    return {
        "score": score,
        "score_methodology": "The GEO score starts at 100 and subtracts points for missing organization identity, authorship, source attribution, entity markup, substantial content, heading structure, freshness, and inconsistent organization names. It measures website signals that generative systems can observe. It is not a ranking from any AI search product.",
        "issues": issues,
        "assessment": "Strong generative-engine readiness" if score >= 80 else "Partial generative-engine readiness" if score >= 55 else "Limited generative-engine readiness",
    }


def analyze_ai_crawler_access(robots_text: str) -> dict[str, Any]:
    blocked = []
    current_agents: list[str] = []
    ai_agents = ("gptbot", "chatgpt-user", "google-extended", "anthropic-ai", "claudebot", "ccbot", "perplexitybot", "bytespider")
    for raw in robots_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            current_agents = []
            continue
        if ":" not in line:
            continue
        key, value = [part.strip() for part in line.split(":", 1)]
        lowered = key.lower()
        if lowered == "user-agent":
            current_agents.append(value.lower())
        elif lowered == "disallow" and value == "/":
            for agent in current_agents:
                if agent == "*" or agent in ai_agents:
                    blocked.append(agent)
    unique = sorted(set(blocked))
    return {
        "robots_txt_checked": True,
        "blocked_agents": unique,
        "ai_crawler_access": "restricted" if unique else "no site-wide block found",
        "note": "This check reads robots.txt rules only. It does not prove that any AI product crawled or cited the site.",
    }

