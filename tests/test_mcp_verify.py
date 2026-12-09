from __future__ import annotations

import io
import json
import threading
import time
from copy import deepcopy

import pytest

from sts_harness.canonical import atomic_write_json, sha256_document
from sts_harness.live_runtime import LiveRuntime
from sts_harness.mcp_audit import source_hashes, transition_reference
from sts_harness.mcp_server import LiveAdapter, StdioMcpServer
from sts_harness.mcp_verify import verify_mcp_session
from sts_harness.observation import BRIDGE_PROTOCOL_VERSION, BRIDGE_VERSION
from sts_harness.server import H1RpcServer
from sts_harness.transition import compute_chain_hash, compute_transition_hash

from test_action_verify import neow_selection_states
from test_mcp_server import call_tool, error_code, ok_payload


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_rows(path, values):
    path.write_text("".join(json.dumps(value, ensure_ascii=False) + "\n" for value in values), encoding="utf-8")


def reseal_session(directory):
    session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    events = rows(directory / "mcp-events.jsonl")
    prior = None
    for index, event in enumerate(events):
        event.update(event_index=index, previous_event_hash=prior)
        event.pop("event_hash", None)
        event["event_hash"] = sha256_document(event)
        prior = event["event_hash"]
    write_rows(directory / "mcp-events.jsonl", events)
    request_path = directory / "h1-requests.jsonl"
    requests = rows(request_path) if request_path.exists() else []
    session.update(event_count=len(events), final_event_hash=prior, request_count=len(requests),
                   requests_hash=sha256_document([r["request_hash"] for r in requests]))
    session.pop("session_hash", None)
    session["session_hash"] = sha256_document(session)
    atomic_write_json(directory / "session.json", session)


@pytest.fixture
def live_fixture(tmp_path, request):
    """Real framed RPC and real native runtime; only the game command sink is simulated."""
    run_dir = tmp_path / "native"
    environment = {"schema_version": "sts-steam-live-environment.v1", "mode": "steam_live", "non_benchmark": True,
                   "harness_files": {f"src/sts_harness/{key}": value for key, value in source_hashes().items()}}
    environment["environment_fingerprint_id"] = sha256_document(environment)
    atomic_write_json(run_dir / "environment.json", environment)
    before, after = neow_selection_states()
    if hasattr(request, "param"):
        character, ascension = request.param
        for raw in (before, after):
            raw["game_state"].update({"class": character, "ascension_level": ascension})
    before["bridge_version"] = after["bridge_version"] = BRIDGE_VERSION
    commands = []
    def sink(command):
        commands.append(command)
        runtime.ingest_bridge_document(deepcopy(after))
    runtime = LiveRuntime(run_dir=run_dir, episode_id="ep_live_test", native_session_id="native_test",
                          environment_fingerprint_id=environment["environment_fingerprint_id"],
                          controller_nonce="fixture_nonce_0123456789012345678901234567", command_sink=sink,
                          state_timeout_seconds=0.5)
    menu = {"bridge_version": BRIDGE_VERSION, "protocol_version": BRIDGE_PROTOCOL_VERSION,
            "in_game": False, "ready_for_command": True, "available_commands": ["start", "state"]}
    runtime.ingest_bridge_document(menu)
    runtime.ingest_bridge_document(before)
    rpc = H1RpcServer(runtime, run_dir / "sidecar.json", "fixture_nonce_0123456789012345678901234567")
    rpc.start()
    adapter = LiveAdapter(tmp_path, link_loader=lambda: {
        "schema_version": "sts-steam-live-link.v1", "descriptor": str(run_dir / "sidecar.json"), "game_pid": 4242},
        alive_checker=lambda link: True)
    server = StdioMcpServer(adapter)
    try:
        yield server, runtime, commands, run_dir, menu
    finally:
        adapter.close()
        rpc.close()


def current_args(server, generation=None):
    observed = ok_payload(call_tool(server, "sts_observe"))
    observation, legal = observed["observation"], observed["legal_actions"]
    return {"decision_id": observation["decision_id"], "expected_observation_hash": observation["observation_hash"],
            "expected_legal_actions_hash": legal["legal_actions_hash"],
            "control_generation": observed["control_generation"] if generation is None else generation,
            "actions": [legal["actions"][0]["action_id"]]}


def recorded_action(live_fixture):
    server, _, commands, run_dir, _ = live_fixture
    ok_payload(call_tool(server, "sts_take_control"))
    reply = ok_payload(call_tool(server, "sts_submit_actions", current_args(server), request_id=42))
    assert reply["transition"]["action_results"][0]["verified"] is True
    assert commands == ["choose 0"]  # No state polling to await a reward that needs another decision.
    server.adapter.close()
    return server.adapter.audit_dir, run_dir


def test_real_rpc_neow_action_audit_rebuilds_from_native_states(live_fixture):
    directory, run_dir = recorded_action(live_fixture)
    result = verify_mcp_session(directory, [run_dir])
    assert result["valid"], result
    assert result["native_action_counts"] == {"verified": 1}


@pytest.mark.parametrize("live_fixture", [
    (character, ascension) for character in ("IRONCLAD", "THE_SILENT", "DEFECT", "WATCHER")
    for ascension in (0, 20)
], indirect=True)
def test_expanded_scope_real_rpc_takeover_and_independent_audit(live_fixture):
    directory, run_dir = recorded_action(live_fixture)
    result = verify_mcp_session(directory, [run_dir])
    assert result["valid"], result
    assert result["native_action_counts"] == {"verified": 1}
    assert result["acceptance_coverage"]["noncombat"] is True
    assert result["manual_acceptance"] == "pending"
    session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
    assert session["attachments"][0]["bridge"]
    for path in directory.glob("*.json*"):
        text = path.read_text(encoding="utf-8")
        assert "fixture_nonce" not in text and "controller_nonce" not in text and "sidecar.json" not in text


def test_pause_resume_release_and_background_run_revoke(live_fixture):
    server, runtime, commands, run_dir, menu = live_fixture
    adapter = server.adapter
    assert error_code(call_tool(server, "sts_submit_actions", current_args(server))) == "CONTROL_NOT_GRANTED"
    grant = ok_payload(call_tool(server, "sts_take_control"))
    old = grant["control"]["generation"]
    paused = ok_payload(call_tool(server, "sts_pause"))
    assert not paused["idempotent"]
    again = ok_payload(call_tool(server, "sts_pause"))
    assert again["idempotent"] and again["control"] == paused["control"]
    assert error_code(call_tool(server, "sts_submit_actions", current_args(server))) == "CONTROL_PAUSED"
    ok_payload(call_tool(server, "sts_take_control"))
    assert error_code(call_tool(server, "sts_submit_actions", current_args(server, old))) == "STALE_CONTROL_GENERATION"
    ok_payload(call_tool(server, "sts_submit_actions", current_args(server)))
    ok_payload(call_tool(server, "sts_release"))
    assert ok_payload(call_tool(server, "sts_release"))["idempotent"]
    assert error_code(call_tool(server, "sts_submit_actions", current_args(server))) == "CONTROL_NOT_GRANTED"
    ok_payload(call_tool(server, "sts_take_control"))
    adapter.start_monitor(interval=0.01)
    runtime.ingest_bridge_document(menu)
    deadline = time.monotonic() + 2
    # No client call drives this change: the background observer must revoke.
    while adapter._control_document()["state"] != "observing" and time.monotonic() < deadline:
        threading.Event().wait(0.01)
    assert adapter._control_document()["state"] == "observing"
    server.stdin, server.stdout = io.StringIO(), io.StringIO()
    assert server.serve() == 0
    assert not adapter._monitor_thread.is_alive()
    assert runtime.dispatch("ping", {}) == {"ok": True}
    assert (run_dir / "sidecar.json").exists()
    assert commands == ["choose 0"]
    result = verify_mcp_session(adapter.audit_dir, [run_dir])
    assert result["valid"], result
    assert all(result["acceptance_coverage"][name] for name in
               ("paused_submit_rejected", "stale_generation_rejected", "resumed_action", "release", "automatic_revoke", "disconnect"))


@pytest.mark.parametrize("tamper, expected", [
    ("event", "EVENT_CHAIN_MISMATCH"), ("orphan", "ORPHANED_H1_REQUEST"),
    ("command", "NATIVE_ACTION_RESOLUTION_MISMATCH"), ("sources", "MCP_SOURCE_MISMATCH"),
    ("removed_request_and_event", "UNRECORDED_NATIVE_REQUEST"),
])
def test_audit_rejects_tampering_and_missing_correlations(live_fixture, tamper, expected):
    directory, run_dir = recorded_action(live_fixture)
    if tamper in {"event", "orphan", "removed_request_and_event"}:
        events = rows(directory / "mcp-events.jsonl")
        if tamper == "event":
            events[0]["elapsed_ms"] += 1
        else:
            events = [e for e in events if e.get("tool") != "sts_submit_actions"]
        write_rows(directory / "mcp-events.jsonl", events)
        if tamper == "removed_request_and_event":
            write_rows(directory / "h1-requests.jsonl", [])
    elif tamper == "command":
        actions = rows(run_dir / "actions.jsonl")
        actions[0]["native_command"] = "choose 1"
        write_rows(run_dir / "actions.jsonl", actions)
    else:
        session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        session["sources"]["runtime.py"] = "different"
        atomic_write_json(directory / "session.json", session)
    if tamper in {"orphan", "sources", "removed_request_and_event"}:
        reseal_session(directory)
    result = verify_mcp_session(directory, [run_dir])
    assert not result["valid"] and expected in result["failures"], result


def test_resealed_native_proof_still_must_recompute(live_fixture):
    directory, run_dir = recorded_action(live_fixture)
    transitions = rows(run_dir / "transitions.jsonl")
    after = transitions[-1]
    after["action_results"][0]["proof"]["neow_selection_mode"] = "remove"
    after["hashes"]["transition_hash"] = compute_transition_hash(after)
    after["hashes"]["chain_hash"] = compute_chain_hash(after["hashes"]["previous_chain_hash"], after["hashes"]["transition_hash"])
    write_rows(run_dir / "transitions.jsonl", transitions)
    actions = rows(run_dir / "actions.jsonl")
    actions[0]["result"] = after["action_results"][0]
    write_rows(run_dir / "actions.jsonl", actions)
    events = rows(directory / "mcp-events.jsonl")
    for event in events:
        if event.get("transition", {}).get("state_seq") == after["state_seq"]:
            event["transition"] = transition_reference(after)
        if event.get("h1_correlation"):
            event["h1_correlation"].update(response=transition_reference(after),
                action_results_sha256=sha256_document(after["action_results"]))
    write_rows(directory / "mcp-events.jsonl", events)
    reseal_session(directory)
    result = verify_mcp_session(directory, [run_dir])
    assert result["failures"] == ["NATIVE_ACTION_PROOF_MISMATCH"]


def test_unknown_native_result_is_a_durable_failure_not_retried(live_fixture):
    server, _, commands, run_dir, _ = live_fixture
    ok_payload(call_tool(server, "sts_take_control"))
    client = server.adapter._client
    original = client.invoke
    def lost_reply(method, params=None, *, mutating=False):
        result = original(method, params, mutating=mutating)
        if method == "env.step":
            raise OSError("simulated lost reply")
        return result
    client.invoke = lost_reply
    assert error_code(call_tool(server, "sts_submit_actions", current_args(server))) == "NATIVE_ACTION_OUTCOME_UNKNOWN"
    assert server.adapter._control_document()["state"] == "observing"
    assert error_code(call_tool(server, "sts_take_control")) == "NATIVE_ACTION_OUTCOME_UNKNOWN"
    server.adapter.close()
    result = verify_mcp_session(server.adapter.audit_dir, [run_dir])
    assert result["failures"] == ["UNRESOLVED_H1_REQUEST"]
    assert commands == ["choose 0"]


def test_inflight_step_finishes_before_pause_ack_and_no_later_submission(live_fixture):
    server, runtime, commands, run_dir, _ = live_fixture
    ok_payload(call_tool(server, "sts_take_control"))
    arguments = current_args(server)
    entered, finish = threading.Event(), threading.Event()
    old_sink = runtime._command_sink
    def blocked_sink(command):
        entered.set()
        assert finish.wait(2)
        old_sink(command)
    runtime._command_sink = blocked_sink
    replies = {}
    step = threading.Thread(target=lambda: replies.update(step=call_tool(server, "sts_submit_actions", arguments)))
    pause = threading.Thread(target=lambda: replies.update(pause=call_tool(server, "sts_pause")))
    step.start()
    assert entered.wait(2)
    pause.start()
    assert "pause" not in replies
    finish.set()
    step.join(3)
    pause.join(3)
    assert not step.is_alive() and not pause.is_alive()
    assert ok_payload(replies["step"])["transition"]["action_results"][0]["verified"]
    assert ok_payload(replies["pause"])["control"]["state"] == "paused"
    assert error_code(call_tool(server, "sts_submit_actions", current_args(server))) == "CONTROL_PAUSED"
    assert commands == ["choose 0"]
    server.adapter.close()
    assert verify_mcp_session(server.adapter.audit_dir, [run_dir])["valid"]


def test_native_source_changes_require_a_new_launch(live_fixture):
    directory, run_dir = recorded_action(live_fixture)
    environment = json.loads((run_dir / "environment.json").read_text(encoding="utf-8"))
    environment["harness_files"]["src/sts_harness/runtime.py"] = "older-source"
    # Keep the environment self-consistent and update the trace fingerprint so
    # this test reaches the explicit source gate instead of only a hash check.
    environment.pop("environment_fingerprint_id")
    environment["environment_fingerprint_id"] = sha256_document(environment)
    atomic_write_json(run_dir / "environment.json", environment)
    transitions = rows(run_dir / "transitions.jsonl")
    chain = None
    for transition in transitions:
        transition["environment_fingerprint_id"] = environment["environment_fingerprint_id"]
        transition["hashes"]["previous_chain_hash"] = chain
        transition["hashes"]["transition_hash"] = compute_transition_hash(transition)
        chain = compute_chain_hash(chain, transition["hashes"]["transition_hash"])
        transition["hashes"]["chain_hash"] = chain
    write_rows(run_dir / "transitions.jsonl", transitions)
    assert verify_mcp_session(directory, [run_dir])["failures"] == ["NATIVE_SOURCE_MISMATCH_RESTART_REQUIRED"]


def test_old_mcp_logs_and_unclosed_sessions_cannot_be_blessed(tmp_path, live_fixture):
    old = tmp_path / "old"
    atomic_write_json(old / "session.json", {"schema_version": "sts-mcp-session.v1"})
    assert verify_mcp_session(old, [])["failures"] == ["UNSUPPORTED_MCP_AUDIT_VERSION"]
    server, _, _, _, _ = live_fixture
    assert verify_mcp_session(server.adapter.audit_dir, [])["failures"] == ["SESSION_NOT_CLOSED"]
