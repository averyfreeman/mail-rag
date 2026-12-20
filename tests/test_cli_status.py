from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from mail_rag import cli


class _Result:
    def __init__(self, rows: list[Any]):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    """Routes status queries to two accounts, newest account first only for the old bug."""

    def __init__(self):
        self._accounts = [
            {
                "email": "older@example.com",
                "last_sync_at": datetime(2026, 10, 8, 5, 52, 2),
                "last_full_sync_at": datetime(2026, 10, 8, 5, 52, 2),
                "sync_error": None,
                "learned": 1600,
                "in_progress": None,
                "messages": 100,
                "unread": 10,
                "inbox": 5,
                "senders": 4,
            },
            {
                "email": "newer@example.com",
                "last_sync_at": None,
                "last_full_sync_at": None,
                "sync_error": None,
                "learned": None,
                "in_progress": 123,
                "messages": 0,
                "unread": 0,
                "inbox": 0,
                "senders": 0,
            },
        ]

    def execute(self, sql: str, params: Any = None):
        s = " ".join(sql.split())
        if "FROM mail_rag.accounts a" in s and "count(m.id)" in s:
            return _Result([
                (
                    a["email"], a["last_sync_at"], a["last_full_sync_at"], a["sync_error"],
                    a["learned"], a["in_progress"], a["messages"], a["unread"],
                    a["inbox"], a["senders"],
                )
                for a in self._accounts
            ])
        if "FROM mail_rag.messages WHERE NOT is_deleted" in s and "count(*)" in s:
            return _Result([(100, 10, 5, 4)])
        if "FROM mail_rag.message_chunks" in s and "embedding IS NULL" in s:
            return _Result([(0,)])
        if "FROM mail_rag.message_chunks" in s:
            return _Result([(42,)])
        if "count(DISTINCT endpoint)" in s:
            return _Result([(7,)])
        if "FROM mail_rag.accounts" in s and "gmail_quota_units_per_minute" in s:
            a = self._accounts[0]
            return _Result([
                (a["email"], a["last_sync_at"], a["last_full_sync_at"], a["sync_error"],
                 a["learned"], a["in_progress"])
            ])
        if "FROM mail_rag.accounts" in s:
            return _Result([(self._accounts[0]["email"],)])
        return _Result([])


def test_status_lists_every_account(monkeypatch, capsys):
    conn = _FakeConn()

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(cli, "connect", _fake_connect)
    from dataclasses import replace
    monkeypatch.setattr(cli, "settings", replace(cli.settings, embedding_model="model-x"))

    cli._status()
    out = json.loads(capsys.readouterr().out)

    assert [a["account"] for a in out["accounts"]] == ["older@example.com", "newer@example.com"]
    newer = out["accounts"][1]
    assert newer["account"] == "newer@example.com"
    assert newer["messages"] == 0
    assert newer["initial_sync_in_progress"] is True
    older = out["accounts"][0]
    assert older["messages"] == 100
    assert older["unread"] == 10
    assert older["initial_sync_in_progress"] is False


def test_sync_accepts_account_flag(monkeypatch):
    import sys

    calls = []

    def fake_sync(*, reset_quota=False, email=None):
        calls.append((reset_quota, email))

    monkeypatch.setattr(cli.gmail, "sync", fake_sync)
    monkeypatch.setattr(sys, "argv", ["mail-rag", "sync", "--account", "newer@example.com"])

    cli.main()

    assert calls == [(False, "newer@example.com")]
