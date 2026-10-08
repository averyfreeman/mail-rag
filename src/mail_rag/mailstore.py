"""Write original Gmail messages to a local Maildir archive.

The archive is part of Mail RAG's storage path. Dovecot is optional and can
serve this Maildir over IMAP when configured separately.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from .config import settings


def _maildir_flags(label_ids: set[str]) -> str:
    flags = []
    if "STARRED" in label_ids:
        flags.append("F")
    if "UNREAD" not in label_ids:
        flags.append("S")
    return "".join(flags)


def write_maildir(gmail_id: str, raw: bytes, label_ids: set[str]) -> str:
    """Atomically write the original RFC 822 bytes to the archive Maildir.

    Args:
        gmail_id: Stable message ID returned by Gmail.
        raw: Unmodified RFC 822 message bytes.
        label_ids: Gmail labels used to set Maildir read and star flags.

    Returns:
        The path to the archived message.
    """
    root = settings.archive_root / "Maildir"
    for dirname in ("cur", "new", "tmp"):
        (root / dirname).mkdir(parents=True, exist_ok=True)
    flags = _maildir_flags(label_ids)
    filename = f"g{gmail_id}:2,{flags}"
    target = root / "cur" / filename
    if target.exists():
        return str(target)
    fd, tmpname = tempfile.mkstemp(prefix="mail-rag-", dir=root / "tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmpname, 0o640)
        os.replace(tmpname, target)
        directory_fd = os.open(root / "cur", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(tmpname):
            os.unlink(tmpname)
    return str(target)


def refresh_flags(gmail_id: str, label_ids: set[str]) -> None:
    """Update a message's Maildir flags to match its current Gmail labels.

    Args:
        gmail_id: Stable message ID returned by Gmail.
        label_ids: Current Gmail labels for the message.
    """
    root = settings.archive_root / "Maildir"
    cur = root / "cur"
    cur.mkdir(parents=True, exist_ok=True)
    flags = _maildir_flags(label_ids)
    new_name = f"g{gmail_id}:2,{flags}"
    for folder in (cur, root / "new"):
        for path in folder.glob(f"g{gmail_id}*"):
            target = cur / new_name
            if path != target:
                os.replace(path, target)
            return
