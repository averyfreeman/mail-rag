"""Authorize Gmail and maintain a resumable local mailbox archive."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .config import settings
from .db import connect, ensure_account
from .mailstore import refresh_flags, write_maildir
from .mimeparse import is_unsubscribe_candidate, parse_message

READ_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
WRITE_SCOPES = [
    *READ_SCOPES,
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.settings.basic",
]


class _GmailQuotaPacer:
    """Space message.get calls evenly and remember a lower limit after rejection."""

    def __init__(
        self,
        account_id: str,
        units_per_minute: int | None,
        ceiling_units_per_minute: int | None = None,
    ) -> None:
        self.account_id = account_id
        self.request_cost = settings.gmail_message_get_quota_units
        self.manual_ceiling = ceiling_units_per_minute
        configured_limit = settings.gmail_quota_units_per_minute
        if self.manual_ceiling is not None:
            configured_limit = min(configured_limit, self.manual_ceiling)
        self.configured_limit = configured_limit
        if self.request_cost < 1 or self.configured_limit < self.request_cost:
            raise RuntimeError(
                "MAIL_RAG_GMAIL_QUOTA_PER_MINUTE must be at least "
                "MAIL_RAG_GMAIL_GET_QUOTA_UNITS, and any account quota ceiling must also be "
                "at least one message.get cost."
            )
        saved_limit = units_per_minute or self.configured_limit
        self.units_per_minute = max(self.request_cost, min(saved_limit, self.configured_limit))
        self._next_request_at = 0.0
        self._successes_since_adjustment = 0
        self._last_rate_limit_reduction_at: float | None = None

    def wait_for_slot(self) -> None:
        """Do not spend a minute's request budget in a simultaneous burst."""
        now = time.monotonic()
        if now < self._next_request_at:
            time.sleep(self._next_request_at - now)
        self._next_request_at = time.monotonic() + 60.0 * self.request_cost / self.units_per_minute

    def lower_after_rate_limit(self) -> int | None:
        """Reduce the saved rate after a rate-limit response, at most once per quota window.

        Repeated 403 responses inside the same window describe the same
        exhausted budget, so only the first one lowers the target.

        Returns:
            The new units-per-minute target, or ``None`` when no reduction was saved.
        """
        # Repeated 403s in the same quota window usually describe the same
        # exhausted budget. Avoid compounding several reductions in seconds.
        self._successes_since_adjustment = 0
        now = time.monotonic()
        if (
            self._last_rate_limit_reduction_at is not None
            and now - self._last_rate_limit_reduction_at < 60.0
        ):
            return None
        reduced = max(self.request_cost, int(self.units_per_minute * 0.8))
        if reduced >= self.units_per_minute:
            self._last_rate_limit_reduction_at = now
            return None
        self.units_per_minute = reduced
        self._last_rate_limit_reduction_at = now
        self._save_limit()
        return reduced

    def note_success(self) -> None:
        """Probe upward slowly after successful requests, up to the configured cap."""
        self._successes_since_adjustment += 1
        if self._successes_since_adjustment < 50:
            return
        self._successes_since_adjustment = 0
        if self.units_per_minute >= self.configured_limit:
            return
        increase = max(self.request_cost, int(self.units_per_minute * 0.02))
        self.units_per_minute = min(self.configured_limit, self.units_per_minute + increase)
        self._save_limit()

    def note_failure(self) -> None:
        """Require a fresh run of successful requests before probing upward."""
        self._successes_since_adjustment = 0

    def _save_limit(self) -> None:
        with connect() as conn:
            conn.execute(
                """UPDATE mail_rag.accounts
                   SET gmail_quota_units_per_minute=%s,gmail_quota_updated_at=now()
                   WHERE id=%s""",
                (self.units_per_minute, self.account_id),
            )


def _is_gmail_rate_limit_error(exc: HttpError) -> bool:
    """Recognize Gmail minute-rate errors without treating daily quota as retryable."""
    if getattr(exc.resp, "status", None) == 429:
        return True
    if getattr(exc.resp, "status", None) != 403:
        return False
    try:
        payload = json.loads(exc.content.decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, ValueError):
        payload = {}

    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    reasons: list[str] = []
    if isinstance(error, dict):
        for detail in error.get("errors", []):
            if isinstance(detail, dict) and detail.get("reason"):
                reasons.append(str(detail["reason"]))
    if any(reason in {"rateLimitExceeded", "userRateLimitExceeded"} for reason in reasons):
        return True
    message = str(error.get("message", "")) if isinstance(error, dict) else ""
    detail = f"{message} {exc.content}".lower()
    return "units per minute per user" in detail or "total query cost" in detail


def token_path_for_account(email: str) -> Path:
    """Return the per-account OAuth token file path inside secrets/tokens/.

    Args:
        email: Account email address used to name the token file.

    Returns:
        The token file path for the normalized email address.

    Raises:
        ValueError: If the email contains path separators, whitespace, or no ``@``.
    """
    normalized = email.strip().lower()
    if (
        not normalized
        or "@" not in normalized
        or "/" in normalized
        or "\\" in normalized
        or ".." in normalized
        or any(ch.isspace() for ch in normalized)
    ):
        raise ValueError(f"Invalid account email for token path: {email!r}")
    return settings.secrets_dir / "tokens" / f"{normalized}.json"


def resolve_token_file(email: str | None = None) -> Path:
    """Resolve the OAuth token path for an account, falling back to the legacy token file.

    Args:
        email: Account email address, or ``None`` for the legacy token file.

    Returns:
        The per-account token path when it exists, otherwise the legacy token path.
    """
    if email:
        per_account = token_path_for_account(email)
        if per_account.exists():
            return per_account
    return settings.oauth_token_file


def has_token_for_account(email: str | None = None) -> bool:
    """Return whether a saved OAuth token file exists for the given account.

    Args:
        email: Account email address, or ``None`` to check the legacy token file only.

    Returns:
        Whether either the per-account token or the legacy token file exists.
    """
    if email and token_path_for_account(email).exists():
        return True
    return settings.oauth_token_file.exists()


def _store_credentials(credentials: Credentials, target_path: Path | None = None) -> None:
    dest = target_path or settings.oauth_token_file
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="gmail-token-", dir=dest.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(credentials.to_json())
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, dest)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def authorize(write: bool = False, email: str | None = None) -> str:
    """Run the installed-app OAuth flow and save local Gmail credentials.

    Args:
        write: Request message-change and filter scopes in addition to read-only
            access. Leave false for import and search workflows.
        email: Optional expected account email; when omitted, the authorized
            Gmail profile email is used for per-account storage.

    Returns:
        The authorized account email address.
    """
    if not settings.oauth_client_file.exists():
        raise SystemExit(f"Place your Google Desktop OAuth JSON at {settings.oauth_client_file} first.")
    scopes = WRITE_SCOPES if write else READ_SCOPES
    flow = InstalledAppFlow.from_client_secrets_file(str(settings.oauth_client_file), scopes=scopes)
    credentials = flow.run_local_server(
        host="localhost", port=0, open_browser=False,
        authorization_prompt_message="Open this URL in your browser to authorize the local Gmail archive:\n{url}\n",
        success_message="Authorization complete. You can close this browser tab.",
        access_type="offline", prompt="consent",
    )
    service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    profile = service.users().getProfile(userId="me").execute()
    authorized_email = (email or profile["emailAddress"]).strip().lower()
    per_account_path = token_path_for_account(authorized_email)
    _store_credentials(credentials, per_account_path)
    if not settings.oauth_token_file.exists():
        _store_credentials(credentials, settings.oauth_token_file)
    with connect() as conn:
        ensure_account(conn, authorized_email)
    mode = "read and cleanup" if write else "read-only import"
    print(f"Saved local Google credentials for {authorized_email} ({mode}) at {per_account_path}")
    return authorized_email


def get_service(write: bool = False, email: str | None = None) -> Any:
    """Create an authenticated Gmail API client from the local token.

    Args:
        write: Require the expanded scopes used by cleanup actions.
        email: Optional account email to select a per-account token file.

    Returns:
        An authorized Google API discovery client.
    """
    token_file = resolve_token_file(email)
    if not token_file.exists():
        raise SystemExit("Gmail is not authorized yet. Add the Google OAuth client JSON and run `mail-rag authorize`.")
    scopes = WRITE_SCOPES if write else READ_SCOPES
    credentials = Credentials.from_authorized_user_file(str(token_file), scopes=scopes)
    if not credentials.has_scopes(scopes):
        mode = "--write" if write else "without --write"
        raise SystemExit(f"Saved OAuth grant does not include the required scopes. Run `mail-rag authorize {mode}`.")
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        _store_credentials(credentials, token_file)
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def _sync_labels(service: Any, account_id: str) -> None:
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    with connect() as conn:
        for label in labels:
            conn.execute(
                """INSERT INTO mail_rag.gmail_labels(account_id,label_id,name,label_type)
                   VALUES (%s,%s,%s,%s) ON CONFLICT(account_id,label_id)
                   DO UPDATE SET name=EXCLUDED.name,label_type=EXCLUDED.label_type""",
                (account_id, label["id"], label.get("name", label["id"]), label.get("type", "user")),
            )


def _persist_message(account_id: str, item: dict[str, Any], label_names: dict[str, str]) -> None:
    raw = base64.urlsafe_b64decode(item["raw"] + "=" * (-len(item["raw"]) % 4))
    gmail_id = item["id"]
    labels = set(item.get("labelIds", []))
    parsed = parse_message(raw)
    raw_path = write_maildir(gmail_id, raw, labels)
    internal = item.get("internalDate")
    internal_date = datetime.fromtimestamp(int(internal) / 1000, tz=timezone.utc) if internal else None
    with connect() as conn:
        with conn.transaction():
            row = conn.execute(
                """INSERT INTO mail_rag.messages(
                     account_id,gmail_id,thread_id,rfc822_message_id,sender_name,sender_email,sender_domain,
                     subject,snippet,sent_at,internal_date,body_text,body_html,raw_path,raw_sha256,raw_size,
                     label_ids,is_read,is_starred,is_important,in_inbox,is_spam,is_draft,is_trashed,is_deleted,updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,now())
                   ON CONFLICT(account_id,gmail_id) DO UPDATE SET
                     thread_id=EXCLUDED.thread_id,rfc822_message_id=EXCLUDED.rfc822_message_id,
                     sender_name=EXCLUDED.sender_name,sender_email=EXCLUDED.sender_email,sender_domain=EXCLUDED.sender_domain,
                     subject=EXCLUDED.subject,snippet=EXCLUDED.snippet,sent_at=EXCLUDED.sent_at,
                     internal_date=EXCLUDED.internal_date,body_text=EXCLUDED.body_text,body_html=EXCLUDED.body_html,
                     raw_path=EXCLUDED.raw_path,raw_sha256=EXCLUDED.raw_sha256,raw_size=EXCLUDED.raw_size,
                     label_ids=EXCLUDED.label_ids,is_read=EXCLUDED.is_read,is_starred=EXCLUDED.is_starred,
                     is_important=EXCLUDED.is_important,in_inbox=EXCLUDED.in_inbox,is_spam=EXCLUDED.is_spam,
                     is_draft=EXCLUDED.is_draft,is_trashed=EXCLUDED.is_trashed,is_deleted=false,updated_at=now()
                   RETURNING id""",
                (account_id, gmail_id, item.get("threadId"), parsed["rfc822_message_id"],
                 parsed["sender_name"], parsed["sender_email"], parsed["sender_domain"],
                 parsed["subject"], parsed["snippet"], parsed["sent_at"], internal_date,
                 parsed["body_text"], parsed["body_html"], raw_path,
                 hashlib.sha256(raw).hexdigest(), len(raw), sorted(labels),
                 "UNREAD" not in labels, "STARRED" in labels, "IMPORTANT" in labels,
                 "INBOX" in labels, "SPAM" in labels, "DRAFT" in labels, "TRASH" in labels),
            ).fetchone()
            message_id = row[0]
            conn.execute("DELETE FROM mail_rag.message_labels WHERE message_id=%s", (message_id,))
            for label_id in labels:
                if label_id in label_names:
                    conn.execute(
                        "INSERT INTO mail_rag.message_labels(message_id,account_id,label_id) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                        (message_id, account_id, label_id),
                    )
            for table in ("participants", "attachments", "extracted_links", "unsubscribe_options", "message_chunks"):
                conn.execute(f"DELETE FROM mail_rag.{table} WHERE message_id=%s", (message_id,))
            for p in parsed["participants"]:
                conn.execute(
                    "INSERT INTO mail_rag.participants(message_id,role,display_name,email) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (message_id, p["role"], p["display_name"], p["email"]),
                )
            for a in parsed["attachments"]:
                conn.execute(
                    """INSERT INTO mail_rag.attachments(message_id,filename,mime_type,byte_size,sha256,content_id,is_inline)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (message_id, a["filename"], a["mime_type"], a["byte_size"], a["sha256"], a["content_id"], a["is_inline"]),
                )
            for url, anchor_text in parsed["links"]:
                kind = "unsubscribe-candidate" if is_unsubscribe_candidate(url, anchor_text) else "other"
                conn.execute(
                    "INSERT INTO mail_rag.extracted_links(message_id,url,anchor_text,link_kind) VALUES (%s,%s,%s,%s)",
                    (message_id, url, anchor_text, kind),
                )
            for option in parsed["unsubscribe"]:
                conn.execute(
                    """INSERT INTO mail_rag.unsubscribe_options(message_id,list_id,endpoint_type,endpoint,one_click,dkim_covers_one_click)
                       VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(message_id,endpoint) DO UPDATE SET
                         list_id=EXCLUDED.list_id,endpoint_type=EXCLUDED.endpoint_type,
                         one_click=EXCLUDED.one_click,dkim_covers_one_click=EXCLUDED.dkim_covers_one_click""",
                    (message_id, option["list_id"], option["endpoint_type"], option["endpoint"],
                     option["one_click"], option["dkim_covers_one_click"]),
                )
            text = (parsed["subject"] + "\n\n" + parsed["body_text"]).strip()
            stride, width = 1300, 1500
            start = 0
            chunk_no = 0
            while start < len(text):
                chunk = text[start:start + width]
                if chunk.strip():
                    conn.execute(
                        "INSERT INTO mail_rag.message_chunks(message_id,chunk_no,chunk_text) VALUES (%s,%s,%s)",
                        (message_id, chunk_no, chunk),
                    )
                    chunk_no += 1
                start += stride
            if not text:
                conn.execute(
                    "INSERT INTO mail_rag.message_chunks(message_id,chunk_no,chunk_text) VALUES (%s,0,%s)",
                    (message_id, parsed["subject"] or parsed["snippet"] or "[empty message]"),
                )
            conn.execute(
                """INSERT INTO mail_rag.sender_profiles(account_id,sender_email,sender_domain)
                   SELECT %s,lower(%s),%s WHERE %s <> ''
                   ON CONFLICT(account_id,sender_email) DO UPDATE SET
                     sender_domain=coalesce(EXCLUDED.sender_domain,mail_rag.sender_profiles.sender_domain)""",
                (account_id, parsed["sender_email"], parsed["sender_domain"], parsed["sender_email"]),
            )
    refresh_flags(gmail_id, labels)


def _get_message_with_retry(service: Any, gmail_id: str, quota: _GmailQuotaPacer) -> dict[str, Any] | None:
    """Fetch one message, adapting to Gmail rate limits and retrying transient failures."""
    max_attempts = 12
    for attempt in range(1, max_attempts + 1):
        quota.wait_for_slot()
        try:
            item = service.users().messages().get(
                userId="me", id=gmail_id, format="raw"
            ).execute(num_retries=0)
            quota.note_success()
            return item
        except HttpError as exc:
            if exc.resp.status == 404:
                # A message can disappear between messages.list and messages.get.
                quota.note_success()
                return None
            quota.note_failure()
            rate_limited = _is_gmail_rate_limit_error(exc)
            transient = rate_limited or exc.resp.status in {408, 429} or exc.resp.status >= 500
            if not transient or attempt == max_attempts:
                raise
            if rate_limited:
                reduced = quota.lower_after_rate_limit()
                if reduced is not None:
                    print(
                        "Gmail rate limit reached; reducing this account's sync target to "
                        f"{reduced:,} quota units/minute.",
                        flush=True,
                    )
        except OSError:
            quota.note_failure()
            if attempt == max_attempts:
                raise

        backoff = min(60.0, float(2 ** (attempt - 1)))
        time.sleep(min(60.0, backoff + random.uniform(0.0, 1.0)))
    raise RuntimeError("Gmail message retry loop exited unexpectedly.")


def _fetch_and_store(
    service: Any,
    account_id: str,
    gmail_ids: list[str],
    label_names: dict[str, str],
    quota: _GmailQuotaPacer,
) -> int:
    stored = 0
    for offset, gmail_id in enumerate(gmail_ids, start=1):
        item = _get_message_with_retry(service, gmail_id, quota)
        if item is not None:
            _persist_message(account_id, item, label_names)
            stored += 1
        if offset % 50 == 0 or offset == len(gmail_ids):
            print(f"Imported {offset:,}/{len(gmail_ids):,} Gmail messages", flush=True)
    return stored


def _already_stored_message_ids(account_id: str, gmail_ids: list[str]) -> set[str]:
    if not gmail_ids:
        return set()
    with connect() as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT gmail_id FROM mail_rag.messages WHERE account_id=%s AND gmail_id=ANY(%s)",
                (account_id, gmail_ids),
            ).fetchall()
        }


def _list_all_ids(service: Any) -> list[str]:
    ids: list[str] = []
    token = None
    while True:
        page = service.users().messages().list(userId="me", maxResults=500, includeSpamTrash=True, pageToken=token).execute(num_retries=5)
        ids.extend(row["id"] for row in page.get("messages", []))
        token = page.get("nextPageToken")
        print(f"Found {len(ids):,} Gmail messages", flush=True)
        if not token:
            return ids


class _HistoryExpired(RuntimeError):
    pass


def _collect_history(service: Any, start_history_id: int) -> tuple[set[str], set[str], int]:
    changed: set[str] = set()
    deleted: set[str] = set()
    token = None
    latest_history_id: str | None = None
    while True:
        try:
            page = service.users().history().list(
                userId="me", startHistoryId=str(start_history_id), pageToken=token
            ).execute(num_retries=5)
        except HttpError as exc:
            if exc.resp.status == 404:
                raise _HistoryExpired from exc
            raise
        if page.get("historyId"):
            latest_history_id = str(page["historyId"])
        for history in page.get("history", []):
            for field in ("messagesAdded", "labelsAdded", "labelsRemoved"):
                changed.update(
                    row.get("message", {}).get("id")
                    for row in history.get(field, [])
                    if row.get("message", {}).get("id")
                )
            deleted.update(
                row.get("message", {}).get("id")
                for row in history.get("messagesDeleted", [])
                if row.get("message", {}).get("id")
            )
        token = page.get("nextPageToken")
        if not token:
            break
    if latest_history_id is None:
        raise RuntimeError("Gmail history response did not include a checkpoint ID; sync state was not advanced.")
    checkpoint = int(latest_history_id)
    if checkpoint < start_history_id:
        raise RuntimeError("Gmail history checkpoint moved backwards; sync state was not advanced.")
    return changed, deleted, checkpoint


def _label_names(service: Any, account_id: str) -> dict[str, str]:
    _sync_labels(service, account_id)
    with connect() as conn:
        return {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT label_id,name FROM mail_rag.gmail_labels WHERE account_id=%s", (account_id,)
            ).fetchall()
        }


def _mark_deleted(account_id: str, gmail_ids: set[str]) -> None:
    if not gmail_ids:
        return
    with connect() as conn:
        conn.execute(
            "UPDATE mail_rag.messages SET is_deleted=true,updated_at=now() WHERE account_id=%s AND gmail_id=ANY(%s)",
            (account_id, sorted(gmail_ids)),
        )


def _save_checkpoint(account_id: str, history_id: int, *, full_sync: bool) -> None:
    with connect() as conn:
        if full_sync:
            conn.execute(
                """UPDATE mail_rag.accounts SET gmail_history_id=%s,last_sync_at=now(),
                          last_full_sync_at=now(),gmail_full_sync_baseline_history_id=NULL,
                          sync_error=NULL WHERE id=%s""",
                (history_id, account_id),
            )
        else:
            conn.execute(
                "UPDATE mail_rag.accounts SET gmail_history_id=%s,last_sync_at=now(),sync_error=NULL WHERE id=%s",
                (history_id, account_id),
            )


def _full_sync_baseline(service: Any, account_id: str) -> tuple[int, bool]:
    with connect() as conn:
        saved_baseline = conn.execute(
            "SELECT gmail_full_sync_baseline_history_id FROM mail_rag.accounts WHERE id=%s",
            (account_id,),
        ).fetchone()[0]
    if saved_baseline is not None:
        return int(saved_baseline), True

    profile = service.users().getProfile(userId="me").execute()
    baseline = int(profile["historyId"])
    with connect() as conn:
        conn.execute(
            """UPDATE mail_rag.accounts SET gmail_full_sync_baseline_history_id=%s
               WHERE id=%s AND gmail_full_sync_baseline_history_id IS NULL""",
            (baseline, account_id),
        )
    return baseline, False


def _full_refresh(service: Any, account_id: str, quota: _GmailQuotaPacer) -> tuple[int, int]:
    """Take a complete listing, then replay all changes since before that listing."""
    for attempt in range(1, 4):
        baseline_history_id, resuming = _full_sync_baseline(service, account_id)
        if resuming:
            print("Resuming initial sync from its saved Gmail history checkpoint.", flush=True)
        else:
            print("Starting initial sync and saving a Gmail history checkpoint.", flush=True)
        labels = _label_names(service, account_id)
        gmail_ids = _list_all_ids(service)
        current_ids = set(gmail_ids)
        pending_ids = gmail_ids
        if resuming:
            stored_ids = _already_stored_message_ids(account_id, gmail_ids)
            pending_ids = [gmail_id for gmail_id in gmail_ids if gmail_id not in stored_ids]
            print(
                f"Resuming with {len(pending_ids):,} messages not yet stored; "
                f"skipping {len(gmail_ids) - len(pending_ids):,} already stored.",
                flush=True,
            )
        imported = _fetch_and_store(service, account_id, pending_ids, labels, quota)
        try:
            changed, deleted, checkpoint = _collect_history(service, baseline_history_id)
        except _HistoryExpired as exc:
            with connect() as conn:
                conn.execute(
                    "UPDATE mail_rag.accounts SET gmail_full_sync_baseline_history_id=NULL WHERE id=%s",
                    (account_id,),
                )
            if attempt == 3:
                raise RuntimeError("Gmail history expired during three consecutive full refreshes; run sync again to retry.") from exc
            print("Gmail history expired during the full refresh; restarting with a new checkpoint.", flush=True)
            continue

        # Messages absent from the complete listing are retained as local tombstones.
        with connect() as conn:
            conn.execute(
                """UPDATE mail_rag.messages SET is_deleted=true,updated_at=now()
                   WHERE account_id=%s AND NOT is_deleted AND gmail_id <> ALL(%s)""",
                (account_id, sorted(current_ids)),
            )
        _mark_deleted(account_id, deleted)
        labels = _label_names(service, account_id)
        replayed = _fetch_and_store(service, account_id, sorted(changed - deleted), labels, quota)
        _save_checkpoint(account_id, checkpoint, full_sync=True)
        return imported + replayed, len(deleted)
    raise RuntimeError("Full Gmail refresh did not complete.")


def _sync_account(service: Any, account_id: str, lock_conn: Any, quota: _GmailQuotaPacer) -> None:
    state = lock_conn.execute("SELECT gmail_history_id FROM mail_rag.accounts WHERE id=%s", (account_id,)).fetchone()[0]
    lock_conn.commit()
    if not state:
        count, deleted_count = _full_refresh(service, account_id, quota)
        print(f"Initial local archive complete: {count:,} messages reconciled; {deleted_count:,} deletions recorded.")
        return
    try:
        changed, deleted, checkpoint = _collect_history(service, int(state))
    except _HistoryExpired:
        print("Gmail history expired; rebuilding the local listing and reconciling changes.", flush=True)
        count, deleted_count = _full_refresh(service, account_id, quota)
        print(f"Full refresh complete: {count:,} messages reconciled; {deleted_count:,} deletions recorded.")
        return
    labels = _label_names(service, account_id)
    _mark_deleted(account_id, deleted)
    count = _fetch_and_store(service, account_id, sorted(changed - deleted), labels, quota)
    _save_checkpoint(account_id, checkpoint, full_sync=False)
    print(f"Incremental sync complete: {count:,} updated; {len(deleted):,} Gmail-deleted messages retained locally as tombstones.")


def _sync_locked(service: Any, lock_conn: Any, *, reset_quota: bool = False) -> None:
    profile = service.users().getProfile(userId="me").execute()
    account_id = ensure_account(lock_conn, profile["emailAddress"].lower())
    lock_conn.execute("UPDATE mail_rag.accounts SET sync_error=NULL WHERE id=%s", (account_id,))
    if reset_quota:
        lock_conn.execute(
            """UPDATE mail_rag.accounts
               SET gmail_quota_units_per_minute=NULL,gmail_quota_max_units_per_minute=NULL,
                   gmail_quota_updated_at=NULL WHERE id=%s""",
            (account_id,),
        )
    saved_limit, quota_ceiling = lock_conn.execute(
        """SELECT gmail_quota_units_per_minute,gmail_quota_max_units_per_minute
           FROM mail_rag.accounts WHERE id=%s""",
        (account_id,),
    ).fetchone()
    lock_conn.commit()
    quota = _GmailQuotaPacer(account_id, saved_limit, quota_ceiling)
    if reset_quota:
        print(
            f"Cleared learned Gmail rate limit; starting at {quota.units_per_minute:,} quota units/minute.",
            flush=True,
        )
    try:
        _sync_account(service, account_id, lock_conn, quota)
    except Exception as exc:
        try:
            with connect() as conn:
                conn.execute(
                    "UPDATE mail_rag.accounts SET sync_error=%s WHERE id=%s",
                    (f"{type(exc).__name__}: {exc}"[:2000], account_id),
                )
        except Exception:
            pass
        raise


def sync(*, reset_quota: bool = False, email: str | None = None) -> None:
    """Import or incrementally reconcile Gmail with the local archive.

    The sync holds a PostgreSQL advisory lock, paces message fetches using the
    account's saved quota target, and resumes an interrupted initial import
    from its stored Gmail history checkpoint.

    Args:
        reset_quota: Clear the learned rate and manual ceiling before syncing
            at the configured quota limit.
        email: Optional account email to sync using its per-account OAuth token.
    """
    service = get_service(write=False, email=email)
    lock_key = f"mail-rag-gmail-sync:{email.lower()}" if email else "mail-rag-gmail-sync"
    with connect() as lock_conn:
        if not lock_conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (lock_key,)).fetchone()[0]:
            raise SystemExit("A Gmail sync is already running.")
        try:
            _sync_locked(service, lock_conn, reset_quota=reset_quota)
        finally:
            lock_conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (lock_key,))
