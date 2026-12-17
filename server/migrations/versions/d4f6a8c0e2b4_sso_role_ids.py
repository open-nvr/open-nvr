# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""the roles single sign-on gave each account (#1334)

Single sign-on maps the identity provider's groups to a role at each
sign-in, but it only ever wrote the main role. A role it had given that
then moved to the extra roles, or one the user's groups no longer map to,
stayed: removing someone from a group at the provider took nothing away.

``users.sso_role_ids`` records the roles the last sign-in gave, so the
next one can take back those the provider no longer maps.

It starts empty for every account: nobody loses a role at the upgrade.
Each account's first sign-in afterwards records what the provider gives.

Revision ID: d4f6a8c0e2b4
Revises: c3e5a7b9d1f2
Create Date: 2026-12-18
"""

import sqlalchemy as sa
from alembic import op

revision = "d4f6a8c0e2b4"
down_revision = "c3e5a7b9d1f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("sso_role_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "sso_role_ids")
