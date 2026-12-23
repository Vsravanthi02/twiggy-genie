"""User creation, authentication and profile updates. No HTTP or FastAPI types in here.

Transactions: every public function that writes either commits fully or rolls back and re-raises.
Duplicate emails are decided by the database unique index, so concurrent registrations can't both win.
Restaurant data is untrusted text; only the `city` column of `restaurants` is read here (to learn which
cities exist).
"""
import secrets

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.password import burn_password_check, hash_password, verify_password
from app.models import Cart, Restaurant, User
from app.schemas.auth import RegisterRequest
from app.schemas.eval import EvalTokenRequest
from app.schemas.user import ProfileUpdateRequest
from app.services.profile_validation import EVAL_EMAIL_DOMAIN


class ProfileValidationError(Exception):
    """A value passed schema validation but is not acceptable (e.g. unknown city, bad merged state)."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


class DuplicateEmailError(Exception):
    """An account with this email already exists."""


# ---- cities -------------------------------------------------------------------------------------
def get_supported_cities(db: Session) -> dict[str, str]:
    """Map lowercase -> canonical city name, from the restaurants table (no dataset files needed at runtime)."""
    return {city.lower(): city for city in db.scalars(select(Restaurant.city).distinct())}


def resolve_city(db: Session, raw_city: str) -> str:
    cities = get_supported_cities(db)
    canonical = cities.get(" ".join(raw_city.split()).lower())
    if canonical is None:
        raise ProfileValidationError("city", f"Unsupported city. Supported cities: {', '.join(sorted(cities.values()))}.")
    return canonical


# ---- creation -----------------------------------------------------------------------------------
def _save_new_user(db: Session, user: User) -> User:
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.scalar(select(User.id).where(User.email == user.email)) is not None:
            raise DuplicateEmailError from None
        raise
    except Exception:
        db.rollback()
        raise
    return user


def create_regular_user(db: Session, data: RegisterRequest) -> User:
    city = resolve_city(db, data.city)
    if db.scalar(select(User.id).where(User.email == data.email)) is not None:
        raise DuplicateEmailError
    user = User(
        email=data.email,
        password_hash=hash_password(data.password),  # Argon2id; the plaintext is never stored
        is_eval=False,
        delivery_address=data.delivery_address,
        city=city,
        lat=data.lat,
        lng=data.lng,
        diet=data.diet,
        allergens=data.allergens,
        default_budget=data.default_budget,
    )
    return _save_new_user(db, user)


def create_eval_user(db: Session, data: EvalTokenRequest) -> User:
    """A brand-new passwordless user for every call. No address or coordinates are ever invented."""
    city = resolve_city(db, data.city)
    user = User(
        email=f"eval-{secrets.token_hex(16)}@{EVAL_EMAIL_DOMAIN}",  # 128 random bits, lowercase
        password_hash=None,
        is_eval=True,
        delivery_address=None,
        city=city,
        lat=None,
        lng=None,
        diet=data.diet,
        allergens=data.allergens,
        default_budget=data.budget,
    )
    return _save_new_user(db, user)


# ---- login --------------------------------------------------------------------------------------
def authenticate_user(db: Session, email: str, password: str) -> User | None:
    """Return the user only for a correct password on a regular account; otherwise None (no hints why)."""
    user = db.scalar(select(User).where(User.email == email))
    if user is None or user.is_eval or not user.password_hash:
        burn_password_check(password)  # similar work for unknown emails and eval accounts
        return None
    return user if verify_password(password, user.password_hash) else None


# ---- profile update -----------------------------------------------------------------------------
def update_profile(db: Session, user: User, data: ProfileUpdateRequest) -> User:
    """Apply a partial update to `user` (the authenticated user, never a caller-chosen one).

    Lock order matches commerce and the future checkout: the user row first, then the cart row. Locking the user
    first also serialises against a concurrent first-time cart creation for the same user.
    If anything actually changes and a cart exists, the cart version is bumped in the SAME transaction,
    so any earlier order preview/confirmation for that cart becomes stale. No-op updates change nothing.
    Order placement must still independently revalidate the profile at checkout time.
    """
    try:
        db.refresh(user, with_for_update=True)  # lock order everywhere: user row first, then cart row
        cart = db.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update())
        changes = _compute_changes(db, user, data)
        for field, value in changes.items():
            setattr(user, field, value)
        if changes and cart is not None:
            cart.version = Cart.version + 1  # atomic SQL increment; onupdate also refreshes updated_at
        db.commit()  # also releases the locks when there was nothing to change
    except Exception:
        db.rollback()
        raise
    return user


def _compute_changes(db: Session, user: User, data: ProfileUpdateRequest) -> dict:
    provided = data.model_fields_set
    for required in ("diet", "allergens", "city"):
        if required in provided and getattr(data, required) is None:
            raise ProfileValidationError(required, f"{required} cannot be cleared.")
    if "delivery_address" in provided and data.delivery_address is None and not user.is_eval:
        raise ProfileValidationError("delivery_address", "A delivery address is required for this account.")

    new: dict = {}
    for field in ("diet", "allergens", "default_budget", "delivery_address"):
        if field in provided:
            new[field] = getattr(data, field)
    if "city" in provided:
        new["city"] = resolve_city(db, data.city)

    # Coordinates describe the old location. If the city or address really changes, drop them unless replaced.
    location_changed = any(f in new and new[f] != getattr(user, f) for f in ("city", "delivery_address"))
    base_lat, base_lng = (None, None) if location_changed else (user.lat, user.lng)
    lat = data.lat if "lat" in provided else base_lat
    lng = data.lng if "lng" in provided else base_lng
    if (lat is None) != (lng is None):  # validate the merged result, not just the submitted fields
        raise ProfileValidationError("lat", "Latitude and longitude must be set together.")
    new["lat"], new["lng"] = lat, lng

    return {field: value for field, value in new.items() if getattr(user, field) != value}
