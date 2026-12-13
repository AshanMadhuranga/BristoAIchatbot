"""Administrative credentials are loaded only by migration/provisioning tools."""

import os

from dotenv import dotenv_values


def migration_url() -> str:
    url = os.environ.get("MIGRATION_DATABASE_URL") or dotenv_values(
        ".env.migrations"
    ).get("MIGRATION_DATABASE_URL")
    if not url:
        raise RuntimeError("Configure MIGRATION_DATABASE_URL in .env.migrations")
    return url
