"""Money rules. Decimal only; totals are the plain sum of (current price x quantity).

There are no delivery fees, platform fees, GST, discounts, coupons or surge pricing in this system. The user's
default budget is a preference: exceeding it is reported, never used to change a cart or to authorise anything.
"""
from decimal import Decimal

from app.config import get_high_value_threshold
from app.schemas.cart import BudgetInfo
from app.services.errors import CommerceError, ErrorCode

CENT = Decimal("0.01")
MAX_MONEY = Decimal("99999999.99")  # Numeric(10, 2)
HIGH_VALUE_THRESHOLD = Decimal("2000.00")  # the competition default; the live value comes from config.get_high_value_threshold()


def high_value_threshold() -> Decimal:
    return get_high_value_threshold()


def money(value: Decimal) -> Decimal:
    return Decimal(value).quantize(CENT)


def line_total(unit_price: Decimal, quantity: int) -> Decimal:
    total = money(Decimal(unit_price) * quantity)
    if total > MAX_MONEY:
        raise CommerceError(ErrorCode.CART_TOTAL_TOO_LARGE, "This quantity makes the total too large.")
    return total


def cart_total(line_totals) -> Decimal:
    total = money(sum(line_totals, Decimal("0")))
    if total > MAX_MONEY:
        raise CommerceError(ErrorCode.CART_TOTAL_TOO_LARGE, "The cart total is too large.")
    return total


def is_high_value(total: Decimal) -> bool:
    return Decimal(total) > high_value_threshold()


def budget_info(default_budget: Decimal | None, total: Decimal) -> BudgetInfo:
    if default_budget is None:
        return BudgetInfo(default_budget=None, remaining=None, over_budget=None)
    budget = money(default_budget)
    return BudgetInfo(default_budget=budget, remaining=money(budget - total), over_budget=total > budget)