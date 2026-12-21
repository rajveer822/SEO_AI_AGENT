import logging
from datetime import datetime, timezone
from app.agents.ai import AIUnavailable, ai_manager
from app.agents.analysis import analyze_aeo, analyze_geo
from app.analyzers.seo import analyze_seo
from app.crawler.engine import WebsiteCrawler
from app.models.documents import AgentTask, AuditIssue, AuditReport, CrawlRun, CrawledPage, KeywordResearch, Project
from app.schemas.api import ExecutiveSummaryPayload

logger = logging.getLogger(__name__)


async def set_task(task: AgentTask, status: str, progress: int, message: str, result_id: str | None = None, error: str | None = None) -> None:
    task.status, task.progress, task.message = status, progress, message
    task.updated_at, task.result_id, task.error = datetime.now(timezone.utc), result_id, error
    await task.save()


async def execute_audit(project_id: str, task_id: str) -> str:
    task = await AgentTask.find_one(AgentTask.task_id == task_id)
    project = await Project.get(project_id)
    if not task or not project:
        raise ValueError("Audit task or project no longer exists")
    await set_task(task, "running", 5, "Starting website crawl")
    crawl = CrawlRun(project_id=project_id, start_url=project.website_url, status="running", started_at=datetime.now(timezone.utc))
    await crawl.insert()
    report = AuditReport(project_id=project_id, crawl_id=str(crawl.id), status="running")
    await report.insert()
    try:
        crawler = WebsiteCrawler()
        pages, crawl_errors = await crawler.crawl(project_id, str(crawl.id), project.website_url)
        crawl.pages_discovered = len(pages)
        crawl.pages_crawled = sum(1 for page in pages if not page.crawl_error)
        crawl.errors = crawl_errors
        crawl.status, crawl.completed_at = "completed", datetime.now(timezone.utc)
        crawl.updated_at = crawl.completed_at
        await crawl.save()
        if pages:
            await CrawledPage.insert_many(pages)
        await set_task(task, "running", 65, "Applying SEO, AEO, and GEO checks")
        robots_problem = next((e["error"] for e in crawl_errors if e.get("kind") == "robots"), "")
        sitemap_problem = next((e["error"] for e in crawl_errors if e.get("kind") == "sitemap"), "")
        seo_findings = analyze_seo(pages, robots_problem=robots_problem, sitemap_problem=sitemap_problem)
        aeo_result = analyze_aeo(pages)
        geo_result = analyze_geo(pages, project.domain)
        issue_docs = [AuditIssue(project_id=project_id, audit_id=str(report.id), **finding) for finding in seo_findings]
        if issue_docs:
            await AuditIssue.insert_many(issue_docs)
        keyword_research = await KeywordResearch.find(KeywordResearch.project_id == project_id).sort("-created_at").first_or_none()
        weighted = {"Critical": 15, "High": 8, "Medium": 4, "Low": 2, "Informational": 1}
        penalty = sum(weighted.get(item["severity"], 0) for item in seo_findings)
        score = max(0, 100 - min(100, round(penalty / max(1, len(pages)))))
        report.summary = {"website": {"name": project.name, "url": project.website_url, "domain": project.domain},
                          "crawl": {"pages_crawled": len(pages), "pages_discovered": len(pages), "errors": len(crawl_errors)},
                          "keyword_research": ({"seed_keyword": keyword_research.seed_keyword,
                                                "provider": keyword_research.provider,
                                                "metrics_verified": keyword_research.metrics_verified,
                                                "suggestions": keyword_research.suggestions}
                                               if keyword_research else {"suggestions": [], "metrics_verified": False}),
                          "pages_crawled": len(pages), "pages_discovered": len(pages), "issues_total": len(seo_findings),
                          "severity_counts": {level: sum(1 for issue in seo_findings if issue["severity"] == level)
                                              for level in ("Critical", "High", "Medium", "Low", "Informational")},
                          "crawl_errors": len(crawl_errors)}
        report.aeo, report.geo, report.score = aeo_result, geo_result, score
        report.issue_ids = [str(item.id) for item in issue_docs]
        report.status = "completed"
        report.completed_at = datetime.now(timezone.utc)
        report.updated_at = report.completed_at
        try:
            system = "Summarize only the supplied SEO crawl evidence. Do not claim ranking guarantees or invent facts. Return JSON with executive_summary (string), priorities (array of strings), and caveats (array of strings)."
            prompt = f"Domain: {project.domain}\nCrawled pages: {len(pages)}\nSEO issue summary: {report.summary}\nAEO signals: {aeo_result}\nGEO signals: {geo_result}"
            response = await ai_manager.generate(system, prompt, ExecutiveSummaryPayload)
            report.ai_summary = {**response.content, "provider": response.provider, "model": response.model}
        except AIUnavailable as exc:
            report.ai_summary = {"available": False, "message": str(exc)}
        await report.save()
        project.last_audit_at = report.completed_at
        project.updated_at = report.completed_at
        await project.save()
        await set_task(task, "completed", 100, "Audit completed", str(report.id))
        return str(report.id)
    except Exception as exc:
        logger.error("Audit job failed for project %s (%s)", project_id, type(exc).__name__)
        report.status = "failed"
        report.summary = {"error": "The audit task failed. Review backend logs for the internal cause."}
        report.completed_at = datetime.now(timezone.utc)
        report.updated_at = report.completed_at
        await report.save()
        crawl.status = "failed"
        crawl.completed_at = datetime.now(timezone.utc)
        crawl.updated_at = crawl.completed_at
        await crawl.save()
        await set_task(task, "failed", task.progress, "Audit failed", error="The audit task failed. Review backend logs for the internal cause.")
        raise


async def execute_crawl(project_id: str, task_id: str) -> str:
    task = await AgentTask.find_one(AgentTask.task_id == task_id)
    project = await Project.get(project_id)
    if not task or not project:
        raise ValueError("Crawl task or project no longer exists")
    await set_task(task, "running", 5, "Starting website crawl")
    crawl = CrawlRun(project_id=project_id, start_url=project.website_url, status="running", started_at=datetime.now(timezone.utc))
    await crawl.insert()
    try:
        pages, errors = await WebsiteCrawler().crawl(project_id, str(crawl.id), project.website_url)
        if pages:
            await CrawledPage.insert_many(pages)
        crawl.pages_discovered, crawl.pages_crawled, crawl.errors = len(pages), sum(not p.crawl_error for p in pages), errors
        crawl.status, crawl.completed_at = "completed", datetime.now(timezone.utc)
        crawl.updated_at = crawl.completed_at
        await crawl.save()
        await set_task(task, "completed", 100, "Crawl completed", str(crawl.id))
        return str(crawl.id)
    except Exception as exc:
        logger.error("Crawl job failed for project %s (%s)", project_id, type(exc).__name__)
        crawl.status, crawl.completed_at = "failed", datetime.now(timezone.utc)
        crawl.updated_at = crawl.completed_at
        crawl.errors = [{"error": "The crawl task failed. Review backend logs for the internal cause."}]
        await crawl.save()
        await set_task(task, "failed", 10, "Crawl failed", error="The crawl task failed. Review backend logs for the internal cause.")
        raise

