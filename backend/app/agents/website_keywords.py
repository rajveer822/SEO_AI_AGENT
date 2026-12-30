from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator
from app.agents.ai import AIUnavailable, ai_manager, redact_sensitive
from app.models.documents import CrawledPage, KeywordResearch, Project, SearchPerformanceSnapshot


class KeywordSuggestion(BaseModel):
    keyword: str = Field(min_length=2, max_length=120)
    type: Literal["Recommended", "Long-tail", "Primary", "Secondary", "Content opportunity", "Keyword gap"] = "Recommended"
    search_intent: str = Field(default="informational", max_length=40)
    recommendation: str = Field(min_length=8, max_length=500)
    priority: Literal["High", "Medium", "Low"] = "Medium"
    target_page: str = Field(default="", max_length=500)
    filter_group: Literal["recommended", "long_tail", "content_opportunity"] = "recommended"

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: Any) -> str:
        text = str(value or "Recommended").strip()
        mapping = {item.lower(): item for item in ("Recommended", "Long-tail", "Primary", "Secondary", "Content opportunity", "Keyword gap")}
        aliases = {"long tail": "Long-tail", "long_tail": "Long-tail", "content": "Content opportunity", "gap": "Keyword gap"}
        lowered = text.lower().replace("_", " ")
        return mapping.get(lowered, aliases.get(lowered, "Recommended"))

    @field_validator("priority", mode="before")
    @classmethod
    def normalize_priority(cls, value: Any) -> str:
        text = str(value or "Medium").strip().title()
        return text if text in {"High", "Medium", "Low"} else "Medium"

    @field_validator("filter_group", mode="before")
    @classmethod
    def normalize_group(cls, value: Any) -> str:
        text = str(value or "recommended").strip().lower().replace("-", "_").replace(" ", "_")
        return text if text in {"recommended", "long_tail", "content_opportunity"} else "recommended"


class UnderperformingKeyword(BaseModel):
    keyword: str
    clicks: float | int | None = None
    impressions: float | int | None = None
    ctr: float | None = None
    position: float | None = None
    page: str = ""
    reason: str
    priority: Literal["High", "Medium", "Low"] = "Medium"


class ReplacementSuggestion(BaseModel):
    existing_keyword: str
    current_performance: str = ""
    suggested_keyword: str
    reason: str
    search_intent: str = "informational"
    target_page: str = ""
    content_improvement: str = ""
    action: Literal["retain", "improve", "replace", "add", "create_page"] = "improve"
    priority: Literal["High", "Medium", "Low"] = "Medium"

    @field_validator("action", mode="before")
    @classmethod
    def normalize_action(cls, value: Any) -> str:
        text = str(value or "improve").strip().lower().replace(" ", "_")
        aliases = {"keep": "retain", "update": "improve", "new_page": "create_page", "create": "create_page"}
        text = aliases.get(text, text)
        return text if text in {"retain", "improve", "replace", "add", "create_page"} else "improve"

    @field_validator("priority", mode="before")
    @classmethod
    def normalize_priority(cls, value: Any) -> str:
        text = str(value or "Medium").strip().title()
        return text if text in {"High", "Medium", "Low"} else "Medium"


class WebsiteKeywordPayload(BaseModel):
    recommended_keywords: list[KeywordSuggestion] = Field(default_factory=list, max_length=30)
    underperforming_keywords: list[UnderperformingKeyword] = Field(default_factory=list, max_length=20)
    replacement_suggestions: list[ReplacementSuggestion] = Field(default_factory=list, max_length=20)
    notes: list[str] = Field(default_factory=list, max_length=8)


def _page_topics(pages: list[CrawledPage]) -> list[dict[str, Any]]:
    return [{
        "url": page.url,
        "title": page.title,
        "meta_description": page.meta_description,
        "h1": page.h1[:3],
        "h2": page.h2[:6],
        "excerpt": page.text_content[:400],
    } for page in pages[:15]]


def underperforming_from_gsc(snapshot: SearchPerformanceSnapshot | None) -> list[dict[str, Any]]:
    if not snapshot:
        return []
    totals = snapshot.data.get("totals") or {}
    site_ctr = float(totals.get("ctr") or 0)
    rows = []
    for item in snapshot.data.get("queries") or []:
        query = str(item.get("query") or "").strip()
        impressions = float(item.get("impressions") or 0)
        clicks = float(item.get("clicks") or 0)
        ctr = float(item.get("ctr") or 0)
        position = float(item.get("position") or 0)
        if not query or impressions < 10:
            continue
        reasons = []
        if clicks == 0:
            reasons.append("The query received impressions but no clicks.")
        if site_ctr and ctr < site_ctr * 0.6:
            reasons.append("CTR is below the property average for this date range.")
        if position >= 11:
            reasons.append("Average position is outside the first page of results.")
        if not reasons:
            continue
        rows.append({
            "keyword": query,
            "clicks": clicks,
            "impressions": impressions,
            "ctr": ctr,
            "position": position,
            "page": "",
            "reason": " ".join(reasons),
            "priority": "High" if clicks == 0 or position >= 20 else "Medium",
        })
    return rows[:20]


async def generate_website_keywords(project: Project, country: str, pages: list[CrawledPage],
                                    research: list[KeywordResearch],
                                    snapshot: SearchPerformanceSnapshot | None) -> dict[str, Any]:
    gsc_rows = underperforming_from_gsc(snapshot)
    gsc_available = snapshot is not None
    system = (
        "You are a careful SEO keyword strategist. Use only the supplied website, crawl, keyword, and Search Console data. "
        "Never invent search volume, CPC, difficulty, ranking, or traffic numbers. "
        "If a metric is not supplied, omit it. "
        "Return JSON matching {recommended_keywords:[{keyword,type,search_intent,recommendation,priority,target_page,filter_group}],"
        "underperforming_keywords:[{keyword,clicks,impressions,ctr,position,page,reason,priority}],"
        "replacement_suggestions:[{existing_keyword,current_performance,suggested_keyword,reason,search_intent,target_page,content_improvement,action,priority}],"
        "notes:[string]}. "
        "type must be Recommended, Long-tail, Primary, Secondary, Content opportunity, or Keyword gap. "
        "action must be retain, improve, replace, add, or create_page. "
        "Only mark a keyword underperforming when Search Console metrics are supplied. "
        "Target the requested country and do not mix countries."
    )
    prompt = (
        f"Website: {project.website_url}\nDomain: {project.domain}\nDescription: {project.description or 'Not provided'}\n"
        f"Target country: {country or 'Not specified'}\n"
        f"Crawled pages: {redact_sensitive(str(_page_topics(pages))[:8000]) or 'No crawl pages saved'}\n"
        f"Saved seed research: {redact_sensitive(str([{'seed': item.seed_keyword, 'country': item.target_country, 'suggestions': item.suggestions[:8]} for item in research[:3]])[:4000])}\n"
        f"Search Console available: {gsc_available}\n"
        f"Search Console underperforming candidates: {gsc_rows}\n"
        f"Search Console queries sample: {((snapshot.data.get('queries') or [])[:15] if snapshot else [])}\n"
        "Recommend keywords grounded in the website's actual topics. "
        "If Search Console is unavailable, leave underperforming_keywords empty and say recommendations are based on website content."
    )
    try:
        response = await ai_manager.generate(system, prompt, WebsiteKeywordPayload)
        payload = WebsiteKeywordPayload.model_validate(response.content)
    except (AIUnavailable, ValueError) as exc:
        return {
            "ok": False,
            "error": str(exc)[:300],
            "provider": None,
            "metrics_verified": False,
            "gsc_available": gsc_available,
            "recommended_keywords": [],
            "underperforming_keywords": gsc_rows,
            "replacement_suggestions": [],
            "notes": ["AI keyword suggestions could not be generated. No fabricated keywords were substituted."],
        }
    underperforming = [item.model_dump() for item in payload.underperforming_keywords] if gsc_available else []
    if gsc_available and not underperforming:
        underperforming = gsc_rows
    notes = list(payload.notes)
    if not gsc_available:
        notes.append("Google Search Console data is not available for this project. Recommendations are based on website content and AI analysis, not actual performance metrics.")
    notes.append("Search volume, CPC, and keyword difficulty are not shown because no live keyword-metrics provider is configured.")
    return {
        "ok": True,
        "error": None,
        "provider": response.provider,
        "model": response.model,
        "metrics_verified": False,
        "gsc_available": gsc_available,
        "target_country": country,
        "recommended_keywords": [item.model_dump() for item in payload.recommended_keywords],
        "underperforming_keywords": underperforming,
        "replacement_suggestions": [item.model_dump() for item in payload.replacement_suggestions],
        "notes": notes,
        "gsc_date_range": {"start": snapshot.actual_start_date, "end": snapshot.actual_end_date} if snapshot else None,
    }
