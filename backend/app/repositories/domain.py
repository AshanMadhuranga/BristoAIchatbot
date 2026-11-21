from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import Base


class Repository:
    def __init__(self, session: Session, model: type[Base]) -> None:
        self.session = session
        self.model = model

    def get(self, identifier: UUID) -> Base | None:
        return self.session.get(self.model, identifier)

    def page(self, offset: int, limit: int) -> list[Base]:
        return list(
            self.session.scalars(
                select(self.model).order_by(self.model.id).offset(offset).limit(limit)
            )
        )

    def add(self, record: Base) -> Base:
        self.session.add(record)
        self.session.flush()
        return record
