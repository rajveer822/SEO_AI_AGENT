from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx

from app.core.config import settings
from app.services.ai_runtime import RECOMMENDED_OLLAMA_MODELS

MAX_MODEL_GB = 20
MAX_MODEL_BYTES = MAX_MODEL_GB * 1024 * 1024 * 1024
_test_lock = asyncio.Lock()


class OllamaUnavailable(RuntimeError):
    pass


def ollama_base_url() -> str:
    url = settings.ollama_base_url.rstrip("/")
    if Path("/.dockerenv").exists() and ("localhost" in url or "127.0.0.1" in url):
        return url.replace("localhost", "host.docker.internal").replace("127.0.0.1", "host.docker.internal")
    return url


def _client(timeout: float = 20) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, trust_env=False)


async def ollama_status() -> dict[str, Any]:
    try:
        async with _client(8) as client:
            response = await client.get(f"{ollama_base_url()}/api/tags")
            response.raise_for_status()
            models = response.json().get("models") or []
        return {
            "reachable": True,
            "enabled": settings.ollama_enabled,
            "base_url": ollama_base_url(),
            "selected_model": settings.ollama_model,
            "installed_count": len(models),
            "message": "Ollama is reachable.",
        }
    except Exception:
        return {
            "reachable": False,
            "enabled": settings.ollama_enabled,
            "base_url": ollama_base_url(),
            "selected_model": settings.ollama_model,
            "installed_count": 0,
            "message": "Ollama is not reachable. Start Ollama locally and confirm the backend base URL.",
        }


def _size_gb(size: int | None) -> float | None:
    if not isinstance(size, int) or size <= 0:
        return None
    return round(size / (1024 ** 3), 2)


async def list_models() -> dict[str, Any]:
    status = await ollama_status()
    installed: list[dict[str, Any]] = []
    if status["reachable"]:
        async with _client(15) as client:
            response = await client.get(f"{ollama_base_url()}/api/tags")
            response.raise_for_status()
            for item in response.json().get("models") or []:
                size = item.get("size")
                installed.append({
                    "name": item.get("name") or item.get("model"),
                    "size_bytes": size,
                    "size_gb": _size_gb(size if isinstance(size, int) else None),
                    "modified_at": item.get("modified_at"),
                    "digest": item.get("digest"),
                    "within_size_limit": not isinstance(size, int) or size <= MAX_MODEL_BYTES,
                    "selected": (item.get("name") or item.get("model")) == settings.ollama_model,
                })
    recommended = []
    installed_names = {item["name"] for item in installed}
    for item in RECOMMENDED_OLLAMA_MODELS:
        recommended.append({**item, "installed": item["name"] in installed_names, "within_size_limit": item["approx_size_gb"] <= MAX_MODEL_GB})
    return {"status": status, "installed": installed, "recommended": recommended, "max_model_gb": MAX_MODEL_GB}


def _matches_model(installed_name: str, requested: str) -> bool:
    current = installed_name.strip()
    wanted = requested.strip()
    return current == wanted or current.startswith(f"{wanted}:") or wanted.startswith(f"{current}:")


async def ensure_selectable_model(model: str) -> str:
    name = model.strip()
    if not name or len(name) > 120:
        raise ValueError("Enter a valid Ollama model name")
    models = await list_models()
    if not models["status"]["reachable"]:
        raise OllamaUnavailable("Ollama is not reachable. Start Ollama locally and confirm the backend base URL.")
    installed = next((item for item in models["installed"] if _matches_model(str(item.get("name") or ""), name)), None)
    if not installed:
        raise ValueError(f"{name} is not installed. Download it first, then select it.")
    size = installed.get("size_bytes")
    if isinstance(size, int) and size > MAX_MODEL_BYTES:
        size_gb = installed.get("size_gb") or round(size / (1024 ** 3), 2)
        raise ValueError(f"{installed['name']} is {size_gb} GB and exceeds the {MAX_MODEL_GB} GB local model limit")
    return str(installed["name"])


async def pull_model(model: str) -> dict[str, Any]:
    name = model.strip()
    if not name or len(name) > 120:
        raise ValueError("Enter a valid Ollama model name")
    recommended = next((item for item in RECOMMENDED_OLLAMA_MODELS if item["name"] == name), None)
    if recommended and recommended["approx_size_gb"] > MAX_MODEL_GB:
        raise ValueError(f"That model exceeds the {MAX_MODEL_GB} GB local model limit")
    try:
        async with _client(600) as client:
            response = await client.post(
                f"{ollama_base_url()}/api/pull",
                json={"name": name, "stream": False},
            )
            response.raise_for_status()
            payload = response.json() if response.content else {}
    except Exception as exc:
        raise OllamaUnavailable("Ollama could not download the requested model") from exc
    models = await list_models()
    installed = next((item for item in models["installed"] if item["name"] == name or str(item["name"]).startswith(name)), None)
    if installed and installed.get("size_bytes") and installed["size_bytes"] > MAX_MODEL_BYTES:
        raise ValueError(f"The downloaded model exceeds the {MAX_MODEL_GB} GB local model limit")
    return {"model": name, "status": payload.get("status") or "success", "installed": installed, "models": models}


def _chat_text(payload: dict[str, Any]) -> str:
    message = payload.get("message")
    if isinstance(message, dict):
        content = str(message.get("content") or "").strip()
        if content:
            return content
    return str(payload.get("response") or "").strip()


async def test_model(model: str | None = None) -> dict[str, Any]:
    selected = await ensure_selectable_model(model or settings.ollama_model)
    if _test_lock.locked():
        raise OllamaUnavailable("A local inference test is already running. Wait for it to finish.")
    await _test_lock.acquire()
    try:
        # qwen3.5 thinks for a long time on /api/generate. A short chat reply with
        # thinking disabled is enough to prove the installed model can answer.
        async with _client(90) as client:
            response = await client.post(
                f"{ollama_base_url()}/api/chat",
                json={
                    "model": selected,
                    "messages": [{"role": "user", "content": "Reply with exactly: ok"}],
                    "stream": False,
                    "think": False,
                    "options": {"num_predict": 16, "temperature": 0},
                },
            )
            response.raise_for_status()
            raw = _chat_text(response.json())
    except OllamaUnavailable:
        raise
    except Exception as exc:
        raise OllamaUnavailable("Local model inference test failed") from exc
    finally:
        _test_lock.release()
    if not raw:
        raise OllamaUnavailable("The local model returned an empty response")
    return {"ok": True, "model": selected, "response_preview": raw[:240]}
