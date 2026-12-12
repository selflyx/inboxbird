"""Local FastAPI dashboard for reviewing Inboxbird's inbox and drafts."""

from __future__ import annotations

import os
import re
import secrets
import sqlite3
import webbrowser
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from .config import Settings
from .db import DB
from .models import Draft, DraftStatus, Email, GuardrailResult, Tray

_WEB = Path(__file__).with_name("web")
_COOKIE = "inboxbird_session"
_TOKEN_HEADER = "X-Inboxbird-Token"
_LOOPBACK = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", re.IGNORECASE | re.ASCII)
_SAFE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class DraftEdit(BaseModel):
    body: str


class DraftSave(BaseModel):
    expected_body: str


def _matches(candidate: str | None, token: str) -> bool:
    return candidate is not None and secrets.compare_digest(candidate.encode(), token.encode())


def _problem(status: int, detail: str, **fields: object) -> JSONResponse:
    return JSONResponse({"detail": detail, **fields}, status_code=status)


def _database(request: Request) -> Iterator[DB]:
    db = DB(request.app.state.settings.db_path)
    try:
        yield db
    finally:
        db.close()


Database = Annotated[DB, Depends(_database)]


def _demo(db: DB) -> bool:
    return db.get_meta("demo") == "1"


def _headline(summary: dict) -> str:
    total, urgent, pending = summary["total"], summary["urgent"], summary["drafts"]["pending"]
    email_word = "email" if total == 1 else "emails"
    needs = "needs" if urgent == 1 else "need"
    waiting = "draft is" if pending == 1 else "drafts are"
    return (
        f"Inboxbird sorted {total} {email_word}. {urgent} {needs} a reply today, "
        f"and {pending} {waiting} waiting for your OK."
    )


def _tone_limit(settings: Settings) -> int:
    try:
        profile = settings.tone_profile_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return 150
    try:
        from .tone_learner import read_max_words
    except ModuleNotFoundError as exc:
        if exc.name != "inboxbird.tone_learner":
            raise
        # This dashboard can display its tone limit before the mailbox lane is installed.
        match = re.search(r"^Max words:[ \t]*([0-9]{1,9})[ \t]*$", profile, re.MULTILINE)
        return (int(match[1]) or 150) if match else 150
    return read_max_words(profile, default=150)


def _check(body: str, original: Email, settings: Settings) -> GuardrailResult:
    try:
        from .drafter import check_draft
    except ModuleNotFoundError as exc:
        if exc.name != "inboxbird.drafter":
            raise
        raise HTTPException(503, "Draft checks are unavailable. Install the complete Inboxbird package.") from None
    return check_draft(
        body, original, max_words=_tone_limit(settings), link_allowlist=settings.link_allowlist
    )


def _original(db: DB, email_id: str) -> Email:
    email = db.get_email(email_id)
    if email is None:
        raise HTTPException(404, "That email is no longer in Inboxbird.")
    return email


def _draft(db: DB, draft_id: int) -> Draft:
    draft = db.get_draft(draft_id)
    if draft is None:
        raise HTTPException(404, "That draft is no longer in Inboxbird.")
    return draft


def _saved(draft: Draft, local: bool) -> dict:
    if local:
        message = "Saved locally in sample data."
    else:
        message = "Saved to your mailbox Drafts."
    return {"draft": asdict(draft), "local": local, "message": message}


def _mail_save(db: DB, draft_id: int, settings: Settings) -> Draft:
    try:
        from .drafter import save_to_mailbox
        from .mail_client import MailClient, MailError
    except ModuleNotFoundError as exc:
        if exc.name not in {"inboxbird.drafter", "inboxbird.mail_client"}:
            raise
        raise HTTPException(503, "Mailbox tools are unavailable. Install the complete Inboxbird package.") from None
    try:
        with MailClient(settings) as mail:
            return save_to_mailbox(db, draft_id, mail)
    except ValueError:
        raise HTTPException(422, "Review the draft checks and try again.") from None
    except (MailError, OSError):
        raise HTTPException(502, "Inboxbird could not save to your mailbox Drafts. Try again in a moment.") from None


def _mail_archive(original: Email, settings: Settings) -> None:
    try:
        from .mail_client import MailClient, MailError
    except ModuleNotFoundError as exc:
        if exc.name != "inboxbird.mail_client":
            raise
        raise HTTPException(503, "Mailbox tools are unavailable. Install the complete Inboxbird package.") from None
    try:
        with MailClient(settings) as mail:
            mail.archive(original)
    except (MailError, OSError):
        raise HTTPException(502, "Inboxbird could not archive the message in your mailbox. Try again.") from None


def create_app(settings: Settings, token: str) -> FastAPI:
    if not token:
        raise ValueError("A dashboard token is required.")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        DB(settings.db_path).close()
        yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.settings = settings
    write_lock = Lock()

    @app.middleware("http")
    async def secure(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        hosts = request.headers.getlist("host")
        path = request.scope["path"]
        header_ok = _matches(request.headers.get(_TOKEN_HEADER), token)
        cookie_ok = _matches(request.cookies.get(_COOKIE), token)

        if len(hosts) != 1 or not _LOOPBACK.fullmatch(hosts[0]):
            response = _problem(400, "Open the dashboard on its local Inboxbird address.")
        elif path == "/" and request.method == "GET" and "t" in request.query_params:
            if _matches(request.query_params.get("t"), token):
                response = RedirectResponse("/", status_code=303)
                response.set_cookie(_COOKIE, token, httponly=True, samesite="strict")
            else:
                response = _problem(401, "This dashboard URL has expired. Open the URL printed by Inboxbird.")
        elif (path == "/" or path == "/api" or path.startswith("/api/")) and not (cookie_ok or header_ok):
            response = _problem(401, "Open the dashboard URL printed by Inboxbird to sign in.")
        elif path.startswith("/api/") and request.method not in {"GET", "HEAD"} and (
            not header_ok or request.headers.get("origin", f"http://{hosts[0]}") != f"http://{hosts[0]}"
        ):
            response = _problem(403, "Refresh the dashboard before making changes.")
        else:
            response = await call_next(request)

        response.headers.update(_SAFE_HEADERS)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        if any(error["loc"] == ("query", "tray") for error in exc.errors()):
            return _problem(422, "Choose one of the four inbox trays.")
        return _problem(422, "Inboxbird could not read this request. Check the values and try again.")

    @app.exception_handler(sqlite3.Error)
    async def database_error(_: Request, __: sqlite3.Error) -> JSONResponse:
        return _problem(503, "The local inbox database is unavailable. Try again in a moment.")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_WEB / "index.html", media_type="text/html")

    @app.get("/app.css")
    def stylesheet() -> FileResponse:
        return FileResponse(_WEB / "app.css", media_type="text/css")

    @app.get("/app.js")
    def javascript() -> FileResponse:
        return FileResponse(_WEB / "app.js", media_type="text/javascript")

    @app.get("/api/summary")
    def summary(db: Database) -> dict:
        counts = db.summary()
        return counts | {"headline": _headline(counts), "demo": _demo(db)}

    @app.get("/api/emails")
    def emails(db: Database, tray: Tray | None = None, q: Annotated[str, Query(max_length=250)] = "") -> dict:
        messages = []
        needle = q.strip().casefold()
        for email, triage, draft in db.list_tray(tray, limit=-1):
            if needle and not any(
                needle in text.casefold()
                for text in (email.from_name, email.from_addr, email.subject, email.body_text, triage.reason)
            ):
                continue
            messages.append({
                "id": email.id,
                "from_name": email.from_name,
                "from_addr": email.from_addr,
                "subject": email.subject,
                "date": email.date,
                "triage": asdict(triage),
                "draft": {"id": draft.id, "status": draft.status} if draft is not None else None,
            })
        return {"emails": messages}

    @app.get("/api/emails/{email_id}")
    def detail(email_id: str, db: Database) -> dict:
        email = _original(db, email_id)
        triage, draft = db.get_triage(email_id), db.draft_for_email(email_id)
        return {
            "email": asdict(email),
            "triage": asdict(triage) if triage is not None else None,
            "draft": asdict(draft) if draft is not None else None,
            "max_words": _tone_limit(settings),
        }

    @app.put("/api/drafts/{draft_id}")
    def edit_draft(draft_id: int, edit: DraftEdit, db: Database) -> dict:
        with write_lock:
            draft = _draft(db, draft_id)
            if draft.status in {DraftStatus.SAVED, DraftStatus.DISCARDED}:
                raise HTTPException(409, "This draft is closed. You can edit mailbox drafts in your mail app.")
            check = _check(edit.body, _original(db, draft.email_id), settings)
            status = DraftStatus.PENDING if check.ok else DraftStatus.FLAGGED
            updated = db.update_draft(draft_id, body=edit.body, status=status, flags=check.flags)
            db.audit("dashboard", "edit_draft", str(draft_id), {"status": status, "flag_count": len(check.flags)})
        return asdict(check) | {"draft": updated}

    @app.post("/api/drafts/{draft_id}/save", response_model=None)
    def save_draft(draft_id: int, db: Database, save: DraftSave | None = None) -> dict | JSONResponse:
        with write_lock:
            draft = _draft(db, draft_id)
            demo = _demo(db)
            if save is not None and draft.body != save.expected_body:
                raise HTTPException(409, "This draft changed in another tab. Refresh the dashboard before saving.")
            if draft.status == DraftStatus.SAVED:
                return _saved(draft, demo)
            if draft.status == DraftStatus.DISCARDED:
                raise HTTPException(409, "This draft has been discarded.")
            if not demo and not settings.has_mailbox:
                raise HTTPException(409, "Connect your mailbox before saving to Drafts.")

            check = _check(draft.body, _original(db, draft.email_id), settings)
            if not check.ok:
                db.update_draft(draft_id, status=DraftStatus.FLAGGED, flags=check.flags)
                db.audit("dashboard", "save_draft_blocked", str(draft_id), {"flag_count": len(check.flags)})
                return _problem(422, "Resolve the draft checks before saving.", ok=False, flags=check.flags)

            if demo:
                updated = db.update_draft(draft_id, status=DraftStatus.SAVED, flags=[])
                if updated is None:
                    raise HTTPException(404, "That draft is no longer in Inboxbird.")
            else:
                if draft.status == DraftStatus.FLAGGED:
                    db.update_draft(draft_id, status=DraftStatus.PENDING, flags=[])
                updated = _mail_save(db, draft_id, settings)
            db.audit("dashboard", "save_draft", str(draft_id), {"local": demo})
            return _saved(updated, demo)

    @app.post("/api/emails/{email_id}/archive")
    def archive(email_id: str, db: Database) -> dict:
        with write_lock:
            email = _original(db, email_id)
            local = _demo(db) or not settings.has_mailbox
            if not email.archived:
                if not local:
                    _mail_archive(email, settings)
                db.mark_archived(email_id)
                db.audit("dashboard", "archive", email_id, {"local": local})
        return {
            "archived": True,
            "local": local,
            "message": "Archived in Inboxbird." if local else "Archived in your mailbox.",
        }

    @app.get("/api/audit")
    def audit(db: Database, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> dict:
        return {"entries": db.recent_audit(limit)}

    @app.get("/api/health")
    def health(db: Database, response: Response) -> dict:
        # Only an authenticated same-origin page can read this header for its writes.
        response.headers[_TOKEN_HEADER] = token
        return {"status": "ok", "demo": _demo(db), "mailbox_configured": settings.has_mailbox}

    return app


def _store_token(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(token)
        os.chmod(temporary_path, 0o600)
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def serve(settings: Settings, host: str = "127.0.0.1", port: int = 5566, open_browser: bool = True) -> None:
    if host != "127.0.0.1":
        raise ValueError("Inboxbird only serves the dashboard on 127.0.0.1.")
    if not 1 <= port <= 65535:
        raise ValueError("Choose a dashboard port from 1 to 65535.")

    token = secrets.token_urlsafe(24)
    url = f"http://{host}:{port}/?t={token}"

    class DashboardServer(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            if self.started:
                _store_token(settings.home / "dashboard.token", token)
                print(f"Open Inboxbird: {url}", flush=True)
                if open_browser:
                    Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    DashboardServer(uvicorn.Config(
        create_app(settings, token), host=host, port=port, access_log=False, proxy_headers=False,
    )).run()
