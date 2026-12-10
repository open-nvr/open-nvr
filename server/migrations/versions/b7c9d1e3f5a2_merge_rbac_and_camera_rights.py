"""Join the RBAC permission line and the camera-rights line.

The two were developed side by side (sessions and role keys on one, role
camera tiers and API-token suspension on the other); this revision makes
them one history again. It changes nothing in the database.

Revision ID: b7c9d1e3f5a2
Revises: d3f5a7c9e1b2, f5a7b9c1d3e4
Create Date: 2026-12-09
"""

revision = "b7c9d1e3f5a2"
down_revision = ("d3f5a7c9e1b2", "f5a7b9c1d3e4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
