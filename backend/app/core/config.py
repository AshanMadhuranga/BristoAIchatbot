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
    cors_origins: list[str] = ["http://localhost:5173"]
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
