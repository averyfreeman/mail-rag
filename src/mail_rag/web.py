"""Local-only FastAPI review interface for searching and approving actions."""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import actions
from .config import settings
from .db import connect
from .gmail import has_token_for_account
from .rag import answer, expand_search_terms, search

ROOT = Path(__file__).parent
templates = Jinja2Templates(directory=str(ROOT / "templates"))
app = FastAPI(title="Mail RAG", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Add browser security and no-store headers to every response."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    response.headers["Cache-Control"] = "no-store"
    return response


def _context(request: Request, **extra: Any) -> dict[str, Any]:
    return {"request": request, "token": settings.ui_token, **extra}


async def _check_post(request: Request, token: str) -> None:
    """Validate the form token and the request's same-origin boundary.

    The Origin header may name the request's own Host (including a
    port-forwarded host), the configured ``MAIL_RAG_PUBLIC_URL``, or any
    loopback address on any local port. A literal ``null`` Origin is also
    accepted: sandboxed preview panes and saved-page viewers send it, and the
    hidden form token remains the primary authorization for local actions.

    Args:
        request: Incoming form request.
        token: Hidden form token compared with ``MAIL_RAG_UI_TOKEN``.

    Raises:
        HTTPException: If the token is invalid or the Origin is foreign.
    """
    if not settings.ui_token or not hmac.compare_digest(token or "", settings.ui_token):
        raise HTTPException(status_code=403, detail="Invalid local approval token.")
    origin = request.headers.get("origin")
    if origin and not _is_allowed_origin(request, origin):
        raise HTTPException(
            status_code=403,
            detail=f"The request origin is not the local Mail RAG app: {origin}",
        )


def _is_allowed_origin(request: Request, origin: str) -> bool:
    """Return whether a POST Origin matches the app's host or a local origin.

    Args:
        request: Incoming form request whose Host header is the same-origin target.
        origin: Value of the request's Origin header.

    Returns:
        Whether the origin may submit local review actions.
    """
    parsed = urlsplit(origin)
    if origin.strip().lower() == "null":
        return True
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    if parsed.netloc.lower() == request.headers.get("host", "").lower():
        return True
    forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if forwarded_host and parsed.netloc.lower() == forwarded_host.lower():
        return True
    if origin.rstrip("/") == settings.public_url.rstrip("/"):
        return True
    return parsed.hostname in {"127.0.0.1", "localhost", "::1"}


def _account_counts() -> dict[str, Any]:
    with connect() as conn:
        account = conn.execute("SELECT email,last_sync_at,last_full_sync_at,sync_error FROM mail_rag.accounts ORDER BY created_at LIMIT 1").fetchone()
        if not account:
            return {"email": None, "messages": 0, "unread": 0, "senders": 0, "last_sync": None}
        counts = conn.execute(
            """SELECT count(*),count(*) FILTER(WHERE NOT is_read),count(DISTINCT lower(sender_email))
               FROM mail_rag.messages WHERE NOT is_deleted"""
        ).fetchone()
    return {"email": account[0], "last_sync": account[1], "last_full_sync": account[2], "sync_error": account[3],
            "messages": counts[0], "unread": counts[1], "senders": counts[2]}


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    """Render local archive counts and the search entry point.

    Returns:
        The overview page, or a 503 page when the database cannot be read.
    """
    try:
        counts = _account_counts()
        return templates.TemplateResponse(request=request, name="index.html", context=_context(request, counts=counts))
    except Exception as exc:
        return templates.TemplateResponse(request=request, name="error.html", context=_context(request, message=str(exc)), status_code=503)


@app.get("/search", response_class=HTMLResponse)
def search_page(request: Request, q: str = "", answer_mode: bool = False):
    """Render full-text search results and optional Codex answers.

    Args:
        q: Search query, truncated to 2000 characters.
        answer_mode: Whether to expand terms and summarize results with Codex.

    Returns:
        The search page with results and any service warnings.
    """
    q = q[:2000]
    results = []
    reply = None
    issue = None
    if q:
        try:
            related_terms = None
            if answer_mode:
                try:
                    related_terms = expand_search_terms(q)
                except Exception as exc:
                    issue = f"Codex search expansion unavailable; showing exact full-text matches. {exc}"
            results = search(q, limit=15, related_terms=related_terms)
            if answer_mode:
                try:
                    reply = answer(q, results)
                except Exception as exc:
                    answer_issue = f"Codex answer unavailable: {exc}"
                    issue = f"{issue} {answer_issue}" if issue else answer_issue
        except Exception as exc:
            search_issue = f"Full-text search unavailable: {exc}"
            issue = f"{issue} {search_issue}" if issue else search_issue
    return templates.TemplateResponse(request=request, name="search.html", context=_context(request, query=q, results=results, reply=reply, issue=issue, answer_mode=answer_mode))


@app.get("/senders", response_class=HTMLResponse)
def senders_page(request: Request, q: str = "", category: str = "", page: int = 1):
    """Render a paged sender list with protection and review controls.

    Args:
        q: Filter text matched against sender email, name, and domain.
        category: Optional sender category filter.
        page: 1-based page number, clamped to the available pages.

    Returns:
        The senders page for the first imported account.
    """
    q = q[:320]
    category = category[:80]
    page = max(1, min(page, 10000))
    page_size = 100
    total = 0
    with connect() as conn:
        account = conn.execute("SELECT id,email FROM mail_rag.accounts ORDER BY created_at LIMIT 1").fetchone()
        rows = []
        if account:
            filters = (account[0], q, f"%{q}%", f"%{q}%", f"%{q}%", category, category)
            total = conn.execute(
                """SELECT count(*) FROM mail_rag.sender_overview
                   WHERE account_id=%s
                     AND (%s='' OR sender_email ILIKE %s OR coalesce(sender_name,'') ILIKE %s OR coalesce(sender_domain,'') ILIKE %s)
                     AND (%s='' OR coalesce(category,'unreviewed')=%s)""",
                filters,
            ).fetchone()[0]
            page_count = max(1, (total + page_size - 1) // page_size)
            page = min(page, page_count)
            rows = conn.execute(
                """SELECT sender_email,sender_name,sender_domain,message_count,unread_count,latest_at,
                          has_unsubscribe,coalesce(category,'unreviewed'),coalesce(rationale,''),protected
                   FROM mail_rag.sender_overview WHERE account_id=%s
                     AND (%s='' OR sender_email ILIKE %s OR coalesce(sender_name,'') ILIKE %s OR coalesce(sender_domain,'') ILIKE %s)
                     AND (%s='' OR coalesce(category,'unreviewed')=%s)
                   ORDER BY message_count DESC,latest_at DESC LIMIT %s OFFSET %s""",
                (*filters, page_size, (page - 1) * page_size),
            ).fetchall()
        else:
            page_count = 1
    data = [dict(zip(("email", "name", "domain", "count", "unread", "latest", "has_unsubscribe", "category", "rationale", "protected"), row, strict=True)) for row in rows]
    if account:
        for item in data:
            item["protected"] = item["protected"] or item["email"].lower() == account[1].lower()
    return templates.TemplateResponse(request=request, name="senders.html", context=_context(
        request, rows=data, query=q, category=category, page=page, page_count=page_count,
        total_senders=total, page_size=page_size,
    ))


@app.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe_page(request: Request, page: int = 1, link_page: int = 1):
    """Render RFC 8058 endpoints and manual unsubscribe candidates.

    Args:
        page: 1-based page number for grouped RFC 8058 endpoints.
        link_page: 1-based page number for manual unsubscribe links.

    Returns:
        The unsubscribe options page.
    """
    page = max(1, min(page, 10000))
    link_page = max(1, min(link_page, 10000))
    per_page = 100
    with connect() as conn:
        header_total = conn.execute(
            """SELECT count(DISTINCT u.endpoint)
               FROM mail_rag.unsubscribe_options u JOIN mail_rag.messages m ON m.id=u.message_id
               WHERE NOT m.is_deleted"""
        ).fetchone()[0]
        rows = conn.execute(
            """SELECT string_agg(DISTINCT coalesce(u.list_id,'(no List-ID)'),', ' ORDER BY coalesce(u.list_id,'(no List-ID)')) AS list_ids,
                      u.endpoint,
                      CASE WHEN bool_or(u.endpoint_type='https-one-click') THEN 'https-one-click'
                           ELSE min(u.endpoint_type) END AS endpoint_type,
                      bool_or(u.endpoint_type='https-one-click' AND u.one_click) AS one_click,
                      bool_or(u.endpoint_type='https-one-click' AND u.one_click AND u.dkim_covers_one_click) AS dkim_covers_one_click,
                      count(DISTINCT u.message_id) AS messages,max(m.sent_at) AS latest,
                      string_agg(DISTINCT m.sender_email,', ' ORDER BY m.sender_email) AS senders
               FROM mail_rag.unsubscribe_options u JOIN mail_rag.messages m ON m.id=u.message_id
               WHERE NOT m.is_deleted GROUP BY u.endpoint
               ORDER BY messages DESC,latest DESC LIMIT %s OFFSET %s""",
            (per_page, (page - 1) * per_page),
        ).fetchall()
        manual_total = conn.execute(
            """SELECT count(*) FROM (SELECT url FROM mail_rag.extracted_links
               WHERE link_kind='unsubscribe-candidate' AND url ~* '^https?://' GROUP BY url) grouped"""
        ).fetchone()[0]
        manual = conn.execute(
            """SELECT url,max(anchor_text) AS anchor_text,count(DISTINCT message_id) AS messages
               FROM mail_rag.extracted_links WHERE link_kind='unsubscribe-candidate'
                 AND url ~* '^https?://' GROUP BY url ORDER BY messages DESC,url LIMIT %s OFFSET %s""",
            (per_page, (link_page - 1) * per_page),
        ).fetchall()
    data = [dict(zip(("list_id", "endpoint", "endpoint_type", "one_click", "signed_headers", "messages", "latest", "senders"), row, strict=True)) for row in rows]
    manual_data = [dict(zip(("url", "anchor_text", "messages"), row, strict=True)) for row in manual]
    return templates.TemplateResponse(request=request, name="unsubscribe.html", context=_context(
        request, rows=data, manual_candidates=manual_data, page=page,
        page_count=max(1, (header_total + per_page - 1) // per_page),
        link_page=link_page, link_page_count=max(1, (manual_total + per_page - 1) // per_page),
    ))


@app.post("/batches/new")
async def new_batch(request: Request, token: str = Form(...), kind: str = Form(...),
                    senders: list[str] = Form(default=[]), endpoints: list[str] = Form(default=[]),
                    domain: str = Form(default=""), endpoint: str = Form(default="")):
    """Save an action preview and redirect to its review page.

    Raises:
        HTTPException: If the approval token is invalid or the action criteria are unsafe.
    """
    await _check_post(request, token)
    try:
        batch_id = actions.create_preview(kind, senders=senders, domain=domain, endpoint=endpoint, endpoints=endpoints)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/batches/{batch_id}", status_code=303)


@app.post("/senders/protection")
async def sender_protection(request: Request):
    """Set or clear a sender's local protection after token validation.

    Raises:
        HTTPException: If the action, token, or sender is invalid.
    """
    form = await request.form()
    target_sender = request.query_params.get("target_sender", "")
    protected_value = request.query_params.get("protected", "").lower()
    if protected_value not in {"true", "false"}:
        raise HTTPException(status_code=400, detail="Invalid sender protection action.")
    token = str(form.get("token", ""))
    await _check_post(request, token)
    try:
        actions.set_sender_protection(target_sender, protected_value == "true")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url="/senders", status_code=303)


@app.get("/batches/{batch_id}", response_class=HTMLResponse)
def batch_page(request: Request, batch_id: str):
    """Render one saved action preview and its current status.

    Raises:
        HTTPException: If no preview has the given ID.
    """
    batch = actions.get_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Preview not found.")
    return templates.TemplateResponse(request=request, name="batch.html", context=_context(request, batch=batch))


@app.post("/batches/{batch_id}/approve")
async def approve_batch(request: Request, batch_id: str, token: str = Form(...)):
    """Apply a reviewed action after validating the local approval token.

    Raises:
        HTTPException: If the approval token is invalid.
    """
    await _check_post(request, token)
    try:
        actions.approve_batch(batch_id)
    except Exception:
        pass
    return RedirectResponse(url=f"/batches/{batch_id}", status_code=303)


@app.get("/accounts", response_class=HTMLResponse)
def accounts_page(request: Request):
    """Render all connected Gmail/Workspace accounts and their Slack routing settings.

    Returns:
        The accounts page with per-account counts, token presence, and routing state.
    """
    with connect() as conn:
        rows = conn.execute(
            """SELECT a.id::text, a.email, a.last_sync_at, a.sync_error,
                      count(m.id) FILTER (WHERE NOT m.is_deleted) AS msg_count,
                      count(m.id) FILTER (WHERE NOT m.is_deleted AND NOT m.is_read) AS unread_count,
                      r.slack_channel_id, coalesce(r.enabled, false), r.deliver_after
               FROM mail_rag.accounts a
               LEFT JOIN mail_rag.messages m ON m.account_id = a.id
               LEFT JOIN mail_rag.slack_account_routes r ON r.account_id = a.id
               GROUP BY a.id, a.email, a.last_sync_at, a.sync_error,
                        r.slack_channel_id, r.enabled, r.deliver_after
               ORDER BY a.created_at"""
        ).fetchall()
    accounts = [
        {
            "id": row[0],
            "email": row[1],
            "last_sync_at": row[2],
            "sync_error": row[3],
            "messages": row[4],
            "unread": row[5],
            "slack_channel_id": row[6],
            "slack_enabled": row[7],
            "deliver_after": row[8],
            "has_token": has_token_for_account(row[1]),
        }
        for row in rows
    ]
    return templates.TemplateResponse(
        request=request,
        name="accounts.html",
        context=_context(request, accounts=accounts),
    )


@app.post("/accounts/{account_id}/slack-route")
async def update_slack_route(
    request: Request,
    account_id: str,
    token: str = Form(...),
    slack_channel_id: str = Form(...),
    enabled: str = Form(default="false"),
    reset_watermark: str = Form(default="false"),
):
    """Save or update an account's Slack channel routing and delivery watermark.

    Raises:
        HTTPException: If the token is invalid or the channel ID is blank.
    """
    await _check_post(request, token)
    channel = slack_channel_id.strip()
    if not channel:
        raise HTTPException(status_code=400, detail="Slack channel ID is required.")
    is_enabled = enabled.lower() == "true"
    should_reset = reset_watermark.lower() == "true"
    with connect() as conn:
        if should_reset:
            conn.execute(
                """INSERT INTO mail_rag.slack_account_routes(account_id, slack_channel_id, enabled, deliver_after, updated_at)
                   VALUES (%s, %s, %s, now(), now())
                   ON CONFLICT (account_id) DO UPDATE SET
                     slack_channel_id=EXCLUDED.slack_channel_id,
                     enabled=EXCLUDED.enabled,
                     deliver_after=now(),
                     updated_at=now()""",
                (account_id, channel, is_enabled),
            )
        else:
            conn.execute(
                """INSERT INTO mail_rag.slack_account_routes(account_id, slack_channel_id, enabled, updated_at)
                   VALUES (%s, %s, %s, now())
                   ON CONFLICT (account_id) DO UPDATE SET
                     slack_channel_id=EXCLUDED.slack_channel_id,
                     enabled=EXCLUDED.enabled,
                     updated_at=now()""",
                (account_id, channel, is_enabled),
            )
    return RedirectResponse(url="/accounts", status_code=303)


@app.get("/slack", response_class=HTMLResponse)
def slack_page(request: Request):
    """Render Slackermail connector heartbeat, pending snoozes, and recent triage events.

    Returns:
        The Slack connector status page.
    """
    with connect() as conn:
        hb_row = conn.execute(
            """SELECT status, last_seen_at, last_error, delivered_total
               FROM mail_rag.slack_connector_heartbeat
               WHERE connector_name = 'slackermail'"""
        ).fetchone()
        snooze_rows = conn.execute(
            """SELECT s.id, a.email, coalesce(m.sender_email, ''), coalesce(m.subject, ''), s.wake_at
               FROM mail_rag.slack_snoozes s
               JOIN mail_rag.accounts a ON a.id = s.account_id
               JOIN mail_rag.messages m ON m.id = s.message_id
               WHERE s.status = 'pending'
               ORDER BY s.wake_at ASC
               LIMIT 100"""
        ).fetchall()
        event_rows = conn.execute(
            """SELECT e.created_at, a.email, e.source, e.command, e.argument, e.status, e.detail
               FROM mail_rag.slack_triage_events e
               LEFT JOIN mail_rag.accounts a ON a.id = e.account_id
               ORDER BY e.created_at DESC
               LIMIT 50"""
        ).fetchall()

    heartbeat = (
        {
            "status": hb_row[0],
            "last_seen_at": hb_row[1],
            "last_error": hb_row[2],
            "delivered_total": hb_row[3],
        }
        if hb_row
        else None
    )
    snoozes = [
        {
            "id": r[0],
            "account_email": r[1],
            "sender_email": r[2],
            "subject": r[3],
            "wake_at": r[4],
        }
        for r in snooze_rows
    ]
    events = [
        {
            "created_at": r[0],
            "account_email": r[1],
            "source": r[2],
            "command": r[3],
            "argument": r[4],
            "status": r[5],
            "detail": r[6],
        }
        for r in event_rows
    ]
    return templates.TemplateResponse(
        request=request,
        name="slack.html",
        context=_context(request, heartbeat=heartbeat, snoozes=snoozes, events=events),
    )


@app.post("/slack/snoozes/{snooze_id}/wake")
async def wake_snooze_now(request: Request, snooze_id: int, token: str = Form(...)):
    """Reschedule a pending snooze to wake immediately on the next connector poll.

    Raises:
        HTTPException: If the approval token is invalid.
    """
    await _check_post(request, token)
    with connect() as conn:
        conn.execute(
            "UPDATE mail_rag.slack_snoozes SET wake_at=now() WHERE id=%s AND status='pending'",
            (snooze_id,),
        )
    return RedirectResponse(url="/slack", status_code=303)


@app.post("/slack/snoozes/{snooze_id}/cancel")
async def cancel_snooze(request: Request, snooze_id: int, token: str = Form(...)):
    """Cancel a pending snooze.

    Raises:
        HTTPException: If the approval token is invalid.
    """
    await _check_post(request, token)
    with connect() as conn:
        conn.execute(
            "UPDATE mail_rag.slack_snoozes SET status='cancelled' WHERE id=%s AND status='pending'",
            (snooze_id,),
        )
    return RedirectResponse(url="/slack", status_code=303)
