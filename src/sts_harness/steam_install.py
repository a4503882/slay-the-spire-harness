from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

from .canonical import atomic_write_json, strict_json_loads
from .episode_launcher import (GAME_ROOT, WORKSHOP_ROOT, GAME_JAR_SHA256, GAME_EXE_SHA256,
                               BASEMOD_SHA256, MTS_SHA256, _verify_file, _related_processes, _launchable_python_executable)

BOOTSTRAP_CLASS = "sts.harness.SteamBootstrap"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def configured_game(original: dict, project: Path, pythonw: Path) -> dict:
    if original.get("mainClass") != "com.megacrit.cardcrawl.desktop.DesktopLauncher":
        raise ValueError("unexpected original game mainClass")
    if not isinstance(original.get("classPath"), list) or "desktop-1.0.jar" not in original["classPath"]:
        raise ValueError("unexpected game classPath")
    if not isinstance(original.get("vmArgs"), list):
        raise ValueError("unexpected game vmArgs")
    if any(str(arg).startswith("-Dsts.harness.") for arg in original["vmArgs"]):
        raise ValueError("original launcher already contains unowned harness arguments")
    return {**original, "mainClass": BOOTSTRAP_CLASS,
            "classPath": [*original["classPath"], "sts_harness/steam-bootstrap.jar"],
            "vmArgs": [*original["vmArgs"], f"-Dsts.harness.project={project}", f"-Dsts.harness.pythonw={pythonw}"]}


def build_bootstrap(project: Path) -> Path:
    jdk = Path(os.environ.get("STS_HARNESS_JDK") or os.environ.get("JAVA_HOME")
               or r"C:\Users\a4503\.jdks\jbr-21.0.11")
    target = project / "artifacts/steam-bootstrap-build"
    classes = target / "classes"
    classes.mkdir(parents=True, exist_ok=True)
    source_root = project / "tools/steam_bootstrap"
    sources = [source_root / "SteamBootstrap.java", source_root / "MtsWindowAgent.java"]
    mts = WORKSHOP_ROOT / "1605060445/ModTheSpire.jar"
    _verify_file(mts, MTS_SHA256)
    subprocess.run([str(jdk / "bin/javac.exe"), "--release", "8", "-encoding", "UTF-8",
                    "-cp", str(mts), "-d", str(classes), *map(str, sources)], check=True, capture_output=True)
    artifact = target / "steam-bootstrap.jar"
    with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_DEFLATED) as jar:
        manifest = zipfile.ZipInfo("META-INF/MANIFEST.MF", date_time=(1980, 1, 1, 0, 0, 0))
        jar.writestr(manifest, "Manifest-Version: 1.0\r\nPremain-Class: sts.harness.MtsWindowAgent\r\n\r\n")
        for class_path in sorted(classes.glob("sts/harness/*.class")):
            data = class_path.read_bytes()
            if int.from_bytes(data[6:8], "big") != 52:
                raise ValueError("bootstrap is not Java 8 compatible")
            item = zipfile.ZipInfo(class_path.relative_to(classes).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            jar.writestr(item, data)
    result = subprocess.run([str(GAME_ROOT / "jre/bin/java.exe"), "-cp", str(artifact), BOOTSTRAP_CLASS, "--self-test"],
                            capture_output=True, text=True, check=True)
    if result.stdout.strip() != "STS_STEAM_BOOTSTRAP_OK":
        raise ValueError("bootstrap self-test failed")
    agent = subprocess.run([str(GAME_ROOT / "jre/bin/java.exe"), f"-javaagent:{artifact}",
                            "-cp", str(artifact) + os.pathsep + str(mts),
                            "sts.harness.MtsWindowAgent", "--self-test"],
                           capture_output=True, text=True, check=True, timeout=30)
    if agent.stdout.strip() != "STS_MTS_WINDOW_AGENT_OK":
        raise ValueError("MTS window agent self-test failed")
    return artifact


def install(project: Path, *, apply: bool = False) -> dict:
    project = project.resolve()
    steam_manifest = (GAME_ROOT.parent.parent / "appmanifest_646570.acf").read_text(encoding="utf-8-sig")
    if not re.search(r'"appid"\s+"646570"', steam_manifest) or not re.search(r'"buildid"\s+"10180494"', steam_manifest):
        raise ValueError("unexpected Steam app/build manifest")
    _verify_file(GAME_ROOT / "desktop-1.0.jar", GAME_JAR_SHA256)
    _verify_file(GAME_ROOT / "SlayTheSpire.exe", GAME_EXE_SHA256)
    if _related_processes():
        raise ValueError("close Slay the Spire before changing its launcher configuration")
    original_config_path = GAME_ROOT / "config.json"
    current_bytes = original_config_path.read_bytes()
    current = strict_json_loads(current_bytes.decode("utf-8-sig"))
    owned = GAME_ROOT / "sts_harness"
    manifest_path = owned / "install.json"
    previous = strict_json_loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else None
    backup = owned / "original-config.json"
    if current.get("mainClass") == BOOTSTRAP_CLASS:
        if not previous or digest(current_bytes) != previous["config_sha256"] or not backup.is_file():
            raise ValueError("installed launcher differs from its recorded configuration")
        original_bytes = backup.read_bytes()
        if digest(original_bytes) != previous["original_config_sha256"]:
            raise ValueError("original launcher backup hash mismatch")
    else:
        if previous:
            raise ValueError("game launcher was restored or changed; inspect the install record before replacing it")
        original_bytes = current_bytes
    original = strict_json_loads(original_bytes.decode("utf-8-sig"))
    if backup.exists() and digest(backup.read_bytes()) != digest(original_bytes):
        raise ValueError("existing original-config backup conflicts with this installation")
    pythonw = _launchable_python_executable().with_name("pythonw.exe")
    if not pythonw.is_file(): raise ValueError("pythonw is unavailable")
    updated = configured_game(original, project, pythonw)
    config_bytes = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    bootstrap = build_bootstrap(project)
    bridge = project / "vendor/CommunicationMod/target/CommunicationMod.jar"
    build_report = strict_json_loads((project / "artifacts/build/bridge-build.json").read_text(encoding="utf-8-sig"))
    _verify_file(bridge, build_report["artifact_sha256"])
    sources = {"sts_harness/steam-bootstrap.jar": bootstrap,
               "sts_harness/ModTheSpire.jar": WORKSHOP_ROOT / "1605060445/ModTheSpire.jar",
               "mods/BaseMod.jar": WORKSHOP_ROOT / "1605833019/BaseMod.jar",
               "mods/CommunicationMod.jar": bridge}
    _verify_file(sources["sts_harness/ModTheSpire.jar"], MTS_SHA256)
    _verify_file(sources["mods/BaseMod.jar"], BASEMOD_SHA256)
    hashes = {relative: digest(source.read_bytes()) for relative, source in sources.items()}
    for relative, expected in hashes.items():
        destination = GAME_ROOT / relative
        if destination.exists():
            actual = digest(destination.read_bytes())
            recorded = (previous or {}).get("files", {}).get(relative)
            if actual not in {expected, recorded}:
                raise ValueError(f"existing file conflicts with installation: {relative}")
    manifest = {"schema_version": "sts-steam-install.v1", "app_id": 646570, "project": str(project),
                "original_config_sha256": digest(original_bytes), "config_sha256": digest(config_bytes),
                "bridge_sha256": hashes["mods/CommunicationMod.jar"], "files": hashes}
    if apply:
        owned.mkdir(exist_ok=True)
        if not backup.exists(): backup.write_bytes(original_bytes)
        for relative, source in sources.items():
            destination = GAME_ROOT / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            if not destination.is_file() or digest(destination.read_bytes()) != hashes[relative]:
                shutil.copy2(source, destination)
        atomic_write_json(manifest_path, manifest)
        temporary = GAME_ROOT / "config.sts-install.tmp"
        temporary.write_bytes(config_bytes)
        temporary.replace(original_config_path)
        if digest(original_config_path.read_bytes()) != manifest["config_sha256"]:
            raise ValueError("launcher config readback mismatch")
        for relative, expected in hashes.items(): _verify_file(GAME_ROOT / relative, expected)
    return {"status": "installed" if apply else "checked", "game_root": str(GAME_ROOT),
            "app_id": 646570, "files": hashes, "config_sha256": manifest["config_sha256"],
            "original_backup": str(backup), "bootstrap_java8_self_test": True,
            "steam_launch_tested": False, "steam_client_configuration_changed": False}


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Steam game auto-GUI launch integration")
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        result = install(args.project_root, apply=args.apply)
    except Exception as exc:
        result = {"status": "failed", "error": str(exc)}
    atomic_write_json(args.project_root / "artifacts/steam-live/install-report.json", result)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] != "failed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
