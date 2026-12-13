"""Score long-session benchmark trials (#1): pass rate, cost, tokens, time and signs of forgetting, per arm.

    python -m freehand.integrations.score <harbor jobs dir> [--steps steps.json] [--json]

Reads what Harbor and the adapter leave in each trial folder, and nothing else: no model is called.

    <trial>/agent/harness/config.json         the arm (memory) and the setting (context_window)
    <trial>/agent/harness/.state/meta.json    tokens and cost
    <trial>/agent/harness/log/journal.jsonl   every command, context edit and harness summary, in order
    <trial>/verifier/reward.txt               the final tests' reward (or result.json's verifier_result)

Signs of forgetting are estimates. The journal says when the context was trimmed (the model's own transcript edits,
or a harness summary) but not which outputs went, so a repeated command or a re-read counts as "after a trim" when a
trim falls between the two, and as "no trim" otherwise. Re-running tests is normal, so compare the arms rather than
reading either number alone. A re-read is not counted when a write to the file was seen in between; writes are found
by reading the command line (redirection, tee, sed -i, cp, mv, touch, rm), so a write made from inside a script is
missed.

A redone step needs the task's steps: --steps names a JSON file {"<task>": [{"step": "<name>", "command": "<regex>"}]}.
A step is done the first time a command matching its regex exits 0, and redone each later time one does.
"""
from __future__ import annotations

import argparse
import json
import posixpath
import re
import shlex
import statistics
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

READERS = {"cat", "head", "tail", "less", "more", "nl", "bat"}
TRIMS = {"transcript_edit": "model", "compaction": "harness"}
HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*['\"]?([A-Za-z_][A-Za-z0-9_.\-]*)['\"]?")   # not <<< or a shift by a number
SEGMENT = re.compile(r"&&|\|\||(?<![>&])&(?!>)|[;|\n]")


@dataclass
class Trial:
    path: str
    task: str
    arm: str
    setting: str
    reward: float | None = None
    passed: bool | None = None
    cost_usd: float = 0.0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    elapsed_s: float = 0.0
    status: str = ""
    commands: int = 0
    model_trims: int = 0
    harness_summaries: int = 0
    repeats_after_trim: int = 0
    repeats_no_trim: int = 0
    rereads_after_trim: int = 0
    rereads_no_trim: int = 0
    redone_steps: int = 0
    redone: list[str] = field(default_factory=list)


def arm_of(cfg: dict[str, Any]) -> str:
    return cfg.get("memory") or "baseline"


def setting_of(cfg: dict[str, Any]) -> str:
    window = cfg.get("context_window")
    return f"window {int(window):,}" if window else "full window"


def task_of(trial: Path, result: dict[str, Any]) -> str:
    # Harbor names a trial <task>__<suffix>; result.json says it outright when it is there.
    return str(result.get("task_name") or trial.name.split("__", 1)[0])


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def reward_of(trial: Path, result: dict[str, Any]) -> float | None:
    try:
        return float((trial / "verifier" / "reward.txt").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    value = rewards.get("reward") if isinstance(rewards, dict) else None
    return float(value) if isinstance(value, (int, float)) else None


def journal(path: Path) -> list[dict[str, Any]]:
    rows = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue                    # a line cut off when the container stopped
        if isinstance(rec, dict):
            rows.append(rec)
    return rows


def command_of(rec: dict[str, Any]) -> str | None:
    if rec.get("tool") != "bash":
        return None
    try:
        args = json.loads(rec.get("args") or "{}")
    except ValueError:
        return None
    cmd = args.get("command") if isinstance(args, dict) else None
    return cmd.strip() if isinstance(cmd, str) and cmd.strip() else None


def _words(segment: str) -> list[str]:
    try:
        return shlex.split(segment, comments=True)
    except ValueError:
        return segment.split()


def _norm(path: str) -> str:
    return posixpath.normpath(path)


def without_heredocs(command: str) -> str:
    """The command with each heredoc's text left out: it is data, and the lines after its end marker are commands."""
    lines, kept, i = command.split("\n"), [], 0
    while i < len(lines):
        kept.append(lines[i])
        ends, j = HEREDOC.findall(lines[i]), i + 1
        for end in ends:
            while j < len(lines) and lines[j].strip() != end:
                j += 1
            j += 1
        # A << with no end marker after it was a shift or a typo, not a heredoc: keep what follows.
        i = j if ends and j <= len(lines) else i + 1
    return "\n".join(kept)


def reads_and_writes(command: str) -> tuple[set[str], set[str]]:
    """The files a command line reads with a pager-like tool, and the files it visibly writes."""
    reads: set[str] = set()
    writes: set[str] = set()
    body = without_heredocs(command)
    for m in re.finditer(r"(?<![0-9<])>>?\s*([^\s;&|<>]+)", body):
        if not m.group(1).startswith("&") and m.group(1) != "/dev/null":
            writes.add(_norm(m.group(1).strip("'\"")))
    body = re.sub(r"<<<\s*\S+", " ", HEREDOC.sub(" ", body))
    for segment in SEGMENT.split(body):
        words = _words(re.sub(r"[0-9&]*>>?\s*\S+", " ", segment))
        if not words:
            continue
        tool, rest = posixpath.basename(words[0]), words[1:]
        files = [w for w in rest if not w.startswith("-")]
        if tool in READERS:
            reads.update(_norm(f) for f in files if not re.fullmatch(r"\+?\d+", f))
        elif tool == "sed":
            in_place = any(w.startswith("-i") or w.startswith("--in-place") for w in rest)
            scripts = {i + 1 for i, w in enumerate(rest) if w in ("-e", "--expression", "-f", "--file")}
            targets = [w for i, w in enumerate(rest) if i not in scripts and not w.startswith("-")]
            if not scripts:
                targets = targets[1:]                    # the first word is the script
            (writes if in_place else reads).update(_norm(f) for f in targets)
        elif tool in ("tee", "touch", "rm"):
            writes.update(_norm(f) for f in files)
        elif tool in ("cp", "mv") and len(files) >= 2:
            writes.add(_norm(files[-1]))
            if tool == "mv":
                writes.update(_norm(f) for f in files[:-1])
    return reads, writes


def forgetting(rows: Iterable[dict[str, Any]], steps: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Counts of trims, repeats, re-reads and redone steps in one session's journal, in order."""
    out = {"commands": 0, "model_trims": 0, "harness_summaries": 0, "repeats_after_trim": 0, "repeats_no_trim": 0,
           "rereads_after_trim": 0, "rereads_no_trim": 0, "redone_steps": 0, "redone": []}
    trims = 0
    last_run: dict[str, int] = {}          # command -> trims seen when it last ran
    last_read: dict[str, int] = {}         # file -> trims seen when it was last read, while unchanged since
    patterns = [(s["step"], re.compile(s["command"])) for s in steps or []]
    done: set[str] = set()
    pending: str | None = None             # the command whose result comes next
    for rec in rows:
        kind = rec.get("kind")
        if kind in TRIMS:
            trims += 1
            out["model_trims" if TRIMS[kind] == "model" else "harness_summaries"] += 1
        elif kind == "tool_call":
            cmd = command_of(rec)
            pending = cmd
            if cmd is None:
                continue
            out["commands"] += 1
            if cmd in last_run:
                out["repeats_after_trim" if trims > last_run[cmd] else "repeats_no_trim"] += 1
            last_run[cmd] = trims
            reads, writes = reads_and_writes(cmd)
            for f in reads:
                if f in last_read:
                    out["rereads_after_trim" if trims > last_read[f] else "rereads_no_trim"] += 1
                last_read[f] = trims
            for f in writes - reads:
                last_read.pop(f, None)
        elif kind == "tool_result" and pending is not None:
            if rec.get("exit_code") == 0:
                for name, pattern in patterns:
                    if pattern.search(pending):
                        if name in done:
                            out["redone_steps"] += 1
                            out["redone"].append(name)
                        done.add(name)
            pending = None
    return out


def trial_dirs(root: Path) -> list[Path]:
    """Every trial under *root*: a folder whose agent/harness holds a journal. A trial that ran as several sessions
    (agent/harness-2, #9) is left out: its reward belongs to all its sessions, and this benchmark has one."""
    found = {j.parents[3] for j in root.rglob("agent/harness/log/journal.jsonl")}
    return sorted(t for t in found if not (t / "agent" / "harness-2").exists())


def score_trial(trial: Path, steps: dict[str, list[dict[str, str]]] | None = None) -> Trial:
    harness = trial / "agent" / "harness"
    cfg = read_json(harness / "config.json")
    meta = read_json(harness / ".state" / "meta.json")
    result = read_json(trial / "result.json")
    rows = journal(harness / "log" / "journal.jsonl")
    task = task_of(trial, result)
    reward = reward_of(trial, result)
    stamps = [r["ts"] for r in rows if isinstance(r.get("ts"), (int, float))]
    t = Trial(path=str(trial), task=task, arm=arm_of(cfg), setting=setting_of(cfg), reward=reward,
              passed=None if reward is None else reward >= 1.0,
              cost_usd=float(meta.get("cost_usd") or 0.0), input_tokens=int(meta.get("input_tokens") or 0),
              cached_tokens=int(meta.get("cached_tokens") or 0), output_tokens=int(meta.get("output_tokens") or 0),
              elapsed_s=round(max(stamps) - min(stamps), 1) if stamps else 0.0, status=str(meta.get("status") or ""))
    for key, value in forgetting(rows, (steps or {}).get(task)).items():
        setattr(t, key, value)
    return t


COLUMNS = [("setting", "setting"), ("arm", "arm"), ("trials", "trials"), ("pass", "passed"), ("pass rate", "pass_rate"),
           ("cost $", "cost_usd"), ("tokens in", "input_tokens"), ("tokens out", "output_tokens"),
           ("min", "minutes"), ("model trims", "model_trims"), ("harness summaries", "harness_summaries"),
           ("repeats after trim", "repeats_after_trim"), ("repeats no trim", "repeats_no_trim"),
           ("re-reads after trim", "rereads_after_trim"), ("re-reads no trim", "rereads_no_trim"),
           ("redone steps", "redone_steps")]
MEANS = ["cost_usd", "input_tokens", "output_tokens", "model_trims", "harness_summaries", "repeats_after_trim",
         "repeats_no_trim", "rereads_after_trim", "rereads_no_trim", "redone_steps"]


def summarize(trials: list[Trial]) -> list[dict[str, Any]]:
    """One row per setting and arm. Pass rate counts only trials the verifier scored; the rest are means per trial."""
    groups: dict[tuple[str, str], list[Trial]] = {}
    for t in trials:
        groups.setdefault((t.setting, t.arm), []).append(t)
    rows = []
    for (setting, arm), ts in sorted(groups.items()):
        scored = [t for t in ts if t.passed is not None]
        passed = sum(1 for t in scored if t.passed)
        row: dict[str, Any] = {"setting": setting, "arm": arm, "trials": len(ts), "scored": len(scored),
                               "passed": passed, "pass_rate": passed / len(scored) if scored else None,
                               "minutes": statistics.fmean(t.elapsed_s for t in ts) / 60}
        for key in MEANS:
            row[key] = statistics.fmean(getattr(t, key) for t in ts)
        rows.append(row)
    return rows


def _cell(key: str, value: Any) -> str:
    if value is None:
        return "-"
    if key == "pass_rate":
        return f"{value:.0%}"
    if key == "cost_usd":
        return f"{value:.2f}"
    if key in ("input_tokens", "output_tokens"):
        return f"{value:,.0f}"
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def table(rows: list[dict[str, Any]]) -> str:
    """A Markdown table, means per trial except for the counts of trials and passes."""
    head = "| " + " | ".join(name for name, _ in COLUMNS) + " |"
    rule = "|" + "|".join("---" for _ in COLUMNS) + "|"
    body = ["| " + " | ".join(_cell(key, r[key]) for _, key in COLUMNS) + " |" for r in rows]
    return "\n".join([head, rule, *body])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m freehand.integrations.score", description=__doc__.split("\n")[0])
    ap.add_argument("jobs", type=Path, help="a Harbor jobs folder, a job, or one trial")
    ap.add_argument("--steps", type=Path, help='JSON: {"<task>": [{"step": "<name>", "command": "<regex>"}]}')
    ap.add_argument("--json", action="store_true", help="print every trial and the summary as JSON")
    args = ap.parse_args(argv)
    steps = json.loads(args.steps.read_text(encoding="utf-8")) if args.steps else None
    trials = [score_trial(t, steps) for t in trial_dirs(args.jobs)]
    if not trials:
        print(f"no trials under {args.jobs}", file=sys.stderr)
        return 1
    rows = summarize(trials)
    if args.json:
        print(json.dumps({"trials": [asdict(t) for t in trials], "summary": rows}, indent=1))
    else:
        print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
