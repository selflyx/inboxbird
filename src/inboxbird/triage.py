"""Classify trusted mail signals first and batch uncertain messages for the provider."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from email.utils import getaddresses, parseaddr
from importlib.resources import files

from .agent_runner import AgentRunner, _InvalidJSON
from .config import Settings
from .db import DB
from .models import Email, Tray, Triage

# Adapted from ai-email-triage (MIT), triage/config/rules.yaml
_TRANSACTION = re.compile(
    r"\b(?:invoices?|receipts?|payments?|payouts?|statements?|billing|renewal|remittance|"
    r"usage|subscription|contract signed|confirmations?|signed|due)\b", re.I,
)
_NOTIFICATION = re.compile(
    r"\b(?:alert|failed|succeeded|workflow|build|deployment|usage|incident|"
    r"notification|status|budget|calendar|invitation|invite)\b", re.I,
)
_SYSTEM_DOMAINS = (
    "amazonaws.com", "amazon.com", "cloud.google.com", "accounts.google.com", "github.com", "gitlab.com",
    "vercel.com", "circleci.com", "buildkite.com", "travis-ci.com", "travis-ci.org", "stripe.com", "docusign.net",
)
_SYSTEM_ROLE = re.compile(
    r"no[._-]?reply|do[._-]?not[._-]?reply|mailer[._-]?daemon|postmaster|bounce|notifications?|alerts?|dmarc"
)
_SERVICE_ROLE = re.compile(r"(?:billing|receipts?|invoices|calendar|updates|payouts?|payments?|contracts?)(?:[+.-].*)?")
_SYSTEM_SUBJECT = re.compile(
    r"\b(?:security alert|sign[ ‐‑-]?in|new login|two[ ‐‑-]factor|2fa|security key|"
    r"verification (?:(?:is |was )?(?:past due|required)|code)|"
    r"password (?:was |has been )?(?:reset|changed)|account (?:was |has been )?recovered|"
    r"new notifications? since|events? happening)\b|\breport domain\s*:", re.I,
)
_CI_FAILURE = re.compile(r"\b(?:run|build) failed\b", re.I)
_REPOSITORY = re.compile(r"(?<![\w./-])([\w.-]+(?:/[\w.-]+)+)(?![\w./-])")
_MARKETING = re.compile(r"\b(?:offers?|digest|new content|sale|newsletter|discounts?|deals?)\b", re.I)
_DEMO_SYSTEM = re.compile(
    r"\b(?:aws|stripe|github actions|vercel|calendar|docusign|cloud billing|"
    r"ci build|metered usage|e-signature)\b", re.I,
)
_CALENDAR = re.compile(r"^(?:invitation|updated invitation|accepted|declined|tentative|canceled|cancelled):", re.I)


def _short(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) < 90 else line[:88].rstrip() + "…"


def _sender(email: Email) -> str:
    return email.from_name.strip() or email.from_addr.strip() or "unknown sender"


def _update_reason(email: Email, *, calendar: bool = False, automatic: bool = False) -> str:
    sender = _sender(email)
    subject = email.subject.strip()
    if calendar:
        event = _CALENDAR.sub("", subject).strip()
        kind = "Calendar invite" if re.match(r"^(?:updated )?invitation:", subject, re.I) else "Calendar update"
        return _short(f"{kind} from {sender}: {event}" if event else f"{kind} from {sender}")
    if transaction := re.search(r"\b(?:invoice|receipt|payout|payment|statement)\b", subject, re.I):
        return _short(f"{transaction[0].capitalize()} from {sender}")
    if re.match(r"^(?:usage alert|contract signed):", subject, re.I):
        return _short(subject)
    kind = "Automated message" if automatic else "Service update"
    return _short(f"{kind} from {sender}: {subject}" if subject else f"{kind} from {sender}")


def _automated_address(address: str) -> bool:
    local, _, domain = address.casefold().rpartition("@")
    if local == "ci" or _SYSTEM_ROLE.search(local):
        return True
    return any(domain == host or domain.endswith("." + host) for host in _SYSTEM_DOMAINS)


def _system_notice(subject: str) -> bool:
    # A direct request about a security feature can still be genuine correspondence.
    if re.match(r"^(?:re:\s*)?(?:can|could|would|will|should|how|why|when|where|what)\b", subject, re.I):
        return False
    return bool(_SYSTEM_SUBJECT.search(subject))


def is_automated(email: Email) -> bool:
    """Check every reply destination and the original sender, even for VIP or previously sorted mail."""
    headers = {key.lower(): value for key, value in email.headers.items()}
    submitted = headers.get("auto-submitted", "").partition(";")[0].strip().lower()
    if submitted and submitted != "no":
        return True
    for field in (headers.get("reply-to"), email.from_addr):
        if field and any(_automated_address(addr) for _, addr in getaddresses([field])):
            return True
    # Older inboxes may contain pending security notices from ordinary support addresses.
    subject = " ".join(email.subject.split())
    return _system_notice(subject) or bool(_CI_FAILURE.search(subject))


def heuristic_classify(email: Email, settings: Settings) -> Triage | None:
    sender = parseaddr(email.from_addr)[1].lower()
    local, _, domain = sender.rpartition("@")
    for entry in settings.vip_senders:
        vip = entry.strip().lower()
        if (vip and vip == sender) or (vip.startswith("@") and vip[1:] == domain and domain):
            return Triage(email.id, Tray.NEEDS_REPLY, 2, _short(f"VIP sender: {_sender(email)}"))

    # Adapted from MailForge (MIT-0), src/mailforge/mail/header_facts.py
    headers = {key.lower(): value.strip().lower() for key, value in email.headers.items()}
    subject = " ".join(email.subject.split())
    if _CI_FAILURE.search(subject):
        repo = _REPOSITORY.search(subject)
        reason = f"CI failed: {repo[1]}" if repo else f"CI failed: {_sender(email)} · {subject}"
        return Triage(email.id, Tray.UPDATES_BILLS, 1, _short(reason))
    if _system_notice(subject):
        return Triage(email.id, Tray.UPDATES_BILLS, reason=_short(f"{subject} — {_sender(email)}"))
    if _CALENDAR.match(subject) or "text/calendar" in headers.get("content-type", ""):
        return Triage(email.id, Tray.UPDATES_BILLS, reason=_update_reason(email, calendar=True))

    # Service notifications can carry the same list headers as newsletters.
    marketing = headers.get("list-unsubscribe") and _MARKETING.search(subject)
    if is_automated(email):
        if not marketing or _REPOSITORY.search(subject):
            return Triage(email.id, Tray.UPDATES_BILLS, reason=_update_reason(email, automatic=True))
    elif _SERVICE_ROLE.fullmatch(local) and (_TRANSACTION.search(subject) or _NOTIFICATION.search(subject)):
        return Triage(email.id, Tray.UPDATES_BILLS, reason=_update_reason(email))

    precedence = headers.get("precedence", "").split(";", 1)[0].strip()
    if headers.get("list-unsubscribe"):
        signal = "Newsletter with an unsubscribe link"
    elif headers.get("list-id"):
        signal = "Mailing list (List-ID)"
    elif precedence in {"bulk", "list"}:
        signal = f"Mail marked {precedence}"
    else:
        signal = ""
    if signal:
        return Triage(email.id, Tray.PROMOS_NEWSLETTERS, reason=_short(f"{signal} from {_sender(email)}"))

    return None


def _template(name: str) -> str:
    return files("inboxbird").joinpath("prompts").joinpath(name).read_text(encoding="utf-8")


def _prompt_email(email: Email) -> str:
    # JSON quoting plus escaped angle brackets prevent a field from introducing another prompt block.
    data = {
        "id": email.id,
        "message_id": email.message_id,
        "from_addr": email.from_addr,
        "from_name": email.from_name,
        "date": email.date,
        "in_reply_to": email.in_reply_to,
        "subject": email.subject,
        "body_text": email.body_text or email.snippet,
        "headers": email.headers,
    }
    record = json.dumps(data, ensure_ascii=True).replace("<", r"\u003c").replace(">", r"\u003e")
    eid = email.id.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    return f'<email id="{eid}">\n{record}\n</email>'


def build_classify_prompt(emails: list[Email], settings: Settings) -> str:
    # Adapted from jevmail (MIT), src/lib/classify.ts
    return _template("classify.md").format(emails="\n\n".join(map(_prompt_email, emails)))


def _result(eid: str, value: dict, source: str) -> Triage:
    try:
        tray = Tray(value.get("tray"))
    except (TypeError, ValueError):
        return Triage(eid, Tray.NEEDS_REPLY, 1, "Could not classify; showing it to you", source=source)
    urgency = value.get("urgency")
    if type(urgency) is not int or not 0 <= urgency <= 3:
        urgency = 1 if tray == Tray.NEEDS_REPLY else 0
    reason = value.get("reason")
    items = value.get("action_items")
    return Triage(
        eid, tray, urgency,
        _short(reason) if isinstance(reason, str) else "",
        [item.strip() for item in items if isinstance(item, str) and item.strip()] if isinstance(items, list) else [],
        source,
    )


# Adapted from ai-email-triage (MIT), triage/core/heuristics.py and triage/core/pipeline.py
def _classify(emails: list[Email], runner: AgentRunner, settings: Settings) -> tuple[list[Triage], int]:
    resolved = {}
    uncertain = []
    for email in emails:
        triage = heuristic_classify(email, settings)
        if triage is None:
            uncertain.append(email)
        else:
            resolved[email.id] = triage

    batch_size = max(1, settings.agent_batch_size)
    calls = 0
    for start in range(0, len(uncertain), batch_size):
        batch = uncertain[start:start + batch_size]
        calls += 1
        try:
            answer = runner.ask_json(build_classify_prompt(batch, settings))
        except _InvalidJSON:
            answer = []
        by_id: dict[str, dict] = {}
        duplicates = set()
        if isinstance(answer, list):
            for row in answer:
                if isinstance(row, dict) and isinstance(eid := row.get("id"), str):
                    if eid in by_id:
                        duplicates.add(eid)
                    by_id[eid] = row
        for email in batch:
            value = {} if email.id in duplicates else by_id.get(email.id, {})
            resolved[email.id] = _result(email.id, value, runner.provider)
    return [resolved[email.id] for email in emails], calls


def classify(emails: list[Email], runner: AgentRunner, settings: Settings) -> list[Triage]:
    return _classify(emails, runner, settings)[0]


def run_triage(db: DB, runner: AgentRunner, settings: Settings) -> dict:
    triages, calls = _classify(db.untriaged(), runner, settings)
    by_tray = {tray.value: 0 for tray in Tray}
    for triage in triages:
        db.set_triage(triage)
        by_tray[triage.tray.value] += 1
    return {"triaged": len(triages), "by_tray": by_tray, "agent_calls": calls}


def _pitch_signal(text: str) -> str:
    if re.search(r"\bdirectory (?:listing |entry )?renewal\b|\brenew your directory listing\b", text):
        return "Directory renewal pitch"
    if re.search(r"\bpaid (?:directory )?(?:listing|feature|placement)\b", text):
        return "Paid placement offer"
    if re.search(r"\b(?:awards?|nominations?|nominated|recognition|folio)\b", text) and re.search(
        r"\b(?:reserved for you|processing (?:fee|payment)|payment before publication|"
        r"publication fee|claim your (?:award|spot)|nomination offer|award offer|pay to publish)\b", text,
    ):
        return "Award or nomination pitch"
    if re.search(r"\b(?:seo|backlinks?|guaranteed rankings?|organic ranking)\b", text):
        return "Search ranking pitch"
    if re.search(r"\b(?:lead gen(?:eration)?|qualified meetings|book more calls|prospecting service)\b", text):
        return "Sales prospecting pitch"
    if re.search(r"\b(?:guest posts?|sponsored placements?)\b", text):
        return "Guest post or sponsored link pitch"
    if re.search(r"\b(?:cold pitch|buy followers|verify (?:your )?(?:password|credentials)|"
                 r"gift cards?|wire transfer|avoid suspension)\b", text):
        return "Suspicious solicitation"
    return ""


def _mock_classify(email: Email) -> Triage:
    from .demo import DEMO_REASONS

    subject = email.subject.lower()
    body = email.body_text.lower()
    heuristic = heuristic_classify(email, Settings(home="."))
    if heuristic:
        return heuristic

    sender = _sender(email)
    topic = email.subject.strip() or sender
    signal = _pitch_signal(f"{subject}\n{body}")
    if signal:
        return Triage(email.id, Tray.NOISE, reason=_short(f"{signal} from {sender}"))
    if _TRANSACTION.search(subject) and re.search(
        r"\b(?:overdue|urgent|immediately|bank details|past due|overpayment|outstanding|click here to pay)\b", body,
    ):
        return Triage(email.id, Tray.NOISE, reason=_short(f"Payment pressure from {sender}"))
    if re.search(r"\b(?:newsletter|digest|roundup|discount|webinar|edition|limited offer|unsubscribe)\b", subject):
        return Triage(email.id, Tray.PROMOS_NEWSLETTERS, reason=_short(f"Newsletter or offer: {topic}"))
    if (
        (_DEMO_SYSTEM.search(subject) and (_TRANSACTION.search(subject) or _NOTIFICATION.search(subject)))
        or re.search(r"\b(?:invoice|receipt|payout|contract (?:was )?signed|status update|calendar invite)\b", subject)
    ):
        return Triage(email.id, Tray.UPDATES_BILLS, reason=_update_reason(email))
    demo_reason = DEMO_REASONS.get(email.message_id)
    if re.search(
        r"\b(?:urgent|escalation|blocked|production outage|customer bug|critical|paused the (?:\w+ ){0,3}handoff)\b",
        subject + " " + body,
    ):
        items = [] if demo_reason else ["Confirm impact and agree on the next update."]
        return Triage(email.id, Tray.NEEDS_REPLY, 3, demo_reason or _short(f"Urgent request: {topic}"), items)
    if re.search(
        r"\b(?:intro(?:duction)?|investor|interview|security questionnaire|board (?:deck|pack)|"
        r"review|sign[- ]off|follow[- ]up|decision|availability|question|candidate)\b", subject,
    ) or "?" in body or re.search(r"\b(?:please|let me know|would love|looking forward)\b", body):
        return Triage(email.id, Tray.NEEDS_REPLY, 2, demo_reason or _short(f"Reply requested: {topic}"))
    return Triage(email.id, Tray.UPDATES_BILLS, reason=_short(f"No reply requested: {topic}"))


def _mock_answer(prompt: str) -> str:
    first_line = prompt.split("\n", 1)[0].strip()
    if first_line == "### inboxbird-task: tone":
        return (
            "Max words: 100\nGreeting: Hi\nSign-off: Thanks\n\n"
            "## Style rules\n- Keep the reply brief and direct.\n- End with one practical next step.\n\n"
            "## Examples\n- That works for me. Shall we use the usual time?\n"
            "- I can review it today. Which section needs the most attention?"
        )
    records = re.findall(r'<email id="[^"]*">\n([^\n]+)\n</email>', prompt)
    emails = [Email(account="", folder="", uid="", **json.loads(row)) for row in records]
    if first_line == "### inboxbird-task: classify":
        rows = []
        for email in emails:
            row = asdict(_mock_classify(email))
            row["id"] = row.pop("email_id")
            row.pop("source")
            rows.append(row)
        return json.dumps(rows)
    if first_line == "### inboxbird-task: draft" and emails:
        from .drafter import _mock_reply

        profile = re.search(r"<tone-profile>\n(.*?)\n</tone-profile>", prompt, re.S)
        return _mock_reply(emails[0], profile[1] if profile else "")
    return ""
