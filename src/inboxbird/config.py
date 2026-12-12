"""Settings: inboxbird.yaml (cwd, then INBOXBIRD_HOME) + environment / .env. Owner: base.

Secrets (the IMAP password) come only from the environment or .env, never from the yaml file.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

Provider = Literal["claude", "codex", "mock"]


def home_dir() -> Path:
    """~/.inboxbird, or INBOXBIRD_HOME. Created on first use, private to the user."""
    path = Path(os.environ.get("INBOXBIRD_HOME") or Path.home() / ".inboxbird").expanduser()
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass  # Windows: ACLs, not mode bits
    return path


class Settings(BaseModel):
    provider: Provider = "claude"
    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = Field(default="", repr=False)
    inbox_folder: str = "INBOX"
    drafts_folder: str = ""          # "" = discover via RFC 6154 \Drafts
    sent_folder: str = ""            # "" = discover via RFC 6154 \Sent
    archive_folder: str = ""         # "" = discover \Archive or \All; Gmail archive = remove from INBOX
    max_emails_per_run: int = 50
    sent_sample_size: int = 40       # emails the tone learner reads
    agent_timeout_seconds: int = 120
    agent_min_interval_seconds: float = 2.0   # throttle between CLI calls, protects the user's plan
    agent_batch_size: int = 10       # emails per classify call
    vip_senders: list[str] = Field(default_factory=list)        # addresses or @domains, always NEEDS_REPLY
    link_allowlist: list[str] = Field(default_factory=list)     # domains a draft may link to
    quiet_hours: str = ""            # "22:00-07:00": `run --loop` sleeps inside this window
    dashboard_port: int = 5566
    home: Path = Field(default_factory=home_dir)

    @property
    def db_path(self) -> Path:
        return self.home / "inboxbird.db"

    @property
    def tone_profile_path(self) -> Path:
        return self.home / "tone_profile.md"

    @property
    def has_mailbox(self) -> bool:
        return bool(self.imap_host and self.imap_user and self.imap_password)


_ENV = {
    "INBOXBIRD_PROVIDER": "provider",
    "INBOXBIRD_IMAP_HOST": "imap_host",
    "INBOXBIRD_IMAP_PORT": "imap_port",
    "INBOXBIRD_IMAP_USER": "imap_user",
    "INBOXBIRD_IMAP_PASSWORD": "imap_password",
}


def load_settings(config_path: Path | None = None, **overrides) -> Settings:
    """yaml < environment < explicit overrides (CLI flags)."""
    load_dotenv(Path.cwd() / ".env", override=False)
    candidates = [config_path] if config_path else [Path.cwd() / "inboxbird.yaml", home_dir() / "inboxbird.yaml"]
    data: dict = {}
    for path in candidates:
        if path and path.is_file():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            data.pop("imap_password", None)  # never from a file that might be committed
            break
    for env, key in _ENV.items():
        if os.environ.get(env):
            data[key] = os.environ[env]
    data.update({k: v for k, v in overrides.items() if v is not None})
    return Settings(**data)
