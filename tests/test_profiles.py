"""Agents started from bash with a profile (#3): named model settings, a link to the parent session, one model per
session. Offline; no model is called."""
from __future__ import annotations

import json

import pytest

from freehand import cli, session, ui
from freehand.control import ControlError
from test_server import Client
from test_workbench import create

PROFILES = {"cheap": {"model": "small-model", "reasoning_effort": "low", "description": "quick lookups",
                      "api_base": "http://localhost:9/v1", "workdir": "/not/a/profile/key"},
            "deep": {"model": "big-model", "reasoning_effort": "high"},
            "broken": {"reasoning_effort": "high"},
            "odd": "not an object"}


def write_settings(**data):
    session.settings_path().parent.mkdir(parents=True, exist_ok=True)
    session.settings_path().write_text(json.dumps(data))


def test_a_profile_stands_for_its_model_settings_only():
    write_settings(profiles=PROFILES)
    assert sorted(session.profiles()) == ["cheap", "deep"]
    assert session.profile_overrides("cheap") == {"model": "small-model", "reasoning_effort": "low",
                                                  "api_base": "http://localhost:9/v1"}
    with pytest.raises(ValueError, match=r"No profile 'nope' .*\(profiles: cheap, deep\)"):
        session.profile_overrides("nope")


def test_the_first_message_lists_the_profiles_and_how_to_start_one(tmp_path):
    assert "<profiles>" not in session.context_block(tmp_path)
    write_settings(profiles=PROFILES)
    block = session.context_block(tmp_path)
    assert f"`{session.own_command()} -p TASK --profile NAME`" in block
    assert "- cheap: quick lookups (small-model, low)\n- deep: (big-model, high)\n</profiles>" in block
    assert "broken" not in block


def run_main(monkeypatch, argv):
    seen = {}

    def fake_print(task, cwd, overrides, as_json=False, **kw):
        seen.update(task=task, overrides=overrides)
        return 0
    monkeypatch.setattr(cli, "run_print", fake_print)
    return cli.main(argv), seen


def test_profile_on_the_command_line_and_flags_over_it(monkeypatch, capsys):
    write_settings(profiles=PROFILES)
    rc, seen = run_main(monkeypatch, ["--profile", "deep", "-p", "do it"])
    assert rc == 0 and seen["overrides"] == {"model": "big-model", "reasoning_effort": "high"}
    rc, seen = run_main(monkeypatch, ["--profile", "deep", "--model", "other", "-p", "do it"])
    assert seen["overrides"]["model"] == "other" and seen["overrides"]["reasoning_effort"] == "high"
    rc, seen = run_main(monkeypatch, ["--profile", "nope", "-p", "do it"])
    assert rc == 2 and not seen and "No profile 'nope'" in capsys.readouterr().err


def test_a_profile_can_give_what_openai_chat_needs(monkeypatch, capsys):
    write_settings(profiles={"router": {"model": "m", "provider": "openai-chat", "api_base": "http://localhost:9/v1"},
                             "bare": {"model": "m"}})
    rc, seen = run_main(monkeypatch, ["--profile", "router", "-p", "do it"])
    assert rc == 0 and seen["overrides"]["provider"] == "openai-chat"
    rc, seen = run_main(monkeypatch, ["--profile", "bare", "--provider", "openai-chat", "-p", "do it"])
    assert rc == 2 and not seen and "needs --api-base and --model" in capsys.readouterr().err


def test_a_session_started_from_a_sessions_command_records_its_parent(tmp_path, monkeypatch):
    parent = session.create(tmp_path, interactive=False)
    assert "parent" not in json.loads((parent / "session.json").read_text())
    monkeypatch.setenv("FREEHAND_SESSION", str(parent))
    child = session.create(tmp_path, interactive=False)
    assert json.loads((child / "session.json").read_text())["parent"] == parent.name
    monkeypatch.setenv("FREEHAND_SESSION", str(tmp_path / "not-a-session"))
    stray = session.create(tmp_path, interactive=False)
    assert "parent" not in json.loads((stray / "session.json").read_text())


def test_a_resumed_session_keeps_its_model(tmp_path, monkeypatch, capsys):
    d = session.create(tmp_path, interactive=False)
    seen = {}

    def fake_headless(d, **kw):
        seen.update(kw)
        return 0, "ok"
    monkeypatch.setattr(ui, "run_headless", fake_headless)
    rc = cli.run_print("next", tmp_path, {"model": "other", "reasoning_effort": "low"}, resume=d.name)
    assert rc == 0 and seen["overrides"] == {}
    assert "Ignored for a resumed session, which keeps its model: --model, --effort." in capsys.readouterr().err
    write_settings(profiles=PROFILES)
    rc = cli.main(["--resume", d.name, "--profile", "deep", "-p", "next"])
    assert rc == 0 and seen["overrides"] == {}
    assert "Ignored for a resumed session, which keeps its model: --profile." in capsys.readouterr().err


def test_the_browser_refuses_another_model_once_the_session_has_begun(tmp_path):
    client = Client(tmp_path / "project")
    try:
        session.set_trust(client.hub.cwd, True)
        c = client.hub.controller(create(client))
        c.configure("model", "first-pick")                # before the first message: picks the session's model
        assert c.agent.cfg["model"] == "first-pick"
        c.agent.items.append(c.agent.provider.user([{"type": "input_text", "text": "hi"}]))
        with pytest.raises(ControlError, match="keeps one model"):
            c.configure("model", "second-pick")
        assert c.agent.cfg["model"] == "first-pick"
        c.configure("model", "first-pick")                # the same model again is not a switch
    finally:
        client.close()


def test_the_terminal_refuses_another_model_once_the_session_has_begun(tmp_path):
    import io

    from rich.console import Console
    out = io.StringIO()
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path,
                         console=Console(file=out, force_terminal=False, width=160))
    before = app.agent.cfg["model"]
    app.agent.items.append(app.agent.provider.user([{"type": "input_text", "text": "hi"}]))
    app.handle("/model another-model")
    assert app.agent.cfg["model"] == before
    assert f"A session keeps one model ({before}); /new starts one with another." in out.getvalue()
