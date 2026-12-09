# Continuous operator plans

Use direct `sts_plan` when that tool is already available in the MCP client.
Otherwise use this persistent CLI path with `--view play`. The client model
chooses an explicit sequence; one persistent local worker executes and verifies
it through the existing MCP/H1 path, then returns once. Combat, purchases,
selection/confirmation and known navigation steps use the same executor.
It does not start another model, choose replacement actions, or launch a game.

## Start and control

Complete [GETTING_STARTED.md](GETTING_STARTED.md) first to install the virtual
environment, configure paths and start the Steam game. From the project root:

```powershell
$StsStart = & .\.venv\Scripts\python.exe .\tools\mcp_live_client.py start --max-plans 80 | ConvertFrom-Json
$StsSession = $StsStart.session_directory
```

The command starts a hidden local worker and returns `session_directory`.
Startup is read-only: the MCP session begins in `observing` mode. Pipe an
explicit JSON request directly to the client, consuming its stdout in the same
terminal call. There is no need for a model round to create a request file:

```powershell
@'
{"op":"take_control"}
'@ | & .\.venv\Scripts\python.exe .\tools\mcp_live_client.py request $StsSession --view play
```

Use ASCII JSON (Unicode escapes for non-ASCII labels) with Windows PowerShell's
default pipe encoding. The client also accepts UTF-8 stdin and existing UTF-8
files via `--file`. The response includes current player-visible state, legal actions and
`observation_hash`. `observe` explicitly refreshes a complete baseline;
`take_control` also establishes a baseline with the current authority generation.
Other operations are `status`, `pause`, `release`, and `close`. Close releases
control and disconnects the worker without closing the game.

## One request per plan

Use the latest returned observation hash. Names/identities below are examples;
copy actual public card instances, targets and labels from the live observation.
Send this JSON through the same stdin/`--view play` call as above. The returned
`state.data.legal_actions` entries supply reusable `step` objects. Do not make a
separate tool call to write each plan or routinely open its response file.

```json
{
  "op": "plan",
  "plan": {
    "expected_observation_hash": "sha256:<latest observation hash>",
    "max_seconds": 30,
    "steps": [
      {"type": "play_card", "payload": {"card_instance_id": "card_energy"}},
      {"type": "play_card", "payload": {"card_instance_id": "card_attack", "target_id": "enemy_target"}},
      {"type": "end_turn"}
    ]
  }
}
```

Shopping uses the same request structure:

```json
{
  "op": "plan",
  "plan": {
    "expected_observation_hash": "sha256:<latest observation hash>",
    "steps": [
      {"type": "buy_item", "label": "Buy <discount relic>", "guards": {"max_price": 150}},
      {"type": "buy_item", "label": "Buy <card>", "guards": {"max_price": 40}},
      {"type": "shop_remove", "payload": {"card_instance_id": "card_to_remove", "max_price": 75}},
      {"type": "return_or_skip", "label": "Leave"}
    ]
  }
}
```

Each step requires a `type` and may specify an exact `label`, a `payload` subset,
`guards`, and `yield_after`. All supplied match fields must agree with **exactly
one** current legal action. There is no fuzzy name matching or "first match"
fallback. The worker resolves each step afresh, so action IDs/selection IDs and
prices may change, and a card that becomes playable after gaining energy can
be scheduled before it is legal. Labels for choices must be unambiguous.

The decision view removes volatile `choice_id`, `shop_item_id` and
`selection_template_id` fields from a step when it still matches uniquely.
If two choices have the same label, the view keeps the exact ID and marks the
entry `binding=current_decision_only`; use it only as the first step of a plan.
An entry marked `binding=ambiguous` cannot be submitted as-is. No action is
automatically selected to resolve ambiguity.

For an already approved reward sequence, unique labels allow relic, gold and
potion claims plus opening the card reward in one plan. Yield there to assess
the new cards; a second plan can skip/take the chosen card and proceed. A known
card selection, `select_cards` with `confirm=true`, and `proceed` can similarly
share one plan when that screen requires confirmation. Recompute legality after
each action; unplanned relic choices, duplicate rewards and random reveals can
require an earlier stop. These are protocol examples, not a fixed game policy.

Supported guards are `decision_kind` and `turn` (equality), `min_hp`, `min_gold`,
`min_energy`, and `max_price`. Missing guard data fails the guard. Put
`"yield_after": true` on a draw/reveal action when the new information is needed
to choose the next action. Otherwise the worker continues the explicit plan;
it never invents a response to an unplanned choice.

Plan limits: 1-32 explicit steps, at most 32 native actions total, at most 8
native actions within one workflow, at most 45 seconds between action boundaries, and 80
plan requests per worker by default (`start --max-plans N` changes the budget).
Invalid/stale plan requests count toward the budget. An in-flight H1 action is
allowed to finish its existing timeout/verification before a plan time limit
or interrupt takes effect. Timeouts never imply rollback or trigger a retry.

## Direct MCP plans and explicit workflows

`sts_take_control` returns the existing `control`/`identity` fields and one
`state` view (default `play`) of the observation it bound. The adapter retains
that exact published observation. Copy its observation hash and control generation;
`sts_plan` never substitutes an unseen hash. The direct MCP arguments are:

```json
{
  "expected_observation_hash": "sha256:<observed hash>",
  "control_generation": 1,
  "max_seconds": 30,
  "steps": [
    {"type": "shop_remove", "payload": {"card_instance_id": "<chosen card instance>", "max_price": 75}}
  ]
}
```

`sts_plan` uses the same `PlanExecutor` as the CLI. It returns
`sts-mcp-plan-result.v1`, `completed`, `stop_reason`, `stop_kind`, `stop_step`,
logical `steps_completed`, native `steps_attempted`/`native_actions_verified`,
individual native `receipts`, counters, and the latest `state` view. The CLI
continues to use `{"op":"plan","plan":{...}}`; its session maintains the
control generation and does not require that extra plan field.

The entire plan is structurally checked before its first native submission.
Unknown action/payload fields and invalid types return a zero-based field path,
for example `PLAN_SCHEMA: steps[2].payload.node_id: unknown field`. Native
`choose_map_node` uses `map_node_id`. A native step may still contain only a
`type`, an exact `label`, or a stable payload subset, provided it resolves to
exactly one legal action at that step. Dynamic legality is checked after every
action; a structural check cannot prove future actions will become legal.

| Explicit step | Required payload | Behavior and stop boundary |
| --- | --- | --- |
| `shop_remove` | `card_instance_id`, `max_price` | Open native removal, select only that card, confirm only when necessary; finish only when gold drops by the observed price and the deck loses exactly that instance. |
| `navigate` | `map_node_id`; optional `open_on_arrival` = `shop` or `chest` | Close only pure completed screens and enter exactly the supplied node. Default stop is `TARGET_ROOM_ENTERED`; optional authorized entry opening stops at `NEW_DECISION`. |
| `open_shop` | Empty or omitted payload | Open the current shop entrance and stop at new inventory. |
| `open_chest` | Empty or omitted payload | Open the current unopened chest and stop when rewards appear. |

For example, after already deciding to leave the present shop:

```json
{"type":"navigate","payload":{"map_node_id":"node_2_3","open_on_arrival":"shop"}}
```

Copy the actual reachable node ID from public state. An act boss requires its
exact current `boss_...` node ID. No workflow crosses an act boundary. Normal
native plans keep their original room and combat-turn boundaries.

`navigate` never claims or skips pending rewards, chooses among event costs,
selects cards, buys merchandise or changes potions. A pending potion reward
remains a decision even when full slots make its Claim action illegal. New
choices, wrong/unavailable targets or missing closeout evidence stop normally
with `stop_kind=boundary` and a `NEEDS_DECISION...` reason. Terminal states,
`TARGET_ROOM_ENTERED` and `NEW_DECISION` also stop the suffix. A price guard,
contradictory settlement or unverified action is reported as an error stop.
Workflow step guards apply before its first native action; its required price
and identity checks continue through settlement.

Event closeout is intentionally narrow: only a single enabled option whose
entire native label and text are exact pure Leave/离开 forms is accepted in
`EVENT` or `COMPLETE`; pure Continue additionally requires `COMPLETE`. Cost,
reward, combat or extra effect text is not accepted. Completed rest requires
`has_rested=true` and `room_phase=COMPLETE`. An already opened treasure room
requires explicit empty reward inventory; historical exports that omit it yield
for an explicit native Proceed instead. Visible empty combat rewards may proceed.

Only the long direct plan is dispatched in a worker thread. Native calls remain
serialized under the original authority lock. `sts_pause`, `sts_release` and
matching MCP `notifications/cancelled` interrupt between actions; an in-flight
H1 action finishes its existing verification. Another plan, ordinary submit or
control grant received during a plan fails with `PLAN_IN_PROGRESS`. There is no
blind retry after an unavailable, unverified or unknown native result. Every
native child has its own `sts_submit_actions` audit/H1 correlation and an ID of
`<plan request ID>:native:<index>`; the `sts_plan` summary is non-mutating.

## Play view and recovery

`--view play` is the preferred CLI presentation. It uses the same saved raw
baseline/delta reconstruction and hashes as `decision`; raw audits stay intact.
Current observations, hand values, every legal option and every target remain
present. Repeated descriptions use `description_ref` with a `descriptions`
lookup. Deck/relic and combat count collections use public-ID item patches:
`mode=full` replaces the collection; `mode=changes` shallow-merges each item in
`set`, removes items in `remove`, removes named item fields in `remove_fields`,
and applies `order` when supplied. Counter-only changes emit only that counter.
Missing unique IDs fall back to a full list. Map changes remain a full component.

Direct MCP play responses are self-contained compact baselines, so no ad hoc
conversation-side JavaScript cache is required. `sts_observe` with
`{"view":"play","full_context":true}` reads expanded complete public details.
CLI context recovery reads the **same saved request**, without another action:

```powershell
& .\.venv\Scripts\python.exe .\tools\mcp_live_client.py result $StsSession $StsRequestId --view play --full-context
```

`full_context` expands descriptions and lists and supplies the complete lookup.
A `PLAY_VIEW_UNAVAILABLE` rendering failure keeps the original action result;
read that same request with `--view raw`, never resubmit its plan. Existing
`decision` and default `raw` CLI consumers retain their prior formats. Compact
output does not establish reduced model requests, tokens or monetary cost.

## Pre-action lethal-risk guard

Every plan now checks each resolved action against the current public state
**before** submitting it. `LETHAL_RISK` stops a potentially lethal action;
`LETHAL_RISK_UNASSESSED` stops a covered hazardous action whose necessary data
or effect cannot be evaluated. The blocked action does not increment
`steps_attempted`, receives no native receipt, and is never automatically retried.
`blocked_action` identifies its zero-based step, type, payload, and risk details:
current/projected HP and block, damage sources, and any uncertainty. These are
conservative forecasts, not native combat results.

The guard covers end-turn enemy attack packets, Burn/Decay/Regret, passive block,
Constricted/Combust, next-turn Blasphemy/Brutality, visible self-damage cards/Pain,
known attack retaliation and Beat of Death, forced-turn cards, and numeric
English/Chinese event HP costs. Damage is resolved per packet through block,
Intangible, Buffer, Torii and Tungsten Rod in native order. Native adjusted enemy
damage is used without multiplying Wrath or Vulnerable again. Fairy in a Bottle
and Lizard Tail are deliberately **not** permission to take a lethal hit.

Unknown/hidden enemy intents, missing attack values, unmodeled retaliation hit
counts, hidden-card autoplay (Havoc/Omniscience/Distilled Chaos/Mayhem), Meditate's
unresolved forced-turn selection, and Time Warp's forced-turn threshold stop for
assessment. The guard does not predict hidden draws, future RNG, or assume an
enemy kill/heal. This can conservatively block a move that would actually survive.
It is not an exhaustive simulator of every card/relic/event interaction and is
not a guarantee that every possible lethal sequence is detected.

A guard rejection returns `ok=false` with the verified prefix and unchanged
current state/control. Unlike a native unknown outcome, it does not revoke the
session: choose a safer action or let Master handle an uncertain situation.
There is no plan flag to bypass the guard. It applies to operator `plan` calls;
it does not change the underlying H1 legal-action contract or Master's controls.

## Local waiting, interruption and failure

`request` blocks locally until the single final result is ready. Use a normal
blocking shell invocation with a sufficiently long initial yield (e.g. 30 s).
Do not submit Python commands to an interactive PTY and repeatedly ask the model
to send empty `write_stdin` polls. If the host tool itself yields a process ID,
drain it inside the same tool orchestration when possible; do not resubmit the
plan. There are no model/backend calls in the worker's waiting loop.

Every successful step uses its returned observation and legal actions for the
next step; there is no extra client `sts_observe` per card. H1's fresh-state,
authority, hash and post-action verification checks still run for every action.
Every mutation still has its existing MCP event and H1 request audit receipt.
The lower-level non-combat single-action rule remains intact.

Execution stops after end-turn, a room/run/combat boundary, requested yield,
ambiguous/unavailable action, failed guard, unverified result, or native failure.
The result reports the successful prefix, attempted/completed counts and stop
reason. No suffix is retried. Send a new plan only after assessing current state.

Native Game Over is a hard plan boundary: the executor checks for it before
submitting a step and immediately after each action result, including the last
step. A confirmed defeat returns `stop_reason=GAME_OVER`; victory or another
terminal/truncated transition returns `EPISODE_ENDED`. Terminal state takes
precedence over end-turn, requested yield and ordinary boundary reasons. No
remaining action (including `proceed` on the ending screen) is submitted.
Only verified actions count toward the completed prefix; an unverified ending
action keeps its failed receipt and `ok=false`. The final public state is
preserved. HP reaching zero alone is not a terminal signal, so native revivals
are not interrupted. `completed` still describes whether all requested actions
were verified; check `stop_reason` even when the ending action was the last step.

`pause`, `release` and `close` can be submitted while a plan is running. They
interrupt before its next native action; the in-flight action finishes first.
Normal concurrent requests are rejected with `REQUEST_IN_PROGRESS`.

If the caller times out or loses the worker, the error includes `request_id`.
Retrieve that same result without sending any new game action:

```powershell
& .\.venv\Scripts\python.exe .\tools\mcp_live_client.py result $StsSession $StsRequestId --view play --full-context
```

An absent reply is an unknown outcome, not permission to replay. Worker session
directories cannot be restarted or shared by two workers. Starting a new worker
creates a new directory and requires an explicit control grant.

## State and cost accounting

The existing `--view decision` remains available. It reconstructs the requested response's
hash-linked public state locally, including interrupt responses that completed
out of request-ID order. `state.mode=decision` contains `data.observation`,
authority and control generation, plus `data.legal_actions` with explicit plan
steps. All current observation fields remain available. Action presentation
fields identical to a visible combat card are omitted; different values,
prices and effects remain present. No hands or legal-action arrays are truncated.

Deck, relics and map are moved into `data.context`. `context.mode=full` replaces
that context with `set`; `mode=changes` replaces the named whole components in
`set`, deletes components in `remove`, and leaves other components unchanged.
`--full-context` includes every component even when unchanged, so reading the
same result recovers context without a native observation. Output is compact
UTF-8 JSON. The client does not write extra view files or change the raw audit.

If local reconstruction fails, `view_error=DECISION_VIEW_UNAVAILABLE` accompanies
the original action result and request ID. This is a rendering failure, not a
failed/rolled-back action: inspect the same result with `--view raw`, never
resubmit the plan. Native unknown outcomes still return unavailable state.

The default CLI `--view raw` remains compatible with existing consumers:
take-control/observe return a `state.mode=baseline` document with `data` and `id`.
Subsequent responses return a lossless nested delta: verify `base` matches the
previous view's `id`, delete JSON Pointer paths in `remove`, then replace/insert
paths in `set`. Arrays are replaced as a whole. Preserve unchanged values.
The response's `id` identifies the reconstructed view. If the baseline is lost,
request `observe`; never guess missing state. Unknown submissions invalidate the
client's cached state and return `requires_observe=true`.

Responses contain `operator_requests`, `plan_requests`, `plan_budget`,
`verified_actions`, and the counts of actual local MCP calls. These measure
execution, not provider token usage. Codex request/token counts still come from
its session usage records; the local worker cannot clear the caller's chat
history or observe its model billing. Use a dedicated gameplay context rather
than carrying a long development transcript into play.

Requests and final responses remain under `artifacts/operator-sessions/`.
Complete H1/MCP audits remain under their original run/session directories.

## Automated evidence and manual acceptance

The offline tests also exercise stdin submission through Python and Windows
PowerShell, UTF-8 output, dynamic-ID reward chains (six actions in two plans),
selection/confirmation/proceed (three actions in one plan), compact step
uniqueness, context recovery and corrupt/missing history without replay.

The offline tests exercise a three-action combat plan and a six-action shopping
plan with one operator request each, no per-step client observation, and fresh
state between actions. They cover guards, stale/ambiguous plans, boundaries,
unknown outcomes, selection confirmation, budgets, interrupts, blocking waits,
timeout reconciliation, lossless deltas and per-action MCP/H1 audit retention.

Master owns live acceptance: in a supported vanilla game (four characters, A0-A20 on bridge .4), grant control,
submit one known combat sequence and one available shopping sequence, check the
successful prefixes/game results, then release or close and continue manually.
Keep new draw/reward choices as explicit yield points when their information is
needed. Compare real model-request/token records for an Act only after that run;
offline plan tests do not prove the previously estimated 66-75 model requests.
