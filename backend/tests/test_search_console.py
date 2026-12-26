from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from cryptography.fernet import Fernet

from app.core.config import settings
from app.models.documents import SitemapRecord
from app.services.google_search_console import (
    GoogleAPIError, READ_SCOPE, WRITE_SCOPE, authorization_uri, create_session_cookie,
    decrypt_token, encrypt_token, google_request, hash_state, refresh_connection, session_user_id,
)
from app.services.search_console import (
    date_range, map_inspection, parse_sitemap_xml, property_contains_url,
    property_type, sync_sitemaps, validate_sitemap_for_submit,
)


def test_search_console_property_types_and_scope_matching():
    assert property_type("sc-domain:example.com") == "domain"
    assert property_type("https://example.com/shop/") == "url_prefix"
    assert property_contains_url("sc-domain:example.com", "https://www.example.com/page")
    assert not property_contains_url("sc-domain:example.com", "https://example.com.attacker.test/")
    assert property_contains_url("https://example.com/shop/", "https://example.com/shop/item")
    assert not property_contains_url("https://example.com/shop/", "https://example.com/shopping/item")


def test_search_console_date_filters_return_complete_days():
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    start, end = date_range("7d")
    assert end == today - timedelta(days=1)
    assert (end - start).days == 6
    start, end = date_range("custom", date(2026, 1, 1), today)
    assert end == today - timedelta(days=1)
    with pytest.raises(ValueError):
        date_range("custom", today, today - timedelta(days=2))


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"indexStatusResult": {"verdict": "PASS", "coverageState": "Submitted and indexed"}}, "Indexed"),
        ({"indexStatusResult": {"verdict": "FAIL", "coverageState": "Crawled - currently not indexed"}}, "Crawled – Currently Not Indexed"),
        ({"indexStatusResult": {"verdict": "NEUTRAL", "coverageState": "Discovered - currently not indexed"}}, "Discovered – Currently Not Indexed"),
        ({"indexStatusResult": {"verdict": "FAIL", "robotsTxtState": "DISALLOWED"}}, "Blocked by robots.txt"),
        ({"indexStatusResult": {"verdict": "FAIL", "indexingState": "BLOCKED_BY_META_TAG"}}, "Excluded by noindex"),
        ({"indexStatusResult": {"verdict": "NEUTRAL", "coverageState": "Duplicate, Google chose different canonical than user"}}, "Duplicate or canonical-related issue"),
        ({"indexStatusResult": {"verdict": "VERDICT_UNSPECIFIED"}}, "Unknown or inspection unavailable"),
    ],
)
def test_index_inspection_verdict_mapping(result, expected):
    status, _ = map_inspection(result)
    assert status == expected


def test_sitemap_parser_supports_urlsets_and_indexes():
    sitemap = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.com/a</loc></url></urlset>"""
    locations, is_index = parse_sitemap_xml(sitemap)
    assert locations == ["https://example.com/a"]
    assert is_index is False
    index = "<sitemapindex><sitemap><loc>https://example.com/child.xml</loc></sitemap></sitemapindex>"
    locations, is_index = parse_sitemap_xml(index)
    assert locations == ["https://example.com/child.xml"]
    assert is_index is True


@pytest.mark.parametrize("xml", ["", "<urlset>", "<html/>", "not xml"])
def test_sitemap_parser_rejects_malformed_or_oversized_content(xml):
    with pytest.raises(ValueError):
        parse_sitemap_xml(xml)


def test_sitemap_parser_rejects_oversized_content():
    with pytest.raises(ValueError):
        parse_sitemap_xml("x" * 5_000_001)


def test_oauth_authorization_uses_read_scope_by_default(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_redirect_uri", "https://app.example/api/search-console/oauth/callback")
    url = authorization_uri("random-state", [READ_SCOPE])
    assert "webmasters.readonly" in url
    assert "webmasters%20" not in url
    assert WRITE_SCOPE not in url


def test_oauth_token_encryption_and_signed_session(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "server-only")
    monkeypatch.setattr(settings, "google_redirect_uri", "https://app.example/api/search-console/oauth/callback")
    monkeypatch.setattr(settings, "google_token_encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "app_secret_key", "test-session-signing-key")
    encrypted = encrypt_token("refresh-secret")
    assert encrypted != "refresh-secret"
    assert decrypt_token(encrypted) == "refresh-secret"
    cookie = create_session_cookie("507f1f77bcf86cd799439011")
    assert session_user_id(cookie) == "507f1f77bcf86cd799439011"
    assert session_user_id(cookie + "tampered") is None
    assert hash_state("state") != "state"


@pytest.mark.asyncio
async def test_identity_token_accepts_boolean_email_verified(monkeypatch):
    import app.services.google_search_console as module
    response = httpx.Response(200, json={
        "aud": "client-id", "iss": "https://accounts.google.com", "exp": str(int(time.time()) + 300),
        "email_verified": True, "sub": "google-subject", "email": "owner@example.com",
    })
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    with respx.mock(assert_all_called=True) as router:
        router.get(module.TOKEN_INFO_ENDPOINT).mock(return_value=response)
        identity = await module.verify_identity_token("id-token")
    assert identity["email"] == "owner@example.com"


@pytest.mark.asyncio
async def test_google_request_sends_bearer_token_and_returns_mocked_analytics(monkeypatch):
    import app.services.google_search_console as module
    monkeypatch.setattr(module, "access_token", AsyncMock(return_value="mock-access-token"))
    endpoint = "https://www.googleapis.com/webmasters/v3/sites/https%3A%2F%2Fexample.com%2F/searchAnalytics/query"
    with respx.mock(assert_all_called=True) as router:
        route = router.post(endpoint).mock(return_value=httpx.Response(200, json={
            "rows": [{"keys": ["seo example"], "clicks": 12, "impressions": 240, "ctr": 0.05, "position": 4.2}],
        }))
        result = await google_request(SimpleNamespace(), "POST", endpoint,
                                      body={"startDate": "2026-01-01", "endDate": "2026-01-28", "dimensions": ["query"]})
    assert result["rows"][0]["clicks"] == 12
    assert route.calls[0].request.headers["Authorization"] == "Bearer mock-access-token"


@pytest.mark.asyncio
async def test_google_request_maps_api_quota_error(monkeypatch):
    import app.services.google_search_console as module
    monkeypatch.setattr(module, "access_token", AsyncMock(return_value="mock-access-token"))
    endpoint = "https://www.googleapis.com/webmasters/v3/sites/sc-domain%3Aexample.com/searchAnalytics/query"
    with respx.mock(assert_all_called=True) as router:
        router.post(endpoint).mock(return_value=httpx.Response(429, json={"error": {"message": "quota exceeded"}}))
        with pytest.raises(GoogleAPIError) as error:
            await google_request(SimpleNamespace(), "POST", endpoint, body={})
    assert error.value.status_code == 429
    assert "quota" in str(error.value).lower()


@pytest.mark.asyncio
async def test_refresh_token_is_encrypted_and_refresh_response_is_mocked(monkeypatch):
    monkeypatch.setattr(settings, "google_oauth_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "server-secret")
    monkeypatch.setattr(settings, "google_redirect_uri", "https://app.example/api/search-console/oauth/callback")
    monkeypatch.setattr(settings, "google_token_encryption_key", Fernet.generate_key().decode())

    class Connection:
        refresh_token_encrypted = encrypt_token("private-refresh-token")
        access_token_encrypted = ""
        expires_at = None
        status = "connected"
        last_error = None
        updated_at = None

        async def save(self):
            return None

    endpoint = "https://oauth2.googleapis.com/token"
    connection = Connection()
    with respx.mock(assert_all_called=True) as router:
        route = router.post(endpoint).mock(return_value=httpx.Response(200, json={"access_token": "fresh-access", "expires_in": 1800}))
        value = await refresh_connection(connection)
    assert value == "fresh-access"
    assert decrypt_token(connection.access_token_encrypted) == "fresh-access"
    assert connection.status == "connected"
    assert route.calls[0].request.content


@pytest.mark.asyncio
async def test_sitemap_validation_checks_accessibility_and_property_boundary(monkeypatch):
    import app.services.search_console as module
    fetch = AsyncMock(return_value=(200, "<urlset><url><loc>https://example.com/a</loc></url></urlset>", "https://example.com/sitemap.xml"))
    monkeypatch.setattr(module, "_get_public_text", fetch)
    result = await validate_sitemap_for_submit("https://example.com/", "https://example.com/sitemap.xml")
    assert result["location_count"] == 1
    assert result["http_status"] == 200
    with pytest.raises(ValueError, match="selected Search Console property"):
        await validate_sitemap_for_submit("sc-domain:example.com", "https://attacker.example/sitemap.xml")


@pytest.mark.asyncio
async def test_sitemap_sync_expands_index_children_with_mocked_http(monkeypatch):
    import app.services.search_console as module

    class FakeSitemapRecord:
        user_id = object()
        project_id = object()
        sitemap_url = object()

        def __init__(self, **values):
            self.__dict__.update(values)

        @classmethod
        async def find_one(cls, *args):
            return None

        async def insert(self):
            return None

    async def public_text(url, max_bytes=5_000_000):
        if url.endswith("sitemap.xml"):
            return 200, "<sitemapindex><sitemap><loc>https://example.com/child.xml</loc></sitemap></sitemapindex>", url
        return 200, "<urlset><url><loc>https://example.com/page</loc></url></urlset>", url

    monkeypatch.setattr(module, "google_request", AsyncMock(return_value={"sitemap": []}))
    monkeypatch.setattr(module, "discover_sitemaps", AsyncMock(return_value=["https://example.com/sitemap.xml"]))
    monkeypatch.setattr(module, "_get_public_text", public_text)
    monkeypatch.setattr(module, "SitemapRecord", FakeSitemapRecord)
    project = SimpleNamespace(id="project-1", website_url="https://example.com/")
    association = SimpleNamespace(site_url="https://example.com/")
    records = await sync_sitemaps("user-1", project, SimpleNamespace(), association)
    by_url = {item.sitemap_url: item for item in records}
    assert "https://example.com/child.xml" in by_url
    assert by_url["https://example.com/sitemap.xml"].metadata["validation"]["is_index"] is True
    assert by_url["https://example.com/sitemap.xml"].metadata["validation"]["urls"] == ["https://example.com/page"]


@pytest.mark.asyncio
async def test_oauth_callback_rejects_state_without_matching_browser_cookie():
    from app.api.search_console_routes import oauth_callback
    response = await oauth_callback(code="auth-code", state="state-from-query", state_cookie="different-state")
    assert response.status_code == 303
    assert "invalid_state" in response.headers["location"]


def test_oauth_datetimes_normalize_naive_utc():
    from datetime import datetime, timezone
    from app.api.search_console_routes import as_utc
    value = as_utc(datetime(2026, 1, 1, 12, 0, 0))
    assert value.tzinfo == timezone.utc
    assert value.hour == 12


def test_oauth_datetimes_preserve_and_convert_aware_values():
    from datetime import datetime, timedelta, timezone
    from app.api.search_console_routes import as_utc
    value = as_utc(datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))))
    assert value == datetime(2026, 1, 1, 6, 30, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_sitemap_submission_requires_write_scope(monkeypatch):
    from fastapi import HTTPException
    import app.api.search_console_routes as routes
    from app.schemas.search_console import SitemapSubmissionRequest

    monkeypatch.setattr(routes, "current_user", AsyncMock(return_value=SimpleNamespace(id="user-1")))
    project = SimpleNamespace(id="project-1")
    association = SimpleNamespace(site_url="https://example.com/", permission_level="siteOwner")
    connection = SimpleNamespace(scopes=[READ_SCOPE])
    monkeypatch.setattr(routes, "require_association", AsyncMock(return_value=(project, association, connection)))
    with pytest.raises(HTTPException) as error:
        await routes.submit_sitemap("project-1", SitemapSubmissionRequest(sitemap_url="https://example.com/sitemap.xml"), "session")
    assert error.value.status_code == 403
    assert "broader Search Console permission" in error.value.detail
