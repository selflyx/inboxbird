import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from inboxbird import agent_runner
from inboxbird.agent_runner import AgentError, AgentRunner, detect_provider, make_runner
from inboxbird.config import Settings


def executable(provider):
    versions = {"claude", "claude.exe", "codex", "codex.exe"}
    return os.path.abspath(provider) if provider in versions else None


def finished(args, stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


def test_detect_and_configure_provider(tmp_path):
    assert detect_provider(executable) == "claude"
    assert detect_provider(lambda name: executable(name) if name.startswith("codex") else None) == "codex"
    assert detect_provider(lambda _: None) is None
    settings = Settings(home=tmp_path, provider="mock", agent_timeout_seconds=17, agent_min_interval_seconds=0.2)
    runner = make_runner(settings)
    assert (runner.provider, runner.timeout, runner.min_interval) == ("mock", 17, 0.2)


def test_claude_probes_once_and_isolates_requests(monkeypatch):
    for key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PROJECT_DIR", "INBOXBIRD_IMAP_PASSWORD",
                "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OLDPWD"):
        monkeypatch.setenv(key, "secret fixture")
    prompts = ["mail with {quotes} & newlines\nPrivate!", "second example"]
    requests = []
    probes = []
    help_text = "--setting-sources --strict-mcp-config --tools --no-session-persistence --safe-mode-extra"

    def fake_run(args, **kwargs):
        assert kwargs["env"]["PWD"] == str(kwargs["cwd"])
        for secret in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PROJECT_DIR", "INBOXBIRD_IMAP_PASSWORD",
                       "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OLDPWD"):
            assert secret not in kwargs["env"]
        assert kwargs["timeout"] == 120
        assert not list(kwargs["cwd"].iterdir())
        if args[-1] == "--help":
            probes.append(args)
            return finished(args, stdout=help_text)
        assert args[1:] == [
            "-p", "--output-format", "json", "--setting-sources", "", "--strict-mcp-config", "--tools", "",
            "--no-session-persistence",
        ]
        requests.append((kwargs["input"], kwargs["cwd"]))
        return finished(args, stdout=json.dumps({"result": "  Short answer.  "}))

    for prompt in prompts:
        assert AgentRunner("claude", which=executable, run=fake_run, min_interval=0).ask(prompt) == "Short answer."
    assert len(probes) == 1
    assert [prompt for prompt, _ in requests] == prompts
    dirs = {cwd for _, cwd in requests}
    assert len(dirs) == 2
    assert all(not cwd.exists() for cwd in dirs)


def test_claude_enables_supported_safe_mode():
    def fake_run(args, **kwargs):
        if args[-1] == "--help":
            return finished(args, stdout="--safe-mode --disable-slash-commands")
        assert "--safe-mode" in args and "--disable-slash-commands" in args
        return finished(args, stdout='{"result": "ready"}')

    assert AgentRunner("claude", which=executable, run=fake_run, min_interval=0).ask("test") == "ready"


def test_windows_falls_back_to_npm_shim(monkeypatch):
    monkeypatch.setattr(agent_runner, "os", SimpleNamespace(
        name="nt", path=agent_runner.os.path, environ={"COMSPEC": "cmd.exe", "CLAUDECODE": "parent"},
    ))
    names = []

    def which(name):
        names.append(name)
        return r"C:\Test Path & More\claude.cmd" if name == "claude.cmd" else None

    def fake_run(command, **kwargs):
        assert command.startswith('cmd.exe /d /v:off /s /c ""%INBOXBIRD_CLI_SHIM%"')
        assert kwargs["env"]["INBOXBIRD_CLI_SHIM"].endswith(r"\claude.cmd")
        if "--help" in command:
            return finished(command, stdout="--tools")
        assert kwargs["input"] == "100% [data] & test"
        assert kwargs["input"] not in command
        assert ' --tools ""' in command
        return finished(command, stdout='{"result": "ready"}')

    assert AgentRunner("claude", which=which, run=fake_run, min_interval=0).ask("100% [data] & test") == "ready"
    assert names == ["claude.exe", "claude.cmd"]


def test_codex_uses_output_file_and_supported_options():
    def fake_run(args, **kwargs):
        assert args[1] == "exec"
        if args[-1] == "--help":
            return finished(args, stderr="--skip-git-repo-check --sandbox --output-last-message --ignore-user-config")
        assert args[2:8] == [
            "--skip-git-repo-check", "--ignore-user-config", "--sandbox", "read-only", "--output-last-message",
            str(kwargs["cwd"] / "reply.txt"),
        ]
        assert "--ephemeral" not in args
        assert args[-1] == "-"
        assert kwargs["input"] == "Private message."
        Path(args[-2]).write_text("File answer.\n", encoding="utf-8")
        return finished(args, stdout="Log events")

    runner = AgentRunner("codex", which=executable, run=fake_run, min_interval=0)
    assert runner.ask("Private message.") == "File answer."


def test_codex_refuses_to_run_without_read_only_sandbox():
    def fake_run(args, **kwargs):
        assert args[-1] == "--help"
        return finished(args, stdout="--output-last-message")

    with pytest.raises(AgentError, match="read-only"):
        AgentRunner("codex", which=executable, run=fake_run).ask("Private message.")


def test_codex_missing_reply_is_actionable():
    def fake_run(args, **kwargs):
        return finished(args, stdout="--sandbox --output-last-message" if args[-1] == "--help" else "log")

    with pytest.raises(AgentError, match="readable reply"):
        AgentRunner("codex", which=executable, run=fake_run, min_interval=0).ask("Private message.")


@pytest.mark.parametrize(("provider", "hint"), [("claude", "Claude Pro or Max"), ("codex", "@openai/codex")])
def test_missing_cli_mentions_install_and_login(provider, hint):
    with pytest.raises(AgentError, match=hint):
        AgentRunner(provider, which=lambda _: None).ask("Private message.")


def test_timeout_has_no_subprocess_details():
    def fake_run(args, **kwargs):
        if args[-1] == "--help":
            return finished(args)
        raise subprocess.TimeoutExpired(args, kwargs["timeout"], output="private details")

    with pytest.raises(AgentError, match=r"timed out after 7 seconds") as exc:
        AgentRunner("claude", which=executable, run=fake_run, min_interval=0, timeout=7).ask("Private.")
    assert "private details" not in str(exc.value)


@pytest.mark.parametrize("result", [
    'not an envelope', '{"is_error": true, "result": "private details"}', '{"result": ""}', '[]',
])
def test_claude_bad_envelopes_are_actionable(result):
    def fake_run(args, **kwargs):
        return finished(args, stdout=result if args[-1] != "--help" else "")

    with pytest.raises(AgentError, match="Claude Pro or Max") as exc:
        AgentRunner("claude", which=executable, run=fake_run, min_interval=0).ask("Private.")
    assert "private details" not in str(exc.value)


def test_throttle_is_shared_across_instances(monkeypatch):
    now = 10.0
    starts = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def fake_run(args, **kwargs):
        if args[-1] == "--help":
            return finished(args)
        starts.append(now)
        sleep(0.25)
        return finished(args, stdout='{"result": "ok"}')

    monkeypatch.setattr(agent_runner, "_LAST_CALL", None)
    monkeypatch.setattr(agent_runner, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    for _ in range(3):
        AgentRunner("claude", which=executable, run=fake_run, min_interval=2).ask("Private.")
    assert starts == [10.0, 12.0, 14.0]


@pytest.mark.parametrize("text, expected", [
    ('before\n\x60\x60\x60json\n[{"x": 1}]\n\x60\x60\x60\nafter', [{"x": 1}]),
    ('Before {bad JSON} {"text": "(a) [b] and }"} afterward: []', {"text": "(a) [b] and }"}),
    ('{"x": true}', {"x": True}),
    ('\n[]\n', []),
])
def test_ask_json_accepts_first_valid_collection(monkeypatch, text, expected):
    runner = AgentRunner("mock")
    monkeypatch.setattr(runner, "ask", lambda _: text)
    assert runner.ask_json("test") == expected


@pytest.mark.parametrize("reply", ["[]", "still not JSON"])
def test_ask_json_retries_once(monkeypatch, reply):
    runner = AgentRunner("mock")
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return "[NaN] and other invalid text" if len(prompts) == 1 else reply

    monkeypatch.setattr(runner, "ask", ask)
    if reply == "[]":
        assert runner.ask_json("test") == []
    else:
        with pytest.raises(AgentError, match="after two attempts"):
            runner.ask_json("test")
    assert prompts == ["test", "test\n\nReturn only valid JSON."]


def test_ask_json_retries_an_empty_cli_reply():
    replies = iter(["", "[]"])

    def fake_run(args, **kwargs):
        if args[-1] == "--help":
            return finished(args)
        return finished(args, stdout=json.dumps({"result": next(replies)}))

    assert AgentRunner("claude", which=executable, run=fake_run, min_interval=0).ask_json("test") == []


def test_mock_tone_never_calls_an_external_process():
    def forbidden(*args, **kwargs):
        pytest.fail("Mock must not invoke a CLI")

    runner = AgentRunner("mock", which=forbidden, run=forbidden)
    profile = runner.ask("### inboxbird-task: tone\n\n<style samples go here>")
    assert profile.startswith("Max words: ")
    assert all(field in profile for field in ("Greeting:", "Sign-off:", "## Style rules", "## Examples"))
