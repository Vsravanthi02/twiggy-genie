"""schema reconciliation: user profiles, cart versioning, order lifecycle/snapshots, order confirmations

Revision ID: 0002
Revises: 0001

Written by hand (reviewed against the Phase 1.1A audit). Restaurants and dishes are not touched.

Batch mode: SQLite cannot ALTER constraints in place, so alembic recreates the table there; on
PostgreSQL batch operations are emitted as ordinary ALTER statements.

Mandatory new NOT NULL columns (users.diet, orders.eta_minutes, orders.delivery_city) get NO artificial
default. The upgrade therefore refuses to run if users or orders already contain rows (they were empty
when this was written) instead of inventing values.

Downgrade notes: re-imposing NOT NULL on users.password_hash fails if passwordless eval users exist;
order statuses are mapped back to the old lowercase set (ACCEPTED becomes 'placed').
"""
import sqlalchemy as sa
from alembic import context, op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

NEW_STATUSES = "'PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'"
OLD_STATUSES = "'placed', 'preparing', 'out_for_delivery', 'delivered', 'cancelled'"


def _require_empty(*tables: str) -> None:
    if context.is_offline_mode():  # --sql generation cannot query the database
        return
    bind = op.get_bind()
    for table in tables:
        if bind.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar():
            raise RuntimeError(
                f"Refusing to migrate: table '{table}' has rows, but 0002 adds mandatory columns "
                "without defaults. Backfill deliberately in a separate migration."
            )


def upgrade() -> None:
    _require_empty("users", "orders")

    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("is_eval", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("delivery_address", sa.Text(), nullable=True))
        batch.add_column(sa.Column("city", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("lat", sa.Float(), nullable=True))
        batch.add_column(sa.Column("lng", sa.Float(), nullable=True))
        batch.add_column(sa.Column("diet", sa.String(length=16), nullable=False))
        batch.add_column(sa.Column("allergens", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))
        batch.add_column(sa.Column("default_budget", sa.Numeric(precision=10, scale=2), nullable=True))
        batch.add_column(
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"))
        )
        batch.alter_column("password_hash", existing_type=sa.String(length=255), nullable=True)
        batch.create_check_constraint("ck_users_email_lowercase", "email = lower(email)")
        batch.create_check_constraint("ck_users_diet", "diet IN ('veg', 'jain', 'eggetarian', 'nonveg')")
        batch.create_check_constraint("ck_users_password_required", "is_eval OR password_hash IS NOT NULL")
        batch.create_check_constraint("ck_users_lat_lng_pair", "(lat IS NULL) = (lng IS NULL)")
        batch.create_check_constraint("ck_users_lat_range", "lat IS NULL OR lat BETWEEN -90 AND 90")
        batch.create_check_constraint("ck_users_lng_range", "lng IS NULL OR lng BETWEEN -180 AND 180")
        batch.create_check_constraint("ck_users_default_budget", "default_budget IS NULL OR default_budget > 0")

    with op.batch_alter_table("carts") as batch:
        batch.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
        batch.add_column(
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"))
        )
        batch.create_check_constraint("ck_carts_version", "version >= 1")
        batch.create_unique_constraint("uq_carts_id_user_id", ["id", "user_id"])

    with op.batch_alter_table("orders") as batch:
        batch.drop_constraint("ck_orders_status", type_="check")
        batch.add_column(sa.Column("eta_minutes", sa.Integer(), nullable=False))
        batch.add_column(sa.Column("delivery_city", sa.String(length=64), nullable=False))
        batch.alter_column("delivery_address", existing_type=sa.Text(), nullable=True)
        batch.alter_column("status", existing_type=sa.String(length=32), server_default="PLACED")
        batch.create_check_constraint("ck_orders_status", f"status IN ({NEW_STATUSES})")
        batch.create_check_constraint("ck_orders_total", "total >= 0")
        batch.create_check_constraint("ck_orders_eta_minutes", "eta_minutes >= 0")

    with op.batch_alter_table("order_items") as batch:
        batch.create_check_constraint("ck_order_items_unit_price", "unit_price >= 0")
        batch.create_unique_constraint("uq_order_items_order_dish", ["order_id", "dish_id"])

    op.create_table(
        "order_confirmations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("cart_id", sa.Integer(), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.String(length=16), nullable=False),
        sa.Column("preview_total", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("requires_high_value_confirmation", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("order_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"]),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.ForeignKeyConstraint(["cart_id", "user_id"], ["carts.id", "carts.user_id"], name="fk_order_confirmations_cart_owner"),
        sa.UniqueConstraint("order_id", name="uq_order_confirmations_order_id"),
        sa.CheckConstraint("cart_version >= 1", name="ck_order_confirmations_cart_version"),
        sa.CheckConstraint("preview_total >= 0", name="ck_order_confirmations_preview_total"),
        sa.CheckConstraint("expires_at > created_at", name="ck_order_confirmations_expiry"),
        sa.CheckConstraint("(consumed_at IS NULL) = (order_id IS NULL)", name="ck_order_confirmations_consumed"),
    )
    op.create_index("ix_order_confirmations_cart_id", "order_confirmations", ["cart_id"])
    op.create_index("ix_order_confirmations_expires_at", "order_confirmations", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_order_confirmations_expires_at", table_name="order_confirmations")
    op.drop_index("ix_order_confirmations_cart_id", table_name="order_confirmations")
    op.drop_table("order_confirmations")

    with op.batch_alter_table("order_items") as batch:
        batch.drop_constraint("uq_order_items_order_dish", type_="unique")
        batch.drop_constraint("ck_order_items_unit_price", type_="check")

    with op.batch_alter_table("orders") as batch:
        batch.drop_constraint("ck_orders_eta_minutes", type_="check")
        batch.drop_constraint("ck_orders_total", type_="check")
        batch.drop_constraint("ck_orders_status", type_="check")
    op.execute("UPDATE orders SET status = CASE WHEN status = 'ACCEPTED' THEN 'placed' ELSE lower(status) END")
    with op.batch_alter_table("orders") as batch:
        batch.alter_column("status", existing_type=sa.String(length=32), server_default=None)
        batch.alter_column("delivery_address", existing_type=sa.Text(), nullable=False)
        batch.drop_column("delivery_city")
        batch.drop_column("eta_minutes")
        batch.create_check_constraint("ck_orders_status", f"status IN ({OLD_STATUSES})")

    with op.batch_alter_table("carts") as batch:
        batch.drop_constraint("uq_carts_id_user_id", type_="unique")
        batch.drop_constraint("ck_carts_version", type_="check")
        batch.drop_column("created_at")
        batch.drop_column("version")

    with op.batch_alter_table("users") as batch:
        for name in (
            "ck_users_default_budget", "ck_users_lng_range", "ck_users_lat_range", "ck_users_lat_lng_pair",
            "ck_users_password_required", "ck_users_diet", "ck_users_email_lowercase",
        ):
            batch.drop_constraint(name, type_="check")
        batch.alter_column("password_hash", existing_type=sa.String(length=255), nullable=False)
        for col in ("updated_at", "default_budget", "allergens", "diet", "lng", "lat", "city", "delivery_address", "is_eval"):
            batch.drop_column(col)
