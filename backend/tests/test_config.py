from app.core.config import Settings


def test_environment_configuration(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:7777"]')
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://localhost/test_only")
    settings = Settings(_env_file=None)
    assert settings.cors_origins == ["http://localhost:7777"]
    assert settings.database_url == "postgresql+psycopg://localhost/test_only"
