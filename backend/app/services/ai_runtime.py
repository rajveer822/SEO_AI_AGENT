from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings
from app.models.documents import ApplicationSettingsDocument

SETTINGS_KEY = "ai_runtime"
RECOMMENDED_OLLAMA_MODELS = [
    {"name": "qwen2.5-coder:7b", "label": "Qwen2.5 Coder 7B", "approx_size_gb": 4.7, "purpose": "Source-code understanding and SEO fixes"},
    {"name": "deepseek-coder:6.7b", "label": "DeepSeek Coder 6.7B", "approx_size_gb": 3.8, "purpose": "Local code analysis and patch generation"},
    {"name": "codellama:7b", "label": "Code Llama 7B", "approx_size_gb": 3.8, "purpose": "General programming assistance"},
]


def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.app_secret_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


async def load_runtime_settings() -> dict[str, Any]:
    document = await ApplicationSettingsDocument.find_one(ApplicationSettingsDocument.key == SETTINGS_KEY)
    return dict(document.value) if document else {}


async def save_runtime_settings(updates: dict[str, Any]) -> dict[str, Any]:
    document = await ApplicationSettingsDocument.find_one(ApplicationSettingsDocument.key == SETTINGS_KEY)
    current = dict(document.value) if document else {}
    current.update(updates)
    now = datetime.now(timezone.utc)
    if document:
        document.value = current
        document.updated_at = now
        await document.save()
    else:
        await ApplicationSettingsDocument(key=SETTINGS_KEY, value=current, created_at=now, updated_at=now).insert()
    apply_runtime_settings(current)
    return current


def apply_runtime_settings(values: dict[str, Any]) -> None:
    if values.get("gemini_model"):
        settings.gemini_model = str(values["gemini_model"])
    if values.get("ollama_model"):
        settings.ollama_model = str(values["ollama_model"])
    if "ollama_enabled" in values:
        settings.ollama_enabled = bool(values["ollama_enabled"])
    if values.get("ollama_base_url"):
        settings.ollama_base_url = str(values["ollama_base_url"])
    encrypted = values.get("gemini_api_key_encrypted")
    if isinstance(encrypted, str) and encrypted:
        decrypted = decrypt_secret(encrypted)
        if decrypted:
            settings.gemini_api_key = decrypted
    from app.agents.ai import ai_manager
    ai_manager.configuration.gemini_model = settings.gemini_model
    ai_manager.configuration.ollama_enabled = settings.ollama_enabled
    ai_manager.configuration.ollama_base_url = settings.ollama_base_url
    ai_manager.configuration.ollama_model = settings.ollama_model
    ai_manager.configuration.provider = settings.llm_provider
