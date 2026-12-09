from copy import deepcopy

import pytest

from sts_harness import live_worker
from sts_harness.operator_plan import PlanExecutor

from h1b_fixtures import card, potion, raw_state, relic
from test_h1b_screens import normalize
from test_observation import raw_combat_state
from test_operator_plan import FakeSession


def shop():
    raw = raw_state("SHOP_SCREEN", room_type="ShopRoom", commands=["choose", "leave", "state"],
        screen_state={"cards": [card("EmptyFist", "shop-card", price=50)],
                      "relics": [relic("Waffle", price=100)],
                      "potions": [potion("SneckoOil", price=103), potion("Ambrosia", price=102),
                                  potion("Dexterity Potion", price=48)],
                      "purge_available": True, "purge_cost": 75})
    raw["game_state"]["gold"] = 125
    return raw


@pytest.mark.parametrize("character", ["IRONCLAD", "THE_SILENT", "DEFECT", "WATCHER"])
def test_sozu_blocks_every_potion_purchase_without_changing_other_native_indices(character):
    raw = shop()
    raw["game_state"]["class"] = character
    _, normal = normalize(raw)
    normal_nonpotions = [(a.action_type, a.command) for a in normal.native_actions.values()
                         if a.selector.get("item_kind") != "potion"]
    assert [a.command for a in normal.native_actions.values()
            if a.selector.get("item_kind") == "potion"] == ["choose 3", "choose 4", "choose 5"]
    raw["game_state"]["relics"] = [relic("Sozu")]
    _, blocked = normalize(raw)
    assert all(a.selector.get("item_kind") != "potion" for a in blocked.native_actions.values())
    assert [(a.action_type, a.command) for a in blocked.native_actions.values()] == normal_nonpotions


def test_sozu_in_shop_inventory_is_not_treated_as_an_owned_relic():
    raw = shop()
    raw["game_state"]["screen_state"]["relics"] = [relic("Sozu", price=100)]
    _, legal = normalize(raw)
    assert len([a for a in legal.native_actions.values() if a.selector.get("item_kind") == "potion"]) == 3


def test_sozu_reward_skip_preserves_card_reward_choice_index():
    raw = raw_state("COMBAT_REWARD", commands=["choose", "proceed", "state"],
                    choices=["potion", "card"], screen_state={"rewards": [
                        {"reward_type": "POTION", "potion": potion("Ambrosia")}, {"reward_type": "CARD"}]})
    raw["game_state"]["relics"] = [relic("Sozu")]
    _, legal = normalize(raw)
    rewards = [a for a in legal.native_actions.values() if a.selector.get("semantic") == "claim_reward"]
    assert len(rewards) == 1 and rewards[0].selector["reward_type"] == "CARD"
    assert rewards[0].command == "choose 1"


def test_sozu_does_not_block_using_or_discarding_an_already_owned_potion():
    raw = raw_combat_state()
    raw["available_commands"].append("potion")
    raw["game_state"]["relics"] = [relic("Sozu")]
    raw["game_state"]["potions"] = [potion("Ambrosia")]
    _, legal = normalize(raw)
    assert {a.action_type for a in legal.native_actions.values()} >= {"use_potion", "discard_potion"}


def test_ambrosia_plan_with_sozu_submits_zero_native_actions():
    raw = shop()
    raw["game_state"]["relics"] = [relic("Sozu")]
    observation, legal = normalize(raw)
    session = FakeSession([{"observation": observation, "legal_actions": legal.document,
                            "control_generation": 1, "authority": {"may_submit": True}}])
    result = PlanExecutor(session).execute({"expected_observation_hash": observation["observation_hash"],
                                           "steps": [{"type": "buy_item", "label": "Buy Ambrosia"}]})
    assert result["stop_reason"] == "ACTION_UNAVAILABLE"
    assert result["steps_attempted"] == 0 and session.submissions == []


@pytest.mark.parametrize("failure,expected_status,expected_code", [
    (None, "passed", 0), ({"code": "NATIVE_ACTION_OUTCOME_UNKNOWN"}, "failed", 2)])
def test_live_worker_exit_does_not_mark_unknown_native_outcome_as_passed(
        monkeypatch, tmp_path, failure, expected_status, expected_code):
    reports = []
    class Runtime:
        def __init__(self, **kwargs): self.episode_failure = deepcopy(failure)
        def write_summary(self, **report): reports.append(report)
    class Server:
        def __init__(self, *args): pass
        def start(self): pass
        def close(self): pass
    monkeypatch.setenv("STS_HARNESS_RUN_DIR", str(tmp_path))
    monkeypatch.setenv("STS_LIVE_ID", "test_sozu")
    monkeypatch.setenv("STS_HARNESS_ENVIRONMENT_FINGERPRINT_ID", "sha256:fixture")
    monkeypatch.setattr(live_worker, "LiveRuntime", Runtime)
    monkeypatch.setattr(live_worker, "H1RpcServer", Server)
    monkeypatch.setattr(live_worker, "_read_bridge_line", lambda _: None)
    assert live_worker.main() == expected_code
    assert reports == [{"status": expected_status}]
