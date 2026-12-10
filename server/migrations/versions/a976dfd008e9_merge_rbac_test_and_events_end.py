"""merge the RBAC test line with the events end-time index (#1223).

A no-op that joins the two heads, so a database on either line upgrades.
Test branch only: when both land on main, the second to merge needs its own.

Revision ID: a976dfd008e9
Revises: f1a3c5e7b9d0, 07492bcfa890
Create Date: 2026-12-10
"""

revision = "a976dfd008e9"
down_revision = ("f1a3c5e7b9d0", "07492bcfa890")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
