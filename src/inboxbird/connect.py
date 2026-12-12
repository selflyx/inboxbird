"""Plan and apply user-scoped agent registrations."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import unified_diff
from pathlib import Path

_CLAUDE_CODE = "Claude Code"
_DESKTOP = "Claude Desktop"
_CODEX = "Codex"
_BEGIN = "# BEGIN Inboxbird"
_END = "# END Inboxbird"
_SKILL_MARKER = "<!-- Managed by Inboxbird -->"


class ConnectError(ValueError):
    """The target could not be changed safely."""


@dataclass
class PlannedChange:
    target: str
    path: Path | None
    before: str
    after: str
    command: list[str] | None = None
    error: str = ""
    skip: str = ""
    remove_file: bool = False
    existed: bool = False
    environment: dict[str, str] | None = field(default=None, repr=False)


def server_command() -> list[str]:
    return [sys.executable, "-m", "inboxbird", "mcp"]


def _command_entry() -> dict:
    command, *args = server_command()
    return {"command": command, "args": args}


def _context(home: Path | None, env: Mapping[str, str] | None) -> tuple[Path, Mapping[str, str]]:
    return Path.home() if home is None else Path(home), os.environ if env is None else env


def _read(path: Path) -> str | None:
    if path.is_symlink():
        raise ConnectError(f"Refusing to modify a symbolic link at {path}.")
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise ConnectError(f"Could not read {path} as UTF-8.") from exc


def _change(target: str, path: Path, before: str | None, after: str, **kwargs) -> PlannedChange:
    return PlannedChange(target, path, before or "", after, existed=before is not None, **kwargs)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return data


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _json_config(text: str | None, path: Path) -> dict:
    if text is None:
        return {}
    try:
        data = json.loads(
            text.removeprefix("\ufeff"), object_pairs_hook=_unique_keys, parse_constant=_invalid_constant,
        )
    except ValueError as exc:
        raise ConnectError(f"Invalid JSON in {path}. Fix the file before retrying.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise ConnectError(f"Expected a JSON object and an mcpServers object in {path}.")
    return data


def _same_claude_entry(current: object, wanted: dict) -> bool:
    if not isinstance(current, dict):
        return False
    normalized = {"type": "stdio"} | current
    if normalized.get("env") == {}:
        del normalized["env"]
    return normalized == wanted


def _plan_json(
    target: str, path: Path, *, remove: bool, command: list[str] | None = None,
    environment: dict[str, str] | None = None,
) -> PlannedChange:
    before = _read(path)
    data = _json_config(before, path)
    servers = data.get("mcpServers", {})
    installed = "inboxbird" in servers
    wanted = _command_entry()
    if target == _CLAUDE_CODE:
        wanted["type"] = "stdio"
    old = servers.get("inboxbird")
    same = _same_claude_entry(old, wanted) if target == _CLAUDE_CODE else old == wanted
    if remove:
        if not installed:
            return _change(target, path, before, before or "")
        del servers["inboxbird"]
    elif same:
        return _change(target, path, before, before or "")
    else:
        data.setdefault("mcpServers", {})["inboxbird"] = wanted
    after = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if before and before.startswith("\ufeff"):
        after = "\ufeff" + after
    if before and "\r\n" in before:
        after = after.replace("\n", "\r\n")
    return _change(target, path, before, after, command=command if not installed else None, environment=environment)


def _claude_code_path(home: Path, env: Mapping[str, str]) -> Path:
    config = env.get("CLAUDE_CONFIG_DIR")
    return (Path(config).expanduser() if config else home) / ".claude.json"


def plan_claude_code(
    home: Path | None = None, env: Mapping[str, str] | None = None, *,
    which: Callable[[str], str | None] | None = None, remove: bool = False,
) -> PlannedChange:
    home, env = _context(home, env)
    path = _claude_code_path(home, env)
    if remove:
        return _plan_json(_CLAUDE_CODE, path, remove=True)
    executable = which("claude") if which is not None else shutil.which("claude", path=env.get("PATH", os.defpath))
    if not executable:
        return PlannedChange(_CLAUDE_CODE, path, "", "", skip="Claude CLI is not on PATH.")
    command = [executable, "mcp", "add", "--scope", "user", "inboxbird", "--", *server_command()]
    return _plan_json(_CLAUDE_CODE, path, remove=False, command=command, environment=dict(env))


def _desktop_path(home: Path, env: Mapping[str, str], platform: str) -> Path:
    if platform == "darwin":
        folder = home / "Library" / "Application Support" / "Claude"
    elif platform == "win32":
        local = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        configs = [
            package / "LocalCache" / "Roaming" / "Claude"
            for package in (local / "Packages").glob("Claude_*")
        ]
        present = [folder for folder in configs if folder.is_dir()]
        if len(present) > 1:
            active = [folder for folder in present if (folder / "claude_desktop_config.json").is_file()]
            if len(active) != 1:
                raise ConnectError("Multiple Claude Desktop Store profiles exist. Keep only one active profile.")
            present = active
        roaming = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        folder = present[0] if present else roaming / "Claude"
    else:
        folder = Path(env.get("XDG_CONFIG_HOME") or home / ".config").expanduser() / "Claude"
    return folder / "claude_desktop_config.json"


def plan_claude_desktop(
    home: Path | None = None, env: Mapping[str, str] | None = None, *,
    platform: str | None = None, remove: bool = False,
) -> PlannedChange:
    home, env = _context(home, env)
    return _plan_json(_DESKTOP, _desktop_path(home, env, platform or sys.platform), remove=remove)


def _codex_home(home: Path, env: Mapping[str, str]) -> Path:
    return Path(env.get("CODEX_HOME") or home / ".codex").expanduser()


def _codex_doc(text: str, path: Path) -> dict:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConnectError(f"Invalid TOML in {path}. Fix the file before retrying.") from exc
    if not isinstance(data.get("mcp_servers", {}), dict):
        raise ConnectError(f"Expected an mcp_servers table in {path}.")
    return data


def _table_line(line: str) -> dict:
    if not line.lstrip().startswith("["):
        return {}
    try:
        return tomllib.loads(line)
    except tomllib.TOMLDecodeError:
        return {}


def _codex_without_entry(text: str, expected: dict, path: Path) -> str:
    lines = text.splitlines(keepends=True)
    headers = [(index, table) for index, line in enumerate(lines) if (table := _table_line(line))]
    remove = set()
    for (start, table), (end, _) in zip(headers, [*headers[1:], (len(lines), {})], strict=True):
        if "inboxbird" not in table.get("mcp_servers", {}):
            continue
        marked = start > 0 and lines[start - 1].rstrip() == _BEGIN
        remove.add(start)
        if marked:
            remove.add(start - 1)
        for i in range(start + 1, end):
            if marked and lines[i].rstrip() == _END:
                remove.add(i)
                break
            if not marked and lines[i].startswith(_BEGIN):
                break
            if marked or (lines[i].strip() and not lines[i].lstrip().startswith("#")):
                remove.add(i)
    result = "".join(line for index, line in enumerate(lines) if index not in remove)
    after = _codex_doc(result, path)
    if "mcp_servers" not in after and expected.get("mcp_servers") == {}:
        after["mcp_servers"] = {}
    # Compare parsed configs before allowing a splice, including when a multiline value resembles a header.
    if after != expected:
        raise ConnectError(f"Could not isolate the Inboxbird table in {path}. Use a standalone table header.")
    return result


def plan_codex(
    home: Path | None = None, env: Mapping[str, str] | None = None, *, remove: bool = False,
) -> PlannedChange:
    home, env = _context(home, env)
    path = _codex_home(home, env) / "config.toml"
    before = _read(path)
    text = before or ""
    expected = _codex_doc(text, path)
    servers = expected.get("mcp_servers", {})
    wanted = _command_entry()
    if (remove and "inboxbird" not in servers) or (not remove and servers.get("inboxbird") == wanted):
        return _change(_CODEX, path, before, text)
    if "inboxbird" in servers:
        del servers["inboxbird"]
        text = _codex_without_entry(text, expected, path)
    if not remove:
        newline = "\r\n" if "\r\n" in (before or "") else "\n"
        block = [
            _BEGIN, "[mcp_servers.inboxbird]", f"command = {json.dumps(wanted['command'], ensure_ascii=False)}",
            f"args = {json.dumps(wanted['args'], ensure_ascii=False)}", _END, "",
        ]
        if text and not text.endswith("\n"):
            text += newline
        text += newline.join(block)
        expected.setdefault("mcp_servers", {})["inboxbird"] = wanted
        if _codex_doc(text, path) != expected:
            raise ConnectError(f"Could not merge Inboxbird safely into {path}.")
    return _change(_CODEX, path, before, text)


def plan_skill(
    home: Path | None = None, env: Mapping[str, str] | None = None, *, remove: bool = False,
) -> list[PlannedChange]:
    home, env = _context(home, env)
    claude = Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser()
    codex = _codex_home(home, env)
    directories = [("Claude Code skill", claude)]
    if codex.is_dir() or (home / ".codex").is_dir():
        directories.append(("Codex skill", codex if codex.is_dir() else home / ".codex"))
    source = Path(__file__).resolve().parents[2] / "skill" / "SKILL.md"
    wanted = "" if remove else _read(source)
    if wanted is None:
        raise ConnectError("The Inboxbird skill is missing. Install from the checkout with pip install -e .")
    changes = []
    for target, directory in directories:
        path = directory / "skills" / "inboxbird" / "SKILL.md"
        try:
            before = _read(path)
            if before is not None and _SKILL_MARKER not in before.splitlines():
                raise ConnectError(f"An existing skill at {path} is not managed by Inboxbird.")
            changes.append(_change(target, path, before, wanted, remove_file=remove))
        except ConnectError as exc:
            changes.append(PlannedChange(target, path, "", "", error=str(exc)))
    return changes


def _plans(home: Path | None, env: Mapping[str, str] | None, *, remove: bool) -> list[PlannedChange]:
    changes = []
    for target, planner in (
        (_CLAUDE_CODE, plan_claude_code), (_DESKTOP, plan_claude_desktop), (_CODEX, plan_codex),
        ("Skills", plan_skill),
    ):
        try:
            result = planner(home, env, remove=remove)
            changes.extend(result if isinstance(result, list) else [result])
        except ConnectError as exc:
            changes.append(PlannedChange(target, None, "", "", error=str(exc)))
    return changes


def plan_all(home: Path | None = None, env: Mapping[str, str] | None = None) -> list[PlannedChange]:
    return _plans(home, env, remove=False)


def remove_all(
    home: Path | None = None, env: Mapping[str, str] | None = None, *, dry_run: bool = False,
) -> list[PlannedChange]:
    changes = _plans(home, env, remove=True)
    if not dry_run:
        for change in changes:
            if not change.error:
                try:
                    apply(change)
                except ConnectError as exc:
                    change.error = str(exc)
    return changes


def _atomic_write(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(contents.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def apply(change: PlannedChange, *, runner=None) -> Path | None:
    """Apply a previewed change, keeping a private copy of any existing file."""
    if change.error:
        raise ConnectError(change.error)
    path = change.path
    if path is None or change.before == change.after:
        return None
    current = _read(path)
    expected = change.before if change.existed else None
    if current != expected:
        raise ConnectError(f"{path} changed after preview. Preview the changes again.")
    backup = None
    try:
        if current is not None:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            backup = path.with_name(f"{path.name}.{stamp}.bak")
            _atomic_write(backup, current)
        if change.command:
            if runner is None and path != _claude_code_path(Path.home(), change.environment or os.environ):
                raise ConnectError("Claude CLI can register only in its own user profile.")
            execute = runner if runner is not None else subprocess.run
            execute(change.command, env=change.environment, capture_output=True, check=True, timeout=30)
            actual = _json_config(_read(path), path)
            installed = actual.get("mcpServers", {}).get("inboxbird")
            if not _same_claude_entry(installed, _command_entry() | {"type": "stdio"}):
                raise ConnectError("Claude CLI finished but its Inboxbird registration could not be verified.")
        elif change.remove_file:
            path.unlink()
        else:
            _atomic_write(path, change.after)
    except (OSError, subprocess.SubprocessError) as exc:
        suffix = f" The original is backed up at {backup}." if backup else ""
        raise ConnectError(f"Could not update {path}.{suffix}") from exc
    return backup


def _entry(change: PlannedChange, text: str) -> object:
    if change.target == _CODEX:
        return tomllib.loads(text).get("mcp_servers", {}).get("inboxbird")
    return json.loads(text.removeprefix("\ufeff") or "{}").get("mcpServers", {}).get("inboxbird")


def preview(change: PlannedChange) -> str:
    if change.error or change.skip:
        return f"{change.target}: {change.error or change.skip}"
    if change.before == change.after:
        return f"{change.target}: no change."
    if change.target in {_CLAUDE_CODE, _DESKTOP, _CODEX}:
        # Registrations and adjacent settings can contain access tokens. Print only the entry we're installing.
        before = ["inboxbird = (existing configuration hidden)"] if _entry(change, change.before) is not None else []
        new = _entry(change, change.after)
        after = [f"inboxbird = {json.dumps(new, ensure_ascii=False)}"] if new is not None else []
    else:
        before, after = change.before.splitlines(), change.after.splitlines()
    diff = unified_diff(before, after, fromfile="current", tofile="planned", n=0, lineterm="")
    result = "\n".join((f"{change.target}: {change.path}", *diff))
    if change.command is not None:
        result += f"\n  Command: {subprocess.list2cmdline(change.command)}"
    return result


def connected_targets(home: Path | None = None, env: Mapping[str, str] | None = None) -> list[str]:
    home, env = _context(home, env)
    readers = (
        (_CLAUDE_CODE, lambda: _claude_code_path(home, env), _json_config, "mcpServers"),
        (_DESKTOP, lambda: _desktop_path(home, env, sys.platform), _json_config, "mcpServers"),
        (_CODEX, lambda: _codex_home(home, env) / "config.toml", _codex_doc, "mcp_servers"),
    )
    connected = []
    for target, resolve, parse, key in readers:
        try:
            path = resolve()
            contents = _read(path)
            if contents is not None and "inboxbird" in parse(contents, path).get(key, {}):
                connected.append(target)
        except ConnectError:
            continue
    return connected
