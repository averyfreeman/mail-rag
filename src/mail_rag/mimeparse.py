"""Extract searchable text and metadata from raw RFC 822 messages."""

from __future__ import annotations

import hashlib
import re
from email import policy
from email.headerregistry import Address
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup


def _remove_nuls(value: Any) -> Any:
    """Remove PostgreSQL-incompatible NULs from parsed text values."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_remove_nuls(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_remove_nuls(item) for item in value)
    if isinstance(value, dict):
        return {key: _remove_nuls(item) for key, item in value.items()}
    return value


def _decode_part(part: Any) -> str:
    try:
        payload = part.get_payload(decode=True)
        if payload is None:
            value = part.get_content()
            return value if isinstance(value, str) else ""
        charset = part.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    except Exception:
        return ""


def _addresses(raw: str | None) -> list[tuple[str, str]]:
    result = []
    for name, address in getaddresses([raw or ""]):
        if address and "@" in address:
            result.append((name.strip(), address.strip()))
    return result


def _links(html: str, text: str) -> list[tuple[str, str]]:
    found: dict[str, str] = {}
    if html:
        for anchor in BeautifulSoup(html, "html.parser").find_all("a", href=True):
            href = str(anchor["href"]).strip()
            if urlsplit(href).scheme.lower() in {"http", "https", "mailto"}:
                label = anchor.get_text(" ", strip=True)
                if not label:
                    label = " ".join(str(image.get("alt", "")) for image in anchor.find_all("img") if image.get("alt"))
                found.setdefault(href, label[:500])
    for url in re.findall(r"https?://[^\s<>\]\[\"']+", text, flags=re.I):
        found.setdefault(url.rstrip(".,);"), "")
    return [(url, label) for url, label in found.items()]


def is_unsubscribe_candidate(url: str, label: str) -> bool:
    """Check whether a URL or link label looks related to unsubscribing.

    Args:
        url: Extracted link URL.
        label: Visible text associated with the link.

    Returns:
        Whether the text matches a known unsubscribe or preference phrase.
    """
    text = f"{url} {label}".lower()
    return bool(re.search(r"unsubscribe|opt[\s_-]?out|manage (?:email )?preferences|email preferences", text))


def dkim_signature_covers_one_click(signature: Any) -> bool:
    """Check whether one DKIM signature covers both RFC 8058 headers.

    Args:
        signature: Value of a ``DKIM-Signature`` header.

    Returns:
        Whether its signed-header list contains both required headers.
    """
    required = {"list-unsubscribe", "list-unsubscribe-post"}
    match = re.search(r"(?:^|;)\s*h\s*=\s*([^;]+)", str(signature), flags=re.I)
    return bool(match and required.issubset({item.strip().lower() for item in match.group(1).split(":")}))


def dkim_header_covers_one_click(message: Any) -> bool:
    """Check all DKIM signatures on a parsed message for RFC 8058 coverage.

    Args:
        message: Parsed email message.

    Returns:
        Whether any signature covers both one-click unsubscribe headers.
    """
    return any(dkim_signature_covers_one_click(signature) for signature in message.get_all("DKIM-Signature", []))


def parse_unsubscribe(message: Any) -> list[dict[str, Any]]:
    """Extract supported List-Unsubscribe endpoints and verification flags.

    Args:
        message: Parsed email message.

    Returns:
        Endpoint records with type, List-ID, and DKIM coverage metadata.
        HTTPS endpoints are marked one-click only when the RFC 8058 headers
        and their DKIM coverage are both present.
    """
    list_id = str(message.get("List-ID", "")).strip()[:1000] or None
    one_click_header = ";".join(message.get_all("List-Unsubscribe-Post", []))
    one_click = bool(re.search(r"(?:^|[;,\s])List-Unsubscribe\s*=\s*One-Click(?:$|[;,\s])", one_click_header, re.I))
    covered = dkim_header_covers_one_click(message)
    result = []
    seen = set()
    for header in message.get_all("List-Unsubscribe", []):
        for endpoint in re.findall(r"<([^>]+)>", str(header)):
            endpoint = endpoint.strip()
            scheme = endpoint.partition(":")[0].lower()
            if endpoint in seen:
                continue
            seen.add(endpoint)
            if scheme == "https":
                kind = "https-one-click" if one_click and covered else "https-manual"
            elif scheme == "mailto":
                kind = "mailto"
            else:
                continue
            result.append({"list_id": list_id, "endpoint_type": kind, "endpoint": endpoint,
                           "one_click": one_click, "dkim_covers_one_click": covered})
    return result


def parse_message(raw: bytes) -> dict[str, Any]:
    """Parse an RFC 822 message into database-ready fields.

    Text fields are decoded with replacement for invalid byte sequences and
    have NUL bytes removed because PostgreSQL text values cannot store them.
    The original bytes are preserved separately by the Maildir writer.

    Args:
        raw: RFC 822 message bytes.

    Returns:
        Sender, header, body, participant, attachment, link, and unsubscribe
        metadata for indexing.
    """
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    plain, html, attachments = [], [], []
    if msg.is_multipart():
        parts = msg.walk()
    else:
        parts = (msg,)
    for part in parts:
        if part.is_multipart():
            continue
        content_type = part.get_content_type().lower()
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        if filename or disposition == "attachment":
            payload = part.get_payload(decode=True) or b""
            attachments.append({"filename": filename or "", "mime_type": content_type,
                                "byte_size": len(payload), "sha256": hashlib.sha256(payload).hexdigest(),
                                "content_id": str(part.get("Content-ID", "")).strip("<>") or None,
                                "is_inline": disposition == "inline"})
            continue
        content = _decode_part(part)
        if content_type == "text/plain":
            plain.append(content)
        elif content_type == "text/html":
            html.append(content)
    text_body = "\n\n".join(plain).strip()
    html_body = "\n\n".join(html).strip()
    if not text_body and html_body:
        text_body = BeautifulSoup(html_body, "html.parser").get_text(" ", strip=True)
    header = lambda name: str(msg.get(name, "")).strip()
    sender = _addresses(header("From"))[:1]
    sent_at = None
    try:
        sent_at = parsedate_to_datetime(header("Date")) if header("Date") else None
    except (TypeError, ValueError, OverflowError):
        pass
    sender_name, sender_email = sender[0] if sender else ("", "")
    sender_domain = sender_email.rpartition("@")[2].lower() or None
    participants = []
    for role, header_name in (("from", "From"), ("to", "To"), ("cc", "Cc"), ("bcc", "Bcc"), ("reply-to", "Reply-To")):
        participants.extend({"role": role, "display_name": name, "email": email}
                            for name, email in _addresses(header(header_name)))
    return _remove_nuls({
        "sender_name": sender_name, "sender_email": sender_email, "sender_domain": sender_domain,
        "subject": header("Subject"), "rfc822_message_id": header("Message-ID") or None,
        "sent_at": sent_at, "body_text": text_body, "body_html": html_body,
        "participants": participants, "attachments": attachments,
        "links": _links(html_body, text_body), "unsubscribe": parse_unsubscribe(msg),
        "snippet": re.sub(r"\s+", " ", text_body)[:500],
    })
