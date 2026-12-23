"""Order history, tracking and cancellation schemas. All values come from stored snapshots."""
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class OrderItemView(BaseModel):
    dish_id: str
    name: str  # name at purchase time
    unit_price: Decimal  # price at purchase time
    quantity: int
    line_total: Decimal


class OrderRestaurant(BaseModel):
    restaurant_id: str
    name: str


class OrderView(BaseModel):
    order_id: int
    status: str
    restaurant: OrderRestaurant
    items: list[OrderItemView]
    total: Decimal
    delivery_city: str
    delivery_address: str | None
    eta_minutes: int  # estimate quoted at placement
    estimated_delivery_at: datetime  # created_at + eta_minutes (real-time estimate, unrelated to simulator speed)
    created_at: datetime
    updated_at: datetime
    cancellable: bool


class CancelOrderResponse(BaseModel):
    order: OrderView
    already_cancelled: bool  # True when the order was already CANCELLED (nothing was changed)


class OrderListResponse(BaseModel):
    orders: list[OrderView]
    total: int
    limit: int
    offset: int