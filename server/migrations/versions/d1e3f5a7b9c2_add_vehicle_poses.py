# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""add vehicle_poses

Where a vehicle carrying a camera was (``vehicle.pose.v1``: a drone or
ROV over MAVLink, a robot over ROS 2): the camera's track, and where each
of its detections was seen.

Revision ID: d1e3f5a7b9c2
Revises: e2a4c6b8d0f1
Create Date: 2026-12-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "d1e3f5a7b9c2"
down_revision: str | None = "e2a4c6b8d0f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vehicle_poses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("vehicle", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lat", sa.Float(), nullable=True),
        sa.Column("lon", sa.Float(), nullable=True),
        sa.Column("alt_m", sa.Float(), nullable=True),
        sa.Column("rel_alt_m", sa.Float(), nullable=True),
        sa.Column("depth_m", sa.Float(), nullable=True),
        sa.Column("heading_deg", sa.Float(), nullable=True),
        sa.Column("ground_speed_mps", sa.Float(), nullable=True),
        sa.Column("fix", sa.String(length=8), nullable=False, server_default="none"),
        sa.Column("armed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("mode", sa.String(length=32), nullable=True),
        sa.Column("battery_pct", sa.Integer(), nullable=True),
    )
    op.create_index("ix_vehicle_poses_id", "vehicle_poses", ["id"])
    op.create_index("ix_vehicle_poses_cam_ts", "vehicle_poses", ["camera_id", "ts"])


def downgrade() -> None:
    op.drop_index("ix_vehicle_poses_cam_ts", table_name="vehicle_poses")
    op.drop_index("ix_vehicle_poses_id", table_name="vehicle_poses")
    op.drop_table("vehicle_poses")
