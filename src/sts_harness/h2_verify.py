from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from .canonical import sha256_document
from .h1b_verify import _object, _rows, _verify_episode
from .model_backend import DEFAULT_MODEL, ModelFailure
from .model_controller import (ModelController, decision_identity, parse_response, plan_boundary, room_identity,
                               build_chat_prompt, parse_chat_response)
from .model_usage import ModelUsage
from .scripted_policy import validate_policy_input


def verify_model_audit(run_dir: Path, transitions: list[dict], driver: dict) -> dict:
    rows = _rows(run_dir / "model-audit.jsonl")
    by_index = {t["transition_index"]: t for t in transitions}
    current = transitions[0]
    chain = None
    session = None
    room = None
    previous = None
    memory = None
    plan = []
    boundary = None
    prompt = None
    repair_error = None
    response_pending = False
    action_pending = None
    calls = responses = steps = 0
    used_requests = set()
    used_sessions = set()
    interactive = driver.get("policy_mode") == "human_supervised"
    usage = ModelUsage()
    repairs = discards = memory_updates = 0
    chat_pending = False
    for index, row in enumerate(rows):
        payload = {k: v for k, v in row.items() if k != "hash"}
        if row.get("index") != index or row.get("previous_hash") != chain or row.get("hash") != sha256_document(payload):
            raise ModelFailure("MODEL_AUDIT_HASH_MISMATCH")
        chain = row["hash"]
        event = row.get("event")
        obs, legal = current["observation"], current["legal_actions"]
        if event == "session_open":
            if row.get("model") != DEFAULT_MODEL or row.get("room") != list(room_identity(obs)):
                raise ModelFailure("AUDIT_ROOM_SESSION_MISMATCH")
            if room == room_identity(obs) or action_pending or response_pending or chat_pending or row.get("session_id") in used_sessions:
                raise ModelFailure("AUDIT_UNEXPECTED_SESSION")
            if room is None or room[:3] != room_identity(obs)[:3]:
                memory = None
            room = room_identity(obs)
            session, previous, plan = row["session_id"], None, []
            used_sessions.add(session)
        elif event == "decision_cancelled":
            if not interactive or row.get("identity") != list(decision_identity(current)) or row.get("reason") != "OPERATOR_PAUSE":
                raise ModelFailure("AUDIT_INVALID_OPERATOR_CANCELLATION")
            plan, previous, action_pending, repair_error = [], None, None, None
        elif event == "chat_request":
            if not interactive or action_pending or response_pending or chat_pending or plan or row.get("session_id") != session or row.get("model") != DEFAULT_MODEL:
                raise ModelFailure("AUDIT_CHAT_UNBOUND")
            validate_policy_input(obs, legal)
            prompt = row["prompt"]
            expected = build_chat_prompt(current, prompt["operator_message"], memory)
            expected["request_id"] = prompt["request_id"]
            if prompt != expected or prompt["request_id"] in used_requests:
                raise ModelFailure("AUDIT_CHAT_PROMPT_MISMATCH")
            used_requests.add(prompt["request_id"])
            chat_pending = True
            calls += 1
            if row.get("call_index") != calls:
                raise ModelFailure("AUDIT_CALL_COUNT")
        elif event == "chat_response":
            if not interactive or not chat_pending or row.get("session_id") != session or row.get("model") != DEFAULT_MODEL or row.get("request_id") != prompt["request_id"]:
                raise ModelFailure("AUDIT_CHAT_RESPONSE_UNBOUND")
            usage.add(row["usage"], row["wall_ms"])
            responses += 1
            chat_pending = False
            response = parse_chat_response(row["text"], prompt)
            if response["run_memory"] is not None:
                memory = deepcopy(response["run_memory"])
                memory_updates += 1
        elif event == "model_request":
            validate_policy_input(obs, legal)
            if plan or action_pending or response_pending or row.get("session_id") != session or row.get("model") != DEFAULT_MODEL:
                raise ModelFailure("AUDIT_UNEXPECTED_MODEL_REQUEST")
            received = row["prompt"]
            expected = ModelController._prompt(SimpleNamespace(previous_observation=previous, memory=memory), current)
            expected["request_id"] = received["request_id"]
            if row.get("attempt") == 1:
                if not repair_error or not prompt or received["request_id"] != prompt["request_id"]:
                    raise ModelFailure("AUDIT_REPAIR_UNBOUND")
                expected["repair"] = {"error": repair_error, "instruction": "Return corrected JSON for this exact unchanged request."}
            elif row.get("attempt") != 0 or received["request_id"] in used_requests or repair_error:
                raise ModelFailure("AUDIT_DUPLICATE_REQUEST")
            if received != expected:
                raise ModelFailure("AUDIT_PROMPT_NOT_PLAYER_VISIBLE_PROJECTION")
            used_requests.add(received["request_id"])
            prompt = received
            response_pending = True
            calls += 1
            if row.get("call_index") != calls:
                raise ModelFailure("AUDIT_CALL_COUNT")
        elif event == "model_response":
            if not response_pending or row.get("session_id") != session or row.get("model") != DEFAULT_MODEL or row.get("request_id") != prompt["request_id"]:
                raise ModelFailure("AUDIT_RESPONSE_UNBOUND")
            responses += 1
            usage.add(row["usage"], row["wall_ms"])
            response_pending = False
            if interactive and index + 1 < len(rows) and rows[index + 1].get("event") == "decision_cancelled":
                continue  # A paused in-flight reply is audited but never parsed/applied.
            try:
                response = parse_response(row["text"], prompt, legal["actions"])
                if obs.get("decision_kind") != "combat" and len(response["actions"]) != 1:
                    raise ModelFailure("RESPONSE_NONCOMBAT_BATCH")
            except ModelFailure as exc:
                if repair_error or str(exc) == "STALE_MODEL_RESPONSE":
                    raise
                repair_error = str(exc)
                continue
            repair_error = None
            candidates = {a["action_id"]: a for a in legal["actions"]}
            plan = [deepcopy(candidates[a]) for a in response["actions"]]
            previous = deepcopy(obs)
            boundary = plan_boundary(obs)
            if response["run_memory"] is not None:
                memory = deepcopy(response["run_memory"])
                memory_updates += 1
        elif event == "format_repair":
            repairs += 1
            if row.get("reason") != repair_error or row.get("request_id") != prompt["request_id"]:
                raise ModelFailure("AUDIT_REPAIR_REASON")
        elif event == "plan_discard":
            discards += 1
            reason = row.get("reason")
            if not plan or row.get("count") != len(plan):
                raise ModelFailure("AUDIT_EMPTY_PLAN_DISCARD")
            still_legal = any(a["type"] == plan[0]["type"] and a["payload"] == plan[0]["payload"] for a in legal["actions"])
            if reason == "DECISION_BOUNDARY_CHANGED":
                valid = boundary != plan_boundary(obs)
            elif reason == "PLANNED_ACTION_NO_LONGER_LEGAL":
                valid = not still_legal
            elif reason == "END_TURN":
                valid = steps > 0 and current.get("action_results", [{}])[0].get("type") == "end_turn"
            else:
                valid = False
            if not valid:
                raise ModelFailure("AUDIT_FALSE_PLAN_DISCARD")
            plan = []
        elif event == "action_selected":
            if not plan or action_pending or response_pending or boundary != plan_boundary(obs):
                raise ModelFailure("AUDIT_ACTION_WITHOUT_MODEL_PLAN")
            action = row["action"]
            expected = plan.pop(0)
            if (row.get("identity") != list(decision_identity(current)) or action not in legal["actions"]
                    or action["type"] != expected["type"] or action["payload"] != expected["payload"]):
                raise ModelFailure("AUDIT_ACTION_DIFFERS_FROM_MODEL")
            action_pending = action
        elif event == "native_step":
            after = by_index.get(row.get("after_transition"))
            if (not action_pending or not after or row.get("before_transition") != current["transition_index"]
                    or after["transition_index"] != current["transition_index"] + 1
                    or row.get("action") != action_pending or row.get("action_results") != after.get("action_results")
                    or row.get("transition_chain_hash") != after.get("hashes", {}).get("chain_hash")):
                raise ModelFailure("AUDIT_NATIVE_STEP_UNBOUND")
            result = after["action_results"][0]
            if result.get("requested_action_id") != action_pending["action_id"]:
                raise ModelFailure("AUDIT_NATIVE_ACTION_MISMATCH")
            current, action_pending = after, None
            steps += 1
        else:
            raise ModelFailure("AUDIT_FAILURE_OR_UNKNOWN_EVENT")
    if (not rows or response_pending or chat_pending or action_pending or repair_error or not calls
            or chain != driver.get("model_audit_chain_hash") or calls != responses
            or calls != driver.get("model_calls") or steps != driver.get("native_action_count")
            or current != transitions[-1]):
        raise ModelFailure("AUDIT_INCOMPLETE")
    summary = {"usage": usage.document(), "session_count": len(used_sessions), "repair_count": repairs,
               "plan_discard_count": discards, "memory_update_count": memory_updates, "final_memory_hash": sha256_document(memory)}
    if "model_summary" in driver and driver["model_summary"] != summary:
        raise ModelFailure("AUDIT_MODEL_SUMMARY_MISMATCH")
    return {"valid": True, "model_calls": calls, "native_actions": steps, "final_hash": chain, "summary": summary}


def verify_h2_run(run_dir: Path) -> dict:
    mode = _object(run_dir / "episode-report.json").get("mode")
    if mode not in {"model", "model_full"}:
        raise ModelFailure("NOT_AN_H2_RUN")
    episode = _verify_episode(run_dir, mode)
    failures = list(episode["failures"])
    audit = None
    try:
        audit = verify_model_audit(run_dir, episode["transitions"], episode["driver"])
        backend = _object(run_dir / "model-backend.json")
        if backend.get("model") != DEFAULT_MODEL or not all(backend.get(k) is True for k in
                ("catalog_present", "connected", "tools_denied", "isolated_config", "plugins_disabled")):
            failures.append("backend_boundary")
    except Exception as exc:
        failures.append(str(exc) if isinstance(exc, ModelFailure) else type(exc).__name__)
    if mode == "model_full":
        config = _object(run_dir / "config.json")
        limits = episode["driver"].get("limits", {})
        if (limits.get("model_calls") != config.get("max_model_calls")
                or limits.get("native_actions") != config.get("max_episode_decisions")
                or episode["driver"].get("model_calls", 0) > config.get("max_model_calls", 0)
                or episode["driver"].get("native_action_count", 0) > config.get("max_episode_decisions", 0)):
            failures.append("model_budget_binding")
        if episode["driver"].get("model_summary") is None:
            failures.append("missing_model_summary")
    return {"schema_version": "sts-h2c-verification.v1" if mode == "model_full" else "sts-h2b-verification.v1", "valid": not failures,
            "failures": failures, "h1_checks": episode["checks"], "model_audit": audit,
            "model": DEFAULT_MODEL, "policy_mode": episode["driver"].get("policy_mode"),
            "outcome": episode["driver"].get("outcome")}
