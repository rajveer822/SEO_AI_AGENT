from __future__ import annotations

import json
import logging
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from bson import ObjectId
from fastapi import APIRouter, Cookie, HTTPException, Query, Response
from fastapi.responses import RedirectResponse
from pydantic import ValidationError

from app.agents.ai import AIUnavailable
from app.core.config import settings
from app.models.documents import (
    AgentTask, CrawlRun, CrawledPage, FixJob, GoogleConnection, GoogleOAuthState,
    GoogleSyncJob, IndexingIssue, MonitoringConfiguration, Project, ProjectSearchConsole,
    SEORecommendation, SearchPerformanceSnapshot, SitemapRecord, SitemapSubmission,
    SourceWorkspace, URLInspection, User,
)
from app.schemas.search_console import InspectionRequest, MonitoringRequest, PropertySelection, SitemapSubmissionRequest
from app.services.google_search_console import (
    GoogleAPIError, READ_SCOPE, WRITE_SCOPE, authorization_uri,
    configured, create_session_cookie, encrypt_token, exchange_code, hash_state,
    normalize_google_error, revoke_connection, session_user_id, verify_identity_token,
    verify_userinfo,
)
from app.services.search_console import (
    date_range, detect_indexing_issues, generate_recommendations,
    inspection_out, inspect_url, property_contains_url,
    property_type, sync_performance, sync_sitemaps, validate_sitemap_for_submit,
)
from app.tasks.search_console_jobs import inspect_urls_job, search_console_sync_job
from app.tasks.source_jobs import generate_source_fixes_job
from app.services import source_code

router = APIRouter(prefix="/api/search-console", tags=["Google Search Console"])
COOKIE_NAME = "seo_gsc_session"
logger = logging.getLogger(__name__)


def now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """Normalize MongoDB datetimes; legacy naive values are stored UTC by this app."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def require_google_config() -> None:
    if not configured():
        raise HTTPException(503, "Google Search Console is not configured. Set the server-side Google OAuth environment variables.")


async def current_user(cookie: str | None) -> User:
    user_id = session_user_id(cookie)
    user = await User.get(user_id) if user_id and ObjectId.is_valid(user_id) else None
    if not user:
        raise HTTPException(401, "Connect a Google account to start a Search Console session.")
    return user


async def require_project(project_id: str) -> Project:
    if not ObjectId.is_valid(project_id):
        raise HTTPException(404, "Project not found")
    project = await Project.get(project_id)
    if not project:
        raise HTTPException(404, "Project not found")
    return project


async def require_connection(user_id: str, connection_id: str) -> GoogleConnection:
    if not ObjectId.is_valid(connection_id):
        raise HTTPException(404, "Google connection not found")
    connection = await GoogleConnection.find_one(GoogleConnection.id == ObjectId(connection_id),
                                                 GoogleConnection.user_id == user_id)
    if not connection:
        raise HTTPException(404, "Google connection not found")
    return connection


async def require_association(user_id: str, project_id: str) -> tuple[Project, ProjectSearchConsole, GoogleConnection]:
    project = await require_project(project_id)
    association = await ProjectSearchConsole.find_one(ProjectSearchConsole.user_id == user_id,
                                                      ProjectSearchConsole.project_id == project_id)
    if not association:
        raise HTTPException(409, "Select an accessible Search Console property for this project first.")
    connection = await require_connection(user_id, association.connection_id)
    return project, association, connection


def connection_out(connection: GoogleConnection) -> dict[str, Any]:
    return {"id": str(connection.id), "email": connection.email, "status": connection.status,
            "scopes": connection.scopes, "created_at": connection.created_at,
            "updated_at": connection.updated_at, "last_error": connection.last_error,
            "can_submit_sitemaps": WRITE_SCOPE in connection.scopes}


def association_out(association: ProjectSearchConsole, connection: GoogleConnection) -> dict[str, Any]:
    return {"id": str(association.id), "project_id": association.project_id,
            "connection_id": str(connection.id), "account_email": connection.email,
            "site_url": association.site_url, "property_type": association.property_type,
            "permission_level": association.permission_level, "connection_status": connection.status,
            "last_successful_sync": association.last_successful_sync}


def job_out(job: GoogleSyncJob) -> dict[str, Any]:
    return {"job_id": job.job_id, "project_id": job.project_id, "job_type": job.job_type,
            "status": job.status, "progress": job.progress, "message": job.message,
            "processed": job.processed, "total": job.total, "error": job.error,
            "created_at": job.created_at, "updated_at": job.updated_at, "completed_at": job.completed_at}


def record_out(item: Any) -> dict[str, Any]:
    data = item.model_dump(mode="json")
    data["id"] = str(item.id)
    return data


def set_session_cookie(response: Response, user: User) -> None:
    response.set_cookie(COOKIE_NAME, create_session_cookie(str(user.id)), httponly=True,
                        secure=settings.app_env.lower() not in {"development", "local", "test"},
                        samesite="lax", max_age=30 * 24 * 60 * 60, path="/")


def oauth_redirect(url: str) -> RedirectResponse:
    response = RedirectResponse(url, status_code=303)
    response.delete_cookie("seo_gsc_oauth_state", path="/api/search-console/oauth/callback")
    return response


@router.get("/oauth/authorize")
async def authorize_google(project_id: str | None = None,
                           sitemap_write: bool = False,
                           connection_id: str | None = None,
                           session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    require_google_config()
    user_id = session_user_id(session)
    if user_id:
        user = await User.get(user_id) if ObjectId.is_valid(user_id) else None
        if not user:
            user_id = None
    if project_id:
        await require_project(project_id)
    login_hint = None
    if connection_id:
        if not user_id:
            raise HTTPException(401, "Connect a Google account before requesting broader sitemap permission.")
        login_hint = (await require_connection(user_id, connection_id)).email
    scopes = [READ_SCOPE] + ([WRITE_SCOPE] if sitemap_write else [])
    state = uuid.uuid4().hex + uuid.uuid4().hex
    document = GoogleOAuthState(state_hash=hash_state(state), user_id=user_id,
                                project_id=project_id, purpose="connect" if user_id else "login",
                                scopes=scopes, expires_at=now() + timedelta(minutes=10))
    await document.insert()
    response = RedirectResponse(authorization_uri(state, scopes, login_hint=login_hint), status_code=302)
    response.set_cookie("seo_gsc_oauth_state", state, httponly=True,
                        secure=settings.app_env.lower() not in {"development", "local", "test"},
                        samesite="lax", max_age=600, path="/api/search-console/oauth/callback")
    return response


@router.get("/oauth/callback")
async def oauth_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                         state_cookie: str | None = Cookie(default=None, alias="seo_gsc_oauth_state")):
    frontend = settings.frontend_origin.rstrip("/") + "/search-console"
<<<<<<< HEAD
    if not state or not state_cookie or not secrets.compare_digest(state, state_cookie):
        return oauth_redirect(frontend + "?google_error=invalid_state")
    stored = await GoogleOAuthState.find_one(GoogleOAuthState.state_hash == hash_state(state))
    expires_at = as_utc(stored.expires_at) if stored else None
    if not stored or stored.consumed_at or not expires_at or expires_at <= now():
        return oauth_redirect(frontend + "?google_error=invalid_state")
    stored.consumed_at = now()
    await stored.save()
    if error:
        return oauth_redirect(frontend + "?google_error=authorization_cancelled")
    if not code:
        return oauth_redirect(frontend + "?google_error=missing_code")
=======
>>>>>>> 7ee7e3073816b6842b2ed07626c8b324dd4aa4c8
    try:
        if not state or not state_cookie or not secrets.compare_digest(state, state_cookie):
            return oauth_redirect(frontend + "?google_error=invalid_state")
        stored = await GoogleOAuthState.find_one(GoogleOAuthState.state_hash == hash_state(state))
        if not stored or stored.consumed_at or stored.expires_at <= now():
            return oauth_redirect(frontend + "?google_error=invalid_state")
        stored.consumed_at = now()
        await stored.save()
        if error:
            return oauth_redirect(frontend + "?google_error=authorization_cancelled")
        if not code:
            return oauth_redirect(frontend + "?google_error=missing_code")
        token_data = await exchange_code(code)
        identity = (await verify_identity_token(token_data["id_token"])
                    if token_data.get("id_token")
                    else await verify_userinfo(token_data["access_token"]))
        if stored.purpose == "login":
            user = await User.find_one(User.email == identity["email"].lower())
            if user and user.google_subject and user.google_subject != identity["sub"]:
                raise GoogleAPIError(401, "This email is already linked to another Google identity.")
            if not user:
                user = User(email=identity["email"].lower(), google_subject=identity["sub"],
                            display_name=identity.get("name", ""))
                await user.insert()
            else:
                user.google_subject = identity["sub"]
                user.display_name = identity.get("name", user.display_name)
                user.updated_at = now()
                await user.save()
            user_id = str(user.id)
        else:
            user = await User.get(stored.user_id) if stored.user_id and ObjectId.is_valid(stored.user_id) else None
            if not user:
                raise GoogleAPIError(401, "Your application session expired. Connect Google again.")
            user_id = str(user.id)
        connection = await GoogleConnection.find_one(GoogleConnection.user_id == user_id,
                                                     GoogleConnection.google_subject == identity["sub"])
        granted = set((token_data.get("scope") or "").split()) | set(stored.scopes)
        if connection:
            connection.email = identity["email"].lower()
            connection.access_token_encrypted = encrypt_token(token_data["access_token"])
            if token_data.get("refresh_token"):
                connection.refresh_token_encrypted = encrypt_token(token_data["refresh_token"])
            connection.expires_at = now() + timedelta(seconds=int(token_data.get("expires_in", 3600)))
            connection.scopes = sorted(set(connection.scopes) | granted)
            connection.status, connection.last_error, connection.updated_at = "connected", None, now()
            await connection.save()
        else:
            connection = GoogleConnection(user_id=user_id, google_subject=identity["sub"], email=identity["email"].lower(),
                                          access_token_encrypted=encrypt_token(token_data["access_token"]),
                                          refresh_token_encrypted=encrypt_token(token_data["refresh_token"]) if token_data.get("refresh_token") else None,
                                          expires_at=now() + timedelta(seconds=int(token_data.get("expires_in", 3600))),
                                          scopes=sorted(granted))
            await connection.insert()
        response = RedirectResponse(frontend + "?google_connected=1", status_code=303)
        set_session_cookie(response, user)
        response.delete_cookie("seo_gsc_oauth_state", path="/api/search-console/oauth/callback")
        return response
    except GoogleAPIError as exc:
        return oauth_redirect(frontend + "?google_error=" + quote(str(exc)[:180]))
    except Exception:
        logger.exception("Google Search Console OAuth callback failed")
        return oauth_redirect(frontend + "?google_error=authorization_failed")


@router.get("/status")
async def status(session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    if not session:
        return {"authenticated": False, "connections": [], "configured": configured()}
    user = await current_user(session)
    connections = await GoogleConnection.find(GoogleConnection.user_id == str(user.id)).sort("-created_at").to_list()
    return {"authenticated": True, "configured": configured(), "user": {"id": str(user.id), "email": user.email},
            "connections": [connection_out(item) for item in connections]}


@router.post("/disconnect/{connection_id}", status_code=204)
async def disconnect(connection_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    connection = await require_connection(str(user.id), connection_id)
    try:
        await revoke_connection(connection)
    except Exception:
        # Remove the locally held credentials even if Google's revocation endpoint is unavailable.
        pass
    await ProjectSearchConsole.find(ProjectSearchConsole.user_id == str(user.id),
                                    ProjectSearchConsole.connection_id == connection_id).delete()
    await connection.delete()
    return Response(status_code=204)


@router.get("/connections/{connection_id}/properties")
async def properties(connection_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    require_google_config()
    user = await current_user(session)
    connection = await require_connection(str(user.id), connection_id)
    from app.services.google_search_console import google_request
    try:
        result = await google_request(connection, "GET", "https://www.googleapis.com/webmasters/v3/sites")
    except Exception as exc:
        import logging
        logging.getLogger(__name__).exception("gsc_performance_failed project=%s view=%s", project_id, view)
        code, message = normalize_google_error(exc)
        raise HTTPException(code, message) from exc
    return {"items": [{"site_url": item.get("siteUrl"), "property_type": property_type(item.get("siteUrl", "")),
                       "permission_level": item.get("permissionLevel", "unknown"),
                       "platform_property": bool(item.get("platformProperty", False))}
                      for item in result.get("siteEntry", []) if item.get("siteUrl")]}


@router.put("/projects/{project_id}/property")
async def select_property(project_id: str, payload: PropertySelection,
                          session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project = await require_project(project_id)
    connection = await require_connection(str(user.id), payload.connection_id)
    from app.services.google_search_console import google_request
    try:
        result = await google_request(connection, "GET", "https://www.googleapis.com/webmasters/v3/sites")
    except Exception as exc:
        code, message = normalize_google_error(exc)
        raise HTTPException(code, message) from exc
    item = next((entry for entry in result.get("siteEntry", []) if entry.get("siteUrl") == payload.site_url), None)
    if not item:
        raise HTTPException(403, "This property was not returned by Google for the selected account. Check the account permissions.")
    permission = str(item.get("permissionLevel", "unknown"))
    if not property_contains_url(payload.site_url, project.website_url):
        raise HTTPException(422, "The Search Console property does not cover this project website URL.")
    association = await ProjectSearchConsole.find_one(ProjectSearchConsole.user_id == str(user.id),
                                                      ProjectSearchConsole.project_id == project_id)
    if association:
        association.connection_id = payload.connection_id
        association.site_url = payload.site_url
        association.permission_level = permission
        association.property_type = property_type(payload.site_url)
        association.updated_at = now()
        await association.save()
    else:
        association = ProjectSearchConsole(user_id=str(user.id), project_id=project_id,
                                           connection_id=payload.connection_id, site_url=payload.site_url,
                                           permission_level=permission, property_type=property_type(payload.site_url))
        await association.insert()
    return association_out(association, connection)


@router.get("/projects/{project_id}/property")
async def get_selected_property(project_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_project(project_id)
    association = await ProjectSearchConsole.find_one(ProjectSearchConsole.user_id == str(user.id),
                                                      ProjectSearchConsole.project_id == project_id)
    if not association:
        return {"connected": False, "property": None}
    connection = await require_connection(str(user.id), association.connection_id)
    return {"connected": True, "property": association_out(association, connection)}


@router.get("/projects/{project_id}/performance")
async def performance(project_id: str, period: str = Query("28d", pattern="^(7d|28d|3m|6m|custom)$"),
                      start_date: date | None = None, end_date: date | None = None,
                      view: str = Query("trend", pattern="^(trend|queries|pages|countries|devices|query_pages)$"),
                      sort_by: str = Query("clicks", pattern="^(clicks|impressions|ctr|position|query|page|country|device|date)$"),
                      order: str = Query("desc", pattern="^(asc|desc)$"),
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), force: bool = False,
                      session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, association, connection = await require_association(str(user.id), project_id)
    try:
        start, end = date_range(period, start_date, end_date)
        snapshot = await sync_performance(str(user.id), project, connection, association, start, end, force=force)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        logger.exception("Search Console performance request failed for project %s", project_id)
        code, message = normalize_google_error(exc)
        if settings.app_env.lower() in {"development", "local", "test"}:
            message = f"{message} ({type(exc).__name__}: {str(exc)[:180]})"
        raise HTTPException(code, message) from exc
    rows = snapshot.data.get(view, [])
    def sort_key(item: dict[str, Any]) -> tuple[int, int, float | str]:
        value = item.get(sort_by)
        if value is None:
            return (1, 1, "")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return (0, 0, float(value))
        return (0, 1, str(value))
    rows = sorted(rows, key=sort_key, reverse=order == "desc")
    return {"site_url": association.site_url, "period": period,
            "requested_date_range": {"start": snapshot.requested_start_date, "end": snapshot.requested_end_date},
            "actual_date_range": {"start": snapshot.actual_start_date, "end": snapshot.actual_end_date},
            "synced_at": snapshot.synced_at, "totals": snapshot.data.get("totals", {}),
            "view": view, "items": rows[offset:offset + limit], "total_rows": len(rows), "limit": limit, "offset": offset,
            "metadata": snapshot.data.get("metadata", {})}


@router.post("/projects/{project_id}/performance/sync", status_code=202)
async def queue_performance_sync(project_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, _, _ = await require_association(str(user.id), project_id)
    active = await GoogleSyncJob.find(GoogleSyncJob.user_id == str(user.id), GoogleSyncJob.project_id == project_id,
                                      GoogleSyncJob.job_type == "performance").sort("-created_at").first_or_none()
    if active and active.status in {"queued", "running"}:
        return job_out(active)
    job = GoogleSyncJob(job_id=str(uuid.uuid4()), user_id=str(user.id), project_id=str(project.id), job_type="performance")
    await job.insert()
    try:
        search_console_sync_job.apply_async(args=[job.job_id], task_id=job.job_id)
    except Exception as exc:
        job.status, job.error, job.message, job.updated_at = "failed", "Task queue unavailable", "Could not queue synchronization", now()
        await job.save()
        raise HTTPException(503, job.error) from exc
    return job_out(job)


@router.post("/projects/{project_id}/inspect", status_code=202)
async def inspect(project_id: str, payload: InspectionRequest,
                  session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, association, connection = await require_association(str(user.id), project_id)
    urls = list(dict.fromkeys(payload.urls))
    if not urls:
        crawl = await CrawlRun.find(CrawlRun.project_id == project_id, CrawlRun.status == "completed").sort("-completed_at").first_or_none()
        pages = (await CrawledPage.find(CrawledPage.project_id == project_id, CrawledPage.crawl_id == str(crawl.id))
                 .sort("-crawled_at").limit(100).to_list()) if crawl else []
        urls = list(dict.fromkeys(item.url for item in pages))
    if not urls:
        raise HTTPException(409, "Run a website crawl before inspecting discovered URLs.")
    if len(urls) == 1:
        try:
            record = await inspect_url(str(user.id), project, connection, association, urls[0], force=payload.force)
            return {"status": "completed", "items": [inspection_out(record)]}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            code, message = normalize_google_error(exc)
            raise HTTPException(code, message) from exc
    active = await GoogleSyncJob.find(GoogleSyncJob.user_id == str(user.id), GoogleSyncJob.project_id == project_id,
                                      GoogleSyncJob.job_type == "url_inspection").sort("-created_at").first_or_none()
    if active and active.status in {"queued", "running"}:
        return {"status": "queued", **job_out(active)}
    job = GoogleSyncJob(job_id=str(uuid.uuid4()), user_id=str(user.id), project_id=project_id,
                        job_type="url_inspection", total=min(len(urls), 100))
    await job.insert()
    try:
        inspect_urls_job.apply_async(args=[job.job_id, urls[:100], payload.force], task_id=job.job_id)
    except Exception as exc:
        job.status, job.error = "failed", "Task queue unavailable"
        await job.save()
        raise HTTPException(503, job.error) from exc
    return {"status": "queued", **job_out(job)}


@router.get("/projects/{project_id}/inspections")
async def list_inspections(project_id: str, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                           session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    query = URLInspection.find(URLInspection.user_id == str(user.id), URLInspection.project_id == project_id)
    items = await query.sort("-inspected_at").limit(5000).to_list()
    latest_by_url: dict[str, Any] = {}
    for item in items:
        latest_by_url.setdefault(item.url, item)
    latest = list(latest_by_url.values())
    counts: dict[str, int] = {}
    for item in latest:
        counts[item.status] = counts.get(item.status, 0) + 1
    counts["total_inspected"] = len(latest)
    crawl = await CrawlRun.find(CrawlRun.project_id == project_id, CrawlRun.status == "completed").sort("-completed_at").first_or_none()
    current_pages = (await CrawledPage.find(CrawledPage.project_id == project_id,
                                            CrawledPage.crawl_id == str(crawl.id)).to_list()) if crawl else []
    discovered = len({item.url for item in current_pages})
    discovered_inspected = len({item.url for item in current_pages} & set(latest_by_url))
    return {"items": [inspection_out(item) for item in latest[offset:offset + limit]],
            "total_inspected_urls": len(latest), "status_counts": counts,
            "discovered_urls": discovered, "discovered_inspected_urls": discovered_inspected,
            "limit": limit, "offset": offset}


@router.get("/projects/{project_id}/sitemaps")
async def list_sitemaps(project_id: str, refresh: bool = False,
                        session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, association, connection = await require_association(str(user.id), project_id)
    try:
        records = await sync_sitemaps(str(user.id), project, connection, association) if refresh else await SitemapRecord.find(
            SitemapRecord.user_id == str(user.id), SitemapRecord.project_id == project_id).sort("-checked_at").to_list()
    except Exception as exc:
        code, message = normalize_google_error(exc)
        raise HTTPException(code, message) from exc
    return {"items": [record_out(item) for item in records], "total": len(records),
            "can_submit": WRITE_SCOPE in connection.scopes and association.permission_level in {"siteOwner", "siteFullUser"},
            "last_sync": max((item.checked_at for item in records), default=None)}


@router.post("/projects/{project_id}/sitemaps/sync", status_code=202)
async def queue_sitemap_sync(project_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, _, _ = await require_association(str(user.id), project_id)
    active = await GoogleSyncJob.find(GoogleSyncJob.user_id == str(user.id), GoogleSyncJob.project_id == project_id,
                                      GoogleSyncJob.job_type == "sitemaps").sort("-created_at").first_or_none()
    if active and active.status in {"queued", "running"}:
        return job_out(active)
    job = GoogleSyncJob(job_id=str(uuid.uuid4()), user_id=str(user.id), project_id=str(project.id), job_type="sitemaps")
    await job.insert()
    try:
        search_console_sync_job.apply_async(args=[job.job_id, "sitemaps"], task_id=job.job_id)
    except Exception as exc:
        job.status, job.error = "failed", "Task queue unavailable"
        await job.save()
        raise HTTPException(503, job.error) from exc
    return job_out(job)


@router.post("/projects/{project_id}/sitemaps/submit")
async def submit_sitemap(project_id: str, payload: SitemapSubmissionRequest,
                         session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, association, connection = await require_association(str(user.id), project_id)
    if WRITE_SCOPE not in connection.scopes:
        raise HTTPException(403, "Sitemap submission requires the broader Search Console permission. Connect again and authorize sitemap submission.")
    if association.permission_level not in {"siteOwner", "siteFullUser"}:
        raise HTTPException(403, "Google reports insufficient property permissions for sitemap submission.")
    try:
        validated = await validate_sitemap_for_submit(association.site_url, payload.sitemap_url)
        from app.services.google_search_console import google_request, site_api_url
        await google_request(connection, "PUT", site_api_url(association.site_url, "sitemaps/" + quote(validated["url"], safe="")))
        submission = SitemapSubmission(user_id=str(user.id), project_id=project_id, site_url=association.site_url,
                                       sitemap_url=validated["url"], status="submitted",
                                       message="Google accepted the submission request. This does not guarantee indexing.")
        await submission.insert()
        return {"submission": record_out(submission), "validation": validated}
    except ValueError as exc:
        failed = SitemapSubmission(user_id=str(user.id), project_id=project_id, site_url=association.site_url,
                                   sitemap_url=payload.sitemap_url, status="failed", message=str(exc)[:300])
        await failed.insert()
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        code, message = normalize_google_error(exc)
        failed = SitemapSubmission(user_id=str(user.id), project_id=project_id, site_url=association.site_url,
                                   sitemap_url=payload.sitemap_url, status="failed", message=message[:300])
        await failed.insert()
        raise HTTPException(code, message) from exc


@router.get("/projects/{project_id}/sitemap-submissions")
async def sitemap_submission_history(project_id: str, limit: int = Query(50, ge=1, le=200),
                                     session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    query = SitemapSubmission.find(SitemapSubmission.user_id == str(user.id), SitemapSubmission.project_id == project_id)
    items = await query.sort("-created_at").limit(limit).to_list()
    return {"items": [record_out(item) for item in items], "total": await query.count()}


@router.get("/projects/{project_id}/issues")
async def indexing_issues(project_id: str, refresh: bool = False, limit: int = Query(100, ge=1, le=500),
                          offset: int = Query(0, ge=0), session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, association, _ = await require_association(str(user.id), project_id)
    if refresh:
        try:
            items = await detect_indexing_issues(str(user.id), project, association)
        except Exception as exc:
            raise HTTPException(502, "Indexing issue analysis could not be completed") from exc
    query = IndexingIssue.find(IndexingIssue.user_id == str(user.id), IndexingIssue.project_id == project_id,
                               IndexingIssue.status == "open")
    results = await query.sort("-last_checked_at").skip(offset).limit(limit).to_list()
    return {"items": [record_out(item) for item in results], "total": await query.count(), "limit": limit, "offset": offset}


@router.post("/projects/{project_id}/recommendations/generate", status_code=201)
async def recommendations(project_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    project, _, _ = await require_association(str(user.id), project_id)
    snapshot = await SearchPerformanceSnapshot.find(SearchPerformanceSnapshot.user_id == str(user.id),
                                                    SearchPerformanceSnapshot.project_id == project_id).sort("-synced_at").first_or_none()
    inspections = await URLInspection.find(URLInspection.user_id == str(user.id), URLInspection.project_id == project_id).sort("-inspected_at").limit(100).to_list()
    issues = await IndexingIssue.find(IndexingIssue.user_id == str(user.id), IndexingIssue.project_id == project_id,
                                      IndexingIssue.status == "open").sort("-last_checked_at").limit(100).to_list()
    try:
        items = await generate_recommendations(str(user.id), project, snapshot, inspections, issues)
    except (AIUnavailable, ValidationError) as exc:
        raise HTTPException(503, "AI recommendations are unavailable. Check the configured Gemini/Ollama provider and retry.") from exc
    return {"items": [record_out(item) for item in items], "total": len(items)}


@router.get("/projects/{project_id}/recommendations")
async def list_recommendations(project_id: str, limit: int = Query(50, ge=1, le=200),
                               session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    query = SEORecommendation.find(SEORecommendation.user_id == str(user.id), SEORecommendation.project_id == project_id)
    items = await query.sort("-created_at").limit(limit).to_list()
    return {"items": [record_out(item) for item in items], "total": await query.count()}


@router.get("/projects/{project_id}/keyword-opportunities")
async def keyword_opportunities(project_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    snapshot = await SearchPerformanceSnapshot.find(SearchPerformanceSnapshot.user_id == str(user.id),
                                                    SearchPerformanceSnapshot.project_id == project_id).sort("-synced_at").first_or_none()
    if not snapshot:
        return {"items": [], "message": "Sync Search Console performance data to view first-party query opportunities."}
    pairs = snapshot.data.get("query_pages", [])
    by_query: dict[str, list[dict[str, Any]]] = {}
    for row in pairs:
        by_query.setdefault(row.get("query", ""), []).append(row)
    low_ctr = sorted((row for row in snapshot.data.get("queries", []) if row.get("impressions", 0) > 0),
                     key=lambda row: row.get("ctr", 0))[:100]
    return {"items": [{"query": item.get("query"), "clicks": item.get("clicks", 0),
                       "impressions": item.get("impressions", 0), "ctr": item.get("ctr", 0),
                       "position": item.get("position", 0),
                       "pages": by_query.get(item.get("query", ""), []),
                       "cannibalization_signal": len({row.get("page") for row in by_query.get(item.get("query", ""), [])}) > 1}
                      for item in low_ctr], "synced_at": snapshot.synced_at,
            "date_range": {"start": snapshot.actual_start_date, "end": snapshot.actual_end_date},
            "external_metrics": "Search volume, CPC, and keyword difficulty are not available without an optional provider."}


@router.put("/projects/{project_id}/monitoring")
async def configure_monitoring(project_id: str, payload: MonitoringRequest,
                               session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    config = await MonitoringConfiguration.find_one(MonitoringConfiguration.user_id == str(user.id),
                                                     MonitoringConfiguration.project_id == project_id)
    if not config:
        config = MonitoringConfiguration(user_id=str(user.id), project_id=project_id)
    config.enabled = payload.enabled
    config.interval_hours = payload.interval_hours
    config.next_sync_at = now() + timedelta(hours=payload.interval_hours) if payload.enabled else None
    config.lease_until = None
    config.updated_at = now()
    await config.save() if config.id else await config.insert()
    return record_out(config)


@router.get("/projects/{project_id}/monitoring")
async def monitoring_status(project_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    config = await MonitoringConfiguration.find_one(MonitoringConfiguration.user_id == str(user.id),
                                                     MonitoringConfiguration.project_id == project_id)
    jobs = await GoogleSyncJob.find(GoogleSyncJob.user_id == str(user.id), GoogleSyncJob.project_id == project_id).sort("-created_at").limit(10).to_list()
    crawl_jobs = await AgentTask.find(AgentTask.project_id == project_id,
                                      AgentTask.task_type == "scheduled_crawl").sort("-created_at").limit(5).to_list()
    crawl = await CrawlRun.find(CrawlRun.project_id == project_id, CrawlRun.status == "completed").sort("-completed_at").first_or_none()
    return {"configuration": record_out(config) if config else None,
            "jobs": [job_out(item) for item in jobs],
            "crawl_jobs": [{"task_id": item.task_id, "status": item.status, "message": item.message,
                            "error": item.error, "created_at": item.created_at, "updated_at": item.updated_at}
                           for item in crawl_jobs],
            "last_successful_crawl": crawl.completed_at if crawl else None}


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    job = await GoogleSyncJob.find_one(GoogleSyncJob.job_id == job_id, GoogleSyncJob.user_id == str(user.id))
    if not job:
        raise HTTPException(404, "Search Console job not found")
    return job_out(job)


@router.post("/projects/{project_id}/issues/{issue_id}/code-fix", status_code=202)
async def start_code_fix(project_id: str, issue_id: str,
                         session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    user = await current_user(session)
    await require_association(str(user.id), project_id)
    issue = await IndexingIssue.find_one(IndexingIssue.id == ObjectId(issue_id) if ObjectId.is_valid(issue_id) else IndexingIssue.rule == "__missing__",
                                        IndexingIssue.user_id == str(user.id), IndexingIssue.project_id == project_id)
    if not issue:
        raise HTTPException(404, "Indexing issue not found")
    workspaces = await SourceWorkspace.find(SourceWorkspace.project_id == project_id,
                                            SourceWorkspace.status == "ready").sort("-created_at").limit(20).to_list()
    if not workspaces:
        raise HTTPException(409, "Upload or connect a source workspace for this project before generating a code fix.")
    chosen = None
    audit_item = None
    for workspace in workspaces:
        files = source_code.list_project_files(Path(workspace.root_path))
        audit_input = {"id": str(issue.id), "title": issue.title, "description": issue.probable_cause,
                       "evidence": json.dumps(issue.evidence, ensure_ascii=False), "recommendation": issue.recommendation,
                       "severity": issue.severity, "affected_url": issue.url, "rule": "gsc_" + issue.rule}
        analysis = source_code.analyze_source(Path(workspace.root_path), files, [audit_input])
        match = next((item for item in analysis.get("audit_issues", []) if item.get("audit_issue_id") == str(issue.id)), None)
        if match and match.get("file_path"):
            chosen, audit_item = workspace, match
            break
    if not chosen or not audit_item:
        raise HTTPException(409, "No matching source file was found for this URL. Review the issue manually or update the project source workspace.")
    current = chosen.analysis if isinstance(chosen.analysis, dict) else {}
    prior = current.get("audit_issues", [])
    current["audit_issues"] = [item for item in prior if item.get("id") != audit_item["id"]] + [audit_item]
    chosen.analysis = current
    chosen.updated_at = now()
    await chosen.save()
    job_id = str(uuid.uuid4())
    fix = FixJob(job_id=job_id, project_id=project_id, workspace_id=str(chosen.id), source_type=chosen.source_type,
                 repository_url=chosen.repository_url, local_branch=chosen.local_branch, issue_ids=[audit_item["id"]])
    await fix.insert()
    task = AgentTask(task_id=str(uuid.uuid4()), project_id=project_id, task_type="source_fix_generation")
    await task.insert()
    try:
        generate_source_fixes_job.apply_async(args=[str(chosen.id), job_id, task.task_id, project_id], task_id=task.task_id)
    except Exception as exc:
        fix.status, fix.error, fix.updated_at = "failed", "Task queue unavailable", now()
        await fix.save()
        task.status, task.error, task.updated_at = "failed", "Task queue unavailable", now()
        await task.save()
        raise HTTPException(503, "Task queue unavailable") from exc
    return {"job_id": job_id, "task_id": task.task_id, "workspace_id": str(chosen.id),
            "source_issue_id": audit_item["id"], "status": "generating",
            "message": "Fix suggestions are being generated for review. Applying changes still requires explicit approval."}
