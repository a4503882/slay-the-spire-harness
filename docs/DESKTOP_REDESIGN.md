# Spire Command — desktop redesign

> **Superseded (SPEC 0.4.0):** this dedicated desktop presentation is no longer
> the required operator interface. It is replaced by the MCP operator adapter in
> [`MCP_ADAPTER.md`](MCP_ADAPTER.md) (SPEC Section 31). This document is
> retained for historical acceptance evidence only.

Replace Tk with an HTML/CSS/ES-module interface hosted inside an owned
pywebview/WebView2 window. Reuse the installed pywebview 6.2.1 runtime. No CDN,
frontend framework, downloaded game asset or build dependency is required.

Visual direction: warm charcoal, restrained antique gold, soft ivory type,
muted jade action buttons. Conversation is central, live game state lives in
a secondary rail, and the new-run seed/budget settings use a modal dialog.
The empty state has original vector spire artwork. Hand, deck, relics, enemy
intent, token usage and action receipts have dedicated visual components.

The original Python run driver and InteractiveControl gate remain authoritative.
The web client cannot send raw game commands or arbitrary filesystem paths.
HTTP binds only to an ephemeral loopback port and authenticates every API call
with an ephemeral capability. Mutations validate instance/run identity and
request identity; passive polling never creates sessions or advances a game.
Static serving is an exact allowlist, not a file browser. Model/user text is
rendered as text nodes, never HTML or executable Markdown. No remote assets,
arbitrary navigation or shell/open-path API is exposed.

The model remains OpenCode Go / DeepSeek V4 Flash. New games start paused and
are labeled human_supervised. Sending a message pauses before queuing discussion.
An in-flight model response can finish but its invalidated plan cannot execute.
Closing the app requests owned-run cleanup and waits for the worker to finish.
The app reports this wait visibly; it never kills unrelated processes.

Automated validation covers server authentication, origin/host rejection,
stale-run and duplicate requests, status rendering, text handling, static asset
delivery, shutdown behavior and existing pause/native regression tests.
GUI visual and hands-on acceptance remain Master's manual phase. Do not launch
or automate the window during acceptance without explicit authorization.

## Delivery (2026-09-06)

Implemented:

- New dark conversation workspace, original vector spire illustration, model
  explanations, verified action receipts and operator-message bubbles.
- Live character HP/resources, enemy intent cards, hand cards, full deck and
  relic tabs, and accurate per-category usage with unknown values shown as dashes.
- New-run dialog for seed/call/action/time limits, persistent composer,
  suggestion chips that only fill text, pause/continue and end-run controls.
- Run-record dialog with actual action/result entries and copyable local record
  path. No invented conversation, chart trend or game statistics are displayed.
- Passive polling with monotonic cursors, duplicate-reply suppression and
  preserved reading position. Model/user text is displayed literally.
- Same installed desktop entry command; duplicate launches report the existing
  process instead of starting another controller. `sts_harness.gui` remains a
  compatibility entry point; the Tk widget implementation has been replaced.

Automated checks:

- Full `tools/run_tests.ps1 -SkipBridge`: 205 Python tests, compileall,
  PowerShell AST checks and JavaScript syntax checks passed.
- Frontend unit suite: 7 passed, including an additional overlapping-poll
  regression checked after the full gate.
- Tests exercised the real loopback HTTP server with a fake game worker,
  including static-asset HTTP 200 responses, capability/Host/Origin checks,
  stale-run rejection, idempotent start/chat and shutdown control.
- Installed pywebview version inspected: 6.2.1. No dependency was installed.
- No Java/native authority changes; existing bridge build reused. No GUI or
  real game/provider was launched for this redesign's acceptance.

## Launch and manual review

```powershell
Set-Location -LiteralPath 'C:\Users\a4503\Documents\Auto\slay-the-spire-harness'
.\tools\start_gui.ps1
```

If the previous GUI is still running, close it normally before launching this
version. The launcher preserves its normal owned-run cleanup path and never
force-closes the old window. Startup errors are retained under
`artifacts/desktop/<timestamp>.stderr.log`. The launcher deliberately uses a
visible window style; hidden startup can prevent WebView2 from displaying.

Master's review:

1. Inspect the empty state at normal size and at the 1040×720 minimum. The chat
   composer, pause/continue control and new-run entry should remain accessible.
2. Open new-run settings, inspect seed/budgets and start a game after exiting
   interactive Steam. It should remain paused at the first game decision.
3. Send discussion; confirm a response and no native action. Continue and confirm
   model explanations and separately verified action receipts appear.
4. Pause during generation, then resume; confirm the old plan is discarded.
   Read older messages during new output; scrolling should not jump to the bottom.
5. Switch battle/deck/relic tabs and inspect actual state and usage. Open records
   and copy the path. Treat missing provider categories as unavailable, not zero.
6. End the run or close the app; in-flight work may need to finish before owned
   resources are cleaned up. The app should display this wait and exit afterward.

The existing H2-C native/independent-verification requirements still apply to
full-run acceptance. This redesign does not itself establish GUI visual acceptance.

## Runtime and source

- Window wrapper: `src/sts_harness/desktop_app.py`.
- State/control presentation: `desktop_state.py`, `desktop_server.py`.
- Existing run runner extracted without behavior changes into `gui_runtime.py`.
- Browser-ready local assets: `src/sts_harness/desktop_web/`.
- `pyproject.toml` declares the optional `desktop` runtime and packages the assets.
- Node is used only for syntax/unit checks; the installed application has no Node
  server, bundler, npm install step or external frontend dependency.
- pywebview API reference: https://pywebview.flowrl.com/api/ . The installed
  function signatures were inspected before using the wrapper and close hook.
