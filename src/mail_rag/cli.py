"""Command-line entry point for local Mail RAG operations."""

from __future__ import annotations

import argparse
import json
import sys

import uvicorn

from . import gmail
from .config import settings
from .db import connect
from .embeddings import embed_documents, vector_literal
from .rag import classify_senders


def _status() -> None:
    with connect() as conn:
        rows = conn.execute(
            """SELECT a.email,a.last_sync_at,a.last_full_sync_at,a.sync_error,
                      a.gmail_quota_units_per_minute,a.gmail_full_sync_baseline_history_id,
                      count(m.id) FILTER (WHERE NOT m.is_deleted),
                      count(m.id) FILTER (WHERE NOT m.is_deleted AND NOT m.is_read),
                      count(m.id) FILTER (WHERE NOT m.is_deleted AND m.in_inbox),
                      count(DISTINCT lower(m.sender_email)) FILTER (WHERE NOT m.is_deleted)
               FROM mail_rag.accounts a
               LEFT JOIN mail_rag.messages m ON m.account_id = a.id
               GROUP BY a.id,a.email,a.last_sync_at,a.last_full_sync_at,a.sync_error,
                        a.gmail_quota_units_per_minute,a.gmail_full_sync_baseline_history_id
               ORDER BY a.created_at"""
        ).fetchall()
        if not rows:
            print("No Gmail account has been imported yet.")
            return
        chunks = conn.execute("SELECT count(*) FROM mail_rag.message_chunks").fetchone()[0]
        pending_embeddings = conn.execute(
            """SELECT count(*) FROM mail_rag.message_chunks c
               JOIN mail_rag.messages m ON m.id=c.message_id
               WHERE NOT m.is_deleted AND (c.embedding IS NULL OR c.embedding_model IS DISTINCT FROM %s)""",
            (settings.embedding_model,),
        ).fetchone()[0]
        unsub = conn.execute("SELECT count(DISTINCT endpoint) FROM mail_rag.unsubscribe_options").fetchone()[0]
    accounts = [
        {
            "account": row[0],
            "last_sync": row[1].isoformat() if row[1] else None,
            "last_full_sync": row[2].isoformat() if row[2] else None,
            "sync_error": row[3],
            "learned_gmail_quota_units_per_minute": row[4],
            "initial_sync_in_progress": row[5] is not None,
            "messages": row[6],
            "unread": row[7],
            "inbox": row[8],
            "senders": row[9],
        }
        for row in rows
    ]
    primary = accounts[0]
    print(json.dumps({
        **primary,
        "accounts": accounts,
        "text_chunks": chunks,
        "pending_embeddings": pending_embeddings,
        "embedding_model": settings.embedding_model,
        "distinct_unsubscribe_endpoints": unsub,
    }, indent=2))


def _quota_account(conn, email: str | None) -> tuple[str, str, int | None, int | None, object | None, object | None]:
    rows = conn.execute(
        """SELECT id::text,email,gmail_quota_units_per_minute,gmail_quota_max_units_per_minute,
                  gmail_quota_updated_at,gmail_full_sync_baseline_history_id
           FROM mail_rag.accounts ORDER BY created_at"""
    ).fetchall()
    if email:
        rows = [row for row in rows if row[1].lower() == email.lower()]
        if not rows:
            raise SystemExit(f"No imported Gmail account matches {email!r}.")
    elif len(rows) > 1:
        raise SystemExit("More than one Gmail account exists; pass --account EMAIL.")
    elif not rows:
        raise SystemExit("No Gmail account has been imported yet; run mail-rag sync once first.")
    return rows[0]


def _quota_status(email: str | None) -> None:
    with connect() as conn:
        if email:
            rows = conn.execute(
                """SELECT email,gmail_quota_units_per_minute,gmail_quota_max_units_per_minute,
                          gmail_quota_updated_at,gmail_full_sync_baseline_history_id
                   FROM mail_rag.accounts WHERE lower(email)=lower(%s)""",
                (email,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT email,gmail_quota_units_per_minute,gmail_quota_max_units_per_minute,
                          gmail_quota_updated_at,gmail_full_sync_baseline_history_id
                   FROM mail_rag.accounts ORDER BY created_at"""
            ).fetchall()
    if not rows:
        if email:
            raise SystemExit(f"No imported Gmail account matches {email!r}.")
        print("No Gmail account has been imported yet.")
        return
    cost = settings.gmail_message_get_quota_units
    accounts = []
    for account_email, learned, manual_ceiling, updated_at, baseline in rows:
        ceiling = min(settings.gmail_quota_units_per_minute, manual_ceiling or settings.gmail_quota_units_per_minute)
        target = min(learned or ceiling, ceiling)
        accounts.append({
            "account": account_email,
            "message_get_quota_units": cost,
            "configured_ceiling_units_per_minute": settings.gmail_quota_units_per_minute,
            "manual_ceiling_units_per_minute": manual_ceiling,
            "effective_ceiling_units_per_minute": ceiling,
            "current_target_units_per_minute": target,
            "approx_message_gets_per_minute": round(target / cost, 1),
            "seconds_between_message_gets": round(60 * cost / target, 2),
            "last_rate_adjustment": updated_at.isoformat() if updated_at else None,
            "initial_sync_in_progress": baseline is not None,
        })
    print(json.dumps({"quota_governor": accounts}, indent=2))


def _quota_set(email: str | None, units_per_minute: int) -> None:
    request_cost = settings.gmail_message_get_quota_units
    if request_cost < 1:
        raise SystemExit("MAIL_RAG_GMAIL_GET_QUOTA_UNITS must be positive.")
    if units_per_minute < request_cost:
        raise SystemExit(f"Quota ceiling must be at least {request_cost} units/minute (one message.get per minute).")
    if units_per_minute > settings.gmail_quota_units_per_minute:
        raise SystemExit(
            f"Quota ceiling cannot exceed MAIL_RAG_GMAIL_QUOTA_PER_MINUTE="
            f"{settings.gmail_quota_units_per_minute:,}."
        )
    with connect() as conn:
        account_id, account_email, *_ = _quota_account(conn, email)
        conn.execute(
            """UPDATE mail_rag.accounts
               SET gmail_quota_units_per_minute=%s,gmail_quota_max_units_per_minute=%s,
                   gmail_quota_updated_at=now()
               WHERE id=%s""",
            (units_per_minute, units_per_minute, account_id),
        )
    print(
        f"Set {account_email} quota target and manual ceiling to {units_per_minute:,} units/minute "
        f"({units_per_minute / request_cost:.1f} message.get calls/minute)."
    )


def _quota_reset(email: str | None) -> None:
    with connect() as conn:
        account_id, account_email, *_ = _quota_account(conn, email)
        conn.execute(
            """UPDATE mail_rag.accounts
               SET gmail_quota_units_per_minute=NULL,gmail_quota_max_units_per_minute=NULL,
                   gmail_quota_updated_at=NULL
               WHERE id=%s""",
            (account_id,),
        )
    print(
        f"Cleared the learned target and manual ceiling for {account_email}; the next sync will start "
        f"at the configured limit of {settings.gmail_quota_units_per_minute:,} units/minute."
    )


def _embed_pending(limit: int | None, batch_size: int) -> None:
    if batch_size < 1 or batch_size > 256:
        raise SystemExit("Embedding batch size must be between 1 and 256.")
    if limit is not None and limit < 1:
        raise SystemExit("Embedding limit must be positive.")
    processed = 0
    last_id = 0
    while limit is None or processed < limit:
        count = batch_size if limit is None else min(batch_size, limit - processed)
        with connect() as conn:
            rows = conn.execute(
                """SELECT c.id,c.chunk_text
                   FROM mail_rag.message_chunks c
                   JOIN mail_rag.messages m ON m.id=c.message_id
                   WHERE NOT m.is_deleted AND c.id>%s
                     AND (c.embedding IS NULL OR c.embedding_model IS DISTINCT FROM %s)
                   ORDER BY c.id LIMIT %s""",
                (last_id, settings.embedding_model, count),
            ).fetchall()
        if not rows:
            break
        vectors = embed_documents([row[1] for row in rows])
        with connect() as conn:
            with conn.transaction():
                for (chunk_id, _), vector in zip(rows, vectors, strict=True):
                    conn.execute(
                        """UPDATE mail_rag.message_chunks
                           SET embedding=%s::vector,embedding_model=%s,embedded_at=now()
                           WHERE id=%s""",
                        (vector_literal(vector), settings.embedding_model, chunk_id),
                    )
        processed += len(rows)
        last_id = rows[-1][0]
        print(f"Embedded {processed:,} chunks" + (f" (limit {limit:,})" if limit is not None else ""), flush=True)
    print(f"Embedding run complete: {processed:,} chunks updated with {settings.embedding_model}.")


def main() -> None:
    """Parse arguments and run the selected Mail RAG command."""
    parser = argparse.ArgumentParser(prog="mail-rag", description="Local Gmail archive, search, and review-first cleanup")
    sub = parser.add_subparsers(dest="command", required=True)
    authorize_parser = sub.add_parser("authorize", help="Authorize local Gmail API access")
    authorize_parser.add_argument("--write", action="store_true", help="also request Gmail message changes and filter management")
    sync_parser = sub.add_parser("sync", help="import or incrementally sync Gmail without marking it read")
    sync_parser.add_argument(
        "--reset-quota", action="store_true",
        help="clear the learned rate and manual ceiling before syncing at the configured limit",
    )
    sync_parser.add_argument(
        "--account", help="Gmail account email to sync; defaults to the first authenticated account",
    )
    quota_parser = sub.add_parser("quota", help="inspect or control the per-account Gmail quota governor")
    quota_sub = quota_parser.add_subparsers(dest="quota_command", required=True)
    quota_status_parser = quota_sub.add_parser("status", help="show the current Gmail request rate and ceiling")
    quota_status_parser.add_argument("--account", help="Gmail account email; defaults to all accounts")
    quota_set_parser = quota_sub.add_parser("set", help="set a persistent per-account request-rate ceiling")
    quota_set_parser.add_argument("--units-per-minute", type=int, required=True)
    quota_set_parser.add_argument("--account", help="Gmail account email; required when multiple accounts exist")
    quota_reset_parser = quota_sub.add_parser("reset", help="remove a manual ceiling and learned rate")
    quota_reset_parser.add_argument("--account", help="Gmail account email; required when multiple accounts exist")
    classify_parser = sub.add_parser("classify", help="ask Codex to suggest categories for high-volume senders")
    classify_parser.add_argument("--limit", type=int, default=40)
    embed_parser = sub.add_parser("embed", help="embed pending email chunks with the local llama.cpp server")
    embed_parser.add_argument("--limit", type=int, help="maximum chunks for this run; omit to process all pending chunks")
    embed_parser.add_argument("--batch-size", type=int, default=settings.embedding_batch_size)
    sub.add_parser("status", help="show local archive counts")
    serve_parser = sub.add_parser("serve", help="run the localhost-only review UI")
    serve_parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    try:
        if args.command == "authorize":
            gmail.authorize(write=args.write)
        elif args.command == "sync":
            gmail.sync(reset_quota=args.reset_quota, email=args.account)
        elif args.command == "quota":
            if args.quota_command == "status":
                _quota_status(args.account)
            elif args.quota_command == "set":
                _quota_set(args.account, args.units_per_minute)
            elif args.quota_command == "reset":
                _quota_reset(args.account)
        elif args.command == "classify":
            print(f"Sender suggestions saved for review: {classify_senders(limit=args.limit):,}")
        elif args.command == "embed":
            _embed_pending(args.limit, args.batch_size)
        elif args.command == "status":
            _status()
        elif args.command == "serve":
            if not settings.ui_token:
                raise SystemExit("MAIL_RAG_UI_TOKEN is missing from the protected service environment.")
            uvicorn.run("mail_rag.web:app", host="127.0.0.1", port=args.port, access_log=False, log_level="info")
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        raise SystemExit(130)


if __name__ == "__main__":
    main()
