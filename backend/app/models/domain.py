"""Phase 2 domain. All datetime columns are timezone-aware; money is decimal."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.vector import Vector


def status_type(name: str, *values: str) -> Enum:
    return Enum(
        *values,
        name=name,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
    )


class Record:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    is_test_data: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )


class StaffUser(Record, Base):
    __tablename__ = "staff_users"
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    auth_subject: Mapped[str | None] = mapped_column(String(255), unique=True)
    active: Mapped[bool] = mapped_column(default=False, server_default="false")
    roles: Mapped[list["StaffRoleAssignment"]] = relationship(back_populates="staff")


class StaffRole(Record, Base):
    __tablename__ = "staff_roles"
    name: Mapped[str] = mapped_column(String(50), unique=True)


class StaffRoleAssignment(Record, Base):
    __tablename__ = "staff_role_assignments"
    __table_args__ = (UniqueConstraint("staff_id", "role_id"),)
    staff_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff_users.id"), index=True
    )
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("staff_roles.id"), index=True)
    staff: Mapped[StaffUser] = relationship(back_populates="roles")
    role: Mapped[StaffRole] = relationship()


class Customer(Record, Base):
    __tablename__ = "customers"
    display_name: Mapped[str] = mapped_column(String(200))
    preferred_language: Mapped[str | None] = mapped_column(String(20))
    identities: Mapped[list["CustomerChannelIdentity"]] = relationship(
        back_populates="customer"
    )


class CustomerChannelIdentity(Record, Base):
    __tablename__ = "customer_channel_identities"
    __table_args__ = (UniqueConstraint("channel", "account_id", "external_id"),)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customers.id"), index=True
    )
    channel: Mapped[str] = mapped_column(
        status_type("identity_channel", "whatsapp", "facebook", "website")
    )
    account_id: Mapped[str] = mapped_column(String(200))
    external_id: Mapped[str] = mapped_column(String(255))
    verified: Mapped[bool] = mapped_column(default=False)
    customer: Mapped[Customer] = relationship(back_populates="identities")
    conversations: Mapped[list["Conversation"]] = relationship(
        back_populates="identity"
    )


class Conversation(Record, Base):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("discovery_version >= 0", name="discovery_version_nonnegative"),
    )
    inbound_count: Mapped[int] = mapped_column(Integer, server_default="0")
    ownership_generation: Mapped[int] = mapped_column(Integer, server_default="0")
    staff_owned: Mapped[bool] = mapped_column(Boolean, server_default="false")
    discovery_version: Mapped[int] = mapped_column(Integer, server_default="0")
    discovery_state: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    identity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_channel_identities.id"), index=True
    )
    status: Mapped[str] = mapped_column(
        status_type("conversation_status", "open", "closed"), default="open", index=True
    )
    identity: Mapped[CustomerChannelIdentity] = relationship(
        back_populates="conversations"
    )
    messages: Mapped[list["Message"]] = relationship(back_populates="conversation")


class Message(Record, Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id", "acceptance_sequence", name="uq_message_acceptance"
        ),
        UniqueConstraint("provider_scope", "external_id"),
        CheckConstraint(
            "(external_id IS NULL) OR (provider_scope IS NOT NULL)",
            name="message_external_scope",
        ),
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    acceptance_sequence: Mapped[int | None] = mapped_column(Integer)
    provider_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_scope: Mapped[str | None] = mapped_column(String(255))
    external_id: Mapped[str | None] = mapped_column(String(255))
    direction: Mapped[str] = mapped_column(
        status_type("message_direction", "inbound", "outbound", "internal")
    )
    body: Mapped[str] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(20))
    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class ProductCategory(Record, Base):
    __tablename__ = "product_categories"
    name: Mapped[str] = mapped_column(String(200), unique=True)


class Product(Record, Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "price IS NULL OR price >= 0", name="product_price_nonnegative"
        ),
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_categories.id"), index=True
    )
    sku: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="LKR")
    status: Mapped[str] = mapped_column(
        status_type("product_status", "draft", "approved", "archived"), default="draft"
    )
    category: Mapped[ProductCategory | None] = relationship()
    images: Mapped[list["ProductImage"]] = relationship(back_populates="product")


class StorageObject(Record, Base):
    __tablename__ = "storage_objects"
    __table_args__ = (CheckConstraint("size_bytes > 0", name="storage_positive_size"),)
    object_key: Mapped[str] = mapped_column(String(255), unique=True)
    original_name: Mapped[str] = mapped_column(String(200))
    mime_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str] = mapped_column(
        status_type("storage_purpose", "product_image", "knowledge", "complaint")
    )
    backend: Mapped[str] = mapped_column(String(30), default="local")
    owner_subject: Mapped[str] = mapped_column(String(200))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProductImage(Record, Base):
    __tablename__ = "product_images"
    __table_args__ = (UniqueConstraint("product_id", "storage_id"),)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    storage_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_objects.id"), index=True
    )
    alt_text: Mapped[str] = mapped_column(String(200))
    product: Mapped[Product] = relationship(back_populates="images")
    storage: Mapped[StorageObject] = relationship()


class KnowledgeDocument(Record, Base):
    __tablename__ = "knowledge_documents"
    title: Mapped[str] = mapped_column(String(200))
    storage_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_objects.id"), index=True
    )
    status: Mapped[str] = mapped_column(
        status_type("knowledge_status", "draft", "approved", "archived"),
        default="draft",
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint(
            "status != 'approved' OR (approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="knowledge_approval_required",
        ),
    )
    chunks: Mapped[list["KnowledgeChunk"]] = relationship(back_populates="document")


class KnowledgeChunk(Record, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "position"),
        CheckConstraint("position >= 0", name="chunk_position_nonnegative"),
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_documents.id"), index=True
    )
    revision_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_revisions.id", name="fk_knowledge_chunks_revision_id"),
        index=True,
    )
    position: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector())
    embedding_model: Mapped[str | None] = mapped_column(String(128))
    embedding_hash: Mapped[str | None] = mapped_column(String(64))
    document: Mapped[KnowledgeDocument] = relationship(back_populates="chunks")


class SupportTicket(Record, Base):
    __tablename__ = "support_tickets"
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    subject: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(
        status_type("ticket_status", "open", "assigned", "resolved", "closed"),
        default="open",
        index=True,
    )
    conversation: Mapped[Conversation] = relationship()
    assignments: Mapped[list["TicketAssignment"]] = relationship(
        back_populates="ticket"
    )


class TicketAssignment(Record, Base):
    __tablename__ = "ticket_assignments"
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("support_tickets.id"), index=True
    )
    staff_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("staff_users.id"), index=True
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ticket: Mapped[SupportTicket] = relationship(back_populates="assignments")
    staff: Mapped[StaffUser] = relationship()


class TicketAttachment(Record, Base):
    __tablename__ = "ticket_attachments"
    __table_args__ = (UniqueConstraint("ticket_id", "storage_id"),)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("support_tickets.id"), index=True
    )
    storage_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_objects.id"), index=True
    )


class SalesInquiry(Record, Base):
    __tablename__ = "sales_inquiries"
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("products.id"), index=True
    )
    status: Mapped[str] = mapped_column(
        status_type("inquiry_status", "open", "closed"), default="open"
    )
    notes: Mapped[str] = mapped_column(Text)


class Order(Record, Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("provisional = true", name="orders_provisional_only"),
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customers.id"), index=True
    )
    reference: Mapped[str] = mapped_column(String(100), unique=True)
    provisional: Mapped[bool] = mapped_column(default=True, server_default="true")
    status: Mapped[str] = mapped_column(
        status_type("order_status", "draft", "cancelled"), default="draft"
    )
    currency: Mapped[str] = mapped_column(String(3), default="LKR")
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order")


class OrderItem(Record, Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="item_positive_quantity"),
        CheckConstraint("unit_price >= 0", name="item_nonnegative_price"),
        UniqueConstraint("order_id", "product_id"),
    )
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), index=True)
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    order: Mapped[Order] = relationship(back_populates="items")
    product: Mapped[Product] = relationship()


class AuditLog(Record, Base):
    __tablename__ = "audit_logs"
    actor_subject: Mapped[str] = mapped_column(String(200))
    action: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True)
    entity_type: Mapped[str] = mapped_column(String(100))


class IntegrationJob(Record, Base):
    __tablename__ = "integration_jobs"
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True)
    integration: Mapped[str] = mapped_column(String(50))
    failure_reason: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(
        status_type("job_status", "pending", "running", "succeeded", "failed"),
        default="pending",
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="job_attempts_nonnegative"),
    )


class WhatsAppOutbound(Record, Base):
    """Durable dispatch metadata; message body stays in the existing Message table."""

    __tablename__ = "whatsapp_outbound"
    __table_args__ = (
        UniqueConstraint("account_id", "idempotency_key"),
        CheckConstraint("attempts >= 0", name="outbound_attempts_nonnegative"),
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id"), unique=True
    )
    account_id: Mapped[str] = mapped_column(String(200))
    recipient: Mapped[str] = mapped_column(String(255))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(
        status_type(
            "outbound_state",
            "pending",
            "sending",
            "sent",
            "delivered",
            "read",
            "failed",
            "uncertain",
        ),
        default="pending",
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[Message] = relationship()


class WhatsAppReceipt(Record, Base):
    """Minimal durable status inbox, including statuses arriving before send results."""

    __tablename__ = "whatsapp_receipts"
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    account_id: Mapped[str] = mapped_column(String(200), index=True)
    external_id: Mapped[str] = mapped_column(String(255), index=True)
    recipient: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(64))
    provider_timestamp: Mapped[str] = mapped_column(String(20))
    callback_id: Mapped[str | None] = mapped_column(String(128))


class AIProcessing(Record, Base):
    """One reviewed-draft processing record per inbound message, never an outbox job."""

    __tablename__ = "ai_processing"
    __table_args__ = (
        CheckConstraint("format_version IN (1,2)", name="processing_format_supported"),
    )
    format_version: Mapped[int] = mapped_column(Integer, server_default="1")
    ownership_generation: Mapped[int | None] = mapped_column(Integer)
    discovery_version: Mapped[int | None] = mapped_column(Integer)
    source_message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id"), unique=True
    )
    status: Mapped[str] = mapped_column(
        status_type(
            "ai_processing_status", "running", "completed", "failed", "uncertain"
        )
    )
    outcome: Mapped[str | None] = mapped_column(
        status_type(
            "ai_outcome",
            "answer",
            "clarification_required",
            "human_handoff",
            "insufficient_knowledge",
            "provider_error",
        )
    )
    result: Mapped[dict | None] = mapped_column(JSON)
    understanding: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    usage: Mapped[dict | None] = mapped_column(JSON)
    source_hash: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    error_code: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProductVariant(Record, Base):
    __tablename__ = "product_variants"
    product_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("products.id"), index=True)
    sku: Mapped[str] = mapped_column(String(80), unique=True)
    market: Mapped[str] = mapped_column(String(32), index=True)
    size_cm: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    coating: Mapped[str] = mapped_column(String(80))
    attributes: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(
        status_type("variant_status", "draft", "approved", "archived"), default="draft"
    )
    conflicted: Mapped[bool] = mapped_column(Boolean, server_default="false")
    approved_hash: Mapped[str | None] = mapped_column(String(64))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("size_cm > 0", name="variant_size_positive"),
        CheckConstraint(
            "status != 'approved' OR (approved_hash IS NOT NULL AND approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="variant_approval_required",
        ),
    )


class ProductAlias(Record, Base):
    __tablename__ = "product_aliases"
    variant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("product_variants.id"), index=True
    )
    normalized: Mapped[str] = mapped_column(String(200), index=True)
    __table_args__ = (UniqueConstraint("variant_id", "normalized"),)


class KnowledgeRevision(Record, Base):
    __tablename__ = "knowledge_revisions"
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_documents.id"), index=True
    )
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_variants.id", name="fk_knowledge_revision_variant"),
        index=True,
    )
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_hash: Mapped[str] = mapped_column(String(64))
    approved_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(
        status_type(
            "revision_status",
            "draft",
            "in_review",
            "approved",
            "published",
            "superseded",
            "retired",
        ),
        default="draft",
    )
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("staff_users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    product_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("products.id"))
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("product_categories.id")
    )
    kind: Mapped[str] = mapped_column(String(32))
    market: Mapped[str] = mapped_column(String(32))
    language: Mapped[str] = mapped_column(String(20))
    __table_args__ = (
        CheckConstraint(
            "valid_until IS NULL OR valid_until > valid_from", name="revision_dates"
        ),
        CheckConstraint(
            "status NOT IN ('approved','published','superseded') OR (approved_hash = manifest_hash AND approved_hash IS NOT NULL AND approved_by IS NOT NULL AND approved_at IS NOT NULL)",
            name="revision_approval",
        ),
    )


class KnowledgePublication(Record, Base):
    __tablename__ = "knowledge_publications"
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_documents.id"), unique=True
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_revisions.id"), unique=True
    )


class KnowledgeReviewEvent(Record, Base):
    __tablename__ = "knowledge_review_events"
    revision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("knowledge_revisions.id"), index=True
    )
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("staff_users.id"))
    action: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(String(500))
    manifest_hash: Mapped[str] = mapped_column(String(64))
