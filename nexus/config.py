"""Application settings and YAML model registry loader."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODELS_CONFIG_PATH = PROJECT_ROOT / "config" / "models.yaml"


class Settings(BaseSettings):
    """Typed environment settings for NEXUS v4.0."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url_pooled: str = (
        "postgresql://nexus_app:nexus_app_pass@localhost:5432/nexus"
    )
    database_url_direct: str = (
        "postgresql://nexus_app:nexus_app_pass@localhost:5432/nexus"
    )
    database_url_admin: str = (
        "postgresql://nexus_admin:nexus_dev_pass@localhost:5432/nexus"
    )
    nexus_default_tenant_id: UUID = UUID("00000000-0000-0000-0000-000000000001")

    nvidia_nim_api_key: str = ""
    groq_api_key: str = ""
    gemini_api_key: str = ""
    ollama_base_url: str = ""

    github_pat: str = ""
    github_oauth_client_id: str = ""
    github_oauth_client_secret: str = ""
    allowed_github_login: str = "krish10a"
    allowed_github_id: str = ""
    session_secret: str = ""
    cron_secret: str = ""

    openalex_api_key: str = ""
    youtube_data_api_key: str = ""
    arxiv_contact_email: str = ""

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    age_backup_public_key: str = ""
    nexus_backup_fernet_key: str = ""

    fake_provider: bool = True


class ProviderConfig(BaseModel):
    """Single provider tier definition from config/models.yaml."""

    model_config = ConfigDict(extra="forbid")

    family: str
    base_url: str
    model: str
    model_env: str | None = None
    fallback_model: str | None = None
    api_key_env: str | None = None
    enabled: bool = True
    rpm_limit: int = Field(gt=0)
    rpm_max_aimd: int | None = None
    rpm_burst: int = Field(gt=0)
    tpm_limit: int = Field(gt=0)
    rpd_limit: int = Field(ge=0)
    media_sec_limit: int = Field(default=0, ge=0)
    max_concurrency: int = Field(gt=0)
    capabilities: list[str] = Field(default_factory=list)


class ModelsConfig(BaseModel):
    """Parsed mutable provider registry and routing policy."""

    model_config = ConfigDict(extra="forbid")

    version: str
    wfq_daily_floors: dict[str, float]
    providers: dict[str, ProviderConfig]
    routing: dict[str, list[str]]


def load_settings() -> Settings:
    """Load application settings from environment and optional .env file."""
    return Settings()


def load_models_config(path: Path | None = None) -> ModelsConfig:
    """Load and validate the provider/model registry YAML file with env overrides."""
    config_path = path or DEFAULT_MODELS_CONFIG_PATH
    raw: dict[str, Any] = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    cfg = ModelsConfig.model_validate(raw)

    # Apply environment variable overrides for model slugs and Ollama enablement.
    for key, pcfg in cfg.providers.items():
        if pcfg.model_env:
            override = os.getenv(pcfg.model_env, "").strip()
            if override:
                pcfg.model = override
        if key == "local:ollama" and os.getenv("OLLAMA_BASE_URL", "").strip():
            pcfg.base_url = os.getenv("OLLAMA_BASE_URL", "").strip()
            pcfg.enabled = True
    return cfg
