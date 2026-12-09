# H2-A/B: OpenCode Go one-combat adapter

For the subsequent full-run driver and conversation GUI, see
[`H2C_FULL_RUN.md`](H2C_FULL_RUN.md). The scope and evidence below describe H2-A/B.

## Current live evidence (2026-09-05)

Master reported that the model completed the combat. The corresponding run
`artifacts/h2b-runs/h2b-20260905-193035-dce68089` was inspected read-only and
confirms the H2-B single-combat objective:

- Model: `opencode-go/deepseek-v4-flash`, OpenCode `1.18.16`, `policy_mode=llm`.
- Episode and model driver: `status=passed`, `one_combat_completed=true`.
- Final floor: 1; HP: 74/80; combats entered/completed: 1/1; combat turns: 3.
- Provider requests/responses: 7/7; room sessions: 2; native actions: 14/14
  accepted. Rejected/unverified actions: 0/0. No format-repair or controller-failure
  events in the model audit.
- `h2-independent-verification.json`: `valid=true`, `failures=[]`; all 32 H1
  checks true and model audit valid, binding 7 calls to 14 native actions.
- Normal-data guard unchanged with no changes; owned Java/worker/model processes
  stopped; descriptor removed; no related residual processes; no timeout/error.
- Backend reports tool denial, disabled plugins, isolated config and no agent
  step limit. All 53 recorded `environment.json.harness.files` hashes match the
  current files (0 missing/mismatched).
- Independent-verification SHA-256:
  `F056DB441F4CB760918DA3BA8A1B6183459A181DF2ADDDEF9EDA5691DD247B4A`.
- Model-driver SHA-256:
  `677C604DEDA11C599E7739FCF58F18022F02FF797811FA93BC01A2E6F681581C`.

This records Master's live run and its existing independent verification; the
handoff inspection did not rerun the game. It establishes the single-combat
H2-A/B subset, not full-run play, general policy strength, or complete H2 UI
acceptance. Earlier pending-live notes below describe their historical phase.

## Scope and fixed target

Implement the H2 controller and one OpenCode 1.x backend, defaulting to exactly
`opencode-go/deepseek-v4-flash`. The local catalog on 2026-09-05 lists that ID
under OpenCode 1.18.16. No provider/model substitution is permitted. This is
the H2-A/B subset; full-run benchmarking, OpenCode2/AGY adapters and the operator
UI remain later milestones. H1-C accepted artifacts remain historical and immutable.

Reuse KR's backend/result/session design, not its OpenCode2 transport or runtime
dependencies. Retain STS's existing launcher, native authority, guarded profile,
public observations, legal actions and per-action verification.

## Controller contract

- Fresh backend session for each (episode, native session, run, room, act).
- The first request contains the player-visible observation and legal actions;
  subsequent requests send a top-level observation delta plus the complete
  current legal actions. Removal of a field is explicit. Baseline references
  and hashes bind each delta to its prior request, never to an unobserved state.
- Responses echo request ID and observation hash and contain a bounded list of
  current legal action IDs. Resolve IDs only against that request's candidates.
  Execute one action at a time through H1 with fresh preconditions, matching
  subsequent planned actions by type and exact payload. Never guess targets.
- Discard the remaining plan on room, combat turn or decision-kind change, an
  end-turn action, terminal state or a no-longer-legal planned action. Log the
  reason. Normal combat plans should contain the intended turn plus end_turn;
  required replanning is explicit rather than silently repeating calls.
- Deduplicate an unchanged decision. Bind replies to the still-current state
  before applying memory or submitting any action. A transport failure ends the
  controller; only recoverable response format errors get one repair in the
  same session with the same request ID, state and candidates.
- Bounded structured run memory is optional and advisory. Native state wins.
- Audit public prompts, final visible replies, usage and wall latency, repair,
  model/session/request IDs, plan invalidations and H1 transition references.
  Do not request or retain private reasoning content. Unavailable usage is null.

## Backend and tool boundary

Use an owned loopback-only `opencode serve --pure` process with ephemeral HTTP
authentication, a fresh empty working directory and isolated configuration.
Preserve existing OpenCode credentials through its normal auth store; do not
print/copy credentials or modify user config. Disable external plugins,
instructions, tools, MCP, compaction and autoupdate in this policy environment.
Validate effective config and the dedicated agent permissions before prompting.
The model gets no file/tool authority to inspect saves, raw traces, seed data or
the repository. Config and all process credentials stay outside prompts/audits.
Any tool invocation, model mismatch, unexpected response, failed abort or
cleanup is an explicit failure. No fallback and no automatic transport retry.

## Budgets and acceptance

Default: 32 provider calls including repairs, 120 native actions, 1200 seconds
per episode, 180 seconds per provider call. Stop after the first combat's
native completion event corroborated by post-state lifecycle. Pre-combat route
choices are also LLM decisions; do not use a scripted policy to play for it.

Automated tests cover malformed/stale/duplicate responses, modal/turn/run
boundaries, plan invalidation, memory size, hidden fields, provider mismatch,
tool rejection, null usage and failure cleanup. Run the canonical project gate.
Provide a CLI catalog/preflight probe, a three-turn same-session provider smoke, a one-combat
launcher and offline audit verification. Live-provider and visual acceptance
remain Master's manual phase per SPEC 38.4; implementation checks must not be
reported as a completed real model combat.

## References

- https://opencode.ai/docs/server/ (owned server, session/message APIs)
- https://opencode.ai/docs/config/ (isolated config and effective-config checks)
- https://opencode.ai/docs/permissions/ (deny model tool authority)

The official HTTP API documentation was consulted and the installed server's
effective config, catalog and session permissions were checked during development;
V2 endpoints from the KR adapter are not assumed compatible.

## Implementation evidence (2026-09-05)

- `tools/run_tests.ps1`: all 168 Python tests passed (28 new H2 tests),
  compileall and all PowerShell AST checks passed, Maven `BUILD SUCCESS`.
- Bridge: unchanged version `1.2.1-sts-harness.3`, 358426 bytes, SHA-256
  `7E01DF32B9F6EB6F0E73964412F5AD77040B1174DF49EF3317966963540AF951`.
- Saved no-inference preflight:
  `artifacts/h2b-probes/20260905-183647-259745-preflight.json`:
  OpenCode `1.18.16`, exact model present, provider connected, effective config
  isolated, tools denied, external plugins disabled, owned model process stopped.
  A fresh empty session's wildcard-deny permission was read back successfully.
- No real provider generation or native model combat was performed in that
  initial implementation phase. The later live evidence is recorded above.
- Existing H1-C accepted runs remain evidence for their recorded source, not
  fresh native acceptance of these H2 changes. Existing Python H1 regressions
  passed in the full gate; no old native artifact was edited or relabeled.

## Commands for Master's manual acceptance

Run from the cloned project root in PowerShell. Complete
[GETTING_STARTED.md](GETTING_STARTED.md) first to configure local paths.

```powershell
# Read-only catalog/config/session-permission check; no inference or game.
.\tools\run_h2_opencode.ps1 -Mode preflight

# Three real calls in the same session; no game. Each must return the exact
# requested JSON object with probe=STS_H2B_MODEL_OK and turn=1, 2, then 3.
.\tools\run_h2_opencode.ps1 -Mode smoke

# Close the interactive Steam client yourself first. This starts an isolated
# game, lets the selected model make every decision, and stops after one combat.
# SkipBuild reuses the bridge verified above; omit it if the bridge has changed.
.\tools\run_h2_opencode.ps1 -Mode combat -SkipBuild

# Explicit re-verification of the run directory printed by the combat command.
.\tools\run_h2_opencode.ps1 -Mode verify -RunDir '.\artifacts\h2b-runs\<actual-run>'
```

Stop if smoke fails. Do not change model/provider to obtain a green result.
The combat command runs the independent verifier automatically after a successful
launcher result. Expected evidence:

1. `episode-report.json`: `status=passed`, guard unchanged, owned game/worker
   stopped, descriptor removed, no related residual processes.
2. `model-driver.json`: exact model, `policy_mode=llm`, `one_combat_completed=true`,
   `status=passed`, positive model/native-action counts, model process stopped.
3. `h2-independent-verification.json`: `valid=true`, `failures=[]`. The verifier
   rebuilds native action proofs and completion semantics, plus every prompt
   baseline/delta, response-selected plan and its executed H1 actions.
4. `model-audit.jsonl`: visible final responses, request/session/model bindings,
   usage and wall time, any repair/replan reason. It excludes provider reasoning
   parts. Native `metrics.json.model_*` remains null because the native worker
   cannot observe provider calls; actual per-call usage is in this separate audit.

OpenCode's normal auth/session store is reused without copying credentials.
Dedicated sessions are aborted/closed by the adapter but retained in that store;
the adapter does not delete conversation records. The audit exports only final
visible text. This is not a promise about OpenCode's own internal data retention.
Likewise, the Harness never retries a transport failure; any internal provider
retry behavior belongs to the pinned OpenCode runtime.

This is an HTTP/CLI integration with no operator UI yet. No Windows UI automation
is required or authorized by these implementation instructions.

## Agent step-limit correction (2026-09-05)

Master's live tests exposed an adapter configuration bug. The initial dedicated
agent used `steps: 1`, which limits OpenCode's agent loop rather than Harness
requests. OpenCode injects a task-summary system prompt at that limit:
https://opencode.ai/docs/agents/#max-steps . The run
`artifacts/h2b-runs/h2b-20260905-190343-17774672/model-audit.jsonl` contains valid
decision JSON interleaved with `MAXIMUM STEPS REACHED` summaries; it failed
with `RESPONSE_INVALID_JSON` after 5 calls and 2 native actions, before combat.
That failed run remains unchanged and is not accepted evidence.

The adapter now omits `steps` and rejects any effective `steps`/legacy `maxSteps`
limit during preflight. Tool permissions, plugins, config isolation and Harness
call/action/time budgets are unchanged. Increasing the format-repair budget or
stripping summary prose would conceal the fault and is not part of the fix.

Smoke now checks three exact JSON replies in one session and preserves the
received smoke-turn evidence on failure. Automated regression tests inject a
valid first reply followed by a step-limit summary and require failure without
retry. The corrected project gate passed 174 tests, compileall and PowerShell
parsing (`run_tests.ps1 -SkipBridge`); no Java source changed, so the bridge build
above was reused. Corrected no-inference preflight passed:
`artifacts/h2b-probes/20260905-191356-033615-preflight.json`, including
`agent_step_limit_unset=true`. At that point a corrected live rerun remained
pending; the later successful combat is recorded in Current live evidence above.
