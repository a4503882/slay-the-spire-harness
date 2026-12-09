import io
import json
import threading
from copy import deepcopy

import pytest

from sts_harness.mcp_server import StdioMcpServer
from test_mcp_server import FakeClient, call_tool, error_code, make_adapter, make_transition, ok_payload


class SequenceClient(FakeClient):
    def __init__(self, *, blocked=False, unverified=False):
        super().__init__(make_transition(actions=[{"action_id": "first", "type": "choose_option", "payload": {"choice_id": "x"}, "label": "first"}]))
        self.steps = 0
        self.entered = threading.Event()
        self.finish = threading.Event()
        self.blocked, self.unverified = blocked, unverified

    def invoke(self, method, params=None, *, mutating=False):
        if method != "env.step":
            return super().invoke(method, params, mutating=mutating)
        self.calls.append((method, params, mutating))
        self.steps += 1
        if self.blocked and self.steps == 1:
            self.entered.set()
            assert self.finish.wait(4), "test did not release fake native result"
        result = make_transition(decision_id=f"decision_{self.steps+1}", observation_hash=f"sha256:obs{self.steps+1}", legal_hash=f"sha256:legal{self.steps+1}", actions=[{"action_id": "second", "type": "choose_option", "payload": {"choice_id": "y"}, "label": "second"}])
        result["observation"]["state_seq"] = 7 + self.steps
        result["action_results"] = [{"status": "unverified" if self.unverified else "accepted", "verified": not self.unverified}]
        self.transition = result
        return deepcopy(result)


def arguments(generation=1, steps=None, **extra):
    return {"expected_observation_hash": "sha256:obs1", "control_generation": generation,
            "steps": steps or [{"type": "choose_option", "label": "first"}, {"type": "choose_option", "label": "second"}], **extra}


def setup(tmp_path, **kwargs):
    client = SequenceClient(**kwargs)
    server = StdioMcpServer(make_adapter(tmp_path, client), stderr=io.StringIO())
    control = ok_payload(call_tool(server, "sts_take_control"))
    return server, client, control


def test_direct_plan_reuses_take_control_snapshot_and_individual_h1_audit(tmp_path):
    server, client, control = setup(tmp_path)
    assert control["state"]["mode"] == "play"
    assert "observation" not in control  # No duplicate raw document.
    assert control["state"]["data"]["observation"]["observation_hash"] == "sha256:obs1"
    result = ok_payload(call_tool(server, "sts_plan", arguments(), request_id=22))
    assert result["completed"] and result["steps_completed"] == 2 and client.steps == 2
    assert result["state"]["mode"] == "play" and result["state"]["data"]["legal_actions"]
    requests = [json.loads(line) for line in (server.adapter.audit_dir / "h1-requests.jsonl").read_text().splitlines()]
    assert [r["mcp_request_id"] for r in requests] == ["22:native:0", "22:native:1"]
    assert [r["params"]["expected_observation_hash"] for r in requests] == ["sha256:obs1", "sha256:obs2"]
    events = [json.loads(line) for line in (server.adapter.audit_dir / "mcp-events.jsonl").read_text().splitlines()]
    assert sum(e.get("h1_correlation") is not None for e in events) == 2
    assert events[-1]["tool"] == "sts_plan" and events[-1]["h1_correlation"] is None
    assert all(events[i]["control_after"] == events[i+1]["control_before"] for i in range(len(events)-1))


@pytest.mark.parametrize("args,code", [
    (arguments(expected_observation_hash="sha256:unseen"), "STALE_PLAN"),
    (arguments(generation=0), "STALE_CONTROL_GENERATION"),
    (arguments(steps=[{"type": "choose_option"}, {"type": "choose_map_node", "payload": {"node_id": "wrong"}}]), "PLAN_SCHEMA"),
    (arguments(extra=True), "PLAN_SCHEMA"),
])
def test_direct_plan_schema_stale_hash_and_generation_fail_before_native(tmp_path, args, code):
    server, client, _ = setup(tmp_path)
    assert error_code(call_tool(server, "sts_plan", args)) == code
    assert client.steps == 0


def test_no_implicit_observe_or_control_grant_from_direct_plan(tmp_path):
    client = SequenceClient()
    server = StdioMcpServer(make_adapter(tmp_path, client))
    assert error_code(call_tool(server, "sts_plan", arguments(generation=0))) == "OBSERVATION_REQUIRED"
    assert client.calls == []


@pytest.mark.parametrize("tool", ["sts_pause", "sts_release"])
def test_control_tools_interrupt_between_steps_and_pending_mutations_are_rejected(tmp_path, tool):
    server, client, _ = setup(tmp_path, blocked=True)
    results = {}
    first = threading.Thread(target=lambda: results.update(plan=call_tool(server, "sts_plan", arguments(), request_id=31)))
    first.start()
    assert client.entered.wait(2)
    pause = threading.Thread(target=lambda: results.update(control=call_tool(server, tool, request_id=32)))
    pause.start()
    assert server._plan_interrupt.wait(2)
    competing = threading.Thread(target=lambda: results.update(other=call_tool(server, "sts_plan", arguments(), request_id=33)))
    mutation = threading.Thread(target=lambda: results.update(mutation=call_tool(server, "sts_submit_actions", {"decision_id": "decision_1", "expected_observation_hash": "sha256:obs1", "expected_legal_actions_hash": "sha256:legal1", "control_generation": 1, "actions": ["first"]}, request_id=34)))
    competing.start()
    mutation.start()
    client.finish.set()
    for worker in (first, pause, competing, mutation):
        worker.join(4)
        assert not worker.is_alive()
    result = ok_payload(results["plan"])
    assert result["stop_reason"] == "OPERATOR_INTERRUPT" and client.steps == 1
    assert error_code(results["other"]) == error_code(results["mutation"]) == "PLAN_IN_PROGRESS"
    control = ok_payload(results["control"])["control"]
    assert control["state"] == ("paused" if tool == "sts_pause" else "observing") and control["generation"] == 2


def test_unverified_native_result_hard_stops_pauses_and_does_not_retry(tmp_path):
    server, client, _ = setup(tmp_path, unverified=True)
    result = ok_payload(call_tool(server, "sts_plan", arguments()))
    assert result["stop_reason"] == "ACTION_NOT_VERIFIED" and client.steps == 1
    assert result["state"]["data"]["authority"]["may_submit"] is False


def test_direct_play_view_is_self_contained_and_full_context_recovers_without_submission(tmp_path):
    server, client, _ = setup(tmp_path)
    full = ok_payload(call_tool(server, "sts_observe", {"view": "play", "full_context": True}))
    compact = ok_payload(call_tool(server, "sts_observe", {"view": "play"}))
    assert full["state"]["data"]["context"]["mode"] == compact["state"]["data"]["context"]["mode"] == "full"
    assert compact["state"]["data"]["descriptions"]["mode"] == "full"
    assert client.steps == 0


def test_stdio_reader_keeps_processing_control_while_long_plan_is_running(tmp_path):
    server, client, _ = setup(tmp_path, blocked=True)
    messages = [
        {"jsonrpc": "2.0", "id": 51, "method": "tools/call", "params": {"name": "sts_plan", "arguments": arguments()}},
        {"jsonrpc": "2.0", "id": 52, "method": "tools/call", "params": {"name": "sts_pause", "arguments": {}}},
    ]
    def lines():
        yield json.dumps(messages[0]) + "\n"
        assert client.entered.wait(2)
        yield json.dumps(messages[1]) + "\n"
    server.stdin = lines()
    server.stdout = io.StringIO()
    thread = threading.Thread(target=server._serve_loop)
    thread.start()
    assert client.entered.wait(2) and server._plan_interrupt.wait(2)
    client.finish.set()
    thread.join(4)
    assert not thread.is_alive()
    rows = {r["id"]: r for r in map(json.loads, server.stdout.getvalue().splitlines())}
    assert ok_payload(rows[51]["result"])["stop_reason"] == "OPERATOR_INTERRUPT"
    assert ok_payload(rows[52]["result"])["control"]["state"] == "paused"
    assert client.steps == 1


@pytest.mark.parametrize("tool", ["sts_submit_actions", "sts_take_control"])
def test_null_rpc_id_cannot_disable_active_plan_mutation_exclusion(tmp_path, tool):
    server, client, _ = setup(tmp_path, blocked=True)
    results = {}
    first = threading.Thread(target=lambda: results.update(plan=call_tool(server, "sts_plan", arguments(), request_id=None)))
    first.start()
    assert client.entered.wait(2)
    assert server._active_plan is not None and server._active_plan_request_id is None
    competing_args = {} if tool == "sts_take_control" else {"decision_id": "decision_1", "expected_observation_hash": "sha256:obs1", "expected_legal_actions_hash": "sha256:legal1", "control_generation": 1, "actions": ["first"]}
    competing = threading.Thread(target=lambda: results.update(other=call_tool(server, tool, competing_args, request_id=2)))
    competing.start()
    server._plan_interrupt.set()
    client.finish.set()
    first.join(4)
    competing.join(4)
    assert not first.is_alive() and not competing.is_alive()
    assert error_code(results["other"]) == "PLAN_IN_PROGRESS" and client.steps == 1


@pytest.mark.parametrize("params", [[1], "x", 1, None, {}, {"wrong": 51}])
def test_malformed_cancel_notifications_do_not_close_stdio_or_cancel_other_plan(tmp_path, params):
    server, client, _ = setup(tmp_path)
    server.stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}) + "\n" + json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"}) + "\n")
    server.stdout = io.StringIO()
    assert server._serve_loop() == 0
    assert json.loads(server.stdout.getvalue())["result"] == {}
    assert client.steps == 0


def test_valid_cancel_interrupts_matching_null_id_plan_without_changing_authority(tmp_path):
    server, client, _ = setup(tmp_path, blocked=True)
    def lines():
        yield json.dumps({"jsonrpc": "2.0", "id": None, "method": "tools/call", "params": {"name": "sts_plan", "arguments": arguments()}}) + "\n"
        assert client.entered.wait(2)
        yield json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": None}}) + "\n"
        assert server._plan_interrupt.is_set()
    server.stdin, server.stdout = lines(), io.StringIO()
    thread = threading.Thread(target=server._serve_loop)
    thread.start()
    assert client.entered.wait(2) and server._plan_interrupt.wait(2)
    client.finish.set()
    thread.join(4)
    assert not thread.is_alive()
    result = ok_payload(json.loads(server.stdout.getvalue())["result"])
    assert result["stop_reason"] == "OPERATOR_INTERRUPT" and client.steps == 1
    assert server.adapter._control_state == "controlling"
