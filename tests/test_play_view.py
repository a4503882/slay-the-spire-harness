from __future__ import annotations

from copy import deepcopy

import pytest

from sts_harness.canonical import sha256_document
from sts_harness.operator_channel import write_document
from sts_harness.operator_plan import StateView, _matches
from sts_harness.operator_view import play_response, play_view, project_state
from test_operator_plan import action, state


def public_state(seq=0):
    strike = {"card_instance_id": "c1", "card_id": "Strike_R", "name": "Strike", "type": "ATTACK",
              "damage": 6, "cost_for_turn": 1, "description": "Deal 6 damage.", "is_playable": True}
    defend = {"card_instance_id": "c2", "card_id": "Defend_R", "name": "Defend", "block": 5,
              "cost_for_turn": 1, "description": "Gain 5 Block.", "retain": False}
    actions = [action(payload={"card_instance_id": "c1", "target_id": target}, identity=f"a{i}",
                      label=f"Play Strike on {target}") for i, target in enumerate(("m1", "m2"))]
    actions.append(action("end_turn", label="End turn", identity="end"))
    for item in actions[:2]:
        item["presentation"] = {"name": "Strike", "damage": 6, "description": "Deal 6 damage."}
    data = state(actions, seq=seq)
    data["observation"]["run"].update(
        deck=[deepcopy(strike), deepcopy(defend)],
        relics=[{"relic_id": "PenNib", "name": "Pen Nib", "counter": 3,
                 "description": "Every 10th Attack deals double damage."},
                {"relic_id": "Sozu", "name": "Sozu", "counter": -1,
                 "description": "Gain Energy. You cannot obtain potions."}])
    data["observation"]["combat"].update(
        hand=[strike, defend],
        monsters=[{"target_id": target, "name": target, "current_hp": 25, "intent": "ATTACK",
                   "move_adjusted_damage": 7, "move_hits": 1} for target in ("m1", "m2")],
        draw_pile={"count": 5, "order_hidden": True,
                   "cards": [{"card_id": "Strike_R", "upgrades": 0, "damage": 6, "count": 3},
                             {"card_id": "Defend_R", "upgrades": 0, "block": 5, "count": 2}]},
        card_play_counts=[{"card_instance_id": "c1", "card_id": "Strike_R", "count": 1}])
    data["observation"]["map"] = {"nodes": [{"map_node_id": "n1", "children": ["n2"]}]}
    return data


def apply_collection(update, previous=None):
    if isinstance(update, list):
        return deepcopy(update)
    rows = {} if update["mode"] == "full" else deepcopy(previous)
    for key in update.get("remove", []):
        del rows[key]
    for key, fields in update["set"].items():
        rows.setdefault(key, {}).update(deepcopy(fields))
    for key, fields in update.get("remove_fields", {}).items():
        for field in fields:
            del rows[key][field]
    if "order" in update:
        rows = {key: rows[key] for key in update["order"]}
    return rows


def restore_play(current, previous=None):
    """Materialize references/collections in test memory; never touch the game."""
    result = deepcopy(current)
    context = {} if current["context"]["mode"] == "full" else deepcopy(previous["context"])
    for key in current["context"]["remove"]:
        del context[key]
    for key, value in current["context"]["set"].items():
        context[key] = apply_collection(value, context.get(key)) if key in {"deck", "relics"} else value
    result["context"] = context
    descriptions = {} if current["descriptions"]["mode"] == "full" else deepcopy(previous["descriptions"])
    descriptions.update(current["descriptions"]["set"])
    for key in current["descriptions"]["remove"]:
        del descriptions[key]
    result["descriptions"] = descriptions
    combat = result["observation"].get("combat")
    old_combat = previous["observation"].get("combat") if previous else {}
    old_combat = old_combat or {}
    if combat:
        if "card_play_counts" in combat:
            combat["card_play_counts"] = apply_collection(combat["card_play_counts"], old_combat.get("card_play_counts"))
        if "draw_pile" in combat:
            combat["draw_pile"]["cards"] = apply_collection(
                combat["draw_pile"]["cards"], old_combat.get("draw_pile", {}).get("cards"))
    return result


def expand_public_observation(restored):
    def expand(value):
        if isinstance(value, list):
            return [expand(item) for item in value]
        if not isinstance(value, dict):
            return value
        value = {key: expand(item) for key, item in value.items()}
        if "description_ref" in value:
            value["description"] = restored["descriptions"][value.pop("description_ref")]
        return value

    obs = deepcopy(restored["observation"])
    for key, value in restored["context"].items():
        if key in {"deck", "relics"}:
            obs["run"][key] = list(value.values()) if isinstance(value, dict) else value
        elif key == "map":
            obs["map"] = value
    combat = obs.get("combat")
    if combat:
        if isinstance(combat.get("card_play_counts"), dict):
            combat["card_play_counts"] = list(combat["card_play_counts"].values())
        if isinstance(combat.get("draw_pile", {}).get("cards"), dict):
            combat["draw_pile"]["cards"] = list(combat["draw_pile"]["cards"].values())
    return expand(obs)


def save(directory, request_id, view, **fields):
    response = {"ok": True, "request_id": request_id, "state": view, **fields}
    (directory / "responses").mkdir(exist_ok=True)
    write_document(directory / "responses" / f"{request_id}.json", response)
    return response


def test_play_views_preserve_burning_elites_and_marker_only_map_changes():
    source = public_state()
    source["observation"]["map"] = {
        "current_node": {"map_node_id": "start", "x": 0, "y": -1},
        "nodes": [{"map_node_id": "elite", "x": 1, "y": 6, "symbol": "E",
                   "has_emerald_key": False}],
    }
    source["observation"].setdefault("screen", {})["map_choice"] = {
        "next_nodes": deepcopy(source["observation"]["map"]["nodes"]),
    }
    baseline = play_view(source)
    restored = restore_play(baseline)
    assert expand_public_observation(restored) == source["observation"]

    changed = deepcopy(source)
    changed["observation"]["map"]["nodes"][0]["has_emerald_key"] = True
    changed["observation"]["screen"]["map_choice"]["next_nodes"][0]["has_emerald_key"] = True
    delta = play_view(changed, source)
    assert delta["context"]["set"]["map"]["nodes"][0]["has_emerald_key"] is True
    assert delta["observation"]["screen"]["map_choice"]["next_nodes"][0]["has_emerald_key"] is True
    assert expand_public_observation(restore_play(delta, restored)) == changed["observation"]
    assert play_view(changed, full_context=True)["context"]["set"]["map"] == changed["observation"]["map"]


def test_play_baseline_deduplicates_descriptions_and_restores_all_public_fields():
    source = public_state()
    original = deepcopy(source)
    projected = play_view(source)
    hand = projected["observation"]["combat"]["hand"]
    deck = projected["context"]["set"]["deck"]["set"]
    assert hand[0]["description_ref"] == deck["c1"]["description_ref"]
    assert "description" not in hand[0]
    assert len(projected["descriptions"]["set"]) == 4
    assert expand_public_observation(restore_play(projected)) == source["observation"]
    assert projected["legal_actions_hash"] == source["legal_actions"]["legal_actions_hash"]
    assert projected["observation"]["observation_hash"] == source["observation"]["observation_hash"]
    assert projected["authority"] == source["authority"]
    assert source == original


def test_play_changes_patch_only_changed_counters_and_recover_complete_state():
    first = public_state()
    second = public_state(seq=1)
    second["observation"]["run"]["relics"][0]["counter"] = 4
    second["observation"]["run"]["deck"][0]["cost_for_turn"] = 0
    second["observation"]["combat"]["hand"][0]["cost_for_turn"] = 0
    second["observation"]["combat"]["card_play_counts"][0]["count"] = 2
    second["observation"]["combat"]["draw_pile"]["cards"][0]["count"] = 2
    second["observation"]["combat"]["draw_pile"]["count"] = 4
    original = deepcopy((first, second))
    projected = play_view(second, first)
    assert projected["context"]["set"]["relics"] == {
        "mode": "changes", "set": {"PenNib": {"counter": 4}}, "remove": []}
    assert projected["context"]["set"]["deck"]["set"] == {"c1": {"cost_for_turn": 0}}
    assert projected["descriptions"] == {"mode": "changes", "set": {}, "remove": []}
    combat = projected["observation"]["combat"]
    assert combat["card_play_counts"]["set"] == {"c1": {"count": 2}}
    assert list(combat["draw_pile"]["cards"]["set"].values()) == [{"count": 2}]
    recovered = restore_play(projected, restore_play(play_view(first)))
    assert expand_public_observation(recovered) == second["observation"]
    assert (first, second) == original


def test_changed_effect_description_is_new_context_and_active_values_remain_complete():
    first = public_state()
    second = public_state(seq=1)
    second["observation"]["combat"]["hand"][0].update(
        damage=12, description="Deal 12 damage. Exhaust.", exhausts=True, free_to_play_once=True)
    projected = play_view(second, first)
    card = projected["observation"]["combat"]["hand"][0]
    assert card["damage"] == 12 and card["exhausts"] and card["free_to_play_once"]
    assert projected["descriptions"]["set"][card["description_ref"]] == "Deal 12 damage. Exhaust."
    assert expand_public_observation(restore_play(projected, restore_play(play_view(first)))) == second["observation"]


def test_collection_deletion_field_removal_and_reordering_are_recoverable():
    first = public_state()
    second = deepcopy(first)
    second["observation"]["run"]["deck"].reverse()
    del second["observation"]["run"]["deck"][0]["retain"]
    second["observation"]["run"]["relics"].pop()
    second["observation"]["combat"]["card_play_counts"] = []
    second["observation"].pop("map")
    update = play_view(second, first)
    deck = update["context"]["set"]["deck"]
    assert deck["order"] == ["c2", "c1"] and deck["remove_fields"] == {"c2": ["retain"]}
    assert update["context"]["set"]["relics"]["remove"] == ["Sozu"]
    assert update["context"]["remove"] == ["map"]
    assert update["descriptions"]["remove"]
    assert expand_public_observation(restore_play(update, restore_play(play_view(first)))) == second["observation"]


@pytest.mark.parametrize("kind", ["card_reward", "grid_select", "hand_select", "shop", "map", "rest"])
def test_play_preserves_every_current_option_and_exact_binding(kind):
    actions = [action("choose_option", label="Duplicate option", payload={"choice_id": f"choice_{i}"}, identity=f"a{i}")
               for i in range(3)]
    actions += [action("select_cards", label="Select", payload={"card_instance_ids": ["c1", "c2"],
                       "confirm": False, "selection_template_id": "template"}, identity="selection"),
                action("select_cards", label="Confirm", payload={"card_instance_ids": [], "confirm": True,
                       "selection_template_id": "template"}, identity="confirm"),
                action("choose_map_node", label="Choose node", payload={"map_node_id": "node_1_2"}, identity="map")]
    source = state(actions, kind=kind, turn=None)
    source["observation"]["screen"] = {"selection": {"cards": [{"card_instance_id": "c1", "description": "A choice."},
                                                               {"card_instance_id": "c2", "description": "Another choice."}],
                                                       "min_cards": 0, "max_cards": 2, "selected_cards": []}}
    projected = play_view(source)
    assert len(projected["legal_actions"]) == len(actions)
    for item, original in zip(projected["legal_actions"], actions):
        matches = [candidate["action_id"] for candidate in actions if _matches(item["step"], candidate)]
        assert matches == [original["action_id"]]
    assert all(item["binding"] == "current_decision_only" for item in projected["legal_actions"][:3])
    assert len(projected["observation"]["screen"]["selection"]["cards"]) == 2
    assert expand_public_observation(restore_play(projected)) == source["observation"]


def test_play_preserves_all_combat_targets_and_explicit_ambiguity():
    source = public_state()
    projected = play_view(source)
    assert [entry["step"]["payload"]["target_id"] for entry in projected["legal_actions"][:2]] == ["m1", "m2"]
    assert [entry["step"]["payload"]["card_instance_id"] for entry in projected["legal_actions"][:2]] == ["c1", "c1"]
    ambiguous = play_view(state([action(), action(identity="a2")]))
    assert all(item["binding"] == "ambiguous" for item in ambiguous["legal_actions"])


@pytest.mark.parametrize("bad_rows", [[{"name": "unidentified", "counter": 1}],
                                    [{"relic_id": "same", "counter": 1}, {"relic_id": "same", "counter": 2}]])
def test_unknown_or_duplicate_collection_ids_keep_full_content(bad_rows):
    first = public_state()
    second = deepcopy(first)
    second["observation"]["run"]["relics"] = bad_rows
    projected = play_view(second, first)
    assert projected["context"]["set"]["relics"] == bad_rows
    assert expand_public_observation(restore_play(projected, restore_play(play_view(first)))) == second["observation"]


def test_full_context_expands_all_details_and_collections_without_previous_view():
    first = public_state()
    second = deepcopy(first)
    second["observation"]["run"]["relics"][0]["counter"] += 1
    expanded = play_view(second, first, full_context=True)
    expected = project_state(second, full_context=True)
    expected["legal_actions_hash"] = second["legal_actions"]["legal_actions_hash"]
    expected["descriptions"] = play_view(second)["descriptions"]
    assert expanded == expected
    assert expanded["observation"]["combat"]["hand"][0]["description"] == "Deal 6 damage."
    assert expanded["context"]["set"]["relics"] == second["observation"]["run"]["relics"]


def test_play_response_restores_requested_hash_with_out_of_order_and_empty_deltas(tmp_path):
    first = public_state()
    second = public_state(seq=1)
    second["observation"]["run"]["relics"][0]["counter"] = 4
    view = StateView()
    save(tmp_path, "01", view.render(first))
    save(tmp_path, "03", view.render(second))
    receipt = {"stop_reason": "PLAN_COMPLETE", "steps_completed": 1, "receipts": [{"verified": True}]}
    requested = save(tmp_path, "02", view.render(second), result=receipt)
    save(tmp_path, "04", view.render(public_state(seq=3)))
    original = deepcopy(requested)
    rendered = play_response(tmp_path, requested)
    assert rendered["view"] == rendered["state"]["mode"] == "play"
    assert rendered["state"]["id"] == sha256_document(second)
    assert rendered["result"] == receipt and requested == original
    assert rendered["state"]["data"]["context"] == {"mode": "changes", "set": {}, "remove": []}
    restored = play_response(tmp_path, requested, full_context=True)["state"]["data"]
    assert restored["context"]["set"]["relics"][0]["counter"] == 4
    assert restored["observation"]["decision_id"] == "decision_1"


@pytest.mark.parametrize("damage", ["missing", "tampered"])
def test_play_history_failure_keeps_verified_receipt_and_never_substitutes_latest(tmp_path, damage):
    view = StateView()
    baseline = save(tmp_path, "01", view.render(public_state()))
    receipt = {"stop_reason": "PLAN_COMPLETE", "steps_completed": 1, "receipts": [{"verified": True}]}
    requested = save(tmp_path, "02", view.render(public_state(seq=1)), result=receipt)
    save(tmp_path, "03", StateView().render(public_state(seq=9)))
    if damage == "missing":
        (tmp_path / "responses" / "01.json").unlink()
    else:
        baseline["state"]["data"]["observation"]["run"]["gold"] = 999
        write_document(tmp_path / "responses" / "01.json", baseline)
    original = deepcopy(requested)
    rendered = play_response(tmp_path, requested)
    assert rendered["ok"] and rendered["result"] == receipt and requested == original
    assert rendered["state"] == {"mode": "unavailable", "requires_result_read": True}
    assert "PLAY_VIEW_UNAVAILABLE" in rendered["view_error"] and "do not resubmit" in rendered["view_error"]


def test_play_unknown_outcome_does_not_read_history_or_change_outcome(tmp_path):
    response = {"ok": False, "result": {"stop_reason": "NATIVE_ACTION_OUTCOME_UNKNOWN"},
                "state": {"mode": "unavailable", "requires_observe": True}}
    rendered = play_response(tmp_path, response)
    assert rendered["state"] == response["state"] and rendered["result"] == response["result"]
    assert rendered["ok"] is False and not list(tmp_path.iterdir())
