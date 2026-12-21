from datetime import date
from typing import Literal
from pydantic import BaseModel, Field, model_validator


class PropertySelection(BaseModel):
    connection_id: str = Field(min_length=1, max_length=64)
    site_url: str = Field(min_length=3, max_length=2048)


class PerformanceFilter(BaseModel):
    period: Literal["7d", "28d", "3m", "6m", "custom"] = "28d"
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def validate_custom_range(self):
        if self.period == "custom" and (self.start_date is None or self.end_date is None):
            raise ValueError("Custom date ranges require start_date and end_date")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must be on or before end_date")
        return self


class InspectionRequest(BaseModel):
    urls: list[str] = Field(default_factory=list, max_length=100)
    force: bool = False


class SitemapSubmissionRequest(BaseModel):
    sitemap_url: str = Field(min_length=8, max_length=2048)


class MonitoringRequest(BaseModel):
    enabled: bool = True
    interval_hours: int = Field(default=24, ge=6, le=168)


class RecommendationDraft(BaseModel):
    title: str = Field(min_length=4, max_length=180)
    suggested_action: str = Field(min_length=5, max_length=1200)
    affected_urls: list[str] = Field(default_factory=list, max_length=20)
