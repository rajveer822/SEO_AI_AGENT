import httpx
import pytest
from app.agents.ai import AIProviderManager, AIUnavailable, parse_json_object, redact_sensitive
from app.agents.analysis import analyze_aeo, analyze_geo
from app.analyzers.seo import analyze_seo
from app.crawler.engine import WebsiteCrawler
from app.models.documents import CrawledPage
from app.utils.urls import domain_from_url, normalize_url, validate_public_destination


def page(**overrides):
    values = {"project_id": "p1", "crawl_id": "c1", "url": "https://example.com/", "final_url": "https://example.com/",
              "status_code": 200, "content_type": "text/html", "title": "Example company guide for everyone",
              "meta_description": "A useful guide explaining the example company and its products in practical detail.",
              "h1": ["What is Example Company?"], "h2": ["How it works"], "h3": [], "internal_links": [],
              "external_links": [], "image_alts": [], "json_ld": [], "text_content": "Example Company is a provider. It means useful information. " * 30,
              "viewport_present": True, "freshness_signals": []}
    values.update(overrides)
    return CrawledPage(**values)


def test_url_normalization_and_domain():
    assert normalize_url(" HTTPS://Example.COM:443/a#section ") == "https://example.com/a"
    assert normalize_url("/about", "https://example.com/") == "https://example.com/about"
    assert domain_from_url("https://www.example.com/a") == "www.example.com"
    assert normalize_url("https://example.com/page?token=sensitive&lang=en") == "https://example.com/page?lang=en"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "http://localhost/", "http://127.0.0.1/", "http://169.254.169.254/"])
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(ValueError):
        normalized = normalize_url(url)
        validate_public_destination(normalized)


def test_metadata_and_link_extraction():
    html = """<html><head><title>Good title here with enough words</title><meta name='description' content='A useful description with enough text for visitors to understand this page.'><meta name='viewport' content='width=device-width'><link rel='canonical' href='/canonical'><script type='application/ld+json'>{\"@context\":\"https://schema.org\",\"@type\":\"Organization\",\"name\":\"Example\"}</script></head><body><h1>Main topic</h1><img src='/x.png'><a href='/about'>About</a><a href='https://other.example/path'>Other</a></body></html>"""
    response = httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"}, request=httpx.Request("GET", "https://example.com/"))
    result = WebsiteCrawler()._extract("p1", "c1", "https://example.com/", response, 11, "text/html", [])
    assert result.title == "Good title here with enough words"
    assert result.canonical_url == "https://example.com/canonical"
    assert result.internal_links == ["https://example.com/about"]
    assert result.external_links == ["https://other.example/path"]
    assert result.image_alts == [None]
    assert result.viewport_present is True
    assert result.json_ld[0]["@type"] == "Organization"


def test_duplicate_metadata_and_broken_internal_link_rules():
    first = page(url="https://example.com/", internal_links=["https://example.com/about"])
    second = page(url="https://example.com/about", status_code=404)
    findings = analyze_seo([first, second])
    rules = {finding["rule"] for finding in findings}
    assert "title_duplicate" in rules
    assert "description_duplicate" in rules
    assert "broken_internal_link" in rules
    assert all(finding["evidence"] for finding in findings)


def test_ai_crawler_access_detects_sitewide_blocks():
    from app.agents.analysis import analyze_ai_crawler_access
    result = analyze_ai_crawler_access("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nDisallow: /private\n")
    assert "gptbot" in result["blocked_agents"]
    assert result["ai_crawler_access"] == "restricted"


def test_aeo_geo_use_page_signals():
    sample = page(freshness_signals=["HTTP Last-Modified: yesterday"], json_ld=[{"@context": "https://schema.org", "@type": "Organization", "name": "Example"}])
    aeo = analyze_aeo([sample])
    geo = analyze_geo([sample], "example.com")
    assert aeo["question_headings"] == ["What is Example Company?", "How it works"]
    assert aeo["structured_data_pages"] == 1
    assert isinstance(aeo["score"], int) and 0 <= aeo["score"] <= 100
    assert aeo["score_methodology"]
    assert geo["entity_structured_data"][0]["type"] == "Organization"
    assert geo["freshness_signal_pages"] == [sample.url]
    assert isinstance(geo["score"], int) and 0 <= geo["score"] <= 100
    assert "not a ranking" in geo["score_methodology"].lower()


def test_ai_json_parsing_and_secret_redaction():
    assert parse_json_object("```json\n{\"ok\":true}\n```") == {"ok": True}
    assert "secret-value" not in redact_sensitive("api_key=secret-value and Bearer abc.def")
    with pytest.raises(ValueError):
        parse_json_object("not json")


@pytest.mark.asyncio
async def test_gemini_reports_missing_credentials(monkeypatch):
    from app.agents.ai import GeminiProvider
    from app.core.config import settings
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(AIUnavailable, match="GEMINI_API_KEY"):
        await GeminiProvider().generate_json("system", "prompt")


@pytest.mark.asyncio
async def test_ollama_provider_sends_json_request(monkeypatch):
    import app.agents.ai as module
    from app.core.config import settings
    monkeypatch.setattr(settings, "ollama_enabled", True)
    monkeypatch.setattr(settings, "ollama_base_url", "http://ollama.test:11434")
    monkeypatch.setattr(settings, "ollama_model", "qwen-test")
    received = {}

    class FakeResponse:
        def raise_for_status(self): return None
        def json(self): return {"message": {"content": "{\"ready\":true}"}}

    class FakeClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def post(self, url, json):
            received.update({"url": url, "payload": json})
            return FakeResponse()

    monkeypatch.setattr(module.httpx, "AsyncClient", FakeClient)
    result = await module.OllamaProvider().generate_json("system", "prompt")
    assert result == {"ready": True}
    assert received["url"] == "http://ollama.test:11434/api/chat"
    assert received["payload"]["model"] == "qwen-test"
    assert received["payload"]["format"] == "json"
    assert received["payload"]["think"] is False


@pytest.mark.asyncio
async def test_global_provider_does_not_fall_back_to_ollama(monkeypatch):
    import app.agents.ai as module

    class BrokenGemini:
        name, model = "gemini", "gemini-test"
        async def generate_json(self, system, prompt): raise AIUnavailable("quota")

    class WorkingOllama:
        name, model = "ollama", "local-test"
        async def generate_json(self, system, prompt): return {"result": "grounded"}

    monkeypatch.setattr(module, "GeminiProvider", BrokenGemini)
    monkeypatch.setattr(module, "OllamaProvider", WorkingOllama)
    manager = AIProviderManager()
    manager.configuration.provider = "gemini"
    manager.configuration.ollama_enabled = True
    with pytest.raises(AIUnavailable):
        await manager.generate("system", "prompt")


@pytest.mark.asyncio
async def test_source_generation_uses_ollama_when_enabled(monkeypatch):
    import app.agents.ai as module
    from app.core.config import settings

    class WorkingOllama:
        name, model = "ollama", "local-test"
        async def generate_json(self, system, prompt): return {"result": "local-fix"}

    async def keep_runtime(self):
        return None

    monkeypatch.setattr(module, "OllamaProvider", WorkingOllama)
    monkeypatch.setattr(module.AIProviderManager, "refresh_runtime", keep_runtime)
    monkeypatch.setattr(settings, "ollama_enabled", True)
    manager = AIProviderManager()
    result = await manager.generate_for_source("system", "prompt")
    assert result.provider == "ollama"
    assert result.content == {"result": "local-fix"}


@pytest.mark.asyncio
async def test_source_generation_uses_external_provider_when_local_is_disabled(monkeypatch):
    import app.agents.ai as module
    from app.core.config import settings

    class WorkingGemini:
        name, model = "gemini", "external-test"
        def __init__(self, timeout_seconds=None): pass
        async def generate_json(self, system, prompt): return {"result": "external-fix"}

    async def keep_runtime(self):
        return None

    monkeypatch.setattr(module, "GeminiProvider", WorkingGemini)
    monkeypatch.setattr(module.AIProviderManager, "refresh_runtime", keep_runtime)
    monkeypatch.setattr(settings, "ollama_enabled", False)
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    manager = AIProviderManager()
    manager.configuration.provider = "gemini"
    result = await manager.generate_for_source("system", "prompt")
    assert result.provider == "gemini"
    assert result.content == {"result": "external-fix"}


@pytest.mark.asyncio
async def test_crawler_deduplicates_discovered_urls(monkeypatch):
    import app.crawler.engine as module
    calls = []

    class FakeClient:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None
        async def request(self, method, url, follow_redirects=False):
            calls.append(url)
            if url.endswith("/robots.txt"):
                body, status = "User-agent: *\nAllow: /", 200
            elif url.endswith("/sitemap.xml"):
                body, status = "", 404
            elif url.endswith("/about"):
                body, status = "<html><head><title>About page with a useful descriptive title</title></head><body><h1>About</h1></body></html>", 200
            else:
                body, status = "<html><head><title>Example homepage with useful descriptive content</title></head><body><h1>Home</h1><a href='/about'>About</a><a href='./about'>About again</a></body></html>", 200
            return httpx.Response(status, text=body, headers={"content-type": "text/html"}, request=httpx.Request(method, url))

    monkeypatch.setattr(module.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(module, "validate_public_destination", lambda url: None)
    monkeypatch.setattr(module.settings, "crawler_delay", 0)
    pages, _ = await WebsiteCrawler(max_pages=10).crawl("p1", "c1", "https://example.com/")
    assert [item.url for item in pages].count("https://example.com/about") == 1
    assert calls.count("https://example.com/about") == 1


@pytest.mark.asyncio
async def test_redirect_cannot_leave_project_host(monkeypatch):
    import app.crawler.engine as module
    requests = []

    class FakeClient:
        async def request(self, method, url, follow_redirects=False):
            requests.append(url)
            return httpx.Response(302, headers={"location": "https://other.example/"}, request=httpx.Request(method, url))

    monkeypatch.setattr(module, "validate_public_destination", lambda url: None)
    response, hops, error = await WebsiteCrawler()._request(FakeClient(), "https://example.com/", allowed_domain="example.com")
    assert response is None
    assert error == "Redirect leaves the authorized project host"
    assert requests == ["https://example.com/"]

