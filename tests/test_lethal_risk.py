from copy import deepcopy
import json
from pathlib import Path

import pytest

from sts_harness.lethal_risk import assess_action_risk, end_turn_forecast
from sts_harness.operator_channel import Operator
from sts_harness.operator_plan import PlanExecutor
from sts_harness.operator_view import project_state
from test_operator_plan import FakeSession, action, plan, state


def power(identity, amount, **extra):
    return {"power_id": identity, "amount": amount, **extra}


def card(identity="Strike_R", kind="ATTACK", **extra):
    return {"card_instance_id": identity, "card_id": identity, "type": kind,
            "damage": 6, "block": 0, **extra}


def monster(damage=0, hits=1, **extra):
    return {"target_id": "m1", "current_hp": 50, "intent": "ATTACK" if damage else "BUFF",
            "move_adjusted_damage": damage, "move_hits": hits, "powers": [], **extra}


def observed(hp=10, block=0, *, powers=(), hand=(), monsters=(), relics=(), potions=(), **player):
    return {"decision_kind": "combat", "run": {"current_hp": hp,
            "relics": [{"relic_id": r} for r in relics], "potions": list(potions)},
            "combat": {"turn": 1, "player": {"current_hp": hp, "block": block, "energy": 3,
                       "powers": list(powers), "orbs": [], **player},
                       "hand": list(hand), "monsters": list(monsters)}}


def risk(obs, cid=None):
    return assess_action_risk(obs, {"type": "end_turn"} if cid is None else
                             {"type": "play_card", "payload": {"card_instance_id": cid, "target_id": "m1"}})


def test_blocks_exact_lethal_and_uses_native_adjusted_damage_without_wrath_multiplier():
    obs = observed(hp=10, block=3, monsters=[monster(13)], stance={"stance_id": "Wrath"})
    result = risk(obs)
    assert result["stop_reason"] == "LETHAL_RISK" and result["projected_hp"] == 0
    obs["combat"]["player"]["block"] = 4
    assert risk(obs) is None


def test_calm_like_water_preserves_the_previous_one_hp_survival_line():
    obs = observed(hp=24, block=8, powers=[power("LikeWaterPower", 7)],
                   stance={"stance_id": "Calm"}, monsters=[monster(16), monster(11), monster(11)])
    assert end_turn_forecast(obs)["projected_hp"] == 1
    assert risk(obs) is None
    obs["combat"]["player"]["stance"]["stance_id"] = "Wrath"
    assert risk(obs)["stop_reason"] == "LETHAL_RISK"


@pytest.mark.parametrize("cid,extra", [("Burn", {"magic_number": 4}), ("Decay", {})])
def test_burn_and_decay_are_blockable(cid, extra):
    obs = observed(hp=1, block=4, hand=[card(cid, "STATUS", **extra)])
    assert risk(obs) is None
    rendered = project_state({"observation": obs, "legal_actions": {"actions": []}})
    assert not rendered["threat"]["lethal_self_damage_only"]
    obs["combat"]["player"]["block"] = 0
    assert risk(obs)["stop_reason"] == "LETHAL_RISK"


def test_regret_bypasses_block_and_combines_with_enemy_damage():
    obs = observed(hp=3, block=100, hand=[card("Regret", "CURSE"), card(), card("Defend", "SKILL")])
    assert risk(obs)["projected_hp"] == 0
    obs = observed(hp=5, block=0, hand=[card("Regret", "CURSE")], monsters=[monster(4)])
    assert risk(obs)["projected_hp"] == 0


def test_pre_card_passive_block_and_frost_are_counted_before_status_damage():
    obs = observed(hp=1, powers=[power("Metallicize", 2), power("Plated Armor", 3)],
                   hand=[card("Burn", "STATUS", magic_number=4), card("Decay", "CURSE")],
                   orbs=[{"orb_id": "Frost", "passive_amount": 2}], monsters=[monster(1)])
    assert risk(obs) is None


def test_orichalcum_cannot_retrigger_after_burn_consumes_existing_block():
    obs = observed(hp=1, block=2, relics=["Orichalcum"],
                   hand=[card("Burn", "STATUS", magic_number=2)], monsters=[monster(1)])
    assert risk(obs)["stop_reason"] == "LETHAL_RISK"
    obs["combat"]["player"]["block"] = 0
    assert risk(obs) is None


def test_multiattack_buffer_then_torii_then_tungsten_is_per_event():
    obs = observed(hp=5, block=1, relics=["Torii", "TungstenRod"], monsters=[monster(6, hits=2)])
    assert risk(obs)["projected_hp"] == 0  # 5->1->0, then 6->5; not a summed attack.
    obs = observed(hp=2, relics=["TungstenRod"], powers=[power("Buffer", 1)],
                   monsters=[monster(1), monster(3)])
    assert risk(obs)["projected_hp"] == 0  # Buffer is consumed before Tungsten can reduce the first hit.


def test_intangible_applies_to_hp_loss_and_expires_before_next_turn_death():
    obs = observed(hp=2, powers=[power("IntangiblePlayer", 1)],
                   hand=[card("Regret", "CURSE"), card(), card("Defend", "SKILL")])
    assert risk(obs) is None
    obs = observed(hp=5, powers=[power("IntangiblePlayer", 1), power("EndTurnDeath", 1)])
    assert risk(obs)["stop_reason"] == "LETHAL_RISK"
    obs["combat"]["player"]["powers"][0]["amount"] = 2
    assert risk(obs) is None


def test_buffer_for_blasphemy_may_be_consumed_by_enemy_first():
    obs = observed(hp=10, powers=[power("Buffer", 1), power("EndTurnDeath", 1)])
    assert risk(obs) is None
    obs["combat"]["monsters"] = [monster(1)]
    assert risk(obs)["stop_reason"] == "LETHAL_RISK"


def test_combust_uses_hp_loss_misc_and_constricted_is_blockable():
    obs = observed(hp=2, block=100, powers=[power("Combust", 20, misc=2)])
    assert risk(obs)["projected_hp"] == 0
    obs = observed(hp=1, block=10, powers=[power("Constricted", 10)])
    assert risk(obs) is None


def test_unknown_intent_and_missing_attack_data_fail_closed():
    for enemy in [monster(intent="UNKNOWN"), monster(10, move_hits=None), monster(move_adjusted_damage=None, intent="ATTACK")]:
        result = risk(observed(monsters=[enemy]))
        assert result["stop_reason"] == "LETHAL_RISK_UNASSESSED"


def test_dead_and_half_dead_enemies_do_not_attack():
    assert risk(observed(hp=1, monsters=[monster(99, is_gone=True), monster(99, half_dead=True), monster(99, current_hp=0)])) is None


def test_revival_is_never_automatic_permission_to_take_lethal_damage():
    obs = observed(hp=5, monsters=[monster(5)], relics=["Lizard Tail"], potions=[{"potion_id": "FairyPotion"}])
    result = risk(obs)
    assert result["lethal_risk"] and result["revival_not_assumed"]


@pytest.mark.parametrize("cid,cost", [("Offering", 6), ("Bloodletting", 3), ("Hemokinesis", 2), ("J.A.X.", 3)])
def test_direct_hp_cost_is_checked_before_submission(cid, cost):
    obs = observed(hp=cost, block=100, hand=[card(cid, "SKILL", magic_number=cost)])
    assert risk(obs, cid)["stop_reason"] == "LETHAL_RISK"
    obs["combat"]["player"]["current_hp"] = cost + 1
    assert risk(obs, cid) is None


def test_pain_precedes_card_effect_but_beat_of_death_follows_block():
    defend = card("Defend_R", "SKILL", block=5)
    obs = observed(hp=1, hand=[defend, card("Pain", "CURSE")])
    assert risk(obs, "Defend_R")["stop_reason"] == "LETHAL_RISK"
    obs = observed(hp=1, hand=[defend], monsters=[monster(powers=[power("BeatOfDeath", 2)])])
    assert risk(obs, "Defend_R") is None
    obs["combat"]["player"]["powers"] = [power("NoBlockPower", 1)]
    assert risk(obs, "Defend_R")["stop_reason"] == "LETHAL_RISK"


def test_multi_hit_thorns_count_even_if_target_would_die_or_block():
    obs = observed(hp=6, hand=[card("Twin Strike")],
                   monsters=[monster(current_hp=1, block=100, powers=[power("Thorns", 3)])])
    assert risk(obs, "Twin Strike")["projected_hp"] == 0
    obs["combat"]["hand"] = [card("UnmodeledMultiAttack")]
    assert risk(obs, "UnmodeledMultiAttack")["stop_reason"] == "LETHAL_RISK_UNASSESSED"


def test_sharp_hide_and_beat_of_death_combine_with_retaliation():
    obs = observed(hp=7, hand=[card()], monsters=[monster(powers=[
        power("Thorns", 2), power("Sharp Hide", 3), power("BeatOfDeath", 2)])])
    assert risk(obs, "Strike_R")["projected_hp"] == 0


def test_duplicate_self_damage_and_time_warp_do_not_pass_as_single_safe_action():
    obs = observed(hp=10, powers=[power("Burst", 1)], hand=[card("Offering", "SKILL")])
    assert risk(obs, "Offering")["stop_reason"] == "LETHAL_RISK"
    obs = observed(hand=[card()], monsters=[monster(powers=[power("Time Warp", 11)])])
    assert risk(obs, "Strike_R")["stop_reason"] == "LETHAL_RISK_UNASSESSED"


def test_duplication_potion_and_replayed_pain_are_counted():
    obs = observed(hp=10, powers=[power("DuplicationPower", 1)], hand=[card("Offering", "SKILL")])
    assert risk(obs, "Offering")["stop_reason"] == "LETHAL_RISK"
    obs = observed(hp=2, powers=[power("Double Tap", 1)], hand=[card(), card("Pain", "CURSE")])
    assert risk(obs, "Strike_R")["projected_hp"] == 0


def test_bane_conditional_second_hit_triggers_thorns():
    enemy = monster(powers=[power("Thorns", 1), power("Poison", 1)])
    obs = observed(hp=2, hand=[card("Bane")], monsters=[enemy])
    assert risk(obs, "Bane")["projected_hp"] == 0
    enemy["powers"].pop()
    assert risk(obs, "Bane") is None


def test_zero_energy_reinforced_body_cannot_protect_from_beat_of_death():
    obs = observed(hp=1, energy=0, hand=[card("Reinforced Body", "SKILL", block=7)],
                   monsters=[monster(powers=[power("BeatOfDeath", 1)])])
    assert risk(obs, "Reinforced Body")["stop_reason"] == "LETHAL_RISK"
    obs["combat"]["player"]["energy"] = 1
    assert risk(obs, "Reinforced Body") is None


def test_earlier_enemy_buff_or_debuff_invalidates_later_attack_forecast():
    obs = observed(hp=10, monsters=[monster(intent="STRONG_DEBUFF"), monster(8)])
    result = risk(obs)
    assert result["stop_reason"] == "LETHAL_RISK_UNASSESSED"
    assert any(s.startswith("enemy_effect_can_change_later_attacks") for s in result["uncertainties"])


def test_forced_end_turn_and_hidden_autoplay_are_guarded():
    obs = observed(hp=5, hand=[card("Conclude")], monsters=[monster(5)])
    assert risk(obs, "Conclude")["stop_reason"] == "LETHAL_RISK"
    obs["combat"]["hand"] = [card("Vault", "SKILL")]
    assert risk(obs, "Vault") is None
    obs["combat"]["player"]["powers"] = [power("EndTurnDeath", 1)]
    assert risk(obs, "Vault")["stop_reason"] == "LETHAL_RISK"
    for cid in ["Havoc", "Omniscience", "Meditate"]:
        obs = observed(hand=[card(cid, "SKILL")])
        assert risk(obs, cid)["stop_reason"] == "LETHAL_RISK_UNASSESSED"
    obs = observed(potions=[{"potion_slot_id": "p0", "potion_id": "DistilledChaos"}])
    assert assess_action_risk(obs, {"type": "use_potion", "payload": {"potion_slot_id": "p0"}})["stop_reason"] == "LETHAL_RISK_UNASSESSED"


def meditate_survival_observation():
    obs = observed(hp=11, block=21, powers=[power("Controlled", 6)],
                   stance={"stance_id": "Neutral"}, hand=[card("Meditate", "SKILL")],
                   monsters=[monster(12, hits=3, powers=[power("Time Warp", 10)])])
    obs["combat"]["discard_pile"] = [card("Defend_P", "SKILL"), card("EmptyBody", "SKILL")]
    return obs


def test_meditate_counts_mental_fortress_for_the_live_two_hp_survival_line():
    obs = meditate_survival_observation()
    original = deepcopy(obs)
    assert risk(obs, "Meditate") is None
    assert obs == original
    obs["combat"]["player"]["current_hp"] = 9
    result = risk(obs, "Meditate")
    assert result["stop_reason"] == "LETHAL_RISK" and result["projected_hp"] == 0


def test_actual_a20_meditate_public_snapshot_is_safe_without_changing_live_state():
    obs = json.loads((Path(__file__).parent / "fixtures" / "meditate_risk_live.json").read_text(encoding="utf-8"))
    original = deepcopy(obs)
    player = obs["combat"]["player"]
    assert (player["current_hp"], player["block"]) == (11, 21)
    assert risk(obs, "card_00088") is None
    assert obs == original


@pytest.mark.parametrize("change", ["already_calm", "no_fortress", "no_block"])
def test_meditate_does_not_invent_stance_block(change):
    obs = meditate_survival_observation()
    player = obs["combat"]["player"]
    if change == "already_calm":
        player["stance"]["stance_id"] = "Calm"
    elif change == "no_fortress":
        player["powers"] = []
    else:
        player["powers"].append(power("NoBlockPower", 1))
    assert risk(obs, "Meditate")["projected_hp"] == -4


@pytest.mark.parametrize("change", ["missing_pile", "burn", "decay", "regret", "regret_in_hand", "missing_stance"])
def test_meditate_unresolved_or_harmful_selection_still_fails_closed(change):
    obs = meditate_survival_observation()
    combat = obs["combat"]
    if change == "missing_pile":
        del combat["discard_pile"]
    elif change == "missing_stance":
        del combat["player"]["stance"]
    elif change == "regret_in_hand":
        combat["hand"].append(card("Regret", "CURSE"))
    else:
        identity = {"burn": "Burn", "decay": "Decay", "regret": "Regret"}[change]
        combat["discard_pile"].append(card(identity, "STATUS" if change == "burn" else "CURSE"))
    result = risk(obs, "Meditate")
    assert result is not None and result["uncertainties"]


def test_meditate_does_not_resolve_the_twelfth_card_time_warp_risk():
    obs = meditate_survival_observation()
    obs["combat"]["monsters"][0]["powers"] = [power("Time Warp", 11)]
    assert risk(obs, "Meditate")["stop_reason"] == "LETHAL_RISK_UNASSESSED"


@pytest.mark.parametrize("text", ["[Accept] Lose #r6 HP.", "[接受] 失去 #r6 点生命。", "50%: Lose 6 HP."])
def test_visible_event_hp_cost_is_blocked_at_equal_hp(text):
    obs = {"decision_kind": "event", "run": {"current_hp": 6},
           "screen": {"event": {"options": [{"choice_id": "ch", "text": text}]}}}
    result = assess_action_risk(obs, {"type": "choose_option", "payload": {"choice_id": "ch"}})
    assert result["stop_reason"] == "LETHAL_RISK"


def test_guard_preserves_prefix_and_blocks_candidate_without_a_native_call():
    before = state([action(payload={"card_instance_id": "c1"})])
    after = state([action("end_turn")], seq=1)
    after["observation"].update(observed(hp=5, monsters=[monster(5)]))
    session = FakeSession([before, after])
    response = Operator(session).dispatch({"op": "plan", "plan": plan([
        {"type": "play_card"}, {"type": "end_turn"}, {"type": "proceed"},
    ])})
    result = response["result"]
    assert not response["ok"] and not result["completed"]
    assert result["stop_reason"] == "LETHAL_RISK"
    assert result["steps_attempted"] == result["steps_completed"] == 1
    assert len(session.submissions) == 1 and session.call_counts == {"sts_submit_actions": 1}
    assert result["blocked_action"]["step"] == 1
    assert result["blocked_action"]["risk"]["projected_hp"] == 0
    assert session.last_observe == after


def test_first_step_lethal_guard_never_submits_and_does_not_change_observation():
    initial = state([action("end_turn")])
    initial["observation"].update(observed(hp=1, monsters=[monster(1)]))
    original = deepcopy(initial)
    session = FakeSession([initial])
    result = PlanExecutor(session).execute(plan([{"type": "end_turn"}]))
    assert result["stop_reason"] == "LETHAL_RISK"
    assert result["steps_attempted"] == result["steps_completed"] == 0
    assert session.submissions == [] and session.last_observe == original


def test_safe_end_turn_is_submitted_once():
    initial = state([action("end_turn")])
    initial["observation"].update(observed(hp=2, monsters=[monster(1)]))
    session = FakeSession([initial, state([], seq=1, turn=2)])
    result = PlanExecutor(session).execute(plan([{"type": "end_turn"}]))
    assert result["completed"] and result["stop_reason"] == "END_TURN"
    assert len(session.submissions) == 1


def test_guarded_session_can_replan_block_then_safely_end_turn():
    initial = state([action("end_turn"), action(payload={"card_instance_id": "Defend_R"})])
    initial["observation"].update(observed(hp=5, hand=[card("Defend_R", "SKILL", block=5)], monsters=[monster(5)]))
    protected = state([action("end_turn")], seq=1)
    protected["observation"].update(observed(hp=5, block=5, monsters=[monster(5)]))
    session = FakeSession([initial, protected, state([], seq=2, turn=2)])
    executor = PlanExecutor(session)
    assert executor.execute(plan([{"type": "end_turn"}]))["stop_reason"] == "LETHAL_RISK"
    result = executor.execute(plan([{"type": "play_card"}, {"type": "end_turn"}]))
    assert result["completed"] and result["steps_completed"] == 2
    assert len(session.submissions) == 2
