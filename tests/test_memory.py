"""Memory across sessions (#1): none by default, notes, or an append-only SQLite event log. Bash and files are real."""
from __future__ import annotations

import json
import sqlite3
import subprocess

from fakes import FakeResponses, call, expected_prompt, load_runtime, make_session, say, transcript

QUERY = ("python3 -c \"import sqlite3,os; db=sqlite3.connect(os.environ['FREEHAND_EVENTS']); "
         "print(sorted({r[0] for r in db.execute('SELECT session FROM events')}))\"")


def run(tmp_path, name, script, **config):
    srv = FakeResponses(script)
    try:
        h = make_session(tmp_path / name, srv.url, **config)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    return h, srv


def outputs(h):
    return [i["output"] for i in transcript(h) if i.get("type") == "function_call_output"]


def rows(path):
    db = sqlite3.connect(str(path))
    try:
        return [(s, t, k, json.loads(d)) for s, t, k, d in
                db.execute("SELECT session, turn, kind, data FROM events ORDER BY id")]
    finally:
        db.close()


def test_without_memory_nothing_changes(tmp_path):
    count = "env | grep -cE '^FREEHAND_(EVENTS|NOTES|SESSION_ID)='"
    h, srv = run(tmp_path, "a", [[call("bash", 1, command=count)], [say("ok")]])
    assert srv.requests[0]["instructions"] == expected_prompt(h)
    assert outputs(h)[0].startswith("0\n")
    assert not (tmp_path / "a" / "memory").exists()


def test_the_event_log_records_every_event_and_the_model_is_told_where(tmp_path):
    db = tmp_path / "memory" / "project.db"
    h, srv = run(tmp_path, "a", [[say("Looking."), call("bash", 1, command="echo hello; echo $FREEHAND_EVENTS")],
                                 [say("done")]], memory="events", memory_path=str(db))
    prompt = srv.requests[0]["instructions"]
    assert prompt.startswith(expected_prompt(h)) and f"the SQLite database {db}, table events(" in prompt
    assert outputs(h)[0].startswith(f"hello\n{db}\n")
    events = rows(db)
    kinds = [k for _, _, k, _ in events]
    for kind in ("session_start", "user", "model_call", "tool_call", "tool_result", "meter", "finish"):
        assert kind in kinds, kind
    assert len({s for s, _, _, _ in events}) == 1
    user = next(d for _, _, k, d in events if k == "user")
    assert user["text"] == "Create hello.txt containing hello.\n"
    result = next(d for _, _, k, d in events if k == "tool_result")
    assert result["text"] == f"hello\n{db}\n" and result["exit_code"] == 0
    call_ = next(d for _, _, k, d in events if k == "tool_call")
    assert json.loads(call_["args"])["command"].startswith("echo hello")
    meters = [(t, d) for _, t, k, d in events if k == "meter"]
    assert [t for t, _ in meters] == [1, 2] and meters[-1][1]["input_tokens"] > 0
    # the journal keeps pointing to the output file rather than holding the output
    journal = [json.loads(ln) for ln in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert all("text" not in r for r in journal if r["kind"] == "tool_result")


def test_a_second_session_finds_the_first_in_the_log(tmp_path):
    db = tmp_path / "project.db"
    run(tmp_path, "one", [[call("bash", 1, command="echo first")], [say("ok")]], memory="events", memory_path=str(db))
    h, _ = run(tmp_path, "two", [[call("bash", 1, command=QUERY + "; echo $FREEHAND_SESSION_ID")], [say("ok")]],
               memory="events", memory_path=str(db))
    sessions = {s for s, _, _, _ in rows(db)}
    assert len(sessions) == 2
    out = outputs(h)[0].splitlines()
    assert out[0] == repr(sorted(sessions)) and out[1] in sessions


def test_notes_open_the_first_message_of_a_new_session(tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("The tests run with make check.\n")
    h, srv = run(tmp_path, "a", [[call("bash", 1, command="echo $FREEHAND_NOTES")], [say("ok")]],
                 memory="notes", memory_path=str(notes))
    prompt = srv.requests[0]["instructions"]
    assert prompt.startswith(expected_prompt(h))
    assert f"keep notes for later sessions in this project in {notes}" in prompt
    first = srv.requests[0]["input"][0]["content"][0]["text"]
    assert first == (f'<notes path="{notes}">\nThe tests run with make check.\n</notes>\n\n'
                     "Create hello.txt containing hello.\n")
    assert outputs(h)[0].startswith(f"{notes}\n")


def test_no_notes_yet_means_no_block(tmp_path):
    notes = tmp_path / "notes.md"
    _, srv = run(tmp_path, "a", [[say("ok")]], memory="notes", memory_path=str(notes))
    assert srv.requests[0]["input"][0]["content"][0]["text"] == "Create hello.txt containing hello.\n"


def test_an_interactive_conversation_gets_its_notes_with_its_first_message_and_after_a_rewind(tmp_path, monkeypatch):
    from freehand import session
    from test_server import Client
    notes = tmp_path / "notes.md"
    notes.write_text("remember this")
    client = Client(tmp_path / "project")
    try:
        session.set_trust(client.hub.cwd, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        c = client.hub.controller(sid)
        cfg = json.loads((c.dir / "config.json").read_text())
        cfg.update(memory="notes", memory_path=str(notes))
        (c.dir / "config.json").write_text(json.dumps(cfg))
        c.agent.cfg.update(memory="notes", memory_path=str(notes))
        monkeypatch.setattr(session, "credentials_problem", lambda _cfg: None)
        sent = []

        def submit(text, images, clear_cancel, on_cancel):
            sent.append(text)
            c.agent.items.append(c.agent.provider.user([{"type": "input_text", "text": text}]))
            c.agent.journal("user", text=text)
            c.agent.save_transcript()
            return "replied", "ok"
        monkeypatch.setattr(c.agent, "submit", submit)
        c.agent.notes.append("[harness] a note queued before the first message")   # e.g. after a /model pick
        for text in ("first", "second"):
            c.send(text)
            c.worker.join(5)
        status, data = client.request(f"/api/sessions/{sid}/rewind", {"n": 0, "what": "conversation"})
        assert status == 200, data
        c.send("again")
        c.worker.join(5)
    finally:
        client.close()
    block = f'<notes path="{notes}">\nremember this\n</notes>\n\n'
    assert sent[0].startswith(block + "<context>") and sent[0].endswith("first")
    assert sent[1] == "second"
    assert sent[2].startswith(block + "<context>") and sent[2].endswith("again")


def test_an_unknown_memory_kind_is_refused_and_an_unwritable_log_does_not_stop_the_agent(tmp_path):
    _, srv = run(tmp_path, "a", [[say("ok")]], memory="everything", memory_path=str(tmp_path / "x.db"))
    notes = " ".join(t for i in srv.requests[0]["input"] for c in i.get("content") or [] if isinstance(c, dict)
                     for t in [c.get("text") or ""])
    assert "memory in config.json must be null" in notes
    blocked = tmp_path / "dir.db"
    blocked.mkdir()
    h, _ = run(tmp_path, "b", [[say("ok")]], memory="events", memory_path=str(blocked))
    assert "no events are kept" in (h / "log" / "harness.log").read_text()


def test_sessions_of_one_project_share_a_memory_file(tmp_path, monkeypatch):
    from freehand import session
    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / "home"))
    repo = tmp_path / "my repo"
    (repo / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    other = tmp_path / "elsewhere" / "my repo"
    other.mkdir(parents=True)
    a, b = session.memory_path(repo, "events"), session.memory_path(repo / "sub", "events")
    assert a == b and a.parent == tmp_path / "home" / "memory" and a.name.startswith("my_repo-") and a.suffix == ".db"
    assert session.memory_path(other, "events") != a
    assert session.memory_path(repo, "notes").suffix == ".md"


def test_the_notes_folder_exists_before_the_model_first_writes(tmp_path):
    notes = tmp_path / "memory" / "project.md"
    h, _ = run(tmp_path, "a", [[call("bash", 1, command='echo "keep this" > "$FREEHAND_NOTES"')], [say("ok")]],
               memory="notes", memory_path=str(notes))
    assert outputs(h)[0].startswith("[exit 0") and notes.read_text() == "keep this\n"


def test_a_worktree_session_shares_its_projects_memory(tmp_path, monkeypatch):
    from freehand import session
    repo, tree = tmp_path / "repo", tmp_path / "repo-feature"
    for d in (repo, tree):
        d.mkdir()
        subprocess.run(["git", "init", "-q", str(d)], check=True)
    session.settings_path().parent.mkdir(parents=True, exist_ok=True)
    session.settings_path().write_text(json.dumps({"memory": "events"}))
    d = session.create(tree, interactive=True, worktree={"project": repo, "branch": "feature", "base": "main"})
    cfg = json.loads((d / "config.json").read_text())
    assert cfg["memory"] == "events" and cfg["memory_path"] == str(session.memory_path(repo, "events"))
    plain = session.create(repo, interactive=True)
    assert json.loads((plain / "config.json").read_text())["memory_path"] == cfg["memory_path"]


def test_a_session_started_from_anothers_command_records_it_as_parent(tmp_path, monkeypatch):
    db = tmp_path / "project.db"
    h, _ = run(tmp_path, "one", [[call("bash", 1, command="echo $FREEHAND_SESSION_ID")], [say("ok")]],
               memory="events", memory_path=str(db))
    first = outputs(h)[0].splitlines()[0]
    monkeypatch.setenv("FREEHAND_SESSION_ID", first)      # as a command of session one would pass it on
    run(tmp_path, "two", [[say("ok")]], memory="events", memory_path=str(db))
    with sqlite3.connect(str(db)) as c:
        parents = dict(c.execute("SELECT session, parent FROM events GROUP BY session"))
    assert parents.pop(first) is None and list(parents.values()) == [first]


def test_a_background_jobs_output_goes_into_the_event_log_when_it_ends(tmp_path):
    import time
    db = tmp_path / "project.db"
    run(tmp_path, "a", [[call("bash", 1, command="echo bg-out", background=True)], [say("ok")]],
        memory="events", memory_path=str(db))
    end = time.time() + 10
    while time.time() < end and not [d for _, _, k, d in rows(db) if k == "job_exit"]:
        time.sleep(0.05)
    job = next(d for _, _, k, d in rows(db) if k == "job_exit")
    assert job["exit_code"] == 0 and job["text"] == "bg-out\n\n[exit 0]\n"


def test_a_resumed_session_keeps_the_parent_it_started_with(tmp_path, monkeypatch):
    db = tmp_path / "project.db"
    h = make_session(tmp_path / "s", "http://127.0.0.1:9", memory="events", memory_path=str(db))
    monkeypatch.setenv("FREEHAND_SESSION_ID", "first-parent")
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.start()
    a.save_meta()
    monkeypatch.delenv("FREEHAND_SESSION_ID")              # resumed from a plain terminal
    mod.Agent(h).start()
    with sqlite3.connect(str(db)) as c:
        assert [r[0] for r in c.execute("SELECT parent FROM events WHERE kind = 'session_start'")] == \
            ["first-parent", "first-parent"]


def test_a_session_without_the_event_log_does_not_pass_on_an_inherited_id(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_SESSION_ID", "grandparent")
    h, _ = run(tmp_path, "a", [[call("bash", 1, command="echo \"[${FREEHAND_SESSION_ID-unset}]\"")], [say("ok")]],
               memory="notes", memory_path=str(tmp_path / "notes.md"))
    assert outputs(h)[0].startswith("[unset]\n")


def test_a_large_job_log_goes_into_the_event_log_capped_like_a_commands_output(tmp_path):
    import time
    db = tmp_path / "project.db"
    big = "head -c 5000000 /dev/zero | tr '\\0' a"
    run(tmp_path, "a", [[call("bash", 1, command=big, background=True)], [say("ok")]],
        memory="events", memory_path=str(db))
    end = time.time() + 20
    while time.time() < end and not [d for _, _, k, d in rows(db) if k == "job_exit"]:
        time.sleep(0.1)
    text = next(d for _, _, k, d in rows(db) if k == "job_exit")["text"]
    assert len(text) < 4_100_000 and "bytes omitted here; full output: " in text
    assert text.startswith("a" * 1000) and text.endswith("\n[exit 0]\n")
