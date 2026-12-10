# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""index events by when a visit ends — time-window queries stop scanning

A visit overlaps a window [from, to) when it starts before ``to`` and ends
at or after ``from``; its end is ``coalesce(ended_at, started_at)``
(services.timeline_service.ENDS_AT). The query used to spell the second
half as a two-armed OR over ended_at and started_at, which no index could
serve, and every index on this table leads with ``started_at`` — which
has no lower bound in an overlap query. So every window query read the
whole table: "person in the last 10 minutes" scanned 758k visits on a
live site to return none (#1223).

On 758k synthetic visits shaped like that site's, one btree on the
expression (16 MB):

    last 10 minutes   person / one camera / everything   ~40 ms seq scan -> ~1 ms
    last 24 hours     person                              72 ms seq scan -> 21 ms

A ``(label, …)`` variant was measured too and added nothing: a common
class rides this index, a rare one is already served by ix_events_label.

IF NOT EXISTS: the model declares the same index, so create_all has
already made it on a database it bootstrapped.

Revision ID: 07492bcfa890
Revises: d1e3f5a7b9c2
Create Date: 2026-12-10
"""
from __future__ import annotations

from alembic import op

revision: str = "07492bcfa890"
down_revision: str | None = "d1e3f5a7b9c2"
branch_labels = None
depends_on = None

#: MUST match timeline_service.ENDS_AT and the model's ix_events_end, or
#: the planner ignores the index.
ENDS_AT = "coalesce(ended_at, started_at)"


def upgrade() -> None:
    op.execute(f"CREATE INDEX IF NOT EXISTS ix_events_end ON events (({ENDS_AT}))")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_events_end")
