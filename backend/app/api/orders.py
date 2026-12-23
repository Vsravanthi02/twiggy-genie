"""Order history, tracking and cancellation routes. There is deliberately NO route that creates an order:
secure placement (preview, confirmation, checks) is Phase 4."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.order import CancelOrderResponse, OrderListResponse, OrderView
from app.services import order_service

router = APIRouter(prefix="/api/orders", tags=["orders"])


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