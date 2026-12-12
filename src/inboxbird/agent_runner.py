"""Run subscription-backed CLIs with mail on stdin, or use the offline demo provider."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .config import Settings


class AgentError(Exception):
    """The provider could not complete a request."""


class _InvalidJSON(AgentError):
    """The provider replied twice without a usable JSON value."""


class _EmptyReply(AgentError):
    """The provider completed the request without returning any text."""


_HINTS = {
    "claude": "Install Claude Code from https://code.claude.com/docs/en/setup. "
    "Run `claude` once and sign in with your Claude Pro or Max plan.",
    "codex": "Install Codex with `npm i -g @openai/codex`. Run `codex login` and sign in with ChatGPT.",
}
_CLAUDE_FLAGS = {
    "--setting-sources": [""],
    "--strict-mcp-config": [],
    "--tools": [""],
    "--no-session-persistence": [],
    "--disable-slash-commands": [],
    "--safe-mode": [],
}
_CODEX_FLAGS = ("--skip-git-repo-check", "--ignore-user-config", "--ephemeral")
_PRIVATE_ENV = {
    "CLAUDECODE",
    "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_SIMPLE",
    "CLAUDE_ENV_FILE",
    "CLAUDE_PROJECT_DIR",
    "INBOXBIRD_IMAP_PASSWORD",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "OLDPWD",
}
_CALL_LOCK = threading.Lock()
_LAST_CALL: float | None = None
_HELP_FLAGS: dict[tuple[str, str, Any], frozenset[str]] = {}


def _executable(provider: str, which) -> str | None:
    if os.name == "nt":
        # Prefer the native launcher when both it and an npm batch shim are installed.
        return which(f"{provider}.exe") or which(f"{provider}.cmd") or which(provider)
    return which(provider)


def detect_provider(which=shutil.which) -> str | None:
    return next((provider for provider in _HINTS if _executable(provider, which)), None)


def make_runner(settings: Settings) -> AgentRunner:
    return AgentRunner(
        settings.provider,
        timeout=settings.agent_timeout_seconds,
        min_interval=settings.agent_min_interval_seconds,
    )


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {value}")


# Adapted from MailForge (MIT-0), src/mailforge/llm/structured.py
def _first_json(text: str) -> Any:
    decoder = json.JSONDecoder(parse_constant=_reject_json_constant)
    for match in re.finditer(r"[\[{]", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except (ValueError, RecursionError):
            continue
        return value
    raise ValueError("No JSON object or array")


class AgentRunner:
    def __init__(self, provider: str, *, timeout: int = 120, min_interval: float = 2.0,
                 which=shutil.which, run=subprocess.run):
        if provider not in (*_HINTS, "mock"):
            raise AgentError(f"Unknown agent provider: {provider}")
        self.provider = provider
        self.timeout = timeout
        self.min_interval = max(0.0, min_interval)
        self._which = which
        self._run = run

    def _invoke(self, args: list[str], cwd: Path, prompt: str = "") -> subprocess.CompletedProcess[str]:
        env = {key: value for key, value in os.environ.items() if key.upper() not in _PRIVATE_ENV}
        env["PWD"] = str(cwd)
        command: list[str] | str = args
        if os.name == "nt" and args[0].lower().endswith((".cmd", ".bat")):
            # The prompt is never interpreted by cmd.exe. Expansion of the launcher path is non-recursive.
            env["INBOXBIRD_CLI_SHIM"] = args[0]
            cmd = subprocess.list2cmdline([env.get("COMSPEC", "cmd.exe"), "/d", "/v:off", "/s", "/c"])
            command = f'{cmd} ""%INBOXBIRD_CLI_SHIM%" {subprocess.list2cmdline(args[1:])}"'
        try:
            return self._run(
                command, input=prompt, cwd=cwd, env=env, timeout=self.timeout,
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
        except subprocess.TimeoutExpired:
            raise AgentError(f"{self.provider} timed out after {self.timeout:g} seconds.") from None
        except OSError:
            raise AgentError(f"Could not start {self.provider}. {_HINTS[self.provider]}") from None

    def _flags(self, executable: str, cwd: Path) -> frozenset[str]:
        key = (self.provider, executable, self._run)
        if key not in _HELP_FLAGS:
            subcommand = ["exec"] if self.provider == "codex" else []
            help_result = self._invoke([executable, *subcommand, "--help"], cwd)
            if help_result.returncode:
                raise AgentError(f"Could not check {self.provider} CLI options. {_HINTS[self.provider]}")
            help_text = "\n".join((help_result.stdout or "", help_result.stderr or ""))
            _HELP_FLAGS[key] = frozenset(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", help_text))
        return _HELP_FLAGS[key]

    def _arguments(self, executable: str, flags: frozenset[str], result_path: Path) -> list[str]:
        if self.provider == "claude":
            args = [executable, "-p", "--output-format", "json"]
            for flag, values in _CLAUDE_FLAGS.items():
                if flag in flags:
                    args.extend([flag, *values])
            return args

        required = {"--sandbox", "--output-last-message"}
        if not required <= flags:
            raise AgentError("This Codex version lacks read-only execution or last-message output. "
                             + _HINTS["codex"])
        args = [executable, "exec", *(flag for flag in _CODEX_FLAGS if flag in flags)]
        # A relative file argument keeps user-controlled temp paths out of the batch command line.
        output = result_path.name if os.name == "nt" and executable.lower().endswith(
            (".cmd", ".bat")
        ) else str(result_path)
        return [*args, "--sandbox", "read-only", "--output-last-message", output, "-"]

    def ask(self, prompt: str) -> str:
        if self.provider == "mock":
            from .triage import _mock_answer

            return _mock_answer(prompt)

        executable = _executable(self.provider, self._which)
        if not executable:
            raise AgentError(f"{self.provider} was not found on PATH. {_HINTS[self.provider]}")
        executable = os.path.abspath(executable)

        global _LAST_CALL
        with tempfile.TemporaryDirectory(prefix="inboxbird-") as directory:
            cwd = Path(directory)
            result_path = cwd / "reply.txt"
            with _CALL_LOCK:
                flags = self._flags(executable, cwd)
                args = self._arguments(executable, flags, result_path)
                if _LAST_CALL is not None:
                    delay = self.min_interval - (time.monotonic() - _LAST_CALL)
                    if delay > 0:
                        time.sleep(delay)
                _LAST_CALL = time.monotonic()
                result = self._invoke(args, cwd, prompt)
            if result.returncode:
                raise AgentError(f"{self.provider} exited with code {result.returncode}. {_HINTS[self.provider]}")
            return self._reply(result, result_path)

    def _reply(self, result: subprocess.CompletedProcess[str], result_path: Path) -> str:
        if self.provider == "codex":
            try:
                reply = result_path.read_text(encoding="utf-8-sig").strip()
            except (OSError, UnicodeError):
                raise AgentError("Codex did not write a readable reply. " + _HINTS["codex"]) from None
        else:
            try:
                envelope = json.loads(result.stdout or "")
            except ValueError:
                raise AgentError("Claude returned an unreadable JSON reply. " + _HINTS["claude"]) from None
            if not isinstance(envelope, dict) or envelope.get("is_error"):
                raise AgentError("Claude reported an error. " + _HINTS["claude"])
            value = envelope.get("result")
            reply = value.strip() if isinstance(value, str) else ""
        if not reply:
            raise _EmptyReply(f"{self.provider} returned an empty reply. {_HINTS[self.provider]}")
        return reply

    def ask_json(self, prompt: str) -> Any:
        for request in (prompt, f"{prompt}\n\nReturn only valid JSON."):
            try:
                return _first_json(self.ask(request))
            except (ValueError, _EmptyReply):
                continue
        raise _InvalidJSON(f"{self.provider} did not return a JSON object or array after two attempts.")
