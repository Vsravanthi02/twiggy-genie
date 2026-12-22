"""Order tables. Orders and order items are historical snapshots: item name, unit price, quantity and
the delivery city/address are copied at purchase time, so later menu or profile changes never alter them.

Lifecycle: PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED, or CANCELLED.
The database only restricts the set of values; transitions are enforced by future services.
Cancellation from PLACED or ACCEPTED only is a PROVISIONAL engineering assumption, not a verified
competition requirement.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

ORDER_STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED")
CANCELLABLE_STATUSES = ("PLACED", "ACCEPTED")  # provisional assumption
_STATUS_SQL = ", ".join(f"'{s}'" for s in ORDER_STATUSES)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUS_SQL})", name="ck_orders_status"),
        CheckConstraint("total >= 0", name="ck_orders_total"),
        CheckConstraint("eta_minutes >= 0", name="ck_orders_eta_minutes"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    status: Mapped[str] = mapped_column(String(32), default="PLACED", server_default="PLACED")
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2))  # rupees
    eta_minutes: Mapped[int] = mapped_column(Integer)  # ETA quoted at placement (may be an estimate)
    delivery_city: Mapped[str] = mapped_column(String(64))  # snapshot
    # Snapshot; NULL for city-only evaluation users (no street address is ever invented).
    delivery_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", cascade="all, delete-orphan")


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_order_items_quantity"),
        CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price"),
        UniqueConstraint("order_id", "dish_id", name="uq_order_items_order_dish"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"))  # original dish reference
    name: Mapped[str] = mapped_column(String(255))  # snapshot
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))  # snapshot, rupees
    quantity: Mapped[int] = mapped_column(Integer)

    order: Mapped[Order] = relationship(back_populates="items")
