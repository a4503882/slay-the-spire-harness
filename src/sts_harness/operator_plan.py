"""Execute a client's explicit public-action plan without intermediate model calls.

This is an execution layer, not a policy: it never chooses a replacement action,
retries a mutation, or reads anything beyond the MCP player's public state.
"""

from __future__ import annotations

import time
from copy import deepcopy
from typing import Any, Callable

from .canonical import sha256_document
from .lethal_risk import assess_action_risk
from .plan_schema import GUARDS, WORKFLOWS, validate_plan
from .operator_workflows import ExplicitWorkflow, MAX_WORKFLOW_ACTIONS

MAX_PLAN_STEPS = 32
MAX_PLAN_SECONDS = 45


def _matches(step: dict, action: dict) -> bool:
    return (
        action.get("type") == step["type"]
        and ("label" not in step or action.get("label") == step["label"])
        and all(key in action.get("payload", {}) and action["payload"][key] == value
                for key, value in step.get("payload", {}).items())
    )


def _guard_failure(step: dict, observation: dict, action: dict) -> str | None:
    run = observation.get("run") or {}
    combat = observation.get("combat") or {}
    player = combat.get("player") or {}
    actual = {
        "decision_kind": observation.get("decision_kind"), "turn": combat.get("turn"),
        "min_hp": run.get("current_hp"), "min_gold": run.get("gold"),
        "min_energy": player.get("energy"), "max_price": (action.get("presentation") or {}).get("price"),
    }
    for key, expected in step.get("guards", {}).items():
        value = actual[key]
        if key in {"decision_kind", "turn"}:
            valid = value == expected
        else:
            valid = type(value) in (int, float) and (value <= expected if key == "max_price" else value >= expected)
        if not valid:
            return "GUARD_FAILED:" + key
    return None


def _terminal_stop_reason(observation: dict, transition: dict | None = None) -> str | None:
    """Use native end-state evidence, never transient HP during a revival."""
    run = observation.get("run") or {}
    screen = observation.get("screen") or {}
    kind = observation.get("decision_kind")
    transition = transition or {}
    if not (kind in {"game_over", "victory"} or run.get("terminal")
            or screen.get("native_screen_type") == "GAME_OVER"
            or transition.get("terminal") or transition.get("truncated")):
        return None
    if (kind == "game_over" or run.get("outcome") == "DEFEAT_COMBAT"
            or (screen.get("terminal") or {}).get("victory") is False):
        return "GAME_OVER"
    return "EPISODE_ENDED"


class PlanExecutor:
    def __init__(self, session: Any, *, max_plans: int = 80, clock: Callable[[], float] = time.monotonic) -> None:
        if type(max_plans) is not int or max_plans < 1:
            raise ValueError("max_plans must be a positive integer")
        self.session = session
        self.max_plans = max_plans
        self.clock = clock
        self.plans = self.verified_actions = 0

    def execute(self, plan: dict, *, interrupted: Callable[[], bool] = lambda: False) -> dict:
        self.plans += 1  # Invalid/stale requests consume the request budget too.
        if self.plans > self.max_plans:
            raise ValueError("PLAN_BUDGET_EXHAUSTED")
        validate_plan(plan)  # Validate the entire suffix before sending any action.
        state = self.session.last_observe
        if state is None:
            raise ValueError("OBSERVATION_REQUIRED")
        observation = state["observation"]
        if observation.get("observation_hash") != plan["expected_observation_hash"]:
            raise ValueError("STALE_PLAN")
        origin = {key: observation.get(key) for key in ("episode_id", "native_session_id", "run_id", "room_id")}
        origin_turn = (observation.get("combat") or {}).get("turn")
        origin_combat = observation.get("combat_id")
        generation = state.get("control_generation")
        started = self.clock()
        receipts: list[dict] = []
        reason = "PLAN_COMPLETE"
        attempted = 0
        blocked = None
        completed = 0
        native_verified = 0
        for index, step in enumerate(plan["steps"]):
            workflow = None
            workflow_actions = 0
            while True:
                if interrupted():
                    reason = "OPERATOR_INTERRUPT"
                    break
                if self.clock() - started >= plan.get("max_seconds", MAX_PLAN_SECONDS):
                    reason = "PLAN_TIME_LIMIT"
                    break
                state = self.session.last_observe
                if state is None:
                    reason = "OBSERVATION_REQUIRED"
                    break
                obs = state["observation"]
                terminal_reason = _terminal_stop_reason(obs)
                if terminal_reason:
                    reason = terminal_reason
                    break
                keys = origin.keys() if step["type"] not in WORKFLOWS else ("episode_id", "native_session_id", "run_id")
                if any(obs.get(key) != origin[key] for key in keys):
                    reason = "ROOM_OR_RUN_CHANGED"
                    break
                if state.get("control_generation") != generation or not state.get("authority", {}).get("may_submit"):
                    reason = "CONTROL_CHANGED"
                    break
                turn = (obs.get("combat") or {}).get("turn")
                if origin_turn is not None and (
                    turn != origin_turn or obs.get("combat_id") != origin_combat
                    or obs.get("decision_kind") not in {"combat", "grid_select", "hand_select", "card_reward"}
                ):
                    reason = "COMBAT_BOUNDARY_CHANGED"
                    break
                if not obs.get("ready_for_action"):
                    reason = "STATE_NOT_ACTIONABLE"
                    break
                if step["type"] in WORKFLOWS:
                    if workflow is None:
                        # A workflow can relax only its own explicitly described
                        # room transition, never a preceding step's room boundary.
                        if obs.get("room_id") != origin["room_id"]:
                            reason = "ROOM_OR_RUN_CHANGED"
                            break
                        workflow = ExplicitWorkflow(step, obs)
                    action, workflow_reason, done = workflow.next(state)
                    if done:
                        completed += 1
                        reason = workflow_reason or "PLAN_COMPLETE"
                        break
                    if workflow_reason:
                        reason = workflow_reason
                        break
                    if workflow_actions >= MAX_WORKFLOW_ACTIONS:
                        reason = "WORKFLOW_STEP_LIMIT"
                        break
                else:
                    candidates = [a for a in state["legal_actions"]["actions"] if _matches(step, a)]
                    if len(candidates) != 1:
                        reason = "ACTION_UNAVAILABLE" if not candidates else "ACTION_AMBIGUOUS"
                        break
                    action = candidates[0]
                if attempted >= MAX_PLAN_STEPS:
                    reason = "PLAN_ACTION_LIMIT"
                    break
                reason = (_guard_failure(step, obs, action) if workflow_actions == 0 else None) or "PLAN_COMPLETE"
                if reason != "PLAN_COMPLETE":
                    break
                risk = assess_action_risk(obs, action)
                if risk is not None and risk.get("stop_reason") == "LETHAL_RISK":
                    reason = risk["stop_reason"]
                    blocked = {"step": index, "type": action["type"], "label": action.get("label"),
                               "payload": deepcopy(action.get("payload", {})), "risk": risk}
                    break
                attempted += 1
                try:
                    result = self.session.submit([action["action_id"]])
                except Exception as exc:
                    self.session.last_observe = None
                    reason = getattr(exc, "code", "SUBMISSION_FAILED")
                    break
                transition = result.get("transition") or {}
                rows = transition.get("action_results", [])
                verified = len(rows) == 1 and rows[0].get("status") == "accepted" and rows[0].get("verified") is True
                receipt = {"step": index, "type": action["type"], "label": action.get("label"),
                           "verified": verified, "status": rows[0].get("status") if rows else "missing",
                           "transition_index": transition.get("transition_index")}
                if workflow is not None:
                    receipt["workflow"] = step["type"]
                    receipt["workflow_action"] = workflow_actions
                    workflow_actions += 1
                receipts.append(receipt)
                if verified:
                    native_verified += 1
                    self.verified_actions += 1
                after = transition.get("observation") or (self.session.last_observe or {}).get("observation") or {}
                terminal_reason = _terminal_stop_reason(after, transition)
                if terminal_reason:
                    if workflow is None and verified:
                        completed += 1
                    reason = terminal_reason
                    break
                if not verified:
                    reason = "ACTION_NOT_VERIFIED"
                    break
                if workflow is not None:
                    continue
                completed += 1
                if step.get("yield_after"):
                    reason = "REQUESTED_YIELD"
                elif action["type"] == "end_turn":
                    reason = "END_TURN"
                break
            if reason != "PLAN_COMPLETE":
                break
            if workflow is not None and step.get("yield_after"):
                reason = "REQUESTED_YIELD"
                break
        result = {
            "schema_version": "sts-operator-plan-result.v1",
            "completed": completed == len(plan["steps"]), "stop_reason": reason,
            "steps_requested": len(plan["steps"]), "steps_attempted": attempted,
            "steps_completed": completed, "native_actions_verified": native_verified, "receipts": receipts,
            "stop_step": index,
            "stop_kind": ("boundary" if reason in {"PLAN_COMPLETE", "REQUESTED_YIELD", "END_TURN", "TARGET_ROOM_ENTERED", "NEW_DECISION", "ROOM_OR_RUN_CHANGED", "COMBAT_BOUNDARY_CHANGED", "ACT_BOUNDARY_CHANGED", "OPERATOR_INTERRUPT", "CONTROL_CHANGED", "PLAN_TIME_LIMIT", "PLAN_ACTION_LIMIT", "WORKFLOW_STEP_LIMIT", "GAME_OVER", "EPISODE_ENDED"} or reason.startswith("NEEDS_DECISION") else "error"),
            "elapsed_ms": round((self.clock() - started) * 1000),
            "counters": {"plan_requests": self.plans, "plan_budget": self.max_plans,
                         "verified_actions": self.verified_actions},
        }
        if blocked is not None:
            result["blocked_action"] = blocked
        return result


def _diff(before: Any, after: Any, path: str, changes: dict, removed: list) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in before.keys() - after.keys():
            removed.append(path + "/" + key.replace("~", "~0").replace("/", "~1"))
        for key, value in after.items():
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in before:
                changes[child] = deepcopy(value)
            else:
                _diff(before[key], value, child, changes, removed)
    elif before != after:
        changes[path] = deepcopy(after)


class StateView:
    """Lossless public-state deltas; complete MCP/H1 audit stays outside prompts."""

    def __init__(self) -> None:
        self.previous: dict | None = None
        self.previous_id: str | None = None

    def render(self, state: dict | None, *, baseline: bool = False) -> dict:
        if state is None:
            self.previous = self.previous_id = None
            return {"mode": "unavailable", "requires_observe": True}
        current = deepcopy(state)
        identity = sha256_document(current)
        if baseline or self.previous is None:
            result = {"mode": "baseline", "id": identity, "data": current}
        else:
            changes: dict = {}
            removed: list = []
            _diff(self.previous, current, "", changes, removed)
            result = {"mode": "delta", "base": self.previous_id, "id": identity,
                      "set": changes, "remove": sorted(removed)}
        self.previous, self.previous_id = current, identity
        return result
