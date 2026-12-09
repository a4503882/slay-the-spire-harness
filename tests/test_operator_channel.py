from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from sts_harness.operator_channel import Operator, request, serve, wait_result
from sts_harness.operator_plan import PlanExecutor
from test_operator_plan import FakeSession, action, plan, state


@pytest.fixture
def worker(tmp_path):
    threads = []

    def start(session):
        directory = tmp_path / str(len(threads))
        thread = threading.Thread(target=serve, args=(directory, lambda: session), daemon=True)
        thread.start()
        threads.append((directory, thread, session))
        deadline = time.monotonic() + 3
        while not (directory / "ready.json").exists():
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.01)
        return directory

    yield start
    for directory, thread, session in threads:
        if thread.is_alive():
            request(directory, {"op": "close"}, timeout=3)
        thread.join(timeout=3)
        assert not thread.is_alive() and session.closed


class SlowSession(FakeSession):
    def __init__(self, states):
        super().__init__(states)
        self.started = threading.Event()

    def submit(self, ids):
        self.started.set()
        time.sleep(0.12)
        return super().submit(ids)


@pytest.mark.parametrize("verified", [False, True])
def test_game_over_response_retains_final_state_and_actual_verification(verified):
    session = FakeSession([state([action()]), state([], seq=1, kind="game_over", turn=None)])
    session.verified = verified
    response = Operator(session).dispatch({"op": "plan", "plan": plan([
        {"type": "play_card"}, {"type": "proceed"},
    ])})
    assert response["ok"] is verified
    assert response["result"]["stop_reason"] == "GAME_OVER"
    assert response["result"]["steps_completed"] == int(verified)
    assert response["state"]["data"]["observation"]["decision_kind"] == "game_over"
    assert response["local_calls"] == {"sts_submit_actions": 1}


def test_one_blocking_request_returns_all_verified_steps_without_caller_polling(worker):
    session = SlowSession([state([action(identity=f"a{i}")], seq=i) for i in range(4)])
    directory = worker(session)
    initial = request(directory, {"op": "take_control"}, timeout=3)
    assert initial["state"]["mode"] == "baseline"
    response = request(directory, {"op": "plan", "plan": plan([{"type": "play_card"}] * 3)}, timeout=3)
    assert response["ok"] and response["result"]["steps_completed"] == 3
    assert response["state"]["mode"] == "delta"
    assert response["local_calls"]["sts_observe"] == 1
    assert len(list((directory / "responses").glob("*.json"))) == 2  # control + one plan
    assert len(session.submissions) == 3
    assert not (directory / "request.lock").exists()


def test_pause_interrupts_between_actions_without_waiting_for_whole_plan(worker):
    session = SlowSession([state([action()], seq=i) for i in range(4)])
    directory = worker(session)
    responses = []
    caller = threading.Thread(target=lambda: responses.append(request(directory, {"op": "plan", "plan": plan([{"type": "play_card"}] * 3)}, timeout=3)))
    caller.start()
    assert session.started.wait(2)
    paused = request(directory, {"op": "pause"}, timeout=3)
    caller.join(3)
    assert paused["ok"]
    assert responses[0]["result"]["stop_reason"] == "OPERATOR_INTERRUPT"
    assert len(session.submissions) == 1


def test_timed_out_request_can_be_reconciled_without_resubmitting(worker):
    session = SlowSession([state([action()]), state([], seq=1)])
    directory = worker(session)
    with pytest.raises(RuntimeError, match="RESPONSE_PENDING_OR_UNKNOWN") as caught:
        request(directory, {"op": "plan", "plan": plan([{"type": "play_card"}])}, timeout=0.001)
    request_id = re.search(r"request_id=([0-9a-f-]+)", str(caught.value)).group(1)
    with pytest.raises(RuntimeError, match="REQUEST_IN_PROGRESS"):
        request(directory, {"op": "observe"}, timeout=0.1)
    result = wait_result(directory, request_id, timeout=3)
    assert result["ok"] and len(session.submissions) == 1
    assert wait_result(directory, request_id, timeout=0.1) == result


def test_cli_subprocess_returns_one_utf8_response_after_local_execution(worker, tmp_path):
    session = SlowSession([
        state([action("buy_item", label="Buy 测试牌")], kind="shop", turn=None),
        state([action("return_or_skip", label="Leave")], seq=1, kind="shop", turn=None),
        state([], seq=2, kind="map", turn=None),
    ])
    directory = worker(session)
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps({"op": "plan", "plan": plan([
        {"type": "buy_item", "label": "Buy 测试牌"}, {"type": "return_or_skip", "label": "Leave"}
    ])}, ensure_ascii=False), encoding="utf-8-sig")
    cli = Path(__file__).resolve().parents[1] / "tools" / "mcp_live_client.py"
    result = subprocess.run([sys.executable, str(cli), "request", str(directory), "--file", str(request_file)],
                            capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr + result.stdout
    response = json.loads(result.stdout)
    assert response["result"]["steps_completed"] == 2
    assert response["counters"]["operator_requests"] == 1
    assert response["local_calls"] == {"sts_submit_actions": 2}
    assert response["result"]["receipts"][0]["label"] == "Buy 测试牌"


def test_worker_directory_cannot_be_reused_or_replayed(worker):
    session = FakeSession([state([])])
    directory = worker(session)
    with pytest.raises(RuntimeError, match="OPERATOR_SESSION_ALREADY_USED"):
        serve(directory, lambda: pytest.fail("must not open a second MCP session"))


@pytest.mark.parametrize("shell", ["python", pytest.param("powershell", marks=pytest.mark.skipif(sys.platform != "win32", reason="Windows pipe"))])
def test_inline_request_returns_decision_view_without_a_handwritten_file(worker, shell):
    session = SlowSession([
        state([action("buy_item", label="Buy 测试牌")], kind="shop", turn=None),
        state([action("return_or_skip", label="Leave")], seq=1, kind="shop", turn=None),
        state([], seq=2, kind="map", turn=None),
    ])
    directory = worker(session)
    payload = {"op": "plan", "plan": plan([{"type": "buy_item", "label": "Buy 测试牌"},
                                           {"type": "return_or_skip", "label": "Leave"}])}
    cli = Path(__file__).resolve().parents[1] / "tools" / "mcp_live_client.py"
    if shell == "python":
        argv = [sys.executable, str(cli), "request", str(directory), "--view", "decision"]
        stdin = json.dumps(payload, ensure_ascii=False)
    else:
        quote = lambda p: "'" + str(p).replace("'", "''") + "'"
        # ASCII JSON escapes survive the default Windows PowerShell pipe encoding.
        command = "@'\n" + json.dumps(payload) + "\n'@ | & " + quote(sys.executable) + " " + quote(cli)
        command += " request " + quote(directory) + " --view decision"
        argv, stdin = ["powershell.exe", "-NoProfile", "-Command", command], None
    completed = subprocess.run(argv, input=stdin, capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert completed.returncode == 0, completed.stderr + completed.stdout
    response = json.loads(completed.stdout)
    assert response["state"]["mode"] == "decision"
    assert response["state"]["data"]["observation"]["decision_kind"] == "map"
    assert response["result"]["steps_completed"] == 2
    assert response["counters"]["operator_requests"] == 1
    assert response["local_calls"] == {"sts_submit_actions": 2}
    assert not list(directory.glob("req*.json"))
    raw = json.loads((directory / "responses" / (response["request_id"] + ".json")).read_text(encoding="utf-8"))
    assert raw["state"]["mode"] == "baseline"  # Existing audit format is unchanged.


def test_mcp_transport_uses_fresh_hashes_and_keeps_per_action_audit(tmp_path):
    from test_mcp_server import FakeClient, StdioMcpServer, make_adapter, make_transition
    from tools.mcp_live_client import McpSession

    transitions = [make_transition(decision_id=f"d{i}", observation_hash=f"sha256:obs{i}", legal_hash=f"sha256:l{i}",
                                   actions=[action(payload={"card_instance_id": "same"}, identity=f"a{i}")]) for i in range(4)]
    for i, transition in enumerate(transitions):
        transition["transition_index"] = i
        transition["action_results"] = [{"status": "accepted", "verified": True}]
        transition["observation"]["combat"] = state(transition["legal_actions"]["actions"])["observation"]["combat"]

    class AdvancingClient(FakeClient):
        def invoke(self, method, params=None, *, mutating=False):
            if method == "env.step":
                assert params["expected_observation_hash"] == self.transition["observation"]["observation_hash"]
                self.calls.append((method, params, mutating))
                self.transition = transitions[len([c for c in self.calls if c[0] == "env.step"])]
                return self.transition
            return super().invoke(method, params, mutating=mutating)

    client = AdvancingClient(transitions[0])
    adapter = make_adapter(tmp_path, client)
    server = StdioMcpServer(adapter)
    session = McpSession.__new__(McpSession)
    session.last_observe = None
    session.call_counts = Counter()
    session.plan_executor = PlanExecutor(session)
    session._request = lambda method, params: server._handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})["result"]
    session.call("sts_take_control")
    session.observe()
    result = session.execute_plan(plan([{"type": "play_card", "payload": {"card_instance_id": "same"}}] * 3))
    assert result["completed"]
    assert session.call_counts == {"sts_take_control": 1, "sts_observe": 1, "sts_submit_actions": 3}
    assert session.last_observe["observation"]["observation_hash"] == "sha256:obs3"
    events = [json.loads(line) for line in (adapter.audit_dir / "mcp-events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(e["tool"] == "sts_submit_actions" and e["result"] == "ok" for e in events) == 3
    assert len((adapter.audit_dir / "h1-requests.jsonl").read_text(encoding="utf-8").splitlines()) == 3
    session.call("sts_pause")
    assert session.last_observe["authority"]["may_submit"] is False
    adapter.close()
