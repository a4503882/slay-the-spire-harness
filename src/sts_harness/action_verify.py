from __future__ import annotations

from collections import Counter
from typing import Any

from .canonical import sha256_document
from .legal_actions import NativeAction
from .replay_checkpoint import identity_rebased
from .transition import StateSnapshot


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _semantic_observation(observation: dict[str, Any]) -> dict[str, Any]:
    value = identity_rebased(observation)
    if not isinstance(value, dict):
        raise ValueError("semantic observation must remain an object")
    return value


def _card_locations(snapshot: StateSnapshot) -> dict[str, str]:
    combat = _dict(snapshot.observation.get("combat"))
    result: dict[str, str] = {}
    for location in ("hand", "discard_pile", "exhaust_pile", "limbo"):
        for card in _rows(combat.get(location)):
            card_id = card.get("card_instance_id")
            if isinstance(card_id, str):
                result[card_id] = location
    card_in_play = combat.get("card_in_play")
    if isinstance(card_in_play, dict) and isinstance(card_in_play.get("card_instance_id"), str):
        result[card_in_play["card_instance_id"]] = "card_in_play"
    return result


def _run(snapshot: StateSnapshot) -> dict[str, Any]:
    return _dict(snapshot.observation.get("run"))


def _screen(snapshot: StateSnapshot) -> dict[str, Any]:
    return _dict(snapshot.observation.get("screen"))


def _card_semantic_count(snapshot: StateSnapshot, selector: dict[str, Any]) -> int:
    return sum(
        1
        for card in _rows(_run(snapshot).get("deck"))
        if card.get("card_id") == selector.get("card_id")
        and card.get("upgrades") == selector.get("upgrades")
        and card.get("misc") == selector.get("misc")
    )


def _combat_hand_semantic_count(snapshot: StateSnapshot, selector: dict[str, Any]) -> int:
    return sum(
        1
        for card in _rows(_dict(snapshot.observation.get("combat")).get("hand"))
        if card.get("card_id") == selector.get("card_id")
        and card.get("upgrades") == selector.get("upgrades")
        and card.get("misc") == selector.get("misc")
    )


def _owned_relic_ids(snapshot: StateSnapshot) -> list[Any]:
    return [relic.get("relic_id") for relic in _rows(_run(snapshot).get("relics"))]


def _owned_potion_ids(snapshot: StateSnapshot) -> list[Any]:
    return [potion.get("potion_id") for potion in _rows(_run(snapshot).get("potions"))]


def _visible_run_reward_hash(snapshot: StateSnapshot) -> str:
    run = _run(snapshot)
    reward_state = {
        key: run.get(key)
        for key in ("current_hp", "max_hp", "gold", "deck", "relics", "potions")
    }
    return sha256_document(identity_rebased(reward_state))


_WISH_CHOICES = {
    "BecomeAlmighty": ("Strength", "POWER"),
    "FameAndFortune": ("gold", "SKILL"),
    "LiveForever": ("Plated Armor", "POWER"),
}


def _power_amount(combat: dict[str, Any], power_id: str) -> int | None:
    powers = _dict(combat.get("player")).get("powers")
    if not isinstance(powers, list):
        return None
    matches = [power for power in _rows(powers) if power.get("power_id") == power_id]
    if not matches:
        return 0
    if len(matches) == 1 and type(matches[0].get("amount")) is int:
        return matches[0]["amount"]
    return None


def _master_deck_unchanged(before: StateSnapshot, after: StateSnapshot) -> bool:
    """Check master-deck equality while ignoring transient combat playability.

    The native bridge evaluates ``canUse(player, null)`` even on master-deck
    cards during combat, so ``is_playable`` flips when energy or screen state
    changes across a turn boundary.
    """
    before_deck = _run(before).get("deck")
    after_deck = _run(after).get("deck")
    if not (isinstance(before_deck, list) and isinstance(after_deck, list)):
        return False
    if len(before_deck) != len(after_deck):
        return False
    return all(
        isinstance(pre, dict)
        and isinstance(post, dict)
        and {k: v for k, v in pre.items() if k != "is_playable"}
        == {k: v for k, v in post.items() if k != "is_playable"}
        for pre, post in zip(before_deck, after_deck)
    )


def _wish_choice_effect(
    action: NativeAction, before: StateSnapshot, after: StateSnapshot
) -> tuple[bool, dict[str, Any]]:
    """Wish's choice cards apply an effect; they are never acquired cards."""
    selector = _dict(action.selector.get("card"))
    effect, _ = _WISH_CHOICES[selector["card_id"]]
    before_combat = _dict(before.observation.get("combat"))
    after_combat = _dict(after.observation.get("combat"))
    reward = _dict(_screen(before).get("card_reward"))
    choices = _rows(reward.get("cards"))
    selected = [card for card in choices if card.get("choice_id") == action.payload.get("choice_id")]
    expected = selected[0].get("magic_number") if len(selected) == 1 else None
    wish = _dict(before_combat.get("card_in_play"))
    wish_id = wish.get("card_instance_id")
    locations = _card_locations(after)
    destination = locations.get(wish_id) if isinstance(wish_id, str) else None
    settled_cards = [card for card in _rows(after_combat.get(destination))
                     if card.get("card_instance_id") == wish_id] if destination else []
    settled_elsewhere = any(
        card.get("card_instance_id") == wish_id
        for zone in ("hand", "discard_pile", "exhaust_pile", "limbo") if zone != destination
        for card in _rows(after_combat.get(zone))
    ) or _dict(after_combat.get("card_in_play")).get("card_instance_id") == wish_id
    if effect == "gold":
        pre_amount, post_amount = _run(before).get("gold"), _run(after).get("gold")
    else:
        pre_amount = _power_amount(before_combat, effect)
        post_amount = _power_amount(after_combat, effect)
    effect_applied = (
        type(expected) is int and expected > 0
        and type(pre_amount) is int and type(post_amount) is int
        and post_amount - pre_amount == expected
    )
    same_context = all(
        isinstance(before.observation.get(key), str) and bool(before.observation[key])
        and before.observation[key] == after.observation.get(key)
        for key in ("episode_id", "native_session_id", "run_id", "room_id", "combat_id")
    )
    completed = (
        after.state_seq > before.state_seq and same_context
        and before.observation.get("decision_kind") == "card_reward"
        and _screen(before).get("native_screen_type") == "CARD_REWARD"
        and _screen(before).get("is_screen_up") is True
        and _screen(before).get("room_phase") == "COMBAT"
        and reward.get("skip_available") is False and reward.get("bowl_available") is False
        and len(choices) == 3 and {card.get("card_id") for card in choices} == set(_WISH_CHOICES)
        and all(card.get("rarity") == "SPECIAL" and card.get("cost") == -2
                and card.get("type") == _WISH_CHOICES[card["card_id"]][1] for card in choices)
        and len(selected) == 1
        and all(selected[0].get(key) == selector.get(key)
                for key in ("card_id", "upgrades", "magic_number"))
        and wish.get("card_id") == "Wish" and wish.get("exhausts") is True
        and isinstance(wish_id, str) and bool(wish_id)
        and len(settled_cards) == 1 and not settled_elsewhere
        and all(settled_cards[0].get(key) == wish.get(key) for key in ("card_id", "upgrades"))
        and (destination == "exhaust_pile" or (destination == "discard_pile"
             and "Strange Spoon" in _owned_relic_ids(before)
             and "Strange Spoon" in _owned_relic_ids(after)))
        and type(before_combat.get("turn")) is int and type(after_combat.get("turn")) is int
        and before_combat["turn"] == after_combat["turn"]
        and after.observation.get("decision_kind") == "combat"
        and _screen(after).get("native_screen_type") == "NONE"
        and _screen(after).get("is_screen_up") is False
        and _screen(after).get("room_phase") == "COMBAT"
        and "card_reward" not in _screen(after)
        and _master_deck_unchanged(before, after)
        and effect_applied
    )
    return completed, {
        "card_destination": "wish_effect",
        "wish_card_instance_id": wish_id,
        "wish_post_location": destination,
        "wish_effect": effect,
        "expected_effect_delta": expected,
        "pre_effect_amount": pre_amount,
        "post_effect_amount": post_amount,
        "wish_choice_completed": completed,
    }


def _meditate_retrieval_before_scry(
    before: StateSnapshot, after: StateSnapshot, selected_id: str
) -> bool:
    """Prove the completed retrieval when next-turn Foresight opens another grid."""
    identities = ("episode_id", "native_session_id", "run_id", "room_id", "combat_id")
    if any(
        not isinstance(before.observation.get(key), str)
        or before.observation[key] != after.observation.get(key)
        for key in identities
    ):
        return False
    before_combat = _dict(before.observation.get("combat"))
    after_combat = _dict(after.observation.get("combat"))
    before_selection = _dict(_screen(before).get("selection"))
    after_selection = _dict(_screen(after).get("selection"))
    before_turn, after_turn = before_combat.get("turn"), after_combat.get("turn")
    maximum = before_selection.get("maximum")
    selected_ids = [
        card.get("card_instance_id")
        for card in _rows(before_selection.get("selected_cards"))
    ] + [selected_id]
    if not (
        after.state_seq > before.state_seq
        and before.observation.get("decision_kind") == "grid_select"
        and after.observation.get("decision_kind") == "grid_select"
        and before_selection.get("mode") == "select"
        and after_selection.get("mode") == "scry"
        and before_selection.get("any_number") is False
        and type(maximum) is int and maximum in (1, 2)
        and before_selection.get("minimum") == maximum
        and len(selected_ids) == maximum
        and all(isinstance(card_id, str) for card_id in selected_ids)
        and len(set(selected_ids)) == maximum
        and _dict(before_combat.get("card_in_play")).get("card_id") == "Meditate"
        and type(before_turn) is int and type(after_turn) is int
        and after_turn == before_turn + 1
        and _dict(_dict(after_combat.get("player")).get("stance")).get("stance_id") == "Calm"
    ):
        return False
    before_cards = _rows(before_selection.get("cards")) + _rows(before_selection.get("selected_cards"))
    after_hand = _rows(after_combat.get("hand"))
    before_locations, after_locations = _card_locations(before), _card_locations(after)
    for card_id in selected_ids:
        candidates = [card for card in before_cards if card.get("card_instance_id") == card_id]
        received = [card for card in after_hand if card.get("card_instance_id") == card_id]
        if not (
            before_locations.get(card_id) == "discard_pile"
            and after_locations.get(card_id) == "hand"
            and candidates and len(received) == 1
            and isinstance(candidates[0].get("card_id"), str)
            and all(received[0].get(key) == candidates[0].get(key) for key in ("card_id", "upgrades"))
        ):
            return False
    return True


def _same_codex_context(before: StateSnapshot, after: StateSnapshot) -> bool:
    return all(
        isinstance(before.observation.get(key), str)
        and bool(before.observation[key])
        and before.observation[key] == after.observation.get(key)
        for key in ("episode_id", "native_session_id", "run_id", "room_id", "combat_id")
    ) and all("Nilry's Codex" in _owned_relic_ids(s) for s in (before, after))


def _is_codex_reward(snapshot: StateSnapshot) -> bool:
    screen = _screen(snapshot)
    reward = _dict(screen.get("card_reward"))
    cards = _rows(reward.get("cards"))
    return (
        snapshot.observation.get("decision_kind") == "card_reward"
        and screen.get("native_screen_type") == "CARD_REWARD"
        and screen.get("is_screen_up") is True
        and screen.get("room_phase") == "COMBAT"
        and reward.get("source") == "nilrys_codex"
        and reward.get("skip_available") is True
        and reward.get("bowl_available") is False
        and len(cards) == 3
        and len({card.get("card_id") for card in cards}) == 3
        and len({card.get("choice_id") for card in cards}) == 3
        and all(isinstance(card.get("card_id"), str) and bool(card["card_id"])
                and isinstance(card.get("choice_id"), str) and bool(card["choice_id"])
                and card.get("type") in {"ATTACK", "SKILL", "POWER"} for card in cards)
        and not _dict(snapshot.observation.get("combat")).get("card_in_play")
    )


def _combat_card_counts(snapshot: StateSnapshot) -> Counter | None:
    """Count public card identities across piles, without exposing draw order.

    A Codex card can already be in the next turn's hand when the bridge
    settles. Dynamic damage and turn costs must not change its identity.
    """
    combat = _dict(snapshot.observation.get("combat"))
    if not combat or combat.get("card_in_play"):
        return None
    counts: Counter = Counter()
    for zone in ("hand", "discard_pile", "exhaust_pile", "limbo", "draw_pile"):
        rows = combat.get(zone)
        if zone == "draw_pile":
            rows = _dict(rows).get("cards")
        if not isinstance(rows, list):
            return None
        total = 0
        for card in rows:
            if not isinstance(card, dict):
                return None
            amount = card.get("count") if zone == "draw_pile" else 1
            if not (isinstance(card.get("card_id"), str) and card["card_id"]
                    and type(card.get("upgrades")) is int and card["upgrades"] >= 0
                    and type(amount) is int and amount > 0):
                return None
            counts[(card["card_id"], card["upgrades"], card.get("misc"))] += amount
            total += amount
        if zone == "draw_pile" and _dict(combat[zone]).get("count") != total:
            return None
    return counts


def _codex_choice_effect(action: NativeAction, before: StateSnapshot,
                        after: StateSnapshot) -> tuple[bool, dict[str, Any]]:
    before_turn = _dict(before.observation.get("combat")).get("turn")
    after_turn = _dict(after.observation.get("combat")).get("turn")
    screen = _screen(after)
    proof: dict[str, Any] = {"card_destination": "combat_draw_pile", "codex_choice_completed": False}
    if not (
        _is_codex_reward(before) and _same_codex_context(before, after)
        and after.state_seq > before.state_seq
        and type(before_turn) is int and before_turn > 0
        and _master_deck_unchanged(before, after)
    ):
        return False, proof
    choices = _rows(_dict(_screen(before).get("card_reward")).get("cards"))
    skipping = action.action_type == "return_or_skip"
    if skipping:
        valid_choice = action.selector.get("semantic") in {"return", "skip"}
    else:
        selected = [c for c in choices if c["choice_id"] == action.payload.get("choice_id")]
        selector = _dict(action.selector.get("card"))
        valid_choice = (
            action.action_type == "choose_option"
            and action.selector.get("semantic") == "take_card"
            and len(selected) == 1
            and all(selector.get(k) == selected[0].get(k) for k in ("card_id", "upgrades", "misc"))
        )
    if not valid_choice:
        return False, proof
    # Closing Codex resumes end-turn effects. Transient's final Fading tick
    # (or another combat-ending effect) can settle directly at rewards, with
    # neither a next turn nor combat piles left to compare.
    combat_ended = (
        after.observation.get("combat") is None
        and after.observation.get("decision_kind") == "combat_reward"
        and screen.get("native_screen_type") == "COMBAT_REWARD"
        and screen.get("is_screen_up") is True
        and screen.get("room_phase") == "COMPLETE"
        and screen.get("room_type") == _screen(before).get("room_type")
        and all(_run(before).get(k) == _run(after).get(k)
                for k in ("act", "floor", "character_id", "ascension", "room_type"))
        and type(_run(after).get("current_hp")) is int and _run(after)["current_hp"] > 0
        and _run(after).get("terminal") is False
        and bool(_rows(_dict(screen.get("combat_reward")).get("rewards")))
        and any(a.get("type") in {"choose_option", "proceed"}
                for a in _rows(after.legal_actions.get("actions")))
    )
    if combat_ended:
        proof.update({"codex_choice_completed": True, "combat_ended": True,
                      "card_destination": "combat_ended"})
        if skipping:
            proof["codex_skipped"] = True
        return True, proof
    if not (
        type(after_turn) is int and after_turn == before_turn + 1
        and after.observation.get("decision_kind") == "combat"
        and screen.get("native_screen_type") == "NONE"
        and screen.get("is_screen_up") is False and screen.get("room_phase") == "COMBAT"
    ):
        return False, proof
    pre_counts, post_counts = _combat_card_counts(before), _combat_card_counts(after)
    if pre_counts is None or post_counts is None:
        return False, proof
    if skipping:
        completed = action.selector.get("semantic") in {"return", "skip"} and all(
            pre_counts[(c["card_id"], c.get("upgrades"), c.get("misc"))]
            == post_counts[(c["card_id"], c.get("upgrades"), c.get("misc"))]
            for c in choices
        )
        proof["codex_skipped"] = completed
    else:
        selected = [c for c in choices if c["choice_id"] == action.payload.get("choice_id")]
        selector = _dict(action.selector.get("card"))
        if len(selected) != 1 or action.selector.get("semantic") != "take_card":
            return False, proof
        card = selected[0]
        key = (card["card_id"], card.get("upgrades"), card.get("misc"))
        completed = all(selector.get(k) == card.get(k) for k in ("card_id", "upgrades", "misc")) and (
            post_counts[key] == pre_counts[key] + 1
        )
        proof.update({"pre_card_count": pre_counts[key], "post_card_count": post_counts[key]})
    proof["codex_choice_completed"] = completed
    return completed, proof


def verify_action_effect(
    action: NativeAction,
    before: StateSnapshot,
    after: StateSnapshot,
) -> tuple[bool, dict[str, Any]]:
    """Verify one native action from observable pre/post state only."""

    before_observation = before.observation
    after_observation = after.observation
    semantic_changed = sha256_document(_semantic_observation(before_observation)) != sha256_document(
        _semantic_observation(after_observation)
    )
    proof: dict[str, Any] = {
        "new_stable_state": after.state_seq > before.state_seq,
        "semantic_state_changed": semantic_changed,
        "pre_decision_id": before_observation.get("decision_id"),
        "post_decision_id": after_observation.get("decision_id"),
        "pre_state_seq": before.state_seq,
        "post_state_seq": after.state_seq,
        "pre_observation_hash": before_observation.get("observation_hash"),
        "post_observation_hash": after_observation.get("observation_hash"),
    }
    action_type = action.action_type

    if action_type == "play_card":
        card_id = action.payload.get("card_instance_id")
        before_location = _card_locations(before).get(card_id)
        after_location = _card_locations(after).get(card_id)
        combat_ended = before_observation.get("combat") is not None and (
            after_observation.get("combat") is None
            or after_observation.get("decision_kind") in {"game_over", "victory"}
        )
        before_combat = _dict(before_observation.get("combat"))
        after_combat = _dict(after_observation.get("combat"))
        before_counts = before_combat.get("card_play_counts")
        after_counts = after_combat.get("card_play_counts")
        def play_count(rows):
            return sum(row.get("count", 0) for row in _rows(rows)
                       if row.get("card_instance_id") == card_id and type(row.get("count")) is int)
        replayed_to_hand = (
            before_location == after_location == "hand"
            and isinstance(before_counts, list) and isinstance(after_counts, list)
            and before_observation.get("combat_id") is not None
            and all(before_observation.get(key) == after_observation.get(key)
                    for key in ("episode_id", "native_session_id", "run_id", "combat_id"))
            and before_combat.get("turn") == after_combat.get("turn")
            and play_count(after_counts) > play_count(before_counts)
        )
        proof.update(
            {
                "card_instance_id": card_id,
                "pre_location": before_location,
                "post_location": after_location,
                "combat_ended": combat_ended,
            }
        )
        if replayed_to_hand:
            proof["card_play_count_increased"] = True
            proof["pre_card_play_count"] = play_count(before_counts)
            proof["post_card_play_count"] = play_count(after_counts)
        return before_location == "hand" and (after_location != "hand" or combat_ended or replayed_to_hand), proof

    if action_type == "end_turn":
        before_turn = _dict(before_observation.get("combat")).get("turn")
        after_turn = _dict(after_observation.get("combat")).get("turn")
        combat_ended = before_observation.get("combat") is not None and (
            after_observation.get("combat") is None
            or after_observation.get("decision_kind") in {"game_over", "victory"}
        )
        proof.update(
            {
                "pre_turn": before_turn,
                "post_turn": after_turn,
                "combat_ended": combat_ended,
            }
        )
        # The native RetainCardsAction identifies this intermediate state.
        # Its selection can remain open after the bridge's turn-ending flags
        # have already cleared, so those flags cannot be required here.
        retention_pending = (
            before_observation.get("decision_kind") == "combat"
            and after_observation.get("decision_kind") == "hand_select"
            and _dict(_screen(after).get("selection")).get("mode") == "retain"
            and before_turn == after_turn and type(before_turn) is int
            and before_observation.get("combat_id") is not None
            and all(before_observation.get(key) == after_observation.get(key)
                    for key in ("episode_id", "native_session_id", "run_id", "room_id", "combat_id"))
            and any(a.get("type") == "select_cards" for a in _rows(after.legal_actions.get("actions")))
        )
        if retention_pending:
            proof["end_turn_retention_pending"] = True
        codex_pending = (
            before_observation.get("decision_kind") == "combat"
            and _is_codex_reward(after) and _same_codex_context(before, after)
            and after.state_seq > before.state_seq
            and type(before_turn) is int and type(after_turn) is int and before_turn == after_turn
            and all(any(a.get("type") == "choose_option"
                        and _dict(a.get("payload")).get("choice_id") == c["choice_id"]
                        for a in _rows(after.legal_actions.get("actions")))
                    for c in _rows(_dict(_screen(after).get("card_reward")).get("cards")))
        )
        if codex_pending:
            proof["end_turn_codex_pending"] = True
        return combat_ended or retention_pending or codex_pending or (
            isinstance(before_turn, int) and isinstance(after_turn, int) and after_turn > before_turn
        ), proof

    if action_type == "choose_map_node":
        selected = action.payload.get("map_node_id")
        post_map = _dict(after_observation.get("map"))
        post_choice = _dict(_dict(after_observation.get("screen")).get("map_choice"))
        current_node = _dict(post_map.get("current_node"))
        if not current_node:
            # Historical bridge exports exposed current_node only while the map
            # screen itself was open. The current bridge exports it at all
            # stable in-run states; retain the screen fallback for fixtures and
            # explicit map-to-map transitions.
            current_node = _dict(post_choice.get("current_node"))
        current = current_node.get("map_node_id")
        room_changed = after_observation.get("room_id") != before_observation.get("room_id")
        selector = _dict(action.selector)
        boss_selected = selector.get("boss") is True
        post_screen = _screen(after)
        post_room_type = post_screen.get("room_type")
        post_room_phase = post_screen.get("room_phase")
        target_evidence_available = isinstance(current, str)
        target_matches = current == selected
        target_conflicts = (
            not boss_selected and target_evidence_available and not target_matches
        )
        boss_room_matches = (
            boss_selected
            and room_changed
            and post_room_type == "MonsterRoomBoss"
            and post_room_phase == "COMBAT"
        )
        proof.update(
            {
                "selected_map_node_id": selected,
                "post_current_map_node_id": current,
                "room_changed": room_changed,
                "target_evidence_available": target_evidence_available,
                "target_matches": target_matches,
                "target_conflicts": target_conflicts,
                "boss_selected": boss_selected,
                "post_room_type": post_room_type,
                "post_room_phase": post_room_phase,
                "boss_room_matches": boss_room_matches,
            }
        )
        if boss_selected:
            return boss_room_matches, proof
        # A generic room change is not proof that the requested branch was
        # taken. Missing target evidence and an explicit different node are
        # both unverified outcomes.
        return target_matches, proof

    if action_type in {"use_potion", "discard_potion"}:
        slot_id = action.payload.get("potion_slot_id")

        def potion_at(snapshot: StateSnapshot) -> Any:
            run = _dict(snapshot.observation.get("run"))
            for potion in _rows(run.get("potions")):
                if potion.get("potion_slot_id") == slot_id:
                    return potion.get("potion_id")
            return None

        before_potion = potion_at(before)
        after_potion = potion_at(after)
        combat_ended = before_observation.get("combat") is not None and (
            after_observation.get("combat") is None
            or after_observation.get("decision_kind") in {"game_over", "victory"}
        )
        proof.update(
            {
                "potion_slot_id": slot_id,
                "pre_potion_id": before_potion,
                "post_potion_id": after_potion,
                "combat_ended": combat_ended,
            }
        )
        return before_potion is not None and (before_potion != after_potion or combat_ended), proof

    if action_type in {"choose_option", "proceed", "return_or_skip"}:
        selector = action.selector
        decision_kind = selector.get("decision_kind") or before_observation.get("decision_kind")
        semantic = selector.get("semantic")
        if _dict(_screen(before).get("card_reward")).get("source") == "nilrys_codex":
            completed, codex_proof = _codex_choice_effect(action, before, after)
            proof.update(codex_proof)
            return completed, proof
        if decision_kind == "neow" and len(_rows(_screen(before).get("choices"))) > 1:
            before_reward_hash = _visible_run_reward_hash(before)
            after_reward_hash = _visible_run_reward_hash(after)
            reward_effect_visible = before_reward_hash != after_reward_hash
            selection = _dict(_screen(after).get("selection"))
            # Neow's transform/remove/upgrade rewards first open a mandatory
            # deck-selection modal. The reward itself cannot settle until the
            # next typed action; waiting for a deck change here is a deadlock.
            reward_selection_opened = (
                after.state_seq > before.state_seq
                and all(before_observation.get(key) is not None
                        and before_observation.get(key) == after_observation.get(key)
                        for key in ("episode_id", "native_session_id", "run_id", "room_id"))
                and after_observation.get("decision_kind") == "grid_select"
                and _screen(after).get("room_type") == "NeowRoom"
                and after_observation.get("combat") is None
                and selection.get("mode") in {"transform", "remove", "upgrade"}
                and isinstance(selection.get("maximum"), int)
                and not isinstance(selection.get("maximum"), bool)
                and selection["maximum"] > 0
                and bool(_rows(selection.get("cards")))
                and not selection.get("selected_cards")
                and any((row.get("type") == "select_cards" and row.get("payload", {}).get("card_instance_ids"))
                        or (row.get("type") == "remove_card" and row.get("payload", {}).get("card_instance_id"))
                        for row in _rows(after.legal_actions.get("actions")))
            )
            proof.update(
                {
                    "neow_reward_effect_visible": reward_effect_visible,
                    "pre_visible_run_reward_hash": before_reward_hash,
                    "post_visible_run_reward_hash": after_reward_hash,
                }
            )
            # Preserve the existing immediate-reward proof shape. Historical
            # proofs are not rewritten by adding an unrelated false field.
            if reward_selection_opened:
                proof["neow_reward_selection_opened"] = True
                proof["neow_selection_mode"] = selection["mode"]
            return semantic_changed and (reward_effect_visible or reward_selection_opened), proof
        if decision_kind == "card_reward" and semantic == "take_card":
            card_selector = _dict(selector.get("card"))
            in_combat_reward = _screen(before).get("room_phase") == "COMBAT"
            if in_combat_reward and card_selector.get("card_id") in _WISH_CHOICES:
                completed, wish_proof = _wish_choice_effect(action, before, after)
                proof.update(wish_proof)
                return completed, proof
            reward = _dict(_screen(before).get("card_reward"))
            choices = _rows(reward.get("cards"))
            # Stance Potion uses non-playable choice cards. Choosing one
            # changes the player's stance directly; no card enters the hand.
            stance_choice = (
                in_combat_reward
                and _run(before).get("character_id") == "WATCHER"
                and _screen(before).get("native_screen_type") == "CARD_REWARD"
                and reward.get("skip_available") is False
                and reward.get("bowl_available") is False
                and len(choices) == 2
                and {card.get("card_id") for card in choices} == {"Wrath", "Calm"}
                and all(card.get("type") == "STATUS" and card.get("cost") == -2 for card in choices)
                and card_selector.get("card_id") in {"Wrath", "Calm"}
            )
            if stance_choice:
                expected_stance = card_selector["card_id"]
                before_combat = _dict(before_observation.get("combat"))
                after_combat = _dict(after_observation.get("combat"))
                before_stance = _dict(_dict(before_combat.get("player")).get("stance")).get("stance_id")
                after_stance = _dict(_dict(after_combat.get("player")).get("stance")).get("stance_id")
                same_context = all(
                    isinstance(before_observation.get(key), str)
                    and bool(before_observation[key])
                    and before_observation[key] == after_observation.get(key)
                    for key in ("episode_id", "native_session_id", "run_id", "room_id", "combat_id")
                )
                completed = (
                    after.state_seq > before.state_seq
                    and same_context
                    and type(before_combat.get("turn")) is int
                    and before_combat["turn"] == after_combat.get("turn")
                    and _run(after).get("character_id") == "WATCHER"
                    and after_observation.get("decision_kind") == "combat"
                    and _screen(after).get("native_screen_type") == "NONE"
                    and _screen(after).get("is_screen_up") is False
                    and _screen(after).get("room_phase") == "COMBAT"
                    and after_stance == expected_stance
                )
                proof.update({
                    "card_destination": "player_stance",
                    "expected_stance_id": expected_stance,
                    "pre_stance_id": before_stance,
                    "post_stance_id": after_stance,
                    "stance_choice_completed": completed,
                })
                return completed, proof
            if in_combat_reward:
                before_count = _combat_hand_semantic_count(before, card_selector)
                after_count = _combat_hand_semantic_count(after, card_selector)
                destination = "combat_hand"
            else:
                before_count = _card_semantic_count(before, card_selector)
                after_count = _card_semantic_count(after, card_selector)
                destination = "master_deck"
            proof.update(
                {
                    "card_destination": destination,
                    "pre_card_count": before_count,
                    "post_card_count": after_count,
                }
            )
            return after_count > before_count, proof
        if decision_kind == "combat_reward" and semantic == "claim_reward":
            reward_type = selector.get("reward_type")
            before_rewards = _rows(_dict(_screen(before).get("combat_reward")).get("rewards"))
            after_rewards = _rows(_dict(_screen(after).get("combat_reward")).get("rewards"))
            reward_removed = len(after_rewards) < len(before_rewards)
            proof.update(
                {
                    "reward_type": reward_type,
                    "pre_reward_count": len(before_rewards),
                    "post_reward_count": len(after_rewards),
                }
            )
            if reward_type in {"GOLD", "STOLEN_GOLD"}:
                before_gold = _run(before).get("gold")
                after_gold = _run(after).get("gold")
                proof.update({"pre_gold": before_gold, "post_gold": after_gold})
                return reward_removed and isinstance(before_gold, int) and isinstance(after_gold, int) and after_gold > before_gold, proof
            if reward_type == "CARD":
                return after_observation.get("decision_kind") == "card_reward", proof
            if reward_type == "RELIC":
                relic_id = selector.get("relic_id")
                return reward_removed and relic_id in _owned_relic_ids(after), proof
            if reward_type == "POTION":
                potion_id = selector.get("potion_id")
                return reward_removed and potion_id in _owned_potion_ids(after), proof
            return reward_removed or semantic_changed, proof
        if decision_kind == "boss_reward" and semantic == "take_boss_relic":
            relic_id = selector.get("relic_id")
            proof["relic_id"] = relic_id
            return relic_id in _owned_relic_ids(after) and relic_id not in _owned_relic_ids(before), proof
        if decision_kind == "shop" and semantic == "open_card_removal":
            return after_observation.get("decision_kind") == "grid_select", proof
        return semantic_changed, proof

    if action_type == "buy_item":
        selector = action.selector
        item_kind = selector.get("item_kind")
        item = _dict(selector.get("item"))
        before_gold = _run(before).get("gold")
        after_gold = _run(after).get("gold")
        price = selector.get("price")
        acquired = False
        purchase_gold_bonus = 0
        if item_kind == "card":
            before_count = _card_semantic_count(before, item)
            after_count = _card_semantic_count(after, item)
            acquired = after_count > before_count
            # Ceramic Fish pays for adding a card, including shop purchases.
            # Require one observed target addition and continued ownership;
            # unrelated gold/deck changes must not authorize a refund.
            if "CeramicFish" in _owned_relic_ids(before):
                purchase_gold_bonus = 9
                acquired = (
                    after_count == before_count + 1
                    and len(_rows(_run(after).get("deck"))) == len(_rows(_run(before).get("deck"))) + 1
                    and "CeramicFish" in _owned_relic_ids(after)
                )
        elif item_kind == "relic":
            item_id = item.get("item_id")
            acquired = item_id in _owned_relic_ids(after) and item_id not in _owned_relic_ids(before)
        elif item_kind == "potion":
            item_id = item.get("item_id")
            acquired = _owned_potion_ids(after).count(item_id) > _owned_potion_ids(before).count(item_id)
        gold_coherent = (
            isinstance(before_gold, int)
            and isinstance(after_gold, int)
            and isinstance(price, int)
            and after_gold == before_gold - price + purchase_gold_bonus
        )
        proof.update(
            {
                "item_kind": item_kind,
                "price": price,
                "pre_gold": before_gold,
                "post_gold": after_gold,
                "acquired": acquired,
                "gold_coherent": gold_coherent,
            }
        )
        if purchase_gold_bonus:
            proof["purchase_gold_bonus"] = purchase_gold_bonus
            proof["purchase_gold_bonus_relic"] = "CeramicFish"
        return acquired and gold_coherent, proof

    if action_type == "rest_site_action":
        rest_action = action.selector.get("rest_action")
        before_hp = _run(before).get("current_hp")
        after_hp = _run(after).get("current_hp")
        after_rest = _dict(_screen(after).get("rest"))
        proof.update(
            {
                "rest_action": rest_action,
                "pre_hp": before_hp,
                "post_hp": after_hp,
                "post_has_rested": after_rest.get("has_rested"),
            }
        )
        if rest_action == "rest":
            same_rest_context = all(
                isinstance(before_observation.get(key), str)
                and bool(before_observation[key])
                and before_observation[key] == after_observation.get(key)
                for key in ("episode_id", "native_session_id", "run_id", "room_id")
            )
            before_max_hp = _run(before).get("max_hp")
            after_max_hp = _run(after).get("max_hp")
            hp_increased = (
                type(before_hp) is int
                and type(after_hp) is int
                and after_hp > before_hp
            )
            already_full = type(before_max_hp) is int and before_hp == before_max_hp
            if hp_increased:
                # Preserve the healing proof for an injured player. A full-HP
                # rest cannot heal above the pre-action maximum instead.
                return same_rest_context and not already_full, proof
            before_screen = _screen(before)
            after_screen = _screen(after)
            before_rest = _dict(before_screen.get("rest"))
            full_hp_rest_context = (
                same_rest_context
                and after.state_seq > before.state_seq
                and before_observation.get("decision_kind") == "rest"
                and before_screen.get("room_type") == "RestRoom"
                and after_screen.get("room_type") == "RestRoom"
                and before_screen.get("room_phase") == "INCOMPLETE"
                and after_screen.get("room_phase") == "COMPLETE"
                and before_rest.get("has_rested") is False
                and all(type(value) is int for value in (
                    before_hp, after_hp, before_max_hp, after_max_hp
                ))
                and before_hp > 0
                and before_hp == before_max_hp == after_hp == after_max_hp
            )
            # Dream Catcher opens its card reward instead of returning to the
            # campfire screen. Keep this branch tied to that relic, room, and
            # a usable native reward; a generic screen change is insufficient.
            reward = _dict(after_screen.get("card_reward"))
            reward_cards = _rows(reward.get("cards"))
            dream_catcher_reward_opened = (
                full_hp_rest_context
                and "Dream Catcher" in _owned_relic_ids(before)
                and "Dream Catcher" in _owned_relic_ids(after)
                and after_observation.get("decision_kind") == "card_reward"
                and after_screen.get("native_screen_type") == "CARD_REWARD"
                and after_screen.get("native_screen_name") == "CARD_REWARD"
                and after_screen.get("is_screen_up") is True
                and before_observation.get("combat") is None
                and after_observation.get("combat") is None
                and _run(after).get("terminal") is False
                and reward.get("source") is None
                and reward.get("skip_available") is True
                and bool(reward_cards)
                and all(
                    isinstance(card.get("choice_id"), str)
                    and bool(card["choice_id"])
                    and any(
                        row.get("type") == "choose_option"
                        and _dict(row.get("payload")).get("choice_id") == card["choice_id"]
                        for row in _rows(after.legal_actions.get("actions"))
                    )
                    for card in reward_cards
                )
            )
            full_hp_rest_completed = full_hp_rest_context and (
                (after_observation.get("decision_kind") == "rest"
                 and after_rest.get("has_rested") is True)
                or dream_catcher_reward_opened
            )
            if full_hp_rest_completed:
                proof.update({
                    "full_hp_rest_completed": True,
                    "pre_max_hp": before_max_hp,
                    "post_max_hp": after_max_hp,
                    "pre_has_rested": before_rest["has_rested"],
                    "pre_room_phase": before_screen["room_phase"],
                    "post_room_phase": after_screen["room_phase"],
                })
                if dream_catcher_reward_opened:
                    proof["dream_catcher_reward_opened"] = True
            return full_hp_rest_completed, proof
        return (
            after_observation.get("decision_kind") == "grid_select"
            or after_rest.get("has_rested") is True
            or after_observation.get("decision_kind") != "rest"
        ), proof

    if action_type in {"select_cards", "remove_card"}:
        selector = action.selector
        confirm = selector.get("confirm") is True
        if confirm:
            left_selection = after_observation.get("decision_kind") not in {"grid_select", "hand_select"}
            proof["left_selection_screen"] = left_selection
            return left_selection or semantic_changed, proof
        before_selection = _dict(_screen(before).get("selection"))
        after_selection = _dict(_screen(after).get("selection"))
        selected_ids = {
            card.get("card_instance_id")
            for card in _rows(after_selection.get("selected_cards"))
            if isinstance(card.get("card_instance_id"), str)
        }
        selected_id = action.payload.get("card_instance_id")
        if action_type == "select_cards":
            ids = action.payload.get("card_instance_ids")
            selected_id = ids[0] if isinstance(ids, list) and len(ids) == 1 else None
        left_selection = after_observation.get("decision_kind") not in {
            "grid_select",
            "hand_select",
        }
        entered_confirm = (
            before_selection.get("confirm_up") is not True
            and after_selection.get("confirm_up") is True
        )
        proof.update(
            {
                "selected_card_instance_id": selected_id,
                "post_selected_ids": sorted(selected_ids),
                "left_selection_screen": left_selection,
                "entered_confirm_stage": entered_confirm,
            }
        )
        retrieved_before_scry = (
            action_type == "select_cards"
            and selector.get("selection_mode") == "select"
            and isinstance(selected_id, str)
            and _meditate_retrieval_before_scry(before, after, selected_id)
        )
        proof["meditate_retrieval_before_scry"] = retrieved_before_scry
        return isinstance(selected_id, str) and (
            selected_id in selected_ids or entered_confirm or left_selection or retrieved_before_scry
        ), proof

    proof["unsupported_action_type"] = action_type
    return False, proof
