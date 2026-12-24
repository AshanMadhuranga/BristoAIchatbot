"""Separate evaluation identity with unchanged offline defaults and explicit scopes."""

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import Settings

DATABASE = "bristo_m45c_eval"
OWNER = "bristo_m45c_owner"
RUNTIME = "bristo_runtime"
PORT = 5547


class RealEnvironment(BaseSettings):
    admin_database_url: SecretStr | None = None
    runtime_database_url: SecretStr
    model_config = SettingsConfigDict(
        env_prefix="BRISTO_REAL_EVAL_", env_file=None, extra="forbid", frozen=True
    )

    @model_validator(mode="after")
    def isolated(self):
        try:
            urls = [make_url(self.runtime_database_url.get_secret_value())]
            if self.admin_database_url:
                urls.append(make_url(self.admin_database_url.get_secret_value()))
            if (
                any(
                    u.drivername != "postgresql+psycopg"
                    or u.host != "127.0.0.1"
                    or u.port != PORT
                    or u.database != DATABASE
                    or not u.password
                    or u.query
                    for u in urls
                )
                or urls[0].username != RUNTIME
            ):
                raise ValueError
            if len(urls) == 2 and (
                urls[1].username != OWNER or urls[0].password == urls[1].password
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Separate loopback 4.5C credentials required") from None
        return self

    def url(self, *, admin=False):
        value = self.admin_database_url if admin else self.runtime_database_url
        if value is None:
            raise ValueError("Explicit evaluation owner credential required")
        return make_url(value.get_secret_value())


def offline_settings():
    """No .env, cached normal Settings, keys or capability overrides."""
    settings = Settings(_env_file=None)
    if (
        settings.app_env != "development"
        or settings.ai_provider != "mock"
        or settings.ai_openai_enabled
        or settings.ai_openai_synthetic_trial
        or settings.ai_scheduling_enabled
        or settings.whatsapp_outbound_enabled
    ):
        raise ValueError("4.5C implementation is offline mock-HTTP only")
    return settings.model_copy(
        update={
            "ai_conversation_enabled": True,
            "ai_knowledge_market": "LK",
            "openai_api_key": None,
            "database_url": None,
        }
    )


def check_identity(connection):
    row = connection.execute(
        text("SELECT current_database(), current_user, inet_server_port()")
    ).one()
    if row[0] != DATABASE or row[1] not in {OWNER, RUNTIME} or row[2] != 5432:
        raise ValueError("Dedicated evaluation database identity required")


class EvaluationScope:
    """Typed evaluation admission; live sessions additionally require bound receipts."""

    def __init__(self, environment, runtime, settings):
        if type(environment) is not RealEnvironment:
            raise ValueError("Validated evaluation profile required")
        self.environment, self.runtime, self.settings = environment, runtime, settings

    def validate(self, engine, provider, retriever):
        from app.evaluation.live_transport import LiveSession
        from app.evaluation.real_provider import ProfileEmbedding, RecordingProvider

        if (
            engine is not self.runtime
            or engine.url != self.environment.url()
            or type(provider) is not RecordingProvider
            or type(retriever.embedder) is not ProfileEmbedding
            or provider.session is not retriever.embedder.session
            or (
                not provider.session.offline_only
                and type(provider.session) is not LiveSession
            )
            or self.settings != offline_settings()
        ):
            raise ValueError("Offline evaluation dependencies required")
        with engine.connect() as connection:
            check_identity(connection)
        if type(provider.session) is LiveSession:
            provider.session.authorize_context()
        return self.settings

    def admission(self, session, source):
        from app.evaluation.real_dataset import marker

        check_identity(session)
        marker(session, ready=True)
        if (
            not source.is_test_data
            or not source.conversation.is_test_data
            or not source.conversation.identity.is_test_data
            or not source.conversation.identity.customer.is_test_data
            or source.conversation.identity.account_id != "m45c-fictional"
        ):
            raise ValueError("Fictional evaluation messages required")
