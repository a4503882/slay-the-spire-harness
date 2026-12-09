from __future__ import annotations

from collections import Counter
from copy import deepcopy

import pytest

from sts_harness.operator_plan import PlanExecutor, StateView


def action(kind="play_card", *, payload=None, label="Play card", price=None, identity="a1"):
    payload = payload if payload is not None else ({"card_instance_id": "test_card"} if kind == "play_card" else {})
    result = {"action_id": identity, "type": kind, "payload": payload, "label": label}
    if price is not None:
        result["presentation"] = {"price": price}
    return result


def state(actions, *, seq=0, kind="combat", turn=1, room="r1", generation=1, gold=100):
    cards = {a.get("payload", {}).get("card_instance_id") for a in actions if a["type"] == "play_card"}
    return {
        "authority": {"may_submit": True, "control_state": "controlling"}, "control_generation": generation,
        "observation": {"episode_id": "ep1", "native_session_id": "n1", "run_id": "run1", "room_id": room,
                        "decision_kind": kind, "decision_id": f"decision_{seq}", "observation_hash": f"sha256:obs{seq}",
                        "ready_for_action": True, "run": {"gold": gold, "current_hp": 60},
                        "combat": {"turn": turn, "player": {"energy": 2, "current_hp": 60, "block": 0, "powers": []},
                                   "hand": [{"card_instance_id": c, "card_id": "Strike_R", "type": "ATTACK",
                                             "damage": 6, "block": 0} for c in sorted(cards)],
                                   "monsters": []} if turn is not None else None},
        "legal_actions": {"legal_actions_hash": f"sha256:legal{seq}", "actions": actions},
    }


class FakeSession:
    def __init__(self, states):
        self.states = deepcopy(states)
        self.last_observe = self.states.pop(0)
        self.call_counts = Counter()
        self.submissions = []
        self.verified = True
        self.error = None
        self.closed = False

    def submit(self, ids):
        self.call_counts["sts_submit_actions"] += 1
        self.submissions.append((ids, self.last_observe["observation"]["observation_hash"]))
        if self.error:
            raise self.error
        self.last_observe = self.states.pop(0)
        return {"transition": {"observation": self.last_observe["observation"],
                               "legal_actions": self.last_observe["legal_actions"],
                               "action_results": [{"status": "accepted", "verified": self.verified}]}}

    def observe(self):
        self.call_counts["sts_observe"] += 1
        return self.last_observe

    def call(self, tool):
        self.call_counts[tool] += 1
        if tool in {"sts_pause", "sts_release"}:
            self.last_observe["authority"]["may_submit"] = False
            self.last_observe["control_generation"] += 1
        return {"control": {"state": "controlling" if tool == "sts_take_control" else "observing"}}

    def close(self):
        self.closed = True


def plan(steps):
    return {"expected_observation_hash": "sha256:obs0", "steps": steps}


def test_combat_plan_resolves_newly_legal_cards_and_ends_turn_without_observing():
    session = FakeSession([
        state([action(payload={"card_instance_id": "energy"})]),
        state([action(payload={"card_instance_id": "expensive", "target_id": "enemy"}, identity="a2")], seq=1),
        state([action("end_turn", identity="a3")], seq=2),
        state([], seq=3, turn=2),
    ])
    result = PlanExecutor(session).execute(plan([
        {"type": "play_card", "payload": {"card_instance_id": "energy"}},
        {"type": "play_card", "payload": {"card_instance_id": "expensive", "target_id": "enemy"}},
        {"type": "end_turn"},
    ]))
    assert result["completed"] and result["steps_completed"] == 3
    assert result["counters"]["plan_requests"] == 1
    assert session.call_counts == {"sts_submit_actions": 3}
    assert session.submissions == [(["a1"], "sha256:obs0"), (["a2"], "sha256:obs1"), (["a3"], "sha256:obs2")]


def test_shopping_plan_handles_price_changes_selection_confirmation_and_exit():
    actions = [
        action("buy_item", label="Buy discount", price=50),
        action("buy_item", label="Buy card", price=20, identity="a2"),
        action("choose_option", label="Open card removal", identity="a3"),
        action("select_cards", payload={"card_instance_ids": ["remove_me"], "confirm": False, "selection_id": "s4"}, identity="a4"),
        action("select_cards", payload={"confirm": True, "selection_id": "s5"}, identity="a5"),
        action("return_or_skip", label="Leave", identity="a6"),
    ]
    session = FakeSession([state([a], seq=i, kind="grid_select" if i in (3, 4) else "shop", turn=None)
                           for i, a in enumerate(actions)] + [state([], seq=6, kind="map", turn=None)])
    steps = [{"type": "buy_item", "label": "Buy discount", "guards": {"max_price": 50}},
             {"type": "buy_item", "label": "Buy card", "guards": {"max_price": 20}},
             {"type": "choose_option", "label": "Open card removal"},
             {"type": "select_cards", "payload": {"card_instance_ids": ["remove_me"], "confirm": False}},
             {"type": "select_cards", "payload": {"confirm": True}},
             {"type": "return_or_skip", "label": "Leave"}]
    result = PlanExecutor(session).execute(plan(steps))
    assert result["completed"] and result["steps_completed"] == 6
    assert session.call_counts == {"sts_submit_actions": 6}


@pytest.mark.parametrize("next_state,reason", [
    (state([], seq=1), "ACTION_UNAVAILABLE"),
    (state([action(), action(identity="duplicate")], seq=1), "ACTION_AMBIGUOUS"),
    (state([action()], seq=1, room="r2"), "ROOM_OR_RUN_CHANGED"),
    (state([action()], seq=1, generation=2), "CONTROL_CHANGED"),
    (state([action()], seq=1, turn=2), "COMBAT_BOUNDARY_CHANGED"),
])
def test_partial_plan_stops_without_substituting_or_replaying(next_state, reason):
    session = FakeSession([state([action()]), next_state])
    result = PlanExecutor(session).execute(plan([{"type": "play_card"}, {"type": "play_card"}]))
    assert not result["completed"] and result["stop_reason"] == reason
    assert result["steps_completed"] == 1 and len(session.submissions) == 1


@pytest.mark.parametrize("signal,reason", [
    ({"decision_kind": "game_over"}, "GAME_OVER"),
    ({"decision_kind": "victory"}, "EPISODE_ENDED"),
    ({"run": {"terminal": True, "outcome": "DEFEAT_COMBAT"}}, "GAME_OVER"),
    ({"run": {"terminal": True}}, "EPISODE_ENDED"),
    ({"screen": {"native_screen_type": "GAME_OVER", "terminal": {"victory": False}}}, "GAME_OVER"),
    ({"screen": {"native_screen_type": "GAME_OVER", "terminal": {"victory": True}}}, "EPISODE_ENDED"),
])
@pytest.mark.parametrize("already_ended", [False, True])
def test_terminal_public_state_stops_before_any_remaining_action(signal, reason, already_ended):
    ended = state([action()], seq=0 if already_ended else 1)
    ended["observation"].update(deepcopy(signal))
    # Terminal state wins over revoked authority, changed room and no readiness.
    ended["authority"]["may_submit"] = False
    ended["observation"].update(room_id="ended", ready_for_action=False)
    session = FakeSession([ended] if already_ended else [state([action()]), ended])
    result = PlanExecutor(session).execute(plan([{"type": "play_card"}] * 2))
    expected = 0 if already_ended else 1
    assert not result["completed"] and result["stop_reason"] == reason
    assert result["steps_attempted"] == result["steps_completed"] == expected
    assert len(session.submissions) == expected
    assert session.last_observe == ended


@pytest.mark.parametrize("kind", ["play_card", "end_turn", "choose_option"])
@pytest.mark.parametrize("verified", [False, True])
def test_game_over_beats_yield_end_turn_and_unverified_receipt(kind, verified):
    ended = state([], seq=1, kind="game_over", turn=None)
    session = FakeSession([state([action(kind)]), ended])
    session.verified = verified
    result = PlanExecutor(session).execute(plan([
        {"type": kind, "yield_after": True}, {"type": "proceed"},
    ]))
    assert result["stop_reason"] == "GAME_OVER"
    assert not result["completed"] and result["steps_attempted"] == 1
    assert result["steps_completed"] == result["counters"]["verified_actions"] == int(verified)
    assert result["receipts"][0]["verified"] is verified
    assert len(session.submissions) == 1


def test_game_over_on_last_step_is_not_reported_as_plan_complete():
    session = FakeSession([state([action()]), state([], seq=1, kind="game_over", turn=None)])
    result = PlanExecutor(session).execute(plan([{"type": "play_card"}]))
    assert result["stop_reason"] == "GAME_OVER"
    assert result["steps_completed"] == 1


@pytest.mark.parametrize("flag", ["terminal", "truncated"])
def test_transition_only_terminal_signal_stops_suffix(flag):
    class EndingSession(FakeSession):
        def submit(self, ids):
            result = super().submit(ids)
            result["transition"][flag] = True
            return result

    session = EndingSession([state([action()]), state([action()], seq=1)])
    result = PlanExecutor(session).execute(plan([{"type": "play_card"}] * 2))
    assert result["stop_reason"] == "EPISODE_ENDED"
    assert result["steps_completed"] == len(session.submissions) == 1


def test_zero_hp_without_native_terminal_does_not_abort_a_revival():
    transient = state([action()], seq=1)
    transient["observation"]["run"]["current_hp"] = 0
    revived = state([], seq=2)
    revived["observation"]["run"]["current_hp"] = 23
    session = FakeSession([state([action()]), transient, revived])
    result = PlanExecutor(session).execute(plan([{"type": "play_card"}] * 2))
    assert result["completed"] and result["stop_reason"] == "PLAN_COMPLETE"
    assert len(session.submissions) == 2


@pytest.mark.parametrize("guard", [{"max_price": 49}, {"min_gold": 101}, {"min_hp": 61}, {"min_energy": 3}, {"turn": 2}, {"decision_kind": "shop"}])
def test_failed_guards_do_not_submit(guard):
    session = FakeSession([state([action(price=50)])])
    result = PlanExecutor(session).execute(plan([{"type": "play_card", "guards": guard}]))
    assert result["stop_reason"].startswith("GUARD_FAILED:")
    assert session.submissions == []


def test_stale_plan_and_invalid_suffix_fail_before_any_action_and_count_budget():
    session = FakeSession([state([action()])])
    executor = PlanExecutor(session, max_plans=2)
    with pytest.raises(ValueError, match="STALE_PLAN"):
        executor.execute(plan([{"type": "play_card"}]) | {"expected_observation_hash": "sha256:stale"})
    with pytest.raises(ValueError, match="PLAN_SCHEMA"):
        executor.execute(plan([{"type": "play_card"}, {"type": "play_card", "retry": True}]))
    with pytest.raises(ValueError, match="PLAN_BUDGET_EXHAUSTED"):
        executor.execute(plan([{"type": "play_card"}]))
    assert session.submissions == []


@pytest.mark.parametrize("mode", ["unknown", "unverified", "interrupt", "time", "yield"])
def test_failure_interrupt_deadline_and_requested_yield_stop_the_suffix(mode):
    session = FakeSession([state([action()]), state([action()], seq=1)])
    if mode == "unknown":
        session.error = RuntimeError("uncertain native outcome")
    if mode == "unverified":
        session.verified = False
    ticks = iter([0, 46, 46])
    executor = PlanExecutor(session, clock=(lambda: next(ticks)) if mode == "time" else __import__("time").monotonic)
    result = executor.execute(plan([{"type": "play_card", "yield_after": mode == "yield"}, {"type": "play_card"}]),
                              interrupted=lambda: mode == "interrupt")
    assert not result["completed"]
    assert len(session.submissions) <= 1
    if mode == "unknown":
        assert session.last_observe is None
    if mode == "yield":
        assert result["steps_completed"] == 1 and result["stop_reason"] == "REQUESTED_YIELD"


def test_state_delta_is_lossless_and_unchanged_deck_is_not_repeated():
    before = state([action()])
    before["observation"]["run"]["deck"] = [{"name": "same card"}] * 100
    before["observation"]["odd/key~"] = {"old": True}
    after = deepcopy(before)
    after["observation"]["run"]["gold"] = 50
    after["observation"]["observation_hash"] = "sha256:obs1"
    after["observation"]["odd/key~"] = {"new": True}
    view = StateView()
    baseline = view.render(before)
    delta = view.render(after)
    assert delta["base"] == baseline["id"]
    assert not any("deck" in path for path in delta["set"])
    reconstructed = deepcopy(baseline["data"])
    for path in delta["remove"]:
        keys = [part.replace("~1", "/").replace("~0", "~") for part in path.lstrip("/").split("/")]
        target = reconstructed
        for key in keys[:-1]:
            target = target[key]
        del target[keys[-1]]
    for path, value in delta["set"].items():
        keys = [part.replace("~1", "/").replace("~0", "~") for part in path.lstrip("/").split("/")]
        target = reconstructed
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    assert reconstructed == after
    assert view.render(None)["requires_observe"]
    assert view.render(after)["mode"] == "baseline"
