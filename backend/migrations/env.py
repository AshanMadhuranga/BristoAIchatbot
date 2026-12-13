from alembic import context
from sqlalchemy import create_engine

from app.core.migrations import migration_url
from app.models import domain  # noqa: F401
from app.models.base import Base

if context.is_offline_mode():
    url = migration_url()
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(migration_url(), hide_parameters=True)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
