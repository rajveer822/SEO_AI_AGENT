import io
import json
import shutil
import time
import uuid
import asyncio
from datetime import datetime, timezone
from typing import Any
from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from bson import ObjectId
from app.agents.ai import AIUnavailable, ai_manager
from app.agents.analysis import analyze_aeo, analyze_geo
from app.agents.recommendations import attach_issue_solutions, generate_analysis_suggestions, suggestions_are_grounded
from app.agents.website_keywords import generate_website_keywords
from app.core.config import settings
from app.models.documents import (AgentTask, AuditIssue, AuditReport, BuildResult, CodeSnapshot, CrawlRun,
                                  CrawledPage, FileChange, FixHistory, FixJob, FixSuggestion, GithubRepository,
                                  GoogleSyncJob, IndexingIssue, KeywordResearch, MonitoringConfiguration, Project,
                                  ProjectSearchConsole, SandboxRun, SearchPerformanceSnapshot, SEORecommendation,
                                  SitemapRecord, SitemapSubmission, SourceFile, SourceWorkspace, URLInspection,
                                  VerificationRun, WebsiteKeywordPlan)
from app.services.source_code import root_path_for
from app.schemas.api import (AIConnectionPayload, GeminiConfigPayload, KeywordRequest, OllamaModelPayload,
                            OllamaSelectPayload, ProjectCreate, ProjectUpdate, SiteAnalysisRequest, SourceProviderPayload,
                            TaskOut, WebsiteKeywordPlanRequest)
from app.services.site_analysis import run_aeo_analysis, run_geo_analysis
from app.services.ai_runtime import encrypt_secret, save_runtime_settings
from app.services.ollama_manager import OllamaUnavailable, ensure_selectable_model, list_models, ollama_status, pull_model, test_model
from app.tasks.jobs import aeo_job, audit_job, crawl_job, geo_job, keyword_job, recommendations_job, report_job
from app.tasks.source_jobs import docker_status_job
from app.utils.urls import domain_from_url, normalize_url, validate_public_destination

router = APIRouter(prefix="/api")


def project_out(project: Project) -> dict[str, Any]:
    return {"id": str(project.id), "name": project.name, "website_url": project.website_url, "domain": project.domain,
            "description": project.description, "created_at": project.created_at, "updated_at": project.updated_at,
            "last_audit_at": project.last_audit_at}


def task_out(task: AgentTask) -> dict[str, Any]:
    return {"task_id": task.task_id, "project_id": task.project_id, "task_type": task.task_type,
            "status": task.status, "progress": task.progress, "message": task.message,
            "result_id": task.result_id, "error": task.error, "created_at": task.created_at, "updated_at": task.updated_at}


def serialize_doc(doc: Any) -> dict[str, Any]:
    value = doc.model_dump(mode="json")
    value["id"] = str(doc.id)
    return value


async def require_project(project_id: str) -> Project:
    if not ObjectId.is_valid(project_id):
        raise HTTPException(404, "Project not found")
    project = await Project.get(project_id)
    if project is None:
        raise HTTPException(404, "Project not found")
    return project


async def create_task(project_id: str, task_type: str) -> AgentTask:
    task = AgentTask(task_id=str(uuid.uuid4()), project_id=project_id, task_type=task_type)
    await task.insert()
    return task


async def enqueue_task(task: AgentTask, job: Any, args: list[Any]) -> None:
    try:
        await asyncio.wait_for(asyncio.to_thread(job.apply_async, args=args, task_id=task.task_id), timeout=10)
    except Exception as exc:
        task.status, task.progress = "failed", 0
        task.message, task.error = "Task queue unavailable", "Redis or the Celery broker could not accept this task."
        task.updated_at = datetime.now(timezone.utc)
        await task.save()
        raise HTTPException(503, task.error) from exc


_docker_status_cache: dict[str, Any] = {"expires": 0.0, "value": None}


def _read_docker_status() -> Any:
    return docker_status_job.apply_async().get(timeout=1.5, propagate=False)


@router.get("/health")
async def health():
    now = time.monotonic()
    cached = _docker_status_cache["value"]
    if isinstance(cached, dict) and now < float(_docker_status_cache["expires"]):
        return {"status": "ok", "database": "connected", "docker": cached}
    try:
        result = await asyncio.wait_for(asyncio.to_thread(_read_docker_status), timeout=2)
        docker = result if isinstance(result, dict) else {"status": "worker_unavailable", "message": "Celery worker did not return Docker status."}
    except Exception:
        docker = cached if isinstance(cached, dict) else {"status": "worker_unavailable", "message": "Celery worker is unavailable; check Redis and worker health."}
    _docker_status_cache["value"] = docker
    _docker_status_cache["expires"] = now + 15
    return {"status": "ok", "database": "connected", "docker": docker}


@router.get("/dashboard")
async def dashboard():
    projects = await Project.find().sort("-created_at").to_list()
    pages = await CrawledPage.count()
    issues = await AuditIssue.count()
    critical = await AuditIssue.find(AuditIssue.severity == "Critical").count()
    reports = await AuditReport.find().sort("-created_at").limit(10).to_list()
    tasks = await AgentTask.find().sort("-created_at").limit(10).to_list()
    latest = reports[0] if reports else None
    return {"total_projects": len(projects), "total_pages": pages, "total_issues": issues,
            "critical_issues": critical, "latest_audit": serialize_doc(latest) if latest else None,
            "recent_projects": [project_out(p) for p in projects[:6]],
            "recent_activity": [task_out(t) for t in tasks],
            "audit_status": latest.status if latest else "not_started"}


@router.post("/projects", status_code=201)
async def create_project(payload: ProjectCreate):
    try:
        url = normalize_url(payload.website_url)
        validate_public_destination(url)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc
    project = Project(name=payload.name.strip(), website_url=url, domain=domain_from_url(url), description=payload.description.strip())
    await project.insert()
    return project_out(project)


@router.get("/projects")
async def list_projects(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    projects = await Project.find().sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [project_out(p) for p in projects], "limit": limit, "offset": offset,
            "total": await Project.count()}


@router.get("/projects/{project_id}")
async def get_project(project_id: str):
    return project_out(await require_project(project_id))


@router.put("/projects/{project_id}")
async def update_project(project_id: str, payload: ProjectUpdate):
    project = await require_project(project_id)
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "website_url" in updates:
        try:
            url = normalize_url(updates["website_url"])
            validate_public_destination(url)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        updates["website_url"], updates["domain"] = url, domain_from_url(url)
    for key, value in updates.items():
        setattr(project, key, value.strip() if isinstance(value, str) else value)
    project.updated_at = datetime.now(timezone.utc)
    await project.save()
    return project_out(project)


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: str):
    project = await require_project(project_id)
    pid = str(project.id)
    source_workspaces = await SourceWorkspace.find(SourceWorkspace.project_id == pid).to_list()
    for model in (SourceFile, FixSuggestion, FileChange, CodeSnapshot, SandboxRun, BuildResult, FixHistory, VerificationRun):
        await model.find(model.project_id == pid).delete()
    for model in (GithubRepository, SourceWorkspace, FixJob):
        await model.find(model.project_id == pid).delete()
    for workspace in source_workspaces:
        shutil.rmtree(root_path_for(workspace.workspace_key), ignore_errors=True)
    for model in (CrawledPage, CrawlRun, AuditIssue, AuditReport, KeywordResearch, WebsiteKeywordPlan, AgentTask,
                  ProjectSearchConsole, SearchPerformanceSnapshot, URLInspection, SitemapRecord,
                  SitemapSubmission, IndexingIssue, SEORecommendation, MonitoringConfiguration, GoogleSyncJob):
        await model.find(model.project_id == pid).delete()
    await project.delete()
    return Response(status_code=204)


@router.post("/projects/{project_id}/crawl", status_code=202)
async def start_crawl(project_id: str):
    project = await require_project(project_id)
    task = await create_task(str(project.id), "crawl")
    await enqueue_task(task, crawl_job, [str(project.id), task.task_id])
    return task_out(task)


@router.post("/projects/{project_id}/audit", status_code=202)
async def start_audit(project_id: str):
    project = await require_project(project_id)
    task = await create_task(str(project.id), "audit")
    await enqueue_task(task, audit_job, [str(project.id), task.task_id])
    return task_out(task)


@router.get("/tasks/{task_id}")
async def get_task(task_id: str):
    task = await AgentTask.find_one(AgentTask.task_id == task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return task_out(task)


@router.post("/projects/{project_id}/agents/{agent_type}", status_code=202)
async def run_agent(project_id: str, agent_type: str):
    project = await require_project(project_id)
    jobs = {"aeo": aeo_job, "geo": geo_job, "recommendations": recommendations_job}
    if agent_type == "report":
        report = await AuditReport.find(AuditReport.project_id == str(project.id), AuditReport.status == "completed").sort("-created_at").first_or_none()
        if not report:
            raise HTTPException(409, "Run an audit before generating a report")
        task = await create_task(str(project.id), "report")
        await enqueue_task(task, report_job, [str(project.id), task.task_id, str(report.id)])
        return task_out(task)
    if agent_type not in jobs:
        raise HTTPException(422, "Supported agent types are aeo, geo, recommendations, and report")
    task = await create_task(str(project.id), agent_type)
    await enqueue_task(task, jobs[agent_type], [str(project.id), task.task_id])
    return task_out(task)


@router.get("/crawls/{crawl_id}")
async def get_crawl(crawl_id: str):
    if not ObjectId.is_valid(crawl_id):
        raise HTTPException(404, "Crawl not found")
    crawl = await CrawlRun.get(crawl_id)
    if not crawl:
        raise HTTPException(404, "Crawl not found")
    return serialize_doc(crawl)


@router.get("/projects/{project_id}/pages")
async def list_pages(project_id: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    await require_project(project_id)
    items = await CrawledPage.find(CrawledPage.project_id == project_id).sort("-crawled_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "limit": limit, "offset": offset,
            "total": await CrawledPage.find(CrawledPage.project_id == project_id).count()}


@router.get("/audits/{audit_id}")
async def get_audit(audit_id: str):
    if not ObjectId.is_valid(audit_id):
        raise HTTPException(404, "Audit report not found")
    report = await AuditReport.get(audit_id)
    if not report:
        raise HTTPException(404, "Audit report not found")
    issues = await AuditIssue.find(AuditIssue.audit_id == audit_id).to_list()
    return {**serialize_doc(report), "issues": [serialize_doc(item) for item in issues]}


@router.get("/projects/{project_id}/issues")
async def list_issues(project_id: str, severity: str | None = None, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    await require_project(project_id)
    query = AuditIssue.find(AuditIssue.project_id == project_id)
    if severity:
        if severity not in {"Critical", "High", "Medium", "Low", "Informational"}:
            raise HTTPException(422, "Invalid severity")
        query = AuditIssue.find(AuditIssue.project_id == project_id, AuditIssue.severity == severity)
    total = await query.count()
    items = await query.sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "limit": limit, "offset": offset,
            "total": total}


async def _pages_for_report(project_id: str, report: AuditReport) -> list[CrawledPage]:
    pages = await CrawledPage.find(CrawledPage.project_id == project_id, CrawledPage.crawl_id == report.crawl_id).to_list()
    if pages:
        return pages
    return await CrawledPage.find(CrawledPage.project_id == project_id).sort("-crawled_at").limit(20).to_list()


async def _ensure_ai_suggestions(project: Project, kind: str, stored: dict[str, Any], pages: list[CrawledPage],
                                 report: AuditReport | None) -> dict[str, Any]:
    if stored.get("ai_status") == "ok" and (stored.get("ai_suggestions") or stored.get("optimization_opportunities")):
        if suggestions_are_grounded(stored, pages):
            if not stored.get("ai_suggestions") and stored.get("optimization_opportunities"):
                stored["ai_suggestions"] = stored.get("optimization_opportunities")
            return attach_issue_solutions(stored)
    if stored.get("ai_status") == "unavailable" and stored.get("ai_error"):
        return attach_issue_solutions(stored)
    stored.update(await generate_analysis_suggestions(kind, project, stored, pages))
    attach_issue_solutions(stored)
    if report is not None:
        setattr(report, kind, {key: value for key, value in stored.items() if key not in {"available", "source"}})
        report.updated_at = datetime.now(timezone.utc)
        await report.save()
    return stored


async def _stored_or_recomputed(project_id: str, kind: str) -> dict[str, Any]:
    project = await require_project(project_id)
    report = await AuditReport.find(AuditReport.project_id == project_id, AuditReport.status == "completed").sort("-created_at").first_or_none()
    if not report:
        return {"available": False, "message": "Run an audit or start a live analysis for this website."}
    stored = dict(getattr(report, kind) or {})
    pages = await _pages_for_report(project_id, report)
    if stored.get("score") is None:
        if pages:
            stored = analyze_aeo(pages) if kind == "aeo" else analyze_geo(pages, project.domain)
    stored["available"] = True
    stored.setdefault("source", "latest_audit")
    return await _ensure_ai_suggestions(project, kind, stored, pages, report)


@router.get("/projects/{project_id}/aeo")
async def get_aeo(project_id: str):
    await require_project(project_id)
    return await _stored_or_recomputed(project_id, "aeo")


@router.get("/projects/{project_id}/geo")
async def get_geo(project_id: str):
    await require_project(project_id)
    return await _stored_or_recomputed(project_id, "geo")


@router.post("/projects/{project_id}/aeo")
async def run_aeo(project_id: str, payload: SiteAnalysisRequest = SiteAnalysisRequest()):
    project = await require_project(project_id)
    try:
        return await run_aeo_analysis(project, payload.url, payload.max_pages)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/projects/{project_id}/geo")
async def run_geo(project_id: str, payload: SiteAnalysisRequest = SiteAnalysisRequest()):
    project = await require_project(project_id)
    try:
        return await run_geo_analysis(project, payload.url, payload.max_pages)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/projects/{project_id}/keywords", status_code=202)
async def create_keywords(project_id: str, payload: KeywordRequest):
    project = await require_project(project_id)
    task = await create_task(str(project.id), "keywords")
    await enqueue_task(task, keyword_job, [str(project.id), task.task_id, payload.seed_keyword, payload.target_language,
                                           payload.target_country, payload.context])
    return task_out(task)


@router.get("/projects/{project_id}/keywords")
async def list_keywords(project_id: str, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    await require_project(project_id)
    query = KeywordResearch.find(KeywordResearch.project_id == project_id)
    total = await query.count()
    items = await query.sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "total": total, "limit": limit, "offset": offset}


async def _keyword_plan_context(project: Project, country: str):
    pages = await CrawledPage.find(CrawledPage.project_id == str(project.id)).sort("-crawled_at").limit(20).to_list()
    research = await KeywordResearch.find(KeywordResearch.project_id == str(project.id)).sort("-created_at").limit(3).to_list()
    snapshot = await SearchPerformanceSnapshot.find(SearchPerformanceSnapshot.project_id == str(project.id)).sort("-synced_at").first_or_none()
    return pages, research, snapshot, country.strip()


@router.get("/projects/{project_id}/keyword-plan")
async def get_keyword_plan(project_id: str, target_country: str = Query("", max_length=80)):
    project = await require_project(project_id)
    country = target_country.strip()
    plan = await WebsiteKeywordPlan.find_one(WebsiteKeywordPlan.project_id == str(project.id),
                                             WebsiteKeywordPlan.target_country == country)
    if not plan:
        return {"available": False, "project_id": str(project.id), "target_country": country,
                "message": "Select a website to generate AI keyword suggestions."}
    return {"available": True, "project_id": plan.project_id, "target_country": plan.target_country,
            "updated_at": plan.updated_at, "cached": True, **plan.payload}


@router.post("/projects/{project_id}/keyword-plan")
async def create_keyword_plan(project_id: str, payload: WebsiteKeywordPlanRequest = WebsiteKeywordPlanRequest()):
    project = await require_project(project_id)
    country = payload.target_country.strip()
    existing = await WebsiteKeywordPlan.find_one(WebsiteKeywordPlan.project_id == str(project.id),
                                                 WebsiteKeywordPlan.target_country == country)
    if existing and not payload.refresh:
        return {"available": True, "project_id": existing.project_id, "target_country": existing.target_country,
                "updated_at": existing.updated_at, "cached": True, **existing.payload}
    pages, research, snapshot, country = await _keyword_plan_context(project, country)
    result = await generate_website_keywords(project, country, pages, research, snapshot)
    if not result.get("ok"):
        return {"available": False, "project_id": str(project.id), "target_country": country, "cached": False, **result}
    if existing:
        existing.payload = result
        existing.provider = str(result.get("provider") or "")
        existing.updated_at = datetime.now(timezone.utc)
        await existing.save()
        plan = existing
    else:
        plan = WebsiteKeywordPlan(project_id=str(project.id), target_country=country, payload=result,
                                  provider=str(result.get("provider") or ""))
        await plan.insert()
    return {"available": True, "project_id": plan.project_id, "target_country": plan.target_country,
            "updated_at": plan.updated_at, "cached": False, **plan.payload}


@router.get("/projects/{project_id}/reports")
async def list_reports(project_id: str, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    await require_project(project_id)
    query = AuditReport.find(AuditReport.project_id == project_id)
    total = await query.count()
    items = await query.sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "total": total, "limit": limit, "offset": offset}


@router.get("/reports/{report_id}")
async def get_report(report_id: str):
    return await get_audit(report_id)


@router.get("/reports/{report_id}/download")
async def download_report(report_id: str, format: str = Query("json", pattern="^(json|pdf)$")):
    if not ObjectId.is_valid(report_id):
        raise HTTPException(404, "Report not found")
    report = await AuditReport.get(report_id)
    if not report:
        raise HTTPException(404, "Report not found")
    issues = await AuditIssue.find(AuditIssue.audit_id == report_id).to_list()
    data = {**serialize_doc(report), "issues": [serialize_doc(item) for item in issues]}
    if format == "json":
        return Response(json.dumps(data, indent=2, default=str), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="seo-report-{report_id}.json"'})
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, pagesize=letter)
    _, height = letter
    y = height - 50
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(48, y, "Website Audit Report")
    y -= 30
    pdf.setFont("Helvetica", 10)
    website = report.summary.get("website", {})
    lines = [f"Project: {website.get('name', report.project_id)}", f"Website: {website.get('url', '')}",
             f"Status: {report.status}", f"Score: {report.score if report.score is not None else 'Not scored'}",
             f"Pages crawled: {report.summary.get('pages_crawled', 0)}", f"Issues: {report.summary.get('issues_total', len(issues))}", "", "Findings:"]
    lines.extend(["", "AEO recommendations:"])
    lines.extend(str(item) for item in report.aeo.get("recommendations", []))
    lines.extend(["", "GEO recommendations:"])
    lines.extend(str(item) for item in report.geo.get("recommendations", []))
    if report.ai_summary and report.ai_summary.get("executive_summary"):
        lines.extend(["", "AI executive summary:", str(report.ai_summary["executive_summary"])])
        priorities = report.ai_summary.get("priorities", [])
        if priorities:
            lines.extend(["", "AI priorities:"])
            lines.extend(str(item) for item in priorities)
    keywords = report.summary.get("keyword_research", {}).get("suggestions", [])
    lines.extend(["", "Keyword suggestions (no live metrics):"])
    lines.extend(f"- {item.get('keyword', '')} ({item.get('intent', '')})" for item in keywords[:40])
    for item in issues[:100]:
        lines.extend([f"[{item.severity}] {item.title}", f"URL: {item.affected_url}", f"Evidence: {item.evidence}", f"Fix: {item.recommendation}", ""])
    for line in lines:
        for piece_start in range(0, max(1, len(line)), 100):
            if y < 45:
                pdf.showPage()
                y = height - 45
                pdf.setFont("Helvetica", 10)
            safe_line = line[piece_start:piece_start + 100].encode("latin-1", "replace").decode("latin-1")
            pdf.drawString(48, y, safe_line)
            y -= 14
    pdf.save()
    stream.seek(0)
    return StreamingResponse(stream, media_type="application/pdf",
                             headers={"Content-Disposition": f'attachment; filename="seo-report-{report_id}.pdf"'})


@router.get("/ai/status")
async def ai_status():
    await ai_manager.refresh_runtime()
    return ai_manager.public_status()


@router.get("/ai/providers")
async def ai_providers():
    status = ai_manager.public_status()
    return {"providers": [{"name": "groq", **status["groq"]}, {"name": "gemini", **status["gemini"]},
                          {"name": "ollama", **status["ollama"]}],
            "primary": status["primary_provider"]}


@router.post("/ai/test-connection")
async def ai_test_connection():
    try:
        result = await ai_manager.generate("Return JSON with status='ok' and a short message.", "Confirm that the configured provider connection succeeded.", AIConnectionPayload)
        return {"ok": True, "provider": result.provider, "model": result.model, "content": result.content}
    except AIUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.put("/ai/gemini")
async def update_gemini_config(payload: GeminiConfigPayload):
    updates: dict[str, Any] = {}
    if payload.model:
        updates["gemini_model"] = payload.model.strip()
    if payload.api_key is not None:
        key = payload.api_key.strip()
        if key:
            updates["gemini_api_key_encrypted"] = encrypt_secret(key)
        else:
            updates["gemini_api_key_encrypted"] = ""
            settings.gemini_api_key = ""
    if not updates:
        raise HTTPException(422, "Provide a Gemini model or API key to update")
    await save_runtime_settings(updates)
    status = ai_manager.public_status()
    return {"ok": True, "gemini": status["gemini"]}


@router.get("/ai/ollama/status")
async def get_ollama_status():
    await ai_manager.refresh_runtime()
    return await ollama_status()


@router.get("/ai/ollama/models")
async def get_ollama_models():
    await ai_manager.refresh_runtime()
    return await list_models()


@router.post("/ai/ollama/pull")
async def pull_ollama_model(payload: OllamaModelPayload):
    try:
        return await pull_model(payload.model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OllamaUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.put("/ai/ollama")
async def select_ollama_model(payload: OllamaSelectPayload):
    try:
        selected = await ensure_selectable_model(payload.model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OllamaUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    updates: dict[str, Any] = {"ollama_model": selected, "ollama_enabled": payload.enabled}
    if payload.base_url:
        updates["ollama_base_url"] = payload.base_url.strip()
    await save_runtime_settings(updates)
    return {"ok": True, "ollama": ai_manager.public_status()["ollama"], "status": await ollama_status()}


@router.put("/ai/source-provider")
async def set_source_provider(payload: SourceProviderPayload):
    await ai_manager.refresh_runtime()
    if payload.provider == "external":
        await save_runtime_settings({"ollama_enabled": False})
        return {"ok": True, "source_provider": "external", "ollama": ai_manager.public_status()["ollama"]}
    try:
        selected = await ensure_selectable_model(settings.ollama_model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OllamaUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    await save_runtime_settings({"ollama_model": selected, "ollama_enabled": True})
    return {"ok": True, "source_provider": "local", "ollama": ai_manager.public_status()["ollama"]}


@router.post("/ai/ollama/test")
async def test_ollama_model(payload: OllamaModelPayload | None = None):
    try:
        return await test_model(payload.model if payload else None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OllamaUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/settings")
async def get_settings():
    return {"app_env": settings.app_env, "crawler_max_pages": settings.crawler_max_pages,
            "crawler_delay": settings.crawler_delay, "crawler_max_concurrency": settings.crawler_max_concurrency,
            "ai": ai_manager.public_status()}

