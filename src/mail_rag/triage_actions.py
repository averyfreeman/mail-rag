"""Single-message Gmail triage actions for Slackermail and local connectors."""

from __future__ import annotations

import base64
from email.message import EmailMessage
from typing import Any

from googleapiclient.errors import HttpError
from psycopg.types.json import Jsonb

from .db import connect
from .gmail import get_service


class ProtectedSenderError(ValueError):
    """Raised when a destructive action targets a protected sender."""


def _is_sender_protected(conn: Any, account_id: str, sender_email: str) -> bool:
    row = conn.execute(
        """SELECT protected FROM mail_rag.sender_profiles
           WHERE account_id=%s AND lower(sender_email)=lower(%s)""",
        (account_id, sender_email),
    ).fetchone()
    return bool(row and row[0])


def _create_filter_idempotent(
    service: Any,
    *,
    sender_email: str,
    add_label_ids: list[str] | None = None,
    remove_label_ids: list[str] | None = None,
) -> bool:
    action: dict[str, Any] = {}
    if add_label_ids:
        action["addLabelIds"] = add_label_ids
    if remove_label_ids:
        action["removeLabelIds"] = remove_label_ids
    body = {"criteria": {"from": sender_email}, "action": action}
    try:
        service.users().settings().filters().create(userId="me", body=body).execute()
        return True
    except HttpError as exc:
        if getattr(exc.resp, "status", None) == 400 and b"already exists" in (exc.content or b"").lower():
            return False
        raise


def _audit(conn: Any, action: str, detail: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO mail_rag.action_audit(action, detail) VALUES (%s, %s)",
        (action, Jsonb(detail)),
    )


def stop_sender(
    *,
    account_id: str,
    account_email: str,
    message_id: str,
    gmail_id: str,
    sender_email: str,
    service: Any | None = None,
) -> dict[str, Any]:
    """Archive the message and create a Gmail filter so future mail from sender skips inbox.

    Args:
        account_id: Account UUID that owns the message.
        account_email: Account email used to select the Gmail credentials.
        message_id: Local message UUID to update.
        gmail_id: Gmail message ID to modify.
        sender_email: Sender whose future mail should skip the inbox.
        service: Optional Gmail API client; created with write access when omitted.

    Returns:
        A summary with the action name, sender, and whether a filter was created.

    Raises:
        ProtectedSenderError: If the sender is protected in the local index.
    """
    with connect() as conn:
        if _is_sender_protected(conn, account_id, sender_email):
            raise ProtectedSenderError(
                f"Sender {sender_email} is protected in Mail RAG; STOP was blocked."
            )

    svc = service or get_service(write=True, email=account_email)
    svc.users().messages().modify(
        userId="me", id=gmail_id, body={"removeLabelIds": ["INBOX"]}
    ).execute()
    filter_created = _create_filter_idempotent(
        svc, sender_email=sender_email, remove_label_ids=["INBOX"]
    )

    with connect() as conn:
        conn.execute(
            "UPDATE mail_rag.messages SET in_inbox=false, updated_at=now() WHERE id=%s",
            (message_id,),
        )
        _audit(
            conn,
            "slackermail:stop",
            {
                "account_email": account_email,
                "gmail_id": gmail_id,
                "sender_email": sender_email,
                "filter_created": filter_created,
            },
        )
    return {"action": "stop", "sender_email": sender_email, "filter_created": filter_created}


def spam_sender(
    *,
    account_id: str,
    account_email: str,
    message_id: str,
    gmail_id: str,
    sender_email: str,
    service: Any | None = None,
) -> dict[str, Any]:
    """Mark message as SPAM and create a Gmail filter moving future mail from sender to TRASH.

    Note: Gmail API filter actions cannot add SPAM (see sql/004_disable_future_spam_filters.sql),
    so future messages from this sender are filtered to TRASH and skip inbox.

    Args:
        account_id: Account UUID that owns the message.
        account_email: Account email used to select the Gmail credentials.
        message_id: Local message UUID to update.
        gmail_id: Gmail message ID to modify.
        sender_email: Sender whose future mail should be filtered out of the inbox.
        service: Optional Gmail API client; created with write access when omitted.

    Returns:
        A summary with the action name, sender, and whether a filter was created.

    Raises:
        ProtectedSenderError: If the sender is protected in the local index.
    """
    with connect() as conn:
        if _is_sender_protected(conn, account_id, sender_email):
            raise ProtectedSenderError(
                f"Sender {sender_email} is protected in Mail RAG; SPAM was blocked."
            )

    svc = service or get_service(write=True, email=account_email)
    svc.users().messages().modify(
        userId="me",
        id=gmail_id,
        body={"addLabelIds": ["SPAM"], "removeLabelIds": ["INBOX"]},
    ).execute()
    filter_created = _create_filter_idempotent(
        svc,
        sender_email=sender_email,
        add_label_ids=["TRASH"],
        remove_label_ids=["INBOX"],
    )

    with connect() as conn:
        conn.execute(
            "UPDATE mail_rag.messages SET in_inbox=false, is_spam=true, updated_at=now() WHERE id=%s",
            (message_id,),
        )
        _audit(
            conn,
            "slackermail:spam",
            {
                "account_email": account_email,
                "gmail_id": gmail_id,
                "sender_email": sender_email,
                "filter_action": "TRASH",
                "filter_created": filter_created,
            },
        )
    return {"action": "spam", "sender_email": sender_email, "filter_created": filter_created}


def label_sender(
    *,
    account_id: str,
    account_email: str,
    message_id: str,
    gmail_id: str,
    sender_email: str,
    label_name: str,
    service: Any | None = None,
) -> dict[str, Any]:
    """Apply (and create if missing) a Gmail label, archive message, and filter sender.

    Args:
        account_id: Account UUID that owns the message.
        account_email: Account email used to select the Gmail credentials.
        message_id: Local message UUID to update.
        gmail_id: Gmail message ID to modify.
        sender_email: Sender whose future mail should receive the label.
        label_name: Gmail label to find or create.
        service: Optional Gmail API client; created with write access when omitted.

    Returns:
        A summary with the action name, resolved label, and whether a filter was created.

    Raises:
        ValueError: If the label name is empty.
    """
    clean_label = label_name.strip()
    if not clean_label:
        raise ValueError("Label name cannot be empty.")

    svc = service or get_service(write=True, email=account_email)
    labels = svc.users().labels().list(userId="me").execute().get("labels", [])
    existing = next(
        (lbl for lbl in labels if lbl.get("name", "").lower() == clean_label.lower()),
        None,
    )
    if existing:
        label_id = existing["id"]
        resolved_name = existing["name"]
    else:
        created = svc.users().labels().create(
            userId="me",
            body={
                "name": clean_label,
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            },
        ).execute()
        label_id = created["id"]
        resolved_name = created.get("name", clean_label)

    svc.users().messages().modify(
        userId="me",
        id=gmail_id,
        body={"addLabelIds": [label_id], "removeLabelIds": ["INBOX"]},
    ).execute()
    filter_created = _create_filter_idempotent(
        svc,
        sender_email=sender_email,
        add_label_ids=[label_id],
        remove_label_ids=["INBOX"],
    )

    with connect() as conn:
        conn.execute(
            """INSERT INTO mail_rag.gmail_labels(account_id, label_id, name, label_type)
               VALUES (%s, %s, %s, 'user')
               ON CONFLICT(account_id, label_id) DO UPDATE SET name=EXCLUDED.name""",
            (account_id, label_id, resolved_name),
        )
        conn.execute(
            """INSERT INTO mail_rag.message_labels(message_id, account_id, label_id)
               VALUES (%s, %s, %s) ON CONFLICT DO NOTHING""",
            (message_id, account_id, label_id),
        )
        conn.execute(
            "UPDATE mail_rag.messages SET in_inbox=false, updated_at=now() WHERE id=%s",
            (message_id,),
        )
        _audit(
            conn,
            "slackermail:label",
            {
                "account_email": account_email,
                "gmail_id": gmail_id,
                "sender_email": sender_email,
                "label_id": label_id,
                "label_name": resolved_name,
                "filter_created": filter_created,
            },
        )
    return {
        "action": "label",
        "label_id": label_id,
        "label_name": resolved_name,
        "filter_created": filter_created,
    }


def reply_to_message(
    *,
    account_id: str,
    account_email: str,
    message_id: str,
    gmail_thread_id: str,
    sender_email: str,
    subject: str,
    rfc822_message_id: str | None,
    reply_body: str,
    service: Any | None = None,
) -> dict[str, Any]:
    """Send a threaded RFC 2822 plain-text reply via Gmail API.

    Args:
        account_id: Account UUID that owns the message.
        account_email: Account email used to select the Gmail credentials.
        message_id: Local message UUID recorded in the audit entry.
        gmail_thread_id: Gmail thread ID that receives the reply.
        sender_email: Recipient address for the reply.
        subject: Original subject; prefixed with ``Re: `` when needed.
        rfc822_message_id: Original RFC 822 Message-ID for threading headers.
        reply_body: Plain-text body of the reply.
        service: Optional Gmail API client; created with write access when omitted.

    Returns:
        A summary with the action name, sent Gmail ID, and recipient.
    """
    msg = EmailMessage()
    msg["To"] = sender_email
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    msg["Subject"] = reply_subject
    if rfc822_message_id:
        msg["In-Reply-To"] = rfc822_message_id
        msg["References"] = rfc822_message_id
    msg.set_content(reply_body)

    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    svc = service or get_service(write=True, email=account_email)
    sent = svc.users().messages().send(
        userId="me",
        body={"raw": raw_b64, "threadId": gmail_thread_id},
    ).execute()

    with connect() as conn:
        _audit(
            conn,
            "slackermail:reply",
            {
                "account_email": account_email,
                "message_id": message_id,
                "gmail_thread_id": gmail_thread_id,
                "to": sender_email,
                "sent_gmail_id": sent.get("id"),
            },
        )
    return {"action": "reply", "sent_gmail_id": sent.get("id"), "to": sender_email}
