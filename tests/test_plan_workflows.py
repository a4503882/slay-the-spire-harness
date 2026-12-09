from copy import deepcopy

import pytest

from sts_harness.operator_plan import PlanExecutor
from test_operator_plan import FakeSession, action, plan, state


def public(actions, kind, screen, *, seq=0, room="r1", gold=100, deck=None, current=None):
    result = state(actions, seq=seq, kind=kind, turn=None, room=room, gold=gold)
    obs = result["observation"]
    obs["screen"] = deepcopy(screen)
    obs["run"].update(act=3, deck=deepcopy(deck if deck is not None else [{"card_instance_id": "remove", "card_id": "Strike"}, {"card_instance_id": "keep", "card_id": "Defend"}]))
    obs["map"] = {"current_node": {"map_node_id": current} if current else None}
    return result


def execute(states, step):
    session = FakeSession(states)
    return PlanExecutor(session).execute(plan([step])), session


@pytest.mark.parametrize("kind,payload,field", [
    ("choose_map_node", {"node_id": "node_1_2"}, "node_id"),
    ("play_card", {"card_instance_id": 2}, "card_instance_id"),
    ("select_cards", {"card_instance_ids": "x"}, "card_instance_ids"),
    ("select_cards", {"card_instance_ids": ["x", "x"]}, "card_instance_ids"),
    ("select_cards", {"confirm": 1}, "confirm"),
    ("end_turn", {"retry": True}, "retry"),
    ("shop_remove", {"card_instance_id": "x"}, "max_price"),
    ("shop_remove", {"card_instance_id": "x", "max_price": True}, "max_price"),
    ("navigate", {"map_node_id": "node_1_2", "open_on_arrival": "event"}, "open_on_arrival"),
])
def test_invalid_suffix_has_precise_field_and_zero_native_submits(kind, payload, field):
    session = FakeSession([state([action()])])
    with pytest.raises(ValueError, match=rf"steps\[1\].payload.{field}"):
        PlanExecutor(session).execute(plan([{"type": "play_card"}, {"type": kind, "payload": payload}]))
    assert session.submissions == []


def removal_states(*, confirmation=False, price=75):
    opening = action("choose_option", payload={"choice_id": "purge"}, price=price)
    opening["selector"] = {"semantic": "open_card_removal"}
    selection = action("remove_card", payload={"card_instance_id": "remove"}, identity="select")
    confirm = action("select_cards", payload={"card_instance_ids": ["remove"], "confirm": True}, identity="confirm")
    shop = {"shop": {"phase": "inventory", "purge_cost": price, "purge_available": True}}
    grid = {"selection": {"mode": "remove", "selected_cards": [], "confirm_up": False}}
    rows = [public([opening], "shop", shop), public([selection], "grid_select", grid, seq=1)]
    if confirmation:
        rows.append(public([confirm], "grid_select", {"selection": {"mode": "remove", "selected_cards": [{"card_instance_id": "remove"}], "confirm_up": True}}, seq=2))
    rows.append(public([], "shop", {"shop": {"phase": "inventory", "purge_available": False}}, seq=len(rows), gold=100-price, deck=[{"card_instance_id": "keep", "card_id": "Defend"}]))
    return rows


@pytest.mark.parametrize("confirmation", [False, True])
def test_shop_remove_handles_native_selection_and_only_necessary_confirmation(confirmation):
    result, session = execute(removal_states(confirmation=confirmation), {"type": "shop_remove", "payload": {"card_instance_id": "remove", "max_price": 75}})
    assert result["completed"] and result["steps_completed"] == 1
    assert result["native_actions_verified"] == 2 + confirmation
    assert len(session.submissions) == 2 + confirmation
    assert all(r["verified"] for r in result["receipts"])


@pytest.mark.parametrize("mutation", ["price", "gold", "other_card", "wrong_card", "missing_confirm", "empty_selected", "different_selected", "unchanged_after_confirm", "new_choice", "room"])
def test_shop_remove_stops_on_price_identity_confirmation_and_settlement(mutation):
    rows = removal_states(confirmation=True)
    if mutation == "price":
        rows[0]["observation"]["screen"]["shop"]["purge_cost"] = 76
    elif mutation == "gold":
        rows[-1]["observation"]["run"]["gold"] = 26
    elif mutation == "other_card":
        rows[-1]["observation"]["run"]["deck"][0]["card_id"] = "Other"
    elif mutation == "wrong_card":
        rows[1]["legal_actions"]["actions"][0]["payload"]["card_instance_id"] = "keep"
    elif mutation == "missing_confirm":
        rows[2]["legal_actions"]["actions"] = []
    elif mutation == "empty_selected":
        rows[2]["observation"]["screen"]["selection"]["selected_cards"] = []
    elif mutation == "different_selected":
        rows[2]["observation"]["screen"]["selection"]["selected_cards"] = [{"card_instance_id": "keep"}]
    elif mutation == "unchanged_after_confirm":
        rows[-1] = deepcopy(rows[2])
    elif mutation == "new_choice":
        rows[1]["observation"]["screen"]["selection"]["mode"] = "transform"
    else:
        rows[-1]["observation"]["room_id"] = "different"
    result, session = execute(rows, {"type": "shop_remove", "payload": {"card_instance_id": "remove", "max_price": 75}})
    assert not result["completed"]
    assert len(session.submissions) <= (0 if mutation == "price" else 3)
    if mutation in {"empty_selected", "different_selected"}:
        assert result["stop_reason"] == "WORKFLOW_NOT_VERIFIED"
        assert len(session.submissions) == 2


def map_state(seq=1):
    a = action("choose_map_node", payload={"map_node_id": "node_2_3"}, identity="route")
    return public([a], "map", {}, seq=seq)


def arrival(seq=2, kind="shop", current="node_2_3"):
    a = action("choose_option", payload={"choice_id": "merchant"}, identity="open")
    return public([a], kind, {"shop": {"phase": "entrance"}}, seq=seq, room="r2", current=current)


def navigate_step(**payload):
    return {"type": "navigate", "payload": {"map_node_id": "node_2_3", **payload}}


def test_navigate_closes_shop_enters_only_authorized_node_and_stops_on_arrival():
    leave = action("return_or_skip", payload={"semantic": "return"})
    result, session = execute([public([leave], "shop", {"shop": {"phase": "inventory"}}), map_state(), arrival()], navigate_step())
    assert result["completed"] and result["stop_reason"] == "TARGET_ROOM_ENTERED"
    assert len(session.submissions) == 2


def test_navigate_opens_shop_only_with_explicit_arrival_option_and_yields_new_inventory():
    rows = [map_state(seq=0), arrival(seq=1), public([], "shop", {"shop": {"phase": "inventory"}}, seq=2, room="r2", current="node_2_3")]
    result, session = execute(rows, navigate_step(open_on_arrival="shop"))
    assert result["completed"] and result["stop_reason"] == "NEW_DECISION"
    assert len(session.submissions) == 2


@pytest.mark.parametrize("extra", [False, True])
def test_navigate_handles_event_with_or_without_extra_pure_closeout(extra):
    option = {"choice_id": "leave", "label": "离开", "text": "[离开]", "disabled": False}
    choose = action("choose_option", payload={"choice_id": "leave"})
    rows = [map_state(seq=0), arrival(seq=1)]
    if extra:
        rows = [public([choose], "event", {"room_phase": "EVENT", "event": {"options": [option]}}), map_state(), arrival()]
    result, session = execute(rows, navigate_step())
    assert result["completed"] and len(session.submissions) == 1 + extra


@pytest.mark.parametrize("options", [
    [{"choice_id": "leave", "label": "离开", "text": "[离开]失去10金币", "disabled": False}],
    [{"choice_id": "leave", "label": "离开", "text": "[离开]", "disabled": False}, {"choice_id": "other", "label": "别的", "text": "[别的]", "disabled": False}],
])
def test_navigate_does_not_choose_event_cost_or_multiple_options(options):
    result, session = execute([public([action("choose_option", payload={"choice_id": "leave"})], "event", {"room_phase": "EVENT", "event": {"options": options}})], navigate_step())
    assert result["stop_reason"] == "NEEDS_DECISION" and session.submissions == []


def test_pending_unclaimable_potion_reward_is_still_a_decision():
    result, session = execute([public([action("proceed")], "combat_reward", {"room_phase": "COMPLETE", "combat_reward": {"rewards": [{"reward_type": "POTION"}]}})], navigate_step())
    assert result["stop_reason"] == "NEEDS_DECISION_REWARDS" and session.submissions == []


@pytest.mark.parametrize("kind,screen", [("rest", {"room_phase": "COMPLETE", "rest": {"has_rested": True}}), ("treasure", {"room_phase": "COMPLETE", "treasure": {"chest_open": True}, "combat_reward": {"rewards": []}})])
def test_completed_rest_and_explicitly_empty_open_chest_allow_only_proceed(kind, screen):
    result, session = execute([public([action("proceed")], kind, screen), map_state(), arrival()], navigate_step())
    assert result["completed"] and len(session.submissions) == 2


@pytest.mark.parametrize("case", ["bad_target", "wrong_arrival", "new_reward", "unverified", "unknown"])
def test_navigate_wrong_target_new_choice_or_uncertain_result_never_retries(case):
    rows = [map_state(seq=0), arrival(seq=1)]
    if case == "bad_target":
        rows[0]["legal_actions"]["actions"][0]["payload"]["map_node_id"] = "other"
    if case == "wrong_arrival":
        rows[1]["observation"]["map"]["current_node"]["map_node_id"] = "other"
    if case == "new_reward":
        rows[1]["observation"]["decision_kind"] = "combat_reward"
    session = FakeSession(rows)
    if case == "unverified":
        session.verified = False
    if case == "unknown":
        session.error = RuntimeError("unknown native outcome")
    result = PlanExecutor(session).execute(plan([navigate_step(open_on_arrival="shop")]))
    assert not result["completed"] and len(session.submissions) <= 1


@pytest.mark.parametrize("kind,screen,action_kind,after", [
    ("shop", {"shop": {"phase": "entrance"}}, "choose_option", {"shop": {"phase": "inventory"}}),
])
def test_explicit_open_returns_new_choice_and_never_claims_it(kind, screen, action_kind, after):
    next_kind = "shop" if kind == "shop" else "combat_reward"
    step = {"type": "open_shop" if kind == "shop" else "open_chest"}
    rows = [public([action(action_kind)], kind, screen), public([action("choose_option")], next_kind, after, seq=1)]
    result, session = execute(rows, step)
    assert result["completed"] and result["stop_reason"] == "NEW_DECISION" and len(session.submissions) == 1


def chest_entry(*, seq=0, room="r1", choices=None):
    choices = choices if choices is not None else [{"choice_id": "chest_open", "label": "open"}]
    actions = [action("choose_option", payload={"choice_id": c["choice_id"]}, label=c["label"], identity=c["choice_id"])
               for c in choices]
    actions.append(action("proceed", label="Proceed", identity="leave_chest"))
    return public(actions, "treasure", {"room_phase": "COMPLETE", "treasure": {"chest_open": False},
                                        "choices": choices}, seq=seq, room=room, current="node_2_3")


@pytest.mark.parametrize("navigate", [False, True])
@pytest.mark.parametrize("after_kind", ["combat_reward", "treasure"])
def test_chest_open_uses_open_choice_instead_of_simultaneously_legal_proceed(navigate, after_kind):
    room = "r2" if navigate else "r1"
    entry = chest_entry(seq=int(navigate), room=room)
    revealed = {"combat_reward": {"rewards": [{"reward_type": "RELIC"}]}} if after_kind == "combat_reward" else {"treasure": {"chest_open": True}}
    rows = ([map_state(seq=0)] if navigate else []) + [entry, public([action("choose_option")], after_kind, revealed, seq=2, room=room, current="node_2_3")]
    result, session = execute(rows, navigate_step(open_on_arrival="chest") if navigate else {"type": "open_chest"})
    assert result["completed"] and result["stop_reason"] == "NEW_DECISION"
    assert len(session.submissions) == 1 + navigate
    assert session.submissions[-1][0] == ["chest_open"]
    assert all(ids != ["leave_chest"] for ids, _ in session.submissions)


@pytest.mark.parametrize("choices,reason", [
    ([], "NEEDS_DECISION_ACTION_UNAVAILABLE"),
    ([{"choice_id": "other", "label": "leave"}], "NEEDS_DECISION_ACTION_UNAVAILABLE"),
    ([{"choice_id": "open1", "label": "open"}, {"choice_id": "open2", "label": "open"}], "ACTION_AMBIGUOUS"),
])
def test_chest_open_never_falls_back_to_proceed_when_open_is_missing_or_ambiguous(choices, reason):
    result, session = execute([chest_entry(choices=choices)], {"type": "open_chest"})
    assert result["stop_reason"] == reason and session.submissions == []


@pytest.mark.parametrize("navigate", [False, True])
def test_chest_open_rejects_map_as_opening_result_without_retry(navigate):
    room = "r2" if navigate else "r1"
    rows = ([map_state(seq=0)] if navigate else []) + [chest_entry(seq=int(navigate), room=room),
            public([], "map", {}, seq=2, room=room, current="node_2_3")]
    result, session = execute(rows, navigate_step(open_on_arrival="chest") if navigate else {"type": "open_chest"})
    assert not result["completed"] and result["stop_reason"] == "WORKFLOW_NOT_VERIFIED"
    assert len(session.submissions) == 1 + navigate
    assert session.submissions[-1][0] == ["chest_open"]


def test_regular_plan_keeps_original_room_boundary_after_native_navigation():
    session = FakeSession([map_state(seq=0), arrival(seq=1)])
    result = PlanExecutor(session).execute(plan([{"type": "choose_map_node", "payload": {"map_node_id": "node_2_3"}}, {"type": "choose_option"}]))
    assert result["stop_reason"] == "ROOM_OR_RUN_CHANGED" and len(session.submissions) == 1


def test_boss_requires_the_explicit_current_boss_node_id_and_stops_after_entry():
    boss = action("choose_map_node", payload={"map_node_id": "boss_act_3"})
    boss["selector"] = {"boss": True}
    entered = public([], "combat", {"room_type": "MonsterRoomBoss", "room_phase": "COMBAT"}, seq=1, room="boss")
    result, session = execute([public([boss], "map", {}), entered], {"type": "navigate", "payload": {"map_node_id": "boss_act_3"}})
    assert result["stop_reason"] == "TARGET_ROOM_ENTERED" and len(session.submissions) == 1
    result, session = execute([public([boss], "map", {})], navigate_step())
    assert result["stop_reason"] == "NEEDS_DECISION_TARGET_UNAVAILABLE" and session.submissions == []


def test_missing_empty_reward_evidence_on_open_chest_cannot_abandon_reward():
    screen = {"room_phase": "COMPLETE", "treasure": {"chest_open": True}}
    result, session = execute([public([action("proceed")], "treasure", screen)], navigate_step())
    assert result["stop_reason"] == "NEEDS_DECISION" and session.submissions == []


def test_workflow_substep_cap_is_finite_even_with_verified_repeated_closeout():
    leave = action("return_or_skip", payload={"semantic": "return"})
    rows = [public([leave], "shop", {"shop": {"phase": "inventory"}}, seq=i) for i in range(10)]
    result, session = execute(rows, navigate_step())
    assert result["stop_reason"] == "WORKFLOW_STEP_LIMIT" and len(session.submissions) == 8
