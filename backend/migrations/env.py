from alembic import context

from app.core.config import get_settings
from app.core.database import get_engine
from app.models import domain  # noqa: F401
from app.models.base import Base

if context.is_offline_mode():
    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is required")
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    with get_engine().connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
