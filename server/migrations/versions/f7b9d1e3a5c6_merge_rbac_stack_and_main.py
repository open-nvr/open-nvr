# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""merge heads: the RBAC stack and main

The RBAC stack's migrations (revoked sessions, camera owner grants, ...,
the All cameras group) start from c9d2e4f6a8b1 (role keys). main moved on
from that revision while the stack was open (b3f7d9e1a5c4, c4e8a2f6d0b3,
07492bcfa890). This revision joins the two lines so the graph has one
head again. No schema change.

Revision ID: f7b9d1e3a5c6
Revises: a7c9e1b3d5f8, 07492bcfa890
Create Date: 2026-12-10
"""

revision = "f7b9d1e3a5c6"
down_revision = ("a7c9e1b3d5f8", "07492bcfa890")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
