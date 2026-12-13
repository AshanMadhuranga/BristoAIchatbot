"""Run migrations/tests only against the explicitly named local test database."""

import os
import subprocess
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.core.migrations import migration_url

url = make_url(migration_url())
if (
    get_settings().app_env != "development"
    or url.host not in {"localhost", "127.0.0.1"}
    or url.database != "bristo_local"
):
    raise SystemExit("Only the local Bristo development database may provision tests")
admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
with admin.connect() as connection:
    exists = connection.execute(
        text("SELECT 1 FROM pg_database WHERE datname='bristo_phase2_test'")
    ).scalar()
    if not exists:
        connection.execute(text("CREATE DATABASE bristo_phase2_test"))
admin.dispose()
env = os.environ.copy()
env["TEST_DATABASE_URL"] = url.set(database="bristo_phase2_test").render_as_string(
    hide_password=False
)
env["MIGRATION_DATABASE_URL"] = env["TEST_DATABASE_URL"]
runtime = make_url(get_settings().database_url)
env["TEST_RUNTIME_DATABASE_URL"] = runtime.set(
    database="bristo_phase2_test"
).render_as_string(hide_password=False)
raise SystemExit(
    subprocess.call(
        [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider"], env=env
    )
)
