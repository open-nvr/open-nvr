"""merge the RBAC stack's migrations with main's (vehicle poses).

A no-op that joins the two heads, so a database on either line upgrades.

Revision ID: f1a3c5e7b9d0
Revises: e0f2a4b6c8d5, d1e3f5a7b9c2
Create Date: 2026-12-10
"""

revision = "f1a3c5e7b9d0"
down_revision = ("e0f2a4b6c8d5", "d1e3f5a7b9c2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
