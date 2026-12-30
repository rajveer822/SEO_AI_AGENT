import httpx
import pytest
from types import SimpleNamespace
from app.main import app
from app.core.config import settings


@pytest.mark.asyncio
async def test_health_and_swagger_endpoints(monkeypatch):
    from app.api import routes
    monkeypatch.setattr(routes.docker_status_job, "apply_async", lambda: SimpleResult())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        health = await client.get("/api/health")
        docs = await client.get("/docs")
        schema = await client.get("/openapi.json")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert docs.status_code == 200
    assert schema.status_code == 200
    assert "/api/projects/{project_id}/audit" in schema.json()["paths"]
    for path in ("/api/source/upload", "/api/github/repositories/clone", "/api/fixes/{job_id}/approve",
                 "/api/fixes/{job_id}/rollback", "/api/sandbox/{job_id}/run", "/api/source/{workspace_id}/download"):
        assert path in schema.json()["paths"]
    assert "/api/source/{workspace_id}/summary" in schema.json()["paths"]
    assert "/api/source/{workspace_id}/report.pdf" in schema.json()["paths"]
    assert "/api/source/{workspace_id}/verify" in schema.json()["paths"]
    assert "/api/github/repositories/{repository_id}/commit" in schema.json()["paths"]
    assert "/api/ai/gemini" in schema.json()["paths"]
    assert "/api/ai/ollama/models" in schema.json()["paths"]
    assert "/api/projects/{project_id}/aeo" in schema.json()["paths"]
    assert "/api/projects/{project_id}/geo" in schema.json()["paths"]
    assert "/api/projects/{project_id}/keyword-plan" in schema.json()["paths"]
    assert "/api/fixes/{job_id}/apply-all" in schema.json()["paths"]
    assert "/api/internal/sandbox/{run_id}/execute" not in schema.json()["paths"]


class SimpleResult:
    def get(self, **_kwargs):
        return {"status": "operational", "message": "worker ok"}


@pytest.mark.asyncio
async def test_ai_status_never_returns_secret(monkeypatch):
    secret = "test-secret-that-must-not-leak"
    monkeypatch.setattr(settings, "gemini_api_key", secret)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/ai/status")
    assert response.status_code == 200
    assert secret not in response.text
    assert response.json()["gemini"]["configured"] is True


def test_celery_registers_long_running_job_types():
    from app.tasks.celery_app import celery_app
    import app.tasks.jobs  # noqa: F401

    for name in ("seo.crawl", "seo.audit", "seo.aeo", "seo.geo", "seo.keywords", "seo.recommendations", "seo.report",
                 "source.extract", "source.clone", "source.analyze", "source.fixes.generate", "source.fixes.apply",
                 "source.export", "source.sandbox.dispatch"):
        assert name in celery_app.tasks

