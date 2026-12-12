import imaplib
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

import pytest

from inboxbird.config import Settings
from inboxbird.db import email_id
from inboxbird.mail_client import MailClient, MailError, parse_message

USER = "kit@inboxbird.example"
RAW = (b"From: =?utf-8?q?Zo=C3=AB?= <zoe@reed.example>\r\n"
       b"To: Kit <kit@inboxbird.example>\r\nCc: one@x.example, two@x.example\r\n"
       b"Reply-To: shift@reed.example\r\nSubject: Re: re: Export review\r\n"
       b"Message-ID: <m@reed.example>\r\nReferences: <root@reed.example>\r\n"
       b"Date: Thu, 10 Dec 2026 09:00:00 -0500\r\n"
       b"List-ID: <notes.reed.example>\r\nX-Private: secret\r\n\r\nOne   two\r\nthree.")


class FakeIMAP:
    def __init__(self):
        self.capabilities = (b"IMAP4rev1",)
        self.after_login = b"MOVE UIDPLUS"
        self.folders = [
            rb'(\Noselect) "/" "ignored"',
            rb'(\Sent) "/" "[Mail]/&kAFP4Q- Items"',
            rb'(\Drafts) "/" "[Mail]/Draft Folder"',
            rb'(\Archive) "/" Archive',
            rb'(\All) "/" "[Mail]/All Mail"',
        ]
        self.messages = {"1": RAW, "2": RAW, "10": RAW}
        self.commands = []
        self.fail = ""
        self.append_result = [b"[APPENDUID 42 790] done"]
        self.logged_out = False

    def login(self, user, password):
        if self.fail == "login":
            raise imaplib.IMAP4.error(password)
        return "OK", []

    def authenticate(self, mechanism, callback):
        self.auth = mechanism, callback(b""), callback(b"challenge")
        return "OK", []

    def capability(self):
        return "OK", [self.after_login]

    def list(self):
        return ("NO", []) if self.fail == "LIST" else ("OK", self.folders)

    def select(self, name, readonly=False):
        self.commands.append(("SELECT", name, readonly))
        return "OK", []

    def uid(self, cmd, *args):
        self.commands.append((cmd, *args))
        if cmd == self.fail:
            return "NO", [b"failed"]
        if cmd == "SEARCH":
            return "OK", [b"2 10 1"]
        if cmd == "FETCH":
            uid, selector = args
            assert selector == "(BODY.PEEK[])"
            rows = [(b"1 (BODY[]", self.messages[uid]), b")"] if uid in self.messages else [None]
            return "OK", rows
        assert cmd in {"MOVE", "STORE", "EXPUNGE", "COPY"}
        return "OK", []

    def append(self, folder, flags, date, data):
        self.commands.append(("APPEND", folder, flags, date, data))
        return "OK", self.append_result

    def logout(self):
        self.logged_out = True
        return "BYE", []


def client(server, **settings):
    cfg = Settings(imap_host=settings.pop("imap_host", "imap.reed.example"), imap_user=USER,
                   imap_password="private-login", **settings)
    return MailClient(cfg, lambda host, port: server)


def original(raw=RAW):
    return parse_message(raw, account=USER, folder="INBOX", uid="2")


def test_plain_parse():
    msg = original()
    assert msg.from_name == "Zoë" and msg.from_addr == "zoe@reed.example"
    assert msg.to_addrs == [USER] and msg.cc_addrs == ["one@x.example", "two@x.example"]
    assert msg.date == "2026-12-10T14:00:00+00:00" and msg.snippet == "One two three."
    assert msg.id == email_id(USER, "<m@reed.example>")
    assert msg.headers == {"reply-to": "shift@reed.example", "list-id": "<notes.reed.example>"}


def test_html_fallback_and_plain_precedence():
    msg = EmailMessage()
    msg.set_content('<head><style>hidden</style></head><p>Hi &amp; bye</p><script>secret()</script><div>Next</div>',
                    subtype="html")
    assert original(msg.as_bytes()).body_text == "Hi & bye\nNext"
    alt = EmailMessage()
    alt.set_content("plain version")
    alt.add_alternative("<b>other version</b>", subtype="html")
    alt.add_attachment(b"private attachment", maintype="text", subtype="plain", filename="private.txt")
    assert original(alt.as_bytes()).body_text == "plain version"
    alt = EmailMessage()
    alt.set_content("")
    alt.add_alternative("<p>visible</p>", subtype="html")
    assert original(alt.as_bytes()).body_text == "visible"


def test_missing_or_broken_headers_and_limits():
    msg = original(b"Date: invalid\nContent-Type: text/plain; charset=not-a-codec\n\n" + b"\xff " * 20000)
    assert msg.id == email_id(USER, "INBOX:2") and msg.subject == "" and msg.to_addrs == []
    assert datetime.fromisoformat(msg.date).utcoffset() == datetime.now(UTC).utcoffset()
    assert len(msg.body_text) == 20000 and len(msg.snippet) == 160
    assert original(b"Content-Type: text/plain; charset=iso-8859-1\n\ncaf\xe9").body_text == "café"


def test_non_destructive_read_and_newest_first():
    server = FakeIMAP()
    with client(server) as mc:
        assert [m.uid for m in mc.fetch_unread(2)] == ["10", "2"]
        assert server.commands[0:2] == [("SELECT", '"INBOX"', True), ("SEARCH", None, "UNSEEN")]
        sent = mc.fetch_sent(1)
        assert [(m.uid, m.folder, m.is_unread) for m in sent] == [("10", "[Mail]/送信 Items", False)]
        assert server.commands[-3:-1] == [("SELECT", '"[Mail]/&kAFP4Q- Items"', True), ("SEARCH", None, "ALL")]
        before = list(server.commands)
        assert mc.fetch_sent(0) == mc.fetch_unread(-1) == [] and before == server.commands
    assert server.logged_out


def test_folder_precedence_literals_and_escaping():
    server = FakeIMAP()
    server.folders = [rb'() "/" "Drafts"', rb'(\Noselect \Drafts) "/" skip',
                      (rb'(\Drafts) "/" {16}', b'Custom "A" &- B')]
    with client(server, drafts_folder="Fallback") as mc:
        assert mc.find_folder(r"\Drafts") == 'Custom "A" & B'
        mc.save_draft(original(), "Yes.")
        assert server.commands[-1][1] == r'"Custom \"A\" &- B"'
        server.folders.pop()
        assert mc.find_folder(r"\Drafts") == "Drafts"
        server.folders = []
        assert mc.find_folder(r"\Drafts") == "Fallback"
        with pytest.raises(MailError, match="sent_folder"):
            mc.find_folder(r"\Sent")
        server.fail = "LIST"
        assert mc.find_folder(r"\Drafts") == "Fallback"


@pytest.mark.parametrize("data,uid", [([b"[APPENDUID 42 790] done"], "790"), ([b"done"], "")])
def test_append_threaded_draft(data, uid):
    server = FakeIMAP()
    server.append_result = data
    with client(server) as mc:
        assert mc.save_draft(original(), "Hi Zoë,\n\nWe'll check.") == ("[Mail]/Draft Folder", uid)
    action, folder, flags, _, raw = server.commands[-1]
    assert (action, folder, flags) == ("APPEND", '"[Mail]/Draft Folder"', r"(\Draft \Seen)")
    draft = BytesParser(policy=policy.default).parsebytes(raw)
    assert draft["To"] == "shift@reed.example" and draft["From"] == USER
    assert draft["Subject"] == "Re: Export review"
    assert draft["In-Reply-To"] == "<m@reed.example>"
    assert draft["References"] == "<root@reed.example> <m@reed.example>"
    assert draft.get_content().splitlines() == ["Hi Zoë,", "", "We'll check."]


def test_draft_without_thread_headers():
    server = FakeIMAP()
    with client(server) as mc:
        mc.save_draft(original(b"From: reply@reed.example\nSubject: Hello\n\nHi"), "Thanks")
    msg = BytesParser(policy=policy.default).parsebytes(server.commands[-1][-1])
    assert msg["To"] == "reply@reed.example" and msg["Subject"] == "Re: Hello"
    assert msg["References"] is None and msg["In-Reply-To"] is None


@pytest.mark.parametrize("host,caps,commands", [
    ("imap.gmail.com", b"MOVE", [("MOVE", "2", '"[Mail]/All Mail"')]),
    ("imap.gmail.com", b"X-GM-EXT-1", [("STORE", "2", "-X-GM-LABELS", r"(\Inbox)")]),
    ("imap.fastmail.com", b"MOVE", [("MOVE", "2", '"Archive"')]),
    ("imap.mail.me.com", b"UIDPLUS", [("COPY", "2", '"Archive"'), ("STORE", "2", "+FLAGS.SILENT", r"(\Deleted)"),
                                     ("EXPUNGE", "2")]),
])
def test_archive(host, caps, commands):
    server = FakeIMAP()
    server.after_login = caps
    with client(server, imap_host=host) as mc:
        mc.archive(original())
    assert server.commands == [("SELECT", '"INBOX"', False), ("FETCH", "2", "(BODY.PEEK[])"), *commands]


@pytest.mark.parametrize("failure", ["COPY", "STORE", "EXPUNGE", "unsupported", "reused", "gone"])
def test_archive_failure_stops_at_safe_boundary(failure):
    server = FakeIMAP()
    server.after_login = b"" if failure == "unsupported" else b"UIDPLUS"
    server.fail = failure
    if failure == "gone":
        server.messages.clear()
    elif failure == "reused":
        server.messages["2"] = b"Message-ID: <other@reed.example>\n\ndifferent"
    with client(server) as mc, pytest.raises(MailError):
        mc.archive(original())
    mutations = [r[0] for r in server.commands if r[0] not in {"SELECT", "FETCH"}]
    expected = {"COPY": ["COPY"], "STORE": ["COPY", "STORE"], "EXPUNGE": ["COPY", "STORE", "EXPUNGE"]}
    assert mutations == expected.get(failure, [])


def test_invalid_uid_and_cross_account():
    server = FakeIMAP()
    msg = original()
    with client(server) as mc:
        msg.uid = "1:*"
        with pytest.raises(MailError, match="UID"):
            mc.archive(msg)
        msg.account = "elsewhere@example.example"
        with pytest.raises(MailError, match="different mailbox"):
            mc.archive(msg)
        with pytest.raises(MailError, match="different mailbox"):
            mc.save_draft(msg, "OK")
    assert server.commands == []


def test_login_failure_and_oauth():
    server = FakeIMAP()
    server.fail = "login"
    with pytest.raises(MailError, match="App Password") as exc, client(server, imap_host="imap.gmail.com"):
        pytest.fail("Login failure must leave the context closed")
    assert server.logged_out and "private-login" not in str(exc.value)
    server.capabilities = (b"AUTH=XOAUTH2",)
    with client(server, imap_host="outlook.office365.com"):
        mechanism, initial, challenge = server.auth
        assert mechanism == "XOAUTH2" and b"auth=Bearer " in initial and challenge == b""


def test_package_has_no_mail_delivery_code():
    root = Path(__file__).resolve().parents[1] / "src" / "inboxbird"
    for path in root.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            data = path.read_bytes()
            assert b"smtplib" not in data and b"send_message" not in data, path


@pytest.mark.parametrize("folder", ["Deleted Items", "Trash", "Old/Spam", "Old/Removed"])
def test_archive_rejects_discard_folders(folder):
    server = FakeIMAP()
    server.folders = [rb'(\Trash) "/" "Old/Removed"']
    with client(server, archive_folder=folder) as mc, pytest.raises(MailError):
        mc.archive(original())
    assert server.commands == []


def test_login_error_never_exposes_credentials_in_traceback():
    import traceback

    server = FakeIMAP()
    server.fail = "login"
    with pytest.raises(MailError) as exc, client(server):
        pytest.fail("Login should fail")
    assert "private-login" not in "".join(traceback.format_exception(exc.value))
    assert server.logged_out
