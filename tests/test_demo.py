import re
from datetime import UTC, datetime, timedelta

from inboxbird.config import Settings
from inboxbird.db import DB, email_id
from inboxbird.demo import DEMO_ACCOUNT, demo_emails, demo_tone_profile, seed_demo
from inboxbird.models import Draft, DraftStatus, Tray, Triage
from inboxbird.tone_learner import read_max_words


def test_demo_content():
    messages = demo_emails()
    assert len(messages) == len({m.id for m in messages}) == len({m.body_text for m in messages}) == 25
    assert len({m.message_id for m in messages}) == len({m.uid for m in messages}) == 25
    assert sum("auto-submitted" in m.headers for m in messages) == 6
    assert sum("list-unsubscribe" in m.headers for m in messages) == 7
    for msg in messages:
        assert msg.account == DEMO_ACCOUNT and msg.to_addrs == [DEMO_ACCOUNT] and msg.from_addr.endswith(".example")
        assert msg.is_unread and msg.folder == "INBOX" and msg.id == email_id(DEMO_ACCOUNT, msg.message_id)
        assert 60 <= len(msg.body_text.split()) <= 200
        assert msg.snippet == " ".join(msg.body_text.split())[:160]
        for domain in re.findall(r"@([a-zA-Z0-9.-]+)", repr(msg)):
            assert domain.rstrip(".").endswith(".example")
    assert all(not m.headers for m in messages[:7] + messages[-5:])
    assert all("list-id" in m.headers for m in messages[13:20])


def test_demo_dates_are_recent_ordered_and_stable():
    current = datetime.now(UTC)
    messages = demo_emails()
    dates = [datetime.fromisoformat(m.date) for m in messages]
    assert dates == sorted(set(dates), reverse=True)
    assert all(current - timedelta(days=2) <= d <= current for d in dates)
    assert [m.id for m in messages] == [m.id for m in demo_emails()]


def test_seed_preserves_existing_work(tmp_path):
    settings = Settings(home=tmp_path)
    db = DB(settings.db_path)
    try:
        assert seed_demo(db, settings) == 25
        assert db.summary()["untriaged"] == 25 and db.get_meta("demo") == "1"
        profile = settings.tone_profile_path.read_text(encoding="utf-8")
        assert profile == demo_tone_profile() and read_max_words(profile, default=-1) > 0
        assert all(field in profile for field in ("Greeting:", "Sign-off:", "## Style rules", "## Examples"))
        message = db.untriaged()[0]
        db.set_triage(Triage(message.id, Tray.NEEDS_REPLY))
        draft_id = db.upsert_draft(Draft(message.id, "Edited reply.", DraftStatus.SAVED))
        db.mark_archived(message.id)
        assert seed_demo(db, settings) == 25
        assert len(db.search("", limit=100)) == 25 and db.summary()["untriaged"] == 24
        assert db.get_email(message.id).archived
        assert db.get_triage(message.id).tray == Tray.NEEDS_REPLY
        assert db.get_draft(draft_id).body == "Edited reply."
    finally:
        db.close()
