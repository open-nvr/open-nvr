# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""guard_screenings: the rule that judged it, and a person's review

``rule`` is JSON, the app's verdict rule at the time of the screening
(surfaces, how front is told from back, widths, dwell): the rule is a
setting and changes, so an old screening must say which one judged it.

``review`` is JSON, what a person saw on the recording, part by part,
with the moment they saw each; ``reviewed_at`` is when, indexed so the
list can show what is still waiting for a look. Reviews are the field's
answer to "was the system right", and what the rule is tuned against.

All nullable: screenings from before this, and from apps that do not
send a rule, simply have none.

Revision ID: b7d1f3a9c2e4
Revises: a4c8e2f6b0d3
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "b7d1f3a9c2e4"
down_revision: str | None = "a4c8e2f6b0d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("guard_screenings") as batch:
        batch.add_column(sa.Column("rule", sa.Text(), nullable=True))
        batch.add_column(sa.Column("review", sa.Text(), nullable=True))
        batch.add_column(sa.Column("reviewed_at", sa.DateTime(timezone=True),
                                   nullable=True))
        batch.create_index("ix_guard_screenings_reviewed_at", ["reviewed_at"])


def downgrade() -> None:
    with op.batch_alter_table("guard_screenings") as batch:
        batch.drop_index("ix_guard_screenings_reviewed_at")
        batch.drop_column("reviewed_at")
        batch.drop_column("review")
        batch.drop_column("rule")
