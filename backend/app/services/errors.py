"""Structured commerce errors shared by the REST API, the future MCP tools and the future agent.

Services raise CommerceError(code, message, details). They never raise HTTP exceptions, so callers that are
not HTTP (MCP, agent) can use the same errors without parsing anything. The REST layer maps `code` to a status.
`message` and `details` are always safe to show a client: no SQL, no secrets, no other users' data.
"""


class ErrorCode:
    RESTAURANT_NOT_FOUND = "RESTAURANT_NOT_FOUND"
    RESTAURANT_CLOSED = "RESTAURANT_CLOSED"
    DISH_NOT_FOUND = "DISH_NOT_FOUND"
    DISH_NOT_IN_RESTAURANT = "DISH_NOT_IN_RESTAURANT"
    DIET_VIOLATION = "DIET_VIOLATION"
    ALLERGEN_VIOLATION = "ALLERGEN_VIOLATION"
    RESTAURANT_MISMATCH = "RESTAURANT_MISMATCH"
    CITY_MISMATCH = "CITY_MISMATCH"
    INVALID_QUANTITY = "INVALID_QUANTITY"
    CART_ITEM_NOT_FOUND = "CART_ITEM_NOT_FOUND"
    CART_EMPTY = "CART_EMPTY"
    ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
    ORDER_NOT_CANCELLABLE = "ORDER_NOT_CANCELLABLE"
    # Extras that the spec's list did not name but the services need:
    INVALID_FILTER = "INVALID_FILTER"
    CART_TOTAL_TOO_LARGE = "CART_TOTAL_TOO_LARGE"
    CITY_NOT_SUPPORTED = "CITY_NOT_SUPPORTED"
    # Checkout (Phase 4)
    INVALID_CONFIRMATION = "INVALID_CONFIRMATION"  # not a well-formed confirmation id
    CONFIRMATION_NOT_FOUND = "CONFIRMATION_NOT_FOUND"  # unknown OR belonging to someone else (indistinguishable on purpose)
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    CONFIRMATION_ALREADY_USED = "CONFIRMATION_ALREADY_USED"
    CONFIRMATION_STALE = "CONFIRMATION_STALE"  # the cart, profile or menu item changed since the preview
    PRICE_CHANGED = "PRICE_CHANGED"
    HIGH_VALUE_CONFIRMATION_REQUIRED = "HIGH_VALUE_CONFIRMATION_REQUIRED"
    DELIVERY_LOCATION_INVALID = "DELIVERY_LOCATION_INVALID"
    CONVERSATION_NOT_FOUND = "CONVERSATION_NOT_FOUND"  # unknown OR another user's (indistinguishable on purpose)


HTTP_STATUS = {
    ErrorCode.RESTAURANT_NOT_FOUND: 404,
    ErrorCode.DISH_NOT_FOUND: 404,
    ErrorCode.CART_ITEM_NOT_FOUND: 404,
    ErrorCode.ORDER_NOT_FOUND: 404,
    ErrorCode.INVALID_QUANTITY: 422,
    ErrorCode.INVALID_FILTER: 422,
    ErrorCode.CART_TOTAL_TOO_LARGE: 422,
    ErrorCode.INVALID_CONFIRMATION: 422,
    ErrorCode.CONFIRMATION_NOT_FOUND: 404,
    ErrorCode.CONVERSATION_NOT_FOUND: 404,
    # Everything else is a conflict between the request and current state or the user's profile.
}


def http_status_for(code: str) -> int:
    return HTTP_STATUS.get(code, 409)


class CommerceError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}
