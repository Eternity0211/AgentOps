"""Persist vetted production Diagnosis plans for checkpoint replay.

Revision ID: 20261203_0027
Revises: 20261203_0026
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0027"
down_revision = "20261203_0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "diagnosis_plan_effects",
        sa.Column(
            "call_id", sa.String(128), sa.ForeignKey("model_call_traces.id"), primary_key=True
        ),
        sa.Column("proposal_json", sa.Text(), nullable=False),
        sa.Column("compiled_fingerprint", sa.String(64), nullable=False),
        sa.CheckConstraint(
            "octet_length(proposal_json) BETWEEN 1 AND 131072", name="ck_plan_effect_payload_size"
        ),
        sa.CheckConstraint(
            "compiled_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_plan_effect_fingerprint"
        ),
    )


def downgrade() -> None:
    op.drop_table("diagnosis_plan_effects")
