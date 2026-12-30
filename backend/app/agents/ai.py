import asyncio
import json
import re
from datetime import datetime, timezone
from typing import Any, Protocol
import httpx
from pydantic import BaseModel, ValidationError
from app.core.config import settings
from app.schemas.api import AIResponseSchema

class AIUnavailable(RuntimeError):
    pass


class AIConfiguration(BaseModel):
    provider: str = "gemini"
    gemini_model: str
    groq_model: str
    groq_base_url: str
    ollama_enabled: bool
    ollama_base_url: str
    ollama_model: str
    timeout_seconds: int
    max_retries: int


class AIProvider(Protocol):
    name: str
    model: str

    async def generate_json(self, system: str, prompt: str) -> dict[str, Any]: ...


def redact_sensitive(text: str) -> str:
    patterns = [
        r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|password|passwd|authorization|auth)\s*[:=]\s*[^\s,;&]+",
        r"\bAIza[0-9A-Za-z_-]{20,}\b",
        r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,})\b",
        r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*",
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        r"(?<!\w)(?:\+?\d[\d .()-]{8,}\d)(?!\w)",
    ]
    cleaned = text
    for pattern in patterns:
        cleaned = re.sub(pattern, "[REDACTED]", cleaned)
    return cleaned


def parse_json_object(raw: str) -> dict[str, Any]:
    candidate = raw.strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", candidate, flags=re.I)
    start, end = candidate.find("{"), candidate.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("AI provider did not return a JSON object")
    value = json.loads(candidate[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("AI provider response must be a JSON object")
    return value


class GeminiProvider:
    name = "gemini"

    def __init__(self, timeout_seconds: int | None = None):
        self.model = settings.gemini_model
        self.timeout_seconds = timeout_seconds or settings.ai_timeout

    async def generate_json(self, system: str, prompt: str) -> dict[str, Any]:
        if not settings.gemini_api_key:
            raise AIUnavailable("Gemini is not configured: GEMINI_API_KEY is empty")
        try:
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=settings.gemini_api_key, http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000))
            response = await asyncio.to_thread(
                client.models.generate_content,
                model=self.model,
                contents=f"{system}\n\nReturn one valid JSON object only.\n\n{redact_sensitive(prompt)}",
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2),
            )
            text = getattr(response, "text", None)
            if not text:
                raise AIUnavailable("Gemini returned an empty response")
            return parse_json_object(text)
        except AIUnavailable:
            raise
        except Exception as exc:
            # Keep provider error text out of API/log output because SDK exceptions can contain request details.
            status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            error_code = str(status or "").upper()
            if status in {401, 403}:
                reason = "Gemini rejected the configured credentials or access"
            elif status == 429 or "RESOURCE_EXHAUSTED" in error_code or "RATE_LIMIT" in error_code:
                reason = "Gemini rate limit or quota was reached"
            else:
                reason = "Gemini request failed or timed out"
            raise AIUnavailable(reason) from exc


class GroqProvider:
    name = "groq"

    def __init__(self):
        self.model = settings.groq_model

    async def generate_json(self, system: str, prompt: str) -> dict[str, Any]:
        if not settings.groq_api_key:
            raise AIUnavailable("Groq is not configured: GROQ_API_KEY is empty")
        try:
            async with httpx.AsyncClient(timeout=settings.ai_timeout, trust_env=False) as client:
                response = await client.post(
                    f"{settings.groq_base_url.rstrip('/')}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {settings.groq_api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": f"{redact_sensitive(prompt)}\n\nReturn one valid JSON object only."},
                        ],
                        "temperature": 0.2,
                        "response_format": {"type": "json_object"},
                    },
                )
                if response.status_code in {401, 403}:
                    raise AIUnavailable("Groq rejected the configured credentials or access")
                if response.status_code == 429:
                    raise AIUnavailable("Groq rate limit or quota was reached")
                response.raise_for_status()
                choices = response.json().get("choices") or []
                raw = choices[0].get("message", {}).get("content", "") if choices else ""
                if not raw:
                    raise AIUnavailable("Groq returned an empty response")
                return parse_json_object(raw)
        except AIUnavailable:
            raise
        except Exception as exc:
            raise AIUnavailable("Groq request failed or timed out") from exc


class OllamaProvider:
    name = "ollama"

    def __init__(self):
        self.model = settings.ollama_model

    async def generate_json(self, system: str, prompt: str) -> dict[str, Any]:
        if not settings.ollama_enabled:
            raise AIUnavailable("Ollama fallback is disabled")
        try:
            async with httpx.AsyncClient(timeout=max(settings.ai_timeout, 180), trust_env=False) as client:
                from app.services.ollama_manager import ollama_base_url
                response = await client.post(f"{ollama_base_url()}/api/chat", json={
                    "model": settings.ollama_model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": redact_sensitive(prompt)},
                    ],
                    "stream": False,
                    "think": False,
                    "format": "json",
                    "options": {"temperature": 0.2},
                })
                response.raise_for_status()
                payload = response.json()
                message = payload.get("message") if isinstance(payload.get("message"), dict) else {}
                raw = str(message.get("content") or payload.get("response") or "")
                if not raw:
                    raise AIUnavailable("Ollama returned an empty response")
                return parse_json_object(raw)
        except AIUnavailable:
            raise
        except Exception as exc:
            raise AIUnavailable("Ollama request failed or timed out") from exc


class AIProviderManager:
    def __init__(self):
        self.configuration = AIConfiguration(provider=settings.llm_provider,
            gemini_model=settings.gemini_model, ollama_enabled=settings.ollama_enabled,
            groq_model=settings.groq_model, groq_base_url=settings.groq_base_url,
            ollama_base_url=settings.ollama_base_url, ollama_model=settings.ollama_model,
            timeout_seconds=settings.ai_timeout, max_retries=max(0, settings.ai_max_retries))

    async def refresh_runtime(self) -> None:
        from app.services.ai_runtime import apply_runtime_settings, load_runtime_settings
        apply_runtime_settings(await load_runtime_settings())
        self.configuration.provider = settings.llm_provider
        self.configuration.gemini_model = settings.gemini_model
        self.configuration.ollama_enabled = settings.ollama_enabled
        self.configuration.ollama_base_url = settings.ollama_base_url
        self.configuration.ollama_model = settings.ollama_model

    async def generate(self, system: str, prompt: str, schema: type[BaseModel] | None = None, timeout_seconds: int | None = None) -> AIResponseSchema:
        await self.refresh_runtime()
        timeout = timeout_seconds or self.configuration.timeout_seconds
        if self.configuration.provider == "ollama":
            primary: AIProvider = OllamaProvider()
        elif self.configuration.provider == "groq":
            primary = GroqProvider()
        else:
            primary = GeminiProvider(timeout)
        providers: list[AIProvider] = [primary]
        # Global analysis stays on the configured cloud provider. Ollama is reserved
        # for source-workspace coding unless it is explicitly the primary provider.
        if primary.name == "ollama":
            providers = [OllamaProvider()]
        errors: list[str] = []
        for provider in providers:
            for attempt in range(self.configuration.max_retries + 1):
                try:
                    content = await asyncio.wait_for(provider.generate_json(system, prompt), timeout=timeout)
                    if schema is not None:
                        parsed = schema.model_validate(content)
                        content = parsed.model_dump(mode="json")
                    used_model = settings.ollama_model if provider.name == "ollama" else provider.model
                    return AIResponseSchema(content=content, provider=provider.name, model=used_model,
                                            generated_at=datetime.now(timezone.utc), keyword_metrics_verified=False)
                except (AIUnavailable, ValidationError, ValueError, asyncio.TimeoutError) as exc:
                    reason = "structured response failed validation" if isinstance(exc, ValidationError) else str(exc)[:160]
                    errors.append(f"{provider.name}: {reason}")
                    # Retry transient provider errors once; validation failures cannot be repaired by a repeated call.
                    if isinstance(exc, (ValidationError, ValueError)) or attempt >= self.configuration.max_retries:
                        break
        raise AIUnavailable("No configured AI provider produced a valid response. " + "; ".join(errors))

    def public_status(self) -> dict[str, Any]:
        return {"primary_provider": self.configuration.provider,
                "gemini": {"configured": bool(settings.gemini_api_key), "model": settings.gemini_model},
                "groq": {"configured": bool(settings.groq_api_key), "model": settings.groq_model,
                         "base_url": settings.groq_base_url},
                "ollama": {"enabled": settings.ollama_enabled, "endpoint_configured": bool(settings.ollama_base_url),
                           "model": settings.ollama_model},
                "timeout_seconds": settings.ai_timeout, "max_retries": settings.ai_max_retries}


    async def generate_for_source(self, system: str, prompt: str, schema: type[BaseModel] | None = None) -> AIResponseSchema:
        await self.refresh_runtime()
        if not settings.ollama_enabled:
            return await self.generate(system, prompt, schema, timeout_seconds=max(self.configuration.timeout_seconds, 180))
        errors: list[str] = []
        provider = OllamaProvider()
        timeout_seconds = max(self.configuration.timeout_seconds, 180)
        for attempt in range(self.configuration.max_retries + 1):
            try:
                content = await asyncio.wait_for(provider.generate_json(system, prompt), timeout=timeout_seconds)
                if schema is not None:
                    parsed = schema.model_validate(content)
                    content = parsed.model_dump(mode="json")
                return AIResponseSchema(content=content, provider=provider.name, model=settings.ollama_model,
                                        generated_at=datetime.now(timezone.utc), keyword_metrics_verified=False)
            except (AIUnavailable, ValidationError, ValueError, asyncio.TimeoutError) as exc:
                reason = "structured response failed validation" if isinstance(exc, ValidationError) else str(exc)[:160]
                errors.append(f"{provider.name}: {reason}")
                if isinstance(exc, (ValidationError, ValueError)) or attempt >= self.configuration.max_retries:
                    break
        raise AIUnavailable("The local coding model did not produce a valid response. " + "; ".join(errors))


ai_manager = AIProviderManager()

