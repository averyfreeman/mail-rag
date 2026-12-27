from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

from mail_rag import web


class _FakeResult:
    def __init__(self, rows: list[Any]):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConn:
    def __init__(self):
        self.executed: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None):
        self.executed.append((sql, params))
        if "FROM mail_rag.accounts a" in sql:
            return _FakeResult([
                ("acc-1", "me@gmail.com", None, None, 60000, 142, "C_INBOX", True, "2026-12-18 09:00:00+00")
            ])
        if "FROM mail_rag.slack_connector_heartbeat" in sql:
            return _FakeResult([("running", "2026-12-18 09:05:00+00", None, 42)])
        if "FROM mail_rag.slack_snoozes" in sql:
            return _FakeResult([
                (7, "me@gmail.com", "alice@example.com", "Invoice", "2026-12-18 17:00:00+00")
            ])
        if "FROM mail_rag.slack_triage_events" in sql:
            return _FakeResult([
                ("2026-12-18 09:04:00+00", "me@gmail.com", "quick_button", "STOP", None, "ok", "Archived")
            ])
        return _FakeResult([])


def test_accounts_and_slack_dashboard_render(monkeypatch):
    conn = _FakeConn()

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(web, "connect", _fake_connect)
    monkeypatch.setattr(web, "has_token_for_account", lambda _email: True)

    client = TestClient(web.app, base_url="http://127.0.0.1:8787")

    r_accounts = client.get("/accounts")
    assert r_accounts.status_code == 200
    assert "me@gmail.com" in r_accounts.text
    assert "60,000" in r_accounts.text
    assert "C_INBOX" in r_accounts.text

    r_slack = client.get("/slack")
    assert r_slack.status_code == 200
    assert "running" in r_slack.text
    assert "Invoice" in r_slack.text
    assert "quick_button" in r_slack.text


def _enable_ui_token(monkeypatch, token: str = "local-secret"):
    from dataclasses import replace

    monkeypatch.setattr(web, "settings", replace(web.settings, ui_token=token))


def test_slack_route_post_accepts_same_origin_and_loopback_ports(monkeypatch):
    conn = _FakeConn()

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(web, "connect", _fake_connect)
    _enable_ui_token(monkeypatch)

    client = TestClient(web.app, base_url="http://127.0.0.1:8787")
    r_same = client.post(
        "/accounts/acc-1/slack-route",
        data={"token": "local-secret", "slack_channel_id": "C_INBOX", "enabled": "true"},
        headers={"origin": "http://127.0.0.1:8787"},
        follow_redirects=False,
    )
    assert r_same.status_code == 303

    forwarded = TestClient(web.app, base_url="http://localhost:49152")
    r_forwarded = forwarded.post(
        "/accounts/acc-1/slack-route",
        data={"token": "local-secret", "slack_channel_id": "C_INBOX", "enabled": "true"},
        headers={"origin": "http://localhost:49152"},
        follow_redirects=False,
    )
    assert r_forwarded.status_code == 303


def test_slack_route_post_rejects_foreign_origin(monkeypatch):
    conn = _FakeConn()

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(web, "connect", _fake_connect)
    _enable_ui_token(monkeypatch)

    client = TestClient(web.app, base_url="http://127.0.0.1:8787")
    r_foreign = client.post(
        "/accounts/acc-1/slack-route",
        data={"token": "local-secret", "slack_channel_id": "C_INBOX", "enabled": "true"},
        headers={"origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert r_foreign.status_code == 403
    assert "origin" in r_foreign.json()["detail"]


def test_slack_route_post_accepts_null_origin(monkeypatch):
    conn = _FakeConn()

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(web, "connect", _fake_connect)
    _enable_ui_token(monkeypatch)

    client = TestClient(web.app, base_url="http://127.0.0.1:8787")
    r_null = client.post(
        "/accounts/acc-1/slack-route",
        data={"token": "local-secret", "slack_channel_id": "C_INBOX", "enabled": "true"},
        headers={"origin": "null"},
        follow_redirects=False,
    )
    assert r_null.status_code == 303
