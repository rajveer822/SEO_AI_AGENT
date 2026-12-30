from functools import lru_cache
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore", case_sensitive=False)

    app_env: str = "development"
    app_secret_key: str = "development-only-change-me"
    frontend_origin: str = "http://localhost:3000"
    backend_url: str = "http://localhost:8000"
    mongodb_url: str = "mongodb://localhost:27017"
    mongodb_database: str = "autonomous_seo_agent"
    redis_url: str = "redis://localhost:6379/0"
    llm_provider: str = Field(default="gemini", validation_alias=AliasChoices("LLM_PROVIDER", "AI_PROVIDER", "llm_provider"))
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    ollama_enabled: bool = False
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ai_timeout: int = 60
    ai_max_retries: int = 1
    crawler_max_pages: int = 100
    crawler_timeout: int = 20
    crawler_delay: float = 1.0
    crawler_max_concurrency: int = 3
    crawler_user_agent: str = "AutonomousSEOAgent/1.0"
    workspace_path: str = "./workspaces"
    max_upload_size_mb: int = 100
    max_archive_expanded_size_mb: int = 500
    max_archive_files: int = 10000
    github_token: str = ""
    git_commit_name: str = "Searchlight"
    git_commit_email: str = "searchlight@localhost"
    github_app_id: str = ""
    github_private_key: str = ""
    github_installation_id: str = ""
    google_oauth_enabled: bool = False
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:8000/api/search-console/oauth/callback"
    google_token_encryption_key: str = ""
    google_api_timeout: int = 20
    google_inspection_min_interval_ms: int = 150
    google_inspection_daily_limit: int = 1500
    sandbox_enabled: bool = True
    sandbox_cpu_limit: float = 2
    sandbox_memory_limit: str = "2048m"
    sandbox_timeout_seconds: int = 300
    sandbox_network_enabled: bool = False
    sandbox_image_node: str = "node:22-alpine"
    sandbox_image_python: str = "python:3.12-slim"
    sandbox_image_php: str = "php:8.3-cli-alpine"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

