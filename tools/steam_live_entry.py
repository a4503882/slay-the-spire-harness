"""Steam Play entry point for the Slay the Spire Harness live integration.

Installed as a one-time operator-set Steam launch option for app 646570:

    "<pythonw.exe>" "<project>\\tools\\steam_live_entry.py" %command%

Steam expands %command% to the vanilla launch line (javaw -jar desktop-1.0.jar,
which never reads the packr config.json bootstrap hook). This wrapper replaces
that vanilla command with the pinned Harness live launch: hash verification,
ModTheSpire + BaseMod + CommunicationMod, live sidecar, and the discovery
pointer for the MCP operator adapter. It stays alive for the game's lifetime so
Steam's play state and cloud sync behave normally, and it exits with the game's
status when the game closes. The vanilla command is recorded, never executed.

See docs/STEAM_LIVE.md. The Harness never writes Steam configuration itself;
the launch option above is set manually by the operator in the Steam client.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sts_harness.canonical import atomic_write_json
from sts_harness.steam_launch import launch


def main(argv: list[str], *, project: Path | None = None) -> int:
    project = (project or Path(__file__).resolve().parents[1]).resolve()
    original_command = list(argv)
    try:
        result = launch(project, start_gui=False, original_command=original_command)
    except Exception as exc:
        target = project / "artifacts/steam-live/last-launch.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, {
            "schema_version": "sts-steam-launch.v1",
            "status": "failed",
            "mode": "steam_live",
            "entry": "steam_play_launch_option",
            "original_command": original_command,
            "error": f"{type(exc).__name__}: {exc}",
        })
        return 2
    return 0 if result.get("status") != "failed" else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
