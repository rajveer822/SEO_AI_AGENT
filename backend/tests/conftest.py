from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def allow_beanie_page_construction_without_mongodb(monkeypatch):
    """Crawler unit tests validate page data without connecting to MongoDB."""
    from app.models.documents import CrawledPage

    monkeypatch.setattr(
        CrawledPage,
        "get_settings",
        classmethod(lambda cls: SimpleNamespace(pymongo_collection=object())),
    )
