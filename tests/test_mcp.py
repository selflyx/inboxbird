import asyncio
import json
import os
import sys
from contextlib import closing
from types import ModuleType, SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from inboxbird.config import Settings
from inboxbird.db import DB
from inboxbird.mcp_server import create_server
from inboxbird.models import Draft, DraftStatus, Email, GuardrailResult, Tray, Triage


def _result(result):
    if isinstance(result, tuple):
        return result[1]
    structured = getattr(result, "structured_content", getattr(result, "structuredContent", None))
    if structured is not None:
        return structured
    return json.loads(getattr(result, "content", result)[0].text)


async def call_mcp_stdio(home, tool):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "inboxbird", "mcp", "--home", str(home)], cwd=home,
        env={"PYTHONPATH": os.environ.get("PYTHONPATH", "")},
    )
    async with asyncio.timeout(10), stdio_client(params) as streams, ClientSession(*streams) as session:
        initialized = await session.initialize()
        if "instructions" in type(initialized).model_fields:
            assert initialized.instructions and "inbox_summary" in initialized.instructions
        tools = (await session.list_tools()).tools
        assert len(tools) == 7
        result = await session.call_tool(tool, {})
        assert not getattr(result, "is_error", getattr(result, "isError", False))
        return _result(result)


def _call(server, name, **arguments):
    return _result(asyncio.run(server.call_tool(name, arguments)))


def _email(eid, subject):
    return Email(
        eid, "owner@inboxbird.example", "INBOX", eid, f"<{eid}@mail.example>", "lee@team.example",
        subject, "2026-01-01", body_text="Can we meet tomorrow morning?",
    )


@pytest.fixture
def inbox(tmp_path):
    settings = Settings(home=tmp_path)
    with closing(DB(settings.db_path)) as db:
        db.upsert_email(_email("reply", "Tomorrow's meeting"))
        db.upsert_email(_email("noise", "A cold pitch"))
        db.set_triage(Triage("reply", Tray.NEEDS_REPLY, 3, "They proposed a meeting"))
        db.set_triage(Triage("noise", Tray.NOISE))
        db.set_meta("last_run", "2026-01-01T10:00:00+00:00")
        draft_id = db.upsert_draft(Draft("reply", "Morning works for me."))
    return settings, draft_id


def test_summary_over_real_mcp_stdio(inbox):
    settings, _ = inbox
    result = asyncio.run(call_mcp_stdio(settings.home, "inbox_summary"))
    assert result["trays"] == {"NEEDS_REPLY": 1, "NOISE": 1, "UPDATES_BILLS": 0, "PROMOS_NEWSLETTERS": 0}
    assert result["last_run"] == "2026-01-01T10:00:00+00:00"
    assert result["urgent"] == [{
        "id": "reply", "from": "lee@team.example", "subject": "Tomorrow's meeting",
        "reason": "They proposed a meeting", "has_draft": True,
    }]
    with closing(DB(settings.db_path)) as db:
        logged = db.recent_audit()
        assert [(entry["actor"], entry["action"]) for entry in logged] == [("mcp", "inbox_summary")]


def test_search_list_and_read_tools_are_audited(inbox):
    settings, draft_id = inbox
    server = create_server(settings)
    item = _call(server, "search_inbox", query="meeting")["emails"][0]
    assert item["id"] == "reply"
    assert _call(server, "search_inbox", query="", limit=-1)["ok"] is False
    assert _call(server, "get_email", email_id="unknown")["ok"] is False
    email = _call(server, "get_email", email_id=item["id"])
    assert email["email"]["body_text"] == "Can we meet tomorrow morning?"
    assert email["triage"]["tray"] == "NEEDS_REPLY"
    assert email["draft"]["id"] == draft_id
    draft = _call(server, "list_drafts")["drafts"][0]
    assert draft["subject"] == "Tomorrow's meeting"
    assert draft["from"] == "lee@team.example"
    assert draft["flags"] == []
    with closing(DB(settings.db_path)) as db:
        assert [entry["action"] for entry in reversed(db.recent_audit())] == [
            "search_inbox", "search_inbox", "get_email", "get_email", "list_drafts",
        ]


def test_archive_previews_then_moves_noise_locally(inbox):
    settings, _ = inbox
    server = create_server(settings)
    requested = _call(server, "archive_noise")
    assert requested["emails"][0]["id"] == "noise"
    assert requested["archived"] == 0
    with closing(DB(settings.db_path)) as db:
        assert not db.get_email("noise").archived
    assert _call(server, "archive_noise", dry_run=False) == {"dry_run": False, "archived": 1, "local_only": True}
    with closing(DB(settings.db_path)) as db:
        assert db.get_email("noise").archived
        assert not db.get_email("reply").archived
        assert [entry["detail"] for entry in db.recent_audit()] == [{"dry_run": False}, {"dry_run": True}]


@pytest.fixture
def fake_mail_and_drafter(monkeypatch):
    state = SimpleNamespace(logins=0, saved=[], archived=[], checks=[])

    class FakeMailClient:
        def __init__(self, settings):
            self.settings = settings

        def __enter__(self):
            state.logins += 1
            return self

        def __exit__(self, *exc):
            return False

        def archive(self, email):
            state.archived.append(email.id)

        def save_draft(self, original, body):
            state.saved.append((original.id, body))
            return ("Drafts", "123")

    def check_draft(body, original, *, max_words, link_allowlist):
        state.checks.append((body, original.id, max_words, link_allowlist))
        flags = ["Unfilled placeholder"] if "[Name]" in body else []
        return GuardrailResult(ok=not flags, flags=flags)

    def save_to_mailbox(db, draft_id, mail):
        draft = db.get_draft(draft_id)
        email = db.get_email(draft.email_id)
        result = check_draft(draft.body, email, max_words=150, link_allowlist=[])
        if not result.ok:
            raise ValueError(", ".join(result.flags))
        folder, uid = mail.save_draft(email, draft.body)
        return db.update_draft(draft_id, status=DraftStatus.SAVED, imap_folder=folder, imap_uid=uid)

    modules = {
        "drafter": {"check_draft": check_draft, "save_to_mailbox": save_to_mailbox},
        "tone_learner": {"read_max_words": lambda profile: int(profile.split(": ")[1]) if profile else 150},
        "mail_client": {"MailClient": FakeMailClient, "MailError": RuntimeError},
    }
    for name, methods in modules.items():
        mod = ModuleType(f"inboxbird.{name}")
        vars(mod).update(methods)
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
    return state


def test_draft_checks_edit_save_freeze_and_archive_on_real_client(inbox, fake_mail_and_drafter):
    settings, draft_id = inbox
    state = fake_mail_and_drafter
    settings.imap_host = "imap.inboxbird.example"
    settings.imap_user = "owner@inboxbird.example"
    settings.imap_password = "test-password"
    settings.tone_profile_path.write_text("Max words: 80")
    server = create_server(settings)

    flagged = _call(server, "update_draft", draft_id=draft_id, body="Hi [Name]")
    assert flagged["status"] == "flagged"
    assert flagged["flags"] == ["Unfilled placeholder"]
    assert state.checks[0] == ("Hi [Name]", "reply", 80, ["inboxbird.example"])
    denied = _call(server, "save_draft_to_mailbox", draft_id=draft_id)
    assert denied["ok"] is False
    assert "placeholder" in denied["error"]
    assert not state.saved

    assert _call(server, "update_draft", draft_id=draft_id, body="Hi Lee, 10 works.")["status"] == "pending"
    for _ in range(2):
        saved = _call(server, "save_draft_to_mailbox", draft_id=draft_id)
        assert saved["draft"]["status"] == "saved"
        assert saved["draft"]["imap_folder"] == "Drafts"
    assert state.saved == [("reply", "Hi Lee, 10 works.")]
    assert _call(server, "update_draft", draft_id=draft_id, body="Edit")["ok"] is False

    assert _call(server, "archive_noise", dry_run=False)["archived"] == 1
    assert state.archived == ["noise"]
    with closing(DB(settings.db_path)) as db:
        assert db.get_draft(draft_id).body == "Hi Lee, 10 works."
        assert db.get_email("noise").archived
        assert len(db.recent_audit()) == 7


def test_demo_and_unconfigured_mailbox_do_not_append_drafts(inbox, fake_mail_and_drafter):
    settings, draft_id = inbox
    server = create_server(settings)
    assert "No real mailbox" in _call(server, "save_draft_to_mailbox", draft_id=draft_id)["error"]
    settings.imap_host = "imap.inboxbird.example"
    settings.imap_user = "owner@inboxbird.example"
    settings.imap_password = "test-password"
    with closing(DB(settings.db_path)) as db:
        db.set_meta("demo", "1")
    assert "No real mailbox" in _call(server, "save_draft_to_mailbox", draft_id=draft_id)["error"]
    assert _call(server, "archive_noise", dry_run=False)["local_only"] is True
    assert fake_mail_and_drafter.logins == 0
