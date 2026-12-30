from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from beanie.odm.fields import ExpressionField
from fastapi import HTTPException

from app.agents.recommendations import (
    attach_issue_solutions,
    generate_analysis_suggestions,
    sanitize_suggestion_item,
    source_corpus,
    suggestions_are_grounded,
)
from app.agents.website_keywords import generate_website_keywords, underperforming_from_gsc
from app.api import source_routes
from app.models.documents import CrawledPage


@pytest.fixture(autouse=True)
def add_query_fields_for_uninitialized_beanie_models(monkeypatch):
    for model, fields in ((source_routes.FixSuggestion, ("job_id", "status")),):
        for field in fields:
            monkeypatch.setattr(model, field, ExpressionField(field), raising=False)


def sample_page(**overrides):
    values = {
        "project_id": "p1", "crawl_id": "c1", "url": "https://example.com/", "final_url": "https://example.com/",
        "status_code": 200, "title": "Example Company", "meta_description": "Example company services",
        "h1": ["Services"], "h2": ["About"], "h3": [], "json_ld": [], "text_content": "Example Company provides consulting.",
        "freshness_signals": [],
    }
    values.update(overrides)
    return CrawledPage(**values)


def test_gsc_underperforming_uses_actual_metrics_only():
    snapshot = SimpleNamespace(data={"totals": {"ctr": 0.08}, "queries": [
        {"query": "example consulting", "clicks": 0, "impressions": 40, "ctr": 0.0, "position": 18.2},
        {"query": "tiny sample", "clicks": 0, "impressions": 3, "ctr": 0.0, "position": 40},
        {"query": "healthy query", "clicks": 12, "impressions": 80, "ctr": 0.15, "position": 3.1},
    ]})
    rows = underperforming_from_gsc(snapshot)
    assert [item["keyword"] for item in rows] == ["example consulting"]
    assert rows[0]["impressions"] == 40
    assert underperforming_from_gsc(None) == []


def test_invented_percentages_are_removed_from_cached_suggestions():
    page = sample_page(url="https://example.com/", text_content="CashLabs: Secure Payments Made Simple")
    other = sample_page(url="https://example.com/other", text_content="Checkout customers 40% faster.")
    stored = {
        "score": 86,
        "issues": [{
            "title": "Factual claims lack source attribution",
            "affected_pages": ["https://example.com/"],
            "example": "According to CashLabs internal transaction logs, payment verification speed improved by 40%.",
        }],
        "ai_suggestions": [{
            "title": "Add Source Attribution",
            "what_needs_improvement": "Claims lack sources.",
            "why_it_matters": "Citations help generative systems.",
            "affected_page": "https://example.com/",
            "recommended_solution": "Attribute claims to primary sources.",
            "implementation_guidance": "Add according-to phrases on case studies.",
            "example": "According to CashLabs internal transaction logs, payment verification speed improved by 40%.",
        }],
    }
    assert suggestions_are_grounded(stored, [page, other]) is False
    cleaned = sanitize_suggestion_item(stored["ai_suggestions"][0], source_corpus(stored, [page, other]), [page, other])
    assert "40%" not in cleaned["example"]
    grounded = sample_page(url="https://example.com/", text_content="Conversion improved by 12% according to the published case study.")
    kept = sanitize_suggestion_item({
        "title": "Keep sourced metric",
        "what_needs_improvement": "The page already cites a published metric.",
        "why_it_matters": "Existing sourced figures can stay.",
        "affected_page": "https://example.com/",
        "recommended_solution": "Keep the published 12% figure and cite the case study.",
        "implementation_guidance": "Leave the published 12% claim unchanged.",
        "example": "Conversion improved by 12% according to the published case study.",
    }, source_corpus({}, [grounded]), [grounded])
    assert "12%" in kept["example"]


def test_issue_solutions_are_attached_from_ai_output():
    result = attach_issue_solutions({
        "issues": [{"title": "No FAQ-style sections found", "recommendation": "Add an FAQ."}],
        "ai_suggestions": [{
            "title": "Add FAQ answers",
            "related_issue_title": "No FAQ-style sections found",
            "recommended_solution": "Add a visible FAQ with concise answers.",
            "implementation_guidance": "Place the FAQ after the service overview.",
            "example": "What services does Example Company provide?",
        }],
    })
    assert result["issues"][0]["ai_solution"] == "Add a visible FAQ with concise answers."
    assert "service overview" in result["issues"][0]["implementation_steps"]


@pytest.mark.asyncio
async def test_analysis_suggestions_do_not_fabricate_when_ai_fails(monkeypatch):
    from app.agents import recommendations

    async def fail(*_args, **_kwargs):
        raise recommendations.AIUnavailable("Gemini is not configured")

    monkeypatch.setattr(recommendations.ai_manager, "generate", fail)
    project = SimpleNamespace(website_url="https://example.com/", domain="example.com")
    result = await generate_analysis_suggestions("aeo", project, {"score": 100, "issues": []}, [sample_page()])
    assert result["ai_status"] == "unavailable"
    assert result["ai_suggestions"] == []
    assert result["optimization_opportunities"] == []
    assert "Gemini" in result["ai_error"]


@pytest.mark.asyncio
async def test_keyword_plan_does_not_invent_metrics_when_ai_fails(monkeypatch):
    from app.agents import website_keywords

    async def fail(*_args, **_kwargs):
        raise website_keywords.AIUnavailable("Gemini rate limit or quota was reached")

    monkeypatch.setattr(website_keywords.ai_manager, "generate", fail)
    project = SimpleNamespace(website_url="https://example.com/", domain="example.com", description="Consulting")
    result = await generate_website_keywords(project, "India", [sample_page()], [], None)
    assert result["ok"] is False
    assert result["recommended_keywords"] == []
    assert result["metrics_verified"] is False
    assert result["gsc_available"] is False
    assert "fabricated" in result["notes"][0].lower()


@pytest.mark.asyncio
async def test_apply_all_requires_confirmation_and_skips_rejected(monkeypatch):
    pending = SimpleNamespace(id="s1", status="suggested", risk="low", save=AsyncMock())
    rejected = SimpleNamespace(id="s2", status="rejected", risk="low", save=AsyncMock())
    job = SimpleNamespace(project_id="project", workspace_id="workspace")
    monkeypatch.setattr(source_routes, "require_fix", AsyncMock(return_value=job))
    class Query:
        async def to_list(self):
            return [pending, rejected]
    monkeypatch.setattr(source_routes.FixSuggestion, "find", lambda *_args, **_kwargs: Query())
    monkeypatch.setattr(source_routes, "create_task", AsyncMock(return_value=SimpleNamespace(task_id="task-1", project_id="project", task_type="source_fix_apply", status="pending", progress=0, message="Queued", result_id=None, error=None, created_at=source_routes.now(), updated_at=source_routes.now())))
    monkeypatch.setattr(source_routes, "enqueue_source_task", AsyncMock())
    monkeypatch.setattr(source_routes, "FixHistory", lambda **_values: SimpleNamespace(insert=AsyncMock()))

    with pytest.raises(HTTPException) as error:
        await source_routes.apply_all_fixes("job", source_routes.ApplyAllPayload(confirm=False))
    assert error.value.status_code == 409
    assert pending.status == "suggested"

    result = await source_routes.apply_all_fixes("job", source_routes.ApplyAllPayload(confirm=True, approve_risky=True))
    assert pending.status == "approved"
    assert rejected.status == "rejected"
    assert result["skipped_rejected"] == ["s2"]
    source_routes.enqueue_source_task.assert_awaited()
    args = source_routes.enqueue_source_task.await_args.args[2]
    assert args[-1] is True
