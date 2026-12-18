import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import cf_coach.mcp_server as mcp_server
from cf_coach.agent.schemas import TOOLS
from cf_coach.mcp_server import Contexts, build_server, call_tool

T0 = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)


class FakeSession:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def contexts():
    return Contexts(FakeSession, Clock())


def listed_tools(server) -> dict:
    return {t.name: t for t in asyncio.run(server.list_tools())}


# ---------- the tools the client sees ----------

def test_the_server_offers_start_plan_and_the_agents_six_tools(contexts):
    assert set(listed_tools(build_server(contexts))) == {"start_plan", *TOOLS}


@pytest.mark.parametrize("name", list(TOOLS))
def test_each_tool_takes_handle_plus_exactly_the_agent_tools_arguments(contexts, name):
    schema = listed_tools(build_server(contexts))[name].input_schema
    assert set(schema["properties"]) == {"handle", *TOOLS[name][1].model_fields}
    assert "handle" in schema["required"]


def test_only_start_plan_and_save_plan_write(contexts):
    tools = listed_tools(build_server(contexts))
    writers = {n for n, t in tools.items() if not t.annotations.read_only_hint}
    assert writers == {"start_plan", "save_plan"}


# ---------- one context per handle ----------

def test_get_reuses_a_handles_context_case_insensitively(contexts):
    a = contexts.get("TitanCoder1258")
    assert contexts.get("titancoder1258") is a
    assert a.made_by == "mcp" and a.intent == "plan" and a.count == 5   # the default limits


def test_handles_do_not_share_a_context(contexts):
    assert contexts.get("tourist") is not contexts.get("rainboy")


def test_a_context_expires_after_the_ttl(contexts):
    a = contexts.get("tourist")
    contexts.clock.now = T0 + timedelta(minutes=29)
    assert contexts.get("tourist") is a
    contexts.clock.now = T0 + timedelta(minutes=30)
    b = contexts.get("tourist")
    assert b is not a and a.session.closed == 1     # the old session is closed


def test_start_replaces_the_context_with_its_limits(contexts):
    old = contexts.get("tourist")
    new = contexts.start("tourist", {"intent": "plan", "count": 3, "focus_tags": ["dp"]})
    assert new is not old and old.session.closed == 1
    assert contexts.get("TOURIST") is new and new.count == 3 and new.focus_tags == ["dp"]


# ---------- calling a tool ----------

def test_call_tool_keeps_stdout_clean_and_closes_the_session(contexts, monkeypatch, capsys):
    def fake_run_tool(name, raw, ctx, tools):
        print("chatty code")                         # would corrupt the MCP stream on stdout
        return '{"ok": true, "args": ' + raw + "}"
    monkeypatch.setattr(mcp_server, "run_tool", fake_run_tool)
    ctx = contexts.get("tourist")
    out = call_tool(ctx, "find_problems", {"tag": "dp"})
    assert out == {"ok": True, "args": {"tag": "dp"}}
    captured = capsys.readouterr()
    assert captured.out == "" and "chatty code" in captured.err
    assert ctx.session.closed == 1


def test_call_tool_closes_the_session_even_when_the_tool_raises(contexts, monkeypatch):
    def boom(*_):
        raise RuntimeError("db down")
    monkeypatch.setattr(mcp_server, "run_tool", boom)
    ctx = contexts.get("tourist")
    with pytest.raises(RuntimeError):
        call_tool(ctx, "get_tag_profile", {})
    assert ctx.session.closed == 1
