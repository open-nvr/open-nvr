# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""merge heads: app approved scopes and the role keys / vehicle poses merge

a7c9e1f3b5d7 (app approved scopes, #1193) was written on d1e3f5a7b9c2
and merged after b3f7d9e1a5c4 had joined that revision with role keys.
This revision joins them so the graph has one head again.

Revision ID: c4e8a2f6d0b3
Revises: a7c9e1f3b5d7, b3f7d9e1a5c4
Create Date: 2026-12-10
"""

revision = "c4e8a2f6d0b3"
down_revision = ("a7c9e1f3b5d7", "b3f7d9e1a5c4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
