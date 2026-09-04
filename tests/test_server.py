from __future__ import annotations

from pathlib import Path

import pytest

from sts_harness.client import H1Client, H1ClientFailure
from sts_harness.legal_actions import submission_from_public_action
from sts_harness.runtime import H1Runtime
from sts_harness.server import H1RpcServer

from test_legal_actions import combat_raw


def test_server_binds_loopback_and_serves_framed_json_rpc(tmp_path: Path) -> None:
    descriptor = tmp_path / "sidecar.json"
    nonce = "s" * 64
    runtime = H1Runtime(
        run_dir=tmp_path,
        episode_id="ep_test",
        native_session_id="native_test",
        environment_fingerprint_id="sha256:environment",
        controller_nonce=nonce,
        command_sink=lambda _: None,
        state_timeout_seconds=1,
    )
    server = H1RpcServer(runtime, descriptor, nonce)
    try:
        server.start()
        client = H1Client.from_descriptor(descriptor, timeout_seconds=1)
        assert client.invoke("ping") == {"ok": True}
        capabilities = client.invoke("capabilities")
        assert capabilities["raw_command_submission"] is False
        assert server.host == "127.0.0.1"
        bad_client = H1Client(server.host, server.port, "wrong", timeout_seconds=1)
        with pytest.raises(H1ClientFailure, match="CONTROLLER_AUTH_FAILED"):
            bad_client.invoke("env.close", {"episode_id": "ep_test"}, mutating=True)
    finally:
        server.close()


def test_server_delivers_unknown_action_outcome_before_worker_abort(tmp_path: Path) -> None:
    descriptor = tmp_path / "sidecar.json"
    nonce = "s" * 64
    holder: dict[str, H1Runtime] = {}

    def sink(command: str) -> None:
        if command.startswith("start "):
            holder["runtime"].ingest_bridge_document(combat_raw())
        elif command.startswith("play "):
            raise RuntimeError("seed=SHOULD_NOT_LEAK")

    runtime = H1Runtime(
        run_dir=tmp_path,
        episode_id="ep_timeout",
        native_session_id="native_timeout",
        environment_fingerprint_id="sha256:environment",
        controller_nonce=nonce,
        command_sink=sink,
        state_timeout_seconds=0.01,
    )
    holder["runtime"] = runtime
    runtime.ingest_bridge_document(
        {
            "bridge_version": "1.2.1-sts-harness.1",
            "protocol_version": "communicationmod-harness.v1",
            "available_commands": ["start", "state"],
            "ready_for_command": True,
            "in_game": False,
        }
    )
    server = H1RpcServer(runtime, descriptor, nonce)
    try:
        server.start()
        client = H1Client.from_descriptor(descriptor, timeout_seconds=1)
        transition = client.invoke(
            "env.reset",
            {
                "character_id": "IRONCLAD",
                "ascension": 0,
                "seed": "AMIYA20260904",
                "fairness_profile": "player_visible.v1",
                "policy_mode": "scripted",
                "max_episode_decisions": 10,
                "max_episode_seconds": 60,
            },
            mutating=True,
        )
        observation = transition["observation"]
        legal = transition["legal_actions"]
        action = legal["actions"][0]
        with pytest.raises(H1ClientFailure, match="NATIVE_ACTION_OUTCOME_UNKNOWN") as failure:
            client.invoke(
                "env.step",
                {
                    "episode_id": observation["episode_id"],
                    "native_session_id": observation["native_session_id"],
                    "run_id": observation["run_id"],
                    "expected_decision_id": observation["decision_id"],
                    "expected_observation_hash": observation["observation_hash"],
                    "expected_legal_actions_hash": legal["legal_actions_hash"],
                    "actions": [submission_from_public_action(action)],
                },
                mutating=True,
            )
        assert "SHOULD_NOT_LEAK" not in str(failure.value)
        assert runtime.abort_requested is True
        status = client.invoke("bridge.status")
        assert "SHOULD_NOT_LEAK" not in repr(status)
        assert status["ready"] is False
        assert status["episode_failure"]["code"] == "NATIVE_ACTION_OUTCOME_UNKNOWN"
    finally:
        server.close()
