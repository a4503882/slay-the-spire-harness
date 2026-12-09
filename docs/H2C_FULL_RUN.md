# H2-C: Full-run policy and interactive desktop control

> **Supersession note (SPEC 0.4.0):** the dedicated desktop/WebView2 operator
> presentation described below is superseded by the MCP operator adapter in
> [`MCP_ADAPTER.md`](MCP_ADAPTER.md). The full-run driver contract remains
> authoritative: scope and acceptance, CLI `run` mode, budgets, audit
> requirements, and the pause/chat control-generation semantics.

The original Tk presentation was replaced on 2026-09-06 by a complete WebView2
redesign. See [`DESKTOP_REDESIGN.md`](DESKTOP_REDESIGN.md) for current appearance,
runtime and validation. The run/chat/pause contract below remains authoritative;
references to Tk in the dated implementation notes describe the earlier version.

## Scope and acceptance contract

Continue the accepted H2-B adapter with exactly
`opencode-go/deepseek-v4-flash` and `player_visible.v1`. A new `run` CLI mode
uses launcher mode `model_full` and writes separate `artifacts/h2c-runs` data.
The existing `combat` mode continues to stop after one verified combat.

Every strategic and combat action is selected by the model. No scripted
substitution, solver, forced-defeat strategy, provider fallback or auto-restart.
Use the existing native terminal vocabulary: `DEFEAT_COMBAT`, `VICTORY_ACT3`,
`VICTORY_ACT4`. Full-run success requires consistent native terminal state,
outcome, game-over/victory screen and HP, followed by existing independent raw
state/action/replay/guard checks. Combat rewards, modals, room/act changes and
the first combat completion are not a full-run terminal.

Keep one model session per room/act boundary. Carry only validated, <=4096-byte
structured run memory across rooms/acts; reset it on a new native run. Each
new room/act begins with a full public baseline. Audit validation reconstructs
the memory from model responses and checks the next prompt receives it exactly.

Default full-run limits: 256 provider requests including format repairs, 2000
native actions, 7200 seconds total, 180 seconds per provider call. Maximum
configurable values: 1024 requests, 10000 actions, 14400 seconds. Budget stops
are explicit truncations and never accepted native terminals. Transport errors,
invalid responses, unsupported screens and unverified actions are failures.
Always close the owned session/game/process chain and retain last verified state.

Expose `model-progress.json` after each verified action for long-run visibility.
At finish, summarize per-category reported provider tokens, wall latency,
session count, repair count, plan invalidations and memory updates. Missing
usage is null, never silently zero; token totals include provider-reported cache
and reasoning according to that backend's semantics and are not money amounts.
The independent verifier reconstructs the summary from the audit.

## Master's interactive GUI direction

Deliver a Tk desktop conversation window following KR's existing information
architecture: dominant conversation, persistent composer, state/usage rail and
explicit new-game, pause, continue and end-game controls. Tk is already supplied
by Python; no browser, new GUI dependency or KR runtime import is required.

New GUI games start paused and use an isolated native run. Continue explicitly
enables automatic play for that run. Pause immediately gates new submissions;
an already-submitted native action must finish verification before the driver
acknowledges a stable pause. Pending model output is invalidated by a control
generation, even if it arrives after a later Continue. Model requests already
in flight may finish before queued discussion is processed; the UI must show
that phase rather than pretending the model request was aborted.

Sending chat requests a pause and queues discussion. Chat has a dedicated
response schema containing only a visible reply and optional validated memory;
no actions are accepted. The same room session receives current public state
and the operator message. Resume requests a fresh decision baseline, so an old
plan cannot execute after discussion. GUI runs are labeled `human_supervised`
from launch and never included in pure `llm` benchmark results.

The worker thread owns model/native work. The Tk main thread only posts control
requests and renders a queue of events; passive display refresh cannot execute
actions or trigger provider calls. Model explanations appear when received,
with the subsequent verified action result displayed separately. A native
submission and pause are serialized by a lock so no new submission can begin
after pause wins that lock. End-game closes only owned resources. Budget/time
limits remain explicit, including time spent paused; no silent infinite session.

No native content, adapter permission or bridge changes are required. Automated
tests precede handoff; Master performs GUI and real full-run acceptance. Do not
launch or operate the GUI for acceptance without current-turn authorization.

## Implementation handoff (2026-09-05)

- Full-run, interactive pause/chat control, Tk GUI and independent audit extensions
  are implemented. Real GUI layout/interaction and full native-run acceptance are
  pending Master's test.
- `tools/run_tests.ps1 -SkipBridge`: 196 tests passed, compileall passed, all
  PowerShell script AST checks passed. The 22 new tests cover full-run terminal
  versus first-combat reward, truncation, cross-room/act memory, usage accuracy,
  pending-response cancellation, chat action rejection and passive rendering.
- Tk 8.6 is already installed. No GUI was launched or operated during validation.
- The accepted H2-B run `h2b-20260905-193035-dce68089` was checked offline with
  the extended verifier: `valid=true`, `failures=[]`. No artifact was overwritten.
- No Java source changed. The previously verified bridge build is reused.

## Start the GUI

From the cloned project root, after completing [GETTING_STARTED.md](GETTING_STARTED.md):

```powershell
.\tools\start_gui.ps1
```

The launcher starts `pythonw` and returns its PID. The GUI itself makes no model
or game call until **新局（暂停）** is clicked. Before starting a new game, exit
the interactive Steam client yourself; the existing launcher enforces the same
game/mod target and save guards as H2-B. Starting a game uses the already built
bridge. If it is missing, run `tools/run_tests.ps1` first.

The window contains:

- conversation transcript with visible model explanations and separate verified
  execution results;
- persistent message composer, **发送并暂停**, and Ctrl+Enter send shortcut;
- live act/floor/HP/gold, combat/hand/enemy state and actual token usage;
- per-new-game limits, **暂停**, **继续**, and **结束本局** controls.

Discussion stays on the selected model and can update bounded strategy memory.
The native game stays at its current decision while paused. Sending discussion
does not itself choose or execute a card. Continue generates a fresh baseline
decision after discussion. A model call already in progress may take up to its
180-second per-call limit to return before queued discussion/cleanup proceeds.
Pause still prevents its old plan from executing. **结束本局** ends this run and
cleans up; use **暂停** when you intend to continue the same run.

## Manual acceptance steps

1. Open the window and check that the transcript, composer and control buttons
   remain readable at the minimum window size. Check the state rail updates.
2. Start a new game. It should stop at the first decision with no model gameplay
   calls until you send discussion or press Continue.
3. Ask a question about the current choices. Verify the model answers in Chinese,
   discusses this state and does not perform an action. Then press Continue and
   confirm explanations and verified action results appear separately.
4. Pause during a model request, then Continue before that old request returns.
   Confirm the old decision is logged as discarded and no action from it executes.
   Pause during a native action: that action may complete, but no next action
   starts until Continue.
5. Pause, discuss a strategy change and Continue. Confirm the current game remains
   the same and the next decision sees the discussion's validated memory.
6. Test **结束本局** or window close. Wait for owned resources to finish cleanup;
   unrelated processes and normal saves must be unchanged. Such a run is recorded
   as operator-stopped, not successful full-run acceptance.
7. For full-run acceptance, allow a fresh GUI or CLI run to reach a natural
   terminal. The report must pass and `h2-independent-verification.json` must have
   `valid=true`, `failures=[]`. GUI policy mode must be `human_supervised`; a pure
   CLI run must be `llm`. Check guard/descriptor/process cleanup as in H2-B.

## CLI alternative and records

```powershell
# Pure LLM full-run mode; defaults to 256 calls, 2000 actions, 7200 seconds.
.\tools\run_h2_opencode.ps1 -Mode run -SkipBuild

# Optional explicit limits; exceeding one records a truncation, not completion.
.\tools\run_h2_opencode.ps1 -Mode run -SkipBuild -MaxModelCalls 256 -MaxDecisions 2000 -TimeoutSeconds 7200

# Independent verification of an explicit run; also runs automatically at a
# successful full-run finish in both GUI and CLI modes.
.\tools\run_h2_opencode.ps1 -Mode verify -RunDir '.\artifacts\h2c-runs\<actual-run>'
```

Each run records `model-progress.json`, `model-driver.json`, `model-audit.jsonl`,
`model-backend.json`, `episode-report.json`, native traces, guards and replay.
The final driver contains native outcome, terminal/truncation/stopped status,
last verified state, budgets and a model summary with token availability and
memory-update/session/repair counts. The verifier checks the summary against
the entire audit. Accepted native terminal outcomes are `DEFEAT_COMBAT`,
`VICTORY_ACT3` and `VICTORY_ACT4`; no benchmark strength claim follows from one run.
