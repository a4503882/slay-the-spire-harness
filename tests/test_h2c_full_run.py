from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from sts_harness import model_driver
from sts_harness.h2_verify import verify_model_audit
from sts_harness.interactive_control import InteractiveControl
from sts_harness.model_backend import DEFAULT_MODEL, ModelFailure
from sts_harness.model_driver import native_terminal_outcome
from sts_harness.model_usage import ModelUsage
from test_model_controller import FakeBackend, reseal, response
from test_scripted_baseline import initial_transition

MEMORY = {"deck_plan": "力量与格挡", "path_risk": "low", "upgrade_priorities": ["Bash"],
          "desired_resources": ["healing"], "avoid": ["curse"]}


def full_transitions(victory=False):
    first = initial_transition()
    stages = [first]
    for index, kind in enumerate(("combat_reward", "map", "combat", "victory" if victory else "game_over"), 1):
        t = deepcopy(first)
        obs = t["observation"]
        obs["decision_kind"] = kind
        obs["room_id"] = "room_1" if index == 1 else "room_2" if index == 2 else "room_3"
        obs["run"]["floor"] = 1 if index < 3 else 2
        obs["combat_id"] = first["observation"]["combat_id"] if index < 3 else "combat_2"
        t["events"] = []
        if kind != "combat":
            obs["combat"] = None
            obs["screen"]["room_phase"] = "COMPLETE"
        if index in {1, 4}:
            t["events"] = [{"type": "combat_completed", "combat_id": obs["combat_id"]}]
        if index == 4:
            t["terminal"] = obs["run"]["terminal"] = True
            t["outcome"] = obs["run"]["outcome"] = "VICTORY_ACT3" if victory else "DEFEAT_COMBAT"
            obs["run"]["current_hp"] = 50 if victory else 0
            obs["run"]["act"] = 3 if victory else 1
            obs["screen"]["terminal"] = {"victory": victory}
            t["legal_actions"]["actions"] = []
        t = reseal(t, index=index)
        t["hashes"] = {"chain_hash": f"sha256:transition_{index}"}
        stages.append(t)
    return stages


def execute(monkeypatch, tmp_path, *, victory=False, max_actions=20, max_calls=20, control=None, pause_first=False):
    transitions = full_transitions(victory)
    cursor = [0]
    requests = []

    class Client:
        @classmethod
        def from_descriptor(cls, *args, **kwargs): return cls()
        def invoke(self, method, params=None, **kwargs):
            requests.append(method)
            if method == "capabilities": return {"raw_command_submission": False, "fairness_profiles": ["player_visible.v1"]}
            if method == "env.reset":
                assert params["policy_mode"] == ("human_supervised" if control else "llm")
                return deepcopy(transitions[0])
            if method == "env.observe": return deepcopy(transitions[cursor[0]])
            if method == "env.step":
                cursor[0] += 1
                t = transitions[cursor[0]]
                a = params["actions"][0]
                t["action_results"] = [{"status": "accepted", "verified": True, "type": a["type"], "requested_action_id": a["action_id"]}]
                return deepcopy(t)
            if method in {"env.close", "quit"}: return {"close_requested": True}
            raise AssertionError(method)

    class Backend(FakeBackend):
        process = SimpleNamespace(poll=lambda: 0)
        def start(self): return {"model": DEFAULT_MODEL}
        def close(self): pass
        def turn(self, session, prompt, timeout):
            if prompt["schema_version"] == "sts-model-chat-prompt.v1":
                answer = {"schema_version": "sts-model-chat-response.v1", "request_id": prompt["request_id"],
                          "expected_observation_hash": prompt["expected_observation_hash"], "reply": "先保留体力，再继续。", "run_memory": MEMORY}
                self.answer = lambda _: json.dumps(answer)
                control.resume()
            else:
                self.answer = lambda p: json.dumps(response(p))
                if pause_first and not self.calls:
                    control.pause()
                    control.resume()  # A later resume cannot resurrect an older reply.
            return super().turn(session, prompt, timeout)

    monkeypatch.setattr(model_driver, "H1Client", Client)
    result = model_driver.run_model_episode(descriptor=tmp_path / "sidecar.json", output=tmp_path / "model-driver.json",
                                           seed="AMIYA", max_decisions=max_actions, max_calls=max_calls,
                                           timeout_seconds=60, stop_after="run", control=control, backend_factory=Backend)
    return result, transitions[:cursor[0] + 1], requests


@pytest.mark.parametrize("victory", [False, True])
def test_full_run_continues_past_combat_reward_until_native_terminal(tmp_path, monkeypatch, victory):
    result, transitions, calls = execute(monkeypatch, tmp_path, victory=victory)
    assert result["status"] == "passed" and result["terminal_reached"]
    assert result["outcome"] == ("VICTORY_ACT3" if victory else "DEFEAT_COMBAT")
    assert result["combats_completed"] == 2 and result["native_action_count"] == 4
    assert result["model_summary"]["session_count"] == 4
    assert calls[-1] == "env.close"
    assert verify_model_audit(tmp_path, transitions, result)["valid"]


@pytest.mark.parametrize("limits,outcome", [({"max_actions": 2}, "TRUNCATED_DECISION_LIMIT"),
                                           ({"max_calls": 1}, "TRUNCATED_MODEL_CALL_LIMIT")])
def test_full_budget_limit_never_counts_first_combat_as_completion(tmp_path, monkeypatch, limits, outcome):
    result, _, calls = execute(monkeypatch, tmp_path, **limits)
    assert result["status"] == "failed" and result["episode_status"] == "truncated"
    assert result["truncated"] and not result["terminal_reached"]
    assert result["outcome"] == outcome
    assert calls[-1] == "env.close"


def test_pause_then_resume_during_call_discards_reply_before_native_execution(tmp_path, monkeypatch):
    control = InteractiveControl()
    control.resume()
    result, transitions, calls = execute(monkeypatch, tmp_path, control=control, pause_first=True)
    assert result["status"] == "passed" and result["policy_mode"] == "human_supervised"
    assert result["model_calls"] == 5 and calls.count("env.step") == 4
    assert verify_model_audit(tmp_path, transitions, result)["valid"]


def test_chat_changes_memory_but_never_executes_a_native_action(tmp_path, monkeypatch):
    control = InteractiveControl()
    control.send_chat("后面优先恢复生命")
    result, transitions, calls = execute(monkeypatch, tmp_path, control=control)
    assert result["status"] == "passed" and result["model_calls"] == 5
    assert calls.count("env.step") == 4
    assert result["model_summary"]["memory_update_count"] == 1
    assert verify_model_audit(tmp_path, transitions, result)["valid"]


@pytest.mark.parametrize("mutation", ["reward", "hp", "outcome", "screen", "truncated"])
def test_terminal_requires_native_outcome_consistency(mutation):
    t = full_transitions()[-1]
    if mutation == "reward": t["observation"]["decision_kind"] = "combat_reward"
    elif mutation == "hp": t["observation"]["run"]["current_hp"] = 50
    elif mutation == "outcome": t["outcome"] = "VICTORY_ACT3"
    elif mutation == "screen": t["observation"]["screen"]["terminal"]["victory"] = True
    else: t["truncated"] = True
    assert native_terminal_outcome(t) is None


def test_usage_does_not_double_count_cache_or_replace_unknown_with_zero():
    usage = ModelUsage()
    usage.add({"input": 5, "output": 2, "cache_read": 10, "reasoning": 3, "total": 20}, 100)
    usage.add({"input": 6, "output": 2, "cache_read": 9, "reasoning": None, "total": None}, 200)
    result = usage.document()
    assert result["tokens"]["input"] == 11
    assert result["tokens"]["total"] is None and result["tokens"]["reasoning"] is None
    assert result["provider_wall_ms"] == 300 and result["reported_responses"]["total"] == 1


def test_forged_usage_summary_rejected(tmp_path, monkeypatch):
    result, transitions, _ = execute(monkeypatch, tmp_path)
    result["model_summary"]["usage"]["provider_wall_ms"] += 1
    with pytest.raises(ModelFailure, match="SUMMARY_MISMATCH"):
        verify_model_audit(tmp_path, transitions, result)
