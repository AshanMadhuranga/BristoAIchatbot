"""Separate process-environment credentials; never reads or writes private files."""

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

DATABASE = "bristo_m45_eval"
PORT = 5545
OWNER = "bristo_eval_owner"
RUNTIME = "bristo_runtime"


class EvaluationSettings(BaseSettings):
    admin_database_url: SecretStr
    runtime_database_url: SecretStr
    model_config = SettingsConfigDict(
        env_prefix="BRISTO_EVAL_", env_file=None, extra="ignore", frozen=True
    )

    @model_validator(mode="after")
    def isolated_target(self):
        try:
            owner, runtime = self.urls()
            valid = all(
                u.drivername == "postgresql+psycopg"
                and u.host in {"localhost", "127.0.0.1"}
                and u.port == PORT
                and u.database == DATABASE
                and u.password
                and not u.query
                for u in (owner, runtime)
            )
            valid = valid and owner.host == runtime.host and owner.username == OWNER
            valid = (
                valid
                and runtime.username == RUNTIME
                and owner.password != runtime.password
            )
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ValueError(
                "Dedicated local evaluation target and separate credentials required"
            )
        return self

    def urls(self):
        return tuple(
            make_url(value.get_secret_value())
            for value in (
                self.admin_database_url,
                self.runtime_database_url,
            )
        )


def require_offline():
    from app.core.config import get_settings

    settings = get_settings()
    if (
        settings.app_env != "development"
        or settings.ai_provider != "mock"
        or settings.ai_openai_enabled
        or settings.ai_openai_synthetic_trial
        or settings.ai_scheduling_enabled
        or settings.whatsapp_outbound_enabled
    ):
        raise ValueError(
            "Evaluation preparation requires offline mock-only configuration"
        )


def check_connection(connection):
    from sqlalchemy import text

    if connection.scalar(text("SELECT current_database()")) != DATABASE:
        raise ValueError("Evaluation database required")
