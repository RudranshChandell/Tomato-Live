"""SQLAlchemy 2.0 ORM models enforcing Tomato Live invariants in PostgreSQL."""

from datetime import datetime
from decimal import Decimal
import enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class UserRole(str, enum.Enum):
    """Supported authorization roles."""

    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


class OrderStatus(str, enum.Enum):
    """Order lifecycle states enforced by the transition state machine."""

    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class PaymentStatus(str, enum.Enum):
    """Order payment verification status."""

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class OfferStatus(str, enum.Enum):
    """Dispatch offer lifecycle states."""

    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"


class AssignmentStatus(str, enum.Enum):
    """Order assignment lifecycle states."""

    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


def _enum_values(enum_cls: type[enum.Enum]) -> list[str]:
    return [member.value for member in enum_cls]


user_role_enum = Enum(
    UserRole,
    name="user_role",
    values_callable=_enum_values,
)
order_status_enum = Enum(
    OrderStatus,
    name="order_status",
    values_callable=_enum_values,
)
payment_status_enum = Enum(
    PaymentStatus,
    name="payment_status",
    values_callable=_enum_values,
)
offer_status_enum = Enum(
    OfferStatus,
    name="offer_status",
    values_callable=_enum_values,
)
assignment_status_enum = Enum(
    AssignmentStatus,
    name="assignment_status",
    values_callable=_enum_values,
)


class User(Base):
    """Authenticated principal (customer, restaurant owner, rider, or admin)."""

    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    email: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
        index=True,
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(user_role_enum, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    restaurants: Mapped[list["Restaurant"]] = relationship(back_populates="owner")
    rider_profile: Mapped["Rider | None"] = relationship(
        back_populates="user",
        uselist=False,
    )


class Restaurant(Base):
    """Restaurant entity storing pickup coordinates and owner link."""

    __tablename__ = "restaurants"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    owner_user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    lat: Mapped[float] = mapped_column(Double, nullable=False)
    lng: Mapped[float] = mapped_column(Double, nullable=False)

    owner: Mapped["User"] = relationship(back_populates="restaurants")
    orders: Mapped[list["Order"]] = relationship(back_populates="restaurant")


class Rider(Base):
    """Rider fleet record with DB-enforced capacity bounds."""

    __tablename__ = "riders"
    __table_args__ = (
        CheckConstraint("capacity >= 1", name="ck_riders_capacity_positive"),
        CheckConstraint(
            "active_order_count >= 0 AND active_order_count <= capacity",
            name="ck_riders_active_order_bounds",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    user_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=2, server_default="2")
    active_order_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    is_online: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    last_lat: Mapped[float | None] = mapped_column(Double, nullable=True)
    last_lng: Mapped[float | None] = mapped_column(Double, nullable=True)
    last_speed_kmh: Mapped[float] = mapped_column(
        Double,
        nullable=False,
        default=24.0,
        server_default="24.0",
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    user: Mapped["User"] = relationship(back_populates="rider_profile")
    assigned_orders: Mapped[list["Order"]] = relationship(back_populates="assigned_rider")
    offers: Mapped[list["DispatchOffer"]] = relationship(back_populates="rider")
    assignments: Mapped[list["OrderAssignment"]] = relationship(back_populates="rider")


class Order(Base):
    """Core order aggregate with monetary and coordinate invariants."""

    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("total >= 0", name="ck_orders_total_non_negative"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    customer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    restaurant_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("restaurants.id"),
        nullable=False,
        index=True,
    )
    assigned_rider_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("riders.id"),
        nullable=True,
        index=True,
    )
    status: Mapped[OrderStatus] = mapped_column(
        order_status_enum,
        nullable=False,
        default=OrderStatus.PLACED,
        server_default=OrderStatus.PLACED.value,
        index=True,
    )
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    pickup_lat: Mapped[float] = mapped_column(Double, nullable=False)
    pickup_lng: Mapped[float] = mapped_column(Double, nullable=False)
    dropoff_lat: Mapped[float] = mapped_column(Double, nullable=False)
    dropoff_lng: Mapped[float] = mapped_column(Double, nullable=False)
    payment_status: Mapped[PaymentStatus] = mapped_column(
        payment_status_enum,
        nullable=False,
        default=PaymentStatus.PENDING,
        server_default=PaymentStatus.PENDING.value,
    )
    eta_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_batched: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    customer: Mapped["User"] = relationship(foreign_keys=[customer_id])
    restaurant: Mapped["Restaurant"] = relationship(back_populates="orders")
    assigned_rider: Mapped["Rider | None"] = relationship(back_populates="assigned_orders")
    events: Mapped[list["OrderEvent"]] = relationship(back_populates="order")
    offers: Mapped[list["DispatchOffer"]] = relationship(back_populates="order")
    assignments: Mapped[list["OrderAssignment"]] = relationship(back_populates="order")


class IdempotencyKey(Base):
    """Per-actor idempotency registry preventing duplicate order creation."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("key", "actor_id", name="uq_idempotency_key_actor"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    response_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class OrderEvent(Base):
    """Immutable append-only audit log of every order state transition."""

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    to_status: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(64), nullable=False)
    # Column name in PostgreSQL is literally `metadata`; attribute renamed to avoid Base clash.
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    order: Mapped["Order"] = relationship(back_populates="events")


class PaymentEvent(Base):
    """Webhook event deduplication ledger keyed by provider event_id."""

    __tablename__ = "payment_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    order_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=True,
        index=True,
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class DispatchOffer(Base):
    """Time-bounded dispatch offer extended to a single rider for an order."""

    __tablename__ = "dispatch_offers"
    __table_args__ = (
        # Guarantees at most one active PENDING offer per order at any instant.
        Index(
            "uq_pending_offer_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        # Fast candidate exclusion when re-offering after expiry/rejection.
        Index(
            "idx_offers_order_rider_status",
            "order_id",
            "rider_id",
            "status",
        ),
        # Fast scan for the 1-second offer timeout sweeper.
        Index(
            "idx_offers_pending_expires",
            "expires_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    rider_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("riders.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[OfferStatus] = mapped_column(
        offer_status_enum,
        nullable=False,
        default=OfferStatus.PENDING,
        server_default=OfferStatus.PENDING.value,
    )
    offered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    responded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    distance_meters: Mapped[float | None] = mapped_column(Double, nullable=True)

    order: Mapped["Order"] = relationship(back_populates="offers")
    rider: Mapped["Rider"] = relationship(back_populates="offers")


class OrderAssignment(Base):
    """Authoritative order-to-rider assignment table making double-assignment impossible."""

    __tablename__ = "order_assignments"
    __table_args__ = (
        # Guarantees physically at most one ACTIVE assignment per order.
        Index(
            "uq_active_assignment_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    order_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    rider_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("riders.id", ondelete="CASCADE"),
        nullable=False,
    )
    offer_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("dispatch_offers.id"),
        unique=True,
        nullable=False,
    )
    status: Mapped[AssignmentStatus] = mapped_column(
        assignment_status_enum,
        nullable=False,
        default=AssignmentStatus.ACTIVE,
        server_default=AssignmentStatus.ACTIVE.value,
    )
    is_batched: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    order: Mapped["Order"] = relationship(back_populates="assignments")
    rider: Mapped["Rider"] = relationship(back_populates="assignments")
