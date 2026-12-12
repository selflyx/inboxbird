import os
import stat
import sys
from collections.abc import Iterator
from contextlib import closing
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

from inboxbird.config import Settings
from inboxbird.dashboard import _store_token, create_app, serve
from inboxbird.db import DB
from inboxbird.models import Draft, DraftStatus, Email, GuardrailResult, Tray, Triage

TOKEN = "test-dashboard-token"
AUTH = {"X-Inboxbird-Token": TOKEN}


def add_email(db: DB, eid: str, tray: Tray, urgency: int) -> None:
    db.upsert_email(Email(
        id=eid, account="you@inboxbird.example", folder="INBOX", uid=eid, message_id=f"<{eid}@inboxbird.example>",
        from_name="Nora Bell", from_addr="nora@studio.example", subject=f"Subject {eid}",
        date="2026-12-11T09:25:00+00:00", body_text="Can we review the café proposal? <b>Plain text</b>",
    ))
    db.set_triage(Triage(eid, tray, urgency, "Asks for a review.", ["Find a time to review."]))


@pytest.fixture
def inbox(tmp_path) -> tuple[Settings, int]:
    settings = Settings(home=tmp_path, link_allowlist=["studio.example"])
    settings.tone_profile_path.write_text("Max words: 95\nGreeting: Hey\n", encoding="utf-8")
    with closing(DB(settings.db_path)) as db:
        add_email(db, "urgent", Tray.NEEDS_REPLY, 2)
        add_email(db, "later", Tray.NEEDS_REPLY, 1)
        add_email(db, "noise", Tray.NOISE, 0)
        add_email(db, "archived", Tray.NEEDS_REPLY, 3)
        db.mark_archived("archived")
        draft_id = db.upsert_draft(Draft("urgent", "Hey Nora, Thursday works."))
        db.set_meta("demo", "1")
        db.set_meta("last_run", "2026-12-11T09:30:00+00:00")
    return settings, draft_id


@pytest.fixture
def client(inbox) -> Iterator[TestClient]:
    with TestClient(create_app(inbox[0], TOKEN), base_url="http://127.0.0.1:5566") as client:
        yield client


@pytest.fixture
def checks(monkeypatch) -> list[tuple]:
    calls = []
    drafter = ModuleType("inboxbird.drafter")

    def check_draft(body, original, *, max_words, link_allowlist):
        calls.append((body, original.id, max_words, link_allowlist))
        flags = ["Unfilled placeholder: [Name]"] if "[Name]" in body else []
        return GuardrailResult(not flags, flags)

    drafter.check_draft = check_draft
    monkeypatch.setitem(sys.modules, drafter.__name__, drafter)
    return calls


@pytest.mark.parametrize("path", ["/", "/api/summary", "/api/emails", "/api/audit", "/api/health"])
def test_auth_required(client, path):
    response = client.get(path)
    assert response.status_code == 401
    assert "detail" in response.json()
    assert response.headers["Cache-Control"] == "no-store"
    assert "X-Inboxbird-Token" not in response.headers


def test_bootstrap_cookie_and_protected_writes(client, inbox):
    response = client.get("/", params={"t": TOKEN}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["Location"] == "/"
    cookie = response.headers["Set-Cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    page = client.get("/")
    assert "Today" in page.text and TOKEN not in page.text
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]
    assert page.headers["Referrer-Policy"] == "no-referrer"
    assert client.get("/app.js").is_success and client.get("/app.css").is_success
    assert client.get("/web/").status_code == 404
    assert client.get("/openapi.json").status_code == 404

    path = f"/api/drafts/{inbox[1]}"
    assert client.put(path, json={"body": "No token header"}).status_code == 403
    assert client.put(
        path, json={"body": "Cross-origin write"}, headers=AUTH | {"Origin": "http://other.example"}
    ).status_code == 403


@pytest.mark.parametrize("host", ["not-local.example", "localhost.example", "127.0.0.2", "127.0.0.1@bad.example"])
def test_rejects_nonlocal_hosts_even_with_token(client, host):
    assert client.get("/api/summary", headers=AUTH | {"Host": host}).status_code == 400


def test_accepts_localhost_and_rejects_query_tokens_on_api(client):
    assert client.get("/api/summary", headers=AUTH | {"Host": "localhost:5566"}).status_code == 200
    assert client.get("/api/summary", params={"t": TOKEN}).status_code == 401
    assert client.get("/", params={"t": "❌"}).status_code == 401


def test_summary_tray_search_and_detail(client):
    summary = client.get("/api/summary", headers=AUTH).json()
    assert summary["headline"] == (
        "Inboxbird sorted 3 emails. 1 needs a reply today, and 1 draft is waiting for your OK."
    )
    assert summary["urgent"] == 1 and summary["demo"] is True
    assert summary["trays"] == {"NEEDS_REPLY": 2, "UPDATES_BILLS": 0, "PROMOS_NEWSLETTERS": 0, "NOISE": 1}
    assert summary["last_run"] == "2026-12-11T09:30:00+00:00"

    params = {"tray": "NEEDS_REPLY", "q": "CAFÉ"}
    rows = client.get("/api/emails", headers=AUTH, params=params).json()["emails"]
    assert [row["id"] for row in rows] == ["urgent", "later"]
    assert rows[0]["draft"]["status"] == "pending"
    assert "body_text" not in rows[0] and "body" not in rows[0]["draft"]
    assert client.get("/api/emails", params={"tray": "missing"}, headers=AUTH).status_code == 422

    detail = client.get("/api/emails/urgent", headers=AUTH).json()
    assert detail["max_words"] == 95
    assert detail["email"]["body_text"].endswith("<b>Plain text</b>")
    assert detail["triage"]["action_items"] == ["Find a time to review."]
    assert client.get("/api/emails/missing", headers=AUTH).status_code == 404


def test_edit_audits_without_storing_the_body(client, inbox, checks):
    path = f"/api/drafts/{inbox[1]}"
    response = client.put(path, headers=AUTH, json={"body": "Hi [Name]"})
    assert response.status_code == 200
    edit = response.json()
    assert edit["ok"] is False and edit["flags"] == ["Unfilled placeholder: [Name]"]
    assert edit["draft"]["status"] == "flagged"
    assert checks == [("Hi [Name]", "urgent", 95, ["studio.example"])]
    assert client.get("/api/summary", headers=AUTH).json()["drafts"]["flagged"] == 1
    events = client.get("/api/audit", headers=AUTH).json()["entries"]
    assert events[0]["actor"] == "dashboard"
    assert events[0]["detail"] == {"status": "flagged", "flag_count": 1}

    malformed = client.put(path, headers=AUTH, json={"body": {"secret": "do not echo me"}})
    assert malformed.status_code == 422 and "do not echo me" not in malformed.text


def test_demo_save_rechecks_and_is_idempotent(client, inbox, checks):
    path = f"/api/drafts/{inbox[1]}"
    with closing(DB(inbox[0].db_path)) as db:
        db.update_draft(inbox[1], body="Hi [Name]")
    response = client.post(path + "/save", headers=AUTH)
    assert response.status_code == 422
    assert response.json()["flags"] == ["Unfilled placeholder: [Name]"]

    body = "Hey Nora, Thursday works for me."
    assert client.put(path, headers=AUTH, json={"body": body}).json()["ok"] is True
    stale = client.post(path + "/save", headers=AUTH, json={"expected_body": "An earlier edit"})
    assert stale.status_code == 409 and "another tab" in stale.json()["detail"]
    saved = client.post(path + "/save", headers=AUTH, json={"expected_body": body}).json()
    assert saved["draft"]["status"] == "saved"
    assert saved["local"] and "sample data" in saved["message"]
    assert client.post(path + "/save", headers=AUTH).json() == saved
    assert client.put(path, headers=AUTH, json={"body": "change a saved draft"}).status_code == 409
    assert len(checks) == 3
    actions = [entry["action"] for entry in client.get("/api/audit", headers=AUTH).json()["entries"]]
    assert actions.count("save_draft") == 1


def test_archive_only_once_and_refresh_counts(client):
    path = "/api/emails/noise/archive"
    assert client.post(path, headers=AUTH).json()["local"] is True
    assert client.post(path, headers=AUTH).json()["archived"] is True
    assert client.get("/api/emails", params={"tray": "NOISE"}, headers=AUTH).json() == {"emails": []}
    assert client.get("/api/summary", headers=AUTH).json()["total"] == 2
    events = client.get("/api/audit", headers=AUTH).json()["entries"]
    assert [(event["action"], event["target"]) for event in events] == [("archive", "noise")]


def test_health_is_private_and_exposes_no_credentials(client):
    response = client.get("/api/health", headers=AUTH)
    assert response.json() == {"status": "ok", "demo": True, "mailbox_configured": False}
    assert response.headers["X-Inboxbird-Token"] == TOKEN
    assert TOKEN not in response.text


def test_real_mailbox_operations_use_contract_and_recover_from_mail_error(inbox, checks, monkeypatch):
    settings, draft_id = inbox
    settings = settings.model_copy(update={
        "imap_host": "imap.inboxbird.example", "imap_user": "you@inboxbird.example", "imap_password": "fake-secret"
    })
    with closing(DB(settings.db_path)) as db:
        db.set_meta("demo", "0")
    module = ModuleType("inboxbird.mail_client")
    calls = []

    class FakeMailError(Exception):
        pass

    class FakeMail:
        def __init__(self, actual_settings):
            assert actual_settings is settings

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def archive(self, original):
            calls.append(("archive", original.id))
            if calls.count(("archive", original.id)) == 1:
                raise FakeMailError("untrusted server response fake-secret")

    def save_to_mailbox(db, actual_id, mail):
        assert actual_id == draft_id and isinstance(mail, FakeMail)
        calls.append(("save", actual_id))
        return db.update_draft(actual_id, status=DraftStatus.SAVED, imap_folder="Drafts", imap_uid="41")

    module.MailClient, module.MailError = FakeMail, FakeMailError
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(sys.modules["inboxbird.drafter"], "save_to_mailbox", save_to_mailbox, raising=False)
    with TestClient(create_app(settings, TOKEN), base_url="http://localhost") as client:
        path = f"/api/drafts/{draft_id}/save"
        assert client.post(path, headers=AUTH).json()["draft"]["imap_uid"] == "41"
        assert client.post(path, headers=AUTH).json()["local"] is False
        path = "/api/emails/noise/archive"
        response = client.post(path, headers=AUTH)
        assert response.status_code == 502 and "fake-secret" not in response.text
        assert client.get("/api/emails/noise", headers=AUTH).json()["email"]["archived"] is False
        assert client.post(path, headers=AUTH).json()["local"] is False
    assert calls == [("save", draft_id), ("archive", "noise"), ("archive", "noise")]


def test_mailbox_save_requires_configuration(client, inbox):
    with closing(DB(inbox[0].db_path)) as db:
        db.set_meta("demo", "0")
    response = client.post(f"/api/drafts/{inbox[1]}/save", headers=AUTH)
    assert response.status_code == 409
    assert "Connect your mailbox" in response.json()["detail"]


def test_token_file_is_replaced_and_private(tmp_path):
    path = tmp_path / "dashboard.token"
    _store_token(path, "old")
    _store_token(path, "new")
    assert path.read_text() == "new"
    assert list(tmp_path.iterdir()) == [path]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("host", ["0.0.0.0", "::1", "localhost"])
def test_serve_rejects_noncontract_bind_addresses(inbox, host):
    with pytest.raises(ValueError, match="127.0.0.1"):
        serve(inbox[0], host=host)
