# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""cameras: provider-owned cameras

A camera can be owned by a provider: an installed app or plugin that
creates and feeds it (for example over a relay), rather than an admin
adding an IP camera. Five nullable columns, so existing cameras are
untouched (all NULL) and the additive self-heal can add them to old
create_all databases:

* managed_by: the owning provider's id; NULL for a camera added by hand.
* external_ref: the provider's own reference for the camera.
* external_label: where the camera is, in the provider's words, for lists.
* control_via_provider: ONVIF/PTZ/settings requests go through the
  provider instead of straight to an address (NULL = no).
* publisher_substream: a publisher camera whose publisher also feeds
  ``<path>-sub`` (NULL = no).

Revision ID: e1a3c5e7f9b2
Revises: c7d9e1f3a5b6
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "e1a3c5e7f9b2"
down_revision: str | None = "c7d9e1f3a5b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("cameras") as batch:
        batch.add_column(sa.Column("managed_by", sa.String(64), nullable=True))
        batch.add_column(sa.Column("external_ref", sa.String(128), nullable=True))
        batch.add_column(sa.Column("external_label", sa.String(200), nullable=True))
        batch.add_column(sa.Column("control_via_provider", sa.Boolean(), nullable=True))
        batch.add_column(sa.Column("publisher_substream", sa.Boolean(), nullable=True))
        batch.create_index("ix_cameras_managed_by_external_ref", ["managed_by", "external_ref"])


def downgrade() -> None:
    with op.batch_alter_table("cameras") as batch:
        batch.drop_index("ix_cameras_managed_by_external_ref")
        batch.drop_column("publisher_substream")
        batch.drop_column("control_via_provider")
        batch.drop_column("external_label")
        batch.drop_column("external_ref")
        batch.drop_column("managed_by")
