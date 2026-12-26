"""Cart routes. The cart is always the authenticated user's; no user id is ever accepted from the client."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import User
from app.schemas.cart import AddItemRequest, CartView, ReplaceItemRequest, UpdateQuantityRequest
from app.services import cart_service

router = APIRouter(prefix="/api/cart", tags=["cart"])


@router.get("", response_model=CartView)
def view_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartView:
    return cart_service.get_cart(db, user.id)


@router.post("/items", response_model=CartView)
def add_item(body: AddItemRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartView:
    return cart_service.add_item(db, user.id, body.dish_id, body.quantity, conversation_id=body.conversation_id)


@router.patch("/items/{dish_id}", response_model=CartView)
def update_quantity(dish_id: str, body: UpdateQuantityRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartView:
    return cart_service.update_quantity(db, user.id, dish_id, body.quantity)


@router.delete("/items/{dish_id}", response_model=CartView)
def remove_item(dish_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartView:
    return cart_service.remove_item(db, user.id, dish_id)


@router.delete("", response_model=CartView)
def clear_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartView:
    return cart_service.clear_cart(db, user.id)


@router.post("/replace-item", response_model=CartView)
def replace_item(body: ReplaceItemRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> CartView:
    return cart_service.replace_item(db, user.id, body.old_dish_id, body.new_dish_id, body.quantity)