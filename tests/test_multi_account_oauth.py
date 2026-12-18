from __future__ import annotations

from pathlib import Path

import pytest

from mail_rag import gmail
from mail_rag.config import Settings


def test_token_path_for_account_normalizes_email(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(gmail, "settings", Settings(secrets_dir=tmp_path / "secrets"))
    assert gmail.token_path_for_account("Avery@Example.COM") == (
        tmp_path / "secrets" / "tokens" / "avery@example.com.json"
    )


def test_token_path_rejects_traversal(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(gmail, "settings", Settings(secrets_dir=tmp_path / "secrets"))
    with pytest.raises(ValueError):
        gmail.token_path_for_account("../evil@example.com")
    with pytest.raises(ValueError):
        gmail.token_path_for_account("not-an-email")


def test_resolve_token_file_prefers_per_account_then_legacy(monkeypatch, tmp_path: Path):
    secrets = tmp_path / "secrets"
    legacy = secrets / "google-token.json"
    per_account = secrets / "tokens" / "work@company.com.json"
    monkeypatch.setattr(
        gmail,
        "settings",
        Settings(secrets_dir=secrets, oauth_token_file=legacy),
    )

    # Falls back to legacy when per-account does not exist
    assert gmail.resolve_token_file("work@company.com") == legacy

    # Uses per-account token when present
    per_account.parent.mkdir(parents=True, exist_ok=True)
    per_account.write_text("{}", encoding="utf-8")
    assert gmail.resolve_token_file("work@company.com") == per_account
