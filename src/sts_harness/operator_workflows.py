"""Small explicitly authorized workflows over current public native actions.

No reward, route, event-cost, merchandise or potion decision lives here.
"""
from __future__ import annotations

from copy import deepcopy

MAX_WORKFLOW_ACTIONS = 8
IDENTITY = ("episode_id", "native_session_id", "run_id")


def _unique(actions: list[dict]) -> tuple[dict | None, str | None]:
    if len(actions) != 1:
        return None, "ACTION_AMBIGUOUS" if actions else "NEEDS_DECISION_ACTION_UNAVAILABLE"
    return actions[0], None


def _deck(observation: dict) -> dict | None:
    cards = (observation.get("run") or {}).get("deck")
    if not isinstance(cards, list) or any(not isinstance(c, dict) or not c.get("card_instance_id") for c in cards):
        return None
    result = {c["card_instance_id"]: deepcopy(c) for c in cards}
    return result if len(result) == len(cards) else None


class ExplicitWorkflow:
    def __init__(self, step: dict, observation: dict):
        self.kind = step["type"]
        self.payload = step.get("payload", {})
        self.origin = {key: observation.get(key) for key in IDENTITY}
        self.room = observation.get("room_id")
        self.act = (observation.get("run") or {}).get("act")
        self.phase = "start"
        self.actions = 0
        self.before_deck = _deck(observation)
        self.before_gold = (observation.get("run") or {}).get("gold")
        self.price = None
        self.arrived_room = None

    def next(self, state: dict) -> tuple[dict | None, str | None, bool]:
        """Return one uniquely resolved action, a stop reason, or completion."""
        obs = state["observation"]
        if any(not value or obs.get(key) != value for key, value in self.origin.items()):
            return None, "ROOM_OR_RUN_CHANGED", False
        if (obs.get("run") or {}).get("act") != self.act:
            return None, "ACT_BOUNDARY_CHANGED", False
        if self.kind != "navigate" and obs.get("room_id") != self.room:
            return None, "ROOM_OR_RUN_CHANGED", False
        actions = state["legal_actions"]["actions"]
        kind = obs.get("decision_kind")
        screen = obs.get("screen") or {}
        if self.kind == "shop_remove":
            return self._remove(obs, actions, kind, screen)
        if self.kind == "navigate":
            return self._navigate(obs, actions, kind, screen)
        return self._open(obs, actions, self.kind.removeprefix("open_"))

    def _open(self, obs: dict, actions: list[dict], target: str) -> tuple:
        screen = obs.get("screen") or {}
        kind = obs.get("decision_kind")
        if self.phase == "opening":
            revealed = ((target == "shop" and kind == "shop" and (screen.get("shop") or {}).get("phase") == "inventory")
                        or (target == "chest" and (kind == "combat_reward" or (screen.get("treasure") or {}).get("chest_open") is True)))
            return None, "NEW_DECISION" if revealed else "WORKFLOW_NOT_VERIFIED", revealed
        if target == "shop":
            shop = screen.get("shop") or {}
            if kind != "shop" or shop.get("phase") != "entrance":
                return None, "NEEDS_DECISION_SHOP_ENTRANCE", False
            candidates = [a for a in actions if a["type"] == "choose_option"]
        else:
            if kind != "treasure" or (screen.get("treasure") or {}).get("chest_open") is not False:
                return None, "NEEDS_DECISION_CHEST_ENTRANCE", False
            # CommunicationMod opens a chest through its "open" choice.
            # Proceed is also legal here, but opens the map instead.
            opening_choices = {choice.get("choice_id") for choice in screen.get("choices", [])
                               if isinstance(choice.get("choice_id"), str)
                               and str(choice.get("label", "")).casefold() == "open"}
            candidates = [a for a in actions if a["type"] == "choose_option"
                          and a.get("payload", {}).get("choice_id") in opening_choices]
        action, reason = _unique(candidates)
        if action:
            self.phase = "opening"
        return action, reason, False

    def _remove(self, obs: dict, actions: list[dict], kind: str, screen: dict) -> tuple:
        target = self.payload["card_instance_id"]
        deck = _deck(obs)
        gold = (obs.get("run") or {}).get("gold")
        shop = screen.get("shop") or {}
        if self.phase == "start":
            if kind != "shop" or shop.get("phase") != "inventory":
                return None, "NEEDS_DECISION_SHOP_INVENTORY", False
            if self.before_deck is None or target not in self.before_deck or type(self.before_gold) is not int:
                return None, "NEEDS_DECISION_CARD_UNAVAILABLE", False
            price = shop.get("purge_cost")
            if type(price) is not int or price < 0 or price > self.payload["max_price"] or price > self.before_gold:
                return None, "GUARD_FAILED:max_price", False
            if shop.get("purge_available") is not True:
                return None, "NEEDS_DECISION_REMOVAL_UNAVAILABLE", False
            action, reason = _unique([a for a in actions if a["type"] == "choose_option"
                                     and (a.get("selector") or {}).get("semantic") == "open_card_removal"
                                     and (a.get("presentation") or {}).get("price") == price])
            if action:
                self.price, self.phase = price, "select"
            return action, reason, False
        expected = {k: v for k, v in self.before_deck.items() if k != target}
        if kind == "shop" and shop.get("phase") == "inventory":
            valid = deck == expected and type(gold) is int and gold == self.before_gold - self.price
            return None, None if valid else "WORKFLOW_NOT_VERIFIED", valid
        selection = screen.get("selection") or {}
        if kind != "grid_select" or selection.get("mode") != "remove":
            return None, "NEEDS_DECISION_REMOVAL_SELECTION", False
        # A price/deck change before the selected card settles is contradictory.
        if deck not in (self.before_deck, expected) or gold not in (self.before_gold, self.before_gold - self.price):
            return None, "WORKFLOW_NOT_VERIFIED", False
        if self.phase == "select":
            action, reason = _unique([a for a in actions if a["type"] == "remove_card" and a.get("payload", {}).get("card_instance_id") == target])
            if action:
                self.phase = "confirm"
            return action, reason, False
        if self.phase == "settle":
            return None, "WORKFLOW_NOT_VERIFIED", False
        selected = [c.get("card_instance_id") for c in selection.get("selected_cards", [])]
        if selected != [target] or selection.get("confirm_up") is not True:
            return None, "WORKFLOW_NOT_VERIFIED", False
        action, reason = _unique([a for a in actions if a["type"] == "select_cards"
                                 and a.get("payload", {}).get("confirm") is True
                                 and a.get("payload", {}).get("card_instance_ids") == [target]])
        if action:
            self.phase = "settle"
        return action, reason, False

    def _navigate(self, obs: dict, actions: list[dict], kind: str, screen: dict) -> tuple:
        target = self.payload["map_node_id"]
        if self.phase in {"arrive", "opening"}:
            if self.arrived_room is None:
                current = (obs.get("map") or {}).get("current_node") or (screen.get("map_choice") or {}).get("current_node") or {}
                boss = target.startswith("boss_")
                matches = (screen.get("room_type") == "MonsterRoomBoss" and screen.get("room_phase") == "COMBAT") if boss else current.get("map_node_id") == target
                if obs.get("room_id") == self.room or not matches:
                    return None, "WORKFLOW_NOT_VERIFIED", False
                self.arrived_room = obs.get("room_id")
            if obs.get("room_id") != self.arrived_room:
                return None, "ROOM_OR_RUN_CHANGED", False
            opening = self.payload.get("open_on_arrival")
            if opening is None:
                return None, "TARGET_ROOM_ENTERED", True
            if self.phase == "arrive":
                self.phase = "start"
            return self._open(obs, actions, opening)
        if obs.get("room_id") != self.room:
            return None, "ROOM_OR_RUN_CHANGED", False
        if kind == "map":
            candidates = [a for a in actions if a["type"] == "choose_map_node" and a.get("payload", {}).get("map_node_id") == target]
            action, reason = _unique(candidates)
            if not action:
                return None, "NEEDS_DECISION_TARGET_UNAVAILABLE" if reason != "ACTION_AMBIGUOUS" else reason, False
            # The supplied exact boss ID is the only authorization to enter it.
            if (action.get("selector") or {}).get("boss") is True and not target.startswith("boss_"):
                return None, "NEEDS_DECISION_BOSS_AUTHORIZATION", False
            self.phase = "arrive"
            return action, None, False
        # Never choose or skip pending rewards, event costs, selections or bosses.
        if kind in {"card_reward", "boss_reward", "grid_select", "hand_select", "neow", "combat"}:
            return None, "NEEDS_DECISION", False
        if kind == "combat_reward" and (screen.get("combat_reward") or {}).get("rewards"):
            return None, "NEEDS_DECISION_REWARDS", False
        candidates = []
        if kind == "shop" and (screen.get("shop") or {}).get("phase") == "inventory":
            candidates = [a for a in actions if a["type"] == "return_or_skip" and a.get("payload", {}).get("semantic") in {"return", "leave"}]
            if len(candidates) == 1:
                self.phase = "shop_closed"
        elif kind == "shop" and (screen.get("shop") or {}).get("phase") == "entrance" and self.phase == "shop_closed":
            candidates = [a for a in actions if a["type"] == "proceed"]
        elif kind == "combat_reward" and screen.get("room_phase") == "COMPLETE" and (screen.get("combat_reward") or {}).get("rewards") == []:
            candidates = [a for a in actions if a["type"] == "proceed"]
        elif kind == "rest" and screen.get("room_phase") == "COMPLETE" and (screen.get("rest") or {}).get("has_rested") is True:
            candidates = [a for a in actions if a["type"] == "proceed"]
        elif kind == "treasure" and screen.get("room_phase") == "COMPLETE" and (screen.get("treasure") or {}).get("chest_open") is True:
            # Only explicit empty reward inventory proves nothing is abandoned.
            # Older exports that omit it must yield for an explicit Proceed.
            if (screen.get("combat_reward") or {}).get("rewards") == []:
                candidates = [a for a in actions if a["type"] == "proceed"]
        elif kind == "event" and screen.get("room_phase") in {"EVENT", "COMPLETE"}:
            enabled = [o for o in (screen.get("event") or {}).get("options", []) if o.get("disabled") is False]
            # Both whole label and whole text must be pure closeout. A label
            # called Leave with costs/effects in its text is still a decision.
            leaving = {"leave", "[leave]", "离开", "[离开]"}
            continuing = {"continue", "[continue]"} if screen.get("room_phase") == "COMPLETE" else set()
            pure = leaving | continuing
            if len(enabled) == 1 and str(enabled[0].get("label", "")).lower() in pure and str(enabled[0].get("text", "")).lower() in pure:
                candidates = [a for a in actions if a["type"] == "choose_option" and a.get("payload", {}).get("choice_id") == enabled[0].get("choice_id")]
        if not candidates:
            return None, "NEEDS_DECISION", False
        return (*_unique(candidates), False)
