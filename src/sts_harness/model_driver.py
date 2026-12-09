from __future__ import annotations

import time
from pathlib import Path

from .canonical import atomic_write_json
from .client import H1Client
from .gameplay_scope import supported_run
from .h1_baseline import _step_params, _verified_combat_completion_transition
from .model_backend import DEFAULT_MODEL, ModelFailure
from .model_controller import ModelController
from .opencode_backend import OpenCodeBackend
from .interactive_control import DecisionCancelled, InteractiveControl


def native_terminal_outcome(transition: dict) -> str | None:
    obs = transition.get("observation", {})
    run = obs.get("run", {})
    screen = obs.get("screen", {}).get("terminal", {})
    if transition.get("truncated") is True or transition.get("terminal") is not True or run.get("terminal") is not True:
        return None
    outcome = transition.get("outcome")
    if outcome != run.get("outcome"):
        return None
    if (obs.get("decision_kind") == "game_over" and outcome == "DEFEAT_COMBAT"
            and type(run.get("current_hp")) is int and run["current_hp"] == 0 and screen.get("victory") is False):
        return outcome
    expected = {3: "VICTORY_ACT3", 4: "VICTORY_ACT4"}.get(run.get("act"))
    if (obs.get("decision_kind") == "victory" and outcome is not None and outcome == expected
            and type(run.get("current_hp")) is int and run["current_hp"] > 0 and screen.get("victory") is True):
        return outcome
    return None


def run_model_episode(*, descriptor: Path, output: Path, seed: str, max_decisions: int,
                     timeout_seconds: float, model: str = DEFAULT_MODEL, max_calls: int = 32,
                     backend_factory=OpenCodeBackend, stop_after: str = "combat",
                     control: InteractiveControl | None = None,
                     character_id: str = "IRONCLAD", ascension: int = 0) -> dict:
    if not supported_run({"character_id": character_id, "ascension": ascension}):
        raise ValueError("unsupported character or ascension")
    if stop_after not in {"combat", "run"}:
        raise ValueError("stop_after must be combat or run")
    client = H1Client.from_descriptor(descriptor, timeout_seconds=min(60, timeout_seconds))
    transition = None
    backend = None
    controller = None
    completed = False
    error = None
    close_result = None
    active_combat_id = None
    steps = 0
    backend_stopped = False
    terminal_reached = False
    outcome = None
    completed_combats: set[str] = set()
    started = time.monotonic()
    deadline = time.monotonic() + timeout_seconds

    def progress(status: str) -> None:
        obs = (transition or {}).get("observation", {})
        run = obs.get("run", {})
        atomic_write_json(output.parent / "model-progress.json", {
            "schema_version": "sts-model-progress.v1", "status": status, "stop_after": stop_after,
            "act": run.get("act"), "floor": run.get("floor"), "hp": run.get("current_hp"),
            "decision_kind": obs.get("decision_kind"), "native_actions": steps,
            "model_calls": controller.calls if controller else 0, "combats_completed": len(completed_combats),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "limits": {"model_calls": max_calls, "native_actions": max_decisions, "seconds": timeout_seconds},
            "last_transition_index": (transition or {}).get("transition_index"),
            "last_chain_hash": (transition or {}).get("hashes", {}).get("chain_hash"),
            "outcome": outcome, "error": error,
        })
        if control:
            control.emit("state", observation=obs, model_calls=controller.calls if controller else 0,
                         native_actions=steps, summary=controller.summary() if controller else None)
    try:
        if control and control.stopped:
            raise ModelFailure("OPERATOR_STOPPED")
        capabilities = client.invoke("capabilities")
        if capabilities.get("raw_command_submission") is not False or capabilities.get("fairness_profiles") != ["player_visible.v1"]:
            raise ModelFailure("H1_CAPABILITY_MISMATCH")
        backend = backend_factory(model)
        evidence = backend.start()
        atomic_write_json(output.parent / "model-backend.json", evidence)
        controller = ModelController(backend, output.parent / "model-audit.jsonl", max_calls=max_calls,
                                     timeout_seconds=max(0.1, deadline - time.monotonic()),
                                     event_sink=(lambda row: control.emit("audit", row=row)) if control else None)
        if control and control.stopped:
            raise ModelFailure("OPERATOR_STOPPED")
        transition = client.invoke("env.reset", {
            "character_id": character_id, "ascension": ascension, "seed": seed,
            "fairness_profile": "player_visible.v1", "policy_mode": "human_supervised" if control else "llm",
            "max_episode_decisions": max_decisions, "max_episode_seconds": int(timeout_seconds),
        }, mutating=True)
        progress("running")
        while True:
            obs = transition["observation"]
            if isinstance(obs.get("combat"), dict):
                active_combat_id = obs.get("combat_id")
            if active_combat_id and _verified_combat_completion_transition(transition, active_combat_id):
                completed_combats.add(active_combat_id)
                if stop_after == "combat":
                    completed = True
                    break
            if transition.get("truncated") is True:
                raise ModelFailure("FAILED_UNSUPPORTED_SCREEN")
            if stop_after == "run" and transition.get("terminal") is True:
                outcome = native_terminal_outcome(transition)
                if outcome is None:
                    raise ModelFailure("NATIVE_TERMINAL_INCONSISTENT")
                terminal_reached = completed = True
                break
            if transition.get("terminal"):
                raise ModelFailure("NO_VERIFIED_COMBAT_COMPLETION")
            if steps >= max_decisions:
                raise ModelFailure("NATIVE_ACTION_LIMIT")
            if time.monotonic() >= deadline:
                raise ModelFailure("MODEL_EPISODE_TIME_LIMIT")
            generation = None
            if control:
                work, generation, message = control.next_work(deadline)
                if work == "chat":
                    control.emit("phase", text="模型正在回复讨论消息，游戏保持暂停")
                    controller.discuss(transition, str(message), lambda: client.invoke("env.observe"),
                                       is_active=lambda: not control.stopped)
                    progress("running")
                    continue
            try:
                action = controller.next_action(transition, lambda: client.invoke("env.observe"),
                                                is_current=(lambda: control.current(generation)) if control else lambda: True)
            except DecisionCancelled:
                controller.cancel_decision(transition)
                continue
            if control and not control.begin_native(generation):
                controller.cancel_decision(transition)
                continue
            params = _step_params(transition, action)
            params["request_id"] = f"model_step_{steps:06d}"
            try:
                after = client.invoke("env.step", params, mutating=True)
            finally:
                if control:
                    control.end_native()
            controller.after_step(transition, after, action)
            transition = after
            steps += 1
            results = after.get("action_results", [])
            if len(results) != 1 or results[0].get("status") != "accepted" or results[0].get("verified") is not True:
                raise ModelFailure("NATIVE_ACTION_UNVERIFIED")
            progress("running")
    except Exception as exc:
        error = str(exc) if isinstance(exc, ModelFailure) else type(exc).__name__
        if controller:
            controller.record("controller_failed", code=error)
    finally:
        try:
            if controller:
                controller.close()
        except Exception:
            error = error or "MODEL_SESSION_CLOSE_FAILED"
        try:
            if backend:
                backend.close()
                backend_stopped = backend.process is None or backend.process.poll() is not None
        except Exception:
            error = error or "MODEL_PROCESS_CLOSE_FAILED"
        try:
            if transition:
                obs = transition["observation"]
                close_result = client.invoke("env.close", {k: obs[k] for k in
                                             ("episode_id", "native_session_id", "run_id")}, mutating=True)
            else:
                # A startup failure must still release the owned worker. The
                # launcher remains authoritative for process cleanup on failure.
                client.invoke("quit", {}, mutating=True)
        except Exception:
            error = error or "NATIVE_CLOSE_FAILED"
    obs = (transition or {}).get("observation", {})
    truncation = {"MODEL_CALL_LIMIT": "TRUNCATED_MODEL_CALL_LIMIT", "NATIVE_ACTION_LIMIT": "TRUNCATED_DECISION_LIMIT",
                  "MODEL_EPISODE_TIME_LIMIT": "TRUNCATED_TIME_LIMIT"}.get(error)
    status = "passed" if completed and not error and backend_stopped else "failed"
    episode_status = "terminal" if status == "passed" and terminal_reached else (
        "combat_completed" if status == "passed" else "stopped" if error == "OPERATOR_STOPPED" else "truncated" if truncation else "failed")
    if truncation:
        outcome = truncation
    elif error == "OPERATOR_STOPPED":
        outcome = "OPERATOR_STOPPED"
    elif error:
        outcome = "FAILED_POLICY"
    result = {
        "schema_version": "sts-model-full-driver.v1" if stop_after == "run" else "sts-model-combat-driver.v1",
        "model": model, "policy_mode": "human_supervised" if control else "llm", "stop_after": stop_after,
        "status": status, "episode_status": episode_status, "terminal_reached": terminal_reached,
        "truncated": bool(truncation), "outcome": outcome,
        "one_combat_completed": len(completed_combats) == 1, "combats_completed": len(completed_combats),
        "model_calls": controller.calls if controller else 0,
        "model_summary": controller.summary() if controller else None,
        "limits": {"model_calls": max_calls, "native_actions": max_decisions, "seconds": timeout_seconds},
        "final_act": obs.get("run", {}).get("act"), "native_score": obs.get("run", {}).get("native_score"),
        "native_action_count": steps, "final_floor": obs.get("run", {}).get("floor"),
        "final_hp": obs.get("run", {}).get("current_hp"),
        "final_transition_index": (transition or {}).get("transition_index"),
        "final_chain_hash": (transition or {}).get("hashes", {}).get("chain_hash"),
        "model_audit_chain_hash": controller.chain if controller else None,
        "model_process_stopped": backend_stopped, "close_result": close_result, "error": error,
    }
    atomic_write_json(output, result)
    progress(episode_status)
    return result


def run_model_combat(**kwargs) -> dict:
    """Retain the H2-B entry point and its one-combat acceptance boundary."""
    return run_model_episode(**kwargs, stop_after="combat")
