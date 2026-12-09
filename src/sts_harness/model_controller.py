from __future__ import annotations

import time
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from .canonical import append_jsonl, canonical_json_bytes, sha256_document, strict_json_loads
from .model_backend import ModelBackend, ModelFailure
from .model_usage import ModelUsage
from .interactive_control import DecisionCancelled
from .scripted_policy import validate_policy_input

MEMORY_FIELDS = {"deck_plan", "upgrade_priorities", "path_risk", "desired_resources", "avoid"}
RESPONSE_FIELDS = {"schema_version", "request_id", "expected_observation_hash", "reply", "run_memory", "actions"}


def decision_identity(transition: dict) -> tuple:
    obs = transition["observation"]
    return tuple(obs.get(k) for k in ("episode_id", "native_session_id", "run_id", "room_id",
                                      "decision_id", "observation_hash")) + (
        transition["legal_actions"].get("legal_actions_hash"),)


def room_identity(observation: dict) -> tuple:
    return tuple(observation.get(k) for k in ("episode_id", "native_session_id", "run_id", "room_id")) + (
        observation.get("run", {}).get("act"),)


def plan_boundary(observation: dict) -> tuple:
    return room_identity(observation) + (observation.get("combat_id"), observation.get("decision_kind"),
                                       (observation.get("combat") or {}).get("turn"))


def validate_memory(memory: Any) -> None:
    if memory is None:
        return
    if not isinstance(memory, dict) or set(memory) != MEMORY_FIELDS:
        raise ModelFailure("RESPONSE_MEMORY_SCHEMA")
    if len(canonical_json_bytes(memory)) > 4096:
        raise ModelFailure("RESPONSE_MEMORY_TOO_LARGE")
    for key, value in memory.items():
        if key in {"deck_plan", "path_risk"}:
            valid = isinstance(value, str)
        else:
            valid = isinstance(value, list) and len(value) <= 16 and all(isinstance(s, str) for s in value)
        if not valid:
            raise ModelFailure("RESPONSE_MEMORY_SCHEMA")


def parse_response(text: str, prompt: dict, candidates: list[dict]) -> dict:
    try:
        value = strict_json_loads(text)
    except ValueError as exc:
        raise ModelFailure("RESPONSE_INVALID_JSON") from exc
    if not isinstance(value, dict) or set(value) != RESPONSE_FIELDS or value.get("schema_version") != "sts-model-response.v1":
        raise ModelFailure("RESPONSE_SCHEMA")
    if value.get("request_id") != prompt["request_id"] or value.get("expected_observation_hash") != prompt["expected_observation_hash"]:
        raise ModelFailure("STALE_MODEL_RESPONSE")
    if not isinstance(value["reply"], str) or len(value["reply"].encode("utf-8")) > 2048:
        raise ModelFailure("RESPONSE_REPLY_SIZE")
    actions = value["actions"]
    if not isinstance(actions, list) or not 1 <= len(actions) <= 12 or not all(isinstance(a, str) for a in actions):
        raise ModelFailure("RESPONSE_ACTIONS_SCHEMA")
    legal_ids = {action["action_id"] for action in candidates}
    if any(action not in legal_ids for action in actions):
        raise ModelFailure("RESPONSE_ACTION_NOT_LEGAL")
    # Repeated identical cards have distinct public instance identities. Reusing
    # one ID could accidentally play another copy after an exhaust/draw change.
    if len(set(actions)) != len(actions):
        raise ModelFailure("RESPONSE_DUPLICATE_ACTION")
    validate_memory(value["run_memory"])
    return value


def build_chat_prompt(transition: dict, message: str, memory: dict | None) -> dict:
    return {"schema_version": "sts-model-chat-prompt.v1", "request_id": "chat_" + uuid.uuid4().hex,
            "expected_observation_hash": transition["observation"]["observation_hash"],
            "observation": deepcopy(transition["observation"]), "legal_actions": deepcopy(transition["legal_actions"]),
            "run_memory": deepcopy(memory), "operator_message": message,
            "instructions": "当前是暂停讨论。用中文自然回答 Master，结合当前状态解释策略。禁止提交或声称执行游戏动作。"
                            "只返回 JSON：schema_version=sts-model-chat-response.v1，request_id 和 expected_observation_hash 原样回传，"
                            "reply 为简短中文回答，run_memory 为 null 或已约定的五字段策略记忆（最多4096字节）。不得包含 actions。",
            "response_schema": {"schema_version": "sts-model-chat-response.v1", "request_id": "echo",
                                "expected_observation_hash": "echo", "reply": "中文回答", "run_memory": None}}


def parse_chat_response(text: str, prompt: dict) -> dict:
    try:
        value = strict_json_loads(text)
    except ValueError as exc:
        raise ModelFailure("CHAT_INVALID_JSON") from exc
    fields = RESPONSE_FIELDS - {"actions"}
    if not isinstance(value, dict) or set(value) != fields or value.get("schema_version") != "sts-model-chat-response.v1":
        raise ModelFailure("CHAT_SCHEMA_OR_ACTION_FORBIDDEN")
    if value["request_id"] != prompt["request_id"] or value["expected_observation_hash"] != prompt["expected_observation_hash"]:
        raise ModelFailure("STALE_MODEL_RESPONSE")
    if not isinstance(value["reply"], str) or len(value["reply"].encode("utf-8")) > 8192:
        raise ModelFailure("CHAT_REPLY_SIZE")
    validate_memory(value["run_memory"])
    return value


class ModelController:
    def __init__(self, backend: ModelBackend, audit_path: Path, *, max_calls: int = 32,
                 timeout_seconds: float = 1200, turn_timeout: float = 180, event_sink=None):
        if max_calls < 1 or timeout_seconds <= 0 or turn_timeout <= 0:
            raise ValueError("invalid model budget")
        if audit_path.exists():
            raise ModelFailure("MODEL_AUDIT_ALREADY_EXISTS")
        self.backend, self.audit_path = backend, audit_path
        self.max_calls, self.turn_timeout = max_calls, turn_timeout
        self.deadline = time.monotonic() + timeout_seconds
        self.calls = 0
        self.session: str | None = None
        self.room: tuple | None = None
        self.run: tuple | None = None
        self.previous_observation: dict | None = None
        self.memory: dict | None = None
        self.plan: list[dict] = []
        self.boundary: tuple | None = None
        self.seen: set[tuple] = set()
        self.chain: str | None = None
        self.audit_index = 0
        self.usage = ModelUsage()
        self.session_count = self.repairs = self.plan_discards = self.memory_updates = 0
        self.event_sink = event_sink or (lambda _: None)

    def record(self, event: str, **data: Any) -> None:
        if event == "session_open":
            self.session_count += 1
        elif event == "format_repair":
            self.repairs += 1
        elif event == "plan_discard":
            self.plan_discards += 1
        elif event in {"model_response", "chat_response"}:
            self.usage.add(data["usage"], data["wall_ms"])
        row = {"schema_version": "sts-model-audit.v1", "index": self.audit_index,
               "event": event, "previous_hash": self.chain, **deepcopy(data)}
        row["hash"] = sha256_document(row)
        append_jsonl(self.audit_path, row)
        self.chain = row["hash"]
        self.audit_index += 1
        self.event_sink(deepcopy(row))

    def summary(self) -> dict:
        return {"usage": self.usage.document(), "session_count": self.session_count,
                "repair_count": self.repairs, "plan_discard_count": self.plan_discards,
                "memory_update_count": self.memory_updates, "final_memory_hash": sha256_document(self.memory)}

    def _prompt(self, transition: dict) -> dict:
        obs, legal = transition["observation"], transition["legal_actions"]
        if self.previous_observation is None:
            state = {"mode": "baseline", "observation": deepcopy(obs)}
        else:
            previous = self.previous_observation
            state = {"mode": "delta", "base_observation_hash": previous["observation_hash"],
                     "set": {k: deepcopy(v) for k, v in obs.items() if k not in previous or previous[k] != v},
                     "remove": sorted(set(previous) - set(obs))}
        return {
            "schema_version": "sts-model-prompt.v1", "request_id": "req_" + uuid.uuid4().hex,
            "expected_observation_hash": obs["observation_hash"],
            "state": state, "legal_actions": deepcopy(legal), "run_memory": deepcopy(self.memory),
            "instructions": (
                "Choose a legal ordered plan using action_id strings from legal_actions.actions. "
                "In combat plan the player turn, including end_turn as the last action when appropriate. "
                "Select each action ID at most once. A screen, turn or room change cancels the remainder. "
                "For non-combat screens select one action. Only currently legal actions can be planned. "
                "State delta replaces the listed top-level fields and removes the listed keys from your "
                "last requested observation. Current state overrides memory. Return only JSON; "
                "reply is a short rationale. run_memory is null to retain memory or an object with exactly "
                "deck_plan (string), path_risk (string), upgrade_priorities, desired_resources, avoid "
                "(string arrays), at most 4096 UTF-8 bytes. No external data or tool access."
            ),
            "response_schema": {"schema_version": "sts-model-response.v1",
                                "request_id": "echo request_id", "expected_observation_hash": "echo hash",
                                "reply": "short rationale", "run_memory": None, "actions": ["legal action_id"]},
        }

    def _sync_room(self, obs: dict) -> None:
        room = room_identity(obs)
        if room != self.room:
            if self.session:
                self.backend.close_session(self.session)
            if room[:3] != self.run:
                self.memory = None
                self.run = room[:3]
            self.session = self.backend.new_session()
            self.room, self.previous_observation, self.plan = room, None, []
            self.record("session_open", session_id=self.session, room=list(room), model=self.backend.model)

    def cancel_decision(self, transition: dict) -> None:
        self.record("decision_cancelled", identity=list(decision_identity(transition)), reason="OPERATOR_PAUSE")
        self.plan = []
        self.previous_observation = None
        self.seen.discard(decision_identity(transition))

    def discuss(self, transition: dict, message: str, refresh: Callable[[], dict], *, is_active=lambda: True) -> str:
        obs, legal = transition["observation"], transition["legal_actions"]
        validate_policy_input(obs, legal)
        self._sync_room(obs)
        self.cancel_decision(transition)
        if self.calls >= self.max_calls:
            raise ModelFailure("MODEL_CALL_LIMIT")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ModelFailure("MODEL_EPISODE_TIME_LIMIT")
        prompt = build_chat_prompt(transition, message, self.memory)
        self.calls += 1
        self.record("chat_request", session_id=self.session, model=self.backend.model,
                    call_index=self.calls, prompt=prompt)
        turn = self.backend.turn(self.session, deepcopy(prompt), min(self.turn_timeout, remaining))
        self.record("chat_response", session_id=turn.session_id, model=turn.model, request_id=prompt["request_id"],
                    text=turn.text, usage=turn.usage, wall_ms=turn.wall_ms)
        if turn.session_id != self.session or turn.model != self.backend.model:
            raise ModelFailure("MODEL_REPLY_IDENTITY_MISMATCH")
        if not is_active():
            raise ModelFailure("OPERATOR_STOPPED")
        if decision_identity(refresh()) != decision_identity(transition):
            raise ModelFailure("STATE_CHANGED_DURING_MODEL_CALL")
        response = parse_chat_response(turn.text, prompt)
        if response["run_memory"] is not None:
            self.memory = deepcopy(response["run_memory"])
            self.memory_updates += 1
        return response["reply"]

    def next_action(self, transition: dict, refresh: Callable[[], dict], *, is_current=lambda: True) -> dict:
        if not is_current():
            raise DecisionCancelled("OPERATOR_PAUSE")
        if time.monotonic() >= self.deadline:
            raise ModelFailure("MODEL_EPISODE_TIME_LIMIT")
        obs, legal = transition["observation"], transition["legal_actions"]
        validate_policy_input(obs, legal)
        identity = decision_identity(transition)
        if identity in self.seen:
            raise ModelFailure("DUPLICATE_DECISION")
        self._sync_room(obs)
        boundary = plan_boundary(obs)
        if self.plan and boundary != self.boundary:
            self.record("plan_discard", reason="DECISION_BOUNDARY_CHANGED", count=len(self.plan))
            self.plan = []
        if self.plan:
            planned = self.plan[0]
            matches = [a for a in legal["actions"] if a["type"] == planned["type"] and a["payload"] == planned["payload"]]
            if len(matches) == 1:
                self.plan.pop(0)
                self.seen.add(identity)
                action = deepcopy(matches[0])
                self.record("action_selected", identity=list(identity), action=action, source="plan")
                return action
            self.record("plan_discard", reason="PLANNED_ACTION_NO_LONGER_LEGAL", count=len(self.plan))
            self.plan = []
        prompt = self._prompt(transition)
        candidates = legal["actions"]
        for attempt in range(2):
            if self.calls >= self.max_calls:
                raise ModelFailure("MODEL_CALL_LIMIT")
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise ModelFailure("MODEL_EPISODE_TIME_LIMIT")
            self.calls += 1
            self.record("model_request", session_id=self.session, model=self.backend.model,
                        attempt=attempt, call_index=self.calls, prompt=prompt)
            turn = self.backend.turn(self.session, deepcopy(prompt), min(self.turn_timeout, remaining))
            self.record("model_response", session_id=turn.session_id, model=turn.model,
                        request_id=prompt["request_id"], text=turn.text, usage=turn.usage, wall_ms=turn.wall_ms)
            if turn.session_id != self.session or turn.model != self.backend.model:
                raise ModelFailure("MODEL_REPLY_IDENTITY_MISMATCH")
            if not is_current():
                raise DecisionCancelled("OPERATOR_PAUSE")
            current = refresh()
            if decision_identity(current) != identity:
                raise ModelFailure("STATE_CHANGED_DURING_MODEL_CALL")
            if time.monotonic() >= self.deadline:
                raise ModelFailure("MODEL_EPISODE_TIME_LIMIT")
            try:
                response = parse_response(turn.text, prompt, candidates)
                if obs.get("decision_kind") != "combat" and len(response["actions"]) != 1:
                    raise ModelFailure("RESPONSE_NONCOMBAT_BATCH")
                break
            except ModelFailure as exc:
                if str(exc) == "STALE_MODEL_RESPONSE" or attempt == 1:
                    raise
                self.record("format_repair", reason=str(exc), request_id=prompt["request_id"])
                prompt = {**prompt, "repair": {"error": str(exc), "instruction": "Return corrected JSON for this exact unchanged request."}}
        self.previous_observation = deepcopy(obs)
        if response["run_memory"] is not None:
            self.memory = deepcopy(response["run_memory"])
            self.memory_updates += 1
        by_id = {a["action_id"]: a for a in candidates}
        self.plan = [deepcopy(by_id[action_id]) for action_id in response["actions"]]
        self.boundary = boundary
        action = self.plan.pop(0)
        self.seen.add(identity)
        self.record("action_selected", identity=list(identity), action=action, source="response")
        return action

    def after_step(self, before: dict, after: dict, action: dict) -> None:
        self.record("native_step", before_transition=before["transition_index"],
                    after_transition=after["transition_index"], action=action,
                    action_results=after.get("action_results"),
                    transition_chain_hash=after.get("hashes", {}).get("chain_hash"))
        if action["type"] == "end_turn" and self.plan:
            self.record("plan_discard", reason="END_TURN", count=len(self.plan))
            self.plan = []

    def close(self) -> None:
        try:
            if self.session:
                self.backend.close_session(self.session)
        finally:
            self.session = None
            self.plan = []
