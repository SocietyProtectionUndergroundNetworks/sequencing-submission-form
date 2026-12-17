"""add sequencing_upload_regions table and backfill

Revision ID: be5866864f5c
Revises: 41ef59243b6f
Create Date: 2026-12-15 09:33:45.333245

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "be5866864f5c"
down_revision: Union[str, None] = "41ef59243b6f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "sequencing_upload_regions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sequencingUploadId", sa.Integer(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("region", sa.String(length=255), nullable=True),
        sa.Column("forward_primer", sa.String(length=255), nullable=True),
        sa.Column("reverse_primer", sa.String(length=255), nullable=True),
        sa.ForeignKeyConstraint(
            ["sequencingUploadId"],
            ["sequencing_uploads.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "uq_upload_position",
        "sequencing_upload_regions",
        ["sequencingUploadId", "position"],
        unique=True,
    )

    # Backfill from the existing region_1_*/region_2_* columns. Mirrors the
    # blank/"0" sentinel handling in SequencingUpload.create(): a blank
    # forward primer means no region was declared for that slot.
    op.execute(
        """
        INSERT INTO sequencing_upload_regions
            (sequencingUploadId, position, region, forward_primer, reverse_primer)
        SELECT id, 1, region_1, region_1_forward_primer, region_1_reverse_primer
        FROM sequencing_uploads
        WHERE region_1_forward_primer IS NOT NULL
          AND region_1_forward_primer != ''
          AND region_1_forward_primer != '0'
        """
    )
    op.execute(
        """
        INSERT INTO sequencing_upload_regions
            (sequencingUploadId, position, region, forward_primer, reverse_primer)
        SELECT id, 2, region_2, region_2_forward_primer, region_2_reverse_primer
        FROM sequencing_uploads
        WHERE region_2_forward_primer IS NOT NULL
          AND region_2_forward_primer != ''
          AND region_2_forward_primer != '0'
        """
    )


def downgrade() -> None:
    op.drop_index("uq_upload_position", table_name="sequencing_upload_regions")
    op.drop_table("sequencing_upload_regions")
