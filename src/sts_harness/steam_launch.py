from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import psutil

from .canonical import atomic_write_json, sha256_document, strict_json_loads
from .episode_launcher import (GAME_ROOT, WORKSHOP_ROOT, GAME_JAR_SHA256, GAME_EXE_SHA256, MTS_SHA256, BASEMOD_SHA256,
                               _verify_file, _restrict_descriptor, _harness_hashes, _launchable_python_executable)


def steam_environment(project: Path, root: Path, identity: str, fingerprint: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("STS_HARNESS_", "STS_LIVE_"))}
    # In particular STS_HARNESS_EPISODE_ID MUST stay absent: its Java patch
    # disables Steam only for formal isolated episodes.
    python = _launchable_python_executable()
    if sys.platform == "win32":
        # Java's ProcessBuilder supplies the bridge's stdin/stdout pipes;
        # pythonw keeps those pipes without creating a console window.
        python = python.with_name("pythonw.exe")
        if not python.is_file():
            raise RuntimeError("pythonw.exe is required for the background live bridge")
    env.update({"STS_HARNESS_AUTOSTART": "1", "STS_HARNESS_PYTHON": str(python),
                "STS_HARNESS_WORKER": str(project / "tools/live_bridge_worker.py"),
                "STS_HARNESS_RUN_DIR": str(root), "STS_LIVE_ID": identity,
                "STS_HARNESS_ENVIRONMENT_FINGERPRINT_ID": fingerprint,
                "PYTHONPATH": str(project / "src")})
    return env


def desktop_already_running(project: Path) -> bool:
    for process in psutil.process_iter(["name", "cmdline", "cwd"]):
        try:
            info = process.info
            args = info.get("cmdline") or []
            if (str(info.get("name", "")).lower() in {"python.exe", "pythonw.exe"}
                    and any(a in {"sts_harness.desktop_app", "sts_harness.gui"} for a in args)
                    and info.get("cwd") and Path(info["cwd"]).resolve() == project):
                return True
        except (psutil.Error, OSError):
            continue
    return False


def steam_game_command(java: Path, installed: Path) -> list[str]:
    mods = ["basemod", "CommunicationMod"]
    if (installed.parent / "mods/TimeMachine.jar").is_file():
        mods.append("timemachine")
    return [str(java), "-Xmx1G", f"-javaagent:{installed / 'steam-bootstrap.jar'}",
            "-jar", str(installed / "ModTheSpire.jar"), "--skip-launcher", "--skip-intro",
            "--mods", ",".join(mods)]


def launch(project: Path, *, start_gui: bool = False, original_command: list[str] | None = None) -> dict:
    project = project.resolve()
    installed = GAME_ROOT / "sts_harness"
    manifest = strict_json_loads((installed / "install.json").read_text(encoding="utf-8"))
    _verify_file(GAME_ROOT / "desktop-1.0.jar", GAME_JAR_SHA256)
    _verify_file(GAME_ROOT / "SlayTheSpire.exe", GAME_EXE_SHA256)
    _verify_file(installed / "ModTheSpire.jar", MTS_SHA256)
    _verify_file(installed / "steam-bootstrap.jar", manifest["files"]["sts_harness/steam-bootstrap.jar"])
    _verify_file(GAME_ROOT / "mods/BaseMod.jar", BASEMOD_SHA256)
    _verify_file(WORKSHOP_ROOT / "1605833019/BaseMod.jar", BASEMOD_SHA256)
    _verify_file(GAME_ROOT / "mods/CommunicationMod.jar", manifest["bridge_sha256"])
    for process in psutil.process_iter(["name", "exe"]):
        if (str(process.info.get("name", "")).lower() in {"java.exe", "javaw.exe"}
                and process.info.get("exe") and Path(process.info["exe"]).resolve().is_relative_to(GAME_ROOT / "jre")):
            raise RuntimeError("another Slay the Spire Java process is already running")
    identity = uuid.uuid4().hex
    root = project / "artifacts/steam-live/runs" / (datetime.now().strftime("%Y%m%d-%H%M%S-") + identity[:8])
    root.mkdir(parents=True)
    environment = {"schema_version": "sts-steam-live-environment.v1", "mode": "steam_live", "non_benchmark": True,
                   "game_sha256": GAME_JAR_SHA256, "bridge_sha256": manifest["bridge_sha256"],
                   "normal_saves": True, "harness_files": _harness_hashes(project)}
    fingerprint = sha256_document(environment)
    atomic_write_json(root / "environment.json", {**environment, "environment_fingerprint_id": fingerprint})
    java = GAME_ROOT / "jre/bin/java.exe"
    env = steam_environment(project, root, identity, fingerprint)
    descriptor = root / "sidecar.json"
    with (root / "game.log").open("wb") as output:
        game = subprocess.Popen(steam_game_command(java, installed),
                                cwd=GAME_ROOT, env=env, stdout=output, stderr=output, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = {"schema_version": "sts-steam-launch.v1", "run_root": str(root), "game_pid": game.pid,
                  "gui_started": False, "gui_reused": False, "mode": "steam_live",
                  "original_command": list(original_command or [])}
        try:
            deadline = time.monotonic() + 120
            while not descriptor.is_file():
                if game.poll() is not None:
                    raise RuntimeError(f"modded game exited during startup: {game.returncode}")
                if time.monotonic() >= deadline:
                    raise RuntimeError("live sidecar startup timed out; game has been left for manual control")
                time.sleep(.2)
            _restrict_descriptor(descriptor)
            link = {"schema_version": "sts-steam-live-link.v1", "descriptor": str(descriptor),
                    "game_pid": game.pid, "game_created": psutil.Process(game.pid).create_time(),
                    "game_executable": str(java)}
            atomic_write_json(root / "link.json", link)
            atomic_write_json(project / "artifacts/steam-live/current.json", link)
            if start_gui:
                result["gui_reused"] = desktop_already_running(project)
                if not result["gui_reused"]:
                    pythonw = _launchable_python_executable().with_name("pythonw.exe")
                    gui_env = os.environ.copy()
                    gui_env["PYTHONPATH"] = str(project / "src")
                    with (root / "gui.log").open("wb") as gui_log:
                        gui = subprocess.Popen([str(pythonw), "-m", "sts_harness.desktop_app", "--live-link", str(root / "link.json")],
                                               cwd=project, env=gui_env, stdout=gui_log, stderr=gui_log, stdin=subprocess.DEVNULL)
                    result["gui_pid"] = gui.pid
                    result["gui_started"] = True
            result["status"] = "running"
            atomic_write_json(project / "artifacts/steam-live/last-launch.json", result)
        except Exception as exc:
            result["status"] = "failed"
            result["error"] = str(exc)
            atomic_write_json(project / "artifacts/steam-live/last-launch.json", result)
        # Steam's parent launcher remains alive for the actual game lifetime.
        # GUI failure or close never terminates the user's game.
        result["game_exit_code"] = game.wait()
        if result["status"] == "running": result["status"] = "game_exited"
        atomic_write_json(root / "launch-summary.json", result)
        atomic_write_json(project / "artifacts/steam-live/last-launch.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--gui", action="store_true",
                        help="also open the superseded desktop window (MCP is the operator interface)")
    args = parser.parse_args()
    try:
        result = launch(args.project_root, start_gui=args.gui)
        return 0 if result.get("status") != "failed" else 2
    except Exception as exc:
        atomic_write_json(args.project_root / "artifacts/steam-live/last-launch.json",
                          {"status": "failed", "error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
