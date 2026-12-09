from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import threading
import time
import uuid

import psutil

from .canonical import atomic_write_json, strict_json_loads
from .client import H1Client
from .gameplay_scope import supported_observation
from .h1_baseline import _step_params
from .interactive_control import DecisionCancelled, InteractiveControl
from .model_backend import ModelFailure
from .model_controller import ModelController, decision_identity
from .opencode_backend import OpenCodeBackend


def load_live_link(path: Path, project: Path) -> dict:
    from .episode_launcher import GAME_ROOT
    path = path.resolve()
    root = (project / "artifacts/steam-live").resolve()
    if not path.is_relative_to(root):
        raise ValueError("live link is outside the owned Steam-live directory")
    link = strict_json_loads(path.read_text(encoding="utf-8"))
    if link.get("schema_version") != "sts-steam-live-link.v1":
        raise ValueError("unsupported live link")
    if Path(link.get("game_executable", "")).resolve() != (GAME_ROOT / "jre/bin/java.exe").resolve():
        raise ValueError("live game executable is not the configured Slay the Spire JVM")
    descriptor = Path(link["descriptor"]).resolve()
    if not descriptor.is_relative_to(root) or not descriptor.is_file():
        raise ValueError("live descriptor is unavailable")
    if not game_alive(link):
        raise ValueError("the recorded Steam game is no longer running")
    return link


def game_alive(link: dict) -> bool:
    try:
        process = psutil.Process(link["game_pid"])
        return (process.is_running() and process.create_time() == link["game_created"]
                and Path(process.exe()).resolve() == Path(link["game_executable"]).resolve())
    except (psutil.Error, KeyError, OSError):
        return False


def supported_transition(transition: dict | None) -> bool:
    if not transition:
        return False
    obs = transition.get("observation", {})
    return (supported_observation(obs)
            and obs.get("ready_for_action") is True and bool(transition.get("legal_actions", {}).get("actions")))


def make_live_runner(link: dict):
    def runner(project: Path, seed: str, limits: tuple[int, int, int], control: InteractiveControl):
        run_live_connection(project, link, limits, control)
    return runner


def run_live_connection(project: Path, link: dict, limits: tuple[int, int, int], control: InteractiveControl):
    descriptor = Path(link["descriptor"])
    client = H1Client.from_descriptor(descriptor, timeout_seconds=5)
    action_client = H1Client.from_descriptor(descriptor, timeout_seconds=60)
    output = descriptor.parent / f"gui-{uuid.uuid4().hex[:8]}"
    output.mkdir()
    control.emit("run", path=str(output), run_id=output.name)
    closed = threading.Event()
    state_lock = threading.Lock()
    latest = [None]
    backend = None
    controller = None
    actions = 0
    error = None

    def refresh():
        return client.invoke("env.observe")

    def monitor():
        previous_run = None
        previous_hash = None
        while not closed.wait(.4):
            if not game_alive(link):
                control.emit("phase", text="Steam 游戏已退出，正在关闭模型连接")
                control.stop()
                break
            try:
                transition = refresh()
                obs = transition["observation"]
                current_run = obs.get("run_id") if obs.get("run") else None
                if current_run != previous_run:
                    control.pause()
                    previous_run = current_run
                if obs.get("observation_hash") != previous_hash:
                    previous_hash = obs.get("observation_hash")
                    with state_lock:
                        latest[0] = deepcopy(transition)
                    control.emit("state", observation=obs, native_actions=actions,
                                 model_calls=controller.calls if controller else 0)
                    if not supported_transition(transition):
                        control.pause()
                        control.emit("phase", text="已连接 Steam 游戏；请在游戏内开始或继续铁甲战士进阶 0 冒险")
            except Exception:
                # The sidecar is available before the first ready game state.
                # Waiting is read-only and never invents an observation.
                if latest[0] is None:
                    control.emit("phase", text="已连接桥接，等待游戏主界面就绪")

    monitor_thread = threading.Thread(target=monitor, name="sts-live-observer", daemon=True)
    try:
        capabilities = client.invoke("capabilities")
        if capabilities.get("mode") != "live" or capabilities.get("raw_command_submission") is not False:
            raise ModelFailure("LIVE_CAPABILITY_MISMATCH")
        monitor_thread.start()
        deadline = time.monotonic() + limits[2]
        while True:
            work, generation, message = control.next_work(deadline)
            with state_lock:
                transition = deepcopy(latest[0])
            if not supported_transition(transition):
                control.pause()
                continue
            if controller is None:
                backend = OpenCodeBackend()
                atomic_write_json(output / "model-backend.json", backend.start())
                controller = ModelController(backend, output / "model-audit.jsonl", max_calls=limits[0],
                                             timeout_seconds=max(.1, deadline-time.monotonic()),
                                             event_sink=lambda row: control.emit("audit", row=row))
            try:
                if work == "chat":
                    controller.discuss(transition, str(message), refresh, is_active=lambda: not control.stopped)
                    continue
                if actions >= limits[1]:
                    raise ModelFailure("NATIVE_ACTION_LIMIT")
                action = controller.next_action(transition, refresh, is_current=lambda: control.current(generation))
                if not control.begin_native(generation):
                    controller.cancel_decision(transition)
                    continue
                try:
                    after = action_client.invoke("env.step", _step_params(transition, action), mutating=True)
                finally:
                    control.end_native()
                controller.after_step(transition, after, action)
                results = after.get("action_results", [])
                if len(results) != 1 or results[0].get("status") != "accepted" or results[0].get("verified") is not True:
                    raise ModelFailure("LIVE_ACTION_UNVERIFIED")
                actions += 1
                with state_lock:
                    latest[0] = after
                control.emit("state", observation=after["observation"], native_actions=actions)
                if after.get("terminal") or after.get("truncated"):
                    control.pause()
            except DecisionCancelled:
                controller.cancel_decision(transition)
            except ModelFailure as exc:
                if str(exc) in {"STATE_CHANGED_DURING_MODEL_CALL", "DUPLICATE_DECISION"}:
                    controller.cancel_decision(transition)
                    control.pause()
                    control.emit("phase", text="游戏状态已手动改变；原计划作废，点击继续后重新决策")
                else:
                    raise
    except Exception as exc:
        error = str(exc) if isinstance(exc, ModelFailure) else type(exc).__name__
        if error != "OPERATOR_STOPPED":
            control.emit("error", text=f"模型控制已停止，游戏可继续手动操作：{error}")
    finally:
        closed.set()
        if monitor_thread.is_alive(): monitor_thread.join(6)
        try:
            if controller: controller.close()
        finally:
            if backend: backend.close()
        atomic_write_json(output / "live-gui-summary.json", {
            "schema_version": "sts-live-gui-summary.v1", "non_benchmark": True,
            "native_actions": actions, "model_calls": controller.calls if controller else 0,
            "error": error, "game_lifecycle_untouched": True,
        })
        control.emit("worker_done")
