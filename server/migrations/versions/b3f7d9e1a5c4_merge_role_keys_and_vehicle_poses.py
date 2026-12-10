# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""merge heads: role keys and vehicle poses

The role keys (RBAC) and the vehicle poses migrations landed on main in
parallel on 2026-12-09, each revising the same tip. This revision joins
them so the graph has one head again.

Revision ID: b3f7d9e1a5c4
Revises: c9d2e4f6a8b1, d1e3f5a7b9c2
Create Date: 2026-12-10
"""

revision = "b3f7d9e1a5c4"
down_revision = ("c9d2e4f6a8b1", "d1e3f5a7b9c2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
