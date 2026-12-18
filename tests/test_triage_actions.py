from __future__ import annotations

import base64
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import pytest

from mail_rag import triage_actions


class _FakeCursor:
    def __init__(self, row: Any = None):
        self._row = row

    def fetchone(self):
        return self._row


class _FakeConn:
    def __init__(self, *, protected: bool = False):
        self.protected = protected
        self.queries: list[tuple[str, Any]] = []

    def execute(self, sql: str, params: Any = None):
        self.queries.append((sql, params))
        if "FROM mail_rag.sender_profiles" in sql:
            return _FakeCursor((self.protected,))
        return _FakeCursor(None)


def _mock_gmail_service():
    svc = MagicMock()
    svc.users().messages().modify().execute.return_value = {"id": "gm-1"}
    svc.users().settings().filters().create().execute.return_value = {"id": "flt-1"}
    svc.users().labels().list().execute.return_value = {
        "labels": [{"id": "Label_1", "name": "Existing"}]
    }
    svc.users().labels().create().execute.return_value = {
        "id": "Label_99",
        "name": "Receipts",
    }
    svc.users().messages().send().execute.return_value = {"id": "sent-1"}
    svc.reset_mock()
    return svc


def test_stop_sender_archives_and_filters(monkeypatch):
    conn = _FakeConn(protected=False)

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(triage_actions, "connect", _fake_connect)
    svc = _mock_gmail_service()

    res = triage_actions.stop_sender(
        account_id="acc-1",
        account_email="me@gmail.com",
        message_id="msg-1",
        gmail_id="gm-1",
        sender_email="news@shop.test",
        service=svc,
    )
    assert res["action"] == "stop"
    svc.users().messages().modify.assert_any_call(
        userId="me", id="gm-1", body={"removeLabelIds": ["INBOX"]}
    )
    svc.users().settings().filters().create.assert_any_call(
        userId="me",
        body={
            "criteria": {"from": "news@shop.test"},
            "action": {"removeLabelIds": ["INBOX"]},
        },
    )


def test_stop_sender_blocked_when_protected(monkeypatch):
    conn = _FakeConn(protected=True)

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(triage_actions, "connect", _fake_connect)
    svc = _mock_gmail_service()

    with pytest.raises(triage_actions.ProtectedSenderError):
        triage_actions.stop_sender(
            account_id="acc-1",
            account_email="me@gmail.com",
            message_id="msg-1",
            gmail_id="gm-1",
            sender_email="vip@bank.test",
            service=svc,
        )
    svc.users().messages().modify.assert_not_called()


def test_spam_sender_marks_spam_and_filters_to_trash(monkeypatch):
    conn = _FakeConn(protected=False)

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(triage_actions, "connect", _fake_connect)
    svc = _mock_gmail_service()

    res = triage_actions.spam_sender(
        account_id="acc-1",
        account_email="me@gmail.com",
        message_id="msg-1",
        gmail_id="gm-1",
        sender_email="scam@bad.test",
        service=svc,
    )
    assert res["action"] == "spam"
    svc.users().messages().modify.assert_any_call(
        userId="me",
        id="gm-1",
        body={"addLabelIds": ["SPAM"], "removeLabelIds": ["INBOX"]},
    )
    # Gmail filter actions cannot add SPAM; must use TRASH
    svc.users().settings().filters().create.assert_any_call(
        userId="me",
        body={
            "criteria": {"from": "scam@bad.test"},
            "action": {"addLabelIds": ["TRASH"], "removeLabelIds": ["INBOX"]},
        },
    )


def test_label_sender_creates_missing_label_and_filters(monkeypatch):
    conn = _FakeConn(protected=True)

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(triage_actions, "connect", _fake_connect)
    svc = _mock_gmail_service()

    res = triage_actions.label_sender(
        account_id="acc-1",
        account_email="me@gmail.com",
        message_id="msg-1",
        gmail_id="gm-1",
        sender_email="billing@acme.io",
        label_name="Receipts",
        service=svc,
    )
    assert res["label_id"] == "Label_99"
    svc.users().messages().modify.assert_any_call(
        userId="me",
        id="gm-1",
        body={"addLabelIds": ["Label_99"], "removeLabelIds": ["INBOX"]},
    )


def test_reply_to_message_sends_threaded_rfc2822(monkeypatch):
    conn = _FakeConn(protected=False)

    @contextmanager
    def _fake_connect():
        yield conn

    monkeypatch.setattr(triage_actions, "connect", _fake_connect)
    svc = _mock_gmail_service()

    res = triage_actions.reply_to_message(
        account_id="acc-1",
        account_email="me@gmail.com",
        message_id="msg-1",
        gmail_thread_id="th-7",
        sender_email="alice@example.com",
        subject="Q4 Budget",
        rfc822_message_id="<orig@example.com>",
        reply_body="Looks good, please go ahead.",
        service=svc,
    )
    assert res["sent_gmail_id"] == "sent-1"
    send_kwargs = svc.users().messages().send.call_args.kwargs
    assert send_kwargs["body"]["threadId"] == "th-7"
    raw = base64.urlsafe_b64decode(send_kwargs["body"]["raw"]).decode("utf-8")
    assert "Subject: Re: Q4 Budget" in raw
    assert "In-Reply-To: <orig@example.com>" in raw
    assert "Looks good, please go ahead." in raw
