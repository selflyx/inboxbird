"""Read mailbox messages and store drafts using authenticated IMAP."""
from __future__ import annotations

import base64
import imaplib
import re
import ssl
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime, getaddresses, make_msgid, parsedate_to_datetime
from html.parser import HTMLParser

from .config import Settings
from .db import email_id, now
from .models import Email


class MailError(Exception):
    """The requested mailbox operation could not be completed."""


# Adapted from MailForge (MIT-0), src/mailforge/mail/sanitize.py
class _VisibleText(HTMLParser):
    blocks = {"br", "p", "div", "li", "tr", "hr", "blockquote", "h1", "h2", "h3", "table"}
    hidden = {"script", "style", "head", "template", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.skipped: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.hidden:
            self.skipped.append(tag)
        elif tag in self.blocks and not self.skipped:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.skipped and tag == self.skipped[-1]:
            self.skipped.pop()
        elif tag in self.blocks and not self.skipped:
            self.text.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipped:
            self.text.append(data)


def _body(msg: EmailMessage) -> str:
    for kind in ("plain", "html"):
        part = msg.get_body(preferencelist=(kind,))
        if part is None:
            continue
        payload = part.get_payload(decode=True) or b""
        try:
            value = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except (LookupError, ValueError):
            value = payload.decode("utf-8", errors="replace")
        if kind == "html":
            parser = _VisibleText()
            parser.feed(value)
            parser.close()
            value = "\n".join(" ".join(line.split()) for line in "".join(parser.text).splitlines() if line.strip())
        # Adapted from MailForge (MIT-0), src/mailforge/mail/normalize.py
        value = unicodedata.normalize("NFC", value.replace("\r\n", "\n")).strip()
        if value:
            return value[:20_000]
    return ""


# Adapted from ai-email-triage (MIT), triage/email/parser.py
def parse_message(raw: bytes, *, account: str, folder: str, uid: str, unread: bool = True) -> Email:
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    body = _body(msg)

    def header(name: str) -> str:
        return " ".join(str(msg.get(name, "")).split())

    # Adapted from MailForge (MIT-0), src/mailforge/mail/header_facts.py
    keep = ("list-unsubscribe", "list-id", "precedence", "auto-submitted",
            "x-mailer", "reply-to", "return-path", "content-type")
    message_id = header("message-id")
    try:
        date = parsedate_to_datetime(header("date"))
        date_iso = (date if date.tzinfo else date.replace(tzinfo=UTC)).astimezone(UTC).isoformat(timespec="seconds")
    except (ValueError, OverflowError, TypeError):
        date_iso = now()

    def addresses(key: str) -> list[tuple[str, str]]:
        return [(n, a) for n, a in getaddresses([str(h) for h in msg.get_all(key, [])]) if a]

    from_name, from_addr = next(iter(addresses("from")), ("", ""))
    return Email(id=email_id(account, message_id or f"{folder}:{uid}"), account=account,
                 folder=folder, uid=uid, message_id=message_id, from_addr=from_addr, from_name=from_name,
                 to_addrs=[a for _, a in addresses("to")], cc_addrs=[a for _, a in addresses("cc")],
                 subject=header("subject"), date=date_iso, references=header("references"),
                 in_reply_to=header("in-reply-to"), body_text=body, snippet=" ".join(body.split())[:160],
                 headers={k: header(k) for k in keep if k in msg}, is_unread=unread)


def _quote_folder(name: str) -> str:
    if not name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise MailError("Invalid mailbox folder name.")
    def encode(match: re.Match) -> str:
        chunk = match.group()
        if chunk == "&":
            return "&-"
        return "&" + base64.b64encode(chunk.encode("utf-16be")).decode().rstrip("=").replace("/", ",") + "-"
    wire = re.sub(r"&|[^ -~]+", encode, name)
    return '"' + wire.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _folder_text(wire: bytes) -> str:
    def decode(match: re.Match) -> str:
        chunk = match[1]
        if not chunk:
            return "&"
        try:
            return base64.b64decode(chunk.replace(",", "/") + "===", validate=False).decode("utf-16be")
        except ValueError:
            return match[0]
    return re.sub(r"&([A-Za-z0-9+,]*)-", decode, wire.decode("utf-8", "replace"))


def _list_entry(row: bytes | tuple) -> tuple[set[str], str, str] | None:
    line = row[0] if isinstance(row, tuple) else row
    if not isinstance(line, bytes):
        return None
    match = re.fullmatch(rb'\(([^)]*)\)\s+(?:"((?:\\.|[^"\\])*)"|NIL)\s+(.+)', line)
    if not match:
        return None
    name = match[3]
    if isinstance(row, tuple):
        name = row[1]
    elif name.startswith(b'"') and name.endswith(b'"'):
        name = re.sub(rb'\\(.)', rb'\1', name[1:-1])
    return set(match[1].decode("ascii").lower().split()), (match[2] or b"").decode("ascii"), _folder_text(name)


def _call(action: str, method: Callable, *args, **kwargs) -> list:
    try:
        status, data = method(*args, **kwargs)
    except (imaplib.IMAP4.error, OSError, EOFError):
        raise MailError(f"{action}: the mailbox connection failed.") from None
    if status != "OK":
        raise MailError(f"{action}: the mail server refused the operation.")
    return data or []


_FOLDERS = {
    r"\drafts": ("drafts_folder", ("drafts", "draft")),
    r"\sent": ("sent_folder", ("sent", "sent items", "sent mail", "sent messages")),
    r"\archive": ("archive_folder", ("archive", "archives", "all mail")),
    r"\all": ("archive_folder", ("all mail", "all messages")),
}


class MailClient:
    def __init__(self, settings: Settings, imap_factory: Callable = imaplib.IMAP4_SSL):
        self.settings = settings
        self._factory = imap_factory
        self._conn = None
        self._caps: set[str] = set()

    @property
    def _imap(self):
        if self._conn is None:
            raise MailError("Open the mailbox with a MailClient context manager first.")
        return self._conn

    @property
    def _gmail(self) -> bool:
        return ("X-GM-EXT-1" in self._caps or
                self.settings.imap_host.lower() in {"imap.gmail.com", "imap.googlemail.com"})

    # Adapted from MailForge (MIT-0), src/mailforge/mail/imap_listener.py
    def __enter__(self) -> MailClient:
        cfg = self.settings
        if not cfg.has_mailbox:
            raise MailError("Configure the IMAP host, user and mailbox credential first.")
        try:
            options = {"ssl_context": ssl.create_default_context(), "timeout": 30} if (
                self._factory is imaplib.IMAP4_SSL) else {}
            self._conn = self._factory(cfg.imap_host, cfg.imap_port, **options)
        except (OSError, imaplib.IMAP4.error, EOFError) as exc:
            raise MailError("Could not open the secure IMAP connection. Check the host and port.") from exc
        try:
            self._caps = {c.decode().upper() if isinstance(c, bytes) else c.upper()
                          for c in getattr(self._imap, "capabilities", ())}
            if cfg.imap_host.lower() in {"outlook.office365.com", "imap-mail.outlook.com"} and (
                    "AUTH=XOAUTH2" in self._caps):
                auth = f"user={cfg.imap_user}\x01auth=Bearer {cfg.imap_password}\x01\x01".encode()
                _call("Microsoft 365 login (requires a current IMAP OAuth token)", self._imap.authenticate,
                      "XOAUTH2", lambda challenge: b"" if challenge else auth)
            else:
                _call("IMAP login", self._imap.login, cfg.imap_user, cfg.imap_password)
            if hasattr(self._imap, "capability"):
                for line in _call("Read mailbox capabilities", self._imap.capability):
                    if isinstance(line, bytes):
                        self._caps.update(line.decode("ascii").upper().split())
        except MailError as exc:
            self.__exit__(None, None, None)
            if self._gmail and str(exc).startswith("IMAP login"):
                raise MailError("Gmail refused the login. Use an App Password: "
                                "https://myaccount.google.com/apppasswords") from None
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            with suppress(imaplib.IMAP4.error, OSError, EOFError):
                conn.logout()

    # Adapted from MailForge (MIT-0), src/mailforge/mail/imap_listener.py
    def find_folder(self, special: str) -> str:
        flag = special.lower()
        if flag not in _FOLDERS:
            raise MailError(f"Unknown special mailbox folder {special}.")
        setting, names = _FOLDERS[flag]
        configured = getattr(self.settings, setting)
        try:
            rows = _call("List mailbox folders", self._imap.list)
        except MailError:
            if configured:
                return configured
            raise
        matches = []
        blocked = set()
        for row in rows:
            entry = _list_entry(row)
            if entry:
                flags, delimiter, name = entry
                if flags.intersection({r"\noselect", r"\trash", r"\junk"}):
                    blocked.add(name.casefold())
                    continue
                if flag in flags:
                    return name
                leaf = name.rsplit(delimiter, 1)[-1] if delimiter else name
                if leaf.casefold() in names:
                    matches.append(name)
        if configured.casefold() in blocked:
            configured = ""
        if matches or configured:
            return matches[0] if matches else configured
        raise MailError(f"Could not find {special}. Set {setting} in inboxbird.yaml.")

    # Adapted from ai-email-triage (MIT), triage/email/imap_reader.py
    def _fetch(self, folder: str, limit: int, unread: bool) -> list[Email]:
        if limit <= 0:
            return []
        conn = self._imap
        _call("Open folder", conn.select, _quote_folder(folder), readonly=True)
        result = _call("Search folder", conn.uid, "SEARCH", None, "UNSEEN" if unread else "ALL")
        ids = sorted({int(uid) for line in result if isinstance(line, bytes)
                      for uid in line.split() if re.fullmatch(rb"[1-9][0-9]{0,9}", uid)}, reverse=True)
        messages = []
        for uid in ids[:limit]:
            rows = _call("Read message", conn.uid, "FETCH", str(uid), "(BODY.PEEK[])")
            for row in rows:
                if isinstance(row, tuple) and isinstance(row[1], bytes):
                    messages.append(parse_message(row[1], account=self.settings.imap_user,
                                                  folder=folder, uid=str(uid), unread=unread))
                    break
        return messages

    def fetch_unread(self, limit: int) -> list[Email]:
        return self._fetch(self.settings.inbox_folder, limit, True)

    # Adapted from LAMBDA (MIT), create_dataset.py
    def fetch_sent(self, limit: int) -> list[Email]:
        return self._fetch(self.find_folder(r"\Sent"), limit, False) if limit > 0 else []

    # Adapted from MailForge (MIT-0), src/mailforge/mail/sent_append.py
    def save_draft(self, original: Email, body: str) -> tuple[str, str]:
        if original.account.casefold() != self.settings.imap_user.casefold():
            raise MailError("This message belongs to a different mailbox.")
        reply = EmailMessage(policy=policy.default.clone(linesep="\r\n"))
        address = original.headers.get("reply-to") or original.from_addr
        if not address:
            raise MailError("The original message has no reply address.")
        reply["To"] = address
        reply["From"] = self.settings.imap_user
        subject = re.sub(r"^(?:\s*re\s*:\s*)+", "", original.subject, flags=re.I)
        reply["Subject"] = f"Re: {subject}".rstrip()
        reply["Date"] = format_datetime(datetime.now(UTC))
        reply["Message-ID"] = make_msgid(domain=self.settings.imap_user.rpartition("@")[2] or "localhost")
        if original.message_id:
            reply["In-Reply-To"] = original.message_id
        ancestors = re.findall(r"<[^<>\s]+>", original.references or original.in_reply_to)
        if original.message_id:
            ancestors.append(original.message_id)
        if ancestors:
            reply["References"] = " ".join(dict.fromkeys(ancestors))
        reply.set_content(body)
        folder = self.find_folder(r"\Drafts")
        data = _call("Save draft", self._imap.append, _quote_folder(folder), r"(\Draft \Seen)", None, reply.as_bytes())
        for line in data:
            match = re.search(rb"\[APPENDUID\s+\d+\s+(\d+)\]", line, re.I) if isinstance(line, bytes) else None
            if match:
                return folder, match[1].decode()
        return folder, ""

    def archive(self, original: Email) -> None:
        if original.account.casefold() != self.settings.imap_user.casefold():
            raise MailError("This message belongs to a different mailbox.")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", original.uid) or int(original.uid) > 4294967295:
            raise MailError("Invalid message UID for archive.")
        folder = self.find_folder(r"\All" if self._gmail else r"\Archive")
        if re.split(r"[/\\.]", folder)[-1].casefold() in {"trash", "junk", "spam", "deleted items", "deleted messages"}:
            raise MailError("Choose an archive folder that retains messages.")
        if folder.casefold() == original.folder.casefold():
            return
        conn, uid = self._imap, original.uid
        _call("Open archive source", conn.select, _quote_folder(original.folder), readonly=False)
        # A stored UID can refer to a different message after a UIDVALIDITY reset.
        rows = _call("Verify archive source", conn.uid, "FETCH", uid, "(BODY.PEEK[])")
        raw = next((r[1] for r in rows if isinstance(r, tuple) and isinstance(r[1], bytes)), None)
        if raw is None:
            raise MailError("The source message is no longer in this folder. Refresh the inbox.")
        current = parse_message(raw, account=original.account, folder=original.folder, uid=uid)
        if current.message_id != original.message_id or (not original.message_id and
                (current.subject, current.from_addr, current.body_text) !=
                (original.subject, original.from_addr, original.body_text)):
            raise MailError("The source UID now identifies another message. Refresh the inbox.")
        dest = _quote_folder(folder)
        if "MOVE" in self._caps:
            _call("Move to archive", conn.uid, "MOVE", uid, dest)
        elif self._gmail and "X-GM-EXT-1" in self._caps:
            _call("Remove inbox label", conn.uid, "STORE", uid, "-X-GM-LABELS", r"(\Inbox)")
        elif "UIDPLUS" in self._caps and not self._gmail:
            _call("Copy to archive", conn.uid, "COPY", uid, dest)
            try:
                _call("Mark archived source copy", conn.uid, "STORE", uid, "+FLAGS.SILENT", r"(\Deleted)")
                _call("Remove archived source copy", conn.uid, "EXPUNGE", uid)
            except MailError as exc:
                raise MailError("A copy reached the archive, but source cleanup was not confirmed. "
                                "Check the archive and the original folder before retrying.") from exc
        else:
            raise MailError("Safe archiving requires MOVE, Gmail label support, or UIDPLUS. The message is untouched.")
