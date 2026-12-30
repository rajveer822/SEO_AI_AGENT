from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field, ConfigDict


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    website_url: str
    description: str = Field(default="", max_length=1000)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    website_url: str | None = None
    description: str | None = Field(default=None, max_length=1000)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    website_url: str
    domain: str
    description: str
    created_at: datetime
    updated_at: datetime
    last_audit_at: datetime | None


class PageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    url: str
    final_url: str
    status_code: int | None
    title: str
    meta_description: str
    canonical_url: str
    h1: list[str]
    h2: list[str]
    h3: list[str]
    internal_links: list[str]
    external_links: list[str]
    noindex: bool
    crawl_error: str


class KeywordRequest(BaseModel):
    seed_keyword: str = Field(min_length=2, max_length=160)
    target_language: str = "English"
    target_country: str = ""
    context: str = ""


class AIResponseSchema(BaseModel):
    content: dict[str, Any]
    provider: str
    model: str
    generated_at: datetime
    keyword_metrics_verified: bool = False


class ExecutiveSummaryPayload(BaseModel):
    executive_summary: str
    priorities: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


class AIConnectionPayload(BaseModel):
    status: Literal["ok"]
    message: str


class GeminiConfigPayload(BaseModel):
    api_key: str | None = Field(default=None, max_length=256)
    model: str | None = Field(default=None, min_length=1, max_length=120)


class OllamaModelPayload(BaseModel):
    model: str = Field(min_length=1, max_length=120)


class OllamaSelectPayload(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    base_url: str | None = Field(default=None, max_length=200)


class SourceProviderPayload(BaseModel):
    provider: Literal["external", "local"]


class SiteAnalysisRequest(BaseModel):
    url: str | None = Field(default=None, max_length=500)
    max_pages: int = Field(default=8, ge=1, le=20)


class WebsiteKeywordPlanRequest(BaseModel):
    target_country: str = Field(default="", max_length=80)
    refresh: bool = False


class ApplyAllPayload(BaseModel):
    confirm: bool = False
    approve_risky: bool = False


class TaskOut(BaseModel):
    task_id: str
    project_id: str
    task_type: str
    status: str
    progress: int
    message: str
    result_id: str | None = None
    error: str | None = None
    created_at: datetime
    updated_at: datetime

