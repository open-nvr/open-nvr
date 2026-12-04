# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""guard_screenings: when each surface was scanned

``step_times`` is JSON ``{surface label: seconds after the screening
started}``, so the review screen can put the footage on the moment a
surface was credited. Nullable: screenings recorded before this, and
apps that do not send it, keep NULL and the review simply offers no jump.

Revision ID: a4c8e2f6b0d3
Revises: e1a3c5e7f9b2
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "a4c8e2f6b0d3"
down_revision: str | None = "e1a3c5e7f9b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("guard_screenings") as batch:
        batch.add_column(sa.Column("step_times", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("guard_screenings") as batch:
        batch.drop_column("step_times")
