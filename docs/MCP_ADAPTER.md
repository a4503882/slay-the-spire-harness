# MCP operator adapter contract

| Field | Value |
| --- | --- |
| Document version | `0.3.0` |
| Status | Implemented with offline verification and passive authority monitoring; real-game operator acceptance pending |
| Supersedes | The dedicated desktop/WebView2 operator presentation (`DESKTOP_REDESIGN.md`) |
| Gameplay scope | Four vanilla characters, A0-A20 with bridge 1.2.1-sts-harness.4; expanded live acceptance pending; see `GAMEPLAY_SCOPE.md` |
| Normative parent | [`../SPEC.md`](../SPEC.md) Sections 11.2, 29, 31, 38.4 |

## 1. Position and scope

The MCP operator adapter is the H2 operator interface at the outer boundary
(SPEC Section 31). It exposes the accepted H1 public contract as MCP tools so an
operator-supervised MCP client (a desktop agent host such as Cherry Studio or an
equivalent MCP-capable agent) can observe and drive a live Slay the Spire run
through natural-language supervision.

The adapter is a thin shell. It MUST NOT reimplement normalization, legal-action
generation, validation, action verification, replay, or guard logic. Every
mutation passes through the existing H1 `env.step` path with the current
identity and hash preconditions. The adapter adds no action authority of its own
(SPEC Section 38.4 item 13).

v1 scope is deliberately narrow:

- **Live attach only.** The adapter attaches to the user-owned, Steam-launched
  game/sidecar pair described in [`STEAM_LIVE.md`](STEAM_LIVE.md). It MUST NOT
  launch a game, and it MUST NOT expose `env.reset`, `env.close`, or `quit`.
  Formal isolated episodes remain the responsibility of the existing launcher
  and CLI drivers (`tools/run_h2_opencode.ps1`), outside the MCP boundary.
- **Agent-as-policy.** The MCP client's model is the policy. The adapter does
  not run the OpenCode model driver; per-room sessions, run memory, and
  replanning belong to the client agent's own conversation, not to this
  adapter. Driver-managed autonomous play remains available through the CLI.
- **One attach.** One MCP server instance serves exactly one live attachment
  and one operator session at a time.

Every MCP-attached session is labeled `human_supervised` from attach (SPEC
Section 29). MCP session results MUST NOT be aggregated into pure `llm`
benchmark results.

## 2. Transport and process model

For first-time installation, follow [GETTING_STARTED.md](GETTING_STARTED.md).
Its PowerShell generator emits ready-to-paste JSON using your clone and virtual
environment paths. In the schematic example below, replace every `<project>`
with the absolute clone directory. The placeholder is not expanded by MCP hosts.

- MCP protocol revision `2025-06-18` or later.
- stdio transport only in v1. The server runs as
  `python -m sts_harness.mcp_server` from the project root, started by the MCP
  client. A streamable-HTTP transport MAY be added by a later revision.

  Client configuration example (Cherry Studio or any stdio MCP host):

  ```json
  {
    "mcpServers": {
      "slay-the-spire": {
        "command": "<project>/.venv/Scripts/python.exe",
        "args": ["-m", "sts_harness.mcp_server", "--project", "<project>"],
        "cwd": "<project>",
        "env": {"PYTHONPATH": "<project>/src"}
      }
    }
  }
  ```
- The server connects to the live sidecar through the existing loopback framed
  JSON-RPC 2.0 client (`client.py`, `framing.py`). The sidecar descriptor and
  controller nonce are read from the ACL-restricted live descriptor and MUST
  NOT appear in any tool result, log line, or prompt-visible content.
- stdio stdout is MCP-protocol-only. Logs and diagnostics go to stderr or the
  audit files (Section 8).
- When the MCP client closes stdio, the server exits. It MUST NOT terminate,
  signal, or otherwise affect the game, the sidecar, Steam, or any unrelated
  process (SPEC Sections 11.2, 28.2).

## 3. Attachment and lifecycle

Attachment follows the existing live discovery contract (`live_connection.py`):

1. Load the live discovery pointer (`current.json`).
2. Validate the recorded game PID, process creation time, executable path, and
   sidecar contract before connecting. A stale or contradictory pointer MUST
   fail closed; an old pointer never starts or locates a different game.
3. Verify `game_alive` and the sidecar handshake before reporting attachment.

The attachment is lazy and repairable: if no game is running when the server
starts, the server stays up. `sts_status` reports `attached=false` with an
`attach_error`; observation/action tools report `LIVE_ATTACH_UNAVAILABLE` when
the discovery pointer is missing, or `GAME_NOT_RUNNING` when its recorded game
has exited. Each subsequent tool call MAY re-attempt attachment under
the same validation. The adapter MUST NOT retry attachment so aggressively that
it interferes with game startup; a bounded retry per tool call is sufficient.

Run identity follows SPEC Section 13. The adapter tracks `native_session_id`,
`run_id`, `room_id`, `decision_id`, and `state_seq` from the latest verified
transition. A changed `run_id` revokes control authority (Section 5). Returning
to the main menu or starting another run therefore always drops the adapter
back to observation-only.

## 4. Tool catalog

Tool results are MCP tool results whose content is one JSON document. Errors
use `isError=true` with a structured error document (Section 7). Native submissions are
serial: at most one is in flight. Only a bounded `sts_plan` runs asynchronously;
control pause/release can interrupt it between native steps. Another plan or
ordinary mutation/control grant received while it owns authority is rejected
(SPEC Section 35).

### 4.1 `sts_status` (read-only)

Reports attachment and control state without touching the game:

```json
{
  "schema_version": "sts-mcp-status.v1",
  "adapter_version": "0.1.0",
  "attached": true,
  "game_alive": true,
  "sidecar": {"bridge_version": "1.2.1-sts-harness.3", "protocol": "communicationmod-harness.v2"},
  "identity": {"run_id": "run_...", "room_id": "room_...", "decision_id": "decision_...", "state_seq": 42},
  "control": {"state": "observing", "bound_run_id": null, "generation": 3},
  "fairness_profile": "player_visible.v1",
  "policy_label": "human_supervised"
}
```

### 4.2 `sts_observe` (read-only)

Returns the latest verified state. It MUST NOT send a native state-changing
command and MUST NOT start any autonomous behavior (SPEC Section 20.2).

```json
{
  "schema_version": "sts-mcp-observation.v1",
  "authority": {"control_state": "observing", "may_submit": false},
  "control_generation": 3,
  "observation": {"schema_version": "sts-observation.v1", "...": "..."},
  "legal_actions": {"schema_version": "sts-legal-actions.v1", "...": "..."}
}
```

- `observation` and `legal_actions` are the exact H1 `player_visible.v1`
  documents, including their hashes. The adapter MUST NOT add, remove, or
  rephrase fields.
- `may_submit` is true only in the `controlling` control state with a current
  run binding. It is presentation metadata; submission preconditions are
  re-evaluated at submit time regardless.
- After an episode failure (`EPISODE_FAILED` semantics), `sts_observe` surfaces
  the failure rather than advertising an actionable state.

`sts_observe` keeps its default raw document above. Optional `view` is
`raw`, `decision` or `play`; `full_context` is boolean. A selected compact view
returns `sts-mcp-observation-view.v1` with one `state` document and the original
public hashes. `view=play,full_context=true` is the complete detail recovery path.

### 4.3 `sts_take_control` (control)

Grants action authority for the currently observed run. It also returns one
`state` view (default `play`, optional `raw`/`decision`) of the exact observation
it bound, retaining the compatible control/identity fields. That published
snapshot stays in the adapter for `sts_plan`; it is not silently refreshed before
matching a caller's expected hash.

- Precondition: attached, game alive, and an in-run `run_id` is observed.
- Effect: control state becomes `controlling`, bound to the current `run_id`,
  with a fresh control generation.
- In state `paused` for the same run, `sts_take_control` is the resume
  operation: it returns to `controlling` with a new generation. Any action
  preconditions captured before the pause are invalid.
- In state `controlling` for the same run the call is idempotent.
- This tool implements the operator's explicit grant (SPEC Sections 11.2, 31).
  MCP clients SHOULD require operator confirmation for this tool, and every
  call is audited with its request provenance (Section 8). The adapter cannot
  distinguish operator-initiated from model-initiated calls at the protocol
  level; benchmark configurations MUST record the client's tool-confirmation
  policy in the session fingerprint (SPEC Section 29.6).

### 4.4 `sts_pause` (control)

Freezes submission authority while retaining the run binding.

- Effect: `controlling` becomes `paused`; the control generation increments.
- Idempotent in `paused`. In `observing` it is a no-op returning current state.
- A paused adapter rejects `sts_submit_actions` with `CONTROL_PAUSED`. Pause
  never sends a native command; the game remains at its current decision.

### 4.5 `sts_release` (control)

Relinquishes all authority: control state becomes `observing`, the run binding
is cleared, and the control generation increments. Idempotent. Manual play in
the game is unaffected; release is the normal way to hand a run back.

### 4.6 `sts_submit_actions` (mutating)

Submits one action batch for the current decision.

```json
{
  "decision_id": "decision_...",
  "expected_observation_hash": "sha256:...",
  "expected_legal_actions_hash": "sha256:...",
  "control_generation": 4,
  "stop_on_failure": true,
  "actions": ["act_...", "..."]
}
```

Adapter-side preconditions, evaluated in order before any H1 call:

1. Control state is `controlling`; otherwise `CONTROL_NOT_GRANTED` or
   `CONTROL_PAUSED`.
2. The bound `run_id` still equals the current observed `run_id`; otherwise
   `RUN_AUTHORITY_REVOKED` and control drops to `observing`.
3. `control_generation` matches the adapter's current generation; otherwise
   `STALE_CONTROL_GENERATION` (the client must re-observe).
4. `actions` contains 1-12 current public `action_id` strings; a non-combat
   decision submits exactly one action (SPEC Section 29).

On pass, the adapter builds the `sts-action-batch.v1` envelope with the current
identity fields and calls `env.step`. H1 validation, execution, verification,
and partial-success semantics are unchanged (SPEC Sections 15-16, 22). The
result is the H1 transition document (`sts-transition.v1`) plus the adapter's
control state after the step. H1 error codes pass through unchanged.

`stop_on_failure` MUST be `true` in v1. Batch execution stops at the first
failure; earlier successes remain successful and audited (`PARTIAL_SUCCESS`).

### 4.7 `sts_capture_frame` (read-only, conditional)

Exposed only when the attached sidecar implements `capture_frame`
(SPEC Sections 19.1, 32). Returns the frame as MCP image content plus the
associated `state_seq` and `observation_hash`. The frame is auxiliary and never
expands action authority. When unsupported, the tool is absent from the tool
list; a direct call fails with `LIVE_FEATURE_UNAVAILABLE`.

### 4.8 Not exposed

The following remain unavailable through MCP in v1, matching the live RPC
boundary (`STEAM_LIVE.md`): `env.reset`, `env.close`, `quit`, raw
CommunicationMod commands, `KEY`/`CLICK`, debug state mutation, and every
operator-only action in SPEC Section 15.4.

## 5. Control authority model

```text
DETACHED (no attach / no live run)
  -> OBSERVING (attached; default)
  -> CONTROLLING (take_control, bound to current run_id)
  -> PAUSED (pause; binding retained, generation incremented)
  -> CONTROLLING (take_control again = resume; new generation)
  -> OBSERVING (release, or run identity change from any state)
```

- Action authority exists only in `CONTROLLING` and only for the bound run.
- Every authority change increments the control generation and is audited.
- The generation gate mirrors `InteractiveControl`: a submit carrying an older
  generation is rejected even when its observation hash would still match.
- A background observer reads `env.observe` every 250 ms after attachment,
  using a separate client with a two-second socket timeout. It never attaches
  to or launches a game by itself. Run changes, game exit, malformed state or
  loss of the attached connection revoke authority without another MCP call.
  Unchanged observations create no audit entries and send no native commands.
- Tool handling and passive state updates share one authority lock. An already
  submitted H1 batch finishes before a queued pause is acknowledged; after that
  acknowledgement, later submissions are rejected. This preserves H1's existing
  batch semantics, including stop-on-first-failure, without a second action path.
- An unverified native result pauses control. A missing/unknown native response
  revokes it and prevents taking control of that native session again through
  the same adapter. Such a request remains unresolved in the audit; no automatic
  retry or successful verification is permitted.
- The adapter holds no gameplay intelligence: it never selects, ranks, or
  retries an action on the client's behalf, and it never submits without a
  client call.

## 6. Fairness and information boundary

- Tool results expose only the `player_visible.v1` projection
  (SPEC Section 12.1). The `omniscient_debug.v1` profile MUST NOT be served
  over MCP.
- Tool results MUST NOT contain the controller nonce, sidecar descriptor paths,
  raw bridge exports, save paths, or credentials (SPEC Sections 19, 29.4).
- A tool result SHOULD stay under 1 MiB. If a serialized observation would
  exceed that, the adapter MUST fail the call explicitly
  (`OBSERVATION_TOO_LARGE`) rather than truncate silently.
- Screenshots follow SPEC Section 32 and remain auxiliary.

## 7. Error model

Adapter-owned error codes, alongside the SPEC Section 34 codes that pass
through from H1:

- `LIVE_ATTACH_UNAVAILABLE` - no valid discovery pointer or validation failed;
- `GAME_NOT_RUNNING` - no live game process is attached;
- `NO_ACTIVE_RUN` - control was requested while no in-run identity is observed;
- `UNSUPPORTED_RUN` - control was requested for a run outside the supported
  envelope (character/ascension/readiness), per the live support boundary;
- `CONTROL_NOT_GRANTED` - mutating call in `observing`;
- `CONTROL_PAUSED` - mutating call in `paused`;
- `RUN_AUTHORITY_REVOKED` - bound run no longer current;
- `STALE_CONTROL_GENERATION` - submit predates the latest control change;
- `LIVE_FEATURE_UNAVAILABLE` - optional sidecar feature absent;
- `OBSERVATION_TOO_LARGE` - serialized result exceeded the size limit.

Errors preserve the most recent verified identities and never include
credentials or unbounded payloads (SPEC Section 34).

## 8. Audit

Each server run writes one append-only session log:

```text
artifacts/mcp-sessions/<mcp_session_id>/
  mcp-events.jsonl
  session.json
  h1-requests.jsonl
```

One event per tool call records: wall time, MCP request ID, tool name,
argument digest (not raw bulk payloads), identity tuple
(`native_session_id`/`run_id`/`room_id`/`decision_id`/`state_seq`), control
state and generation before/after, the H1 request/result correlation for
mutations, error code when failed, and elapsed milliseconds. `session.json`
records adapter/MCP/sidecar/bridge versions, the live-link fingerprint, the
client's declared tool-confirmation policy when provided, and the
`human_supervised` label.

No credential, controller nonce, or raw hidden state is written
(SPEC Sections 33-34). MCP session artifacts are operator-supervised live
records, not benchmark scores.

### 8.1 Version 2 evidence and independent verification

Adapter `0.2.0` writes `sts-mcp-session.v2` and `sts-mcp-event.v2`.
Events have contiguous indices and a chained content hash; session metadata
seals the final count/head, request-set hash, source hashes and explicit close.
Each attachment binds the live-link digest, native session, environment
fingerprint, sidecar protocol and bridge version. Paths/nonce values are not
copied into the MCP audit. Client confirmation policy, when declared as
`capabilities.experimental.stsHarness.toolConfirmation`, accepts `always`,
`per_tool` or `none`; it is recorded as a client declaration, not an authority grant.

Before every `env.step`, `h1-requests.jsonl` durably records the bounded public
H1 envelope, control generation and pre-state reference. Its unique
`request_id` is carried into H1's submitted batch. The single completion event
binds that request to the returned transition/hash chain and action-result
digest. Rejected/malformed/oversized tool calls are each logged exactly once.
Observer-driven revocations and client disconnects have explicit events.

Close the MCP client to seal its session, then verify explicit directories:

```powershell
.\tools\verify_mcp_session.ps1 `
  -SessionDir '.\artifacts\mcp-sessions\<session-id>' `
  -RunDir '.\artifacts\steam-live\runs\<native-run-id>' `
  -OutputPath '.\artifacts\mcp-sessions\<session-id>\verification-01.json'
```

Pass multiple `-RunDir` values only if that session attached to multiple native
processes. An existing output file is never overwritten. Without `-OutputPath`,
the verifier only prints its report. It never contacts the game or edits a trace.
The game may remain open; its evidence files must remain stable during this
offline check. Concurrent writes cause `EVIDENCE_CHANGED_DURING_VERIFICATION`.

The verifier checks the closed MCP chain, durable intents, control generations,
attachment/source identity and request/result correspondence. It reuses H1's
offline hash validation, independently rebuilds live observations/legal actions
from raw states (including manual run boundaries), resolves each touched native
action and recomputes its semantic proof. Valid legality rejections stay separate
from verified actions; missing replies, unverified native actions, orphan requests,
source mismatches and tampering fail verification.

`valid=true` establishes audit integrity for that session, not game strength or
manual acceptance. `acceptance_coverage` lists which control/decision cases are
actually present; `manual_acceptance` remains `pending`. Version 1 logs are
rejected as `UNSUPPORTED_MCP_AUDIT_VERSION`; they are never rewritten or relabeled.
After code changes, restart the game normally and reconnect the MCP client
before collecting current-version evidence. A still-running older sidecar fails
the native-source check explicitly.

## 9. Acceptance (live MCP acceptance)

The v1 adapter is accepted only when all of the following hold:

1. With no game running, the server starts, every tool fails with a structured
   `GAME_NOT_RUNNING`/`LIVE_ATTACH_UNAVAILABLE` error, and no game or sidecar
   process is created.
2. After a normal Steam launch (STEAM_LIVE.md), attachment succeeds and the
   reported identity equals the sidecar's own status.
3. In `observing`, read-only tools produce no H1 mutation audit entries and no
   native state change.
4. `sts_submit_actions` in `observing` and in `paused` is rejected
   (`CONTROL_NOT_GRANTED`/`CONTROL_PAUSED`) with the game state unchanged.
5. After an operator-directed `sts_take_control`, the client agent completes at
   least one full combat and one non-combat decision through
   `sts_observe`/`sts_submit_actions`, with every action carrying post-state
   verification from H1.
6. A submit carrying a pre-pause generation is rejected
   (`STALE_CONTROL_GENERATION`); after resume, a fresh observation executes
   normally.
7. A run identity change (return to menu or new run) revokes authority without
   any client call.
8. `sts_release` leaves the game running and manually playable; client
   disconnect exits the server without touching the game, sidecar, or Steam.
9. `mcp-events.jsonl` is complete for the session, and the independent verifier
   rebuilds every H1 transition/action proof touched by the session with no
   failure.
10. The session is labeled `human_supervised` and is not counted in any `llm`
    aggregate.

### 9.1 Operator closeout procedure

1. Start a fresh game process normally through the configured Steam entry and
   connect the updated MCP adapter. Check attachment/observation first. With no
   control granted, a submission must be rejected without changing the game.
2. In Ironclad A0, explicitly take control. Exercise Neow's transform/remove/
   upgrade reward when available: opening its required selection modal must be
   a verified `choose_option`, followed by a separate typed card-selection action.
   Do not restart repeatedly to force this optional random reward.
3. Complete one combat and one non-combat decision. Pause, confirm submission
   rejection, then take control again. Submit with the recorded pre-pause
   generation to confirm rejection; observe afresh before the next real action.
4. Release control and continue manually. Take control again, then manually
   return to the menu or start another run. Without asking the client to poll,
   allow the observer to record `authority_monitor` and revoke the old binding.
5. Disconnect the MCP client. The game/sidecar/Steam must stay open and manual
   play must remain possible. Verify the now-closed session using the command
   above, inspect `valid`, `failures`, action counts and acceptance coverage.

Automated tests use a real loopback H1 RPC server/runtime with a simulated native
command sink. They cover delayed Neow selections, stale/paused control, queued
pause during an in-flight step, passive revocation, lost replies and tamper
rejection. These are automated integration checks; Master owns real-game acceptance.

## Client-side continuous plans

The terminal operator now has a persistent blocking client and a shared executor
for explicit combat/shopping/selection plans. This is a client-side optimization:
it calls the existing `sts_submit_actions` once per native action, reuses returned
state, and exposes one final result to the caller. It does not add a second H1
mutation path or a model policy to this adapter. See
[`OPERATOR_PLANS.md`](OPERATOR_PLANS.md) for the schema, request budget, lossless
state deltas, local waiting, and interruption/reconciliation behavior.

## 10. Later work (not v1)

- exposing formal isolated episode launch through MCP;
- streamable-HTTP transport and multi-client fan-out;
- driver-managed autonomous play supervised through MCP chat;
- Act 4/Heart and additional characters, per SPEC promotion rules.

## 10. Explicit direct plans (adapter 0.3.0)

`sts_plan` exposes the existing `PlanExecutor` directly. Required arguments are
`expected_observation_hash`, `control_generation` and `steps`; optional
`max_seconds`, `view` (default `play`) and `full_context` are accepted. The
published `tools/list` includes an action-specific JSON schema. All suffix
structure is validated before the first native submit. Type/label-only native
steps and stable payload subsets remain compatible; unknown fields/types fail
with the exact zero-based step/field path. Dynamic matching stays unique and
observation-bound, with no fuzzy matching or replacement action.

Limits are 1-32 logical steps, 32 native submissions total, eight native actions
within one workflow, and at most 45 seconds between action boundaries. The
server-owned plan budget is 80, including invalid/stale requests; CLI workers
retain their configurable budget. An in-flight H1 action completes verification
before a timeout or interruption takes effect. Failed/unknown actions are never
retried. Ordinary plans retain the existing room/turn boundary rules.

Explicit steps `shop_remove(card_instance_id,max_price)`,
`navigate(map_node_id,open_on_arrival?)`, `open_shop` and `open_chest` are described
in [OPERATOR_PLANS.md](OPERATOR_PLANS.md). The model still chooses every card,
route, purchase, event cost and reward. Workflows use the same session.submit,
current H1 hashes, native permission path, risk checks and audit correlation as
native steps. `shop_remove` additionally checks exact payment and deck removal.
Arrival/new choices are normal stops, not permission to continue the suffix.
An exact `boss_...` target is required to authorize boss entry.

The JSON result is `sts-mcp-plan-result.v1` with native receipts, counts,
`stop_reason`, `stop_kind`, `stop_step` and one latest `state` view. Direct play
views are self-contained compact baselines, with a description lookup and all
current legal options/targets. `full_context=true` expands complete public data.
CLI play views can use item deltas from saved hash-verified history. Raw hashes
and audits are unchanged; no provider request/token/cost reduction is claimed.

The stdio reader dispatches only the long plan asynchronously. The authority
lock is held for each native call, not the full plan. `sts_pause`/`sts_release`
and valid matching cancellation notifications set an interruption signal before
waiting for the current native call to settle. Competing `sts_plan`, ordinary
`sts_submit_actions` and `sts_take_control` fail with `PLAN_IN_PROGRESS`.
Activity is tracked independently of the nullable JSON-RPC ID; malformed cancel
parameters do not terminate the transport.

Every native child is audited as `sts_submit_actions` with its own durable H1
intent/correlation and `<plan request ID>:native:<index>` request ID. The final
plan summary carries no second H1 correlation and uses its actual completion
control state, preserving event continuity across pause/release. New executor,
workflow/schema, view and risk sources are included in audit source fingerprints.

Register the stdio command from Section 2 in the MCP host, reload that connection,
and confirm that its tool list includes `sts_plan`. Copying the skill directory
alone does not register an MCP server. The persistent CLI is available when the
host has no direct MCP tools. Setup, generated configuration, and initial
read-only connection checks are covered in [GETTING_STARTED.md](GETTING_STARTED.md).
