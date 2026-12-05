"""add oauth_client_credentials.client_options where a fork re-parent skipped it

The fork re-parented upstream's ``g4d5e6f7a8b9`` onto its own ``a9b8c7d6e5f4``,
which adds ``client_options``. A database created by an upstream release is
already past ``g4d5e6f7a8b9``, so Alembic counts ``a9b8c7d6e5f4`` as applied and
never runs it, and every query that loads an OAuth client then fails. This runs
it when the column is missing. On a database that walked the fork's chain it
changes nothing.

Downgrade changes nothing: the parent's schema includes the column.

Revision ID: b7c1e4a9d2f3
Revises: 9f110b37d4c9
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "b7c1e4a9d2f3"  # pragma: allowlist secret
down_revision: str | None = "9f110b37d4c9"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("oauth_client_credentials")}
    if "client_options" not in columns:
        # Run the revision's own upgrade() so this never drifts from its DDL.
        context.script.get_revision("a9b8c7d6e5f4").module.upgrade()  # pragma: allowlist secret


def downgrade() -> None:
    """No schema changes on downgrade (see the module docstring)."""
