import json
import sys
import tomllib

import pytest

from inboxbird import connect


def test_fresh_install_and_remove(tmp_path):
    (tmp_path / ".codex").mkdir()
    changes = connect.plan_all(tmp_path, {})
    for change in changes:
        assert not change.error
        assert connect.apply(change) is None

    assert connect.server_command() == [sys.executable, "-m", "inboxbird", "mcp"]
    desktop = connect.plan_claude_desktop(tmp_path, {}).path
    codex = tmp_path / ".codex/config.toml"
    installed = {"command": sys.executable, "args": ["-m", "inboxbird", "mcp"]}
    assert json.loads(desktop.read_text())["mcpServers"]["inboxbird"] == installed
    assert tomllib.loads(codex.read_text())["mcp_servers"]["inboxbird"] == installed
    assert "# BEGIN Inboxbird" in codex.read_text()
    for agent in (".claude", ".codex"):
        skill = tmp_path / agent / "skills/inboxbird/SKILL.md"
        assert skill.read_text(encoding="utf-8").startswith("---\nname: inboxbird\n")

    assert connect.connected_targets(tmp_path, {}) == ["Claude Desktop", "Codex"]
    for change in connect.plan_all(tmp_path, {}):
        assert change.before == change.after

    assert not any(change.error for change in connect.remove_all(tmp_path, {}))
    assert connect.connected_targets(tmp_path, {}) == []
    for agent in (".claude", ".codex"):
        assert not (tmp_path / agent / "skills/inboxbird/SKILL.md").exists()


def test_claude_cli_fresh_registration_and_existing_backups(tmp_path):
    path = tmp_path / ".claude.json"
    original = '{"mcpServers":{"other":{"command":"other"}},"session":{"mode":"user"}}\n'
    path.write_text(original)
    change = connect.plan_claude_code(tmp_path, {}, which=lambda name: "claude.exe")
    expected = ["claude.exe", "mcp", "add", "--scope", "user", "inboxbird", "--", *connect.server_command()]
    assert change.command == expected

    def fake_cli(argv, **kwargs):
        assert argv == expected
        assert kwargs == {"env": {}, "capture_output": True, "check": True, "timeout": 30}
        assert next(tmp_path.glob(".claude.json.*.bak")).read_text() == original
        data = json.loads(change.after)
        data["mcpServers"]["inboxbird"]["env"] = {}
        path.write_text(json.dumps(data))

    backup = connect.apply(change, runner=fake_cli)
    assert backup.read_text() == original
    verified = connect.plan_claude_code(tmp_path, {}, which=lambda name: "claude.exe")
    assert verified.before == verified.after
    assert "Claude Code" in connect.connected_targets(tmp_path, {})

    document = json.loads(path.read_text())
    document["mcpServers"]["inboxbird"]["command"] = "stale-python"
    path.write_text(json.dumps(document))
    update = connect.plan_claude_code(tmp_path, {}, which=lambda name: "claude.exe")
    assert update.command is None
    connect.apply(update)
    connect.remove_all(tmp_path, {})
    assert json.loads(path.read_text()) == json.loads(original)


def test_json_update_keeps_other_entries_and_preview_hides_secrets(tmp_path):
    change = connect.plan_claude_desktop(tmp_path, {}, platform="darwin")
    path = change.path
    assert path == tmp_path / "Library/Application Support/Claude/claude_desktop_config.json"
    path.parent.mkdir(parents=True)
    original = {
        "mcpServers": {"other": {"url": "https://other.example"}, "inboxbird": {"env": {"TOKEN": "test-secret"}}},
        "flags": {"enabled": True},
    }
    encoded = json.dumps(original).encode()
    path.write_bytes(encoded)
    change = connect.plan_claude_desktop(tmp_path, {}, platform="darwin")
    assert "test-secret" not in connect.preview(change)
    backup = connect.apply(change)
    assert backup.read_bytes() == encoded
    result = json.loads(path.read_text())
    assert result["mcpServers"]["other"] == original["mcpServers"]["other"]
    assert result["mcpServers"]["inboxbird"]["command"] == sys.executable
    assert result["flags"] == original["flags"]

    remove = connect.plan_claude_desktop(tmp_path, {}, platform="darwin", remove=True)
    connect.apply(remove)
    assert json.loads(path.read_text()) == {
        "mcpServers": {"other": {"url": "https://other.example"}}, "flags": {"enabled": True},
    }


@pytest.mark.parametrize("invalid", ["{", "", '{"mcpServers":[]}', '{"mcpServers":{},"mcpServers":{}}'])
def test_refuses_invalid_desktop_json(tmp_path, invalid):
    change = connect.plan_claude_desktop(tmp_path, {}, platform="linux")
    change.path.parent.mkdir(parents=True)
    change.path.write_text(invalid)
    with pytest.raises(connect.ConnectError, match="JSON|mcpServers"):
        connect.plan_claude_desktop(tmp_path, {}, platform="linux")
    assert change.path.read_text() == invalid
    assert not list(change.path.parent.glob("*.bak"))


def test_windows_desktop_msix_and_roaming_paths(tmp_path):
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    change = connect.plan_claude_desktop(tmp_path, env, platform="win32")
    assert change.path == tmp_path / "Roaming/Claude/claude_desktop_config.json"
    profile = tmp_path / "Local/Packages/Claude_test/LocalCache/Roaming/Claude"
    profile.mkdir(parents=True)
    change = connect.plan_claude_desktop(tmp_path, env, platform="win32")
    assert change.path == profile / "claude_desktop_config.json"


def test_codex_updates_unmarked_block_and_preserves_other_sections(tmp_path):
    custom = tmp_path / "codex-config"
    custom.mkdir()
    env = {"CODEX_HOME": str(custom)}
    path = custom / "config.toml"
    other_data = '# Local preferences\r\nmodel = "test"\r\n'
    other_server = '\r\n# Other server settings\r\n[mcp_servers.other]\r\ncommand = "other"\r\n'
    original = other_data + (
        '\r\n[mcp_servers."inboxbird"]\r\ncommand = "old"\r\n'
        '[mcp_servers.inboxbird.env]\r\nTOKEN = "hidden-secret"\r\n'
    ) + other_server
    path.write_bytes(original.encode())
    change = connect.plan_codex(tmp_path, env)
    assert other_data in change.after
    assert other_server in change.after
    assert "hidden-secret" not in connect.preview(change)
    backup = connect.apply(change)
    assert backup.read_bytes() == original.encode()
    assert tomllib.loads(change.after)["mcp_servers"]["inboxbird"]["command"] == sys.executable

    connect.apply(connect.plan_codex(tmp_path, env, remove=True))
    result = path.read_bytes().decode()
    assert other_server in result
    assert tomllib.loads(result) == {"model": "test", "mcp_servers": {"other": {"command": "other"}}}


def test_invalid_toml_does_not_block_other_targets(tmp_path):
    path = tmp_path / ".codex/config.toml"
    path.parent.mkdir()
    path.write_text("[unfinished\n")
    changes = connect.plan_all(tmp_path, {})
    by_target = {change.target: change for change in changes}
    assert "Invalid TOML" in by_target["Codex"].error
    assert not by_target["Claude Desktop"].error
    with pytest.raises(connect.ConnectError, match="Invalid TOML"):
        connect.apply(by_target["Codex"])
    assert path.read_text() == "[unfinished\n"


def test_removal_leaves_other_skills_and_stale_preview_cannot_write(tmp_path):
    skill = tmp_path / ".claude/skills/inboxbird/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Unrelated skill")
    assert any(change.error for change in connect.remove_all(tmp_path, {}))
    assert skill.read_text() == "Unrelated skill"

    change = connect.plan_codex(tmp_path, {})
    change.path.parent.mkdir()
    change.path.write_text('model = "new"\n')
    with pytest.raises(connect.ConnectError, match="changed after preview"):
        connect.apply(change)
    assert change.path.read_text() == 'model = "new"\n'
