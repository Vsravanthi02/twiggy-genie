"""Order preview and placement schemas. Requests carry only a confirmation id: no totals, prices, user ids or flags."""
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.cart import BudgetInfo
from app.schemas.order import OrderView
from app.schemas.restaurant import Eta


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # nothing is accepted from the client: the cart on the server is the order


class PlaceOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A plain string (not UUID) so a malformed id yields the same structured INVALID_CONFIRMATION error for REST and MCP.
    confirmation_id: str = Field(min_length=1, max_length=64)


class PreviewItem(BaseModel):
    dish_id: str
    name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class PreviewRestaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str


class PreviewWarning(BaseModel):
    code: str
    message: str


class PreviewResponse(BaseModel):
    confirmation_id: uuid.UUID
    expires_at: datetime
    cart_id: int
    cart_version: int
    restaurant: PreviewRestaurant
    items: list[PreviewItem]
    item_count: int
    total: Decimal
    currency: str = "INR"
    eta: Eta  # informational estimate: it is not part of what must stay unchanged between preview and placement
    delivery_city: str
    delivery_address: str | None  # None for evaluation users: no street address is ever invented
    budget: BudgetInfo
    high_value_confirmation_required: bool
    high_value_threshold: Decimal
    status: str  # READY_TO_PLACE or HIGH_VALUE_APPROVAL_REQUIRED
    next_action: str
    warnings: list[PreviewWarning]


class PlaceOrderResponse(BaseModel):
    order: OrderView
    confirmation_id: uuid.UUID