from copy import deepcopy

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.observation import StateNormalizer

from h1b_fixtures import card
from test_action_verify import _snapshot
from test_legal_actions import combat_raw


def stance_choice_snapshots(selected="Wrath", initial="Neutral"):
    before_raw = combat_raw()
    game = before_raw["game_state"]
    game["class"] = "WATCHER"
    game["combat_state"]["player"]["stance"] = {"id": initial}
    choices = []
    for stance in ("Wrath", "Calm"):
        choice = card(stance, f"choice-{stance}", card_type="STATUS", target=False)
        choice.update(cost=-2, base_cost=-2, cost_for_turn=-2, is_playable=False)
        choices.append(choice)
    game.update(screen_type="CARD_REWARD", screen_name="CARD_REWARD", is_screen_up=True,
                choice_list=["Wrath", "Calm"],
                screen_state={"cards": choices, "skip_available": False, "bowl_available": False})
    before_raw["available_commands"] = ["choose", "state"]
    after_raw = deepcopy(before_raw)
    after_raw["game_state"].update(screen_type="NONE", screen_name="NONE", is_screen_up=False,
                                   choice_list=[], screen_state={})
    after_raw["game_state"]["combat_state"]["player"]["stance"] = {"id": selected}
    after_raw["available_commands"] = ["play", "end", "state"]
    normalizer = StateNormalizer("ep_stance", "native_stance")
    before, legal = _snapshot(normalizer, before_raw, 1)
    after, _ = _snapshot(normalizer, after_raw, 2)
    action = next(a for a in legal.native_actions.values()
                  if a.selector.get("card", {}).get("card_id") == selected)
    return action, before, after


@pytest.mark.parametrize("initial", ["Neutral", "Calm", "Wrath"])
@pytest.mark.parametrize("selected", ["Wrath", "Calm"])
def test_stance_choice_verifies_selected_stance_without_adding_a_card(initial, selected):
    action, before, after = stance_choice_snapshots(selected, initial)
    verified, proof = verify_action_effect(action, before, after)
    assert verified
    assert before.observation["combat"]["hand"] == after.observation["combat"]["hand"]
    assert before.observation["run"]["deck"] == after.observation["run"]["deck"]
    assert proof["card_destination"] == "player_stance"
    assert proof["expected_stance_id"] == proof["post_stance_id"] == selected
    assert proof["stance_choice_completed"] is True


def test_stance_choice_allows_rushdown_draw_and_calm_exit_energy():
    action, before, after = stance_choice_snapshots("Wrath", "Calm")
    after.observation["combat"]["hand"].append({"card_id": "Defend_P"})
    after.observation["combat"]["player"]["energy"] += 2
    assert verify_action_effect(action, before, after)[0]


@pytest.mark.parametrize("changed_identity", ["episode_id", "native_session_id", "run_id", "room_id", "combat_id"])
def test_stance_choice_rejects_a_different_native_context(changed_identity):
    action, before, after = stance_choice_snapshots()
    after.observation[changed_identity] = "different"
    assert not verify_action_effect(action, before, after)[0]


@pytest.mark.parametrize("invalid", ["wrong_stance", "same_sequence", "different_turn", "missing_turn",
                                  "missing_combat", "selection_open", "screen_up", "wrong_character"])
def test_stance_choice_rejects_unsettled_or_unrelated_changes(invalid):
    action, before, after = stance_choice_snapshots()
    if invalid == "wrong_stance":
        after.observation["combat"]["player"]["stance"]["stance_id"] = "Calm"
    elif invalid == "same_sequence":
        after = type(after)(before.state_seq, after.raw, after.raw_export_hash,
                            after.observation, after.legal_actions)
    elif invalid == "different_turn":
        after.observation["combat"]["turn"] += 1
    elif invalid == "missing_turn":
        del after.observation["combat"]["turn"]
    elif invalid == "missing_combat":
        after.observation["combat"] = None
    elif invalid == "selection_open":
        after.observation["decision_kind"] = "card_reward"
        after.observation["screen"] = deepcopy(before.observation["screen"])
    elif invalid == "screen_up":
        after.observation["screen"]["is_screen_up"] = True
    elif invalid == "wrong_character":
        after.observation["run"]["character_id"] = "IRONCLAD"
    assert not verify_action_effect(action, before, after)[0]


@pytest.mark.parametrize("invalid", ["ordinary_reward", "wrong_cards", "playable_cards"])
def test_unrelated_card_rewards_cannot_use_stance_only_evidence(invalid):
    action, before, after = stance_choice_snapshots()
    reward = before.observation["screen"]["card_reward"]
    if invalid == "ordinary_reward":
        reward["skip_available"] = True
    elif invalid == "wrong_cards":
        reward["cards"][1]["card_id"] = "Vigilance"
    elif invalid == "playable_cards":
        reward["cards"][0]["cost"] = 1
    assert not verify_action_effect(action, before, after)[0]
