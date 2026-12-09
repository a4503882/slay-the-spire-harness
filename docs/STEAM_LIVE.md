# Steam launch + live MCP attachment

For a fresh clone, start with [the installation and MCP setup guide](GETTING_STARTED.md).
`<project>` below means your absolute clone directory; `<game>` means the Steam
game directory configured by `STS_GAME_ROOT`. `STS_WORKSHOP_ROOT` selects the
Workshop content directory. Build/install use `STS_HARNESS_JDK`, then `JAVA_HOME`.
Set these before building/installing and let a newly started Steam inherit them.

## Scope

The normal Steam launch of app 646570 enters the Harness through a one-time,
operator-set Steam launch option that wraps the vanilla command:

```text
"<real pythonw.exe>" "<project>\tools\steam_live_entry.py" %command%
```

**Finding (2026-09-25, first real Steam Play test):** the stock Windows Steam
launch for this app directly runs `javaw.exe -jar desktop-1.0.jar` (parent
`steam.exe`) and never enters `SlayTheSpire.exe`. The packr `config.json`
`mainClass`/`classPath` hook installed below is therefore never read by the
Steam Play button; it still covers double-clicking `SlayTheSpire.exe` and is
retained for that path. The launch-option wrapper is the Steam Play entry.

The wrapper starts the pinned ModTheSpire/BaseMod/CommunicationMod stack in the
real game directory through `sts_harness.steam_launch`, with normal Steam
integration and normal saves, waits for the live sidecar, and writes the
`current.json` discovery pointer used by the MCP operator adapter
([`MCP_ADAPTER.md`](MCP_ADAPTER.md)). It records but never executes the vanilla
`%command%`. It does not launch a second isolated game. Steam may remain
running. Formal benchmark launchers are unchanged.

The Harness never writes Steam configuration: the launch option above is set
manually by the operator in the Steam client, once. The dedicated desktop
window is superseded and is no longer opened automatically; the operator
interface is the MCP adapter. `--gui` on `sts_harness.steam_launch` re-enables
the legacy window for diagnostics only.

On Windows, the live bridge worker also uses the same installation's
`pythonw.exe`, so Java does not create a Python console window. The bridge still
uses its inherited stdin/stdout pipes for the ready handshake, observations,
and commands. A missing `pythonw.exe` fails before game startup rather than
falling back to a visible console. This source change applies on the next normal
game launch; no Java rebuild or mod reinstall is required.

The owned bootstrap JAR also supplies a startup agent for the pinned MTS 3.30.3
launcher. MTS has no hide-log option: `--skip-launcher` still calls
`ModSelectWindow.setVisible(true)`. The agent changes only that initial call to
`false` before Loader is initialized. Other Loader methods, including crash
recovery, remain byte-identical. Game stdout/stderr still go to the run's
`game.log`. Building the agent verifies the pinned MTS hash, Java 8 compatibility,
the single visibility call, and class loading without initializing any game/UI.
Installing an updated bootstrap JAR requires normal game exit and relaunch.

Model control is observation-first. Manual start/continue/select actions are
performed in the game UI; the MCP adapter's `sts_take_control` explicitly
enables model control for the currently observed native run. Model control
supports the four vanilla characters at A0-A20 with bridge .4 (see
`GAMEPLAY_SCOPE.md`). Pause and release retain the generation gate. Manual
changes invalidate pending model state. Returning to the menu or starting a
different run pauses automation and creates a new run identity. Detaching the
MCP client never closes the user's game. Game exit ends the live session.

This is human-supervised live play using normal progress. It is not a benchmark
and does not claim normal save files stay unchanged while the user/model plays.
The live RPC rejects env.reset, env.close and quit; there is no raw-command API.
The model still sees only player_visible observations and legal actions.

## Install boundary

Before changes, verify app manifest, original game EXE/JAR and pinned local mods,
and require that no Slay the Spire game is running. Keep an exact original
`config.json` backup and a manifest of installed files/hashes. Install only the
owned bootstrap JAR, required pinned mod files and launcher config change. Do not
replace the game EXE/JAR, change Steam localconfig/launch options, remove existing
mods, change normal saves or modify an active process. A changed install target
must fail closed until reviewed, not be silently overwritten.

The new Java bootstrap is compiled with the existing JDK for Java 8. Its native
launch path is non-interactive and uses argument arrays, never string-built shell
commands. Source/build/deployment checks are automated; Steam launch, real game
attachment and UI acceptance are Master's manual phase.

## Installed state (2026-09-06)

Installation completed with readback checks:

- Target: `<game>` (the configured Steam game directory), app 646570,
  build 10180494; original EXE/JAR hashes verified before installation.
- `config.json` selects `sts.harness.SteamBootstrap`, adds the owned JAR to
  classPath and adds project/Python properties; other fields/VM args preserved.
  Config SHA-256:
  `CBC6C21C63BE4E0A6F4B872122458FC92C2EB164B679917BC9F11F7E790A8F10`.
  The Python property points to the verified real interpreter, not its Windows
  App Execution Alias.
- Exact backup: `sts_harness/original-config.json` in the game directory.
- Installed files: `sts_harness/steam-bootstrap.jar`,
  `sts_harness/ModTheSpire.jar`, `mods/BaseMod.jar`, `mods/CommunicationMod.jar`.
- Manifest: `sts_harness/install.json` in the game directory.
- Report: `artifacts/steam-live/install-report.json` in this project.
- No Steam localconfig or launch-option edit was made. No original game EXE/JAR,
  save or existing Workshop mod was replaced. The entry explicitly selects
  BaseMod and CommunicationMod; other subscribed content mods are not enabled
  by this Harness launch.

Automated evidence: 216 Python tests, 7 frontend tests, compileall/PowerShell/JS
syntax checks passed. The bootstrap compiles to Java class version 52 and
returns `STS_STEAM_BOOTSTRAP_OK` under the game's bundled Java 8 in its
non-interactive self-test. Live tests cover passive manual-state updates,
fresh run identities, verified actions, forbidden reset/quit, normal-profile
environment preservation and PID-reuse rejection.

The report deliberately records `steam_launch_tested=false`; the installer
claimed no acceptance on Master's behalf. The first real Steam Play test on
2026-09-25 showed the stock Windows launch enters `javaw -jar desktop-1.0.jar`
directly and never reads the packr `config.json` hook, which is why the
launch-option wrapper above is now the Steam Play entry. The config.json hook
remains installed and valid for starting the game through `SlayTheSpire.exe`
directly.

## Use and manual acceptance

One-time setup (operator, in the Steam client): right-click Slay the Spire →
Properties → Launch Options, and enter exactly:

```text
"<project>\.venv\Scripts\pythonw.exe" "<project>\tools\steam_live_entry.py" %command%
```

Replace `<project>` with the actual clone directory. Section 5 of
[GETTING_STARTED.md](GETTING_STARTED.md#5-设置-steam-的正常启动入口) generates the
whole line from your current project path, including quotes. The base Python
must be a python.org installation with `pythonw.exe`; the project `.venv` is
created from that installation. Use the same environment for build/install,
the Steam wrapper, and the MCP client.

The interpreter must be the python.org install, not the Microsoft Store build:
the Store build's real executable under `Program Files\WindowsApps` is
ACL-blocked for child process creation (ERROR_ACCESS_DENIED, observed as Steam
error 0x5). `sts_harness.episode_launcher._launchable_python_executable()`
encodes the same rule for every Harness-spawned interpreter.

The `%command%` token is required; without it Steam would append instead of
wrapping and the vanilla game would still start. To restore plain Steam play,
clear the launch option; no other uninstall step is needed.

1. Keep Steam open and press Play. The wrapper verifies hashes, starts the
   modded game and sidecar, and writes `artifacts/steam-live/current.json`. A
   failure exits nonzero immediately and is recorded in `last-launch.json`.
2. Attach an MCP client (Cherry Studio or equivalent) configured per
   `MCP_ADAPTER.md` Section 2. `sts_status` reports `attached=true`;
   `sts_observe` returns the current menu/run state.
3. At the menu, start or continue a native-unlocked vanilla character at A0-A20.
   Observe state updates with model control paused (`observing`).
4. On an explicit operator request, call `sts_take_control`, then drive
   decisions with `sts_observe`/`sts_submit_actions`; verified action results
   appear without a second game process.
5. `sts_pause` or `sts_release` returns the game to manual control at any time.
   Closing the MCP client exits the adapter; the game stays running.
6. Return to the menu/start another game: authority is revoked automatically
   and old control generations cannot apply to the new run. On game exit, the
   wrapper exits and Steam play state ends normally.

This mode lets the game own its normal saves; it does not promise unchanged
saves while playing. Expanded control requires bridge `1.2.1-sts-harness.4`.
Older bridges retain Ironclad/A0 only; modded characters and unsupported screens
stay under manual control.

## Diagnostics and restoration

Startup summary: `artifacts/steam-live/last-launch.json`. Game/sidecar/model
logs: `artifacts/steam-live/runs/<launch>/`. `current.json` is a discovery pointer;
attachment validates actual game PID, creation time, executable and the sidecar
contract. An old pointer never starts a game. These logs are not benchmark scores.

To inspect/reapply registration with Slay the Spire closed:

```powershell
& .\.venv\Scripts\python.exe -m sts_harness.steam_install --project-root .
& .\.venv\Scripts\python.exe -m sts_harness.steam_install --project-root . --apply
```

The installer stops on changed game/build hashes, an unexpected launcher or
conflicting files. Steam updates/repair may restore the original launcher;
inspect the change before reinstalling. To restore ordinary launch, close the
game and copy the exact `original-config.json` backup back to `config.json` only
after checking current config still matches `install.json.config_sha256`.
No helper-file deletion is required to disable the hook; retain all run records.

References: [ModTheSpire loading](https://github.com/kiooeht/ModTheSpire),
[Packr configuration](https://github.com/libgdx/packr). Installed local hashes and
the Java 8 self-test identify the supported target versions.
