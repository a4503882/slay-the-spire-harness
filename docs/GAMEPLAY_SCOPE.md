# Four characters and Ascension 0-20

Version 0.5.0 implements the four vanilla characters (`IRONCLAD`, `THE_SILENT`,
`DEFECT`, `WATCHER`) at every native ascension level from 0 through 20. It
requires CommunicationMod bridge `1.2.1-sts-harness.4` for the expanded scope.
The normal Steam profile keeps its native unlock state. No unlock/save editing
is performed. Historical Ironclad/A0 benchmark evidence stays unchanged.

## Implemented paths

- MCP takeover and the desktop live-control gate share the same scope check.
- H1 reset sends and verifies the requested character and difficulty. Invalid
  values fail before any native command; contradictory readback freezes the run.
- H2 CLI/model launches record and forward the character/difficulty. The desktop
  new-run dialog offers character and ascension fields. Defaults remain Ironclad/A0.
- Replays derive their character/difficulty from the exact source run configuration.
- Silent: generic poison/power state, discard counts, hand-selection/confirmation,
  and delayed end-turn retention (Well-Laid Plans).
- Defect: orb order, empty slots, maximum slots, passive/evoke values, Focus and
  other visible powers. Orb effects remain native card actions.
- Watcher: stance ID/name/description, Mantra/powers, retain flags, Scry selections
  and Choose One combat card-reward modals. Only the cards actually shown by the
  selection screen are revealed; the rest of the draw pile stays an unordered multiset.
- Per-card native play counts verify cards that return to hand during resolution.
  A generic state change or another card's counter cannot prove that card was played.
- Continuous plans handle combat card-reward modals under the same control/session,
  room, combat and turn guards. They never replay a failed suffix.

## Install and use

Build and run automated checks from the repository root:

```powershell
.\tools\run_tests.ps1
```

After the running Slay the Spire game has been closed by Master, install the
new bridge using the existing guarded installer, then launch the game from Steam:

```powershell
& .\.venv\Scripts\python.exe -m sts_harness.steam_install --project-root . --apply
python tools/mcp_live_client.py start --max-plans 80
```

Start/continue an unlocked vanilla character and difficulty in the native game,
then explicitly grant MCP control. An already-running Java process still has its
previous bridge loaded and must not be treated as the new version. Detach/release
leaves the game running. Unknown native outcomes still revoke control.

For an isolated model-run configuration (this starts the configured model backend):

```powershell
.\tools\run_h2_opencode.ps1 -Mode run -Character WATCHER -Ascension 20 -Seed SCOPE2026
```

The isolated launcher still requires Steam/game processes to be closed and uses
its separate profile. Old scripted acceptance modes remain Ironclad/A0.

## Validation and manual acceptance

Automated tests cover all 84 character/difficulty pairs at the takeover gate,
representative exact H1 resets, invalid values, bridge compatibility, readback
mismatch, visible state/fairness, combat modals, returned cards and retention.
Real loopback MCP/H1 tests with a simulated native game cover all four characters
at A0/A20 with independent audit verification. These are not live-game evidence.

Master performs the live checks; the status of this matrix is **pending**:

| Character | Native checks |
| --- | --- |
| Ironclad | Existing A0 regression; higher-ascension attach/readback; A20 consecutive Act 3 bosses |
| Silent | Discard and confirmation; poison; Well-Laid Plans end-turn retention; A0/A20 |
| Defect | Channel/evoke Lightning, Frost, Dark and Plasma; slot changes; Focus; A0/A20 |
| Watcher | Calm/Wrath/Divinity; zero/multiple Scry discards; Choose One; retain; A0/A20 |

For each tested run, check the visible character/difficulty, verified action
results, and release back to manual play. Keep the run/session IDs for independent
verification. Do not relabel older acceptance reports as expanded-scope evidence.
