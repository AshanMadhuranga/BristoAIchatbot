from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    dev_api_enabled: bool = False
    dev_api_token: SecretStr | None = None
    storage_backend: str = "local"
    storage_root: Path = Path("data/private-storage")
    storage_max_bytes: int = 5 * 1024 * 1024
    database_url: str | None = None
    cors_origins: list[str] = ["http://localhost:5173"]
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
