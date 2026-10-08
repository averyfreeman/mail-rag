"""Database connections and account identity helpers."""

from __future__ import annotations

import psycopg

from .config import settings


def connect(*, autocommit: bool = False) -> psycopg.Connection:
    """Open a PostgreSQL connection using the configured DSN.

    Args:
        autocommit: Whether statements commit as they run.

    Returns:
        An open psycopg connection. Use it as a context manager to close it.
    """
    return psycopg.connect(settings.database_dsn, autocommit=autocommit)


def ensure_account(conn: psycopg.Connection, email: str) -> str:
    """Create or find a mailbox account by normalized email address.

    Args:
        conn: Open connection to the Mail RAG database.
        email: Gmail address returned by the Gmail API profile endpoint.

    Returns:
        The account's UUID as text.
    """
    row = conn.execute(
        """INSERT INTO mail_rag.accounts(email) VALUES (%s)
           ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
           RETURNING id::text""",
        (email.lower(),),
    ).fetchone()
    return row[0]
