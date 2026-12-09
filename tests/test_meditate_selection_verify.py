from copy import deepcopy

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.observation import StateNormalizer

from h1b_fixtures import card
from test_action_verify import _snapshot
from test_legal_actions import combat_raw


def meditate_scry_snapshots(maximum=1):
    before_raw = combat_raw()
    game = before_raw["game_state"]
    combat = game["combat_state"]
    retrieved = [card("InnerPeace", "retrieve-inner", card_type="SKILL", target=False)]
    if maximum == 2:
        retrieved.insert(0, card("Protect", "retrieve-protect", card_type="SKILL", target=False))
    combat.update(turn=3, discard_pile=deepcopy(retrieved),
                  card_in_play=card("Meditate", "meditate", card_type="SKILL", target=False))
    combat["player"].update(stance={"id": "Neutral"}, powers=[{"id": "WireheadingPower", "amount": 3}])
    game.update(screen_type="GRID", screen_name="GRID", is_screen_up=True,
                choice_list=[c["name"] for c in retrieved],
                screen_state={"cards": retrieved, "selected_cards": retrieved[:-1],
                              "num_cards": maximum, "any_number": False, "confirm_up": False})
    before_raw["available_commands"] = ["choose", "state"]
    after_raw = deepcopy(before_raw)
    after_game = after_raw["game_state"]
    after_combat = after_game["combat_state"]
    after_combat.update(turn=4, discard_pile=[after_combat.pop("card_in_play")])
    after_combat["hand"].extend(deepcopy(retrieved))
    after_combat["player"]["stance"] = {"id": "Calm"}
    after_game["screen_state"] = {
        "cards": [card("Eruption", "scry-eruption")], "selected_cards": [],
        "num_cards": 3, "any_number": True, "confirm_up": False, "for_scry": True,
    }
    after_game["choice_list"] = ["Eruption"]
    normalizer = StateNormalizer("ep_meditate", "native_meditate")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(a for a in legal.native_actions.values() if a.action_type == "select_cards")
    return action, before, after


@pytest.mark.parametrize("maximum", [1, 2])
def test_meditate_retrieval_completes_before_next_turn_scry(maximum):
    action, before, after = meditate_scry_snapshots(maximum)
    verified, proof = verify_action_effect(action, before, after)
    assert verified
    assert proof["meditate_retrieval_before_scry"] is True
    assert proof["left_selection_screen"] is False
    assert proof["entered_confirm_stage"] is False
    assert proof["post_selected_ids"] == []


@pytest.mark.parametrize("identity", ["episode_id", "native_session_id", "run_id", "room_id", "combat_id"])
def test_meditate_retrieval_rejects_other_native_context(identity):
    action, before, after = meditate_scry_snapshots()
    after.observation[identity] = "different"
    assert not verify_action_effect(action, before, after)[0]


@pytest.mark.parametrize("invalid", [
    "unchanged_sequence", "same_turn", "skipped_turn", "missing_turn", "wrong_stance",
    "wrong_active_card", "wrong_pre_mode", "wrong_post_mode", "not_selectable",
    "not_in_discard", "not_in_hand", "still_in_discard", "different_instance",
    "different_card", "different_upgrade", "duplicate_in_hand", "incomplete_selection",
])
def test_meditate_retrieval_rejects_incomplete_or_unrelated_evidence(invalid):
    action, before, after = meditate_scry_snapshots()
    pre, post = before.observation["combat"], after.observation["combat"]
    selected_id = action.payload["card_instance_ids"][0]
    target = next(c for c in post["hand"] if c["card_instance_id"] == selected_id)
    if invalid == "unchanged_sequence":
        after = type(after)(before.state_seq, after.raw, after.raw_export_hash, after.observation, after.legal_actions)
    elif invalid == "same_turn":
        post["turn"] = pre["turn"]
    elif invalid == "skipped_turn":
        post["turn"] += 1
    elif invalid == "missing_turn":
        del post["turn"]
    elif invalid == "wrong_stance":
        post["player"]["stance"]["stance_id"] = "Wrath"
    elif invalid == "wrong_active_card":
        pre["card_in_play"]["card_id"] = "ThinkingAhead"
    elif invalid == "wrong_pre_mode":
        before.observation["screen"]["selection"]["mode"] = "remove"
    elif invalid == "wrong_post_mode":
        after.observation["screen"]["selection"]["mode"] = "upgrade"
    elif invalid == "not_selectable":
        before.observation["screen"]["selection"]["cards"] = []
    elif invalid == "not_in_discard":
        pre["discard_pile"] = []
    elif invalid == "not_in_hand":
        post["hand"].remove(target)
    elif invalid == "still_in_discard":
        post["discard_pile"].append(deepcopy(target))
    elif invalid == "different_instance":
        target["card_instance_id"] = "other-instance"
    elif invalid == "different_card":
        target["card_id"] = "Protect"
    elif invalid == "different_upgrade":
        target["upgrades"] += 1
    elif invalid == "duplicate_in_hand":
        post["hand"].append(deepcopy(target))
    elif invalid == "incomplete_selection":
        before.observation["screen"]["selection"].update(minimum=2, maximum=2)
    assert not verify_action_effect(action, before, after)[0]


def test_upgraded_meditate_requires_both_selected_instances_in_hand():
    action, before, after = meditate_scry_snapshots(2)
    first_id = before.observation["screen"]["selection"]["selected_cards"][0]["card_instance_id"]
    after.observation["combat"]["hand"] = [c for c in after.observation["combat"]["hand"]
                                            if c["card_instance_id"] != first_id]
    assert not verify_action_effect(action, before, after)[0]
