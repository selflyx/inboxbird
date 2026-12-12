"""Cross-lane regressions for the shipped demo and mock provider."""

from dataclasses import replace

import pytest

from inboxbird.agent_runner import AgentRunner
from inboxbird.config import Settings
from inboxbird.demo import DEMO_REPLIES, demo_emails, demo_tone_profile
from inboxbird.drafter import check_draft, draft_reply
from inboxbird.models import Tray
from inboxbird.tone_learner import read_max_words
from inboxbird.triage import classify, heuristic_classify


@pytest.mark.parametrize(("subject", "body"), [
    ("Founder recognition nomination reserved for you", "Contact the editor."),
    ("Regional awards", "Your profile requires a processing fee."),
    ("Would you like a paid feature?", "We have a space next week."),
    ("Directory listing renewal", "Return this form today."),
    ("New opportunity", "Our paid listing comes with a badge."),
])
def test_pitch_detection_is_independent_of_message_identity(tmp_path, subject, body):
    email = replace(demo_emails()[0], id="random", uid="985", message_id="<new@pine.example>",
                    from_addr="editor@pine.example", subject=subject, body_text=body)
    result, = classify([email], AgentRunner("mock"), Settings(home=tmp_path))
    assert result.tray == Tray.NOISE
    assert email.from_name in result.reason


def test_nomination_alone_is_not_a_pitch(tmp_path):
    email = replace(demo_emails()[23], subject="Your award nomination",
                    body_text="Can we review your nomination on Monday?")
    result, = classify([email], AgentRunner("mock"), Settings(home=tmp_path))
    assert result.tray == Tray.NEEDS_REPLY


def test_demo_replies_match_the_ask_and_pass_review():
    profile = demo_tone_profile()
    limit = read_max_words(profile)
    runner = AgentRunner("mock")
    messages = demo_emails()[:7]
    expected = {
        "Nemi": ("pilot", "second team", "founder", "noon"),
        "Olin": ("hold the batch", "page 40", "hour"),
        "Veya": ("tuesday", "2:00", "2:40 pm eastern"),
        "Tavi": ("hide", "new workspaces", "two pilot workspaces", "friday"),
        "Maro": ("email this week", "scanner", "manifest"),
        "Sova": ("3 pm today", "active database", "recoverable backups", "early removal"),
        "Enna": ("slide six", "active teams", "individual seats", "noon", "“", "”"),
    }
    assert set(DEMO_REPLIES) == {m.message_id for m in messages}
    for message in messages:
        name = message.from_name.split()[0]
        body = draft_reply(message, profile, runner)
        assert body == DEMO_REPLIES[message.message_id]
        assert body.startswith(f"Hi {name},\n") and body.endswith("\nKit")
        assert all(term in body.lower() for term in expected[name])
        assert len(body.split()) < limit
        review = check_draft(body, message, max_words=limit, link_allowlist=[])
        assert review.ok and not review.flags


def test_mock_reply_uses_message_id_only():
    message = demo_emails()[2]
    runner = AgentRunner("mock")
    profile = demo_tone_profile()
    changed = replace(message, uid="other", id="different")
    assert draft_reply(changed, profile, runner) == DEMO_REPLIES[message.message_id]
    other = replace(message, message_id="<unrelated@pine.example>")
    generic = draft_reply(other, profile, runner)
    assert generic and generic not in DEMO_REPLIES.values()


def test_reasons_reflect_the_demo_messages(tmp_path):
    messages = demo_emails()
    rows = classify(messages, AgentRunner("mock"), Settings(home=tmp_path))
    reasons = [row.reason for row in rows]
    assert all(0 < len(reason) < 90 for reason in reasons)
    assert len(set(reasons)) == len(messages)
    assert [row.tray for row in rows] == (
        [Tray.NEEDS_REPLY] * 7 + [Tray.UPDATES_BILLS] * 6 + [Tray.PROMOS_NEWSLETTERS] * 7 + [Tray.NOISE] * 5
    )
    assert "handoff" in reasons[1] and rows[1].urgency == 3
    assert "Invoice from KilnCloud" in reasons[7]
    assert "Build failed" in reasons[9] and "export-worker" in reasons[9]
    assert "Calendar invite from Reedclock" in reasons[10] and "pilot handoff" in reasons[10]
    assert all("unsubscribe" in reason and m.from_name in reason for m, reason in zip(
        messages[13:20], reasons[13:20], strict=True
    ))


def test_long_automatic_reason_stays_on_one_line(tmp_path):
    email = replace(demo_emails()[7], subject="New result\n" + "detail " * 40)
    result = heuristic_classify(email, Settings(home=tmp_path))
    assert result.reason.startswith("Automated message from KilnCloud Billing")
    assert len(result.reason) < 90 and "\n" not in result.reason
