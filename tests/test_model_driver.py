from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from sts_harness import model_driver
from sts_harness.h2_verify import verify_model_audit
from sts_harness.model_backend import DEFAULT_MODEL
from test_model_controller import FakeBackend, reseal
from test_scripted_baseline import initial_transition


def setup_driver(monkeypatch, tmp_path, *, unverified=False, start_failure=False):
    before = initial_transition()
    after = deepcopy(before)
    after["observation"]["combat"] = None
    after["observation"]["decision_kind"] = "game_over"
    after["observation"]["screen"]["room_phase"] = "COMPLETE"
    after["observation"]["run"]["current_hp"] = 0
    after["terminal"] = True
    after["outcome"] = "DEFEAT_COMBAT"
    after["events"] = [{"type": "combat_completed", "combat_id": before["observation"]["combat_id"]}]
    after = reseal(after)
    after["hashes"] = {"chain_hash": "sha256:after"}
    calls = []

    class Client:
        @classmethod
        def from_descriptor(cls, *args, **kwargs): return cls()
        def invoke(self, method, params=None, **kwargs):
            calls.append(method)
            if method == "capabilities": return {"raw_command_submission": False, "fairness_profiles": ["player_visible.v1"]}
            if method in {"env.reset", "env.observe"}: return deepcopy(before)
            if method == "env.step":
                a = params["actions"][0]
                after["action_results"] = [{"status": "unverified" if unverified else "accepted", "verified": not unverified,
                                            "type": a["type"], "requested_action_id": a["action_id"]}]
                return deepcopy(after)
            if method in {"env.close", "quit"}: return {"close_requested": True}
            raise AssertionError(method)

    class Backend(FakeBackend):
        process = SimpleNamespace(poll=lambda: 0)
        def start(self):
            if start_failure: raise OSError("do not leak")
            return {"model": DEFAULT_MODEL}
        def close(self): pass

    monkeypatch.setattr(model_driver, "H1Client", Client)
    result = model_driver.run_model_combat(descriptor=tmp_path / "sidecar.json", output=tmp_path / "model-driver.json",
                                          seed="AMIYA", max_decisions=10, timeout_seconds=60, backend_factory=Backend)
    return result, before, after, calls


def test_driver_completes_verified_combat_and_audit_rebuilds(tmp_path, monkeypatch):
    result, before, after, calls = setup_driver(monkeypatch, tmp_path)
    assert result["status"] == "passed" and result["one_combat_completed"]
    assert result["model_calls"] == 1 and result["native_action_count"] == 1
    assert calls[-1] == "env.close"
    assert verify_model_audit(tmp_path, [before, after], result)["valid"]


def test_unverified_native_action_never_passes(tmp_path, monkeypatch):
    result, _, _, calls = setup_driver(monkeypatch, tmp_path, unverified=True)
    assert result["status"] == "failed" and result["error"] == "NATIVE_ACTION_UNVERIFIED"
    assert calls[-1] == "env.close"


def test_start_failure_closes_pre_reset_worker(tmp_path, monkeypatch):
    result, _, _, calls = setup_driver(monkeypatch, tmp_path, start_failure=True)
    assert result["status"] == "failed" and result["error"] == "OSError"
    assert calls[-1] == "quit" and "env.reset" not in calls


def test_missing_audit_step_fails_verification(tmp_path, monkeypatch):
    result, before, after, _ = setup_driver(monkeypatch, tmp_path)
    audit = tmp_path / "model-audit.jsonl"
    audit.write_text("\n".join(audit.read_text().splitlines()[:-1]) + "\n")
    with pytest.raises(Exception, match="AUDIT_INCOMPLETE"):
        verify_model_audit(tmp_path, [before, after], result)
