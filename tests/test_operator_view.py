from __future__ import annotations

from copy import deepcopy

import pytest

from sts_harness.operator_channel import Operator, write_document
from sts_harness.operator_plan import PlanExecutor, StateView, _matches
from sts_harness.operator_view import decision_response, project_state, reconstruct_state
from test_operator_plan import FakeSession, action, plan, state


def save(directory, request_id, view, **fields):
    response = {"ok": True, "request_id": request_id, "state": view, **fields}
    (directory / "responses").mkdir(exist_ok=True)
    write_document(directory / "responses" / f"{request_id}.json", response)
    return response


def test_view_reconstructs_exact_request_with_interrupt_order_and_empty_delta(tmp_path):
    first = state([action()])
    first["observation"]["run"]["deck"] = [{"name": "preserved"}]
    first["observation"]["odd/key~"] = {"remove": 1}
    second = deepcopy(first)
    second["observation"]["odd/key~"] = {"new": [1, 2]}
    second["observation"]["run"]["gold"] = 80
    view = StateView()
    save(tmp_path, "01", view.render(first))
    # The later interrupt ID completes first and becomes the earlier plan's base.
    save(tmp_path, "03", view.render(second))
    requested = save(tmp_path, "02", view.render(second))
    later = state([], seq=3)
    save(tmp_path, "04", view.render(later))
    current, previous = reconstruct_state(tmp_path, requested)
    assert current == previous == second
    rendered = decision_response(tmp_path, requested)
    assert rendered["state"]["data"]["observation"]["run"]["gold"] == 80
    assert rendered["state"]["data"]["context"] == {"mode": "changes", "set": {}, "remove": []}
    restored = decision_response(tmp_path, requested, full_context=True)
    assert restored["state"]["data"]["context"]["set"]["deck"] == first["observation"]["run"]["deck"]


@pytest.mark.parametrize("damage", ["missing", "tampered"])
def test_broken_history_preserves_action_receipt_and_never_uses_latest_state(tmp_path, damage):
    view = StateView()
    baseline = save(tmp_path, "01", view.render(state([action()])))
    result = {"stop_reason": "PLAN_COMPLETE", "steps_completed": 1, "receipts": [{"verified": True}]}
    requested = save(tmp_path, "02", view.render(state([], seq=1)), result=result)
    if damage == "missing":
        (tmp_path / "responses" / "01.json").unlink()
    else:
        baseline["state"]["data"]["observation"]["run"]["gold"] = 999
        write_document(tmp_path / "responses" / "01.json", baseline)
    rendered = decision_response(tmp_path, requested)
    assert rendered["ok"] is True and rendered["result"] == result
    assert rendered["state"]["mode"] == "unavailable"
    assert "do not resubmit" in rendered["view_error"]


def test_unknown_outcome_stays_unavailable_without_history_read(tmp_path):
    response = {"ok": False, "request_id": "01", "result": {"stop_reason": "NATIVE_ACTION_OUTCOME_UNKNOWN"},
                "state": {"mode": "unavailable", "requires_observe": True}}
    rendered = decision_response(tmp_path, response)
    assert rendered["result"] == response["result"] and rendered["state"] == response["state"]
    assert not rendered["ok"] and not list(tmp_path.iterdir())


def test_projection_preserves_public_effects_and_only_removes_duplicate_presentation():
    card = {"card_instance_id": "c1", "name": "Attack", "damage": 6, "description": "Deal 6 damage", "retain": True}
    a = action(payload={"card_instance_id": "c1", "target_id": "m1"})
    a["presentation"] = {"name": "Attack", "damage": 12, "description": "Deal 6 damage", "price": 4}
    source = state([a])
    source["observation"]["combat"].update(hand=[card], monsters=[{"target_id": "m1", "intent_damage": 20}])
    source["observation"]["run"].update(deck=[card], relics=[{"counter": 7}])
    source["observation"]["map"] = {"nodes": [1, 2]}
    original = deepcopy(source)
    rendered = project_state(source)
    assert source == original
    assert rendered["observation"]["combat"] == source["observation"]["combat"]
    assert rendered["legal_actions"][0]["presentation"] == {"damage": 12, "price": 4}
    assert _matches(rendered["legal_actions"][0]["step"], a)
    # Restore moved fields: the entire public observation, not a truncated hand,
    # must survive. Native/decision identity and authority also remain intact.
    rebuilt = deepcopy(rendered["observation"])
    context = rendered["context"]["set"]
    rebuilt["map"] = context["map"]
    rebuilt["run"].update(deck=context["deck"], relics=context["relics"])
    assert rebuilt == source["observation"]
    assert rendered["authority"] == source["authority"]
    changed = deepcopy(source)
    changed["observation"]["run"]["relics"] = []
    del changed["observation"]["map"]
    update = project_state(changed, source)["context"]
    assert update == {"mode": "changes", "set": {"relics": []}, "remove": ["map"]}


def test_duplicate_labels_keep_exact_current_binding_instead_of_first_match():
    actions = [action("choose_option", label="Claim card reward", payload={"choice_id": f"d0_{i}"}, identity=f"a{i}")
               for i in range(2)]
    projected = project_state(state(actions, kind="combat_reward", turn=None))["legal_actions"]
    for i, entry in enumerate(projected):
        assert entry["binding"] == "current_decision_only"
        assert [a["action_id"] for a in actions if _matches(entry["step"], a)] == [f"a{i}"]
    duplicate = project_state(state([action(), action(identity="other")]))["legal_actions"]
    assert all(a["binding"] == "ambiguous" for a in duplicate)


def test_reward_sequence_uses_two_plans_for_six_actions_with_rotating_choice_ids():
    labels = ["Claim relic reward", "Claim gold reward", "Claim potion reward", "Claim card reward"]
    states = [state([action("choose_option", label=label, payload={"choice_id": f"d{i}_{j}"}, identity=f"a{i}_{j}")
                     for j, label in enumerate(labels[i:])], seq=i, kind="combat_reward", turn=None)
              for i in range(4)]
    states += [state([action("return_or_skip", label="Skip", payload={"semantic": "skip"})], seq=4, kind="card_reward", turn=None),
               state([action("proceed", label="Proceed")], seq=5, kind="combat_reward", turn=None),
               state([], seq=6, kind="map", turn=None)]
    session = FakeSession(states)
    operator = Operator(session)
    steps = [a["step"] for a in project_state(session.last_observe)["legal_actions"]]
    assert all("payload" not in s for s in steps)
    steps[-1]["yield_after"] = True
    first = operator.dispatch({"op": "plan", "plan": plan(steps)})
    assert first["result"]["steps_completed"] == 4
    assert first["result"]["stop_reason"] == "REQUESTED_YIELD"
    assert session.last_observe["observation"]["decision_kind"] == "card_reward"
    second = operator.dispatch({"op": "plan", "plan": {
        "expected_observation_hash": "sha256:obs4",
        "steps": [{"type": "return_or_skip", "label": "Skip"}, {"type": "proceed"}],
    }})
    assert second["result"]["steps_completed"] == 2
    assert second["counters"] == {"operator_requests": 2, "plan_requests": 2, "plan_budget": 80, "verified_actions": 6}
    assert session.call_counts == {"sts_submit_actions": 6}


def test_selection_confirmation_and_proceed_use_one_plan_without_template_id():
    states = [state([action("select_cards", label="Select card", payload={"card_instance_ids": ["c1"], "confirm": False,
                    "selection_template_id": "d0_selection"})], kind="grid_select", turn=None),
              state([action("select_cards", label="Confirm card selection", payload={"card_instance_ids": [], "confirm": True,
                    "selection_template_id": "d1_selection"})], seq=1, kind="grid_select", turn=None),
              state([action("proceed", label="Proceed")], seq=2, kind="rest", turn=None),
              state([], seq=3, kind="map", turn=None)]
    step = project_state(states[0])["legal_actions"][0]["step"]
    assert "selection_template_id" not in step["payload"]
    session = FakeSession(states)
    result = PlanExecutor(session).execute(plan([step, {"type": "select_cards", "payload": {"confirm": True}}, {"type": "proceed"}]))
    assert result["completed"] and result["steps_completed"] == 3
    assert session.call_counts == {"sts_submit_actions": 3}
