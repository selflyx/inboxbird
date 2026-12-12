"""Inboxbird's command-line entry point."""

from __future__ import annotations

import os
import shutil
import sys
from contextlib import closing
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, Annotated, NoReturn

import typer
import yaml
from dotenv import dotenv_values
from pydantic import ValidationError

from .config import _ENV, Settings, home_dir
from .db import DB, now
from .models import TRAY_LABELS, Draft, DraftStatus, Tray

if TYPE_CHECKING:
    from .agent_runner import AgentRunner

app = typer.Typer(
    invoke_without_command=True, add_completion=False, pretty_exceptions_enable=False,
    help="Sort your inbox and prepare replies in your tone.",
)

HomeOption = Annotated[Path | None, typer.Option(help="Use this Inboxbird data directory.")]
_PASSWORD = "INBOXBIRD_IMAP_PASSWORD"


class ProviderChoice(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"
    MOCK = "mock"


def _fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(1)


def _resolve_home(home: Path | None, project_env: dict[str, str | None]) -> Path:
    if home is not None:
        return home.expanduser()
    configured = project_env.get("INBOXBIRD_HOME")
    if configured and not os.environ.get("INBOXBIRD_HOME"):
        return Path(configured).expanduser()
    return home_dir()


def _load_settings(home: Path | None = None, *, home_only: bool = False, **overrides) -> Settings:
    use_project = home is None and not home_only
    project_env = dotenv_values(".env", interpolate=False) if use_project else {}
    data_home = _resolve_home(home, project_env)
    data_home.mkdir(parents=True, exist_ok=True, mode=0o700)
    project_config = use_project and (Path("inboxbird.yaml").is_file() or any(var in project_env for var in _ENV))
    directory = Path.cwd() if project_config else data_home

    config_path = directory / "inboxbird.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("inboxbird.yaml must contain a mapping.")
    config.pop("imap_password", None)
    # Read a credential from the same directory as its mailbox configuration. MCP ignores the launcher's cwd.
    file_env = project_env if project_config else dotenv_values(directory / ".env", interpolate=False)
    for var, setting in _ENV.items():
        value = os.environ.get(var) or file_env.get(var)
        if value:
            config[setting] = value
    config.update({key: value for key, value in overrides.items() if value is not None})
    env_home = os.environ.get("INBOXBIRD_HOME") or project_env.get("INBOXBIRD_HOME")
    if home is not None or env_home or "home" not in config:
        config["home"] = data_home
    settings = Settings.model_validate(config)
    settings.home.mkdir(parents=True, exist_ok=True, mode=0o700)
    return settings


def _settings(home: Path | None, **overrides) -> Settings:
    try:
        return _load_settings(home, **overrides)
    except (OSError, ValueError, TypeError, AttributeError, ValidationError, yaml.YAMLError):
        _fail("Could not read Inboxbird settings. Check inboxbird.yaml and your environment.")


@app.callback()
def welcome(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(
            "Inboxbird sorts your inbox and prepares replies in your tone. It never sends email.\n\n"
            "  inboxbird demo        Try it with sample data\n"
            "  inboxbird dashboard   Review the inbox and drafts\n"
            "  inboxbird connect     Connect your agents"
        )


def _write_setup(settings: Settings, folder: Path) -> None:
    config = yaml.safe_dump(settings.model_dump(exclude={"home", "imap_password"}), sort_keys=False)
    secret = settings.imap_password.replace("\\", "\\\\").replace("'", "\\'")
    written = []
    try:
        files = {folder / "inboxbird.yaml": config, folder / ".env": f"{_PASSWORD}='{secret}'\n"}
        for path, contents in files.items():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            written.append(path)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(contents)
    except OSError:
        for path in written:
            path.unlink(missing_ok=True)
        raise


@app.command()
def init(home: HomeOption = None) -> None:
    """Configure a mailbox and check the IMAP login."""
    from .agent_runner import detect_provider
    from .mail_client import MailClient, MailError

    project_env = dotenv_values(".env", interpolate=False) if home is None else {}
    data_home = _resolve_home(home, project_env)
    data_home.mkdir(parents=True, exist_ok=True, mode=0o700)
    if any((data_home / name).exists() for name in ("inboxbird.yaml", ".env")):
        _fail(f"Setup files already exist in {data_home}. Edit them there or choose another --home.")
    if home is None and (Path("inboxbird.yaml").is_file() or any(key in _ENV for key in project_env)):
        _fail("Inboxbird project settings already exist here. Edit them or choose another --home.")

    provider = detect_provider()
    detected = provider is not None
    settings = Settings(
        home=data_home,
        provider=provider or "claude",
        imap_host=typer.prompt("IMAP host", default="imap.gmail.com").strip(),
        imap_user=typer.prompt("Mailbox address").strip(),
        imap_password=os.environ.get(_PASSWORD) or typer.prompt("IMAP app password", hide_input=True),
    )
    if not settings.has_mailbox:
        _fail("The IMAP host, mailbox address, and password are required.")
    if "\n" in settings.imap_password or "\r" in settings.imap_password:
        _fail("An IMAP app password must be a single line.")
    try:
        with MailClient(settings):
            typer.echo("IMAP login succeeded.")
    except (MailError, OSError):
        _fail("IMAP login failed. Check the host, address, and app password.")

    try:
        _write_setup(settings, data_home)
    except OSError:
        _fail(f"Could not create the setup files in {data_home}.")
    typer.echo(f"Saved inboxbird.yaml and .env in {data_home}.")
    if detected:
        typer.echo(f"Provider found: {provider}.")
    else:
        typer.echo("Install and sign in to Claude Code or Codex before running inboxbird train.")


@app.command()
def train(home: HomeOption = None) -> None:
    """Learn your reply style from your Sent folder."""
    from .agent_runner import AgentError, make_runner
    from .mail_client import MailClient, MailError
    from .tone_learner import learn_tone, write_tone_profile

    settings = _settings(home)
    if not settings.has_mailbox:
        _fail("No mailbox is configured. Run inboxbird init first.")
    try:
        with MailClient(settings) as mail:
            sent = mail.fetch_sent(settings.sent_sample_size)
        profile = learn_tone(sent, make_runner(settings))
        write_tone_profile(profile, settings.tone_profile_path)
    except (MailError, OSError):
        _fail("Could not read Sent mail or write the tone profile. Check your mailbox and data directory.")
    except AgentError:
        _fail(f"Could not use {settings.provider}. Check that the CLI is installed and signed in.")
    typer.echo(profile)


def _quiet_window(value: str) -> tuple[int, int] | None:
    if not value:
        return None
    try:
        start, end = (datetime.strptime(part.strip(), "%H:%M") for part in value.split("-"))
    except ValueError:
        _fail("Set quiet_hours to HH:MM-HH:MM, for example 22:00-07:00.")
    return (start.hour * 60 + start.minute, end.hour * 60 + end.minute)


def _quiet_seconds(window: tuple[int, int] | None, current: datetime) -> float:
    if window is None:
        return 0
    start, end = window
    minute = current.hour * 60 + current.minute
    duration = (end - start) % 1440
    if (minute - start) % 1440 >= duration:
        return 0
    return (end - minute) % 1440 * 60 - current.second - current.microsecond / 1_000_000


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _log_cycle(result: dict, drafts: list[Draft], *, mode: str) -> None:
    counts = result["by_tray"]
    flagged = sum(draft.status == DraftStatus.FLAGGED for draft in drafts)
    saved = sum(draft.status == DraftStatus.SAVED for draft in drafts)
    typer.echo(
        f"sorted    {_n(result['triaged'], 'email', 'emails')} -> "
        f"{_n(counts.get(Tray.NEEDS_REPLY, 0), 'needs a reply', 'need a reply')} · "
        f"{counts.get(Tray.UPDATES_BILLS, 0)} updates & bills · "
        f"{counts.get(Tray.PROMOS_NEWSLETTERS, 0)} promos · {counts.get(Tray.NOISE, 0)} noise"
    )
    typer.echo(f"drafted   {_n(len(drafts), 'reply', 'replies')} in your tone · {flagged} flagged by guardrails")
    if mode == "demo":
        typer.echo("saved     nothing sent. Drafts wait for your OK.")
    elif mode == "dry-run":
        typer.echo("saved     dry run. Drafts are local for review.")
    else:
        typer.echo(f"saved     {_n(saved, 'reply', 'replies')} to mailbox Drafts. Nothing sent.")


def _run_cycle(db: DB, settings: Settings, runner: AgentRunner, *, dry_run: bool) -> None:
    from .drafter import draft_all
    from .mail_client import MailClient
    from .triage import run_triage

    typer.echo("Inboxbird is reading your inbox...")
    with MailClient(settings) as mail:
        emails = mail.fetch_unread(settings.max_emails_per_run)
        fetched = sum(db.upsert_email(email) for email in emails)
        result = run_triage(db, runner, settings)
        drafts = draft_all(db, runner, settings, mail=None if dry_run else mail)
    db.set_meta("last_run", now())
    db.audit("cli", "run", detail={"fetched": len(emails), "new": fetched, "dry_run": dry_run})
    typer.echo(f"read      {_n(len(emails), 'unread email', 'unread emails')} · {fetched} new")
    _log_cycle(result, drafts, mode="dry-run" if dry_run else "live")


@app.command()
def run(
    home: HomeOption = None,
    provider: Annotated[ProviderChoice | None, typer.Option(help="Override the configured model CLI.")] = None,
    dry_run: Annotated[bool, typer.Option(help="Fetch mail and keep drafts local, with no IMAP writes.")] = False,
    loop: Annotated[int | None, typer.Option(min=1, help="Repeat at this interval in minutes.")] = None,
) -> None:
    """Sort unread mail and prepare replies."""
    from .agent_runner import AgentError, make_runner
    from .mail_client import MailError

    settings = _settings(home, provider=provider.value if provider else None)
    if not settings.has_mailbox:
        _fail("No mailbox is configured. Run inboxbird init first.")
    quiet = _quiet_window(settings.quiet_hours) if loop else None
    try:
        runner = make_runner(settings)
        with closing(DB(settings.db_path)) as db:
            if db.get_meta("demo") == "1":
                _fail("This Inboxbird home contains sample data. Use a different --home for a real mailbox.")
            while True:
                pause = _quiet_seconds(quiet, datetime.now())
                if pause:
                    typer.echo("Quiet hours are active. Inboxbird will resume when they end.")
                while pause:
                    sleep(min(pause, 60))
                    pause = _quiet_seconds(quiet, datetime.now())
                _run_cycle(db, settings, runner, dry_run=dry_run)
                if loop is None:
                    return
                sleep(loop * 60)
    except KeyboardInterrupt:
        typer.echo("Inboxbird stopped.")
    except (MailError, OSError):
        _fail("The inbox cycle could not finish. Check the mailbox connection and data directory.")
    except AgentError:
        _fail(f"Could not use {settings.provider}. Check that the CLI is installed and signed in.")


@app.command()
def demo(home: HomeOption = None) -> None:
    """Sort a sample inbox and draft replies locally, without an account."""
    from .agent_runner import make_runner
    from .demo import seed_demo
    from .drafter import draft_all
    from .triage import run_triage

    settings = _settings(home, provider="mock")
    with closing(DB(settings.db_path)) as db:
        if db.get_meta("demo") != "1" and db.search("", limit=1):
            _fail("This Inboxbird home contains mailbox data. Choose a separate --home for the demo.")
        typer.echo("Inboxbird is reading your inbox (sample data)...")
        seed_demo(db, settings)
        runner = make_runner(settings)
        run_triage(db, runner, settings)
        draft_all(db, runner, settings)
        db.set_meta("last_run", now())
        db.audit("cli", "demo")
        summary = db.summary()
        _log_cycle({"triaged": summary["total"], "by_tray": summary["trays"]}, db.list_drafts(), mode="demo")
    hint = " (use the same --home)" if home is not None else ""
    typer.echo(f"Open the dashboard: inboxbird dashboard{hint}")


@app.command()
def dashboard(
    home: HomeOption = None,
    no_open: Annotated[bool, typer.Option("--no-open", help="Serve without launching a browser.")] = False,
) -> None:
    """Open or serve the local Inboxbird dashboard."""
    from .dashboard import serve

    settings = _settings(home)
    serve(settings, host="127.0.0.1", port=settings.dashboard_port, open_browser=not no_open)


@app.command()
def connect(yes: bool = False, dry_run: bool = False, remove: bool = False) -> None:
    """Preview and install or remove Inboxbird's agent integration."""
    from .connect import ConnectError, apply, plan_all, preview, remove_all

    changes = remove_all(dry_run=True) if remove else plan_all()
    for change in changes:
        typer.echo(preview(change))
    valid = [change for change in changes if not change.error and change.before != change.after]
    failed = any(change.error for change in changes)
    if valid and not dry_run and (yes or typer.confirm("Apply these changes?")):
        for change in valid:
            try:
                backup = apply(change)
            except ConnectError as exc:
                failed = True
                typer.echo(f"{change.target}: {exc}", err=True)
                continue
            message = "removed" if remove else "installed"
            if backup:
                message += f" (backup: {backup})"
            typer.echo(f"{change.target}: {message}")
    if failed:
        raise typer.Exit(1)


@app.command()
def status(home: HomeOption = None) -> None:
    """Show inbox counts and check your local integrations."""
    from .connect import connected_targets

    settings = _settings(home)
    with closing(DB(settings.db_path)) as db:
        summary = db.summary()
        sample = db.get_meta("demo") == "1"
    executable = shutil.which(settings.provider) if settings.provider != "mock" else None
    provider = "built in" if settings.provider == "mock" else "found" if executable else "not found"
    detected = next((name for name in ("claude", "codex") if shutil.which(name)), None)
    typer.echo(f"Inboxbird{' (sample data)' if sample else ''}")
    for tray, count in summary["trays"].items():
        typer.echo(f"  {TRAY_LABELS[Tray(tray)]}: {count}")
    typer.echo(f"Pending drafts: {summary['drafts'].get('pending', 0)}")
    typer.echo(f"Last run: {summary['last_run'] or 'never'}")
    typer.echo(f"Configured provider: {settings.provider} ({provider})")
    typer.echo(f"Model CLI found: {detected or 'none'}")
    typer.echo(f"Mailbox: {'configured' if settings.has_mailbox else 'not configured'}")
    typer.echo(f"MCP connected: {', '.join(connected_targets()) or 'none'}")


@app.command()
def mcp(home: HomeOption = None) -> None:
    """Run Inboxbird's MCP server over stdio."""
    from .mcp_server import create_server

    create_server(_settings(home, home_only=True)).run(transport="stdio")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    app()
