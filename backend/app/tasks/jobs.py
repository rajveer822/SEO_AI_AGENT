import asyncio
from datetime import datetime, timezone
from app.database.connection import connect_database, close_database
from app.models.documents import AgentTask, AuditReport, CrawledPage, KeywordResearch, Project
from app.services.audit import execute_audit, execute_crawl, set_task
from app.agents.keywords import research_keywords
from app.agents.ai import ai_manager
from app.agents.analysis import analyze_aeo, analyze_geo
from app.schemas.api import ExecutiveSummaryPayload
from app.tasks.celery_app import celery_app


async def run_connected(operation):
    await connect_database()
    try:
        return await operation()
    finally:
        await close_database()


@celery_app.task(name="seo.crawl")
def crawl_job(project_id: str, task_id: str):
    return asyncio.run(run_connected(lambda: execute_crawl(project_id, task_id)))


@celery_app.task(name="seo.audit")
def audit_job(project_id: str, task_id: str):
    return asyncio.run(run_connected(lambda: execute_audit(project_id, task_id)))


@celery_app.task(name="seo.keywords")
def keyword_job(project_id: str, task_id: str, seed: str, language: str, country: str, context: str = ""):
    async def operation():
        task = await AgentTask.find_one(AgentTask.task_id == task_id)
        if not task:
            raise ValueError("Task no longer exists")
        try:
            project = await Project.get(project_id)
            if not project:
                raise ValueError("Project no longer exists")
            await set_task(task, "running", 15, "Generating keyword suggestions")
            pages = await CrawledPage.find(CrawledPage.project_id == project_id).sort("-crawled_at").limit(40).to_list()
            topics = "\n".join(f"{page.title}\n{' | '.join(page.h1 + page.h2[:4])}" for page in pages)
            suggestions, provider = await research_keywords(project, seed, language, country, context, topics)
            research = KeywordResearch(project_id=project_id, seed_keyword=seed, target_language=language,
                                       target_country=country, suggestions=suggestions, provider=provider, metrics_verified=False)
            await research.insert()
            await set_task(task, "completed", 100, "Keyword suggestions ready", str(research.id))
            return str(research.id)
        except Exception:
            await set_task(task, "failed", task.progress, "Keyword research failed",
                           error="Keyword research failed. Review backend logs for the internal cause.")
            raise
    return asyncio.run(run_connected(operation))


async def execute_analysis(project_id: str, task_id: str, kind: str) -> str:
    task = await AgentTask.find_one(AgentTask.task_id == task_id)
    if not task:
        raise ValueError("Analysis task no longer exists")
    try:
        project = await Project.get(project_id)
        report = await AuditReport.find(AuditReport.project_id == project_id, AuditReport.status == "completed").sort("-created_at").first_or_none()
        if not project or not report:
            raise ValueError("A completed audit is required before this analysis can run")
        await set_task(task, "running", 15, f"Running {kind} analysis")
        pages = await CrawledPage.find(CrawledPage.project_id == project_id, CrawledPage.crawl_id == report.crawl_id).to_list()
        if kind == "aeo":
            report.aeo = analyze_aeo(pages)
        elif kind == "geo":
            report.geo = analyze_geo(pages, project.domain)
        elif kind == "recommendations":
            prompt = f"Domain: {project.domain}\nAudit evidence: {report.summary}\nAEO: {report.aeo}\nGEO: {report.geo}"
            response = await ai_manager.generate(
                "Summarize only the supplied SEO crawl evidence. Do not invent facts or claim ranking guarantees. "
                "Return JSON with executive_summary (string), priorities (array of strings), and caveats (array of strings).",
                prompt, ExecutiveSummaryPayload,
            )
            report.ai_summary = {**response.content, "provider": response.provider, "model": response.model}
        else:
            raise ValueError("Unsupported analysis type")
        report.updated_at = datetime.now(timezone.utc)
        await report.save()
        await set_task(task, "completed", 100, f"{kind.title()} analysis completed", str(report.id))
        return str(report.id)
    except Exception:
        await set_task(task, "failed", task.progress, f"{kind.title()} analysis failed",
                       error=f"{kind.title()} analysis failed. Review backend logs for the internal cause.")
        raise


def analysis_task(kind: str, project_id: str, task_id: str):
    async def operation():
        return await execute_analysis(project_id, task_id, kind)
    return asyncio.run(run_connected(operation))


@celery_app.task(name="seo.aeo")
def aeo_job(project_id: str, task_id: str):
    return analysis_task("aeo", project_id, task_id)


@celery_app.task(name="seo.geo")
def geo_job(project_id: str, task_id: str):
    return analysis_task("geo", project_id, task_id)


@celery_app.task(name="seo.recommendations")
def recommendations_job(project_id: str, task_id: str):
    return analysis_task("recommendations", project_id, task_id)


@celery_app.task(name="seo.report")
def report_job(project_id: str, task_id: str, report_id: str):
    async def operation():
        task = await AgentTask.find_one(AgentTask.task_id == task_id)
        report = await AuditReport.get(report_id)
        if not task or not report or report.project_id != project_id:
            raise ValueError("Task or report no longer exists")
        await set_task(task, "completed", 100, "Saved audit report is ready", str(report.id))
        return str(report.id)
    return asyncio.run(run_connected(operation))

