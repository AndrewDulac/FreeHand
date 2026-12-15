# Benchmark runs (Harbor)

The runtime in `src/freehand/runtime/` is standard-library Python that runs on 3.9, so it can be copied into a task
container as it is. `freehand.integrations.harbor:FreehandAgent` is the Harbor adapter.

Harbor is not a dependency of Freehand; install it next to Freehand in the environment that runs the benchmark
(it needs Python 3.12 or later):

```bash
pip install git+https://github.com/microsoft/FreeHand harbor
harbor run -p tasks/<task> -a freehand.integrations.harbor:FreehandAgent -m gpt-6-astra \
  --ak reasoning_effort=high --ak api_base=http://<proxy>/v1
```

`api_base` includes `/v1`.

The adapter fixes a few settings so that runs are comparable with each other:

- one JSON response per request (no streaming) and no `prompt_cache_key`;
- the API key from the environment (`auth=api_key`), never a ChatGPT sign-in;
- flat prices for the cost in the model's status line ($10 / $1 / $50 per million input / cached input / output
  tokens), whatever the built-in price table says.

## Tasks across sessions

To measure memory across sessions, one task can run as several sessions in the same container. A line holding only
`<!-- freehand: next session -->` in the task's instruction splits it, and each part becomes a new session once the
one before has ended. Each session has its own session folder (`harness`, `harness-2`, ... in the trial's agent
logs). The container's files carry over, and so does the memory file:

- `--ak memory=notes` or `--ak memory=events` gives every session of the trial one memory file, downloaded to
  `memory/`.
- `--ak first_session_max_turns=N` or `--ak first_session_max_cost_usd=X` stops the first session part-way without
  telling the model, so the next part can say "Continue the task."

Harbor's token and cost fields add up all the sessions; its metadata lists each one under `sessions`.

A benchmark session has no context window recorded, so the status line shows the context size without `/ <window>`.

## Scoring long single sessions

`python -m freehand.integrations.score <jobs dir>` reads the trial folders a run leaves and prints one row per setting
(`context_window`) and arm (`memory`): pass rate, cost, tokens, time, and signs of forgetting. It calls no model.

`--ak context_window=N` does not shorten what the API accepts. It puts `/ N` in the status line and starts the
harness's own summary of the conversation at N − 16,384 tokens (`compaction.reserve_tokens`), even with compaction
off. The table counts those summaries apart from the model's own transcript edits.

The journal records that the context was trimmed, not what went, so a repeated command or a re-read of a file counts
as "after trim" when a trim falls between the two. Give `--steps` to count redone steps; the module's docstring has
the format.
