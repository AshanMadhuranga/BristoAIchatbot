import secrets

from fastapi import Header, HTTPException

from app.core.config import get_settings


def require_development_access(authorization: str | None = Header(default=None)) -> str:
    settings = get_settings()
    token = settings.dev_api_token
    if (
        settings.app_env != "development"
        or not settings.dev_api_enabled
        or not token
        or len(token.get_secret_value()) < 32
    ):
        raise HTTPException(404, "Development API disabled")
    expected = "Bearer " + token.get_secret_value()
    if not authorization or not secrets.compare_digest(authorization, expected):
        raise HTTPException(
            401, "Authentication required", headers={"WWW-Authenticate": "Bearer"}
        )
    return "development-operator"
