from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from redis.asyncio import Redis

from app.core.config import settings
from app.database.connection import close_database, connect_database
from app.models.documents import (
    AgentTask, CrawlRun, CrawledPage, GoogleConnection, GoogleSyncJob, IndexingIssue,
    MonitoringConfiguration, Project, ProjectSearchConsole, URLInspection,
)
from app.services.google_search_console import GoogleAPIError
from app.services.search_console import (
    date_range, detect_indexing_issues, inspect_url, sync_performance, sync_sitemaps,
)
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)


async def run_connected(operation):
    await connect_database()
    try:
        return await operation()
    finally:
        await close_database()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _owned_context(job: GoogleSyncJob):
    project = await Project.get(job.project_id)
    association = await ProjectSearchConsole.find_one(ProjectSearchConsole.user_id == job.user_id,
                                                      ProjectSearchConsole.project_id == job.project_id)
    connection = (await GoogleConnection.find_one(GoogleConnection.id == ObjectId(association.connection_id),
                                                  GoogleConnection.user_id == job.user_id)
                  if association and ObjectId.is_valid(association.connection_id) else None)
    if not project or not association or not connection:
        raise ValueError("The Search Console project connection is unavailable. Reconnect or select a property.")
    return project, association, connection


async def _perform_sync(job: GoogleSyncJob, kind: str = "all"):
    project, association, connection = await _owned_context(job)
    job.status, job.progress, job.message, job.started_at, job.updated_at = "running", 5, "Starting Search Console synchronization", utcnow(), utcnow()
    await job.save()
    if kind in {"all", "performance"}:
        start, end = date_range("28d")
        await sync_performance(job.user_id, project, connection, association, start, end, force=True)
        job.progress, job.message, job.updated_at = 45, "Search performance synchronized", utcnow()
        await job.save()
    if kind in {"all", "sitemaps"}:
        await sync_sitemaps(job.user_id, project, connection, association)
        job.progress, job.message, job.updated_at = 65, "Sitemap status synchronized", utcnow()
        await job.save()
    if kind == "all":
        now = utcnow()
        stale_before = now - timedelta(days=6)
        latest_crawl = await CrawlRun.find(CrawlRun.project_id == job.project_id,
                                           CrawlRun.status == "completed").sort("-completed_at").first_or_none()
        pages = (await CrawledPage.find(CrawledPage.project_id == job.project_id,
                                        CrawledPage.crawl_id == str(latest_crawl.id)).sort("-crawled_at").limit(1000).to_list()) if latest_crawl else []
        candidates, seen = [], set()
        for page in pages:
            if page.url not in seen:
                seen.add(page.url)
                last = await URLInspection.find(URLInspection.user_id == job.user_id,
                                                URLInspection.project_id == job.project_id,
                                                URLInspection.url == page.url).sort("-inspected_at").first_or_none()
                if not last or last.inspected_at < stale_before:
                    candidates.append(page.url)
            if len(candidates) >= 10:
                break
        for index, url in enumerate(candidates):
            await inspect_url(job.user_id, project, connection, association, url)
            job.progress = 65 + int(25 * (index + 1) / max(1, len(candidates)))
            job.processed = index + 1
            job.total = len(candidates)
            job.message = f"Inspected {job.processed} of {job.total} stale URLs"
            job.updated_at = utcnow()
            await job.save()
        await detect_indexing_issues(job.user_id, project, association)
    job.status, job.progress, job.message, job.completed_at, job.updated_at = "completed", 100, "Synchronization completed", utcnow(), utcnow()
    job.error = None
    await job.save()
    config = await MonitoringConfiguration.find_one(MonitoringConfiguration.user_id == job.user_id,
                                                    MonitoringConfiguration.project_id == job.project_id)
    if config:
        config.last_sync_at = config.last_success_at = utcnow()
        config.last_error = None
        config.last_job_id = job.job_id
        config.lease_until = None
        config.updated_at = utcnow()
        await config.save()
    return job.job_id


@celery_app.task(bind=True, name="gsc.sync", max_retries=4)
def search_console_sync_job(self, job_id: str, kind: str = "all"):
    async def operation():
        job = await GoogleSyncJob.find_one(GoogleSyncJob.job_id == job_id)
        if not job:
            raise ValueError("Search Console job no longer exists")
        try:
            return await _perform_sync(job, kind)
        except Exception as exc:
            final = self.request.retries >= self.max_retries
            job.status = "failed" if final else "queued"
            job.error = "Search Console synchronization failed" if final else None
            job.message = "Synchronization failed" if final else "Temporary error; retry scheduled"
            job.updated_at = utcnow()
            if final:
                job.completed_at = utcnow()
            await job.save()
            config = await MonitoringConfiguration.find_one(MonitoringConfiguration.user_id == job.user_id,
                                                            MonitoringConfiguration.project_id == job.project_id)
            if config:
                config.last_sync_at = utcnow()
                config.last_error = "Search Console synchronization failed" if final else config.last_error
                if final:
                    config.lease_until = None
                config.updated_at = utcnow()
                await config.save()
            logger.warning("Search Console sync failed for job %s (%s)", job_id[:8], type(exc).__name__)
            raise
    try:
        return asyncio.run(run_connected(operation()))
    except Exception as exc:
        if self.request.retries >= self.max_retries:
            raise
        raise self.retry(exc=exc, countdown=min(300, 15 * (2 ** self.request.retries)))


@celery_app.task(bind=True, name="gsc.inspect_urls", max_retries=4)
def inspect_urls_job(self, job_id: str, urls: list[str], force: bool = False):
    async def operation():
        job = await GoogleSyncJob.find_one(GoogleSyncJob.job_id == job_id)
        if not job:
            raise ValueError("Search Console job no longer exists")
        try:
            project, association, connection = await _owned_context(job)
            job.status, job.started_at, job.message, job.updated_at = "running", utcnow(), "Inspecting discovered URLs", utcnow()
            await job.save()
            for index, url in enumerate(urls[:100]):
                await inspect_url(job.user_id, project, connection, association, url, force=force)
                job.processed = index + 1
                job.total = min(len(urls), 100)
                job.progress = int(100 * job.processed / max(1, job.total))
                job.message = f"Inspected {job.processed} of {job.total} URLs"
                job.updated_at = utcnow()
                await job.save()
            await detect_indexing_issues(job.user_id, project, association)
            job.status, job.progress, job.message, job.completed_at, job.updated_at = "completed", 100, "URL inspection completed", utcnow(), utcnow()
            job.error = None
            await job.save()
            return job_id
        except Exception as exc:
            final = self.request.retries >= self.max_retries
            job.status = "failed" if final else "queued"
            job.error = "URL inspection failed" if final else None
            job.message = "Inspection failed" if final else "Temporary error; retry scheduled"
            job.updated_at = utcnow()
            if final:
                job.completed_at = utcnow()
            await job.save()
            logger.warning("Search Console inspection failed for job %s (%s)", job_id[:8], type(exc).__name__)
            raise
    try:
        return asyncio.run(run_connected(operation()))
    except Exception as exc:
        if self.request.retries >= self.max_retries:
            raise
        raise self.retry(exc=exc, countdown=min(300, 15 * (2 ** self.request.retries)))


@celery_app.task(name="gsc.monitoring_dispatch")
def monitoring_dispatch_job():
    async def operation():
        await connect_database()
        redis = Redis.from_url(settings.redis_url, decode_responses=True)
        lock = "gsc:monitoring-dispatch"
        try:
            if not await redis.set(lock, "1", nx=True, ex=240):
                return 0
            now = utcnow()
            configs = await MonitoringConfiguration.find(MonitoringConfiguration.enabled == True,
                                                          MonitoringConfiguration.next_sync_at <= now).limit(100).to_list()
            scheduled = 0
            for config in configs:
                if config.lease_until and config.lease_until > now:
                    continue
                job = GoogleSyncJob(job_id=str(uuid.uuid4()), user_id=config.user_id,
                                    project_id=config.project_id, job_type="scheduled_sync")
                await job.insert()
                config.lease_until = now + timedelta(minutes=20)
                config.next_sync_at = now + timedelta(hours=config.interval_hours)
                config.last_job_id = job.job_id
                config.updated_at = now
                await config.save()
                try:
                    search_console_sync_job.apply_async(args=[job.job_id, "all"], task_id=job.job_id)
                    scheduled += 1
                except Exception:
                    job.status, job.error, job.message, job.completed_at = "failed", "Task queue unavailable", "Could not queue scheduled synchronization", utcnow()
                    await job.save()
                    config.last_error = "Task queue unavailable"
                    config.lease_until = None
                    config.next_sync_at = now + timedelta(minutes=15)
                    await config.save()
                    continue
                active_crawl = await AgentTask.find(AgentTask.project_id == config.project_id,
                                                    AgentTask.task_type == "scheduled_crawl").sort("-created_at").first_or_none()
                if active_crawl and active_crawl.status in {"pending", "running"}:
                    continue
                crawl_task = AgentTask(task_id=str(uuid.uuid4()), project_id=config.project_id,
                                       task_type="scheduled_crawl")
                await crawl_task.insert()
                from app.tasks.jobs import crawl_job
                try:
                    crawl_job.apply_async(args=[config.project_id, crawl_task.task_id], task_id=crawl_task.task_id)
                except Exception:
                    crawl_task.status = "failed"
                    crawl_task.error = "Task queue unavailable"
                    crawl_task.message = "Scheduled crawl could not be queued"
                    crawl_task.updated_at = utcnow()
                    await crawl_task.save()
                    config.last_error = "Scheduled website crawl could not be queued"
                    config.updated_at = utcnow()
                    await config.save()
            return scheduled
        finally:
            await redis.delete(lock)
            await redis.aclose()
            await close_database()
    return asyncio.run(operation())
