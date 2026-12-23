"""Order preview, placement, history, tracking and cancellation routes.

The ONLY way to create an order is POST /api/orders/place with a confirmation_id obtained from POST /api/orders/preview.
There is no generic order-creation route. Handlers are thin: all rules live in services/checkout_service.py.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.checkout import PlaceOrderRequest, PlaceOrderResponse, PreviewRequest, PreviewResponse
from app.schemas.order import CancelOrderResponse, OrderListResponse, OrderView
from app.services import checkout_service, order_service

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("/preview", response_model=PreviewResponse)
def preview_order(_: PreviewRequest | None = None, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> PreviewResponse:
    return checkout_service.preview_order(db, user.id)


@router.post("/place", response_model=PlaceOrderResponse)
def place_order(body: PlaceOrderRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> PlaceOrderResponse:
    return checkout_service.place_order(db, user.id, body.confirmation_id)


@router.get("", response_model=OrderListResponse)
def list_orders(
    limit: int | None = Query(None), offset: int | None = Query(None),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
) -> OrderListResponse:
    return order_service.list_orders(db, user.id, limit, offset)


@router.get("/{order_id}", response_model=OrderView)
def track_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> OrderView:
    return order_service.track_order(db, user.id, order_id)


@router.post("/{order_id}/cancel", response_model=CancelOrderResponse)
def cancel_order(order_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CancelOrderResponse:
    return order_service.cancel_order(db, user.id, order_id)