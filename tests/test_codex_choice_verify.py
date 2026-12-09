from copy import deepcopy
import json
from pathlib import Path

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.legal_actions import NativeAction
from sts_harness.observation import StateNormalizer
from sts_harness.transition import StateSnapshot

from h1b_fixtures import card, relic
from test_action_verify import _snapshot
from test_legal_actions import combat_raw


def codex_states(*, skip=False, drawn=False):
    raw = combat_raw()
    raw["game_state"]["is_screen_up"] = False
    raw["game_state"]["relics"] = [relic("Nilry's Codex")]
    raw["game_state"]["combat_state"].update(turn_end_pending=False, limbo=[])
    normalizer = StateNormalizer("ep_codex", "native_codex")
    before, legal = _snapshot(normalizer, raw, 1)
    end = next(a for a in legal.native_actions.values() if a.action_type == "end_turn")
    choosing_raw = deepcopy(raw)
    choices = [card("Second Wind", "choice_wind", card_type="SKILL", target=False),
               card("Rampage", "choice_rampage"),
               card("Flame Barrier", "choice_barrier", card_type="SKILL", target=False)]
    for c in choices:
        c["is_playable"] = False
    choosing_raw.update(available_commands=["choose", "skip", "state"])
    choosing_raw["game_state"].update(
        screen_type="CARD_REWARD", screen_name="CARD_REWARD", is_screen_up=True,
        choice_list=[c["name"] for c in choices],
        screen_state={"cards": choices, "source": "nilrys_codex", "skip_available": True,
                      "bowl_available": False})
    choosing, legal = _snapshot(normalizer, choosing_raw, 2)
    action = next(a for a in legal.native_actions.values()
                  if a.action_type == ("return_or_skip" if skip else "choose_option"))
    after_raw = deepcopy(raw)
    after_raw["game_state"]["combat_state"]["turn"] = 2
    if not skip:
        obtained = deepcopy(choices[0])
        obtained.update(uuid="obtained_wind", is_playable=True)
        after_raw["game_state"]["combat_state"]["hand" if drawn else "draw_pile"].append(obtained)
    after, _ = _snapshot(normalizer, after_raw, 3)
    return end, before, choosing, action, after, choosing_raw


def test_end_turn_accepts_codex_before_turn_advances_even_with_cleared_pending_flag():
    end, before, choosing, *_ = codex_states()
    verified, proof = verify_action_effect(end, before, choosing)
    assert verified and proof["end_turn_codex_pending"]
    assert proof["pre_turn"] == proof["post_turn"] == 1
    assert choosing.observation["combat"]["turn_end_pending"] is False


@pytest.mark.parametrize("drawn", [False, True])
def test_codex_choice_counts_the_added_copy_even_if_next_turn_draws_it(drawn):
    _, _, choosing, action, after, _ = codex_states(drawn=drawn)
    verified, proof = verify_action_effect(action, choosing, after)
    assert verified and proof["codex_choice_completed"]
    assert proof["card_destination"] == "combat_draw_pile"
    assert proof["post_card_count"] == proof["pre_card_count"] + 1
    assert choosing.observation["run"]["deck"] == after.observation["run"]["deck"]


def test_codex_skip_verifies_screen_close_turn_advance_and_no_offered_card_added():
    _, _, choosing, action, after, _ = codex_states(skip=True)
    verified, proof = verify_action_effect(action, choosing, after)
    assert verified and proof["codex_skipped"]


@pytest.mark.parametrize("identity", ["episode_id", "native_session_id", "run_id", "room_id", "combat_id"])
def test_codex_cannot_cross_identity_for_either_end_turn_or_selection(identity):
    end, before, choosing, action, after, _ = codex_states()
    choosing.observation[identity] = "different"
    assert not verify_action_effect(end, before, choosing)[0]
    assert not verify_action_effect(action, choosing, after)[0]


@pytest.mark.parametrize("invalid", ["source_missing", "potion_source", "missing_relic", "screen_closed",
    "ordinary_reward", "same_sequence", "wrong_turn", "duplicate_options", "no_choices",
    "no_legal_choice", "no_skip", "singing_bowl", "card_in_play", "bool_turn"])
def test_end_turn_does_not_accept_unrelated_or_incomplete_card_rewards(invalid):
    end, before, choosing, *_ = codex_states()
    reward = choosing.observation["screen"]["card_reward"]
    if invalid == "source_missing":
        reward.pop("source")
    elif invalid == "potion_source":
        reward["source"] = "power_potion"
    elif invalid == "missing_relic":
        choosing.observation["run"]["relics"] = []
    elif invalid == "screen_closed":
        choosing.observation["screen"]["is_screen_up"] = False
    elif invalid == "ordinary_reward":
        choosing.observation["screen"]["room_phase"] = "COMPLETE"
    elif invalid == "same_sequence":
        choosing = StateSnapshot(before.state_seq, choosing.raw, choosing.raw_export_hash,
                                 choosing.observation, choosing.legal_actions)
    elif invalid == "wrong_turn":
        choosing.observation["combat"]["turn"] = 0
    elif invalid == "duplicate_options":
        reward["cards"][1] = deepcopy(reward["cards"][0])
    elif invalid == "no_choices":
        reward["cards"] = []
    elif invalid == "no_legal_choice":
        choosing.legal_actions["actions"] = []
    elif invalid == "no_skip":
        reward["skip_available"] = False
    elif invalid == "singing_bowl":
        reward["bowl_available"] = True
    elif invalid == "card_in_play":
        choosing.observation["combat"]["card_in_play"] = {"card_id": "Discovery"}
    elif invalid == "bool_turn":
        choosing.observation["combat"]["turn"] = True
    assert not verify_action_effect(end, before, choosing)[0]


@pytest.mark.parametrize("invalid", ["no_added_card", "wrong_added_card", "two_copies", "wrong_upgrade",
    "changed_master_deck", "choice_still_open", "no_turn_advance", "same_sequence", "wrong_choice_id",
    "selector_mismatch", "missing_relic", "missing_pile", "wrong_pile_count", "card_in_play"])
def test_codex_choice_rejects_wrong_acquisition_or_unsettled_state(invalid):
    _, _, choosing, action, after, _ = codex_states()
    combat = after.observation["combat"]
    if invalid == "no_added_card":
        combat["draw_pile"] = {"count": 0, "cards": [], "order_hidden": True}
    elif invalid == "wrong_added_card":
        combat["draw_pile"]["cards"][0]["card_id"] = "Rampage"
    elif invalid == "two_copies":
        combat["draw_pile"]["cards"][0]["count"] = 2
        combat["draw_pile"]["count"] = 2
    elif invalid == "wrong_upgrade":
        combat["draw_pile"]["cards"][0]["upgrades"] = 1
    elif invalid == "changed_master_deck":
        after.observation["run"]["deck"].pop()
    elif invalid == "choice_still_open":
        after.observation["screen"] = deepcopy(choosing.observation["screen"])
        after.observation["decision_kind"] = "card_reward"
    elif invalid == "no_turn_advance":
        combat["turn"] = 1
    elif invalid == "same_sequence":
        after = StateSnapshot(choosing.state_seq, after.raw, after.raw_export_hash,
                              after.observation, after.legal_actions)
    elif invalid == "wrong_choice_id":
        action.payload["choice_id"] = "another_choice"
    elif invalid == "selector_mismatch":
        action.selector["card"]["card_id"] = "Rampage"
    elif invalid == "missing_relic":
        after.observation["run"]["relics"] = []
    elif invalid == "missing_pile":
        del combat["discard_pile"]
    elif invalid == "wrong_pile_count":
        combat["draw_pile"]["count"] = 2
    elif invalid == "card_in_play":
        combat["card_in_play"] = {"card_id": "Discovery"}
    assert not verify_action_effect(action, choosing, after)[0]


def test_skip_rejects_an_offered_card_being_added():
    _, _, choosing, skip, _, _ = codex_states(skip=True)
    _, _, _, _, with_card, _ = codex_states()
    assert not verify_action_effect(skip, choosing, with_card)[0]


def test_normalizer_keeps_only_the_recognized_public_reward_source():
    *_, raw = codex_states()
    normalizer = StateNormalizer("ep_codex", "native_codex")
    assert normalizer.normalize(raw, 1)["screen"]["card_reward"]["source"] == "nilrys_codex"
    raw["game_state"]["screen_state"]["source"] = {"hidden": "never_export"}
    assert "source" not in normalizer.normalize(raw, 2)["screen"]["card_reward"]


def test_card_movement_and_dynamic_costs_do_not_disguise_codex_acquisition():
    _, _, choosing, action, after, _ = codex_states(drawn=True)
    combat = after.observation["combat"]
    old = combat["hand"].pop(0)
    old["cost_for_turn"] = 3
    old["damage"] = 99
    combat["discard_pile"].append(old)
    combat["hand"][-1]["cost_for_turn"] = 0
    assert verify_action_effect(action, choosing, after)[0]


def test_recorded_public_codex_boundary_requires_the_new_explicit_source():
    data = json.loads((Path(__file__).parent / "fixtures/codex_end_turn_live.json").read_text(encoding="utf-8"))
    snapshots = []
    for name in ("before", "after"):
        value = data[name]
        snapshots.append(StateSnapshot(value["observation"]["state_seq"], {}, "sha256:fixture",
                                       value["observation"], value["legal_actions"]))
    before, after = snapshots
    action = NativeAction("fixture_end", "end_turn", {}, "end", {"type": "end_turn"})
    assert not verify_action_effect(action, before, after)[0]
    after.observation["screen"]["card_reward"]["source"] = "nilrys_codex"
    verified, proof = verify_action_effect(action, before, after)
    assert verified and proof["end_turn_codex_pending"]


@pytest.mark.parametrize("skip", [False, True])
def test_codex_choice_and_skip_tolerate_master_deck_is_playable_flip_on_turn_refill(skip):
    _, _, choosing, action, after, _ = codex_states(skip=skip)
    for deck_card in choosing.observation["run"]["deck"]:
        deck_card["is_playable"] = False
    for deck_card in after.observation["run"]["deck"]:
        deck_card["is_playable"] = True
    verified, proof = verify_action_effect(action, choosing, after)
    assert verified and proof["codex_choice_completed"]


def codex_combat_end_states(*, skip=True):
    data = json.loads((Path(__file__).parent / "fixtures/codex_combat_end_live.json").read_text(encoding="utf-8"))
    snapshots = [StateSnapshot(v["observation"]["state_seq"], {}, "sha256:fixture",
                               v["observation"], v["legal_actions"])
                 for v in (data["before"], data["after"])]
    before, after = snapshots
    choice = before.observation["screen"]["card_reward"]["cards"][0]
    action = NativeAction("fixture_codex", "return_or_skip" if skip else "choose_option",
                          {} if skip else {"choice_id": choice["choice_id"]}, "skip" if skip else "choose 0",
                          {"decision_kind": "card_reward", "semantic": "skip"} if skip else {
                              "decision_kind": "card_reward", "semantic": "take_card",
                              "card": {k: choice.get(k) for k in ("card_id", "upgrades", "misc")}})
    return action, before, after


@pytest.mark.parametrize("skip", [False, True])
def test_codex_accepts_combat_reward_instead_of_next_turn_after_transient_fades(skip):
    action, before, after = codex_combat_end_states(skip=skip)
    verified, proof = verify_action_effect(action, before, after)
    assert verified and proof["codex_choice_completed"] and proof["combat_ended"]
    assert proof["card_destination"] == "combat_ended"
    if skip:
        assert proof["codex_skipped"]


@pytest.mark.parametrize("invalid", ["identity", "deck", "source", "relic", "sequence", "combat",
    "screen", "phase", "closed", "floor", "hp", "terminal", "rewards", "actions", "choice", "semantic"])
def test_codex_combat_end_rejects_unrelated_or_incomplete_rewards(invalid):
    action, before, after = codex_combat_end_states(skip=False)
    obs = after.observation
    if invalid == "identity":
        obs["combat_id"] = "different"
    elif invalid == "deck":
        obs["run"]["deck"].pop()
    elif invalid == "source":
        before.observation["screen"]["card_reward"].pop("source")
    elif invalid == "relic":
        obs["run"]["relics"] = []
    elif invalid == "sequence":
        after = StateSnapshot(before.state_seq, {}, "sha256:fixture", obs, after.legal_actions)
    elif invalid == "combat":
        obs["combat"] = {"turn": 6}
    elif invalid == "screen":
        obs["screen"]["native_screen_type"] = "CARD_REWARD"
    elif invalid == "phase":
        obs["screen"]["room_phase"] = "COMBAT"
    elif invalid == "closed":
        obs["screen"]["is_screen_up"] = False
    elif invalid == "floor":
        obs["run"]["floor"] += 1
    elif invalid == "hp":
        obs["run"]["current_hp"] = 0
    elif invalid == "terminal":
        obs["run"]["terminal"] = True
    elif invalid == "rewards":
        obs["screen"]["combat_reward"]["rewards"] = []
    elif invalid == "actions":
        after.legal_actions["actions"] = []
    elif invalid == "choice":
        action.payload["choice_id"] = "not_offered"
    elif invalid == "semantic":
        action.selector["semantic"] = "something_else"
    assert not verify_action_effect(action, before, after)[0]

