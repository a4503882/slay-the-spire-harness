import json
from copy import deepcopy
from pathlib import Path

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.legal_actions import NativeAction
from sts_harness.observation import StateNormalizer
from sts_harness.transition import StateSnapshot

from h1b_fixtures import card, relic
from test_action_verify import _snapshot
from test_legal_actions import combat_raw


CHOICES = {
    "BecomeAlmighty": ("Strength", "POWER", 3, 4),
    "FameAndFortune": ("gold", "SKILL", 25, 30),
    "LiveForever": ("Plated Armor", "POWER", 6, 8),
}


def wish_snapshots(selected="BecomeAlmighty", *, upgraded=False, initial=0, spoon=False):
    before_raw = combat_raw()
    game = before_raw["game_state"]
    game["class"] = "WATCHER"
    wish = card("Wish", "wish", card_type="SKILL", target=False)
    wish.update(cost=3, base_cost=3, cost_for_turn=3, upgrades=int(upgraded), exhausts=True)
    game["deck"].append(deepcopy(wish))
    combat = game["combat_state"]
    combat["card_in_play"] = wish
    effect, _, normal_amount, upgraded_amount = CHOICES[selected]
    amount = upgraded_amount if upgraded else normal_amount
    if effect == "gold":
        game["gold"] = initial
    elif initial:
        combat["player"]["powers"] = [{"id": effect, "amount": initial}]
    if spoon:
        game["relics"] = [relic("Strange Spoon")]
    choices = []
    for choice_id, (_, card_type, normal, upgrade) in CHOICES.items():
        choice = card(choice_id, "choice-" + choice_id, card_type=card_type, target=False)
        choice.update(cost=-2, base_cost=-2, cost_for_turn=-2, rarity="SPECIAL",
                      magic_number=upgrade if upgraded else normal, upgrades=int(upgraded))
        choices.append(choice)
    game.update(screen_type="CARD_REWARD", screen_name="CARD_REWARD", is_screen_up=True,
                choice_list=list(CHOICES),
                screen_state={"cards": choices, "skip_available": False, "bowl_available": False})
    before_raw["available_commands"] = ["choose", "state"]
    after_raw = deepcopy(before_raw)
    after_game = after_raw["game_state"]
    after_combat = after_game["combat_state"]
    after_game.update(screen_type="NONE", screen_name="NONE", is_screen_up=False,
                      choice_list=[], screen_state={})
    after_combat["discard_pile" if spoon else "exhaust_pile"].append(after_combat.pop("card_in_play"))
    if effect == "gold":
        after_game["gold"] += amount
    else:
        after_combat["player"]["powers"] = [{"id": effect, "amount": initial + amount}]
    after_raw["available_commands"] = ["play", "end", "state"]
    normalizer = StateNormalizer("ep_wish", "native_wish")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(a for a in legal.native_actions.values()
                  if a.selector.get("card", {}).get("card_id") == selected)
    return action, before, after


def test_captured_a20_wish_strength_choice_is_proven_from_public_states():
    fixture = json.loads((Path(__file__).parent / "fixtures/wish_choice_live.json").read_text(encoding="utf-8"))
    before, after = [StateSnapshot(o["state_seq"], {}, "", o, {})
                     for o in (fixture["before"], fixture["after"])]
    verified, proof = verify_action_effect(NativeAction(**fixture["action"]), before, after)
    assert verified
    assert proof["pre_state_seq"] == 1494 and proof["post_state_seq"] == 1495
    assert proof["pre_effect_amount"] == 0 and proof["post_effect_amount"] == 3
    assert proof["wish_card_instance_id"] == "card_00065"
    assert proof["wish_post_location"] == "exhaust_pile"
    assert proof["post_observation_hash"] == "sha256:99345eabbdcfe358241c3dda1b5b95dc6f7de3bded1cff5825ac5cf4bcd38f86"


@pytest.mark.parametrize("selected", CHOICES)
@pytest.mark.parametrize("upgraded", [False, True])
@pytest.mark.parametrize("initial", [0, 5])
def test_wish_choices_verify_the_exact_visible_effect_without_acquiring_a_card(selected, upgraded, initial):
    action, before, after = wish_snapshots(selected, upgraded=upgraded, initial=initial)
    verified, proof = verify_action_effect(action, before, after)
    assert verified
    assert proof["card_destination"] == "wish_effect"
    assert proof["wish_choice_completed"] is True
    assert proof["post_effect_amount"] - proof["pre_effect_amount"] == proof["expected_effect_delta"]
    assert before.observation["run"]["deck"] == after.observation["run"]["deck"]


@pytest.mark.parametrize("selected", CHOICES)
def test_wish_can_discard_via_strange_spoon(selected):
    action, before, after = wish_snapshots(selected, spoon=True)
    verified, proof = verify_action_effect(action, before, after)
    assert verified and proof["wish_post_location"] == "discard_pile"


def test_wish_exhaust_triggers_may_draw_or_generate_a_card():
    action, before, after = wish_snapshots()
    after.observation["combat"]["hand"].append({"card_id": "Defend_P", "card_instance_id": "generated"})
    assert verify_action_effect(action, before, after)[0]


@pytest.mark.parametrize("identity", ["episode_id", "native_session_id", "run_id", "room_id", "combat_id"])
def test_wish_rejects_a_different_native_context(identity):
    action, before, after = wish_snapshots()
    after.observation[identity] = "different"
    assert not verify_action_effect(action, before, after)[0]


@pytest.mark.parametrize("invalid", [
    "wrong_delta", "missing_power", "duplicate_power", "different_turn", "same_sequence",
    "missing_turn", "choice_still_open", "screen_up", "missing_wish", "wrong_wish",
    "wish_still_in_play", "wrong_instance", "wrong_upgrade", "duplicate_settled_wish",
    "wish_also_in_hand", "discard_without_spoon", "changed_deck", "ordinary_reward",
    "wrong_choices", "playable_choice", "wrong_choice_id", "selector_mismatch", "missing_amount",
])
def test_wish_rejects_incomplete_or_unrelated_evidence(invalid):
    action, before, after = wish_snapshots()
    pre, post = before.observation["combat"], after.observation["combat"]
    reward = before.observation["screen"]["card_reward"]
    if invalid == "wrong_delta":
        post["player"]["powers"][0]["amount"] += 1
    elif invalid == "missing_power":
        post["player"]["powers"] = []
    elif invalid == "duplicate_power":
        post["player"]["powers"] *= 2
    elif invalid == "different_turn":
        post["turn"] += 1
    elif invalid == "same_sequence":
        after = StateSnapshot(before.state_seq, after.raw, after.raw_export_hash, after.observation, after.legal_actions)
    elif invalid == "missing_turn":
        del post["turn"]
    elif invalid == "choice_still_open":
        after.observation["screen"] = deepcopy(before.observation["screen"])
        after.observation["decision_kind"] = "card_reward"
    elif invalid == "screen_up":
        after.observation["screen"]["is_screen_up"] = True
    elif invalid == "missing_wish":
        del pre["card_in_play"]
    elif invalid == "wrong_wish":
        pre["card_in_play"]["card_id"] = "Discovery"
    elif invalid == "wish_still_in_play":
        post["card_in_play"] = deepcopy(pre["card_in_play"])
    elif invalid == "wrong_instance":
        post["exhaust_pile"][0]["card_instance_id"] = "another_wish"
    elif invalid == "wrong_upgrade":
        post["exhaust_pile"][0]["upgrades"] += 1
    elif invalid == "duplicate_settled_wish":
        post["exhaust_pile"] *= 2
    elif invalid == "wish_also_in_hand":
        post["hand"].append(deepcopy(post["exhaust_pile"][0]))
    elif invalid == "discard_without_spoon":
        post["discard_pile"] = post.pop("exhaust_pile")
    elif invalid == "changed_deck":
        after.observation["run"]["deck"].pop()
    elif invalid == "ordinary_reward":
        reward["skip_available"] = True
    elif invalid == "wrong_choices":
        reward["cards"][1]["card_id"] = "Vigilance"
    elif invalid == "playable_choice":
        reward["cards"][0]["cost"] = 1
    elif invalid == "wrong_choice_id":
        action.payload["choice_id"] = "another_choice"
    elif invalid == "selector_mismatch":
        action.selector["card"]["magic_number"] += 1
    elif invalid == "missing_amount":
        del reward["cards"][0]["magic_number"]
    assert not verify_action_effect(action, before, after)[0]


def test_wish_gold_rejects_an_incorrect_gold_delta():
    action, before, after = wish_snapshots("FameAndFortune")
    after.observation["run"]["gold"] -= 1
    assert not verify_action_effect(action, before, after)[0]
