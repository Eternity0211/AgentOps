"""Store create-only, tenant-owned encrypted Artifact objects.

Revision ID: 20261203_0028
Revises: 20261203_0027
"""

import sqlalchemy as sa
from alembic import op

revision = "20261203_0028"
down_revision = "20261203_0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_objects",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("incident_id", sa.String(128), nullable=False),
        sa.Column("key_id", sa.String(128), nullable=False),
        sa.Column("nonce", sa.LargeBinary(), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["incident_id", "tenant_id"],
            ["incidents.id", "incidents.tenant_id"],
            name="fk_artifact_objects_incident_tenant",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("key_id", "nonce", name="uq_artifact_objects_key_nonce"),
        sa.CheckConstraint("octet_length(nonce) = 12", name="ck_artifact_objects_nonce"),
        sa.CheckConstraint(
            "octet_length(ciphertext) BETWEEN 16 AND 16777232", name="ck_artifact_objects_bytes"
        ),
        sa.CheckConstraint(
            "octet_length(metadata_json) BETWEEN 1 AND 4096", name="ck_artifact_objects_metadata"
        ),
    )


def downgrade() -> None:
    op.drop_table("artifact_objects")
