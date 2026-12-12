"""Named shells and background jobs in the bash tool: a fake model calls bash; bash and the files are real."""
from __future__ import annotations

import json
import time

from fakes import FakeResponses, call, load_runtime, make_session, say, transcript


def run_calls(tmp_path, *calls, **config):
    """One model turn that makes *calls* (dicts of bash arguments) in order, then a reply. Returns the session and
    the tool results in order."""
    srv = FakeResponses([[call("bash", k, **args) for k, args in enumerate(calls, 1)], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, **config)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    return h, [i["output"] for i in transcript(h) if i.get("type") == "function_call_output"]


def journal(h, kind):
    lines = (h / "log" / "journal.jsonl").read_text().splitlines()
    return [r for r in map(json.loads, lines) if r["kind"] == kind]


def wait_for(predicate, seconds=10.0):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_a_named_shell_keeps_directory_variables_functions_and_history(tmp_path):
    work = tmp_path / "work"
    h, outs = run_calls(
        tmp_path,
        {"command": "mkdir -p sub && cd sub && export FOO=exported && BAR=plain && greet() { echo hi; }; "
                    "alias ll='ls -l'", "shell": "api"},
        {"command": "pwd; echo \"$FOO $BAR\"; greet; alias ll; env | grep -c '^FOO='", "shell": "api"},
        {"command": "pwd; echo \"${FOO:-unset} ${BAR:-unset}\"", "shell": "client"},
        {"command": "pwd; echo \"${FOO:-unset}\""},
    )
    assert outs[0].endswith(f"[exit 0, {outs[0].split(', ')[1]}, shell api, {work}/sub]")
    assert outs[1].splitlines()[:5] == [f"{work}/sub", "exported plain", "hi", "alias ll='ls -l'", "1"]
    assert outs[2].splitlines()[:2] == [str(work), "unset unset"]
    assert outs[3].splitlines()[:2] == [str(work), "unset"]
    assert outs[3].splitlines()[-1].startswith("[exit 0, ") and ", shell " not in outs[3]
    history = (h / "shells" / "api" / "history").read_text().splitlines()
    assert history[0].startswith("mkdir -p sub") and history[1].startswith("pwd;")
    assert not (h / "shells" / "default").exists()
    assert [r.get("shell") for r in journal(h, "tool_result")] == ["api", "api", "client", None]


def test_exit_codes_come_through_and_state_is_saved_on_exit(tmp_path):
    _, outs = run_calls(
        tmp_path,
        {"command": "false", "shell": "s"},
        {"command": "mkdir -p d && cd d && X=1 && exit 3", "shell": "s"},
        {"command": "basename \"$PWD\"; echo \"$X\"", "shell": "s"},
    )
    assert outs[0].startswith("[exit 1, ")
    assert outs[1].startswith("[exit 3, ")
    assert outs[2].splitlines()[:2] == ["d", "1"]


def test_set_eu_and_a_changed_ifs_do_not_break_the_save(tmp_path):
    _, outs = run_calls(
        tmp_path,
        {"command": "set -eu; IFS=:; mkdir -p d; cd d; Y=kept; false", "shell": "s"},
        {"command": "basename \"$PWD\"; echo \"$Y\"; echo \"[$IFS]\"", "shell": "s"},
    )
    assert outs[0].startswith("[exit 1, ")
    assert outs[1].splitlines()[:3] == ["d", "kept", "[:]"]


def test_a_command_killed_at_its_timeout_leaves_the_shell_as_it_was(tmp_path):
    work = tmp_path / "work"
    _, outs = run_calls(
        tmp_path,
        {"command": "Z=before", "shell": "s"},
        {"command": "mkdir -p d && cd d && Z=after && sleep 30", "shell": "s", "timeout_s": 1},
        {"command": "pwd; echo $Z", "shell": "s"},
    )
    assert outs[1] == "[killed after 1s timeout; shell s kept its state from before]"
    assert outs[2].splitlines()[:2] == [str(work), "before"]


def test_a_shell_whose_directory_is_gone_starts_in_the_workdir_and_says_so(tmp_path):
    work = tmp_path / "work"
    _, outs = run_calls(
        tmp_path,
        {"command": "mkdir -p gone && cd gone", "shell": "s"},
        {"command": "rm -r gone"},
        {"command": "pwd", "shell": "s"},
    )
    assert outs[2].splitlines()[:2] == [f"[shell s: {work}/gone is gone; starting in {work}]", str(work)]


def test_bad_shell_names_and_background_values_are_refused_before_running(tmp_path):
    work = tmp_path / "work"
    _, outs = run_calls(
        tmp_path,
        {"command": "touch ran1", "shell": "../escape"},
        {"command": "touch ran2", "shell": ""},
        {"command": "touch ran3", "background": "yes"},
    )
    assert all("nothing was run" in o for o in outs)
    assert not list(work.glob("ran*"))


def test_a_background_job_logs_to_a_file_outlives_a_timeout_and_does_not_move_the_shell(tmp_path):
    work = tmp_path / "work"
    h, outs = run_calls(
        tmp_path,
        {"command": "mkdir -p d && cd d", "shell": "s"},
        {"command": "cd / && sleep 2 && echo \"survived in $OLDPWD\"", "shell": "s", "background": True},
        {"command": "sleep 30", "timeout_s": 1},
        {"command": "pwd", "shell": "s"},
        {"command": "echo plain", "background": True},
    )
    log = h / "shells" / "s" / "jobs" / "1.log"
    pid = journal(h, "job_start")[0]["pid"]
    assert outs[1] == f"[started in the background: pid {pid}, log {log}; stop it with kill -- -{pid}]"
    assert outs[3].splitlines()[0] == f"{work}/d"
    assert (h / "jobs" / "1.log").exists() and "log " + str(h / "jobs" / "1.log") in outs[4]
    assert wait_for(lambda: "[exit 0]" in log.read_text())
    assert log.read_text() == f"survived in {work}/d\n\n[exit 0]\n"
    assert (h / "shells" / "s" / "history").read_text().splitlines()[1].endswith(" &")


def test_saved_aliases_work_in_the_next_command(tmp_path):
    _, outs = run_calls(
        tmp_path,
        {"command": "alias hello='echo aliased'", "shell": "s"},
        {"command": "hello", "shell": "s"},
    )
    assert outs[1].splitlines()[0] == "aliased"


def test_the_inherited_environment_is_not_written_down_but_changes_to_it_are(tmp_path, monkeypatch):
    monkeypatch.setenv("FH_TEST_SECRET", "s3cret-value")
    monkeypatch.setenv("FH_TEST_GONE", "here")
    monkeypatch.setenv("FH_TEST_LOCAL", "private-value")
    monkeypatch.setenv("FH_TEST_CHANGED", "old")
    h, outs = run_calls(
        tmp_path,
        {"command": "export PATH=\"/opt/fh-test:$PATH\"; unset FH_TEST_GONE; export -n FH_TEST_LOCAL; MINE=1; "
                    "FH_TEST_CHANGED=new; export -n FH_TEST_CHANGED",
         "shell": "s"},
        {"command": "echo \"${PATH%%:*} ${FH_TEST_GONE:-unset} $MINE $FH_TEST_SECRET $FH_TEST_LOCAL\"; "
                    "env | grep -cE '^FH_TEST_(LOCAL|CHANGED)='; echo $FH_TEST_CHANGED", "shell": "s"},
    )
    assert outs[1].splitlines()[:3] == ["/opt/fh-test unset 1 s3cret-value private-value", "0", "new"]
    saved = (h / "shells" / "s" / "env.sh").read_text()
    assert "s3cret-value" not in saved and "private-value" not in saved and "HOME=" not in saved
    assert "export -n FH_TEST_LOCAL" in saved
    assert "unset FH_TEST_GONE" in saved and "declare -- MINE=\"1\"" in saved and "/opt/fh-test" in saved
