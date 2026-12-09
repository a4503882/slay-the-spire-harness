from __future__ import annotations

from copy import deepcopy

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.legal_actions import build_legal_actions
from sts_harness.observation import StateNormalizer
from sts_harness.transition import make_snapshot

from test_legal_actions import combat_raw
from h1b_fixtures import card, potion, raw_state, relic, selection_card


def _snapshot(normalizer: StateNormalizer, raw: dict, state_seq: int):
    observation = normalizer.normalize(raw, state_seq)
    legal = build_legal_actions(raw, observation)
    return (
        make_snapshot(
            state_seq=state_seq,
            raw=raw,
            observation=observation,
            legal_actions=legal.document,
        ),
        legal,
    )


def neow_selection_states(mode="transform"):
    labels = ["Transform a card", "Obtain a relic"]
    before = raw_state("EVENT", room_type="NeowRoom", room_phase="EVENT",
                       choices=labels, screen_state={"event_id": "Neow Event", "event_name": "Neow",
                       "options": [{"text": label, "label": label, "disabled": False, "choice_index": i}
                                   for i, label in enumerate(labels)]})
    after = deepcopy(before)
    after["game_state"].update(screen_type="GRID", screen_name="GRID", choice_list=["Strike_R"],
        screen_state={"cards": [deepcopy(before["game_state"]["deck"][0])], "selected_cards": [],
                      "num_cards": 1, "any_number": False, "confirm_up": False,
                      "for_transform": mode == "transform", "for_upgrade": mode == "upgrade",
                      "for_purge": mode == "remove"})
    return before, after


@pytest.mark.parametrize("mode", ["transform", "remove", "upgrade"])
def test_neow_reward_can_open_required_selection_before_deck_changes(mode):
    raw_before, raw_after = neow_selection_states(mode)
    normalizer = StateNormalizer("ep_neow", "native_neow")
    before, legal = _snapshot(normalizer, raw_before, 1)
    after, _ = _snapshot(normalizer, raw_after, 2)
    verified, proof = verify_action_effect(next(iter(legal.native_actions.values())), before, after)
    assert verified
    assert proof["neow_reward_effect_visible"] is False
    assert proof["neow_reward_selection_opened"] is True
    assert proof["neow_selection_mode"] == mode


@pytest.mark.parametrize("change", ["same_state", "another_room", "another_run", "empty", "generic", "no_actions"])
def test_neow_does_not_accept_unrelated_or_unusable_selection(change):
    raw_before, raw_after = neow_selection_states()
    if change == "same_state":
        raw_after = deepcopy(raw_before)
    elif change == "another_room":
        raw_after["game_state"]["room_type"] = "ShopRoom"
    elif change == "empty":
        raw_after["game_state"]["screen_state"]["cards"] = []
    elif change == "generic":
        raw_after["game_state"]["screen_state"]["for_transform"] = False
    normalizer = StateNormalizer("ep_neow", "native_neow")
    before, legal = _snapshot(normalizer, raw_before, 1)
    after, _ = _snapshot(normalizer, raw_after, 2)
    if change == "another_run":
        after.observation["run_id"] = "different_run"
    elif change == "no_actions":
        after.legal_actions["actions"] = []
    assert verify_action_effect(next(iter(legal.native_actions.values())), before, after)[0] is False


def test_play_card_requires_the_selected_instance_to_leave_hand() -> None:
    normalizer = StateNormalizer("ep_test", "native_test")
    before, legal = _snapshot(normalizer, combat_raw(), 1)
    action = next(iter(legal.native_actions.values()))
    after_raw = deepcopy(combat_raw())
    after_raw["game_state"]["combat_state"]["hand"] = after_raw["game_state"]["combat_state"]["hand"][1:]
    after_raw["game_state"]["combat_state"]["player"]["energy"] = 2
    after, _ = _snapshot(normalizer, after_raw, 2)
    verified, proof = verify_action_effect(action, before, after)
    assert verified is True
    assert proof["pre_location"] == "hand"
    assert proof["post_location"] != "hand"


def test_play_card_rejects_an_unrelated_state_change() -> None:
    normalizer = StateNormalizer("ep_test", "native_test")
    before, legal = _snapshot(normalizer, combat_raw(), 1)
    action = next(iter(legal.native_actions.values()))
    after_raw = deepcopy(combat_raw())
    after_raw["game_state"]["combat_state"]["player"]["block"] = 1
    after, _ = _snapshot(normalizer, after_raw, 2)
    verified, _ = verify_action_effect(action, before, after)
    assert verified is False


def test_end_turn_requires_turn_advance_or_combat_end() -> None:
    normalizer = StateNormalizer("ep_test", "native_test")
    before, legal = _snapshot(normalizer, combat_raw(), 1)
    action = next(value for value in legal.native_actions.values() if value.action_type == "end_turn")
    after_raw = deepcopy(combat_raw())
    after_raw["game_state"]["combat_state"]["turn"] = 2
    after, _ = _snapshot(normalizer, after_raw, 2)
    verified, proof = verify_action_effect(action, before, after)
    assert verified is True
    assert proof["post_turn"] == 2


def test_grid_selection_can_be_proven_by_entering_native_confirm_stage() -> None:
    selectable = selection_card()
    before_raw = raw_state(
        "GRID",
        screen_state={
            "cards": [selectable],
            "selected_cards": [],
            "num_cards": 1,
            "any_number": False,
            "for_upgrade": False,
            "for_transform": False,
            "for_purge": True,
            "confirm_up": False,
        },
        choices=["strike"],
        commands=["choose", "cancel", "state"],
    )
    after_raw = deepcopy(before_raw)
    after_raw["game_state"]["screen_state"]["confirm_up"] = True
    after_raw["game_state"]["choice_list"] = []
    after_raw["available_commands"] = ["confirm", "cancel", "state"]
    normalizer = StateNormalizer("ep_grid", "native_grid")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(value for value in legal.native_actions.values() if value.action_type == "remove_card")
    verified, proof = verify_action_effect(action, before, after)
    assert verified is True
    assert proof["entered_confirm_stage"] is True


def test_end_turn_accepts_explicit_terminal_even_with_stale_combat_export() -> None:
    normalizer = StateNormalizer("ep_terminal", "native_terminal")
    before, legal = _snapshot(normalizer, combat_raw(), 1)
    action = next(value for value in legal.native_actions.values() if value.action_type == "end_turn")
    terminal_raw = deepcopy(combat_raw())
    terminal_raw["game_state"]["screen_type"] = "GAME_OVER"
    terminal_raw["game_state"]["screen_name"] = "DEATH"
    terminal_raw["game_state"]["screen_state"] = {"score": 88, "victory": False}
    terminal_raw["game_state"]["is_screen_up"] = True
    terminal_raw["game_state"]["current_hp"] = 0
    terminal_raw["game_state"]["combat_state"]["player"]["current_hp"] = 0
    terminal_raw["available_commands"] = ["proceed", "state"]
    after, _ = _snapshot(normalizer, terminal_raw, 2)
    verified, proof = verify_action_effect(action, before, after)
    assert verified is True
    assert proof["combat_ended"] is True


def test_in_combat_card_reward_is_verified_in_hand_not_master_deck() -> None:
    reward_card = {
        **deepcopy(combat_raw()["game_state"]["deck"][1]),
        "id": "Inflame",
        "name": "Inflame",
        "uuid": "generated-inflame",
        "type": "POWER",
        "has_target": False,
    }
    before_raw = combat_raw()
    before_raw["game_state"]["screen_type"] = "CARD_REWARD"
    before_raw["game_state"]["screen_name"] = "CARD_REWARD"
    before_raw["game_state"]["screen_state"] = {
        "cards": [reward_card],
        "skip_available": False,
        "bowl_available": False,
    }
    before_raw["game_state"]["choice_list"] = ["inflame"]
    before_raw["available_commands"] = ["choose", "state"]
    after_raw = combat_raw()
    after_raw["game_state"]["combat_state"]["hand"].append(reward_card)
    normalizer = StateNormalizer("ep_reward", "native_reward")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(value for value in legal.native_actions.values() if value.action_type == "choose_option")
    verified, proof = verify_action_effect(action, before, after)
    assert verified is True
    assert proof["card_destination"] == "combat_hand"


def _map_transition_snapshots(*, post_x: int | None):
    before_raw = raw_state(
        "MAP",
        screen_state={
            "current_node": {"x": 1, "y": 4, "symbol": "M"},
            "next_nodes": [
                {"x": 2, "y": 5, "symbol": "?"},
                {"x": 3, "y": 5, "symbol": "?"},
            ],
            "first_node_chosen": True,
            "boss_available": False,
        },
        choices=["x=2", "x=3"],
        commands=["choose", "state"],
    )
    before_raw["game_state"]["current_node"] = {"x": 1, "y": 4, "symbol": "M"}
    after_raw = raw_state(
        "EVENT",
        screen_state={
            "event_id": "Map Target",
            "event_name": "Map Target",
            "body_text": "Arrived",
            "options": [],
        },
        choices=[],
        commands=["state"],
        room_type="EventRoom",
        room_phase="EVENT",
    )
    after_raw["game_state"]["floor"] = 6
    if post_x is not None:
        after_raw["game_state"]["current_node"] = {"x": post_x, "y": 5, "symbol": "?"}
    normalizer = StateNormalizer("ep_map_target", "native_map_target")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(
        value
        for value in legal.native_actions.values()
        if value.payload.get("map_node_id") == "node_2_5"
    )
    return action, before, after


def test_map_action_rejects_an_explicit_different_target_even_when_room_changed() -> None:
    action, before, after = _map_transition_snapshots(post_x=3)

    verified, proof = verify_action_effect(action, before, after)

    assert verified is False
    assert proof["room_changed"] is True
    assert proof["target_conflicts"] is True
    assert proof["post_current_map_node_id"] == "node_3_5"


def test_map_action_requires_exact_target_evidence() -> None:
    matched_action, matched_before, matched_after = _map_transition_snapshots(post_x=2)
    missing_action, missing_before, missing_after = _map_transition_snapshots(post_x=None)

    matched, matched_proof = verify_action_effect(matched_action, matched_before, matched_after)
    missing, missing_proof = verify_action_effect(missing_action, missing_before, missing_after)

    assert matched is True
    assert matched_proof["target_matches"] is True
    assert missing is False
    assert missing_proof["target_evidence_available"] is False


def test_boss_map_action_requires_an_exact_boss_room_transition() -> None:
    before_raw = raw_state(
        "MAP",
        screen_state={
            "current_node": {"x": 2, "y": 14, "symbol": "R"},
            "next_nodes": [],
            "first_node_chosen": True,
            "boss_available": True,
        },
        choices=["boss"],
        commands=["choose", "state"],
        room_type="RestRoom",
    )
    before_raw["game_state"]["floor"] = 15
    before_raw["game_state"]["current_node"] = {"x": 2, "y": 14, "symbol": "R"}
    after_raw = raw_state(
        "NONE",
        commands=["play", "end", "state"],
        room_type="MonsterRoomBoss",
        room_phase="COMBAT",
    )
    after_raw["game_state"]["floor"] = 16
    after_raw["game_state"]["combat_state"] = deepcopy(
        combat_raw()["game_state"]["combat_state"]
    )
    normalizer = StateNormalizer("ep_boss_map", "native_boss_map")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(
        value
        for value in legal.native_actions.values()
        if value.action_type == "choose_map_node"
    )

    verified, proof = verify_action_effect(action, before, after)

    assert verified is True
    assert proof["boss_room_matches"] is True

    wrong_room_raw = deepcopy(after_raw)
    wrong_room_raw["game_state"]["room_type"] = "MonsterRoom"
    wrong_normalizer = StateNormalizer("ep_boss_map_wrong", "native_boss_map_wrong")
    wrong_before, wrong_legal = _snapshot(wrong_normalizer, before_raw, 1)
    wrong_after, _ = _snapshot(wrong_normalizer, wrong_room_raw, 2)
    wrong_action = next(
        value
        for value in wrong_legal.native_actions.values()
        if value.action_type == "choose_map_node"
    )

    wrong_verified, _ = verify_action_effect(wrong_action, wrong_before, wrong_after)
    assert wrong_verified is False


def _shop_purchase_states(*, item_kind="card", ceramic_fish=True, post_gold=179):
    shop_card = card("Consecrate", "shop-consecrate", price=50)
    shop_relic = relic("Bag of Marbles", price=50)
    shop_potion = potion("Fire Potion", price=50)
    inventory = {"cards": [], "relics": [], "potions": []}
    inventory[{"card": "cards", "relic": "relics", "potion": "potions"}[item_kind]] = [
        {"card": shop_card, "relic": shop_relic, "potion": shop_potion}[item_kind]
    ]
    before_raw = raw_state("SHOP_SCREEN", screen_state=inventory, choices=["purchase"],
                           commands=["choose", "leave", "state"], room_type="ShopRoom")
    before_raw["game_state"]["gold"] = 220
    if ceramic_fish:
        before_raw["game_state"]["relics"].append(relic("CeramicFish"))
    after_raw = deepcopy(before_raw)
    after_raw["game_state"]["gold"] = post_gold
    after_raw["game_state"]["screen_state"] = {"cards": [], "relics": [], "potions": []}
    after_raw["game_state"]["choice_list"] = []
    if item_kind == "card":
        after_raw["game_state"]["deck"].append(card("Consecrate", "purchased-consecrate"))
    elif item_kind == "relic":
        after_raw["game_state"]["relics"].append(relic("Bag of Marbles"))
    else:
        after_raw["game_state"]["potions"][0] = potion("Fire Potion")
    return before_raw, after_raw


def _verify_shop_purchase(before_raw, after_raw):
    normalizer = StateNormalizer("ep_shop_purchase", "native_shop_purchase")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(value for value in legal.native_actions.values() if value.action_type == "buy_item")
    return verify_action_effect(action, before, after)


@pytest.mark.parametrize("ceramic_fish,post_gold,expected", [
    (True, 179, True),
    (True, 170, False),
    (True, 178, False),
    (True, 180, False),
    (False, 170, True),
    (False, 179, False),
])
def test_card_purchase_requires_exact_price_and_owned_ceramic_fish_bonus(ceramic_fish, post_gold, expected):
    before_raw, after_raw = _shop_purchase_states(ceramic_fish=ceramic_fish, post_gold=post_gold)
    verified, proof = _verify_shop_purchase(before_raw, after_raw)
    assert verified is expected
    assert proof["gold_coherent"] is expected
    if ceramic_fish:
        assert proof["purchase_gold_bonus"] == 9
        assert proof["purchase_gold_bonus_relic"] == "CeramicFish"
    else:
        assert "purchase_gold_bonus" not in proof


@pytest.mark.parametrize("item_kind", ["relic", "potion"])
@pytest.mark.parametrize("post_gold,expected", [(170, True), (179, False)])
def test_ceramic_fish_does_not_refund_relic_or_potion_purchases(item_kind, post_gold, expected):
    before_raw, after_raw = _shop_purchase_states(item_kind=item_kind, post_gold=post_gold)
    verified, proof = _verify_shop_purchase(before_raw, after_raw)
    assert verified is expected
    assert "purchase_gold_bonus" not in proof


@pytest.mark.parametrize("change,post_gold", [
    (change, gold)
    for change in ("not_acquired", "wrong_card", "two_cards", "fish_removed")
    for gold in (170, 179)
] + [("fish_added", 179)])
def test_ceramic_fish_bonus_rejects_unrelated_or_multiple_acquisitions(change, post_gold):
    before_raw, after_raw = _shop_purchase_states(post_gold=post_gold)
    if change == "not_acquired":
        after_raw["game_state"]["deck"].pop()
    elif change == "wrong_card":
        after_raw["game_state"]["deck"][-1] = card("Halt", "purchased-halt")
    elif change == "two_cards":
        after_raw["game_state"]["deck"].append(card("Consecrate", "extra-consecrate"))
    elif change == "fish_added":
        before_raw["game_state"]["relics"].pop()
    else:
        after_raw["game_state"]["relics"].pop()
    verified, _ = _verify_shop_purchase(before_raw, after_raw)
    assert verified is False
