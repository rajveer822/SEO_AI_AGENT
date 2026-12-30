import re
from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator
from app.agents.ai import AIUnavailable, ai_manager, redact_sensitive
from app.models.documents import CrawledPage, Project

STAT_PATTERN = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?\s*%|(?<![\w.])\d+(?:\.\d+)?\s*(?:percent|percentage)\b",
    re.IGNORECASE,
)
ATTRIBUTION_PATTERN = re.compile(
    r"according to [^.]{3,90}|internal [^.]{0,50}(?:transaction )?(?:logs|records|data|metrics|audits)",
    re.IGNORECASE,
)
SUGGESTION_TEXT_FIELDS = (
    "title", "what_needs_improvement", "why_it_matters", "recommended_solution",
    "implementation_guidance", "example",
)


class SuggestionItem(BaseModel):
    title: str = Field(min_length=3, max_length=180)
    what_needs_improvement: str = Field(min_length=8, max_length=600)
    why_it_matters: str = Field(min_length=8, max_length=600)
    affected_page: str = Field(default="", max_length=500)
    recommended_solution: str = Field(min_length=8, max_length=800)
    implementation_guidance: str = Field(min_length=8, max_length=1200)
    example: str = Field(default="", max_length=800)
    kind: Literal["finding_solution", "optional_recommendation", "optimization_opportunity"] = "optional_recommendation"
    related_issue_title: str = Field(default="", max_length=180)
    priority: Literal["High", "Medium", "Low"] = "Medium"

    @field_validator("kind", mode="before")
    @classmethod
    def normalize_kind(cls, value: Any) -> str:
        text = str(value or "optional_recommendation").strip().lower().replace(" ", "_")
        aliases = {
            "finding": "finding_solution",
            "issue": "finding_solution",
            "solution": "finding_solution",
            "optional": "optional_recommendation",
            "recommendation": "optional_recommendation",
            "opportunity": "optimization_opportunity",
        }
        return aliases.get(text, text if text in {"finding_solution", "optional_recommendation", "optimization_opportunity"} else "optional_recommendation")

    @field_validator("priority", mode="before")
    @classmethod
    def normalize_priority(cls, value: Any) -> str:
        text = str(value or "Medium").strip().title()
        return text if text in {"High", "Medium", "Low"} else "Medium"


class SuggestionsPayload(BaseModel):
    suggestions: list[SuggestionItem] = Field(default_factory=list, max_length=20)
    optimization_opportunities: list[SuggestionItem] = Field(default_factory=list, max_length=12)


def _page_brief(pages: list[CrawledPage]) -> list[dict[str, Any]]:
    rows = []
    for page in pages[:12]:
        rows.append({
            "url": page.url,
            "title": page.title,
            "meta_description": page.meta_description,
            "h1": page.h1[:4],
            "h2": page.h2[:8],
            "h3": page.h3[:6],
            "json_ld_types": [
                (item.get("@type") if isinstance(item, dict) else None) for item in page.json_ld[:6]
            ],
            "text_excerpt": page.text_content[:700],
        })
    return rows


def _analysis_brief(kind: str, result: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "score", "pages_analyzed", "question_headings", "faq_pages", "direct_answer_signals",
        "average_sentence_words", "structured_data_pages", "faq_schema_pages",
        "faq_content_without_faq_schema", "pages_without_primary_heading",
        "organization_signals_detected", "authorship_signals_detected", "source_attribution_signals",
        "entity_structured_data", "substantial_content_pages", "well_structured_pages",
        "freshness_signal_pages", "organization_entity_name_variants", "ai_crawler_access",
        "issues", "recommendations",
    ]
    brief = {key: result.get(key) for key in keys if key in result}
    if isinstance(brief.get("issues"), list):
        brief["issues"] = [
            {key: value for key, value in issue.items() if key not in {"ai_solution", "implementation_steps", "example"}}
            if isinstance(issue, dict) else issue
            for issue in brief["issues"]
        ]
    brief["kind"] = kind
    return brief


def source_corpus(result: dict[str, Any], pages: list[CrawledPage]) -> str:
    chunks = [str(_analysis_brief(str(result.get("kind") or ""), result))]
    for page in pages:
        chunks.extend([
            page.url or "", page.title or "", page.meta_description or "",
            " ".join(page.h1 or []), " ".join(page.h2 or []), " ".join(page.h3 or []),
            page.text_content or "",
        ])
    return " ".join(chunks)


def page_corpus(page: CrawledPage) -> str:
    return " ".join([
        page.url or "", page.title or "", page.meta_description or "",
        " ".join(page.h1 or []), " ".join(page.h2 or []), " ".join(page.h3 or []),
        page.text_content or "",
    ])


def corpus_for_target(affected: str, pages: list[CrawledPage], fallback: str) -> str:
    target = (affected or "").strip().rstrip("/").lower()
    if not target:
        return fallback
    matched = [page_corpus(page) for page in pages if target in (page.url or "").rstrip("/").lower()
               or (page.url or "").rstrip("/").lower() in target]
    return " ".join(matched) if matched else fallback


def invented_stat_tokens(text: str, corpus: str) -> list[str]:
    compact_corpus = re.sub(r"\s+", "", (corpus or "").lower())
    found: list[str] = []
    for match in STAT_PATTERN.finditer(text or ""):
        token = match.group(0)
        compact = re.sub(r"\s+", "", token.lower())
        number = re.match(r"\d+(?:\.\d+)?", token)
        if compact in compact_corpus:
            continue
        if number and number.group(0) in (corpus or "") and f"{number.group(0)}%" in compact_corpus:
            continue
        found.append(token)
    return found


def invented_claim_tokens(text: str, corpus: str, stat_corpus: str | None = None) -> list[str]:
    found = invented_stat_tokens(text, stat_corpus if stat_corpus is not None else corpus)
    lower_corpus = (corpus or "").lower()
    for match in ATTRIBUTION_PATTERN.finditer(text or ""):
        phrase = re.sub(r"\s+", " ", match.group(0)).strip()
        if phrase.lower() not in lower_corpus:
            found.append(phrase)
    return found


def _scrub_invented_claims(text: str, corpus: str, stat_corpus: str | None = None) -> str:
    if not invented_claim_tokens(text, corpus, stat_corpus):
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text or "")
    kept = [sentence for sentence in sentences if not invented_claim_tokens(sentence, corpus, stat_corpus)]
    return " ".join(kept).strip()


def sanitize_suggestion_item(item: dict[str, Any], corpus: str, pages: list[CrawledPage] | None = None) -> dict[str, Any]:
    cleaned = dict(item)
    stat_corpus = corpus_for_target(str(cleaned.get("affected_page") or ""), pages or [], corpus)
    for field in SUGGESTION_TEXT_FIELDS:
        cleaned[field] = _scrub_invented_claims(str(cleaned.get(field) or ""), corpus, stat_corpus)
    if invented_claim_tokens(str(cleaned.get("example") or ""), corpus, stat_corpus):
        cleaned["example"] = ""
    return cleaned


def sanitize_analysis_payload(payload: dict[str, Any], result: dict[str, Any], pages: list[CrawledPage]) -> dict[str, Any]:
    corpus = source_corpus(result, pages)
    cleaned = dict(payload)
    cleaned["ai_suggestions"] = [sanitize_suggestion_item(item, corpus, pages) for item in payload.get("ai_suggestions") or []]
    cleaned["optimization_opportunities"] = [
        sanitize_suggestion_item(item, corpus, pages) for item in payload.get("optimization_opportunities") or []
    ]
    return cleaned


def suggestions_are_grounded(stored: dict[str, Any], pages: list[CrawledPage]) -> bool:
    corpus = source_corpus(stored, pages)
    for item in [*(stored.get("ai_suggestions") or []), *(stored.get("optimization_opportunities") or [])]:
        if not isinstance(item, dict):
            continue
        stat_corpus = corpus_for_target(str(item.get("affected_page") or ""), pages, corpus)
        if any(invented_claim_tokens(str(item.get(field) or ""), corpus, stat_corpus) for field in SUGGESTION_TEXT_FIELDS):
            return False
    for issue in stored.get("issues") or []:
        if not isinstance(issue, dict):
            continue
        affected = " ".join(str(page) for page in (issue.get("affected_pages") or [])[:1])
        stat_corpus = corpus_for_target(affected, pages, corpus)
        if any(invented_claim_tokens(str(issue.get(field) or ""), corpus, stat_corpus)
               for field in ("ai_solution", "implementation_steps", "example")):
            return False
    return True


async def generate_analysis_suggestions(kind: str, project: Project, result: dict[str, Any],
                                        pages: list[CrawledPage]) -> dict[str, Any]:
    label = "Answer Engine Optimization (AEO)" if kind == "aeo" else "Generative Engine Optimization (GEO)"
    system = (
        f"You are a careful {label} consultant. Use only the supplied crawl and analysis data. "
        "Do not invent rankings, citations, traffic, or private search-engine data. "
        "Do not invent pages that are not in the supplied data. "
        "Return JSON matching {suggestions:[{title,what_needs_improvement,why_it_matters,affected_page,"
        "recommended_solution,implementation_guidance,example,kind,related_issue_title,priority}],"
        "optimization_opportunities:[same fields]}. "
        "kind must be finding_solution, optional_recommendation, or optimization_opportunity. "
        "Create a finding_solution for every detected issue. "
        "If there are zero issues, still provide optional recommendations grounded in the crawled pages. "
        "Examples must use the website's actual topic, not generic filler."
    )
    prompt = (
        f"Website: {project.website_url}\nDomain: {project.domain}\n"
        f"Analysis module: {label}\n"
        f"Detected issues count: {len(result.get('issues') or [])}\n"
        f"Analysis JSON: {redact_sensitive(str(_analysis_brief(kind, result))[:9000])}\n"
        f"Crawled pages: {redact_sensitive(str(_page_brief(pages))[:9000])}\n"
        "Write practical implementation guidance a beginner can follow. "
        "Distinguish detected issues from optional recommendations. "
        "If there are zero detected issues, still return optional recommendations in suggestions. "
        "Examples may quote existing page wording, but must not invent statistics, percentages, rankings, or client results."
    )
    try:
        response = await ai_manager.generate(system, prompt, SuggestionsPayload)
        payload = SuggestionsPayload.model_validate(response.content)
        suggestions = [item.model_dump() for item in payload.suggestions]
        opportunities = [item.model_dump() for item in payload.optimization_opportunities]
        if not suggestions and opportunities:
            suggestions = [{**item, "kind": item.get("kind") or "optional_recommendation"} for item in opportunities]
        if not suggestions and not opportunities:
            raise AIUnavailable("The AI provider returned no usable suggestions")
        sanitized = sanitize_analysis_payload({
            "ai_suggestions": suggestions,
            "optimization_opportunities": opportunities,
        }, result, pages)
        suggestions = [item for item in sanitized["ai_suggestions"] if item.get("title") and item.get("recommended_solution")]
        suggestion_titles = {str(item.get("title") or "").strip().lower() for item in suggestions}
        opportunities = [
            item for item in sanitized["optimization_opportunities"]
            if item.get("title") and item.get("recommended_solution")
            and str(item.get("title") or "").strip().lower() not in suggestion_titles
        ]
        if not suggestions and opportunities:
            suggestions = [{**item, "kind": item.get("kind") or "optional_recommendation"} for item in opportunities]
        if not suggestions and not opportunities:
            raise AIUnavailable("The AI provider returned suggestions that were not grounded in the crawled website data")
        return {
            "ai_status": "ok",
            "ai_provider": response.provider,
            "ai_model": response.model,
            "ai_suggestions": suggestions,
            "optimization_opportunities": opportunities,
            "ai_error": None,
        }
    except (AIUnavailable, ValueError) as exc:
        return {
            "ai_status": "unavailable",
            "ai_provider": None,
            "ai_model": None,
            "ai_suggestions": [],
            "optimization_opportunities": [],
            "ai_error": str(exc)[:300],
        }


def attach_issue_solutions(result: dict[str, Any]) -> dict[str, Any]:
    suggestions = result.get("ai_suggestions") or []
    by_title = {str(item.get("related_issue_title") or item.get("title") or "").strip().lower(): item for item in suggestions}
    issues = []
    for issue in result.get("issues") or []:
        enriched = dict(issue)
        match = by_title.get(str(issue.get("title") or "").strip().lower())
        if match:
            enriched["ai_solution"] = match.get("recommended_solution")
            enriched["implementation_steps"] = match.get("implementation_guidance")
            enriched["example"] = match.get("example")
        issues.append(enriched)
    result["issues"] = issues
    return result
