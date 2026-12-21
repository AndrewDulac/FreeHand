# Team API

Format: Team Topologies' Team API
[template](https://github.com/AndrewDulac/agent-setup/blob/main/docs/team-api-template.md), ©
2018-2020 Team Topologies, [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), so this page is
CC BY-SA 4.0 too.
It's a snapshot at one point in time. This page covers this fork, AndrewDulac/FreeHand, not Microsoft's upstream
project.

Date: 2026-12-20

- **Team name and focus:** Freehand. We're for finding out whether a coding agent working on its own does better in
  one long session when it can see its full record and runs on the model its owner chose. We try that in Andrew's copy
  of FreeHand. Our one known user is Andrew, who wants a coding agent he can leave on long tasks. Today he uses
  Claude Code for his work, and FreeHand when he's trying ideas, but how much he uses each is an
  [open question](#open-questions). What he has told us:
  - A profile should set the model a session starts on, and switching models later should still work.
  - His question is whether a model that trims its own context forgets what it was doing in one long session, and
    whether a full record and several shells do better.
  - Tell the model where its record is, rather than building a new one. FreeHand already saves every command's full
    output.
  - On 18 Dec 2026 he paused development, to watch where upstream goes before building more.
- **Team type:** stream-aligned.
- **Seats** (ours to change as the work does,
  [ADR 0014](https://github.com/AndrewDulac/agent-setup/blob/main/docs/decisions/0014-a-small-human-company.md)):

  | Role family | Specialty | Term |
  | --- | --- | --- |
  | [team-lead](https://github.com/AndrewDulac/agent-setup/tree/main/org/roles) | | standing |
  | [engineer](https://github.com/AndrewDulac/agent-setup/tree/main/org/roles) | | per issue |
  | [designer](https://github.com/AndrewDulac/agent-setup/tree/main/org/roles) | | called in |
  | [specialist](https://github.com/AndrewDulac/agent-setup/tree/main/org/roles) | | called in |

  The team lead is the `Freehand lead` session. It shapes our bets, starts an engineer session for each piece of
  work, merges after review, and runs the twice-weekly upstream check. An engineer is a session started for one
  issue, in its own worktree. A fresh
  [`designer`](https://github.com/AndrewDulac/agent-setup/blob/main/agents/designer.md) is called in for a change to
  what users see or do, such as the terminal, browser or desktop interface, and any other specialist is defined from
  its O\*NET occupation and its field's standard.

  Reviewing isn't a seat. Each round, a fresh
  [`engineer`](https://github.com/AndrewDulac/agent-setup/blob/main/agents/engineer.md) reviews the change,
  clean-room, and a PR that changes a role, a rule or a standard also gets a fresh
  [`org-design-reviewer`](https://github.com/AndrewDulac/agent-setup/blob/main/agents/org-design-reviewer.md).
- **Part of a Platform? (y/n) Details:** n.
- **Do we provide a service to other teams? (y/n) Details:** n. No other team depends on this fork.
- **What kind of Service Level Expectations do other teams have of us?** None. Best effort, no on-call.
- **Software owned and evolved by this team:** this fork. Most of its code is upstream's,
  [microsoft/FreeHand](https://github.com/microsoft/FreeHand), a dependency we track and merge in, not a team we talk
  to. The fork's main changes from upstream:
  - The journal sentence (`journal_prompt`), which tells the model where its record is.
  - Model profiles that set the starting model, and switching models after the first message.
  - Named shells.
  - Two memory kinds, `notes` and `events`, both off by default.
  - Harbor running one task as several sessions that share a memory file.

  The full list is `git log upstream/main..main`.
- **Versioning approaches:** upstream's version numbers, unchanged. We merge upstream in, and we don't release the
  fork.
- **Wiki search terms:** FreeHand, Freehand lead.
- **Chat tool channels:** none. Sessions talk through Claude Code's cross-session messages.
- **Time of daily sync meeting:** none.

### What we're currently working on

- **Our services and systems:** nothing. Development is paused. We check upstream's releases and merged PRs twice a
  week and report anything interesting to Andrew.
- **Ways of working:** a change gets a clean-room review in Cambium before it's pushed. We merge our own reviewed PRs
  with `cambium-github merge`, inside a bet Andrew approved, except files `.cambium/hard-limits` lists, which Andrew
  merges.
- **Wider cross-team or organisational improvements:** cutting rules that gate on Andrew or add ceremony
  ([agent-setup#287](https://github.com/AndrewDulac/agent-setup/issues/287)).

### Teams we currently interact with

| Team name/focus | Interaction Mode | Purpose | Duration |
| --------------- | ---------------- | ------- | -------- |
| Agent setup (platform) | X-as-a-Service | Session rules, reviewer templates and the roster | ongoing |
| Cambium (platform) | X-as-a-Service | Local review before a push, and `cambium-github merge` | ongoing |

> Team Interaction Modes: (Collaboration, X-as-a-Service, Facilitating)

### Teams we expect to interact with soon

None.

## Open questions

- Is Andrew the only user, or is the fork meant for others too?
- How often does Andrew use FreeHand today, and on what kind of task, compared with Claude Code?
- Does the mission stay as it is while development is paused, or does it become "follow upstream and pick up what fits"?
- What would make Andrew resume work: an upstream change, a result from the paused benchmark, or something else?
