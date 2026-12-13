from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from app.core.config import get_settings


@lru_cache
def get_engine() -> Engine:
    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is required for database operations")
    return create_engine(url, pool_pre_ping=True, hide_parameters=True)


def get_session() -> Generator[Session, None, None]:
    with Session(get_engine()) as session:
        yield session
