"""users, per-user watchlist/sightings, search log, saved searches

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-01

Existing watchlist/sighting rows (from the single-user Phase 2 app) are moved to an
admin user `admin@localhost` (no password login; reach it with the API_KEY header).
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADMIN_EMAIL = "admin@localhost"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("plan", sa.String(length=20), nullable=False),
        sa.Column("is_admin", sa.Boolean(), nullable=False),
        sa.Column("alert_webhook_url", sa.Text(), nullable=True),
        sa.Column("stripe_customer_id", sa.String(length=100), nullable=True),
        sa.Column("stripe_subscription_id", sa.String(length=100), nullable=True),
        sa.Column("subscription_status", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("users") as b:
        b.create_index("ix_users_email", ["email"], unique=True)
        b.create_index("ix_users_stripe_customer_id", ["stripe_customer_id"], unique=False)

    conn = op.get_bind()
    has_rows = conn.execute(sa.text("SELECT 1 FROM watched_vins LIMIT 1")).first() or conn.execute(
        sa.text("SELECT 1 FROM lot_sightings LIMIT 1")
    ).first()
    admin_id = None
    if has_rows:
        users = sa.table(
            "users",
            sa.column("email"), sa.column("password_hash"), sa.column("plan"),
            sa.column("is_admin"), sa.column("created_at"),
        )  # fmt: skip
        conn.execute(
            users.insert().values(
                email=ADMIN_EMAIL, password_hash="!", plan="pro", is_admin=True,
                created_at=datetime.now(UTC),
            )  # fmt: skip
        )
        admin_id = conn.execute(
            sa.text("SELECT id FROM users WHERE email = :e"), {"e": ADMIN_EMAIL}
        ).scalar_one()

    # watched_vins: unique per user instead of globally
    with op.batch_alter_table("watched_vins") as b:
        b.add_column(sa.Column("user_id", sa.Integer(), nullable=True))
    if admin_id is not None:
        conn.execute(sa.text("UPDATE watched_vins SET user_id = :u"), {"u": admin_id})
    with op.batch_alter_table("watched_vins") as b:
        b.alter_column("user_id", existing_type=sa.Integer(), nullable=False)
        b.drop_index("ix_watched_vins_vin")
        b.create_index("ix_watched_vins_vin", ["vin"], unique=False)
        b.create_index("ix_watched_vins_user_id", ["user_id"], unique=False)
        b.create_unique_constraint("uq_watch_user_vin", ["user_id", "vin"])
        b.create_foreign_key(
            "fk_watched_vins_user_id", "users", ["user_id"], ["id"], ondelete="CASCADE"
        )

    # lot_sightings: history belongs to each user
    with op.batch_alter_table("lot_sightings") as b:
        b.add_column(sa.Column("user_id", sa.Integer(), nullable=True))
    if admin_id is not None:
        conn.execute(sa.text("UPDATE lot_sightings SET user_id = :u"), {"u": admin_id})
    with op.batch_alter_table("lot_sightings") as b:
        b.alter_column("user_id", existing_type=sa.Integer(), nullable=False)
        b.drop_constraint("uq_sighting_source_lot", type_="unique")
        b.create_unique_constraint("uq_sighting_user_source_lot", ["user_id", "source", "lot_id"])
        b.create_index("ix_lot_sightings_user_id", ["user_id"], unique=False)
        b.create_foreign_key(
            "fk_lot_sightings_user_id", "users", ["user_id"], ["id"], ondelete="CASCADE"
        )

    op.create_table(
        "search_log",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("vin", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("search_log") as b:
        b.create_index("ix_search_log_user_id", ["user_id"], unique=False)
        b.create_index("ix_search_log_created_at", ["created_at"], unique=False)

    op.create_table(
        "saved_searches",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("make", sa.String(length=60), nullable=False),
        sa.Column("model", sa.String(length=60), nullable=True),
        sa.Column("year_min", sa.Integer(), nullable=True),
        sa.Column("year_max", sa.Integer(), nullable=True),
        sa.Column("max_bid", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("saved_searches") as b:
        b.create_index("ix_saved_searches_user_id", ["user_id"], unique=False)

    op.create_table(
        "saved_search_hits",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("saved_search_id", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False),
        sa.Column("lot_id", sa.String(length=100), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["saved_search_id"], ["saved_searches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("saved_search_id", "source", "lot_id", name="uq_hit_search_source_lot"),
    )
    with op.batch_alter_table("saved_search_hits") as b:
        b.create_index("ix_saved_search_hits_saved_search_id", ["saved_search_id"], unique=False)


def downgrade() -> None:
    op.drop_table("saved_search_hits")
    op.drop_table("saved_searches")
    op.drop_table("search_log")
    with op.batch_alter_table("lot_sightings") as b:
        b.drop_constraint("fk_lot_sightings_user_id", type_="foreignkey")
        b.drop_index("ix_lot_sightings_user_id")
        b.drop_constraint("uq_sighting_user_source_lot", type_="unique")
        b.create_unique_constraint("uq_sighting_source_lot", ["source", "lot_id"])
        b.drop_column("user_id")
    with op.batch_alter_table("watched_vins") as b:
        b.drop_constraint("fk_watched_vins_user_id", type_="foreignkey")
        b.drop_constraint("uq_watch_user_vin", type_="unique")
        b.drop_index("ix_watched_vins_user_id")
        b.drop_index("ix_watched_vins_vin")
        b.create_index("ix_watched_vins_vin", ["vin"], unique=True)
        b.drop_column("user_id")
    op.drop_table("users")
