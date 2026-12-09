"""Conservative pre-action guard using only the current player-visible state.

This is not a combat simulator or a policy. It never chooses another action,
reads draw order, assumes a kill/heal, or spends a revival to justify a risk.
"""

from __future__ import annotations

from copy import deepcopy
import re


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _powers(actor):
    return {p.get("power_id"): p for p in actor.get("powers", []) if isinstance(p, dict)}


def _amount(powers, key):
    return _number(powers.get(key, {}).get("amount")) or 0


def _alive(combat):
    return [m for m in combat.get("monsters", [])
            if not m.get("is_gone") and not m.get("half_dead") and m.get("current_hp", 1) > 0]


class _Projection:
    def __init__(self, observation):
        self.run = observation.get("run") or {}
        self.combat = observation.get("combat") or {}
        self.player = self.combat.get("player") or {}
        self.hp = _number(self.player.get("current_hp", self.run.get("current_hp")))
        self.block = _number(self.player.get("block"))
        self.initial_hp, self.initial_block = self.hp, self.block
        self.powers = _powers(self.player)
        self.buffer = _amount(self.powers, "Buffer")
        self.intangible = _amount(self.powers, "IntangiblePlayer")
        self.relics = {r.get("relic_id") for r in self.run.get("relics", [])}
        self.sources = []
        self.unknown = []
        if self.hp is None or self.block is None:
            self.unknown.append("missing_player_hp_or_block")

    def damage(self, source, amount, kind="HP_LOSS", hits=1, *, intangible=None):
        if _number(amount) is None or _number(hits) is None or hits > 256:
            self.unknown.append("missing_or_unsupported_damage:" + source)
            return
        if self.hp is None or self.block is None:
            return
        before_hp, before_block = self.hp, self.block
        for _ in range(hits):
            damage = amount
            active = self.intangible if intangible is None else intangible
            if active and damage > 0:
                damage = 1
            if kind != "HP_LOSS":
                absorbed = min(self.block, damage)
                self.block -= absorbed
                damage -= absorbed
            if damage > 0 and self.buffer > 0:
                self.buffer -= 1
                damage = 0
            if kind == "NORMAL" and "Torii" in self.relics and 0 < damage <= 5:
                damage = 1
            if "TungstenRod" in self.relics:
                damage = max(0, damage - 1)
            self.hp -= damage
            if self.hp <= 0:
                break
        self.sources.append({"source": source, "damage_per_hit": amount, "hits": hits,
                             "damage_type": kind, "hp_loss": before_hp - self.hp,
                             "block_used": before_block - self.block})

    def add_block(self, amount):
        if self.block is not None and _number(amount) is not None:
            self.block += amount

    def report(self):
        return {
            "current_hp": self.initial_hp, "current_block": self.initial_block,
            "projected_hp": self.hp, "projected_block": self.block,
            "damage_sources": self.sources, "uncertainties": sorted(set(self.unknown)),
            "lethal_risk": self.hp is not None and self.hp <= 0,
            "revival_not_assumed": True,
            "projection": "conservative_public_state",
        }


def _end_turn(projection):
    p = projection
    combat, powers = p.combat, p.powers
    hand = combat.get("hand")
    if not isinstance(hand, list) or not isinstance(combat.get("monsters"), list):
        p.unknown.append("missing_hand_or_monsters")
        return
    # Relic callbacks precede the pre-card powers and end-turn card triggers.
    if p.block == 0 and "Orichalcum" in p.relics:
        p.add_block(6)
    if "CloakClasp" in p.relics:
        p.add_block(len(hand))
    # These powers grant block in atEndOfTurnPreEndTurnCards.
    p.add_block(_amount(powers, "Metallicize") + _amount(powers, "Plated Armor"))
    if (p.player.get("stance") or {}).get("stance_id") == "Calm":
        p.add_block(_amount(powers, "LikeWaterPower"))
    for orb in p.player.get("orbs", []):
        if orb.get("orb_id") == "Frost":
            p.add_block(orb.get("passive_amount"))
    orbs = p.player.get("orbs", [])
    if "Cables" in p.relics and orbs and orbs[0].get("orb_id") == "Frost":
        p.add_block(orbs[0].get("passive_amount"))
    for card in hand:
        card_id = card.get("card_id")
        if card_id == "Burn":
            p.damage("Burn", card.get("magic_number"), "THORNS")
        elif card_id == "Decay":
            p.damage("Decay", 2, "THORNS")
        elif card_id == "Regret":
            p.damage("Regret", len(hand))
    if "Combust" in powers:
        p.damage("Combust", powers["Combust"].get("misc"))
    if "Constricted" in powers:
        p.damage("Constricted", powers["Constricted"].get("amount"), "THORNS")
    # Ignore possible enemy kills/healing: this is a risk bound, not a replay.
    enemies = _alive(combat)
    for index, monster in enumerate(enemies):
        intent = monster.get("intent")
        if (intent and ("BUFF" in intent or "DEBUFF" in intent)
                and any("ATTACK" in str(m.get("intent")) for m in enemies[index + 1:])):
            p.unknown.append("enemy_effect_can_change_later_attacks:" + str(monster.get("target_id")))
        if "Runic Dome" in p.relics or not intent or intent in {"NONE", "UNKNOWN", "DEBUG"}:
            p.unknown.append("unknown_enemy_intent:" + str(monster.get("target_id")))
        elif "ATTACK" in intent:
            if not _number(monster.get("move_hits")):
                p.unknown.append("invalid_attack_hit_count:" + str(monster.get("target_id")))
                continue
            # Native intentDmg already includes Wrath, Vulnerable, etc.
            p.damage(str(monster.get("target_id")), monster.get("move_adjusted_damage"),
                     "NORMAL", monster.get("move_hits"))
    if "EndTurnDeath" in powers:
        p.damage("EndTurnDeath", 99999, intangible=max(0, p.intangible - 1))
    if "Brutality" in powers:
        p.damage("Brutality", powers["Brutality"].get("amount"), intangible=max(0, p.intangible - 1))
    if "Mayhem" in powers:
        p.unknown.append("next_turn_autoplay_hidden_card:Mayhem")


def end_turn_forecast(observation):
    p = _Projection(observation)
    _end_turn(p)
    return p.report()


# Explicitly modeled strike counts. Unknown attacks against retaliation stop
# for assessment instead of silently assuming a single hit.
_SINGLE_ATTACKS = {
    "Strike_R", "Strike_G", "Strike_B", "Strike_P", "Bash", "Eruption", "EmptyFist",
    "CutThroughFate", "FlurryOfBlows", "FollowUp", "CrushJoints", "TalkToTheHand",
    "LessonLearned", "SandsOfTime", "Wallop", "WheelKick", "FearNoEvil", "SashWhip",
    "Hemokinesis", "Uppercut", "Carnage", "Bludgeon", "Pommel Strike", "Wild Strike",
    "Perfected Strike", "Heavy Blade", "Iron Wave", "Headbutt", "Clothesline", "Body Slam",
    "Feed", "Reaper", "Cleave", "Thunderclap", "Immolate", "Conclude", "Dash",
    "Neutralize", "Poisoned Stab", "Quick Slash", "Dagger Throw", "Backstab",
    "Cold Snap", "Ball Lightning", "Sweeping Beam", "Streamline", "Go for the Eyes",
    "Compile Driver", "Melter", "Sunder", "Core Surge", "Hyperbeam", "Meteor Strike",
}
_FIXED_HITS = {"Twin Strike": 2, "FlyingSleeves": 2, "Dagger Spray": 2,
               "Glass Knife": 2, "Riddle With Holes": 5, "Rip and Tear": 2, "Eviscerate": 3}
_AOE = {"Cleave", "Thunderclap", "Immolate", "Conclude", "Dagger Spray", "Whirlwind",
        "Reaper", "Sweeping Beam", "Hyperbeam"}
_RANDOM_ATTACKS = {"Sword Boomerang", "Ragnarok", "Rip and Tear"}
_AUTOPLAY = {"Havoc", "Omniscience"}


def _attack_hits(card, p):
    cid = card.get("card_id")
    if cid in _FIXED_HITS:
        return _FIXED_HITS[cid]
    if cid in {"Pummel", "Tantrum", "Sword Boomerang", "Ragnarok"}:
        return _number(card.get("magic_number"))
    if cid in {"Whirlwind", "Skewer"}:
        energy = _number(p.player.get("energy"))
        return None if energy is None else energy + (2 if "Chemical X" in p.relics else 0)
    if cid == "Barrage":
        return len(p.player.get("orbs", []))
    if cid == "Bane":
        return 2 if any(_amount(_powers(m), "Poison") for m in _alive(p.combat)) else 1
    if cid == "BowlingBash":
        return len(_alive(p.combat))
    if cid == "Fiend Fire":
        return max(0, len(p.combat.get("hand", [])) - 1)
    return 1 if cid in _SINGLE_ATTACKS else None


def _play_card(p, action):
    hand = p.combat.get("hand", [])
    instance = action.get("payload", {}).get("card_instance_id")
    cards = [c for c in hand if c.get("card_instance_id") == instance]
    if len(cards) != 1:
        p.unknown.append("played_card_not_in_public_hand")
        return
    card = cards[0]
    cid, kind = card.get("card_id"), card.get("type")
    if not cid or not kind:
        p.unknown.append("missing_card_identity_or_type")
        return
    # Duplicate effects cannot be safely treated as a single self-damage hit.
    repeats = 1
    if _amount(p.powers, "DuplicationPower"):
        repeats += 1
    if _amount(p.powers, "Echo Form"):
        repeats += 1
    if kind == "ATTACK" and _amount(p.powers, "Double Tap"):
        repeats += 1
    if kind == "SKILL" and _amount(p.powers, "Burst"):
        repeats += 1
    if kind == "ATTACK" and "Necronomicon" in p.relics and (card.get("cost_for_turn", 0) or 0) >= 2:
        repeats += 1
    if repeats > 2:
        p.unknown.append("interacting_card_replay_effects")
    if cid in _AUTOPLAY:
        p.unknown.append("autoplay_requires_unavailable_future_state:" + cid)
    self_damage = {"Offering": 6, "Bloodletting": 3, "Hemokinesis": card.get("magic_number"), "J.A.X.": 3}
    for _ in range(repeats):
        for curse in hand:
            if curse.get("card_id") == "Pain" and curse is not card:
                p.damage("Pain", 1)
        if kind == "CURSE" and "Blue Candle" in p.relics:
            p.damage("Blue Candle", 1)
        if cid in self_damage:
            p.damage(cid, self_damage[cid])
        # Only unconditional immediate block is credited. Conditional/exhaust
        # block is deliberately left out rather than guessed from card text.
        if (kind == "SKILL" and not _amount(p.powers, "NoBlockPower")
                and cid not in {"Second Wind", "Auto Shields", "Entrench", "Stack"}):
            if cid == "Reinforced Body":
                energy = _number(p.player.get("energy"))
                block = _number(card.get("block"))
                if energy is None or block is None:
                    p.unknown.append("missing_x_cost_block_inputs")
                else:
                    p.add_block(block * (energy + (2 if "Chemical X" in p.relics else 0)))
            else:
                p.add_block(card.get("block"))
        if kind == "ATTACK":
            target = action.get("payload", {}).get("target_id")
            monsters = _alive(p.combat)
            if target:
                monsters = [m for m in monsters if m.get("target_id") == target]
            elif cid not in _AOE and cid not in _RANDOM_ATTACKS:
                if any("Thorns" in _powers(m) or "Flame Barrier" in _powers(m) for m in monsters):
                    p.unknown.append("unknown_attack_targets:" + cid)
            hits = _attack_hits(card, p)
            for monster in monsters:
                powers = _powers(monster)
                for power in ("Thorns", "Flame Barrier"):
                    if power in powers:
                        p.damage(power + ":" + str(monster.get("target_id")),
                                 powers[power].get("amount"), "THORNS", hits)
        # Beat of Death is onAfterUseCard; a normal block card protects against it.
        for monster in _alive(p.combat):
            powers = _powers(monster)
            if "BeatOfDeath" in powers:
                p.damage("BeatOfDeath", powers["BeatOfDeath"].get("amount"), "THORNS")
            if kind == "ATTACK" and "Sharp Hide" in powers:
                p.damage("Sharp Hide", powers["Sharp Hide"].get("amount"), "THORNS")
            if "Time Warp" in powers and _amount(powers, "Time Warp") + repeats >= 12:
                p.unknown.append("card_can_force_end_turn:Time Warp")
    if cid in {"Conclude", "Meditate", "Vault"}:
        # Project the forced turn boundary without assuming any enemies die.
        p.combat = deepcopy(p.combat)
        p.combat["hand"] = [c for c in p.combat["hand"] if c.get("card_instance_id") != instance]
        if cid == "Vault":
            p.combat["monsters"] = []  # The enemy turn is skipped.
        if cid == "Meditate":
            p.player = deepcopy(p.player)
            old_stance = (p.player.get("stance") or {}).get("stance_id")
            if old_stance in {"Neutral", "Wrath", "Divinity"}:
                if not _amount(p.powers, "NoBlockPower"):
                    p.add_block(_amount(p.powers, "Controlled"))
            elif old_stance != "Calm":
                p.unknown.append("missing_or_unsupported_stance:Meditate")
            p.player["stance"] = {"stance_id": "Calm"}
            # Returning ordinary cards cannot add end-turn damage. Credit only
            # the stance's unconditional block, leaving beneficial hand-size
            # effects unmodeled. Missing piles, statuses/curses, or a Regret
            # already in hand still require assessment of the selection.
            discard = p.combat.get("discard_pile")
            normal_discard = isinstance(discard, list) and all(
                isinstance(c, dict) and c.get("card_id") and c.get("card_instance_id")
                and c.get("type") in {"ATTACK", "SKILL", "POWER"} for c in discard
            )
            regret_in_hand = any(c.get("card_id") == "Regret" for c in p.combat["hand"])
            if not normal_discard or (discard and regret_in_hand):
                p.unknown.append("forced_end_turn_requires_card_selection:Meditate")
        _end_turn(p)


def assess_action_risk(observation, action):
    """Return a blocking explanation, or None when no covered risk is found."""
    kind = action.get("type")
    if kind not in {"end_turn", "play_card", "use_potion", "choose_option"}:
        return None
    if kind == "use_potion":
        slot = action.get("payload", {}).get("potion_slot_id")
        potions = (observation.get("run") or {}).get("potions", [])
        potion = next((x for x in potions if x.get("potion_slot_id") == slot), {})
        if potion.get("potion_id") != "DistilledChaos":
            return None
    if kind == "choose_option":
        if observation.get("decision_kind") not in {"event", "neow"}:
            return None
        options = (observation.get("screen", {}).get("event") or {}).get("options", [])
        choice = action.get("payload", {}).get("choice_id")
        selected = [o for o in options if o.get("choice_id") == choice]
        if len(selected) != 1:
            return None
        text = re.sub(r"#[a-z]", "", selected[0].get("text") or "", flags=re.I)
        losses = re.findall(r"(?:lose|失去|损失|受到)\s*(\d+)\s*(?:点\s*)?(?:HP|生命(?:值)?|伤害)", text, re.I)
        if not losses:
            if re.search(r"(?:lose|失去|损失|受到).*(?:HP|生命|伤害)", text, re.I):
                return {"stop_reason": "LETHAL_RISK_UNASSESSED",
                        "uncertainties": ["event_hp_cost_not_numeric"], "visible_option": text}
            return None
        p = _Projection(observation)
        p.block = p.initial_block = 0
        p.unknown = [] if p.hp is not None else ["missing_player_hp"]
        p.relics = set()  # Event scripts need not use combat damage hooks.
        for amount in losses:
            p.damage("event_hp_cost", int(amount))
    else:
        if not isinstance(observation.get("combat"), dict):
            return {"stop_reason": "LETHAL_RISK_UNASSESSED", "uncertainties": ["missing_combat_state"]}
        p = _Projection(observation)
        if kind == "end_turn":
            _end_turn(p)
        elif kind == "play_card":
            _play_card(p, action)
        else:
            p.unknown.append("autoplay_requires_unavailable_future_state:DistilledChaos")
    result = p.report()
    if not result["lethal_risk"] and not result["uncertainties"]:
        return None
    result["stop_reason"] = "LETHAL_RISK" if result["lethal_risk"] else "LETHAL_RISK_UNASSESSED"
    return result
