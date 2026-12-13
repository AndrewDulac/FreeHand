"""The Harbor adapter, run against a fake model, with stand-ins for Harbor's base classes and an environment that runs
commands on this machine: Harbor itself is not installed for tests."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import types

import pytest

from fakes import FakeResponses, call, say


class _Result:
    def __init__(self, p):
        self.stdout, self.stderr, self.return_code = p.stdout, p.stderr, p.returncode


class LocalEnvironment:
    """Harbor's environment calls, on this machine: no container, so session roots are temporary folders."""

    async def exec(self, command, cwd=None, env=None, timeout_sec=None):
        p = subprocess.run(command, shell=True, cwd=cwd, env={**os.environ, **(env or {})},
                           capture_output=True, text=True)
        return _Result(p)

    async def upload_dir(self, source_dir, target_dir):
        shutil.copytree(source_dir, target_dir, dirs_exist_ok=True)

    async def upload_file(self, source_path, target_path):
        shutil.copyfile(source_path, target_path)

    async def download_dir(self, source_dir, target_dir):
        shutil.copytree(source_dir, target_dir, dirs_exist_ok=True)

    async def download_file(self, source_path, target_path):
        shutil.copyfile(source_path, target_path)


@pytest.fixture
def adapter(monkeypatch):
    class BaseAgent:
        def __init__(self, logs_dir, model_name=None, logger=None, *args, **kwargs):
            self.logs_dir, self.model_name = logs_dir, model_name
            self.logger = logger or __import__("logging").getLogger("test")

    mods = {"harbor": types.ModuleType("harbor")}
    for name, attrs in {"harbor.agents.base": {"BaseAgent": BaseAgent},
                        "harbor.environments.base": {"BaseEnvironment": LocalEnvironment},
                        "harbor.models.agent.context": {"AgentContext": types.SimpleNamespace}}.items():
        mods[name] = types.ModuleType(name)
        mods[name].__dict__.update(attrs)
    for name in ("harbor.agents", "harbor.environments", "harbor.models", "harbor.models.agent"):
        mods[name] = types.ModuleType(name)
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "freehand.integrations.harbor", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    import freehand.integrations
    from freehand.integrations import harbor
    yield harbor
    # Built on the stand-ins: a later import must load the real adapter, so this one does not stay behind.
    sys.modules.pop("freehand.integrations.harbor", None)
    if getattr(freehand.integrations, "harbor", None) is harbor:
        del freehand.integrations.harbor


def run_trial(adapter, tmp_path, script, instruction, **kwargs):
    work = tmp_path / "work"
    work.mkdir()
    srv = FakeResponses(script)
    try:
        agent = adapter.FreehandAgent(tmp_path / "logs", model_name="openai/fake",
                                      session_root=str(tmp_path / "c" / "fh"), api_base=srv.url, workdir=str(work), bash_timeout_s="20", **kwargs)
        env, ctx = LocalEnvironment(), types.SimpleNamespace()
        asyncio.run(agent.setup(env))
        asyncio.run(agent.run(instruction, env, ctx))
    finally:
        srv.close()
    return srv, ctx, tmp_path / "logs"


def test_the_instruction_splits_into_sessions_on_the_marker_line(adapter):
    m = adapter.NEXT_SESSION
    assert adapter.split_sessions("Do it.") == ["Do it."]
    assert adapter.split_sessions(f"Part one.\n{m}\nPart two.\n  {m}  \n\n{m}\nPart three.") == \
        ["Part one.", "Part two.", "Part three."]
    assert adapter.split_sessions(f"see the {m} marker inline") == [f"see the {m} marker inline"]
    assert adapter.split_sessions("line one\r\nline two\u2028same line\n") == ["line one\r\nline two\u2028same line"]


def test_a_two_session_task_shares_the_container_and_the_event_log_and_caps_only_session_one(adapter, tmp_path):
    script = [[call("bash", 1, command="echo from-one > one.txt")],            # session one, stopped after this turn
              [say("Done.")]]                                                   # session two
    srv, ctx, logs = run_trial(adapter, tmp_path, script,
                               f"Write one.txt.\n{adapter.NEXT_SESSION}\nContinue the task.",
                               memory="events", first_session_max_turns="1")
    assert len(srv.requests) == 2
    first, second = (json.loads((logs / d / ".state" / "meta.json").read_text()) for d in ("harness", "harness-2"))
    assert first["status"] == "stopped_max_turns" and second["status"] == "done"
    assert "Continue the task." in (logs / "harness-2" / "task.md").read_text()
    assert "Continue the task." not in (logs / "harness" / "task.md").read_text()
    assert json.loads((logs / "harness-2" / "config.json").read_text())["max_turns"] == 1000
    assert (tmp_path / "work" / "one.txt").read_text() == "from-one\n"
    db = logs / "memory" / "events.db"
    with sqlite3.connect(db) as c:
        sessions = [r[0] for r in c.execute("select distinct session from events order by id")]
    assert sessions == [first["session_id"], second["session_id"]]
    assert ctx.n_input_tokens == first["input_tokens"] + second["input_tokens"] > 0
    assert ctx.cost_usd == pytest.approx(first["cost_usd"] + second["cost_usd"])
    assert [s["session_id"] for s in ctx.metadata["sessions"]] == [first["session_id"], second["session_id"]]


def test_a_one_session_task_runs_as_before(adapter, tmp_path):
    srv, ctx, logs = run_trial(adapter, tmp_path, [[say("Done.")]], "Say done.")
    assert len(srv.requests) == 1 and not (logs / "harness-2").exists() and not (logs / "memory").exists()
    assert "sessions" not in ctx.metadata and ctx.cost_usd > 0


def test_notes_written_in_session_one_reach_session_twos_first_message(adapter, tmp_path):
    script = [[call("bash", 1, command="echo 'the build needs make -j1' >> \"$FREEHAND_NOTES\"")], [say("Noted.")],
              [say("Done.")]]
    srv, _, logs = run_trial(adapter, tmp_path, script, f"Build it.\n{adapter.NEXT_SESSION}\nBuild it again.",
                             memory="notes")
    assert len(srv.requests) == 3
    assert "make -j1" not in json.dumps(srv.requests[0]["input"])
    assert "make -j1" in json.dumps(srv.requests[2]["input"])
    assert (logs / "memory" / "notes.md").read_text() == "the build needs make -j1\n"


def test_a_memory_path_in_the_task_tree_downloads_only_the_memory_file(adapter, tmp_path):
    notes = tmp_path / "work" / "notes.md"
    script = [[call("bash", 1, command="echo kept >> \"$FREEHAND_NOTES\"; echo other > other.txt")], [say("ok")],
              [say("Done.")]]
    _, ctx, logs = run_trial(adapter, tmp_path, script, f"One.\n{adapter.NEXT_SESSION}\nTwo.",
                             memory="notes", memory_path=str(notes))
    assert sorted(x.name for x in (logs / "memory").iterdir()) == ["notes.md"]
    assert (logs / "memory" / "notes.md").read_text() == "kept\n"
    assert ctx.metadata["logs"] == str(logs / "harness-2")
