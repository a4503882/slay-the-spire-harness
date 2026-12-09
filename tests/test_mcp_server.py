from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from sts_harness.client import H1ClientFailure
from sts_harness.mcp_server import (
    CONTROL_CONTROLLING,
    CONTROL_OBSERVING,
    CONTROL_PAUSED,
    LiveAdapter,
    McpFailure,
    StdioMcpServer,
)


def make_transition(
    *,
    run_id: str | None = "run_live_native1_1",
    decision_id: str = "decision_1",
    decision_kind: str = "combat",
    observation_hash: str = "sha256:obs1",
    legal_hash: str = "sha256:legal1",
    ascension: int = 0,
    actions: list[dict] | None = None,
) -> dict:
    if actions is None:
        actions = [
            {"action_id": "act_end", "type": "end_turn", "payload": {}},
            {"action_id": "act_strike", "type": "play_card", "payload": {"card_instance_id": "c1"}},
        ]
    return {
        "schema_version": "sts-transition.v1",
        "observation": {
            "schema_version": "sts-observation.v1",
            "episode_id": "ep_live",
            "native_session_id": "native_1",
            "run_id": run_id,
            "room_id": "room_1" if run_id else None,
            "decision_id": decision_id,
            "state_seq": 7,
            "decision_kind": decision_kind,
            "ready_for_action": True,
            "run": {"character_id": "IRONCLAD", "ascension": ascension} if run_id else None,
            "observation_hash": observation_hash,
        },
        "legal_actions": {
            "schema_version": "sts-legal-actions.v1",
            "legal_actions_hash": legal_hash,
            "actions": actions,
        },
        "terminal": False,
        "truncated": False,
    }


class FakeClient:
    def __init__(self, transition: dict | None = None) -> None:
        self.transition = transition or make_transition()
        self.calls: list[tuple[str, dict | None, bool]] = []
        self.step_error: H1ClientFailure | None = None
        self.capabilities = {
            "schema_version": "sts-h1-capabilities.v1",
            "protocol": "framed-jsonrpc-2.0",
            "mode": "live",
            "raw_command_submission": False,
            "fairness_profiles": ["player_visible.v1"],
            "max_actions_per_step": 12,
            "methods": ["ping", "capabilities", "bridge.status", "env.observe", "get_legal_actions", "env.step"],
        }

    def invoke(self, method: str, params: dict | None = None, *, mutating: bool = False):
        self.calls.append((method, params, mutating))
        if method == "capabilities":
            return dict(self.capabilities)
        if method == "bridge.status":
            return {"ready": True, "bridge": {"version": "1.2.1-sts-harness.3"}}
        if method == "env.observe":
            return self.transition
        if method == "env.step":
            if self.step_error is not None:
                raise self.step_error
            return self.transition
        raise H1ClientFailure(f"unexpected method {method}")


def make_adapter(tmp_path: Path, client: FakeClient, *, alive: bool = True) -> LiveAdapter:
    return LiveAdapter(
        tmp_path,
        link_loader=lambda: {
            "schema_version": "sts-steam-live-link.v1",
            "descriptor": str(tmp_path / "descriptor.json"),
            "game_pid": 4242,
        },
        client_factory=lambda descriptor, timeout: client,
        alive_checker=lambda link: alive,
        audit_root=tmp_path / "audit",
    )


def call_tool(server: StdioMcpServer, name: str, arguments: dict | None = None, request_id: int = 1) -> dict:
    response = server._handle({
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert response is not None
    return response["result"]


def error_code(result: dict) -> str:
    assert result["isError"] is True
    document = json.loads(result["content"][0]["text"])
    return document["error"]["code"]


def ok_payload(result: dict) -> dict:
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


# --------------------------------------------------------------------- protocol


def test_initialize_and_tool_list(tmp_path: Path) -> None:
    adapter = make_adapter(tmp_path, FakeClient())
    server = StdioMcpServer(adapter)
    init = server._handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test-client", "version": "1.0"},
    }})
    result = init["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "sts-harness-operator"
    session = json.loads((adapter.audit_dir / "session.json").read_text(encoding="utf-8"))
    assert session["client"]["name"] == "test-client"
    assert session["policy_label"] == "human_supervised"

    tools = server._handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert names == {"sts_status", "sts_observe", "sts_take_control", "sts_pause", "sts_release", "sts_submit_actions", "sts_plan"}


def test_capture_frame_listed_only_when_supported(tmp_path: Path) -> None:
    client = FakeClient()
    adapter = make_adapter(tmp_path, client)
    server = StdioMcpServer(adapter)
    assert "sts_capture_frame" not in {t["name"] for t in server._tool_list()}
    adapter._ensure_attached()
    assert "sts_capture_frame" not in {t["name"] for t in server._tool_list()}
    client.capabilities["methods"].append("capture_frame")
    adapter._capabilities = client.capabilities
    assert "sts_capture_frame" in {t["name"] for t in server._tool_list()}


def test_unknown_method_and_notification(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    response = server._handle({"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
    assert response["error"]["code"] == -32601
    assert server._handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server._handle({"jsonrpc": "2.0", "id": 10, "method": "ping"})["result"] == {}


def test_serve_reads_ndjson(tmp_path: Path) -> None:
    server = StdioMcpServer(
        make_adapter(tmp_path, FakeClient()),
        stdin=io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n{"jsonrpc":"2.0","method":"notifications/initialized"}\n'),
        stdout=io.StringIO(),
    )
    assert server.serve() == 0
    lines = [line for line in server.stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 1
    assert json.loads(lines[0])["result"] == {}


# --------------------------------------------------------------------- attach


def test_status_detached_reports_without_error(tmp_path: Path) -> None:
    adapter = LiveAdapter(
        tmp_path,
        link_loader=lambda: (_ for _ in ()).throw(FileNotFoundError("current.json")),
        client_factory=lambda descriptor, timeout: FakeClient(),
        alive_checker=lambda link: True,
        audit_root=tmp_path / "audit",
    )
    server = StdioMcpServer(adapter)
    result = ok_payload(call_tool(server, "sts_status"))
    assert result["attached"] is False
    assert result["control"]["state"] == CONTROL_OBSERVING
    assert result["policy_label"] == "human_supervised"


def test_observe_requires_attachment(tmp_path: Path) -> None:
    adapter = LiveAdapter(
        tmp_path,
        link_loader=lambda: (_ for _ in ()).throw(FileNotFoundError("current.json")),
        client_factory=lambda descriptor, timeout: FakeClient(),
        alive_checker=lambda link: True,
        audit_root=tmp_path / "audit",
    )
    assert error_code(call_tool(StdioMcpServer(adapter), "sts_observe")) == "LIVE_ATTACH_UNAVAILABLE"


def test_game_exit_revokes_and_reports(tmp_path: Path) -> None:
    adapter = make_adapter(tmp_path, FakeClient(), alive=False)
    server = StdioMcpServer(adapter)
    assert error_code(call_tool(server, "sts_observe")) == "GAME_NOT_RUNNING"
    assert adapter._control_document()["state"] == CONTROL_OBSERVING


# --------------------------------------------------------------------- control


def test_observe_ok_but_may_not_submit(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    result = ok_payload(call_tool(server, "sts_observe"))
    assert result["authority"]["may_submit"] is False
    assert result["observation"]["run_id"] == "run_live_native1_1"
    assert result["legal_actions"]["legal_actions_hash"] == "sha256:legal1"


def test_submit_requires_control(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    result = call_tool(server, "sts_submit_actions", {
        "decision_id": "decision_1",
        "expected_observation_hash": "sha256:obs1",
        "expected_legal_actions_hash": "sha256:legal1",
        "control_generation": 0,
        "actions": ["act_end"],
    })
    assert error_code(result) == "CONTROL_NOT_GRANTED"


def test_take_control_requires_active_run(tmp_path: Path) -> None:
    client = FakeClient(make_transition(run_id=None, decision_kind="main_menu"))
    server = StdioMcpServer(make_adapter(tmp_path, client))
    assert error_code(call_tool(server, "sts_take_control")) == "NO_ACTIVE_RUN"


def test_take_control_rejects_out_of_envelope_run(tmp_path: Path) -> None:
    client = FakeClient(make_transition(ascension=1))
    server = StdioMcpServer(make_adapter(tmp_path, client))
    assert error_code(call_tool(server, "sts_take_control")) == "UNSUPPORTED_RUN"


def granted(server: StdioMcpServer) -> dict:
    result = ok_payload(call_tool(server, "sts_take_control"))
    assert result["control"]["state"] == CONTROL_CONTROLLING
    return result


def submit_args(generation: int, actions: list[str] | None = None) -> dict:
    return {
        "decision_id": "decision_1",
        "expected_observation_hash": "sha256:obs1",
        "expected_legal_actions_hash": "sha256:legal1",
        "control_generation": generation,
        "actions": actions if actions is not None else ["act_end"],
    }


def test_take_control_then_submit(tmp_path: Path) -> None:
    client = FakeClient()
    server = StdioMcpServer(make_adapter(tmp_path, client))
    grant = granted(server)
    generation = grant["control"]["generation"]
    result = ok_payload(call_tool(server, "sts_submit_actions", submit_args(generation)))
    assert result["schema_version"] == "sts-mcp-step-result.v1"
    step_calls = [call for call in client.calls if call[0] == "env.step"]
    assert len(step_calls) == 1
    _, params, mutating = step_calls[0]
    assert mutating is True
    assert params["episode_id"] == "ep_live"
    assert params["run_id"] == "run_live_native1_1"
    assert params["expected_decision_id"] == "decision_1"
    assert params["actions"] == [{"action_id": "act_end", "type": "end_turn", "payload": {}}]
    assert params["stop_on_failure"] is True


def test_pause_resume_and_stale_generation(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    generation = granted(server)["control"]["generation"]
    paused = ok_payload(call_tool(server, "sts_pause"))
    assert paused["control"]["state"] == CONTROL_PAUSED
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation))) == "CONTROL_PAUSED"
    resumed = granted(server)
    new_generation = resumed["control"]["generation"]
    assert new_generation != generation
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation))) == "STALE_CONTROL_GENERATION"
    assert ok_payload(call_tool(server, "sts_submit_actions", submit_args(new_generation)))


def test_release_blocks_submit(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    generation = granted(server)["control"]["generation"]
    released = ok_payload(call_tool(server, "sts_release"))
    assert released["control"]["state"] == CONTROL_OBSERVING
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation))) == "CONTROL_NOT_GRANTED"


def test_run_change_revokes_authority(tmp_path: Path) -> None:
    client = FakeClient()
    server = StdioMcpServer(make_adapter(tmp_path, client))
    generation = granted(server)["control"]["generation"]
    client.transition = make_transition(run_id="run_live_native1_2", observation_hash="sha256:obs2")
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation))) == "RUN_AUTHORITY_REVOKED"
    status = ok_payload(call_tool(server, "sts_status"))
    assert status["control"]["state"] == CONTROL_OBSERVING


# --------------------------------------------------------------------- submit checks


def test_submit_stale_observation(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    generation = granted(server)["control"]["generation"]
    result = call_tool(server, "sts_submit_actions", submit_args(generation) | {"expected_observation_hash": "sha256:old"})
    assert error_code(result) == "STALE_OBSERVATION"


def test_submit_unknown_action_id(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    generation = granted(server)["control"]["generation"]
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation, ["act_missing"]))) == "ACTION_NOT_LEGAL"


def test_submit_noncombat_exactly_one(tmp_path: Path) -> None:
    client = FakeClient(make_transition(decision_kind="event"))
    server = StdioMcpServer(make_adapter(tmp_path, client))
    generation = granted(server)["control"]["generation"]
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation, ["act_end", "act_strike"]))) == "ACTION_SCHEMA_ERROR"


def test_submit_schema_errors(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    generation = granted(server)["control"]["generation"]
    base = submit_args(generation)
    assert error_code(call_tool(server, "sts_submit_actions", base | {"nope": 1})) == "ACTION_SCHEMA_ERROR"
    assert error_code(call_tool(server, "sts_submit_actions", base | {"stop_on_failure": False})) == "ACTION_SCHEMA_ERROR"
    assert error_code(call_tool(server, "sts_submit_actions", base | {"actions": []})) == "ACTION_SCHEMA_ERROR"
    assert error_code(call_tool(server, "sts_submit_actions", base | {"control_generation": "1"})) == "ACTION_SCHEMA_ERROR"


def test_h1_error_passes_through(tmp_path: Path) -> None:
    client = FakeClient()
    client.step_error = H1ClientFailure(
        "env.step failed: {'code': -32015, 'message': 'ACTION_PRECONDITION_FAILED'}",
        error={"code": -32015, "message": "ACTION_PRECONDITION_FAILED"},
    )
    server = StdioMcpServer(make_adapter(tmp_path, client))
    generation = granted(server)["control"]["generation"]
    assert error_code(call_tool(server, "sts_submit_actions", submit_args(generation))) == "ACTION_PRECONDITION_FAILED"


# --------------------------------------------------------------------- audit


def test_audit_log_written(tmp_path: Path) -> None:
    server = StdioMcpServer(make_adapter(tmp_path, FakeClient()))
    generation = granted(server)["control"]["generation"]
    ok_payload(call_tool(server, "sts_submit_actions", submit_args(generation), request_id=42))
    adapter = server.adapter
    events = [
        json.loads(line)
        for line in (adapter.audit_dir / "mcp-events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    tools = [event["tool"] for event in events]
    assert "sts_take_control" in tools and "sts_submit_actions" in tools
    step_event = next(event for event in events if event["tool"] == "sts_submit_actions")
    assert step_event["result"] == "ok"
    assert step_event["h1_method"] == "env.step"
    assert step_event["mcp_request_id"] == 42
    assert step_event["control_before"]["state"] == CONTROL_CONTROLLING
    assert step_event["identity"]["run_id"] == "run_live_native1_1"
    text = json.dumps(events, ensure_ascii=False)
    assert "controller_nonce" not in text


def test_every_failed_tool_call_has_exactly_one_audit_event(tmp_path, monkeypatch):
    import sts_harness.mcp_server as module
    adapter = make_adapter(tmp_path, FakeClient())
    server = StdioMcpServer(adapter)
    assert error_code(call_tool(server, "not_a_tool")) == "ACTION_SCHEMA_ERROR"
    assert error_code(call_tool(server, "sts_submit_actions", {"unknown": 1})) == "ACTION_SCHEMA_ERROR"
    monkeypatch.setattr(module, "MAX_TOOL_RESULT_BYTES", 1)
    assert error_code(call_tool(server, "sts_status")) == "OBSERVATION_TOO_LARGE"
    events = [json.loads(line) for line in (adapter.audit_dir / "mcp-events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(events) == 3
    assert [e["error_code"] for e in events] == ["ACTION_SCHEMA_ERROR", "ACTION_SCHEMA_ERROR", "OBSERVATION_TOO_LARGE"]
    adapter.close()


@pytest.mark.parametrize("failure", ["game_exit", "transport", "malformed"])
def test_passive_monitor_revokes_on_loss_without_native_mutation(tmp_path, failure):
    client = FakeClient()
    adapter = make_adapter(tmp_path, client)
    server = StdioMcpServer(adapter)
    granted(server)
    before_calls = len(client.calls)
    if failure == "game_exit":
        adapter._alive = lambda link: False
    elif failure == "transport":
        def broken(method, params=None, **kwargs):
            raise OSError("unavailable")
        client.invoke = broken
    else:
        client.transition = {"invalid": True}
    adapter.monitor_once()
    assert adapter._control_document()["state"] == CONTROL_OBSERVING
    assert all(method == "env.observe" and not mutating for method, _, mutating in client.calls[before_calls:])
    adapter.close()


def test_stdio_rejects_nonfinite_or_duplicate_fields_before_tools(tmp_path):
    client = FakeClient()
    adapter = make_adapter(tmp_path, client)
    output = io.StringIO()
    incoming = '\n'.join([
        '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"sts_take_control","arguments":{"x":NaN}}}',
        '{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}',
        '{"jsonrpc":"2.0","id":{},"method":"ping"}',
    ])
    StdioMcpServer(adapter, stdin=io.StringIO(incoming), stdout=output).serve()
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [message["error"]["code"] for message in messages] == [-32700, -32700, -32600]
    assert client.calls == []
