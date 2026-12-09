"""Offline verification of closed MCP v2 sessions against explicit H1 live runs."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from .canonical import atomic_write_json, sha256_document, strict_json_loads
from .h1b_verify import (FORBIDDEN_PUBLIC_KEYS, _combat_completion_event_matches,
                         _contains_key, _proof_matches)
from .legal_actions import (ActionValidationFailure, build_legal_actions,
                            resolve_planned_action, validate_action_submission)
from .mcp_audit import source_hashes, transition_reference
from .observation import StateNormalizer
from .replay_verify import verify_offline_replay
from .transition import make_snapshot


class McpVerificationFailure(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise McpVerificationFailure(message)


def read_object(path):
    value = strict_json_loads(path.read_text(encoding="utf-8"))
    require(isinstance(value, dict), "INVALID_JSON_OBJECT")
    return value


def read_rows(path):
    if not path.exists():
        return []
    rows = [strict_json_loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    require(all(isinstance(row, dict) for row in rows), "INVALID_JSONL")
    return rows


def without(document, field):
    return {key: value for key, value in document.items() if key != field}


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().upper() if path.exists() else None


def load_native_run(directory):
    paths = [directory / name for name in ("environment.json", "raw-states.jsonl", "transitions.jsonl", "actions.jsonl")]
    fingerprints = {path: file_hash(path) for path in paths}
    replay = verify_offline_replay(directory)
    environment = read_object(paths[0])
    require(environment.get("mode") == "steam_live" and environment.get("non_benchmark") is True,
            "NOT_A_STEAM_LIVE_RUN")
    current_sources = source_hashes()
    recorded_sources = environment.get("harness_files", {})
    # Native normalization/proof code must match the actual launched sidecar.
    native_files = ("action_verify.py", "canonical.py", "legal_actions.py", "live_runtime.py",
                    "observation.py", "replay_checkpoint.py", "runtime.py", "transition.py")
    require(all(recorded_sources.get(f"src/sts_harness/{name}") == current_sources[name]
                for name in native_files), "NATIVE_SOURCE_MISMATCH_RESTART_REQUIRED")
    transitions = read_rows(paths[2])
    require(bool(transitions), "NO_NATIVE_TRANSITIONS")
    first = transitions[0]["observation"]
    episode, native_id = first["episode_id"], first["native_session_id"]
    normalizer = StateNormalizer(episode, native_id)
    was_in_game, run_number = False, 0
    snapshots, legal_snapshots = {}, {}
    for row in read_rows(paths[1]):
        raw, seq = row["raw"], row["state_seq"]
        in_game = raw.get("in_game") is True if "in_game" in raw else was_in_game
        if in_game and not was_in_game:
            run_number += 1
            normalizer = StateNormalizer(episode, native_id)
            normalizer.identities.run_id = f"run_live_{native_id}_{run_number}"
        was_in_game = in_game
        observation = normalizer.normalize(raw, seq)
        legal = build_legal_actions(raw, observation)
        snapshots[seq] = make_snapshot(state_seq=seq, raw=raw, observation=observation, legal_actions=legal.document)
        legal_snapshots[seq] = legal
    by_hash = {}
    for transition in transitions:
        rebuilt = snapshots[transition["state_seq"]]
        require(rebuilt.observation == transition["observation"] and rebuilt.legal_actions == transition["legal_actions"],
                "NATIVE_PUBLIC_RECONSTRUCTION_MISMATCH")
        require(not _contains_key(transition, FORBIDDEN_PUBLIC_KEYS), "HIDDEN_STATE_IN_PUBLIC_TRACE")
        by_hash[transition["hashes"]["transition_hash"]] = transition
    audits = read_rows(paths[3])
    return {"environment": environment, "native_session_id": native_id, "replay": replay,
            "snapshots": snapshots, "legal": legal_snapshots, "by_hash": by_hash,
            "actions": audits, "fingerprints": fingerprints}


def resolve_reference(reference, runs):
    require(isinstance(reference, dict), "MISSING_TRANSITION_REFERENCE")
    run = runs.get(reference.get("native_session_id"))
    require(run is not None, "MISSING_EXPLICIT_NATIVE_RUN")
    transition = run["by_hash"].get(reference.get("hashes", {}).get("transition_hash"))
    require(transition is not None and transition_reference(transition) == reference, "TRANSITION_CORRELATION_MISMATCH")
    return run, transition


def verify_batch(intent, correlation, runs):
    run, before = resolve_reference(intent.get("before"), runs)
    result_run, after = resolve_reference(correlation.get("response"), runs)
    require(result_run is run, "ACTION_CHANGED_NATIVE_SESSION")
    params = intent["params"]
    observation, legal = before["observation"], before["legal_actions"]
    expected = {"episode_id": observation["episode_id"], "native_session_id": observation["native_session_id"],
                "run_id": observation["run_id"], "expected_decision_id": observation["decision_id"],
                "expected_observation_hash": observation["observation_hash"],
                "expected_legal_actions_hash": legal["legal_actions_hash"]}
    require(all(params.get(key) == value for key, value in expected.items()), "H1_REQUEST_PRECONDITION_MISMATCH")
    require(params.get("stop_on_failure") is True, "H1_REQUEST_NOT_FAIL_CLOSED")
    batch = after.get("submitted_batch") or {}
    require(batch.get("request_id") == params["request_id"] == correlation.get("request_id")
            and batch.get("actions") == params["actions"] and batch.get("stop_on_failure") is True,
            "H1_BATCH_REQUEST_MISMATCH")
    require(after.get("pre_hashes") == {key: before["hashes"][key]
            for key in ("raw_export_hash", "observation_hash", "legal_actions_hash")}, "ACTION_PRESTATE_MISMATCH")
    results = after.get("action_results", [])
    require(correlation.get("action_results_sha256") == sha256_document(results), "H1_RESULT_HASH_MISMATCH")
    audits = [row for row in run["actions"] if row.get("batch_id") == batch.get("batch_id")]
    require(0 < len(results) == len(audits) <= len(params["actions"]), "NATIVE_ACTION_AUDIT_INCOMPLETE")
    counts = Counter()
    current_seq = before["state_seq"]
    for index, (audit, result) in enumerate(zip(audits, results)):
        require(audit.get("action_index") == index and audit.get("result") == result
                and audit.get("submission") == params["actions"][index]
                and audit.get("status") == result.get("status")
                and result.get("requested_action_id") == params["actions"][index].get("action_id"), "NATIVE_ACTION_AUDIT_MISMATCH")
        pre_seq, post_seq = audit.get("state_seq"), audit.get("post_state_seq")
        submission = audit["submission"]
        require(pre_seq in run["legal"] and pre_seq == current_seq, "MISSING_ACTION_PRESTATE")
        require(audit.get("decision_id") == run["snapshots"][pre_seq].observation["decision_id"], "ACTION_DECISION_MISMATCH")
        resolver = validate_action_submission if index == 0 else resolve_planned_action
        try:
            native = resolver(submission, run["legal"][pre_seq])
        except ActionValidationFailure:
            require(result.get("status") == "rejected" and result.get("code") == "ACTION_NOT_LEGAL"
                    and result.get("native_accepted") is False and result.get("verified") is False
                    and index == len(results) - 1, "INVALID_REJECTED_ACTION")
            counts["rejected"] += 1
            continue
        require(result.get("status") == "accepted" and result.get("verified") is True
                and result.get("native_accepted") is True and result.get("code") == "ACTION_VERIFIED", "UNVERIFIED_NATIVE_ACTION")
        require(post_seq in run["snapshots"] and pre_seq < post_seq <= after["state_seq"]
                and native.command == audit.get("native_command")
                and native.action_id == result.get("resolved_action_id") == audit.get("resolved_action_id")
                and native.selector == result.get("selector")
                and result.get("native_command_hash") == sha256_document({"schema_version": "sts-native-command-hash.v1",
                                                                         "command": native.command}),
                "NATIVE_ACTION_RESOLUTION_MISMATCH")
        require(not native.command.lower().startswith(("key ", "click ", "wait ")), "FORBIDDEN_NATIVE_COMMAND")
        require(_proof_matches(native=native, before=run["snapshots"][pre_seq], after=run["snapshots"][post_seq],
                               recorded_proof=result.get("proof"), snapshots=run["snapshots"]),
                "NATIVE_ACTION_PROOF_MISMATCH")
        counts["verified"] += 1
        current_seq = post_seq
    require(current_seq == after["state_seq"], "ACTION_POSTSTATE_MISMATCH")
    combat = any(_combat_completion_event_matches(before["observation"], after["observation"], event)
                 for event in after.get("events", []))
    noncombat = before["observation"].get("combat") is None and counts["verified"] > 0
    return counts, combat, noncombat


def verify_mcp_session(session_dir: Path, run_dirs: list[Path]) -> dict:
    result = {"schema_version": "sts-mcp-verification.v1", "valid": False, "failures": [],
              "policy_label": "human_supervised", "manual_acceptance": "pending"}
    try:
        result.update(_verify_session(session_dir.resolve(), run_dirs))
        result["valid"] = True
    except Exception as exc:
        result["failures"] = [str(exc) if isinstance(exc, McpVerificationFailure) else type(exc).__name__]
    return result


def _verify_session(directory, run_dirs):
    paths = [directory / name for name in ("session.json", "mcp-events.jsonl", "h1-requests.jsonl")]
    inputs = {path: file_hash(path) for path in paths}
    session = read_object(paths[0])
    require(session.get("schema_version") == "sts-mcp-session.v2", "UNSUPPORTED_MCP_AUDIT_VERSION")
    require(session.get("session_hash") == sha256_document(without(session, "session_hash")), "SESSION_HASH_MISMATCH")
    require(session.get("closed") is True, "SESSION_NOT_CLOSED")
    require(session.get("policy_label") == "human_supervised", "INCORRECT_POLICY_LABEL")
    require(session.get("sources") == source_hashes(), "MCP_SOURCE_MISMATCH")
    events, requests = read_rows(paths[1]), read_rows(paths[2])
    require(len(events) == session.get("event_count") and bool(events), "EVENT_LOG_INCOMPLETE")
    require(len(requests) == session.get("request_count"), "REQUEST_LOG_INCOMPLETE")
    request_map, request_hashes = {}, []
    for index, request in enumerate(requests):
        require(request.get("schema_version") == "sts-mcp-h1-request.v1" and request.get("request_index") == index,
                "REQUEST_ORDER_MISMATCH")
        require(request.get("request_hash") == sha256_document(without(request, "request_hash")), "REQUEST_HASH_MISMATCH")
        request_id = request.get("params", {}).get("request_id")
        require(isinstance(request_id, str) and request_id.startswith(session["mcp_session_id"] + ":")
                and request_id not in request_map, "DUPLICATE_OR_FOREIGN_H1_REQUEST")
        request_map[request_id] = request
        request_hashes.append(request["request_hash"])
        require(not _contains_key(request, FORBIDDEN_PUBLIC_KEYS), "HIDDEN_STATE_IN_MCP_REQUEST")
    require(session.get("requests_hash") == sha256_document(request_hashes), "REQUEST_SET_MISMATCH")
    runs = {}
    for path in run_dirs:
        run = load_native_run(path.resolve())
        require(run["native_session_id"] not in runs, "DUPLICATE_NATIVE_RUN")
        runs[run["native_session_id"]] = run
        inputs.update(run["fingerprints"])
    attachments = session.get("attachments", [])
    for run in runs.values():
        matching = [item for item in attachments if item.get("native_session_id") == run["native_session_id"]
                    and item.get("environment_fingerprint_id") == run["environment"]["environment_fingerprint_id"]]
        require(bool(matching) and all(item.get("sidecar", {}).get("mode") == "live"
                and item.get("bridge") and str(item.get("live_link_sha256", "")).startswith("sha256:")
                for item in matching), "ATTACHMENT_METADATA_MISMATCH")
        bridge = next(iter(run["by_hash"].values()))["observation"].get("bridge")
        require(all(item["bridge"] == bridge for item in matching), "BRIDGE_VERSION_MISMATCH")
    control = {"state": "observing", "bound_run_id": None, "generation": 0}
    previous, seen, counts, tools = None, set(), Counter(), Counter()
    coverage = dict.fromkeys(("combat", "noncombat", "paused_submit_rejected", "stale_generation_rejected",
                             "resumed_action", "release", "automatic_revoke", "disconnect"), False)
    resumed_generations = set()
    for index, event in enumerate(events):
        require(event.get("schema_version") == "sts-mcp-event.v2" and event.get("event_index") == index
                and event.get("mcp_session_id") == session["mcp_session_id"], "EVENT_IDENTITY_MISMATCH")
        require(event.get("previous_event_hash") == previous
                and event.get("event_hash") == sha256_document(without(event, "event_hash")), "EVENT_CHAIN_MISMATCH")
        require(not _contains_key(event, FORBIDDEN_PUBLIC_KEYS), "HIDDEN_STATE_IN_MCP_EVENT")
        previous = event["event_hash"]
        before, after = event.get("control_before"), event.get("control_after")
        require(before == control and isinstance(after, dict), "CONTROL_CONTINUITY_MISMATCH")
        require(set(after) == {"state", "generation", "bound_run_id"}
                and type(after["generation"]) is int and after["generation"] >= 0, "INVALID_CONTROL_DOCUMENT")
        kind, tool, error = event.get("event_type"), event.get("tool"), event.get("error_code")
        require(kind in {"tool_call", "authority_monitor", "session_closed"}, "UNKNOWN_EVENT_TYPE")
        require(event.get("result") == ("error" if error else "ok"), "EVENT_RESULT_MISMATCH")
        if before != after:
            require(after.get("generation") == before["generation"] + 1, "CONTROL_GENERATION_MISMATCH")
            if after.get("state") == "controlling":
                require(tool == "sts_take_control" and not error
                        and after.get("bound_run_id") == event.get("identity", {}).get("run_id"), "INVALID_CONTROL_GRANT")
                if before["state"] == "paused":
                    resumed_generations.add(after["generation"])
            elif after.get("state") == "paused":
                require(tool in {"sts_pause", "sts_submit_actions"} and before["state"] == "controlling"
                        and before["bound_run_id"] == after.get("bound_run_id"), "INVALID_CONTROL_PAUSE")
            else:
                require(after.get("state") == "observing" and after.get("bound_run_id") is None, "INVALID_CONTROL_REVOKE")
                require(kind == "session_closed" or tool == "sts_release" or error
                        or before["bound_run_id"] != event.get("identity", {}).get("run_id"), "UNEXPLAINED_CONTROL_REVOKE")
        if kind == "tool_call":
            tools[str(tool)] += 1
        correlation = event.get("h1_correlation")
        if correlation is not None:
            require(tool == "sts_submit_actions" and event.get("h1_method") == "env.step", "UNEXPECTED_H1_MUTATION")
            request_id = correlation.get("request_id")
            require(request_id in request_map and request_id not in seen, "MISSING_OR_REUSED_H1_REQUEST")
            seen.add(request_id)
            intent = request_map[request_id]
            require(intent["request_hash"] == correlation.get("request_hash")
                    and intent.get("mcp_request_id") == event.get("mcp_request_id")
                    and intent.get("argument_sha256") == event.get("argument_sha256")
                    and intent.get("control") == before and before["state"] == "controlling"
                    and before["bound_run_id"] == intent.get("params", {}).get("run_id"), "H1_REQUEST_CORRELATION_MISMATCH")
            require(correlation.get("response") is not None, "UNRESOLVED_H1_REQUEST")
            require(correlation["response"] == event.get("transition"), "REPORTED_H1_RESULT_MISMATCH")
            native_counts, combat, noncombat = verify_batch(intent, correlation, runs)
            counts.update(native_counts)
            coverage["combat"] |= combat
            coverage["noncombat"] |= noncombat
            coverage["resumed_action"] |= before["generation"] in resumed_generations and native_counts["verified"] > 0
        else:
            require(not (tool == "sts_submit_actions" and not error), "UNAUDITED_H1_MUTATION")
        if event.get("transition") is not None:
            _, transition = resolve_reference(event["transition"], runs)
            observation = transition["observation"]
            identity = {key: observation.get(key) for key in ("native_session_id", "run_id", "room_id", "decision_id", "state_seq")}
            if not isinstance(observation.get("run"), dict):
                identity["run_id"] = None
            require(event.get("identity") == identity, "MCP_IDENTITY_MISMATCH")
            if after["state"] in {"controlling", "paused"}:
                require(after["bound_run_id"] == identity["run_id"], "STALE_CONTROL_BINDING")
        coverage["paused_submit_rejected"] |= tool == "sts_submit_actions" and error == "CONTROL_PAUSED"
        coverage["stale_generation_rejected"] |= tool == "sts_submit_actions" and error == "STALE_CONTROL_GENERATION"
        coverage["release"] |= tool == "sts_release" and not error and before["bound_run_id"] is not None
        coverage["automatic_revoke"] |= kind == "authority_monitor" and before["bound_run_id"] is not None and after["state"] == "observing"
        if kind == "session_closed":
            require(index == len(events) - 1 and after["state"] == "observing", "INVALID_SESSION_CLOSE")
            coverage["disconnect"] = True
        control = after
    require(coverage["disconnect"] and previous == session.get("final_event_hash"), "SESSION_CLOSE_INCOMPLETE")
    require(seen == set(request_map), "ORPHANED_H1_REQUEST")
    native_requests = {transition.get("submitted_batch", {}).get("request_id")
                       for run in runs.values() for transition in run["by_hash"].values()
                       if isinstance(transition.get("submitted_batch"), dict)}
    owned_requests = {request for request in native_requests if isinstance(request, str)
                      and request.startswith(session["mcp_session_id"] + ":")}
    require(owned_requests <= set(request_map), "UNRECORDED_NATIVE_REQUEST")
    require(all(file_hash(path) == value for path, value in inputs.items()), "EVIDENCE_CHANGED_DURING_VERIFICATION")
    return {"mcp_session_id": session["mcp_session_id"], "event_count": len(events), "native_request_count": len(requests),
            "native_action_counts": dict(counts), "tools": dict(tools), "acceptance_coverage": coverage,
            "final_event_hash": previous, "source_hashes_match": True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session-dir", required=True, type=Path)
    parser.add_argument("--run-dir", action="append", default=[], type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    result = verify_mcp_session(args.session_dir, args.run_dir)
    if args.output:
        if args.output.exists():
            parser.error("output already exists; use a new explicit report path")
        atomic_write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
