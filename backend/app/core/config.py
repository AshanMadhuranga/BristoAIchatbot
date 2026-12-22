from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    dev_api_enabled: bool = False
    dev_api_token: SecretStr | None = None
    storage_backend: str = "local"
    storage_root: Path = Path("data/private-storage")
    storage_max_bytes: int = 5 * 1024 * 1024
    database_url: str | None = None
    whatsapp_verify_token: SecretStr | None = None
    meta_app_secret: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_access_token: SecretStr | None = None
    meta_graph_api_version: str | None = Field(default=None, pattern=r"^v[0-9]+\.0$")
    whatsapp_outbound_enabled: bool = False
    whatsapp_test_recipients: list[str] = []
    ai_scheduling_enabled: bool = False
    ai_conversation_enabled: bool = False
    ai_knowledge_market: str = "fictional"
    ai_provider: str = "mock"
    ai_openai_enabled: bool = False
    ai_openai_synthetic_trial: bool = False
    openai_api_key: SecretStr | None = None
    openai_model: str | None = None
    openai_embedding_model: str | None = None
    ai_timeout_seconds: float = Field(default=20, ge=1, le=60)
    ai_max_attempts: int = Field(default=2, ge=1, le=3)
    ai_max_output_tokens: int = Field(default=1500, ge=256, le=4096)
    cors_origins: list[str] = ["http://localhost:5173"]
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
