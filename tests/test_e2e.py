import asyncio
from contextlib import closing
from importlib.util import find_spec
from time import perf_counter

import pytest
from fastapi.testclient import TestClient
from test_mcp import call_mcp_stdio
from typer.testing import CliRunner

from inboxbird.cli import app
from inboxbird.config import Settings
from inboxbird.db import DB
from inboxbird.models import DraftStatus, Tray


def test_demo_dashboard_and_mcp(tmp_path, monkeypatch):
    required = ("mail_client", "tone_learner", "demo", "agent_runner", "triage", "drafter", "dashboard")
    missing = [name for name in required if find_spec(f"inboxbird.{name}") is None]
    if missing:
        pytest.skip(f"Run after merging the other lanes. Missing modules: {', '.join(missing)}")

    from inboxbird.dashboard import create_app

    monkeypatch.chdir(tmp_path)
    started = perf_counter()
    result = CliRunner().invoke(app, ["demo", "--home", str(tmp_path)])
    assert result.exit_code == 0, (result.output, result.exception)
    assert perf_counter() - started < 10
    with closing(DB(tmp_path / "inboxbird.db")) as db:
        assert len(db.search("", limit=26)) == 25
        summary = db.summary()
        assert summary["total"] == 25
        assert summary["untriaged"] == 0
        assert summary["trays"] == {"NEEDS_REPLY": 7, "UPDATES_BILLS": 6, "PROMOS_NEWSLETTERS": 7, "NOISE": 5}
        assert all(draft and draft.status == DraftStatus.PENDING for _, _, draft in db.list_tray(Tray.NEEDS_REPLY))
        assert summary["drafts"]["flagged"] == 0
        assert summary["drafts"]["pending"] == 7

    settings = Settings(home=tmp_path, provider="mock")
    token = "test-dashboard-token"
    with TestClient(create_app(settings, token), base_url="http://127.0.0.1") as client:
        headers = {"X-Inboxbird-Token": token}
        response = client.get("/api/summary", headers=headers)
        assert response.status_code == 200
        assert response.json()["trays"] == summary["trays"]
        assert client.get("/api/health", headers=headers).status_code == 200

    mcp_summary = asyncio.run(call_mcp_stdio(tmp_path, "inbox_summary"))
    assert mcp_summary["trays"] == summary["trays"]
    assert mcp_summary["drafts"]["pending"] == 7
