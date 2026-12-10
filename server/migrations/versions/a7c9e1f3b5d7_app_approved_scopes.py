# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""add installed_apps.approved_scopes

What an app was approved to do on the apps bus beyond the base set: the
event scopes it may read and the event families it may publish. NULL on
every existing row: until the app next registers, its manifest's own asks
stand, exactly as before; that registration records them as approved, and
anything a later manifest adds waits for a superuser.

Revision ID: a7c9e1f3b5d7
Revises: d1e3f5a7b9c2
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "a7c9e1f3b5d7"
down_revision: str | None = "d1e3f5a7b9c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("installed_apps")}
    if "approved_scopes" not in cols:
        op.add_column("installed_apps", sa.Column("approved_scopes", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("installed_apps", "approved_scopes")
