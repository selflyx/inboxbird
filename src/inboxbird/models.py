"""Shared data shapes. Owner: base. Every lane imports these; none redefines them."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Tray(StrEnum):
    NEEDS_REPLY = "NEEDS_REPLY"
    UPDATES_BILLS = "UPDATES_BILLS"
    PROMOS_NEWSLETTERS = "PROMOS_NEWSLETTERS"
    NOISE = "NOISE"


TRAY_LABELS = {
    Tray.NEEDS_REPLY: "Needs reply",
    Tray.UPDATES_BILLS: "Updates & bills",
    Tray.PROMOS_NEWSLETTERS: "Promos & newsletters",
    Tray.NOISE: "Noise",
}


class DraftStatus(StrEnum):
    PENDING = "pending"      # passed guardrails, only in SQLite
    FLAGGED = "flagged"      # failed a guardrail; never pushed to IMAP until the user edits it clean
    SAVED = "saved"          # appended to the mailbox Drafts folder
    DISCARDED = "discarded"


@dataclass
class Email:
    id: str                       # stable: db.email_id(account, message_id or uid)
    account: str
    folder: str
    uid: str
    message_id: str
    from_addr: str
    subject: str
    date: str                     # ISO 8601, UTC
    from_name: str = ""
    to_addrs: list[str] = field(default_factory=list)
    cc_addrs: list[str] = field(default_factory=list)
    in_reply_to: str = ""
    references: str = ""
    body_text: str = ""
    snippet: str = ""
    headers: dict[str, str] = field(default_factory=dict)  # lower-cased names; only the ones triage needs
    is_unread: bool = True
    archived: bool = False


@dataclass
class Triage:
    email_id: str
    tray: Tray
    urgency: int = 0              # 0 none, 1 low, 2 today, 3 now
    reason: str = ""              # one sentence, shown in the dashboard
    action_items: list[str] = field(default_factory=list)
    source: str = "heuristic"     # heuristic | claude | codex | mock


@dataclass
class GuardrailResult:
    ok: bool
    flags: list[str] = field(default_factory=list)   # human-readable, e.g. "Unfilled placeholder: [Name]"


@dataclass
class Draft:
    email_id: str
    body: str
    status: DraftStatus = DraftStatus.PENDING
    flags: list[str] = field(default_factory=list)
    id: int | None = None
    imap_folder: str = ""
    imap_uid: str = ""
    created_at: str = ""
    updated_at: str = ""
