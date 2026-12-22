"""User account and profile table (profile fields live here; no separate profiles table).

Required by the DATABASE: email (lowercase, unique), diet, allergens, is_eval, timestamps, and a
password_hash unless the user is an evaluation user.
Required by SERVICE LOGIC (future): registration must supply a real password, city and delivery
address; the evaluation-token endpoint must validate diet/allergens/city/budget and normalise
allergen aliases (e.g. "peanuts" -> "peanut"). Password login must reject passwordless eval users.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Float, Numeric, String, Text, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

DIETS = ("veg", "jain", "eggetarian", "nonveg")
_DIET_SQL = ", ".join(f"'{d}'" for d in DIETS)


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="ck_users_email_lowercase"),
        CheckConstraint(f"diet IN ({_DIET_SQL})", name="ck_users_diet"),
        CheckConstraint("is_eval OR password_hash IS NOT NULL", name="ck_users_password_required"),
        CheckConstraint("(lat IS NULL) = (lng IS NULL)", name="ck_users_lat_lng_pair"),
        CheckConstraint("lat IS NULL OR lat BETWEEN -90 AND 90", name="ck_users_lat_range"),
        CheckConstraint("lng IS NULL OR lng BETWEEN -180 AND 180", name="ck_users_lng_range"),
        CheckConstraint("default_budget IS NULL OR default_budget > 0", name="ck_users_default_budget"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    # NULL only for evaluation users (is_eval). Password login must refuse a user with no hash.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, server_default=false())

    # Profile. Address and coordinates are optional: city-only users get no invented location.
    delivery_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    city: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    diet: Mapped[str] = mapped_column(String(16))  # required, no default: never guess a diet
    # Canonical dataset vocabulary (peanut, tree_nut, dairy, egg, gluten, soy, shellfish).
    allergens: Mapped[list[str]] = mapped_column(
        JSON(none_as_null=True), default=list, server_default=text("'[]'")
    )
    default_budget: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # rupees

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
