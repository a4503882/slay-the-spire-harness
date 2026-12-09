from __future__ import annotations

from copy import deepcopy
from dataclasses import replace

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.legal_actions import build_legal_actions
from sts_harness.observation import StateNormalizer
from sts_harness.transition import make_snapshot

from h1b_fixtures import card, raw_state, relic


def _rest_transition(*, before_hp: int = 80, after_hp: int = 80,
                     dream_catcher: bool = False):
    before_raw = raw_state(
        "REST",
        room_type="RestRoom",
        room_phase="INCOMPLETE",
        screen_state={"has_rested": False, "rest_options": ["rest", "smith"]},
        choices=["rest", "smith"],
    )
    before_raw["game_state"].update(current_hp=before_hp, max_hp=80)
    if dream_catcher:
        before_raw["game_state"]["relics"].append(relic("Dream Catcher"))
    after_raw = deepcopy(before_raw)
    after_raw["game_state"].update(
        current_hp=after_hp,
        room_phase="COMPLETE",
        choice_list=[],
        screen_state={"has_rested": True, "rest_options": []},
    )
    after_raw["available_commands"] = ["proceed", "state"]
    if dream_catcher:
        after_raw["game_state"].update(
            screen_type="CARD_REWARD", screen_name="CARD_REWARD", is_screen_up=True,
            choice_list=["Inflame", "Carnage", "Burning Pact"],
            screen_state={
                "cards": [card(name, f"rest-reward-{name}")
                          for name in ("Inflame", "Carnage", "Burning Pact")],
                "skip_available": True,
            },
        )
        after_raw["available_commands"] = ["choose", "skip", "state"]
    normalizer = StateNormalizer("ep_rest", "native_rest")
    snapshots = []
    for state_seq, raw in enumerate((before_raw, after_raw), start=1):
        observation = normalizer.normalize(raw, state_seq)
        legal = build_legal_actions(raw, observation)
        snapshots.append(make_snapshot(
            state_seq=state_seq,
            raw=raw,
            observation=observation,
            legal_actions=legal.document,
        ))
        if state_seq == 1:
            action = next(value for value in legal.native_actions.values()
                          if value.selector.get("rest_action") == "rest")
    return action, *snapshots


def test_full_hp_rest_requires_and_accepts_explicit_native_completion() -> None:
    action, before, after = _rest_transition()

    verified, proof = verify_action_effect(action, before, after)

    assert verified is True
    assert proof["pre_hp"] == proof["post_hp"] == 80
    assert proof["pre_max_hp"] == proof["post_max_hp"] == 80
    assert proof["full_hp_rest_completed"] is True
    assert proof["pre_has_rested"] is False
    assert proof["post_has_rested"] is True
    assert proof["pre_room_phase"] == "INCOMPLETE"
    assert proof["post_room_phase"] == "COMPLETE"


@pytest.mark.parametrize("before_hp,after_hp", [(55, 79), (55, 80), (79, 80)])
def test_injured_rest_preserves_hp_increase_verification(before_hp, after_hp) -> None:
    action, before, after = _rest_transition(before_hp=before_hp, after_hp=after_hp)
    # Healing remains sufficient even before the completion screen is exported.
    after.observation["screen"]["rest"]["has_rested"] = False
    after.observation["screen"]["room_phase"] = "INCOMPLETE"

    verified, proof = verify_action_effect(action, before, after)

    assert verified is True
    assert "full_hp_rest_completed" not in proof


@pytest.mark.parametrize("before_hp", [55, 80])
@pytest.mark.parametrize("key", ["episode_id", "native_session_id", "run_id", "room_id"])
def test_rest_rejects_changed_identity_including_real_healing(before_hp, key) -> None:
    action, before, after = _rest_transition(before_hp=before_hp)
    after.observation[key] = f"another_{key}"

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("before_hp", [55, 80])
@pytest.mark.parametrize("key", ["episode_id", "native_session_id", "run_id", "room_id"])
@pytest.mark.parametrize("side", ["before", "after", "both"])
def test_rest_rejects_missing_identity(before_hp, key, side) -> None:
    action, before, after = _rest_transition(before_hp=before_hp)
    if side in {"before", "both"}:
        before.observation.pop(key)
    if side in {"after", "both"}:
        after.observation.pop(key)

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("identity", [None, "", False, 0])
def test_full_hp_rest_rejects_equal_but_unusable_room_identity(identity) -> None:
    action, before, after = _rest_transition()
    before.observation["room_id"] = after.observation["room_id"] = identity

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("side,path", [
    (side, path)
    for side in ("before", "after")
    for path in (
        ("run", "current_hp"),
        ("run", "max_hp"),
        ("screen", "rest", "has_rested"),
        ("screen", "room_phase"),
        ("screen", "room_type"),
        ("decision_kind",),
    )
])
def test_full_hp_rest_rejects_missing_completion_or_health_evidence(side, path) -> None:
    action, before, after = _rest_transition()
    row = (before if side == "before" else after).observation
    for key in path[:-1]:
        row = row[key]
    row.pop(path[-1])

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("side,path,value", [
    ("before", ("screen", "rest", "has_rested"), True),
    ("before", ("screen", "rest", "has_rested"), 0),
    ("after", ("screen", "rest", "has_rested"), False),
    ("after", ("screen", "rest", "has_rested"), 1),
    ("before", ("screen", "room_phase"), "COMPLETE"),
    ("after", ("screen", "room_phase"), "INCOMPLETE"),
    ("before", ("screen", "room_type"), "EventRoom"),
    ("after", ("screen", "room_type"), "EventRoom"),
    ("before", ("decision_kind",), "map"),
    ("after", ("decision_kind",), "map"),
    ("after", ("run", "current_hp"), 79),
    ("after", ("run", "current_hp"), 81),
    ("after", ("run", "max_hp"), 81),
    ("before", ("run", "max_hp"), 81),
])
def test_full_hp_rest_rejects_conflicting_evidence(side, path, value) -> None:
    action, before, after = _rest_transition()
    row = (before if side == "before" else after).observation
    for key in path[:-1]:
        row = row[key]
    row[path[-1]] = value

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("value", [True, False, "80", None, 0, -1])
def test_full_hp_rest_rejects_non_integer_or_non_positive_health(value) -> None:
    action, before, after = _rest_transition()
    for snapshot in (before, after):
        snapshot.observation["run"]["current_hp"] = value
        snapshot.observation["run"]["max_hp"] = value

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("state_seq", [1, 0])
def test_full_hp_rest_requires_a_new_stable_state(state_seq) -> None:
    action, before, after = _rest_transition()
    after = replace(after, state_seq=state_seq)

    assert verify_action_effect(action, before, after)[0] is False


def test_injured_rest_does_not_accept_completion_without_healing() -> None:
    action, before, after = _rest_transition(before_hp=55, after_hp=55)

    assert verify_action_effect(action, before, after)[0] is False


def test_full_hp_rest_rejects_unrelated_state_change() -> None:
    action, before, after = _rest_transition()
    after.observation["screen"] = deepcopy(before.observation["screen"])
    after.observation["run"]["gold"] += 1

    verified, proof = verify_action_effect(action, before, after)

    assert proof["semantic_state_changed"] is True
    assert verified is False


def test_full_hp_dream_catcher_rest_accepts_usable_reward_in_same_completed_room() -> None:
    action, before, after = _rest_transition(dream_catcher=True)

    verified, proof = verify_action_effect(action, before, after)

    assert verified is True
    assert proof["full_hp_rest_completed"] is True
    assert proof["dream_catcher_reward_opened"] is True
    assert proof["post_has_rested"] is None
    assert proof["pre_hp"] == proof["post_hp"] == 80


@pytest.mark.parametrize("side", ["before", "after", "both"])
def test_full_hp_dream_catcher_rest_requires_relic_before_and_after(side) -> None:
    action, before, after = _rest_transition(dream_catcher=True)
    for snapshot in ((before, after) if side == "both" else
                     (before,) if side == "before" else (after,)):
        snapshot.observation["run"]["relics"] = []

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("key", ["episode_id", "native_session_id", "run_id", "room_id"])
def test_full_hp_dream_catcher_rest_rejects_identity_change(key) -> None:
    action, before, after = _rest_transition(dream_catcher=True)
    after.observation[key] = f"another_{key}"

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("path,value", [
    (("decision_kind",), "rest"),
    (("screen", "native_screen_type"), "BOSS_REWARD"),
    (("screen", "native_screen_name"), "NONE"),
    (("screen", "is_screen_up"), False),
    (("screen", "room_type"), "MonsterRoom"),
    (("screen", "room_phase"), "INCOMPLETE"),
    (("screen", "card_reward", "cards"), []),
    (("screen", "card_reward", "source"), "nilrys_codex"),
    (("screen", "card_reward", "skip_available"), False),
    (("run", "current_hp"), 79),
    (("run", "max_hp"), 81),
    (("run", "terminal"), True),
    (("combat",), {}),
])
def test_full_hp_dream_catcher_rest_rejects_unrelated_reward(path, value) -> None:
    action, before, after = _rest_transition(dream_catcher=True)
    row = after.observation
    for key in path[:-1]:
        row = row[key]
    row[path[-1]] = value

    assert verify_action_effect(action, before, after)[0] is False


@pytest.mark.parametrize("change", ["no_actions", "missing_choice", "stale_state", "already_rested"])
def test_full_hp_dream_catcher_rest_requires_fresh_usable_completion(change) -> None:
    action, before, after = _rest_transition(dream_catcher=True)
    if change == "no_actions":
        after.legal_actions["actions"] = []
    elif change == "missing_choice":
        after.observation["screen"]["card_reward"]["cards"][0].pop("choice_id")
    elif change == "stale_state":
        after = replace(after, state_seq=before.state_seq)
    else:
        before.observation["screen"]["rest"]["has_rested"] = True

    assert verify_action_effect(action, before, after)[0] is False
