"""Render saved public observations for a model without another game request.

The raw response remains the audit record. This view resolves its delta chain
locally, removes duplicate action presentations, and supplies reusable plan
steps. It never chooses, submits, or substitutes an action.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .canonical import sha256_document
from .operator_channel import read_document
from .operator_plan import _matches

VOLATILE_IDS = {"choice_id", "shop_item_id", "selection_template_id"}

def _threat_assessment(data: dict) -> dict | None:
    """Display the same conservative public forecast used by the action guard."""
    from .lethal_risk import end_turn_forecast

    observation = data.get("observation") or {}
    combat = observation.get("combat")
    if not isinstance(combat, dict):
        return None
    forecast = end_turn_forecast(observation)
    if forecast["current_hp"] is None:
        return None
    attackers = []
    for monster in combat.get("monsters") or []:
        if monster.get("is_gone") or monster.get("half_dead") or monster.get("current_hp", 1) <= 0:
            continue
        damage, hits = monster.get("move_adjusted_damage"), monster.get("move_hits")
        if "ATTACK" in str(monster.get("intent")) and type(damage) is int and type(hits) is int:
            attackers.append({"name": monster.get("name"), "target_id": monster.get("target_id"),
                              "damage_per_hit": damage, "hits": hits, "total": damage * hits})
    self_only = deepcopy(observation)
    self_only["combat"]["monsters"] = []
    self_forecast = end_turn_forecast(self_only)
    self_sources = self_forecast["damage_sources"]
    incoming = sum(a["total"] for a in attackers)
    return {
        "current_hp": forecast["current_hp"], "current_block": forecast["current_block"],
        "incoming_attack_damage_raw": incoming, "incoming_attack_damage": incoming,
        "incoming_modifiers": [], "attackers": attackers,
        "self_damage_end_of_turn": sum(s["damage_per_hit"] * s["hits"] for s in self_sources),
        "self_damage_sources": self_sources,
        "lethal_if_unmitigated": forecast["lethal_risk"],
        "lethal_self_damage_only": self_forecast["lethal_risk"],
        "end_turn_forecast": forecast,
    }


def _apply_delta(data: dict, view: dict) -> dict:
    data = deepcopy(data)
    for pointer in view["remove"]:
        parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer[1:].split("/")]
        parent = data
        for part in parts[:-1]:
            parent = parent[part]
        del parent[parts[-1]]
    for pointer, value in view["set"].items():
        if pointer == "":
            data = deepcopy(value)
            continue
        parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer[1:].split("/")]
        parent = data
        for part in parts[:-1]:
            parent = parent[part]
        parent[parts[-1]] = deepcopy(value)
    return data


def reconstruct_state(directory: Path, response: dict) -> tuple[dict, dict | None]:
    """Follow state hashes, not filenames: an interrupt can finish out of order."""
    view = response["state"]
    chain = []
    by_id = None
    seen = set()
    while view["mode"] == "delta":
        chain.append(view)
        base = view["base"]
        if base in seen:
            raise ValueError("cyclic state history")
        seen.add(base)
        if by_id is None:
            by_id = {}
            for path in (directory / "responses").glob("*.json"):
                saved = read_document(path).get("state", {})
                # Empty deltas can have id == base. They cannot supply their
                # own baseline; keep the earlier substantive state instead.
                if saved.get("mode") == "baseline":
                    by_id[saved["id"]] = saved
                elif saved.get("mode") == "delta" and saved["id"] != saved["base"]:
                    by_id.setdefault(saved["id"], saved)
        if base not in by_id:
            raise ValueError("missing state baseline or delta")
        view = by_id[base]
    if view["mode"] != "baseline":
        raise ValueError("state is unavailable")
    data = deepcopy(view["data"])
    if sha256_document(data) != view["id"]:
        raise ValueError("baseline hash mismatch")
    previous = None
    for delta in reversed(chain):
        previous = data
        data = _apply_delta(data, delta)
        if sha256_document(data) != delta["id"]:
            raise ValueError("delta hash mismatch")
    return data, previous


def _context(data: dict) -> dict:
    obs = data.get("observation", {})
    run = obs.get("run") or {}
    context = {key: deepcopy(run[key]) for key in ("deck", "relics") if key in run}
    if "map" in obs:
        context["map"] = deepcopy(obs["map"])
    return context


def project_state(data: dict, previous: dict | None = None, *, full_context: bool = False) -> dict:
    result = deepcopy(data)
    observation = result["observation"]
    context = _context(data)
    before = _context(previous) if previous is not None else {}
    complete = full_context or previous is None
    result["context"] = {
        "mode": "full" if complete else "changes",
        "set": {key: value for key, value in context.items() if complete or key not in before or before[key] != value},
        "remove": [] if complete else sorted(before.keys() - context.keys()),
    }
    observation.pop("map", None)
    for key in ("deck", "relics"):
        if observation.get("run"):
            observation["run"].pop(key, None)

    cards = {}
    for zone in (observation.get("combat") or {}).values():
        if isinstance(zone, list):
            for card in zone:
                if isinstance(card, dict) and "card_instance_id" in card:
                    cards[card["card_instance_id"]] = card
    actions = data.get("legal_actions", {}).get("actions", [])
    compact_actions = []
    for action in actions:
        step = {"type": action["type"]}
        if action.get("label"):
            step["label"] = action["label"]
        payload = {k: v for k, v in action.get("payload", {}).items() if k not in VOLATILE_IDS}
        if payload:
            step["payload"] = payload
        matches = sum(_matches(step, candidate) for candidate in actions)
        entry = {k: deepcopy(v) for k, v in action.items()
                 if k not in {"action_id", "selector", "type", "label", "payload", "presentation"}}
        if matches != 1:
            # Identical labels (e.g. two card rewards) still need the current
            # decision's exact ID. Never turn ambiguity into "first match".
            step["payload"] = deepcopy(action.get("payload", {}))
            matches = sum(_matches(step, candidate) for candidate in actions)
            entry["binding"] = "current_decision_only" if matches == 1 else "ambiguous"
        entry["step"] = step
        card = cards.get(action.get("payload", {}).get("card_instance_id"), {})
        presentation = {k: deepcopy(v) for k, v in action.get("presentation", {}).items()
                        if k not in card or card[k] != v}
        if presentation:
            entry["presentation"] = presentation
        compact_actions.append(entry)
    result["legal_actions"] = compact_actions
    threat = _threat_assessment(data)
    if threat is not None:
        result["threat"] = threat
    return result


def decision_response(directory: Path, response: dict, *, full_context: bool = False) -> dict:
    result = deepcopy(response)
    result["view"] = "decision"
    result.get("result", {}).pop("counters", None)  # Already present at top level.
    if response.get("state", {}).get("mode") == "unavailable":
        return result
    try:
        data, previous = reconstruct_state(directory, response)
        result["state"] = {"mode": "decision", "id": response["state"]["id"],
                           "data": project_state(data, previous, full_context=full_context)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        # Rendering failure does not change the recorded action outcome.
        result["state"] = {"mode": "unavailable", "requires_result_read": True}
        result["view_error"] = f"DECISION_VIEW_UNAVAILABLE: {exc}; read this request with --view raw; do not resubmit"
    return result


def _play_descriptions(value, descriptions: dict[str, str]):
    """Share identical public text; changing effect text gets a new reference."""
    if isinstance(value, list):
        return [_play_descriptions(item, descriptions) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _play_descriptions(item, descriptions) for key, item in value.items()}
    description = result.get("description")
    if isinstance(description, str) and "description_ref" not in result:
        reference = "d" + sha256_document(description).removeprefix("sha256:")[:16]
        if reference in descriptions and descriptions[reference] != description:
            raise ValueError("description reference collision")
        descriptions[reference] = description
        result.pop("description")
        result["description_ref"] = reference
    return result


def _play_projection(data: dict) -> tuple[dict, dict[str, str]]:
    projected = project_state(data, full_context=True)
    legal = data.get("legal_actions") or {}
    if "legal_actions_hash" in legal:
        projected["legal_actions_hash"] = legal["legal_actions_hash"]
    descriptions: dict[str, str] = {}
    return _play_descriptions(projected, descriptions), descriptions


def _play_rows(rows: list, identity: str | None) -> dict[str, dict] | None:
    keyed = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        key = row.get(identity) if identity is not None else sha256_document(
            {field: value for field, value in row.items() if field != "count"}
        )
        if not isinstance(key, str) or not key or key in keyed:
            # Missing/duplicate identities cannot support an item delta safely.
            return None
        keyed[key] = row
    return keyed


def _play_collection(current: list, previous, identity: str | None, *, complete: bool):
    """Represent list changes as shallow item patches, preserving exact order.

    In full mode ``set`` contains complete rows. In changes mode merge each
    ``set`` row into the existing row, delete ``remove_fields`` and ``remove``
    entries, then apply ``order`` when present. New rows contain all fields.
    Unknown or duplicate identities retain the complete original list.
    """
    now = _play_rows(current, identity)
    before = _play_rows(previous, identity) if isinstance(previous, list) else None
    if now is None:
        return deepcopy(current)
    if complete or before is None:
        return {"mode": "full", "set": deepcopy(now), "order": list(now)}
    changed = {}
    removed_fields = {}
    for key, row in now.items():
        old = before.get(key, {})
        fields = {field: deepcopy(value) for field, value in row.items()
                  if field not in old or old[field] != value}
        if fields or key not in before:
            changed[key] = fields
        removed = sorted(old.keys() - row.keys())
        if removed:
            removed_fields[key] = removed
    result = {"mode": "changes", "set": changed, "remove": sorted(before.keys() - now.keys())}
    if removed_fields:
        result["remove_fields"] = removed_fields
    if list(before) != list(now):
        result["order"] = list(now)
    return result


def play_view(data: dict, previous: dict | None = None, *, full_context: bool = False) -> dict:
    """Render a recoverable play view from full *raw public* state dictionaries.

    Current observations, hand values and every legal step/target remain
    present. Repeated descriptions and non-actionable context/count collections
    use local references or item deltas against ``previous``. No cache, policy,
    game request, raw state or audit hash is changed. ``full_context`` expands
    descriptions and lists using the existing full decision projection.
    """
    if full_context:
        result = project_state(data, full_context=True)
        legal = data.get("legal_actions") or {}
        if "legal_actions_hash" in legal:
            result["legal_actions_hash"] = legal["legal_actions_hash"]
        descriptions: dict[str, str] = {}
        _play_descriptions(result, descriptions)
        # Keep the complete lookup alongside the expanded text so later compact
        # responses can use the same references after a context recovery.
        result["descriptions"] = {"mode": "full", "set": descriptions, "remove": []}
        return result
    result, descriptions = _play_projection(data)
    before, old_descriptions = _play_projection(previous) if previous is not None else ({}, {})
    complete = previous is None
    current_context = result["context"]["set"]
    old_context = before.get("context", {}).get("set", {})
    context_set = {}
    for key, value in current_context.items():
        if key in {"deck", "relics"} and isinstance(value, list):
            update = _play_collection(value, old_context.get(key),
                                      "card_instance_id" if key == "deck" else "relic_id", complete=complete)
            if complete or key not in old_context or old_context[key] != value:
                context_set[key] = update
        elif complete or key not in old_context or old_context[key] != value:
            context_set[key] = value
    result["context"] = {
        "mode": "full" if complete else "changes", "set": context_set,
        "remove": [] if complete else sorted(old_context.keys() - current_context.keys()),
    }
    combat = result["observation"].get("combat")
    old_combat = before.get("observation", {}).get("combat") or {}
    if isinstance(combat, dict):
        if isinstance(combat.get("card_play_counts"), list):
            combat["card_play_counts"] = _play_collection(
                combat["card_play_counts"], old_combat.get("card_play_counts"),
                "card_instance_id", complete=complete)
        draw = combat.get("draw_pile")
        old_draw = old_combat.get("draw_pile") or {}
        if isinstance(draw, dict) and isinstance(draw.get("cards"), list):
            draw["cards"] = _play_collection(draw["cards"], old_draw.get("cards"), None, complete=complete)
    result["descriptions"] = {
        "mode": "full" if complete else "changes",
        "set": {key: value for key, value in descriptions.items() if complete or key not in old_descriptions},
        "remove": [] if complete else sorted(old_descriptions.keys() - descriptions.keys()),
    }
    return result


def play_response(directory: Path, response: dict, *, full_context: bool = False) -> dict:
    """Render one saved response using only its hash-verified public history."""
    result = deepcopy(response)
    result["view"] = "play"
    result.get("result", {}).pop("counters", None)
    if response.get("state", {}).get("mode") == "unavailable":
        return result
    try:
        data, previous = reconstruct_state(directory, response)
        result["state"] = {"mode": "play", "id": response["state"]["id"],
                           "data": play_view(data, previous, full_context=full_context)}
    except (ValueError, KeyError, TypeError, OSError) as exc:
        result["state"] = {"mode": "unavailable", "requires_result_read": True}
        result["view_error"] = f"PLAY_VIEW_UNAVAILABLE: {exc}; read this request with --view raw; do not resubmit"
    return result
