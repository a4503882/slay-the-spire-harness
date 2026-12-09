"""Structural validation for explicit plans; legality remains observation-bound."""
from __future__ import annotations

import math

STRING = {"type": "string", "minLength": 1}
INTEGER = {"type": "integer", "minimum": 0}
BOOLEAN = {"type": "boolean"}
STRINGS = {"type": "array", "items": STRING, "uniqueItems": True}
PAYLOAD_SCHEMAS = {
    "play_card": {"card_instance_id": STRING, "target_id": STRING},
    "end_turn": {},
    "use_potion": {"potion_slot_id": STRING, "target_id": STRING},
    "discard_potion": {"potion_slot_id": STRING},
    "choose_map_node": {"map_node_id": STRING},
    "rest_site_action": {"rest_action_id": STRING},
    "choose_option": {"choice_id": STRING},
    "buy_item": {"shop_item_id": STRING},
    "select_cards": {"selection_template_id": STRING, "card_instance_ids": STRINGS, "confirm": BOOLEAN},
    "remove_card": {"card_instance_id": STRING},
    "proceed": {},
    "return_or_skip": {"semantic": STRING},
    "shop_remove": {"card_instance_id": STRING, "max_price": INTEGER},
    "navigate": {"map_node_id": STRING, "open_on_arrival": {"type": "string", "enum": ["shop", "chest"]}},
    "open_shop": {},
    "open_chest": {},
}
WORKFLOWS = {"shop_remove", "navigate", "open_shop", "open_chest"}
REQUIRED_PAYLOAD = {"shop_remove": {"card_instance_id", "max_price"}, "navigate": {"map_node_id"}}
GUARDS = {"decision_kind", "turn", "min_hp", "min_gold", "min_energy", "max_price"}


def fail(field: str, message: str) -> None:
    raise ValueError(f"PLAN_SCHEMA: {field}: {message}")


def validate_payload(kind: str, payload: dict, field: str) -> None:
    schema = PAYLOAD_SCHEMAS.get(kind)
    if schema is None:
        fail(field.rsplit(".", 1)[0] + ".type", "unsupported action type")
    for key in sorted(set(payload) - set(schema)):
        fail(field + "." + key, "unknown field")
    for key in sorted(REQUIRED_PAYLOAD.get(kind, set()) - set(payload)):
        fail(field + "." + key, "required field")
    for key, value in payload.items():
        rule = schema[key]
        expected = rule["type"]
        valid = (isinstance(value, str) and bool(value) if expected == "string" else
                 type(value) is int and value >= 0 if expected == "integer" else
                 type(value) is bool if expected == "boolean" else
                 isinstance(value, list) and all(isinstance(v, str) and v for v in value)
                 and len(set(value)) == len(value))
        if not valid or ("enum" in rule and value not in rule["enum"]):
            fail(field + "." + key, "invalid " + expected + " value")


def validate_plan(plan: object) -> None:
    if not isinstance(plan, dict):
        fail("plan", "expected object")
    unknown = set(plan) - {"expected_observation_hash", "steps", "max_seconds"}
    if unknown:
        fail(sorted(unknown)[0], "unknown field")
    if not isinstance(plan.get("expected_observation_hash"), str) or not plan["expected_observation_hash"].startswith("sha256:"):
        fail("expected_observation_hash", "required sha256 document hash")
    seconds = plan.get("max_seconds", 45)
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= 45:
        fail("max_seconds", "must be in (0, 45]")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 32:
        fail("steps", "must contain 1-32 explicit steps")
    for index, step in enumerate(steps):
        path = f"steps[{index}]"
        if not isinstance(step, dict):
            fail(path, "expected object")
        unknown = set(step) - {"type", "payload", "label", "guards", "yield_after"}
        if unknown:
            fail(path + "." + sorted(unknown)[0], "unknown field")
        if not isinstance(step.get("type"), str) or step["type"] not in PAYLOAD_SCHEMAS:
            fail(path + ".type", "unsupported action type")
        if not isinstance(step.get("payload", {}), dict):
            fail(path + ".payload", "expected object")
        validate_payload(step["type"], step.get("payload", {}), path + ".payload")
        if "label" in step and (not isinstance(step["label"], str) or not step["label"]):
            fail(path + ".label", "required nonempty exact label")
        if step["type"] in WORKFLOWS and "label" in step:
            fail(path + ".label", "workflow uses explicit payload")
        if "yield_after" in step and type(step["yield_after"]) is not bool:
            fail(path + ".yield_after", "expected boolean")
        guards = step.get("guards", {})
        if not isinstance(guards, dict):
            fail(path + ".guards", "expected object")
        if set(guards) - GUARDS:
            fail(path + ".guards." + sorted(set(guards) - GUARDS)[0], "unknown guard")
        for key, value in guards.items():
            if not (isinstance(value, str) and value if key == "decision_kind" else type(value) is int and value >= 0):
                fail(path + ".guards." + key, "invalid guard value")


def plan_input_schema() -> dict:
    variants = []
    for kind, fields in PAYLOAD_SCHEMAS.items():
        payload = {"type": "object", "additionalProperties": False, "properties": fields}
        if kind in REQUIRED_PAYLOAD:
            payload["required"] = sorted(REQUIRED_PAYLOAD[kind])
        variants.append({"type": "object", "additionalProperties": False, "required": ["type"] + (["payload"] if kind in REQUIRED_PAYLOAD else []),
                         "properties": {"type": {"const": kind}, "payload": payload,
                                        **({} if kind in WORKFLOWS else {"label": STRING}),
                                        "yield_after": BOOLEAN,
                                        "guards": {"type": "object", "additionalProperties": False,
                                                   "properties": {k: STRING if k == "decision_kind" else INTEGER for k in sorted(GUARDS)}}}})
    return {"type": "object", "additionalProperties": False,
            "required": ["expected_observation_hash", "steps"],
            "properties": {"expected_observation_hash": {"type": "string", "pattern": "^sha256:"},
                           "max_seconds": {"type": "number", "exclusiveMinimum": 0, "maximum": 45},
                           "steps": {"type": "array", "minItems": 1, "maxItems": 32, "items": {"oneOf": variants}}}}
