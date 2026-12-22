"""Persistent order-preview confirmations (single-use, expiring, owned by one user).

A confirmation proves a valid preview exists; it does NOT prove a human said yes. Genie enforces
explicit approval in the agent phase; external MCP clients must obtain human approval themselves.

Future checkout transaction (not implemented yet):
  1. BEGIN. 2. Lock the user's cart (FOR UPDATE). 3. Lock the confirmation row (always cart first).
  4. Validate ownership, expiry, not consumed, and cart.version == confirmation.cart_version.
  5. Revalidate prices, quantities, availability, diet, allergens and checkout details against `snapshot`.
     Material changes (items, quantities, prices, restaurant, delivery details, total) reject the order;
     informational ETA estimates are NOT compared for exact equality.
  6. Create the order and order items. Verify order.user_id == confirmation.user_id.
  7. Atomic conditional update: UPDATE order_confirmations SET consumed_at=now(), order_id=:new_order
     WHERE id=:id AND user_id=:u AND consumed_at IS NULL AND expires_at > now(); require rowcount == 1.
  8. Clear the cart and bump its version. 9. COMMIT. Any failure rolls everything back.
The order is created before the link is written, so the order_id foreign key is never violated.
Concurrent duplicates lose: the cart lock serialises them, and the conditional update consumes once.

`snapshot` holds what the user was shown (restaurant, items, quantities, prices, delivery details).
Money inside it must be stored as decimal STRINGS (e.g. "343.00"), never floats.
Default TTL (future service, configurable): 10 minutes, see config.get_confirmation_ttl_minutes().
"""
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class OrderConfirmation(Base):
    __tablename__ = "order_confirmations"
    __table_args__ = (
        # (cart_id, user_id) must match a cart AND its owner, so a confirmation can't pair a user with another user's cart.
        ForeignKeyConstraint(
            ["cart_id", "user_id"], ["carts.id", "carts.user_id"], name="fk_order_confirmations_cart_owner"
        ),
        UniqueConstraint("order_id", name="uq_order_confirmations_order_id"),
        CheckConstraint("cart_version >= 1", name="ck_order_confirmations_cart_version"),
        CheckConstraint("preview_total >= 0", name="ck_order_confirmations_preview_total"),
        CheckConstraint("expires_at > created_at", name="ck_order_confirmations_expiry"),
        CheckConstraint("(consumed_at IS NULL) = (order_id IS NULL)", name="ck_order_confirmations_consumed"),
        Index("ix_order_confirmations_cart_id", "cart_id"),
        Index("ix_order_confirmations_expires_at", "expires_at"),
    )

    # Random UUIDv4 (122 bits, generated in Python with a CSPRNG): unguessable, so no token hashing needed.
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    cart_id: Mapped[int] = mapped_column(Integer)
    cart_version: Mapped[int] = mapped_column(Integer)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    preview_total: Mapped[Decimal] = mapped_column(Numeric(10, 2))  # rupees
    # none_as_null: Python None becomes SQL NULL (and is rejected) instead of the JSON value 'null'.
    snapshot: Mapped[dict] = mapped_column(JSON(none_as_null=True))
    requires_high_value_confirmation: Mapped[bool] = mapped_column(Boolean)  # set by the service (> Rs 2,000)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), nullable=True)
