from beanie import init_beanie
from pymongo import AsyncMongoClient
from app.core.config import settings
from app.models.documents import (
    AgentTask, ApplicationSettingsDocument, AuditIssue, AuditReport,
    CrawlRun, CrawledPage, KeywordResearch, WebsiteKeywordPlan, Project, User,
    SourceWorkspace, SourceFile, GithubRepository, FixJob, FixSuggestion,
    FileChange, SandboxRun, BuildResult, CodeSnapshot, FixHistory, VerificationRun,
    GoogleConnection, GoogleOAuthState, ProjectSearchConsole, SearchPerformanceSnapshot,
    URLInspection, SitemapRecord, SitemapSubmission, IndexingIssue, SEORecommendation,
    MonitoringConfiguration, GoogleSyncJob,
)

client: AsyncMongoClient | None = None


async def connect_database() -> None:
    global client
    client = AsyncMongoClient(settings.mongodb_url, serverSelectionTimeoutMS=5000)
    try:
        await client.admin.command("ping")
        await init_beanie(database=client[settings.mongodb_database], document_models=[
            User, Project, CrawlRun, CrawledPage, AuditReport, AuditIssue,
            KeywordResearch, WebsiteKeywordPlan, AgentTask, ApplicationSettingsDocument,
            SourceWorkspace, SourceFile, GithubRepository, FixJob, FixSuggestion,
            FileChange, SandboxRun, BuildResult, CodeSnapshot, FixHistory, VerificationRun,
            GoogleConnection, GoogleOAuthState, ProjectSearchConsole, SearchPerformanceSnapshot,
            URLInspection, SitemapRecord, SitemapSubmission, IndexingIssue, SEORecommendation,
            MonitoringConfiguration, GoogleSyncJob,
        ])
    except Exception:
        await client.close()
        client = None
        raise


async def close_database() -> None:
    global client
    if client is not None:
        await client.close()
        client = None

