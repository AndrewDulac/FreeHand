"""Agents started from bash with a profile (#3): named model settings, a link to the parent session, and models
switched at any time (#12). Offline; no model is called."""
from __future__ import annotations

import json

import pytest

from freehand import cli, session, ui
from freehand.runtime import providers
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


def test_a_resumed_session_is_given_the_model_flags_and_the_profile(tmp_path, monkeypatch, capsys):
    # A session switches models at any time (#12), so resuming one passes these on instead of ignoring them.
    d = session.create(tmp_path, interactive=False)
    seen = {}

    def fake_headless(d, **kw):
        seen.update(kw)
        return 0, "ok"
    monkeypatch.setattr(ui, "run_headless", fake_headless)
    rc = cli.run_print("next", tmp_path, {"model": "other", "reasoning_effort": "low"}, resume=d.name)
    assert rc == 0 and seen["overrides"] == {"model": "other", "reasoning_effort": "low"}
    write_settings(profiles=PROFILES)
    rc = cli.main(["--resume", d.name, "--profile", "deep", "-p", "next"])
    assert rc == 0 and seen["overrides"] == {"model": "big-model", "reasoning_effort": "high"}
    assert "Ignored" not in capsys.readouterr().err


def test_resuming_with_another_model_switches_the_session_and_keeps_it(tmp_path):
    from freehand.runtime.agent import Agent
    d = session.create(tmp_path, interactive=False)
    agent = Agent(d)
    agent.start()
    agent.items.append(agent.provider.user([{"type": "input_text", "text": "hi"}]))
    before = agent.provider.name
    ui.resume_with(agent, {"model": "big-model", "reasoning_effort": "low"})
    saved = json.loads((d / "config.json").read_text())
    assert agent.cfg["model"] == saved["model"] == "big-model" and saved["reasoning_effort"] == "low"
    assert agent.provider.name == before and len(agent.items) == 1     # the same API: nothing to convert


def test_resuming_with_another_provider_converts_the_transcript(tmp_path, monkeypatch, capsys):
    from fake_providers import FakeAnthropic, text
    from fakes import FakeResponses, say
    monkeypatch.setenv("CLAUDE_KEY", "k")
    gpt, claude = FakeResponses([[say("GPT here.")]]), FakeAnthropic([[text("Claude here.")]])
    try:
        session.save_setting("api_base", gpt.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task", "--json"]) == 0
        d = session.find(json.loads(capsys.readouterr().out.splitlines()[0])["id"])
        assert cli.main(["--resume", d.name, "-p", "your turn", "--json", "--provider", "anthropic",
                         "--model", "claude-opus-5-5", "--api-base", claude.url, "--api-key-env", "CLAUDE_KEY"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        gpt.close()
        claude.close()
    assert second[-1]["summary"] == "Claude here." and len(gpt.requests) == 1
    sent = json.dumps(claude.requests[0]["messages"])
    assert claude.requests[0]["model"] == "claude-opus-5-5" and "GPT here." in sent
    assert "was converted to the Anthropic Messages API format" in sent
    saved = json.loads((d / "config.json").read_text())    # the next resume reads the transcript in its new format
    assert saved["provider"] == "anthropic" and saved["model"] == "claude-opus-5-5" and saved["api_base"] == claude.url


def test_resuming_with_a_model_the_gateway_serves_on_another_api_converts_the_transcript(tmp_path, monkeypatch,
                                                                                          capsys):
    # What an agent started from bash types: only --model, and the gateway knows which API serves it.
    from fake_providers import FakeAnthropic, text
    from fakes import FakeResponses, say
    monkeypatch.setenv("GW_KEY", "k")
    gpt, claude = FakeResponses([[say("GPT here.")]]), FakeAnthropic([[text("Claude here.")]])
    try:
        session.save_setting("gateway", {"api_base": gpt.url + "/v1", "api_key_env": "GW_KEY",
                                         "anthropic_api_base": claude.url})
        session.save_setting("model", "gpt-6-astra")
        monkeypatch.chdir(tmp_path)
        assert cli.main(["-p", "first task", "--json"]) == 0
        d = session.find(json.loads(capsys.readouterr().out.splitlines()[0])["id"])
        assert cli.main(["--resume", d.name, "-p", "your turn", "--json", "--model", "claude-opus-5-5"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        gpt.close()
        claude.close()
    assert second[-1]["summary"] == "Claude here." and len(gpt.requests) == 1
    assert claude.requests[0]["model"] == "claude-opus-5-5"
    assert "GPT here." in json.dumps(claude.requests[0]["messages"])
    saved = json.loads((d / "config.json").read_text())
    assert saved["provider"] == "anthropic" and saved["api_base"] == claude.url


def test_a_resume_does_not_switch_a_session_another_process_is_running(tmp_path):
    from freehand.runtime.agent import Agent, SessionBusy
    d = session.create(tmp_path, interactive=False)
    agent, other = Agent(d), Agent(d)
    agent.start()
    other.start()
    before = (d / "config.json").read_text()
    with other._session_lock():                            # another process in the middle of a turn
        with pytest.raises(SessionBusy):
            ui.resume_with(agent, {"model": "big-model", "provider": "anthropic"})
    assert (d / "config.json").read_text() == before and agent.provider.name == other.provider.name


def test_a_terminal_resume_onto_an_api_without_credentials_offers_the_sign_in(tmp_path, monkeypatch):
    import io

    from rich.console import Console
    monkeypatch.delenv("NO_SUCH_KEY", raising=False)
    d = session.create(tmp_path, interactive=True)
    app = ui.Interactive(d, tmp_path, first="go on", console=Console(file=io.StringIO(), force_terminal=False))
    app.setup_due, app.first = False, "go on"             # as if the session's own API were signed in
    app.resume_with({"provider": "anthropic", "model": "claude-opus-5-5", "api_key_env": "NO_SUCH_KEY"})
    assert app.agent.provider.name == "anthropic" and app.agent.cfg["api_base"] == providers.get("anthropic").api_base
    assert app.setup_due and app.first is None and app.prefill == "go on"


def test_the_browser_switches_models_after_the_session_has_begun(tmp_path):
    client = Client(tmp_path / "project")
    try:
        session.set_trust(client.hub.cwd, True)
        c = client.hub.controller(create(client))
        c.configure("model", "first-pick")
        c.agent.items.append(c.agent.provider.user([{"type": "input_text", "text": "hi"}]))
        c.configure("model", "second-pick")
        assert c.agent.cfg["model"] == "second-pick"
        assert json.loads((c.dir / "config.json").read_text())["model"] == "second-pick"
    finally:
        client.close()


def test_the_terminal_switches_models_after_the_session_has_begun(tmp_path, monkeypatch):
    import io

    from rich.console import Console
    out = io.StringIO()
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path,
                         console=Console(file=out, force_terminal=False, width=160))
    monkeypatch.setattr(app, "models", lambda: [])         # no service to list models from
    app.agent.items.append(app.agent.provider.user([{"type": "input_text", "text": "hi"}]))
    app.handle("/model another-model")
    assert app.agent.cfg["model"] == "another-model"
    assert json.loads((app.dir / "config.json").read_text())["model"] == "another-model"
    assert "Model: another-model" in out.getvalue()
