from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from sts_harness.model_backend import DEFAULT_MODEL, ModelFailure, ModelTurn
from sts_harness.model_controller import ModelController, parse_response
from sts_harness.transition import recompute_document_hash
from test_scripted_baseline import initial_transition


def reseal(t: dict, *, index: int = 1) -> dict:
    t["transition_index"] = index
    obs = t["observation"]
    obs["decision_id"] = f"decision_{index}"
    obs["state_seq"] = index + 1
    obs["observation_hash"] = recompute_document_hash(obs, "observation_hash")
    legal = t["legal_actions"]
    legal["observation_hash"] = obs["observation_hash"]
    legal["legal_actions_hash"] = recompute_document_hash(legal, "legal_actions_hash")
    return t


def response(prompt: dict, ids: list[str] | None = None) -> dict:
    return {"schema_version": "sts-model-response.v1", "request_id": prompt["request_id"],
            "expected_observation_hash": prompt["expected_observation_hash"], "reply": "Play the turn.",
            "run_memory": None, "actions": ids or [prompt["legal_actions"]["actions"][0]["action_id"]]}


class FakeBackend:
    model = DEFAULT_MODEL

    def __init__(self, model=DEFAULT_MODEL):
        self.calls = []
        self.created = []
        self.closed = []
        self.answer = lambda p: json.dumps(response(p))

    def new_session(self):
        session = f"ses_{len(self.created)}"
        self.created.append(session)
        return session

    def close_session(self, session):
        self.closed.append(session)

    def turn(self, session, prompt, timeout):
        self.calls.append((session, deepcopy(prompt), timeout))
        answer = self.answer(prompt)
        return ModelTurn(session, self.model, answer, {"input": None, "output": None}, 1)


def controller(tmp_path, backend=None, **kwargs):
    b = backend or FakeBackend()
    return ModelController(b, tmp_path / "audit.jsonl", **kwargs), b


def test_duplicate_decision_never_calls_model_twice(tmp_path):
    c, b = controller(tmp_path)
    t = initial_transition()
    c.next_action(t, lambda: t)
    with pytest.raises(ModelFailure, match="DUPLICATE_DECISION"):
        c.next_action(t, lambda: t)
    assert len(b.calls) == 1


def test_planned_actions_rebind_without_another_model_call(tmp_path):
    c, b = controller(tmp_path)
    t = initial_transition()
    b.answer = lambda p: json.dumps(response(p, [a["action_id"] for a in p["legal_actions"]["actions"]]))
    first = c.next_action(t, lambda: t)
    after = reseal(deepcopy(t))
    after["legal_actions"]["actions"] = [a for a in after["legal_actions"]["actions"] if a["action_id"] != first["action_id"]]
    after["legal_actions"]["actions"][0]["action_id"] = "action_new_state"
    after = reseal(after)
    second = c.next_action(after, lambda: after)
    assert second["action_id"] == "action_new_state"
    assert len(b.calls) == 1


@pytest.mark.parametrize("change", ["turn", "modal", "room", "run"])
def test_boundary_discards_pending_plan(tmp_path, change):
    c, b = controller(tmp_path)
    t = initial_transition()
    b.answer = lambda p: json.dumps(response(p, [a["action_id"] for a in p["legal_actions"]["actions"]]))
    c.next_action(t, lambda: t)
    after = deepcopy(t)
    if change == "turn": after["observation"]["combat"]["turn"] += 1
    elif change == "modal": after["observation"]["decision_kind"] = "hand_select"
    elif change == "room": after["observation"]["room_id"] = "room_new"
    else: after["observation"]["run_id"] = "run_new"
    after = reseal(after)
    b.answer = lambda p: json.dumps(response(p))
    c.next_action(after, lambda: after)
    assert len(b.calls) == 2
    assert len(b.created) == (2 if change in {"room", "run"} else 1)
    if change in {"room", "run"}:
        assert b.closed == ["ses_0"]
        assert b.calls[-1][1]["state"]["mode"] == "baseline"
    else:
        assert b.calls[-1][1]["state"]["mode"] == "delta"


def test_one_format_repair_same_identity_and_state(tmp_path):
    c, b = controller(tmp_path)
    t = initial_transition()
    b.answer = lambda p: "bad JSON" if len(b.calls) == 1 else json.dumps(response(p))
    c.next_action(t, lambda: t)
    assert len(b.calls) == 2
    assert b.calls[0][0] == b.calls[1][0]
    assert b.calls[0][1]["request_id"] == b.calls[1][1]["request_id"]
    assert b.calls[0][1]["state"] == b.calls[1][1]["state"]


def test_bad_repair_stops_at_two_calls(tmp_path):
    c, b = controller(tmp_path)
    b.answer = lambda _: "invalid"
    t = initial_transition()
    with pytest.raises(ModelFailure, match="RESPONSE_INVALID_JSON"):
        c.next_action(t, lambda: t)
    assert len(b.calls) == 2


def test_stale_reply_is_not_repaired(tmp_path):
    c, b = controller(tmp_path)
    b.answer = lambda p: json.dumps({**response(p), "request_id": "old_request"})
    t = initial_transition()
    with pytest.raises(ModelFailure, match="STALE_MODEL_RESPONSE"):
        c.next_action(t, lambda: t)
    assert len(b.calls) == 1


def test_state_changed_during_call_does_not_commit_memory_or_action(tmp_path):
    c, b = controller(tmp_path)
    t = initial_transition()
    with pytest.raises(ModelFailure, match="STATE_CHANGED_DURING_MODEL_CALL"):
        c.next_action(t, lambda: reseal(deepcopy(t)))
    assert c.memory is None and c.plan == [] and not c.seen


def test_call_budget_includes_repair(tmp_path):
    c, b = controller(tmp_path, max_calls=1)
    b.answer = lambda _: "invalid"
    t = initial_transition()
    with pytest.raises(ModelFailure, match="MODEL_CALL_LIMIT"):
        c.next_action(t, lambda: t)
    assert len(b.calls) == 1


def test_hidden_observation_rejected_before_session_or_call(tmp_path):
    c, b = controller(tmp_path)
    t = initial_transition()
    t["observation"]["seed"] = "SECRET"
    t = reseal(t)
    with pytest.raises(Exception, match="forbidden"):
        c.next_action(t, lambda: t)
    assert b.calls == [] and b.created == []


@pytest.mark.parametrize("patch,error", [
    ({"actions": ["not_legal"]}, "ACTION_NOT_LEGAL"),
    ({"native_command": "play 1"}, "RESPONSE_SCHEMA"),
    ({"run_memory": {"seed": "secret"}}, "MEMORY_SCHEMA"),
    ({"run_memory": {"deck_plan": "x" * 4097, "path_risk": "low", "upgrade_priorities": [], "desired_resources": [], "avoid": []}}, "MEMORY_TOO_LARGE"),
])
def test_response_boundary(tmp_path, patch, error):
    c, _ = controller(tmp_path)
    t = initial_transition()
    p = c._prompt(t)
    with pytest.raises(ModelFailure, match=error):
        parse_response(json.dumps({**response(p), **patch}), p, t["legal_actions"]["actions"])


def test_provider_error_not_retried(tmp_path):
    c, b = controller(tmp_path)
    def fail(_): raise ModelFailure("OPENCODE_HTTP_FAILED")
    b.answer = fail
    t = initial_transition()
    with pytest.raises(ModelFailure, match="HTTP_FAILED"):
        c.next_action(t, lambda: t)
    assert len(b.calls) == 1
