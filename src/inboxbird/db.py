"""Zero-config SQLite store: emails, triage, drafts, audit_log, meta. Owner: base.

Every write is idempotent on the email's stable id, so `inboxbird run` can repeat safely.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .models import Draft, DraftStatus, Email, Tray, Triage

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY, account TEXT NOT NULL, folder TEXT NOT NULL, uid TEXT NOT NULL,
    message_id TEXT NOT NULL, from_name TEXT, from_addr TEXT NOT NULL, to_addrs TEXT, cc_addrs TEXT,
    subject TEXT, date TEXT, in_reply_to TEXT, refs TEXT, body_text TEXT, snippet TEXT, headers TEXT,
    is_unread INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0, fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS triage (
    email_id TEXT PRIMARY KEY REFERENCES emails(id) ON DELETE CASCADE,
    tray TEXT NOT NULL, urgency INTEGER NOT NULL DEFAULT 0, reason TEXT, action_items TEXT,
    source TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id TEXT NOT NULL UNIQUE REFERENCES emails(id) ON DELETE CASCADE,
    body TEXT NOT NULL, status TEXT NOT NULL, flags TEXT, imap_folder TEXT, imap_uid TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, target TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS idx_triage_tray ON triage(tray);
CREATE INDEX IF NOT EXISTS idx_emails_date ON emails(date);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def email_id(account: str, key: str) -> str:
    """Stable id from the account and the Message-ID (or folder:uid when there is none)."""
    return hashlib.sha256(f"{account}\n{key}".encode()).hexdigest()[:16]


class DB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ---- emails -------------------------------------------------------------------------------
    def upsert_email(self, e: Email) -> bool:
        """Insert or refresh an email. Returns True if it was new."""
        existed = self.conn.execute("SELECT 1 FROM emails WHERE id = ?", (e.id,)).fetchone() is not None
        self.conn.execute(
            """INSERT INTO emails (id, account, folder, uid, message_id, from_name, from_addr, to_addrs,
                   cc_addrs, subject, date, in_reply_to, refs, body_text, snippet, headers, is_unread,
                   archived, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET folder=excluded.folder, uid=excluded.uid,
                   is_unread=excluded.is_unread, fetched_at=excluded.fetched_at""",
            (e.id, e.account, e.folder, e.uid, e.message_id, e.from_name, e.from_addr,
             json.dumps(e.to_addrs), json.dumps(e.cc_addrs), e.subject, e.date, e.in_reply_to,
             e.references, e.body_text, e.snippet, json.dumps(e.headers), int(e.is_unread),
             int(e.archived), now()),
        )
        self.conn.commit()
        return not existed

    def get_email(self, eid: str) -> Email | None:
        row = self.conn.execute("SELECT * FROM emails WHERE id = ?", (eid,)).fetchone()
        return _email(row) if row else None

    def untriaged(self, limit: int = 500) -> list[Email]:
        rows = self.conn.execute(
            """SELECT e.* FROM emails e LEFT JOIN triage t ON t.email_id = e.id
               WHERE t.email_id IS NULL AND e.archived = 0 ORDER BY e.date DESC LIMIT ?""", (limit,))
        return [_email(r) for r in rows]

    def mark_archived(self, eid: str) -> None:
        self.conn.execute("UPDATE emails SET archived = 1 WHERE id = ?", (eid,))
        self.conn.commit()

    def search(self, query: str, limit: int = 20) -> list[Email]:
        q = f"%{query}%"
        rows = self.conn.execute(
            """SELECT * FROM emails WHERE subject LIKE ? OR from_addr LIKE ? OR from_name LIKE ?
               OR body_text LIKE ? ORDER BY date DESC LIMIT ?""", (q, q, q, q, limit))
        return [_email(r) for r in rows]

    # ---- triage -------------------------------------------------------------------------------
    def set_triage(self, t: Triage) -> None:
        self.conn.execute(
            """INSERT INTO triage (email_id, tray, urgency, reason, action_items, source, created_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(email_id) DO UPDATE SET tray=excluded.tray, urgency=excluded.urgency,
                   reason=excluded.reason, action_items=excluded.action_items, source=excluded.source""",
            (t.email_id, str(t.tray), t.urgency, t.reason, json.dumps(t.action_items), t.source, now()),
        )
        self.conn.commit()

    def get_triage(self, eid: str) -> Triage | None:
        row = self.conn.execute("SELECT * FROM triage WHERE email_id = ?", (eid,)).fetchone()
        return _triage(row) if row else None

    def list_tray(self, tray: Tray | None = None, include_archived: bool = False,
                  limit: int = 200) -> list[tuple[Email, Triage, Draft | None]]:
        """Inbox view: emails with their triage and draft, most urgent then newest first."""
        sql = """SELECT e.*, t.tray, t.urgency, t.reason, t.action_items, t.source, t.email_id AS t_eid
                 FROM emails e JOIN triage t ON t.email_id = e.id WHERE 1=1"""
        args: list = []
        if tray:
            sql += " AND t.tray = ?"
            args.append(str(tray))
        if not include_archived:
            sql += " AND e.archived = 0"
        sql += " ORDER BY t.urgency DESC, e.date DESC LIMIT ?"
        args.append(limit)
        out = []
        for row in self.conn.execute(sql, args).fetchall():
            out.append((_email(row), _triage(row, key="t_eid"), self.draft_for_email(row["id"])))
        return out

    # ---- drafts -------------------------------------------------------------------------------
    def upsert_draft(self, d: Draft) -> int:
        """One draft per email. Re-drafting replaces the body unless the draft was already saved."""
        ts = now()
        self.conn.execute(
            """INSERT INTO drafts (email_id, body, status, flags, imap_folder, imap_uid, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(email_id) DO UPDATE SET body=excluded.body, status=excluded.status,
                   flags=excluded.flags, updated_at=excluded.updated_at
               WHERE drafts.status != 'saved'""",
            (d.email_id, d.body, str(d.status), json.dumps(d.flags), d.imap_folder, d.imap_uid, ts, ts),
        )
        self.conn.commit()
        return self.conn.execute("SELECT id FROM drafts WHERE email_id = ?", (d.email_id,)).fetchone()["id"]

    def get_draft(self, draft_id: int) -> Draft | None:
        row = self.conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return _draft(row) if row else None

    def draft_for_email(self, eid: str) -> Draft | None:
        row = self.conn.execute("SELECT * FROM drafts WHERE email_id = ?", (eid,)).fetchone()
        return _draft(row) if row else None

    def list_drafts(self, status: DraftStatus | None = None) -> list[Draft]:
        if status:
            rows = self.conn.execute("SELECT * FROM drafts WHERE status = ? ORDER BY updated_at DESC",
                                     (str(status),))
        else:
            rows = self.conn.execute("SELECT * FROM drafts ORDER BY updated_at DESC")
        return [_draft(r) for r in rows]

    def update_draft(self, draft_id: int, *, body: str | None = None, status: DraftStatus | None = None,
                     flags: list[str] | None = None, imap_folder: str | None = None,
                     imap_uid: str | None = None) -> Draft | None:
        sets, args = ["updated_at = ?"], [now()]
        for col, val in (("body", body), ("status", str(status) if status else None),
                         ("flags", json.dumps(flags) if flags is not None else None),
                         ("imap_folder", imap_folder), ("imap_uid", imap_uid)):
            if val is not None:
                sets.append(f"{col} = ?")
                args.append(val)
        args.append(draft_id)
        self.conn.execute(f"UPDATE drafts SET {', '.join(sets)} WHERE id = ?", args)
        self.conn.commit()
        return self.get_draft(draft_id)

    # ---- summary, audit, meta -----------------------------------------------------------------
    def summary(self) -> dict:
        trays = {str(t): 0 for t in Tray}
        for row in self.conn.execute(
                """SELECT t.tray, COUNT(*) n FROM triage t JOIN emails e ON e.id = t.email_id
                   WHERE e.archived = 0 GROUP BY t.tray"""):
            trays[row["tray"]] = row["n"]
        drafts = {str(s): 0 for s in DraftStatus}
        # Count only drafts whose email is still in the inbox; archived mail no longer waits for the user.
        for row in self.conn.execute("SELECT d.status, COUNT(*) n FROM drafts d JOIN emails e ON e.id = d.email_id "
                                     "WHERE e.archived = 0 GROUP BY d.status"):
            drafts[row["status"]] = row["n"]
        urgent = self.conn.execute(
            """SELECT COUNT(*) FROM triage t JOIN emails e ON e.id = t.email_id
               WHERE e.archived = 0 AND t.tray = 'NEEDS_REPLY' AND t.urgency >= 2""").fetchone()[0]
        return {
            "total": sum(trays.values()),
            "trays": trays,
            "urgent": urgent,
            "drafts": drafts,
            "untriaged": self.conn.execute(
                "SELECT COUNT(*) FROM emails e LEFT JOIN triage t ON t.email_id = e.id "
                "WHERE t.email_id IS NULL AND e.archived = 0").fetchone()[0],
            "last_run": self.get_meta("last_run"),
        }

    def audit(self, actor: str, action: str, target: str = "", detail: dict | None = None) -> None:
        """actor: cli | mcp | dashboard | agent."""
        self.conn.execute("INSERT INTO audit_log (at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                          (now(), actor, action, target, json.dumps(detail or {})))
        self.conn.commit()

    def recent_audit(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) | {"detail": json.loads(r["detail"] or "{}")} for r in rows]

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.conn.commit()


def _email(r: sqlite3.Row) -> Email:
    return Email(id=r["id"], account=r["account"], folder=r["folder"], uid=r["uid"],
                 message_id=r["message_id"], from_name=r["from_name"] or "", from_addr=r["from_addr"],
                 to_addrs=json.loads(r["to_addrs"] or "[]"), cc_addrs=json.loads(r["cc_addrs"] or "[]"),
                 subject=r["subject"] or "", date=r["date"] or "", in_reply_to=r["in_reply_to"] or "",
                 references=r["refs"] or "", body_text=r["body_text"] or "", snippet=r["snippet"] or "",
                 headers=json.loads(r["headers"] or "{}"), is_unread=bool(r["is_unread"]),
                 archived=bool(r["archived"]))


def _triage(r: sqlite3.Row, key: str = "email_id") -> Triage:
    return Triage(email_id=r[key], tray=Tray(r["tray"]), urgency=r["urgency"], reason=r["reason"] or "",
                  action_items=json.loads(r["action_items"] or "[]"), source=r["source"])


def _draft(r: sqlite3.Row) -> Draft:
    return Draft(id=r["id"], email_id=r["email_id"], body=r["body"], status=DraftStatus(r["status"]),
                 flags=json.loads(r["flags"] or "[]"), imap_folder=r["imap_folder"] or "",
                 imap_uid=r["imap_uid"] or "", created_at=r["created_at"], updated_at=r["updated_at"])
