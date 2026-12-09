from __future__ import annotations

import sys
from pathlib import Path

import pytest

from sts_harness import episode_launcher
from sts_harness.episode_launcher import (
    LauncherFailure,
    _active_steam_clients,
    _owned_worker_identity_matches,
    _real_python_executable,
    _sha256,
)


def test_launcher_hashes_real_python_not_windowsapps_alias() -> None:
    executable = _real_python_executable()
    assert executable.is_file()
    assert len(_sha256(executable)) == 64


def test_launchable_python_avoids_store_package_acl() -> None:
    executable = episode_launcher._launchable_python_executable()
    assert executable.is_file()
    assert "WindowsApps" not in str(executable.resolve())


def test_launchable_python_prefers_running_interpreter_when_not_store(monkeypatch, tmp_path) -> None:
    fake = tmp_path / "python.exe"
    fake.write_bytes(b"x")
    monkeypatch.setattr(sys, "executable", str(fake))
    assert episode_launcher._launchable_python_executable().resolve() == fake.resolve()


def test_relocated_installation_paths_are_shared_by_launch_and_install(tmp_path) -> None:
    import json
    import os
    import subprocess

    game = tmp_path / "Steam library" / "steamapps" / "common" / "SlayTheSpire"
    workshop = tmp_path / "Other library" / "steamapps" / "workshop" / "content" / "646570"
    environment = {**os.environ, "STS_GAME_ROOT": str(game), "STS_WORKSHOP_ROOT": str(workshop)}
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    script = (
        "import json\n"
        "from sts_harness import episode_launcher, steam_install, steam_launch\n"
        "paths = [episode_launcher.GAME_ROOT, episode_launcher.WORKSHOP_ROOT,\n"
        "         episode_launcher.STEAM_MANIFEST, steam_install.GAME_ROOT,\n"
        "         steam_install.WORKSHOP_ROOT, steam_launch.GAME_ROOT, steam_launch.WORKSHOP_ROOT]\n"
        "print(json.dumps([str(path) for path in paths]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=True,
    )
    assert json.loads(result.stdout) == [
        str(game), str(workshop), str(game.parent.parent / "appmanifest_646570.acf"),
        str(game), str(workshop), str(game), str(workshop),
    ]


def test_launcher_steam_preflight_ignores_service_and_finds_client(monkeypatch) -> None:
    class FakeProcess:
        def __init__(self, pid: int, name: str) -> None:
            self.info = {"pid": pid, "name": name, "create_time": 123.0}

    monkeypatch.setattr(
        episode_launcher.psutil,
        "process_iter",
        lambda _: [
            FakeProcess(10, "SteamService.exe"),
            FakeProcess(20, "steamwebhelper.exe"),
            FakeProcess(30, "steam.exe"),
        ],
    )

    assert _active_steam_clients() == [
        {"pid": 30, "name": "steam.exe", "create_time": 123.0}
    ]


def test_worker_cleanup_requires_exact_creation_time_and_recorded_owner() -> None:
    class FakeWorker:
        @staticmethod
        def create_time() -> float:
            return 123.5

    worker = FakeWorker()
    assert _owned_worker_identity_matches(
        worker,  # type: ignore[arg-type]
        expected_create_time=123.5,
        recorded_parent_pid=40,
        owner_pid=40,
    )
    assert not _owned_worker_identity_matches(
        worker,  # type: ignore[arg-type]
        expected_create_time=124.0,
        recorded_parent_pid=40,
        owner_pid=40,
    )
    assert not _owned_worker_identity_matches(
        worker,  # type: ignore[arg-type]
        expected_create_time=123.5,
        recorded_parent_pid=41,
        owner_pid=40,
    )


def test_baseline_launcher_rejects_incomplete_identity_before_preflight() -> None:
    with pytest.raises(LauncherFailure, match="requires exact policy, suite, case"):
        episode_launcher.launch_episode(
            project_root=episode_launcher.Path.cwd(),
            mode="baseline",
            seed="AMIYA20260904",
            timeout_seconds=60,
            max_decisions=10,
            build_bridge=False,
            baseline_policy_id="scripted_greedy",
        )


def test_non_baseline_launcher_rejects_baseline_identity_fields() -> None:
    with pytest.raises(LauncherFailure, match="only in baseline mode"):
        episode_launcher.launch_episode(
            project_root=episode_launcher.Path.cwd(),
            mode="full",
            seed="AMIYA20260904",
            timeout_seconds=60,
            max_decisions=10,
            build_bridge=False,
            baseline_policy_id="scripted_greedy",
        )
