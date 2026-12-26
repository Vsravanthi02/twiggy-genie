"""Cart request and response schemas."""
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.schemas.restaurant import Eta


class AddItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(min_length=1, max_length=16)
    quantity: StrictInt
    # Optional (Phase 10.5.3): an Add button inside a Genie chat sends its conversation so that chat's stated allergies apply as well.
    conversation_id: str | None = Field(default=None, min_length=1, max_length=64)


class UpdateQuantityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: StrictInt  # absolute quantity; to remove an item use DELETE


class ReplaceItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old_dish_id: str = Field(min_length=1, max_length=16)
    new_dish_id: str = Field(min_length=1, max_length=16)
    quantity: StrictInt | None = None  # defaults to the old line's quantity


class CartIssue(BaseModel):
    code: str
    message: str
    dish_id: str | None = None
    conflicting_allergens: list[str] = []
    blocking: bool = True  # False for warnings such as OVER_BUDGET


class CartLine(BaseModel):
    dish_id: str
    name: str
    veg_type: str
    unit_price: Decimal  # current menu price (carts are priced live; orders keep snapshots)
    quantity: int
    line_total: Decimal
    compatible: bool
    issue: CartIssue | None = None


class CartRestaurant(BaseModel):
    restaurant_id: str
    name: str
    city: str
    is_open: bool


class BudgetInfo(BaseModel):
    default_budget: Decimal | None
    remaining: Decimal | None
    over_budget: bool | None  # a preference only: being over budget does not authorise or block anything


class CartView(BaseModel):
    cart_id: int | None  # None until the first mutation creates the cart
    version: int | None
    restaurant: CartRestaurant | None
    items: list[CartLine]
    item_count: int  # total quantity
    total: Decimal  # sum of line totals; no fees, tax or discounts exist in this system
    budget: BudgetInfo
    high_value: bool  # total strictly above the high-value threshold (Rs 2,000); approval flow is Phase 4
    high_value_threshold: Decimal
    eta: Eta | None  # max preparation time of the items + estimated travel
    issues: list[CartIssue]
    ready_for_checkout: bool  # non-empty and no blocking issue (budget is not blocking)