"""Repair of ``client_options`` on databases created by an upstream release.

The fork re-parented upstream's ``g4d5e6f7a8b9`` onto its own ``a9b8c7d6e5f4``
(which adds ``oauth_client_credentials.client_options``). A database created by
an upstream release is already past ``g4d5e6f7a8b9``, so Alembic counts
``a9b8c7d6e5f4`` as applied and never runs it. These tests rebuild that state on
SQLite: the column dropped and the stamp at upstream's head.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from jentic_one.migrations.run import STATE_CURRENT, downgrade, status, upgrade

_DB = "control"
_UPSTREAM_HEAD = "e9f0a1b2c3d4"  # pragma: allowlist secret


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _has_client_options(db_path: Path) -> bool:
    with sqlite3.connect(db_path) as conn:
        return "client_options" in _columns(conn, "oauth_client_credentials")


def _rebuild_upstream_release_state(db_path: Path) -> None:
    # Upstream's head is behind the fork-only revisions after it; drop their
    # schema too so the stamp is honest, then drop the column a9b8 adds.
    downgrade(_DB, _UPSTREAM_HEAD)
    with sqlite3.connect(db_path) as conn:
        conn.execute('ALTER TABLE "oauth_client_credentials" DROP COLUMN "client_options"')


def test_upgrade_from_an_upstream_release_adds_client_options(sqlite_stack: Path) -> None:
    db_path = sqlite_stack / f"{_DB}.db"
    upgrade(_DB)
    _rebuild_upstream_release_state(db_path)
    assert not _has_client_options(db_path)

    upgrade(_DB)

    assert _has_client_options(db_path)
    assert status(_DB)[0] == STATE_CURRENT


def test_upgrade_on_a_fork_install_leaves_the_schema_alone(sqlite_stack: Path) -> None:
    db_path = sqlite_stack / f"{_DB}.db"
    upgrade(_DB)

    assert _has_client_options(db_path)
    assert status(_DB)[0] == STATE_CURRENT


def test_downgrade_below_the_repair_keeps_client_options(sqlite_stack: Path) -> None:
    db_path = sqlite_stack / f"{_DB}.db"
    upgrade(_DB)
    _rebuild_upstream_release_state(db_path)
    upgrade(_DB)

    downgrade(_DB, "9f110b37d4c9")  # pragma: allowlist secret

    assert _has_client_options(db_path)
