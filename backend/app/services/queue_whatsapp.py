"""Local operator queue command. No public manual-send endpoint exists."""

import json
import sys
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.database import get_engine
from app.services.whatsapp_outbound import enqueue


def main():
    # JSON stdin avoids exposing customer text in shell arguments/history.
    data = json.loads(sys.stdin.read(32768))
    with Session(get_engine()) as session, session.begin():
        job = enqueue(
            session,
            UUID(data["conversation_id"]),
            data["body"],
            data["idempotency_key"],
        )
        identifier = str(job.id)
    print("Queued outbound ID:", identifier)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 -- sanitized CLI boundary
        raise SystemExit(
            "Queue request failed; verify input and private configuration."
        ) from None
