from inboxbird.db import DB, email_id
from inboxbird.models import Draft, DraftStatus, Email, Tray, Triage


def _email(n: int = 1, **kw) -> Email:
    base = dict(id=email_id("me@x.example", f"<m{n}@x.example>"), account="me@x.example", folder="INBOX",
                uid=str(n), message_id=f"<m{n}@x.example>", from_addr=f"p{n}@y.example",
                subject=f"Subject {n}", date=f"2026-12-1{n % 10}T09:00:00+00:00", body_text="hello")
    base.update(kw)
    return Email(**base)


def test_upsert_is_idempotent(tmp_path):
    db = DB(tmp_path / "t.db")
    e = _email()
    assert db.upsert_email(e) is True
    assert db.upsert_email(e) is False
    assert db.get_email(e.id).subject == "Subject 1"
    assert len(db.untriaged()) == 1


def test_triage_and_tray_listing(tmp_path):
    db = DB(tmp_path / "t.db")
    a, b = _email(1), _email(2)
    for e in (a, b):
        db.upsert_email(e)
    db.set_triage(Triage(a.id, Tray.NEEDS_REPLY, urgency=3, reason="Investor asks for a call"))
    db.set_triage(Triage(b.id, Tray.NOISE))
    rows = db.list_tray(Tray.NEEDS_REPLY)
    assert [r[0].id for r in rows] == [a.id]
    assert rows[0][1].urgency == 3
    s = db.summary()
    assert s["trays"]["NEEDS_REPLY"] == 1 and s["urgent"] == 1 and s["untriaged"] == 0
    db.mark_archived(b.id)
    assert db.summary()["trays"]["NOISE"] == 0


def test_one_draft_per_email_and_saved_is_frozen(tmp_path):
    db = DB(tmp_path / "t.db")
    e = _email()
    db.upsert_email(e)
    did = db.upsert_draft(Draft(e.id, "first"))
    assert db.upsert_draft(Draft(e.id, "second")) == did
    assert db.get_draft(did).body == "second"
    db.update_draft(did, status=DraftStatus.SAVED, imap_folder="Drafts", imap_uid="9")
    db.upsert_draft(Draft(e.id, "third"))
    assert db.get_draft(did).body == "second"


def test_summary_drafts_skip_archived_emails(tmp_path):
    db = DB(tmp_path / "t.db")
    kept, gone = _email(1), _email(2)
    for e in (kept, gone):
        db.upsert_email(e)
        db.set_triage(Triage(e.id, Tray.NEEDS_REPLY, urgency=2))
        db.upsert_draft(Draft(e.id, "reply"))
    db.mark_archived(gone.id)
    assert db.summary()["drafts"]["pending"] == 1


def test_audit_and_meta(tmp_path):
    db = DB(tmp_path / "t.db")
    db.audit("mcp", "update_draft", "1", {"words": 40})
    assert db.recent_audit()[0]["detail"] == {"words": 40}
    db.set_meta("last_run", "x")
    db.set_meta("last_run", "y")
    assert db.get_meta("last_run") == "y"
