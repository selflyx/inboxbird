"""Draft locally, check deterministic guardrails, and append clean drafts to the mailbox."""

from __future__ import annotations

import ipaddress
import re
import threading
from collections.abc import Iterator
from email.utils import parseaddr
from urllib.parse import urlsplit

from .agent_runner import AgentRunner
from .config import Settings
from .db import DB
from .models import Draft, DraftStatus, Email, GuardrailResult, Tray
from .triage import _prompt_email, _template, is_automated

_NO_REPLY = "Reply address does not accept mail"
_FIELD = (
    r"(?i:(?:(?:your|sender|recipient|customer|client|first|last|full|contact)[ _-]+)*"
    r"(?:name|company(?:[ _-]+name)?|email(?:[ _-]+address)?|address|date|time|"
    r"phone(?:[ _-]+number)?|link|url|signature|title|details|amount|subject|location))"
)
PLACEHOLDER_PATTERNS: list[str] = [
    rf"\[\s*(?:{_FIELD}|(?i:insert|add|enter)\s+[^\]\n]+)\s*\]",
    rf"<\s*(?:{_FIELD}|(?i:insert|add|enter)\s+[^>\n]+)\s*>",
    r"\{\{[\s\S]*?\}\}|\$\{[^}\n]+\}",
    rf"(?<!\{{)\{{\s*{_FIELD}\s*\}}(?!\}})",
    r"\b(?:TBD|TODO|XXX|INSERT_[A-Z0-9_]*|lorem(?:\s+ipsum)?)\b",
]
_PLACEHOLDER = re.compile("|".join(f"(?:{pattern})" for pattern in PLACEHOLDER_PATTERNS), re.I)
_LINK = re.compile(
    r"""(?P<url>(?<![\w+.-])(?:https?://|ftp://|(?<!:)//|mailto:)[^\s<>"'\x60]+)"""
    r"|(?<![\w@./%-])(?P<bare>(?:[\w-]{1,63}\.)+(?:[^\W\d_]{2,63}|xn--[\w-]+)"
    r"""(?::[0-9]+)?(?:[/?#][^\s<>"'\x60]+)?)(?![\w-]|\.[\w-])"""
    r"|(?<![\w@./%-])(?P<ipv4>(?:[0-9]{1,3}\.){3}[0-9]{1,3})(?![\w.-])",
    re.I,
)
_ATTACHMENT_CLAIM = re.compile(
    r"\b(?:(?:i|we)(?:['’]ve| have)?\s+(?:just\s+|already\s+)?(?:attached|enclosed|sent)\b|"
    r"(?:please\s+)?(?:see|find)\s+(?:the\s+)?(?:attached|enclosed)\b|"
    r"(?:is|are)\s+(?:now\s+)?attached\b|attached\s+(?:is|are)\b)", re.I,
)
_ATTACHMENT_CONTEXT = re.compile(
    r"\b(?:attachments?|attached|enclosed|enclosures?|"
    r"send\s+(?:me|us)\s+(?:the|a|your)\s+(?:file|document|pdf|spreadsheet))\b", re.I,
)
_WORD = re.compile(r"\b[^\W_]+(?:['’-][^\W_]+)*\b")
_DRAFT_LOCK = threading.Lock()
_DEFAULT_MAX_WORDS = 150


def _domain(value: str) -> str:
    host = value.strip().rstrip(".").casefold()
    try:
        return ipaddress.ip_address(host).compressed
    except ValueError:
        try:
            return host.encode("idna").decode("ascii")
        except UnicodeError:
            return ""


def _link_domain(value: str) -> str:
    target = value.rstrip(".,;:!?)\x60}")
    if target.lower().startswith("mailto:"):
        return _address_domain(target[7:].split("?", 1)[0])
    if "://" not in target and not target.startswith("//"):
        target = f"//{target}"
    try:
        host = urlsplit(target.replace("\\", "/")).hostname
    except ValueError:
        return ""
    return _domain(host or "")


def _address_domain(value: str) -> str:
    return _domain(parseaddr(value)[1].rpartition("@")[2])


def _links(text: str) -> Iterator[tuple[str, str]]:
    for match in _LINK.finditer(text):
        raw = match[0]
        # Retain the closing bracket of an IPv6 literal, but strip Markdown wrappers.
        if "[" not in raw:
            raw = raw.rstrip("]")
        host = _link_domain(raw)
        if match["ipv4"] is not None:
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                continue
        if host or match["url"] is not None:
            yield raw, host


def _allowed_domain(host: str, allowed: set[str]) -> bool:
    if not host:
        return False
    if host in allowed:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return any(host.endswith(f".{domain}") for domain in allowed)
    return False


def _quote_text(value: str) -> str:
    return " ".join(re.sub(r"(?m)^\s*(?:>\s*)+", "", value).casefold().split())


def _repeats_original(body: str, original: str) -> bool:
    quote = _quote_text(original)
    if not quote:
        return False
    full_reply = _quote_text(body)
    if full_reply == quote:
        return True
    quoted_lines = _quote_text("\n".join(line for line in body.splitlines() if line.lstrip().startswith(">")))
    full_quote = re.compile(rf"(?<!\w){re.escape(quote)}(?!\w)")
    if full_quote.search(quoted_lines):
        return True
    return len(_WORD.findall(quote)) >= 8 and full_quote.search(full_reply) is not None


# Adapted from claude-email (MIT), hooks/pre-send-check.sh and email/SKILL.md
def check_draft(body: str, original: Email, *, max_words: int, link_allowlist: list[str]) -> GuardrailResult:
    flags = [_NO_REPLY] if is_automated(original) else []
    if not body.strip():
        return GuardrailResult(False, [*flags, "Draft is empty."])

    flags.extend(
        f"Unfilled placeholder: {value}"
        for value in dict.fromkeys(match[0] for match in _PLACEHOLDER.finditer(body))
    )
    original_text = f"{original.subject}\n{original.body_text or original.snippet}"
    allowed = {
        _address_domain(original.account),
        _address_domain(original.from_addr),
        *(_link_domain(value.strip().lstrip("*.")) for value in link_allowlist),
        *(host for _, host in _links(original_text)),
    } - {""}
    unexpected: dict[str, None] = {}
    for raw, host in _links(body):
        if not _allowed_domain(host, allowed):
            unexpected.setdefault(host or raw, None)
    flags.extend(f"Unexpected link domain: {host}" for host in unexpected)

    words = len(_WORD.findall(body))
    if words * 4 > max_words * 5:
        flags.append(f"Draft is too long: {words} words (tone profile max: {max_words}, with 25% tolerance).")

    content_type = next((value for key, value in original.headers.items() if key.lower() == "content-type"), "")
    attachment_context = "multipart/mixed" in content_type.lower() or _ATTACHMENT_CONTEXT.search(original_text)
    if _ATTACHMENT_CLAIM.search(body) and not attachment_context:
        flags.append("Draft claims a file was sent or attached without attachment context.")
    if _repeats_original(body, original.body_text or original.snippet):
        flags.append("Draft quotes the full original email.")
    return GuardrailResult(not flags, flags)


def build_draft_prompt(email: Email, tone_profile: str) -> str:
    profile = tone_profile.replace("<", "&lt;").replace(">", "&gt;")
    return _template("draft.md").format(tone_profile=profile, email=_prompt_email(email))


def draft_reply(email: Email, tone_profile: str, runner: AgentRunner) -> str:
    return runner.ask(build_draft_prompt(email, tone_profile)).strip()


def _profile(settings: Settings) -> str:
    try:
        return settings.tone_profile_path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def _profile_field(profile: str, label: str) -> str:
    match = re.search(rf"^{re.escape(label)}:[ \t]*([^\r\n]*)", profile, re.I | re.M)
    return match[1].strip() if match else ""


def _max_words(profile: str) -> int:
    value = _profile_field(profile, "Max words")
    try:
        limit = int(value)
    except ValueError:
        return _DEFAULT_MAX_WORDS
    return limit if limit > 0 else _DEFAULT_MAX_WORDS


def draft_all(db: DB, runner: AgentRunner, settings: Settings, mail=None) -> list[Draft]:
    profile = _profile(settings)
    max_words = _max_words(profile)
    drafts = []
    for email, _, existing in db.list_tray(Tray.NEEDS_REPLY, limit=-1):
        if existing is not None and existing.status != DraftStatus.PENDING:
            continue
        if is_automated(email):
            # A previously misclassified dry-run draft must never reach the next live append.
            if existing is not None and existing.id is not None:
                db.update_draft(existing.id, status=DraftStatus.FLAGGED, flags=[*existing.flags, _NO_REPLY])
            db.audit("agent", "draft_skipped", email.id, {"reason": _NO_REPLY})
            continue
        if existing is not None:
            # A dry run leaves pending drafts local; the next live run puts them in the mailbox once.
            if mail is not None and existing.id is not None:
                try:
                    drafts.append(save_to_mailbox(db, existing.id, mail))
                except ValueError:
                    drafts.append(db.get_draft(existing.id))
            continue
        body = draft_reply(email, profile, runner)
        result = check_draft(body, email, max_words=max_words, link_allowlist=settings.link_allowlist)
        status = DraftStatus.PENDING if result.ok else DraftStatus.FLAGGED
        with _DRAFT_LOCK:
            if db.draft_for_email(email.id) is not None:
                continue
            draft_id = db.upsert_draft(Draft(email.id, body, status, result.flags))
            draft = db.get_draft(draft_id)
            assert draft is not None
            try:
                if mail is not None and draft.status == DraftStatus.PENDING:
                    draft = _append(db, draft, email, mail)
            finally:
                db.audit("agent", "draft", email.id, {"id": draft_id, "status": draft.status.value,
                                                      "flags": draft.flags})
            drafts.append(draft)
    return drafts


def _append(db: DB, draft: Draft, original: Email, mail) -> Draft:
    assert draft.id is not None
    folder, uid = mail.save_draft(original, draft.body)
    saved = db.update_draft(draft.id, status=DraftStatus.SAVED, flags=[], imap_folder=folder, imap_uid=uid)
    assert saved is not None
    return saved


def save_to_mailbox(db: DB, draft_id: int, mail) -> Draft:
    with _DRAFT_LOCK:
        draft = db.get_draft(draft_id)
        if draft is None:
            raise ValueError(f"Draft {draft_id} was not found.")
        if draft.status == DraftStatus.SAVED:
            return draft
        if draft.status == DraftStatus.DISCARDED:
            raise ValueError(f"Draft {draft_id} has been discarded.")
        original = db.get_email(draft.email_id)
        if original is None:
            raise ValueError(f"The original email for draft {draft_id} was not found.")

        settings = getattr(mail, "settings", None)
        if settings is None:
            settings = Settings(home=db.path.parent)
        result = check_draft(
            draft.body, original, max_words=_max_words(_profile(settings)), link_allowlist=settings.link_allowlist,
        )
        if not result.ok:
            db.update_draft(draft_id, status=DraftStatus.FLAGGED, flags=result.flags)
            raise ValueError("Draft is flagged. " + "; ".join(result.flags))
        if draft.status == DraftStatus.FLAGGED:
            flags = "; ".join(draft.flags) or "Review and update the draft before saving it."
            raise ValueError(f"Draft is flagged. {flags}")
        return _append(db, draft, original, mail)


def _name(email: Email) -> str:
    local = parseaddr(email.from_addr)[1].split("@", 1)[0]
    name = email.from_name.strip() or re.split(r"[._+-]", local, maxsplit=1)[0].title()
    words = re.findall(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", name)
    return words[0] if words else "there"


def _greeting(profile: str, name: str) -> str:
    style = _profile_field(profile, "Greeting")
    if style.casefold() in {"none", "no greeting", "omitted"}:
        return ""
    style = style.split(",", 1)[0].split(" ", 1)[0] or "Hi"
    return f"{style} {name},"


def _closing(profile: str) -> str:
    style = _profile_field(profile, "Sign-off")
    if style.casefold() in {"none", "no sign-off", "omitted"}:
        return ""
    return (style or "Thanks").replace(r"\n", "\n")


def _meeting_time(text: str) -> str:
    proposal = re.search(
        r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
        r"\s+(?:at\s+)?(\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)(?:\s+[A-Z]{2,4})?)\b",
        text,
    )
    return f"{proposal[1]} at {proposal[2]}" if proposal else "Tuesday at 2 pm your time"


def _mock_next_step(email: Email) -> str:
    text = f"{email.subject}\n{email.body_text}"
    subject = email.subject.lower()
    if re.search(r"\b(?:bug|escalation|outage|incident|regression|broken|errors?)\b", subject):
        return ("I’ll look into this today. Could you share an affected account and the time it last "
                "happened? I’ll confirm what we can reproduce and when you can expect an update.")
    if re.search(r"\b(?:security|questionnaire|vendor assessment|soc ?2)\b", subject):
        return ("I can review the questionnaire. Which sections are blocking your review, and when do "
                "you need the answers? I’ll start there and flag anything that needs confirmation.")
    if re.search(r"\b(?:board|deck|board pack)\b", subject):
        return ("I can review the deck today. I’ll focus on the numbers and the decisions we’re asking "
                "the board to make. Is there a slide you want me to prioritize?")
    if re.search(r"\b(?:intro(?:duction)?|connect you)\b", subject):
        return ("I’d be glad to meet. Could you make the intro on this thread and include a line on "
                "what they’re working on? I’ll take it from there.")
    if re.search(r"\b(?:interview|scheduling|availability|time slot|calendar|can you meet|time works)\b", text, re.I):
        return f"Would {_meeting_time(text)} work for a 30-minute call? If so, I can put it on the calendar."
    if re.search(r"\b(?:investor|fundrais(?:e|ing)|diligence|metrics)\b", text, re.I):
        return ("Thanks for following up. I can walk you through the latest numbers and open questions. "
                f"Would {_meeting_time(text)} work for a short call?")
    if re.search(r"\b(?:decision|approve|prioriti[sz]e|ship|scope|release|sign[- ]off)\b", text, re.I):
        return ("I can review the options today. Which trade-off matters most for this decision? "
                "I’ll share a recommendation once I’ve checked the impact.")
    if re.search(r"\b(?:review|feedback|thoughts|look over)\b", text, re.I):
        return ("I can take a look today. Is there a particular part you want feedback on first? "
                "I’ll start there and flag the changes I’d make.")
    return ("I can take a look today. What do you need from me first, and when do you need it? "
            "That’ll help me give you an answer you can use.")


def _mock_reply(email: Email, profile: str) -> str:
    from .demo import DEMO_REPLIES

    if email.message_id in DEMO_REPLIES:
        return DEMO_REPLIES[email.message_id]
    greeting = _greeting(profile, _name(email))
    closing = _closing(profile)
    return "\n\n".join(part for part in (greeting, _mock_next_step(email), closing) if part)
