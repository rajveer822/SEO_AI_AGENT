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
            "limitations": "Heuristic content signals only; no search engine selection or answer inclusion is guaranteed."}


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
            "limitations": "Heuristic content and markup signals only; no AI search visibility or citations are guaranteed."}

