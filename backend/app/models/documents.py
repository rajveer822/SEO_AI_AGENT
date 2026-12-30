from datetime import datetime, timezone
from typing import Any, Literal
from beanie import Document, Indexed
from pydantic import Field
from pymongo import IndexModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Document):
    email: Indexed(str, unique=True)
    google_subject: str | None = None
    display_name: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "users"


class GoogleConnection(Document):
    user_id: Indexed(str)
    google_subject: Indexed(str)
    email: str
    access_token_encrypted: str
    refresh_token_encrypted: str | None = None
    expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list)
    status: Literal["connected", "reconnect_required"] = "connected"
    last_error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "google_connections"
        indexes = [IndexModel([("user_id", 1), ("google_subject", 1)], unique=True), "status"]


class GoogleOAuthState(Document):
    state_hash: Indexed(str, unique=True)
    user_id: str | None = None
    project_id: str | None = None
    purpose: Literal["login", "connect"] = "login"
    scopes: list[str] = Field(default_factory=list)
    expires_at: datetime
    consumed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "google_oauth_states"
        indexes = [IndexModel([("expires_at", 1)], expireAfterSeconds=0)]


class ProjectSearchConsole(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    connection_id: Indexed(str)
    site_url: str
    permission_level: str
    property_type: Literal["domain", "url_prefix"]
    last_successful_sync: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "project_search_console"
        indexes = [IndexModel([("user_id", 1), ("project_id", 1)], unique=True), "connection_id"]


class SearchPerformanceSnapshot(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    connection_id: str
    site_url: str
    start_date: str
    end_date: str
    requested_start_date: str
    requested_end_date: str
    actual_start_date: str | None = None
    actual_end_date: str | None = None
    synced_at: datetime = Field(default_factory=utcnow)
    data: dict[str, Any] = Field(default_factory=dict)

    class Settings:
        name = "gsc_performance_snapshots"
        indexes = [IndexModel([("user_id", 1), ("project_id", 1), ("site_url", 1), ("start_date", 1), ("end_date", 1)], unique=True), "synced_at"]


class URLInspection(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    site_url: str
    url: Indexed(str)
    status: str = "Unknown or inspection unavailable"
    verdict: str = "VERDICT_UNSPECIFIED"
    coverage_state: str = ""
    inspection_result: dict[str, Any] = Field(default_factory=dict)
    inspected_at: datetime = Field(default_factory=utcnow)
    sync_job_id: str | None = None

    class Settings:
        name = "gsc_url_inspections"
        indexes = [IndexModel([("project_id", 1), ("url", 1), ("inspected_at", -1)]), "user_id"]


class SitemapRecord(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    site_url: str
    sitemap_url: Indexed(str)
    source: Literal["discovered", "google"] = "discovered"
    status: str = "discovered"
    metadata: dict[str, Any] = Field(default_factory=dict)
    checked_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "gsc_sitemaps"
        indexes = [IndexModel([("user_id", 1), ("project_id", 1), ("sitemap_url", 1)], unique=True)]


class SitemapSubmission(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    site_url: str
    sitemap_url: str
    status: Literal["submitted", "failed"]
    message: str = ""
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "gsc_sitemap_submissions"
        indexes = ["project_id", "created_at"]


class IndexingIssue(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    url: Indexed(str)
    rule: str
    title: str
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"]
    evidence: dict[str, Any] = Field(default_factory=dict)
    probable_cause: str = ""
    recommendation: str = ""
    code_fix_possible: bool = False
    status: Literal["open", "resolved"] = "open"
    last_checked_at: datetime = Field(default_factory=utcnow)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "gsc_indexing_issues"
        indexes = [IndexModel([("user_id", 1), ("project_id", 1), ("url", 1), ("rule", 1)], unique=True), "status"]


class SEORecommendation(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    title: str
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    expected_benefit: str = ""
    priority: Literal["High", "Medium", "Low"] = "Medium"
    affected_urls: list[str] = Field(default_factory=list)
    suggested_action: str = ""
    automatable: bool = False
    source: Literal["rule", "ai"] = "rule"
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "gsc_seo_recommendations"
        indexes = ["user_id", "project_id", "created_at"]


class MonitoringConfiguration(Document):
    user_id: Indexed(str)
    project_id: Indexed(str)
    enabled: bool = False
    interval_hours: int = 24
    next_sync_at: datetime | None = None
    lease_until: datetime | None = None
    last_sync_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    last_job_id: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "gsc_monitoring_configs"
        indexes = [IndexModel([("user_id", 1), ("project_id", 1)], unique=True), "next_sync_at"]


class GoogleSyncJob(Document):
    job_id: Indexed(str, unique=True)
    user_id: Indexed(str)
    project_id: Indexed(str)
    job_type: str
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    progress: int = 0
    message: str = "Queued"
    processed: int = 0
    total: int = 0
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "gsc_sync_jobs"
        indexes = ["user_id", "project_id", "status", "created_at"]


class Project(Document):
    name: str
    website_url: str
    domain: Indexed(str)
    description: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_audit_at: datetime | None = None

    class Settings:
        name = "projects"
        indexes = ["created_at"]


class CrawlRun(Document):
    project_id: Indexed(str)
    start_url: str
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    pages_discovered: int = 0
    pages_crawled: int = 0
    errors: list[dict[str, Any]] = Field(default_factory=list)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "crawls"
        indexes = ["created_at"]


class CrawledPage(Document):
    crawl_id: Indexed(str)
    project_id: Indexed(str)
    url: Indexed(str)
    final_url: str
    status_code: int | None = None
    response_time_ms: int | None = None
    content_type: str = ""
    title: str = ""
    meta_description: str = ""
    canonical_url: str = ""
    h1: list[str] = Field(default_factory=list)
    h2: list[str] = Field(default_factory=list)
    h3: list[str] = Field(default_factory=list)
    image_alts: list[str | None] = Field(default_factory=list)
    internal_links: list[str] = Field(default_factory=list)
    external_links: list[str] = Field(default_factory=list)
    robots_meta: str = ""
    viewport_present: bool = False
    noindex: bool = False
    json_ld: list[Any] = Field(default_factory=list)
    text_content: str = ""
    freshness_signals: list[str] = Field(default_factory=list)
    redirect_chain: list[str] = Field(default_factory=list)
    crawl_error: str = ""
    crawled_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "crawled_pages"
        indexes = []


class AuditIssue(Document):
    project_id: Indexed(str)
    audit_id: Indexed(str)
    title: str
    description: str
    severity: Literal["Critical", "High", "Medium", "Low", "Informational"]
    affected_url: str
    evidence: str
    recommendation: str
    rule: str
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "audit_issues"
        indexes = ["severity"]


class AuditReport(Document):
    project_id: Indexed(str)
    crawl_id: str
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    score: int | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
    aeo: dict[str, Any] = Field(default_factory=dict)
    geo: dict[str, Any] = Field(default_factory=dict)
    ai_summary: dict[str, Any] | None = None
    issue_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "audit_reports"
        indexes = ["created_at"]


class KeywordResearch(Document):
    project_id: Indexed(str)
    seed_keyword: str
    target_language: str = "English"
    target_country: str = ""
    suggestions: list[dict[str, Any]] = Field(default_factory=list)
    provider: str = "rule-based"
    metrics_verified: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "keyword_research"
        indexes = ["created_at"]


class WebsiteKeywordPlan(Document):
    project_id: Indexed(str)
    target_country: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    provider: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "website_keyword_plans"
        indexes = [IndexModel([("project_id", 1), ("target_country", 1)], unique=True), "updated_at"]


class AgentTask(Document):
    task_id: Indexed(str, unique=True)
    project_id: Indexed(str)
    task_type: str
    status: Literal["pending", "running", "completed", "failed"] = "pending"
    progress: int = 0
    message: str = "Queued"
    result_id: str | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "agent_tasks"
        indexes = ["created_at", "status"]


class ApplicationSettingsDocument(Document):
    key: Indexed(str, unique=True)
    value: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "application_settings"


class SourceWorkspace(Document):
    project_id: Indexed(str)
    source_type: Literal["zip", "github"]
    status: Literal["uploaded", "extracting", "cloning", "ready", "analyzing", "failed"] = "uploaded"
    workspace_key: Indexed(str, unique=True)
    root_path: str
    original_name: str = ""
    repository_url: str = ""
    repository_id: str | None = None
    base_branch: str = ""
    local_branch: str = ""
    project_type: str = "unknown"
    framework: str = "unknown"
    language: str = "unknown"
    file_count: int = 0
    task_id: str | None = None
    analysis: dict[str, Any] = Field(default_factory=dict)
    export_path: str | None = None
    export_info: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "source_workspaces"
        indexes = ["project_id", "status", "created_at"]


class SourceFile(Document):
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    path: str
    size: int
    sha256: str
    language: str = "unknown"
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "source_files"
        indexes = ["workspace_id", "path"]


class GithubRepository(Document):
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    repository_url: str
    owner: str
    name: str
    base_branch: str
    local_branch: str
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "github_repositories"
        indexes = ["project_id", "workspace_id"]


class FixJob(Document):
    job_id: Indexed(str, unique=True)
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    source_type: str
    repository_url: str = ""
    local_branch: str = ""
    status: Literal["generating", "awaiting_approval", "applying", "testing", "completed", "failed", "rejected", "rolled_back"] = "generating"
    provider: str = ""
    model: str = ""
    issue_ids: list[str] = Field(default_factory=list)
    modified_files: list[str] = Field(default_factory=list)
    test_results: list[dict[str, Any]] = Field(default_factory=list)
    apply_report: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "fix_jobs"
        indexes = ["project_id", "workspace_id", "status", "created_at"]


class FixSuggestion(Document):
    job_id: Indexed(str)
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    issue_id: str
    file_path: str
    change_type: Literal["replace", "create"] = "replace"
    old_text: str = ""
    new_text: str
    explanation: str
    risk: Literal["low", "medium", "high"] = "medium"
    status: Literal["suggested", "approved", "rejected", "applied", "failed", "rolled_back"] = "suggested"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "fix_suggestions"
        indexes = ["job_id", "project_id", "status"]


class FileChange(Document):
    job_id: Indexed(str)
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    suggestion_id: Indexed(str)
    file_path: str
    original_content: str
    modified_content: str
    status: Literal["applied", "rolled_back"] = "applied"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "file_changes"
        indexes = ["workspace_id", "job_id", "suggestion_id"]


class SandboxRun(Document):
    job_id: Indexed(str)
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    task_id: str | None = None
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    commands: list[str] = Field(default_factory=list)
    output: str = ""
    exit_code: int | None = None
    duration_seconds: float | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None

    class Settings:
        name = "sandbox_runs"
        indexes = ["job_id", "workspace_id", "created_at"]


class BuildResult(Document):
    job_id: Indexed(str)
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    command: str
    exit_code: int | None = None
    output: str = ""
    duration_seconds: float = 0
    status: Literal["passed", "failed", "not_run"] = "not_run"
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "build_results"
        indexes = ["job_id", "workspace_id"]


class CodeSnapshot(Document):
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    job_id: Indexed(str)
    suggestion_id: Indexed(str)
    file_path: str
    original_content: str
    modified_content: str
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "code_snapshots"
        indexes = ["workspace_id", "job_id"]


class VerificationRun(Document):
    workspace_id: Indexed(str)
    project_id: Indexed(str)
    job_id: str | None = None
    task_id: str | None = None
    status: Literal["queued", "running", "passed", "failed"] = "queued"
    result: Literal["pending", "pass", "fail"] = "pending"
    checks: list[dict[str, Any]] = Field(default_factory=list)
    progress: int = 0
    current_check: str = ""
    fingerprint: str = ""
    error: str | None = None
    duration_seconds: float | None = None
    created_at: datetime = Field(default_factory=utcnow)
    completed_at: datetime | None = None

    class Settings:
        name = "verification_runs"
        indexes = ["workspace_id", "project_id", "created_at"]


class FixHistory(Document):
    project_id: Indexed(str)
    workspace_id: Indexed(str)
    job_id: Indexed(str)
    event: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "fix_history"
        indexes = ["project_id", "workspace_id", "job_id", "created_at"]

