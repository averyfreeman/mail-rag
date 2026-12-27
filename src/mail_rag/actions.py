"""Create previews and apply user-approved Gmail cleanup actions."""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import urllib.parse
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import dkim
from psycopg.types.json import Jsonb

from .db import connect
from .gmail import get_service
from .mimeparse import dkim_signature_covers_one_click


VALID_KINDS = {"trash", "spam", "not-spam", "filter-trash", "filter-never-spam", "unsubscribe"}


class PartialActionError(RuntimeError):
    """Report an action that failed after completing some of its work.

    Attributes:
        result: Structured details about completed work and the failure.
    """

    def __init__(self, message: str, result: dict[str, Any]):
        super().__init__(message)
        self.result = {**result, "error": message}


def _normalize_senders(values: list[str]) -> list[str]:
    senders = sorted({value.strip().lower() for value in values if value.strip()})
    if len(senders) > 100:
        raise ValueError("Select at most 100 senders in one batch.")
    if any(len(value) > 320 or value.count("@") != 1 or any(ch.isspace() for ch in value) for value in senders):
        raise ValueError("A sender address is invalid.")
    return senders


def _normalize_endpoints(values: list[str]) -> list[str]:
    endpoints = list(dict.fromkeys(value.strip() for value in values if value.strip()))
    if not endpoints:
        raise ValueError("Select one or more eligible one-click unsubscribe endpoints.")
    if len(endpoints) > 25:
        raise ValueError("Select at most 25 unique unsubscribe endpoints in one batch.")
    for endpoint in endpoints:
        if len(endpoint) > 4096 or any(ord(char) < 32 or ord(char) == 127 for char in endpoint):
            raise ValueError("An unsubscribe endpoint is invalid.")
        try:
            parsed = urllib.parse.urlsplit(endpoint)
            valid = (parsed.scheme.lower() == "https" and parsed.hostname and not parsed.username
                     and not parsed.password and parsed.port in (None, 443) and not parsed.fragment)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Unsubscribe previews accept ordinary HTTPS endpoints on port 443 only.")
    return endpoints


def _account(conn: Any) -> str:
    row = conn.execute("SELECT id FROM mail_rag.accounts ORDER BY created_at LIMIT 1").fetchone()
    if not row:
        raise ValueError("Import a Gmail account before creating cleanup previews.")
    return str(row[0])


def set_sender_protection(sender: str, protected: bool) -> None:
    """Protect or unprotect one sender in the local cleanup index.

    Args:
        sender: Sender address to update.
        protected: Whether cleanup previews should exclude the sender.

    Raises:
        ValueError: If the sender is invalid, missing, or no account is imported.
    """
    address = _normalize_senders([sender])[0]
    with connect() as conn:
        account = conn.execute("SELECT id FROM mail_rag.accounts ORDER BY created_at LIMIT 1").fetchone()
        if not account:
            raise ValueError("Import a Gmail account before protecting senders.")
        account_id = account[0]
        exists = conn.execute(
            """SELECT 1 FROM mail_rag.sender_overview
               WHERE account_id=%s AND sender_email=%s""",
            (account_id, address),
        ).fetchone()
        if not exists:
            raise ValueError("That sender is not present in the local archive.")
        conn.execute(
            """INSERT INTO mail_rag.sender_profiles(account_id,sender_email,protected)
               VALUES (%s,%s,%s)
               ON CONFLICT(account_id,sender_email) DO UPDATE
               SET protected=EXCLUDED.protected,updated_at=now()""",
            (account_id, address, protected),
        )
        conn.execute(
            "INSERT INTO mail_rag.action_audit(action,detail) VALUES (%s,%s)",
            ("sender:protected" if protected else "sender:unprotected",
             Jsonb({"sender": address, "protected": protected})),
        )


def create_preview(kind: str, *, senders: list[str] | None = None, domain: str | None = None,
                   endpoint: str | None = None, endpoints: list[str] | None = None) -> str:
    """Save a cleanup preview without changing Gmail.

    Args:
        kind: One of the supported message, filter, or unsubscribe actions.
        senders: Exact sender addresses to include.
        domain: Sender domain for message actions that support domain matching.
        endpoint: One eligible unsubscribe endpoint.
        endpoints: Eligible unsubscribe endpoints to include in one preview.

    Returns:
        The ID of the saved preview.

    Raises:
        ValueError: If the action or its criteria are invalid or unsafe.
    """
    if kind not in VALID_KINDS:
        raise ValueError("Unsupported action type.")
    senders = _normalize_senders(senders or [])
    domain = (domain or "").strip().lower().rstrip(".") or None
    criteria: dict[str, Any] = {}
    if domain:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", domain) or ".." in domain:
            raise ValueError("Enter a valid sender domain.")
        criteria["domain"] = domain
    if senders:
        criteria["senders"] = senders
    if kind.startswith("filter-") and (domain or not senders):
        raise ValueError("Future Gmail filters are created per exact sender address. Select sender addresses first.")
    if kind == "unsubscribe":
        selected_endpoints = _normalize_endpoints(endpoints or ([endpoint] if endpoint else []))
        criteria = {"endpoints": selected_endpoints}
    elif not (senders or domain):
        raise ValueError("Select one or more senders, or enter a domain, to make a preview.")

    with connect() as conn:
        account_id = _account(conn)
        if senders and kind not in {"not-spam", "filter-never-spam"}:
            protected_senders = conn.execute(
                """SELECT lower(sender_email) FROM mail_rag.sender_profiles
                   WHERE account_id=%s AND lower(sender_email)=ANY(%s) AND protected""",
                (account_id, senders),
            ).fetchall()
            owner_email = conn.execute("SELECT lower(email) FROM mail_rag.accounts WHERE id=%s", (account_id,)).fetchone()[0]
            blocked_senders = sorted({row[0] for row in protected_senders} | ({owner_email} & set(senders)))
            if blocked_senders:
                raise ValueError("Protected senders cannot be included in a cleanup preview: " + ", ".join(blocked_senders))
        if kind == "filter-never-spam" and senders:
            owner_email = conn.execute("SELECT lower(email) FROM mail_rag.accounts WHERE id=%s", (account_id,)).fetchone()[0]
            if owner_email in senders:
                raise ValueError("A Never-spam filter cannot target your own account address.")
        if kind == "not-spam" and (domain or not senders):
            raise ValueError("Restoring messages from Spam requires selecting exact sender addresses.")
        if kind == "unsubscribe":
            rows = conn.execute(
                """WITH eligible AS (
                       SELECT u.id,u.message_id,m.sender_email,m.subject,m.sent_at,u.endpoint,u.list_id,m.raw_path,
                              count(*) OVER (PARTITION BY u.endpoint) AS source_messages,
                              row_number() OVER (PARTITION BY u.endpoint ORDER BY m.sent_at DESC NULLS LAST,u.id) AS source_rank
                       FROM mail_rag.unsubscribe_options u JOIN mail_rag.messages m ON m.id=u.message_id
                       WHERE m.account_id=%s AND u.endpoint=ANY(%s) AND u.endpoint_type='https-one-click'
                         AND u.one_click AND u.dkim_covers_one_click AND NOT m.is_deleted
                   ), list_summaries AS (
                       SELECT u.endpoint,
                              string_agg(DISTINCT coalesce(u.list_id,'(no List-ID)'),', '
                                         ORDER BY coalesce(u.list_id,'(no List-ID)')) AS list_ids
                       FROM mail_rag.unsubscribe_options u JOIN mail_rag.messages m ON m.id=u.message_id
                       WHERE m.account_id=%s AND u.endpoint=ANY(%s) AND u.endpoint_type='https-one-click'
                         AND u.one_click AND u.dkim_covers_one_click AND NOT m.is_deleted
                       GROUP BY u.endpoint
                   )
                   SELECT e.id,e.message_id,e.sender_email,e.subject,e.sent_at,e.endpoint,e.list_id,e.raw_path,
                          e.source_messages,s.list_ids
                   FROM eligible e JOIN list_summaries s USING (endpoint)
                   WHERE e.source_rank=1 ORDER BY e.endpoint""",
                (account_id, selected_endpoints, account_id, selected_endpoints),
            ).fetchall()
            if len(rows) != len(selected_endpoints):
                raise ValueError("One or more selected endpoints no longer have a locally stored RFC 8058 one-click message with signed headers. Refresh the page and select eligible endpoints again.")
            endpoint_summaries = [
                {"endpoint": row[5], "list_id": row[9], "sender": row[2], "subject": row[3], "messages": row[8]}
                for row in rows
            ]
            source_count = sum(row[8] for row in rows)
            batch_id = conn.execute(
                "INSERT INTO mail_rag.action_batches(account_id,kind,criteria,item_count,preview) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                (account_id, kind, Jsonb(criteria), len(rows), Jsonb({
                    "endpoint_count": len(rows), "message_count": source_count, "endpoints": endpoint_summaries,
                })),
            ).fetchone()[0]
            for row in rows:
                conn.execute(
                    "INSERT INTO mail_rag.action_batch_items(batch_id,message_id,unsubscribe_option_id,sender_email,endpoint) VALUES (%s,%s,%s,%s,%s)",
                    (batch_id, row[1], row[0], row[2], row[5]),
                )
            return str(batch_id)

        clauses = ["m.account_id=%s", "NOT m.is_deleted"]
        if kind == "not-spam":
            clauses.append("m.is_spam")
        elif kind == "filter-never-spam":
            clauses.append("lower(m.sender_email) <> (SELECT lower(email) FROM mail_rag.accounts WHERE id=m.account_id)")
        else:
            clauses.extend([
                "NOT coalesce(sp.protected,false)",
                "lower(m.sender_email) <> (SELECT lower(email) FROM mail_rag.accounts WHERE id=m.account_id)",
            ])
        params: list[Any] = [account_id]
        if senders:
            clauses.append("lower(m.sender_email)=ANY(%s)")
            params.append(senders)
        if domain:
            clauses.append("m.sender_domain=%s")
            params.append(domain)
        where = " AND ".join(clauses)
        rows = conn.execute(
            f"""SELECT m.id,m.gmail_id,m.sender_email,m.subject,m.sent_at
                FROM mail_rag.messages m
                LEFT JOIN mail_rag.sender_profiles sp
                  ON sp.account_id=m.account_id AND lower(sp.sender_email)=lower(m.sender_email)
                WHERE {where} ORDER BY m.sent_at DESC""",
            params,
        ).fetchall()
        if not rows:
            raise ValueError("No matching local messages were found for that preview.")
        senders_found = sorted({str(row[2]).lower() for row in rows if row[2]})
        item_count = len(senders_found) if kind.startswith("filter-") else len(rows)
        if kind.startswith("filter-") and len(senders_found) > 100:
            raise ValueError("One batch can create at most 100 Gmail filters. Select a smaller sender group and preview again.")
        samples = [{"sender": row[2], "subject": row[3], "sent_at": row[4].isoformat() if row[4] else None,
                    "gmail_id": row[1]} for row in rows[:12]]
        excluded_count = 0
        if domain:
            total_domain = conn.execute(
                """SELECT count(*) FROM mail_rag.messages m
                   WHERE m.account_id=%s AND NOT m.is_deleted AND m.sender_domain=%s""",
                (account_id, domain),
            ).fetchone()[0]
            excluded_count = max(0, total_domain - len(rows))
        preview = {"message_count": len(rows), "sender_count": len(senders_found), "samples": samples,
                   "protected_or_account_messages_excluded": excluded_count,
                   "target": criteria, "existing_messages_changed": kind in {"trash", "spam", "not-spam"},
                   "future_filter": kind.startswith("filter-")}
        batch_id = conn.execute(
            """INSERT INTO mail_rag.action_batches(account_id,kind,criteria,item_count,preview)
               VALUES (%s,%s,%s,%s,%s) RETURNING id""",
            (account_id, kind, Jsonb(criteria), item_count, Jsonb(preview)),
        ).fetchone()[0]
        if kind.startswith("filter-"):
            for address in senders_found:
                conn.execute("INSERT INTO mail_rag.action_batch_items(batch_id,sender_email) VALUES (%s,%s)", (batch_id, address))
        else:
            for row in rows:
                conn.execute("INSERT INTO mail_rag.action_batch_items(batch_id,message_id,sender_email) VALUES (%s,%s,%s)",
                             (batch_id, row[0], row[2]))
        return str(batch_id)


def get_batch(batch_id: str) -> dict[str, Any] | None:
    """Return a saved preview and its current status.

    Args:
        batch_id: ID returned by :func:`create_preview`.

    Returns:
        Preview details, or ``None`` when no preview has that ID.
    """
    with connect() as conn:
        row = conn.execute(
            "SELECT id,kind,criteria,status,item_count,preview,result,created_at,expires_at FROM mail_rag.action_batches WHERE id=%s",
            (batch_id,),
        ).fetchone()
    if not row:
        return None
    return dict(zip(("id", "kind", "criteria", "status", "item_count", "preview", "result", "created_at", "expires_at"), row, strict=True))


def _batch_items(batch_id: str) -> list[tuple[Any, ...]]:
    with connect() as conn:
        return conn.execute(
            """SELECT i.message_id,m.gmail_id,i.sender_email,i.endpoint,m.raw_path,u.one_click,u.dkim_covers_one_click
               FROM mail_rag.action_batch_items i
               LEFT JOIN mail_rag.messages m ON m.id=i.message_id
               LEFT JOIN mail_rag.unsubscribe_options u ON u.id=i.unsubscribe_option_id
               WHERE i.batch_id=%s ORDER BY i.id""",
            (batch_id,),
        ).fetchall()


def _mark_started(batch_id: str) -> tuple[str, str] | None:
    with connect() as conn:
        row = conn.execute("SELECT kind,status,expires_at FROM mail_rag.action_batches WHERE id=%s FOR UPDATE", (batch_id,)).fetchone()
        if not row:
            raise ValueError("Preview not found.")
        kind, status, expires_at = row
        if status != "pending":
            raise ValueError(f"This preview is already {status}.")
        if expires_at < datetime.now(timezone.utc):
            conn.execute("UPDATE mail_rag.action_batches SET status='expired' WHERE id=%s", (batch_id,))
            return None
        conn.execute("UPDATE mail_rag.action_batches SET status='processing',approved_at=now() WHERE id=%s", (batch_id,))
        return kind, status


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection that dials a pre-validated IP while verifying the endpoint hostname."""

    def __init__(self, hostname: str, ip: str, timeout: float):
        super().__init__(hostname, 443, timeout=timeout, context=ssl.create_default_context())
        self._pinned_ip = ip

    def connect(self) -> None:
        """Open the TLS socket against the pinned IP, verifying the original hostname."""
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def _public_https_post(endpoint: str) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(endpoint)
    if any(ord(char) < 32 or ord(char) == 127 for char in endpoint) or parsed.fragment:
        raise ValueError("Unsubscribe endpoint contains invalid URL characters.")
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("One-click endpoint must use ordinary HTTPS on port 443 without user information.")
    hostname = parsed.hostname.encode("idna").decode("ascii").lower()
    resolved = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    addresses = sorted({entry[4][0] for entry in resolved})
    if not addresses:
        raise ValueError("The unsubscribe host did not resolve to an address.")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not ip.is_global:
            raise ValueError("The unsubscribe host resolves to a non-public address; no request was sent.")
    path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    connection = _PinnedHTTPSConnection(hostname, addresses[0], timeout=15.0)
    try:
        body = b"List-Unsubscribe=One-Click"
        connection.request("POST", path, body=body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(body)),
            "User-Agent": "Local-Mail-RAG/0.1 (RFC8058 unsubscribe)",
        })
        response = connection.getresponse()
        status = response.status
        response.read(0)
        if 300 <= status < 400:
            raise ValueError("The unsubscribe endpoint returned a redirect; redirects are not followed.")
        if not 200 <= status < 300:
            raise ValueError(f"The unsubscribe endpoint returned HTTP {status}.")
        return {"http_status": status, "host": hostname}
    finally:
        connection.close()


def _verify_dkim_for_endpoint(raw_path: str, endpoint: str) -> bool:
    raw = Path(raw_path).read_bytes()
    message = BytesParser(policy=policy.default).parsebytes(raw)
    endpoints = set()
    for header in message.get_all("List-Unsubscribe", []):
        endpoints.update(re.findall(r"<([^>]+)>", str(header)))
    post_header = ";".join(message.get_all("List-Unsubscribe-Post", []))
    if endpoint not in endpoints or not re.search(r"(?:^|[;,\s])List-Unsubscribe\s*=\s*One-Click(?:$|[;,\s])", post_header, re.I):
        return False
    signatures = message.get_all("DKIM-Signature", [])
    checker = dkim.DKIM(raw)
    for index, signature in enumerate(signatures):
        if not dkim_signature_covers_one_click(signature):
            continue
        try:
            if checker.verify(idx=index):
                return True
        except Exception:
            continue
    return False


def _execute_unsubscribe(batch_id: str) -> dict[str, Any]:
    items = _batch_items(batch_id)
    if not items:
        raise ValueError("No unsubscribe option remains in the local snapshot.")
    sent: list[dict[str, Any]] = []
    for index, (_, _, sender, endpoint, raw_path, one_click, signed_headers) in enumerate(items):
        try:
            if not (one_click and signed_headers):
                raise ValueError("A selected message no longer qualifies for one-click unsubscribe.")
            if not _verify_dkim_for_endpoint(raw_path, endpoint):
                raise ValueError(f"DKIM verification failed for {sender}; no unsubscribe POST was sent for this endpoint.")
        except Exception as exc:
            if sent:
                raise PartialActionError(str(exc), {
                    "requested": len(sent), "results": sent, "not_processed": len(items) - index,
                }) from exc
            raise
        try:
            response = _public_https_post(endpoint)
        except Exception as exc:
            partial = sent + [{"sender": sender, "endpoint": endpoint, "outcome": "unknown", "error": str(exc)}]
            raise PartialActionError(str(exc), {
                "requested": len(partial), "results": partial, "not_processed": len(items) - index - 1,
            }) from exc
        sent.append({"sender": sender, "endpoint": endpoint, "outcome": "http-accepted", **response})
    return {"requested": len(sent), "results": sent}


def _execute_gmail(batch_id: str, kind: str) -> dict[str, Any]:
    if kind == "filter-spam":
        raise ValueError("Gmail filters cannot mark future mail as Spam. Make a new preview for an auto-Trash filter or mark current messages as Spam.")
    items = _batch_items(batch_id)
    if kind != "unsubscribe":
        with connect() as conn:
            unsafe = conn.execute(
                """SELECT DISTINCT lower(i.sender_email)
                   FROM mail_rag.action_batch_items i
                   JOIN mail_rag.action_batches b ON b.id=i.batch_id
                   JOIN mail_rag.accounts a ON a.id=b.account_id
                   LEFT JOIN mail_rag.sender_profiles sp
                     ON sp.account_id=b.account_id AND lower(sp.sender_email)=lower(i.sender_email)
                   WHERE i.batch_id=%s
                     AND ((coalesce(sp.protected,false) AND b.kind NOT IN ('filter-never-spam','not-spam'))
                          OR lower(i.sender_email)=lower(a.email))""",
                (batch_id,),
            ).fetchall()
        if unsafe:
            raise ValueError("A sender in this preview is now protected. Refresh the preview before applying it.")
    service = get_service(write=True)
    if kind.startswith("filter-"):
        existing = service.users().settings().filters().list(userId="me").execute(num_retries=5).get("filter", [])
        known = {(json.dumps(row.get("criteria", {}), sort_keys=True), json.dumps(row.get("action", {}), sort_keys=True)) for row in existing}
        requested = []
        filter_action = {"removeLabelIds": ["SPAM"]} if kind == "filter-never-spam" else {"addLabelIds": ["TRASH"]}
        for item in items:
            criteria = {"from": item[2]}
            if (json.dumps(criteria, sort_keys=True), json.dumps(filter_action, sort_keys=True)) not in known:
                requested.append(item[2])
        if len(existing) + len(requested) > 1000:
            raise ValueError("Gmail allows at most 1,000 filters. Remove unused filters in Gmail before approving this batch.")
        created, skipped = [], []
        try:
            for item in items:
                sender = item[2]
                criteria = {"from": sender}
                action = filter_action
                key = (json.dumps(criteria, sort_keys=True), json.dumps(action, sort_keys=True))
                if key in known:
                    skipped.append(sender)
                    continue
                result = service.users().settings().filters().create(userId="me", body={"criteria": criteria, "action": action}).execute(num_retries=5)
                created.append({"sender": sender, "filter_id": result.get("id")})
                known.add(key)
        except Exception as exc:
            raise PartialActionError(str(exc), {"created": created, "already_present": skipped}) from exc
        return {"created": created, "already_present": skipped}

    add_label = "INBOX" if kind == "not-spam" else ("TRASH" if kind == "trash" else "SPAM")
    remove_label = "SPAM" if kind == "not-spam" else "INBOX"
    gmail_ids = [row[1] for row in items if row[1]]
    succeeded = 0
    for offset in range(0, len(gmail_ids), 1000):
        group = gmail_ids[offset:offset + 1000]
        try:
            service.users().messages().batchModify(
                userId="me", body={"ids": group, "addLabelIds": [add_label], "removeLabelIds": [remove_label]}
            ).execute(num_retries=5)
        except Exception as exc:
            raise PartialActionError(str(exc), {"changed_messages_before_failure": succeeded,
                                                "failed_batch_size": len(group), "label": add_label}) from exc
        succeeded += len(group)
        with connect() as conn:
            conn.execute(
                """UPDATE mail_rag.messages
                   SET label_ids=(array_remove(label_ids,%s) || %s),
                       in_inbox=(%s='INBOX'),is_trashed=(%s='TRASH'),is_spam=(%s='SPAM'),updated_at=now()
                   WHERE account_id=(SELECT account_id FROM mail_rag.action_batches WHERE id=%s)
                     AND gmail_id=ANY(%s)""",
                (remove_label, [add_label], add_label, add_label, add_label, batch_id, group),
            )
    return {"changed_messages": succeeded, "label": add_label}


def approve_batch(batch_id: str) -> dict[str, Any]:
    """Apply a pending preview and record its result.

    Args:
        batch_id: ID of the preview the user approved.

    Returns:
        A summary of the Gmail changes or unsubscribe requests.

    Raises:
        PartialActionError: If an external action partly completed before failing.
        ValueError: If the preview is missing, expired, or no longer eligible.
    """
    started = _mark_started(batch_id)
    if not started:
        raise ValueError("Preview not found or expired. Make a fresh preview.")
    kind, _ = started
    try:
        result = _execute_unsubscribe(batch_id) if kind == "unsubscribe" else _execute_gmail(batch_id, kind)
    except Exception as exc:
        result = getattr(exc, "result", {"error": str(exc)})
        with connect() as conn:
            conn.execute("UPDATE mail_rag.action_batches SET status='failed',result=%s,completed_at=now() WHERE id=%s",
                         (Jsonb(result), batch_id))
            conn.execute("INSERT INTO mail_rag.action_audit(batch_id,action,detail) VALUES (%s,%s,%s)",
                         (batch_id, kind + ":failed", Jsonb(result)))
        raise
    with connect() as conn:
        conn.execute("UPDATE mail_rag.action_batches SET status='applied',result=%s,completed_at=now() WHERE id=%s",
                     (Jsonb(result), batch_id))
        conn.execute("INSERT INTO mail_rag.action_audit(batch_id,action,detail) VALUES (%s,%s,%s)",
                     (batch_id, kind + ":approved-and-applied", Jsonb(result)))
    return result
