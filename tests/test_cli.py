import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from typer.testing import CliRunner

from inboxbird import cli, connect
from inboxbird.db import DB
from inboxbird.models import Draft, Email, Tray, Triage

runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INBOXBIRD_HOME", str(tmp_path / "data"))
    for key in ("IMAP_HOST", "IMAP_PORT", "IMAP_USER", "IMAP_PASSWORD", "PROVIDER"):
        monkeypatch.delenv(f"INBOXBIRD_{key}", raising=False)


@pytest.fixture
def integrations(monkeypatch):
    state = SimpleNamespace(mail=[], model=[], draft_clients=[], serve_args=[], failure=None)

    class MailError(Exception):
        """The fake provider refused the connection."""

    class MailClient:
        def __init__(self, settings):
            self.settings = settings

        def __enter__(self):
            state.mail.append(("login", self.settings.imap_host, self.settings.imap_user))
            if state.failure:
                raise MailError(state.failure)
            return self

        def __exit__(self, *exc):
            state.mail.append(("logout",))

        def fetch_unread(self, limit):
            state.mail.append(("unread", limit))
            return [Email("e1", "owner@inboxbird.example", "INBOX", "11", "", "lee@team.example",
                          "Pick a time", "2026-01-01", body_text="Can we meet at 10?")]

        def fetch_sent(self, limit):
            state.mail.append(("sent", limit))
            return self.fetch_unread(1)

    def make_runner(settings):
        state.model.append(settings.provider)
        return settings.provider

    def run_triage(db, model, settings):
        emails = db.untriaged()
        for email in emails:
            db.set_triage(Triage(email.id, Tray.NEEDS_REPLY, reason="They asked to schedule a call"))
        return {"triaged": len(emails), "by_tray": {"NEEDS_REPLY": len(emails)}, "agent_calls": len(emails)}

    def draft_all(db, model, settings, mail=None):
        state.draft_clients.append(mail)
        drafts = []
        for email, _, draft in db.list_tray(Tray.NEEDS_REPLY):
            if draft is None:
                draft = Draft(email.id, "Hi Lee, 10 works.")
                draft.id = db.upsert_draft(draft)
                drafts.append(draft)
        return drafts

    def seed_demo(db, settings):
        db.upsert_email(Email("sample", "owner@inboxbird.example", "INBOX", "1", "", "lee@team.example",
                             "Sample scheduling", "2026-01-01", body_text="Can we meet at 10?"))
        db.set_meta("demo", "1")
        return 1

    def write_tone_profile(markdown, path):
        path.write_text(markdown, encoding="utf-8")

    modules = {
        "mail_client": {"MailClient": MailClient, "MailError": MailError},
        "agent_runner": {"detect_provider": lambda: "codex", "make_runner": make_runner, "AgentError": RuntimeError},
        "tone_learner": {"learn_tone": lambda sent, model: "Max words: 100", "write_tone_profile": write_tone_profile},
        "triage": {"run_triage": run_triage},
        "drafter": {"draft_all": draft_all},
        "demo": {"seed_demo": seed_demo},
        "dashboard": {"serve": lambda *args, **kwargs: state.serve_args.append((args, kwargs))},
    }
    for name, attributes in modules.items():
        mod = ModuleType(f"inboxbird.{name}")
        vars(mod).update(attributes)
        monkeypatch.setitem(sys.modules, mod.__name__, mod)
    return state


def _mailbox(monkeypatch):
    monkeypatch.setenv("INBOXBIRD_IMAP_HOST", "imap.inboxbird.example")
    monkeypatch.setenv("INBOXBIRD_IMAP_USER", "owner@inboxbird.example")
    monkeypatch.setenv("INBOXBIRD_IMAP_PASSWORD", "test-password")


def test_welcome_and_help_without_other_lanes():
    welcome = runner.invoke(cli.app)
    assert welcome.exit_code == 0
    for command in ("demo", "dashboard", "connect"):
        assert f"inboxbird {command}" in welcome.output
    assert runner.invoke(cli.app, ["--help"]).exit_code == 0


def test_init_checks_login_and_saves_password_only_in_private_env(tmp_path, integrations):
    home = tmp_path / "private"
    password = "test-'\\-${literal}"
    result = runner.invoke(cli.app, ["init", "--home", str(home)],
                           input=f"imap.inboxbird.example\nowner@inboxbird.example\n{password}\n")
    assert result.exit_code == 0, result.output
    assert "IMAP login succeeded" in result.output
    assert password not in result.output
    assert "imap_password" not in (home / "inboxbird.yaml").read_text()
    settings = cli._load_settings(home)
    assert settings.provider == "codex"
    assert settings.imap_password == password
    assert cli._load_settings(home).has_mailbox
    assert integrations.mail == [("login", "imap.inboxbird.example", "owner@inboxbird.example"), ("logout",)]
    again = runner.invoke(cli.app, ["init", "--home", str(home)])
    assert again.exit_code == 1
    assert "already exist" in again.output


def test_init_login_failure_leaves_no_credentials(tmp_path, integrations):
    home = tmp_path / "private"
    integrations.failure = "test-password should stay hidden"
    result = runner.invoke(cli.app, ["init", "--home", str(home)],
                           input="imap.inboxbird.example\nowner@inboxbird.example\ntest-password\n")
    assert result.exit_code == 1
    assert "IMAP login failed" in result.output
    assert "test-password" not in result.output
    assert list(home.iterdir()) == []


def test_train_and_dry_run(tmp_path, monkeypatch, integrations):
    _mailbox(monkeypatch)
    trained = runner.invoke(cli.app, ["train"])
    assert trained.exit_code == 0, trained.output
    assert "Max words: 100" in trained.output
    assert (tmp_path / "data/tone_profile.md").read_text() == "Max words: 100"
    assert ("sent", 40) in integrations.mail

    result = runner.invoke(cli.app, ["run", "--provider", "codex", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "1 needs a reply" in result.output
    assert "Drafts are local" in result.output
    assert integrations.draft_clients == [None]
    assert integrations.model[-1] == "codex"
    with closing(DB(tmp_path / "data/inboxbird.db")) as db:
        assert db.summary()["trays"]["NEEDS_REPLY"] == 1
        assert db.get_meta("last_run")
        assert db.recent_audit()[0]["detail"]["dry_run"] is True


def test_live_run_passes_mail_client_to_drafter(monkeypatch, integrations):
    _mailbox(monkeypatch)
    result = runner.invoke(cli.app, ["run"])
    assert result.exit_code == 0, result.output
    assert len(integrations.draft_clients) == 1
    assert integrations.draft_clients[0] is not None
    assert [event[0] for event in integrations.mail] == ["login", "unread", "logout"]


def test_quiet_hours_cross_midnight_and_loop_waits(monkeypatch, tmp_path, integrations):
    _mailbox(monkeypatch)
    (tmp_path / "inboxbird.yaml").write_text('quiet_hours: "22:00-07:00"\n')
    times = iter([datetime(2026, 1, 1, 6, 59, 30), datetime(2026, 1, 1, 7)])
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(times)

    def sleep(seconds):
        calls.append(seconds)
        if len(calls) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "datetime", Clock)
    monkeypatch.setattr(cli, "sleep", sleep)
    result = runner.invoke(cli.app, ["run", "--loop", "5", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert calls == [30, 300]
    assert "Quiet hours are active" in result.output
    assert "Inboxbird stopped" in result.output
    assert cli._quiet_seconds((1320, 420), datetime(2026, 1, 1, 23)) == 8 * 3600
    assert len(integrations.draft_clients) == 1


def test_demo_status_and_dashboard_use_the_same_home(tmp_path, integrations):
    sample = tmp_path / "sample"
    for _ in range(2):
        result = runner.invoke(cli.app, ["demo", "--home", str(sample)])
        assert result.exit_code == 0, result.output
        assert "drafted   1 reply in" in result.output
        assert "Open the dashboard" in result.output
    status = runner.invoke(cli.app, ["status", "--home", str(sample)])
    assert status.exit_code == 0, status.output
    assert "Inboxbird (sample data)" in status.output
    assert "Pending drafts: 1" in status.output
    assert integrations.mail == []

    dashboard = runner.invoke(cli.app, ["dashboard", "--home", str(sample), "--no-open"])
    assert dashboard.exit_code == 0, dashboard.output
    (settings,), arguments = integrations.serve_args[0]
    assert settings.home == sample
    assert arguments == {"host": "127.0.0.1", "port": 5566, "open_browser": False}


def test_connect_command_preview_confirm_install_and_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")
    for var in ("XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(connect.shutil, "which", lambda *args, **kwargs: None)
    path = tmp_path / ".codex/config.toml"
    dry_run = runner.invoke(cli.app, ["connect", "--dry-run", "--yes"])
    assert dry_run.exit_code == 0, dry_run.output
    assert "+++ planned" in dry_run.output
    assert not path.exists()
    decline = runner.invoke(cli.app, ["connect"], input="n\n")
    assert decline.exit_code == 0, decline.output
    assert not path.exists()
    install = runner.invoke(cli.app, ["connect", "--yes"])
    assert install.exit_code == 0, install.output
    assert "[mcp_servers.inboxbird]" in path.read_text()
    remove = runner.invoke(cli.app, ["connect", "--remove", "--yes"])
    assert remove.exit_code == 0, remove.output
    assert "[mcp_servers.inboxbird]" not in path.read_text()


def test_mcp_uses_private_mailbox_settings_even_when_launched_from_a_project(tmp_path, monkeypatch):
    monkeypatch.setenv("INBOXBIRD_HOME", str(tmp_path / "data"))
    private = tmp_path / "data"
    private.mkdir()
    (private / "inboxbird.yaml").write_text("imap_host: imap.inboxbird.example\nimap_user: owner@inboxbird.example\n")
    (private / ".env").write_text("INBOXBIRD_IMAP_PASSWORD=private-test-credential\n")
    (tmp_path / "inboxbird.yaml").write_text("imap_host: imap.project.example\nimap_user: owner@project.example\n")
    (tmp_path / ".env").write_text("INBOXBIRD_IMAP_HOST=imap.project.example\n")

    assert not cli._load_settings().has_mailbox
    called = []
    module = ModuleType("inboxbird.mcp_server")

    def create_server(settings):
        called.append(settings)
        return SimpleNamespace(run=lambda *, transport: called.append(transport))

    module.create_server = create_server
    monkeypatch.setitem(sys.modules, module.__name__, module)
    result = runner.invoke(cli.app, ["mcp"])
    assert result.exit_code == 0
    assert not result.output
    settings, transport = called
    assert transport == "stdio"
    assert settings.has_mailbox
    assert settings.imap_host == "imap.inboxbird.example"
    assert settings.imap_password == "private-test-credential"


def test_project_dotenv_selects_database_home(tmp_path, monkeypatch):
    monkeypatch.delenv("INBOXBIRD_HOME")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "default"))
    (tmp_path / ".env").write_text('INBOXBIRD_HOME="project data"\nINBOXBIRD_PROVIDER=mock\n')
    result = runner.invoke(cli.app, ["status"])
    assert result.exit_code == 0 and "Configured provider: mock" in result.output
    assert (tmp_path / "project data/inboxbird.db").is_file()
    assert not (tmp_path / "default/.inboxbird").exists()
    assert "INBOXBIRD_HOME" not in cli.os.environ


def test_explicit_and_process_home_override_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("INBOXBIRD_HOME=project\n")
    monkeypatch.setenv("INBOXBIRD_HOME", str(tmp_path / "process"))
    assert runner.invoke(cli.app, ["status", "--home", "explicit"]).exit_code == 0
    assert (tmp_path / "explicit/inboxbird.db").is_file()
    assert not (tmp_path / "process").exists()
    assert runner.invoke(cli.app, ["status"]).exit_code == 0
    assert (tmp_path / "process/inboxbird.db").is_file()
    assert not (tmp_path / "project").exists()


def test_mcp_home_ignores_launch_directory_dotenv(tmp_path, monkeypatch):
    monkeypatch.delenv("INBOXBIRD_HOME")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "private"))
    (tmp_path / ".env").write_text("INBOXBIRD_HOME=project\nINBOXBIRD_PROVIDER=mock\n")
    settings = cli._load_settings(home_only=True)
    assert settings.home == tmp_path / "private/.inboxbird"
    assert settings.provider != "mock" and not (tmp_path / "project").exists()


def test_home_only_in_project_env_uses_selected_mailbox_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("INBOXBIRD_HOME")
    home = tmp_path / "chosen"
    home.mkdir()
    (tmp_path / ".env").write_text("INBOXBIRD_HOME=chosen\n")
    (home / ".env").write_text("INBOXBIRD_PROVIDER=mock\n")
    result = runner.invoke(cli.app, ["status"])
    assert result.exit_code == 0 and "Configured provider: mock" in result.output
    assert (home / "inboxbird.db").is_file()


def test_init_and_status_share_project_home(tmp_path, monkeypatch, integrations):
    monkeypatch.delenv("INBOXBIRD_HOME")
    (tmp_path / ".env").write_text("INBOXBIRD_HOME=setup\n")
    result = runner.invoke(cli.app, ["init"], input="imap.birch.example\nuser@birch.example\nlocal-test\n")
    assert result.exit_code == 0
    assert (tmp_path / "setup/inboxbird.yaml").is_file()
    assert cli._load_settings().has_mailbox
