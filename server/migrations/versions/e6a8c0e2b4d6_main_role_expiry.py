# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""an end date on a user's main role (#1334)

Extra roles could end on a date (RBAC P6-4) but the main role could not,
so a temporary account had to be a placeholder main role plus an expiring
extra one. ``users.role_expires_at`` gives the main role an end date too:
when it passes, another of the user's roles takes its place, and a user
with no other role is deactivated (services.access_expiry).

Empty for every account: nothing ends at the upgrade.

Revision ID: e6a8c0e2b4d6
Revises: d4f6a8c0e2b4
Create Date: 2026-12-18
"""

import sqlalchemy as sa
from alembic import op

revision = "e6a8c0e2b4d6"
down_revision = "d4f6a8c0e2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("role_expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "role_expires_at")
