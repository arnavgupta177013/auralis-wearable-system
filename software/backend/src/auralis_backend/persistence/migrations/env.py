"""Alembic environment of the gateway store.

Migrations run only through ``auralis_backend.persistence.migrate``, which opens the encrypted connection, begins one
transaction and passes the connection in ``config.attributes["connection"]``. There is no URL, no ``alembic.ini`` and
no offline (SQL script) mode: a key must never be written into a configuration file or a generated script.
"""

from __future__ import annotations

from alembic import context

from auralis_backend.persistence.schema import metadata

connection = context.config.attributes.get("connection")
if connection is None or context.is_offline_mode():
    raise RuntimeError("migrations run only on an open encrypted connection supplied by the store")

context.configure(connection=connection, target_metadata=metadata, transactional_ddl=True, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
