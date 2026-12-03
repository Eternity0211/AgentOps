"""Persist immutable per-call reservations for production model dispatch.

Revision ID: 20261203_0026
Revises: 20261127_0025
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0026"
down_revision = "20261127_0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_call_budget_reservations",
        sa.Column(
            "call_id", sa.String(128), sa.ForeignKey("model_call_traces.id"), primary_key=True
        ),
        sa.Column("max_input_tokens", sa.BigInteger(), nullable=False),
        sa.Column("max_cost_nanounits", sa.BigInteger(), nullable=False),
        sa.Column("policy_fingerprint", sa.String(64), nullable=False),
        sa.CheckConstraint("max_input_tokens BETWEEN 1 AND 100000000", name="ck_reservation_input"),
        sa.CheckConstraint(
            "max_cost_nanounits BETWEEN 0 AND 1000000000000000000", name="ck_reservation_cost"
        ),
        sa.CheckConstraint(
            "policy_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_reservation_policy_hash"
        ),
    )


def downgrade() -> None:
    op.drop_table("model_call_budget_reservations")
