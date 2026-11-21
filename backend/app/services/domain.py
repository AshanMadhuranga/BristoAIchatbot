from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.models.domain import (
    Conversation,
    IntegrationJob,
    Order,
    Product,
    SalesInquiry,
    SupportTicket,
)
from app.repositories.domain import Repository


class ProductInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(min_length=1, max_length=80, pattern=r"^[A-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    price: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="LKR", pattern=r"^[A-Z]{3}$")
    category_id: UUID | None = None


def create_product(session: Session, data: ProductInput) -> Product:
    product = Product(**data.model_dump(), is_test_data=True)
    Repository(session, Product).add(product)
    return product


TRANSITIONS = {
    Conversation: {"open": {"closed"}, "closed": {"open"}},
    SupportTicket: {
        "open": {"assigned"},
        "assigned": {"resolved", "open"},
        "resolved": {"closed", "open"},
        "closed": set(),
    },
    Order: {"draft": {"cancelled"}, "cancelled": set()},
    SalesInquiry: {"open": {"closed"}, "closed": set()},
    IntegrationJob: {
        "pending": {"running"},
        "running": {"succeeded", "failed"},
        "failed": {"pending"},
        "succeeded": set(),
    },
}


def transition(
    record: Conversation | SupportTicket | Order | SalesInquiry | IntegrationJob,
    target: str,
) -> None:
    if target not in TRANSITIONS[type(record)].get(record.status, set()):
        raise ValueError("Invalid status transition")
    record.status = target
