"""Retry physical deletion of already-revoked files. Dry-run by default."""

import argparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_engine
from app.integrations.storage import get_storage
from app.models.domain import StorageObject


def cleanup(session: Session, apply: bool = False) -> int:
    storage = get_storage()
    records = session.scalars(
        select(StorageObject).where(StorageObject.deleted_at.is_not(None))
    )
    count = 0
    for record in records:
        count += 1
        if apply:
            storage.delete(record.object_key)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if get_settings().app_env != "development":
        raise SystemExit("Development cleanup only")
    with Session(get_engine()) as session:
        print("Tombstoned files:", cleanup(session, args.apply))
