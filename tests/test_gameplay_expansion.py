from copy import deepcopy

import pytest

from sts_harness.action_verify import verify_action_effect
from sts_harness.gameplay_scope import CHARACTER_IDS, supported_run
from sts_harness.legal_actions import build_legal_actions
from sts_harness.live_connection import supported_transition
from sts_harness.observation import BRIDGE_PROTOCOL_VERSION, BRIDGE_VERSION, StateNormalizer
from sts_harness.operator_plan import PlanExecutor
from sts_harness.rpc_protocol import RpcFailure
from sts_harness.runtime import H1Runtime

from test_action_verify import _snapshot
from test_observation import raw_combat_state
from test_operator_plan import FakeSession, action, plan, state


def current_raw(character="WATCHER", ascension=20):
    raw = raw_combat_state()
    raw.update(bridge_version=BRIDGE_VERSION, protocol_version=BRIDGE_PROTOCOL_VERSION)
    raw["game_state"].update({"class": character, "ascension_level": ascension})
    raw["game_state"]["combat_state"]["card_play_counts"] = []
    return raw


def menu():
    return {"bridge_version": BRIDGE_VERSION, "protocol_version": BRIDGE_PROTOCOL_VERSION,
            "available_commands": ["start", "state"], "ready_for_command": True, "in_game": False}


def reset_params(character, ascension):
    return {"character_id": character, "ascension": ascension, "seed": "SCOPE2026",
            "fairness_profile": "player_visible.v1", "policy_mode": "human_supervised",
            "max_episode_decisions": 100, "max_episode_seconds": 60}


@pytest.mark.parametrize("character", CHARACTER_IDS)
@pytest.mark.parametrize("ascension", range(21))
def test_all_vanilla_character_difficulty_pairs_can_be_taken_over(character, ascension):
    raw = current_raw(character, ascension)
    obs = StateNormalizer("ep_scope", "native_scope").normalize(raw, 1)
    legal = build_legal_actions(raw, obs).document
    assert supported_transition({"observation": obs, "legal_actions": legal})
    obs["ready_for_action"] = False
    assert not supported_transition({"observation": obs, "legal_actions": legal})


@pytest.mark.parametrize("character,ascension", [("MODDED", 0), ("silent", 0), (None, 0),
    ("WATCHER", -1), ("WATCHER", 21), ("WATCHER", True), ("WATCHER", False),
    ("WATCHER", 1.0), ("WATCHER", "20"), ("WATCHER", None)])
def test_invalid_scope_rejected_before_any_native_command(tmp_path, character, ascension):
    commands = []
    runtime = H1Runtime(run_dir=tmp_path, episode_id="ep_scope", native_session_id="native_scope",
                        environment_fingerprint_id="sha256:fixture", controller_nonce="secret",
                        command_sink=commands.append, state_timeout_seconds=0.1)
    runtime.ingest_bridge_document(menu())
    assert not supported_run({"character_id": character, "ascension": ascension})
    with pytest.raises(RpcFailure, match="supported characters"):
        runtime.reset(reset_params(character, ascension))
    assert commands == []


@pytest.mark.parametrize("character", CHARACTER_IDS)
@pytest.mark.parametrize("ascension", [0, 10, 20])
def test_reset_sends_exact_character_and_difficulty_and_checks_native_readback(tmp_path, character, ascension):
    commands = []
    def sink(command):
        commands.append(command)
        runtime.ingest_bridge_document(current_raw(character, ascension))
    runtime = H1Runtime(run_dir=tmp_path, episode_id="ep_scope", native_session_id="native_scope",
                        environment_fingerprint_id="sha256:fixture", controller_nonce="secret",
                        command_sink=sink, state_timeout_seconds=0.1)
    runtime.ingest_bridge_document(menu())
    result = runtime.reset(reset_params(character, ascension))
    assert commands == [f"start {character.lower()} {ascension} SCOPE2026"]
    assert result["observation"]["run"]["character_id"] == character
    assert result["observation"]["run"]["ascension"] == ascension
    assert runtime.dispatch("capabilities", {})["gameplay"]["maximum_ascension"] == 20


def test_start_readback_mismatch_freezes_episode(tmp_path):
    commands = []
    def sink(command):
        commands.append(command)
        runtime.ingest_bridge_document(current_raw("IRONCLAD", 0))
    runtime = H1Runtime(run_dir=tmp_path, episode_id="ep_scope", native_session_id="native_scope",
                        environment_fingerprint_id="sha256:fixture", controller_nonce="secret",
                        command_sink=sink, state_timeout_seconds=0.1)
    runtime.ingest_bridge_document(menu())
    with pytest.raises(RpcFailure, match="START_RUN_UNVERIFIED"):
        runtime.reset(reset_params("DEFECT", 20))
    with pytest.raises(RpcFailure, match="EPISODE_FAILED"):
        runtime.observe()
    assert len(commands) == 1


def test_old_bridge_keeps_historical_envelope_and_new_bridge_advertises_all_characters():
    raw = menu()
    obs = StateNormalizer("ep_scope", "native_scope").normalize(raw, 1)
    template = build_legal_actions(raw, obs).document["templates"][0]
    assert template["allowed_character_ids"] == list(CHARACTER_IDS)
    assert template["maximum_ascension"] == 20
    raw["bridge_version"] = "1.2.1-sts-harness.3"
    obs = StateNormalizer("ep_scope", "native_scope").normalize(raw, 1)
    assert build_legal_actions(raw, obs).document["templates"][0]["maximum_ascension"] == 0
    combat = current_raw()
    combat["bridge_version"] = "1.2.1-sts-harness.3"
    obs = StateNormalizer("ep_scope", "native_scope").normalize(combat, 1)
    assert not supported_transition({"observation": obs, "legal_actions": build_legal_actions(combat, obs).document})


def test_orb_order_slots_focus_and_watcher_stance_survive_public_projection():
    raw = current_raw("DEFECT")
    player = raw["game_state"]["combat_state"]["player"]
    player.update(max_orbs=4, stance={"id": "Neutral", "name": "Neutral", "description": "", "rng": "hidden"},
                  powers=[{"id": "Focus", "name": "Focus", "amount": 2}],
                  orbs=[{"id": "Dark", "name": "Dark", "evoke_amount": 42, "passive_amount": 8},
                        {"id": "Frost", "name": "Frost", "evoke_amount": 7, "passive_amount": 4},
                        {"id": "Empty", "name": "Empty"}])
    normalizer = StateNormalizer("ep_scope", "native_scope")
    before = normalizer.normalize(raw, 1)
    view = before["combat"]["player"]
    assert view["max_orbs"] == 4
    assert [o["orb_id"] for o in view["orbs"]] == ["Dark", "Frost", "Empty"]
    assert view["orbs"][0]["evoke_amount"] == 42
    assert view["powers"][0]["amount"] == 2
    raw["game_state"]["class"] = "WATCHER"
    player["stance"] = {"id": "Wrath", "name": "Wrath", "description": "Double attack damage"}
    after = normalizer.normalize(raw, 2)
    assert after["combat"]["player"]["stance"]["stance_id"] == "Wrath"
    assert "rng" not in repr(before) and "raw-strike" not in repr(before)
    assert before["combat"]["draw_pile"]["order_hidden"] is True


def test_scry_exposes_only_selection_cards_and_allows_zero_or_multiple_discards():
    raw = current_raw()
    game = raw["game_state"]
    shown = deepcopy(game["combat_state"]["hand"])
    game.update(screen_type="GRID", screen_name="GRID", is_screen_up=True,
                choice_list=[c["name"] for c in shown],
                screen_state={"for_scry": True, "any_number": True, "num_cards": 2,
                              "cards": shown, "selected_cards": [], "selection_text": "Discard any of these cards"})
    raw["available_commands"] = ["choose", "confirm", "state"]
    normalizer = StateNormalizer("ep_scope", "native_scope")
    before, legal = _snapshot(normalizer, raw, 1)
    selection = before.observation["screen"]["selection"]
    assert selection["mode"] == "scry" and selection["minimum"] == 0
    assert len(selection["cards"]) == 2
    assert any(a["type"] == "select_cards" and a["payload"]["confirm"] for a in legal.document["actions"])
    raw["game_state"]["combat_state"]["draw_pile"].reverse()
    hidden_reorder = StateNormalizer("ep_scope", "native_scope").normalize(raw, 1)
    assert before.observation["observation_hash"] == hidden_reorder["observation_hash"]


@pytest.mark.parametrize("valid", [True, False])
def test_self_redraw_requires_this_cards_own_native_play_counter(valid):
    raw = current_raw("THE_SILENT")
    normalizer = StateNormalizer("ep_scope", "native_scope")
    before, legal = _snapshot(normalizer, raw, 1)
    native = next(a for a in legal.native_actions.values() if a.action_type == "play_card")
    raw["game_state"]["combat_state"]["card_play_counts"] = [
        {"uuid": "raw-strike" if valid else "raw-defend", "id": "Strike_R", "count": 1}]
    after, _ = _snapshot(normalizer, raw, 2)
    verified, proof = verify_action_effect(native, before, after)
    assert verified is valid
    if valid:
        assert proof["card_play_count_increased"]
    assert "raw-strike" not in repr(after.observation)


@pytest.mark.parametrize("retain", [True, False])
@pytest.mark.parametrize("turn_end_pending", [True, False, None])
def test_end_turn_can_pause_for_well_laid_plans_but_not_an_unrelated_discard(retain, turn_end_pending):
    raw = current_raw("THE_SILENT")
    normalizer = StateNormalizer("ep_scope", "native_scope")
    before, legal = _snapshot(normalizer, raw, 1)
    native = next(a for a in legal.native_actions.values() if a.action_type == "end_turn")
    game = raw["game_state"]
    if turn_end_pending is not None:
        game["combat_state"]["turn_end_pending"] = turn_end_pending
    game.update(screen_type="HAND_SELECT", screen_name="HAND_SELECT", is_screen_up=True,
                screen_state={"hand": deepcopy(game["combat_state"]["hand"]), "selected": [],
                              "max_cards": 1, "can_pick_zero": True, "for_retain": retain})
    raw["available_commands"] = ["choose", "confirm", "state"]
    after, _ = _snapshot(normalizer, raw, 2)
    verified, proof = verify_action_effect(native, before, after)
    assert verified is retain
    if retain:
        assert proof["end_turn_retention_pending"]


@pytest.mark.parametrize("changed_identity", ["episode_id", "native_session_id", "run_id", "room_id", "combat_id"])
def test_end_turn_retention_cannot_cross_native_identity(changed_identity):
    raw = current_raw("THE_SILENT")
    normalizer = StateNormalizer("ep_scope", "native_scope")
    before, legal = _snapshot(normalizer, raw, 1)
    native = next(a for a in legal.native_actions.values() if a.action_type == "end_turn")
    game = raw["game_state"]
    game["combat_state"]["turn_end_pending"] = False
    game.update(screen_type="HAND_SELECT", screen_name="HAND_SELECT", is_screen_up=True,
                screen_state={"hand": deepcopy(game["combat_state"]["hand"]), "selected": [],
                              "max_cards": 1, "can_pick_zero": True, "for_retain": True})
    raw["available_commands"] = ["choose", "confirm", "state"]
    after, _ = _snapshot(normalizer, raw, 2)
    after.observation[changed_identity] = "different_identity"
    verified, proof = verify_action_effect(native, before, after)
    assert not verified
    assert "end_turn_retention_pending" not in proof


def test_choose_one_combat_reward_plan_can_select_then_play_without_a_second_client():
    choose = action("choose_option", label="Take Stance", identity="choose")
    play = action(payload={"card_instance_id": "chosen"}, identity="play")
    session = FakeSession([state([choose], kind="card_reward"), state([play], seq=1), state([], seq=2)])
    result = PlanExecutor(session).execute(plan([
        {"type": "choose_option", "label": "Take Stance"},
        {"type": "play_card", "payload": {"card_instance_id": "chosen"}},
    ]))
    assert result["steps_completed"] == 2 and result["completed"]


def test_plan_does_not_cross_into_a_different_combat_with_the_same_turn_number():
    before, after = state([action()]), state([action()], seq=1)
    before["observation"]["combat_id"], after["observation"]["combat_id"] = "combat1", "combat2"
    session = FakeSession([before, after])
    result = PlanExecutor(session).execute(plan([{"type": "play_card"}, {"type": "play_card"}]))
    assert result["stop_reason"] == "COMBAT_BOUNDARY_CHANGED" and result["steps_completed"] == 1
