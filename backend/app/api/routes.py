import io
import json
import shutil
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
from app.core.config import settings
from app.models.documents import (AgentTask, AuditIssue, AuditReport, BuildResult, CodeSnapshot, CrawlRun,
                                  CrawledPage, FileChange, FixHistory, FixJob, FixSuggestion, GithubRepository,
                                  KeywordResearch, Project, SandboxRun, SourceFile, SourceWorkspace)
from app.services.source_code import root_path_for
from app.schemas.api import AIConnectionPayload, KeywordRequest, ProjectCreate, ProjectUpdate, TaskOut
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
        job.apply_async(args=args, task_id=task.task_id)
    except Exception as exc:
        task.status, task.progress = "failed", 0
        task.message, task.error = "Task queue unavailable", "Redis or the Celery broker could not accept this task."
        task.updated_at = datetime.now(timezone.utc)
        await task.save()
        raise HTTPException(503, task.error) from exc


@router.get("/health")
async def health():
    try:
        result = await asyncio.to_thread(lambda: docker_status_job.apply_async().get(timeout=4, propagate=False))
        docker = result if isinstance(result, dict) else {"status": "worker_unavailable", "message": "Celery worker did not return Docker status."}
    except Exception:
        docker = {"status": "worker_unavailable", "message": "Celery worker is unavailable; check Redis and worker health."}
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
    for model in (SourceFile, FixSuggestion, FileChange, CodeSnapshot, SandboxRun, BuildResult, FixHistory):
        await model.find(model.project_id == pid).delete()
    for model in (GithubRepository, SourceWorkspace, FixJob):
        await model.find(model.project_id == pid).delete()
    for workspace in source_workspaces:
        shutil.rmtree(root_path_for(workspace.workspace_key), ignore_errors=True)
    for model in (CrawledPage, CrawlRun, AuditIssue, AuditReport, KeywordResearch, AgentTask):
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
    items = await query.sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "limit": limit, "offset": offset,
            "total": await query.count()}


@router.get("/projects/{project_id}/aeo")
async def get_aeo(project_id: str):
    await require_project(project_id)
    report = await AuditReport.find(AuditReport.project_id == project_id, AuditReport.status == "completed").sort("-created_at").first_or_none()
    return report.aeo if report else {"available": False, "message": "Run an audit to analyze crawled pages."}


@router.get("/projects/{project_id}/geo")
async def get_geo(project_id: str):
    await require_project(project_id)
    report = await AuditReport.find(AuditReport.project_id == project_id, AuditReport.status == "completed").sort("-created_at").first_or_none()
    return report.geo if report else {"available": False, "message": "Run an audit to analyze crawled pages."}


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
    items = await query.sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "total": await query.count(), "limit": limit, "offset": offset}


@router.get("/projects/{project_id}/reports")
async def list_reports(project_id: str, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    await require_project(project_id)
    query = AuditReport.find(AuditReport.project_id == project_id)
    items = await query.sort("-created_at").skip(offset).limit(limit).to_list()
    return {"items": [serialize_doc(item) for item in items], "total": await query.count(), "limit": limit, "offset": offset}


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


@router.get("/settings")
async def get_settings():
    return {"app_env": settings.app_env, "crawler_max_pages": settings.crawler_max_pages,
            "crawler_delay": settings.crawler_delay, "crawler_max_concurrency": settings.crawler_max_concurrency,
            "ai": ai_manager.public_status()}

