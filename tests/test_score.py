"""The long-session benchmark's scorer (#1), on trial folders laid out as Harbor and the adapter leave them. The
end-to-end test runs the real runtime against the fake model; the rest feed it journals line by line."""
from __future__ import annotations

import json
import shutil

from fakes import FakeResponses, call, make_session, run_runner, say
from freehand.integrations import score


def lay_out_trial(root, name, session, reward=None, result=None):
    """A Harbor trial folder: the session dir under agent/harness, the reward under verifier/."""
    trial = root / name
    shutil.copytree(session, trial / "agent" / "harness", ignore=shutil.ignore_patterns("src"))
    if reward is not None:
        (trial / "verifier").mkdir(parents=True)
        (trial / "verifier" / "reward.txt").write_text(f"{reward}\n")
    if result is not None:
        (trial / "result.json").write_text(json.dumps(result))
    return trial


def fake_trial(root, name, rows, cfg=None, meta=None, reward=None, result=None):
    h = root / "src-session" / name
    (h / "log").mkdir(parents=True)
    (h / ".state").mkdir()
    (h / "config.json").write_text(json.dumps(cfg or {}))
    (h / ".state" / "meta.json").write_text(json.dumps(meta or {}))
    (h / "log" / "journal.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return lay_out_trial(root / "jobs", name, h, reward, result)


def run(cmd, rc=0, ts=0.0):
    return [{"ts": ts, "kind": "tool_call", "tool": "bash", "args": json.dumps({"command": cmd})},
            {"ts": ts, "kind": "tool_result", "tool": "bash", "exit_code": rc}]


TRIM = {"kind": "transcript_edit"}
SUMMARY = {"kind": "compaction"}


def test_a_real_session_with_a_context_edit_is_scored_from_its_journal(tmp_path):
    trim = ("python3 -c \"import json, os, pathlib; p = pathlib.Path(os.environ['FREEHAND_SESSION'], "
            "'transcript.json'); t = json.loads(p.read_text()); t['items'] = t['items'][:1]; "
            "p.write_text(json.dumps(t))\"")
    srv = FakeResponses([[call("bash", 1, command="echo hello > hello.txt")],
                         [call("bash", 2, command="cat hello.txt")],
                         [call("bash", 3, command=trim)],
                         [call("bash", 4, command="cat hello.txt")],
                         [say("hello.txt holds hello")]])
    try:
        h = make_session(tmp_path, srv.url, memory="notes", context_window=60000)
        assert run_runner(h).returncode == 0
    finally:
        srv.close()
    trial = lay_out_trial(tmp_path / "jobs", "make-hello__abc123", h, reward=1)
    t = score.score_trial(trial)
    assert (t.task, t.arm, t.setting, t.passed, t.status) == ("make-hello", "notes", "window 60,000", True, "done")
    assert t.commands == 4 and t.model_trims == 1 and t.harness_summaries == 0
    assert (t.repeats_after_trim, t.repeats_no_trim) == (1, 0)
    assert (t.rereads_after_trim, t.rereads_no_trim) == (1, 0)
    assert t.cost_usd > 0 and t.input_tokens > 0 and t.output_tokens > 0 and t.elapsed_s >= 0


def test_repeats_and_rereads_split_on_whether_a_trim_came_between():
    rows = [*run("pytest -q"), *run("pytest -q"), *run("cat a.py"), *run("cat a.py"),
            TRIM, *run("pytest -q"), *run("cat a.py"), SUMMARY, *run("head -n 5 a.py")]
    f = score.forgetting(rows)
    assert (f["repeats_no_trim"], f["repeats_after_trim"]) == (2, 2)       # pytest, cat; then pytest, cat
    assert (f["rereads_no_trim"], f["rereads_after_trim"]) == (1, 2)
    assert (f["model_trims"], f["harness_summaries"], f["commands"]) == (1, 1, 7)


def test_a_write_between_two_reads_means_the_second_is_not_a_reread():
    for write in ("echo x > a.py", "sed -i 's/x/y/' a.py", "cp b.py a.py", "tee a.py < b.py", "printf x >> ./a.py",
                  "cat > a.py <<'EOF'\nprint(1)\nEOF"):
        f = score.forgetting([*run("cat a.py"), TRIM, *run(write), *run("cat a.py")])
        assert f["rereads_after_trim"] == f["rereads_no_trim"] == 0, write


def test_what_counts_as_reading_and_writing_a_file():
    assert score.reads_and_writes("cat a.txt b.txt | grep x") == ({"a.txt", "b.txt"}, set())
    assert score.reads_and_writes("sed -n '1,20p' src/m.py && tail -n 3 ./log.txt") == ({"src/m.py", "log.txt"}, set())
    assert score.reads_and_writes("sed -e 's/a/b/' -i f.py") == (set(), {"f.py"})
    assert score.reads_and_writes("ls -la 2>&1 > /dev/null; grep -n x a.py") == (set(), set())
    assert score.reads_and_writes("python3 - <<'PY'\nopen('x.txt', 'w').write('a > b')\nPY") == (set(), set())
    assert score.reads_and_writes("mv old.txt new.txt") == (set(), {"old.txt", "new.txt"})
    assert score.reads_and_writes("cat a.py & cat b.py 2>&1 &> log") == ({"a.py", "b.py"}, {"log"})


def test_commands_after_a_heredoc_end_marker_still_count():
    assert score.reads_and_writes("cat > a.py <<'EOF'\nx > y.txt\ncat z.py\nEOF\ncat b.py > c.py") == \
        ({"b.py"}, {"a.py", "c.py"})
    assert score.reads_and_writes("cat <<-END | sh\n\tcat q.py\n\tEND\nhead w.py") == ({"w.py"}, set())
    assert score.reads_and_writes("cat > n <<'END-OF.FILE'\ncat q.py\nEND-OF.FILE\ncat w.py") == ({"w.py"}, {"n"})
    f = score.forgetting([*run("cat c.py"), TRIM, *run("cat > a.py <<'EOF'\nx\nEOF\necho y > c.py"), *run("cat c.py")])
    assert f["rereads_after_trim"] == 0


def test_here_strings_and_shifts_are_not_heredocs():
    assert score.reads_and_writes("cat <<< word\ncat b.py") == ({"b.py"}, set())
    assert score.reads_and_writes("echo $((1 << 2))\ncat b.py") == ({"b.py"}, set())
    assert score.reads_and_writes("python3 -c 'print(1 << n)'\ncat b.py") == ({"b.py"}, set())


def test_a_step_is_redone_when_its_command_succeeds_again():
    steps = [{"step": "build", "command": r"\bmake\b"}, {"step": "migrate", "command": r"migrate\.py"}]
    rows = [*run("make", rc=2), *run("make"), *run("python3 migrate.py"), TRIM, *run("make all"),
            *run("python3 migrate.py", rc=1)]
    f = score.forgetting(rows, steps)
    assert f["redone_steps"] == 1 and f["redone"] == ["build"]


def test_trials_are_grouped_by_setting_and_arm(tmp_path):
    fake_trial(tmp_path, "t1__a", [*run("ls", ts=10), *run("ls", ts=130)], meta={"cost_usd": 1.0, "input_tokens": 100},
               reward=1)
    fake_trial(tmp_path, "t1__b", run("ls"), meta={"cost_usd": 3.0, "input_tokens": 300}, reward=0)
    fake_trial(tmp_path, "t1__c", run("ls"), cfg={"memory": "events"},
               result={"task_name": "t1", "verifier_result": {"rewards": {"reward": 1.0}}})
    fake_trial(tmp_path, "t1__d", run("ls"), cfg={"memory": "events", "context_window": 40000})   # no reward
    two = fake_trial(tmp_path, "t1__e", run("ls"), reward=1)                    # two sessions: not this benchmark
    shutil.copytree(two / "agent" / "harness", two / "agent" / "harness-2")
    rows = score.summarize([score.score_trial(t) for t in score.trial_dirs(tmp_path / "jobs")])
    by = {(r["setting"], r["arm"]): r for r in rows}
    base = by[("full window", "baseline")]
    assert (base["trials"], base["passed"], base["pass_rate"], base["cost_usd"]) == (2, 1, 0.5, 2.0)
    assert base["minutes"] == 1.0 and base["repeats_no_trim"] == 0.5
    assert by[("full window", "events")]["pass_rate"] == 1.0
    small = by[("window 40,000", "events")]
    assert (small["trials"], small["scored"], small["pass_rate"]) == (1, 0, None)
    text = score.table(rows)
    assert text.splitlines()[0].startswith("| setting | arm | trials | pass | pass rate |")
    assert "| full window | baseline | 2 | 1 | 50% | 2.00 |" in text


def test_the_command_line_prints_a_table_or_json(tmp_path, capsys):
    fake_trial(tmp_path, "t1__a", run("make"), reward=1)
    steps = tmp_path / "steps.json"
    steps.write_text(json.dumps({"t1": [{"step": "build", "command": "make"}]}))
    assert score.main([str(tmp_path / "jobs"), "--steps", str(steps), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["trials"][0]["task"] == "t1" and out["summary"][0]["passed"] == 1
    assert score.main([str(tmp_path / "jobs")]) == 0
    assert "| baseline |" in capsys.readouterr().out
    assert score.main([str(tmp_path / "empty")]) == 1


def test_a_journal_line_cut_off_mid_write_is_skipped(tmp_path):
    trial = fake_trial(tmp_path, "t1__a", run("ls"))
    with open(trial / "agent" / "harness" / "log" / "journal.jsonl", "a") as f:
        f.write('{"ts": 1, "kind": "tool_ca')
    assert score.score_trial(trial).commands == 1
