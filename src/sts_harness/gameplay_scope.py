"""Native gameplay envelope; historical benchmark suites remain separately pinned."""
from __future__ import annotations

CHARACTER_IDS = ("IRONCLAD", "THE_SILENT", "DEFECT", "WATCHER")
MIN_ASCENSION = 0
MAX_ASCENSION = 20
MULTICHARACTER_BRIDGE = "1.2.1-sts-harness.4"


def supported_run(run: object) -> bool:
    return (isinstance(run, dict) and run.get("character_id") in CHARACTER_IDS
            and type(run.get("ascension")) is int
            and MIN_ASCENSION <= run["ascension"] <= MAX_ASCENSION)


def supported_bridge(run: dict, bridge: dict) -> bool:
    # Preserve accepted Ironclad/A0 on older bridges. Expanded gameplay needs
    # the new native state fields and per-card play evidence.
    return (run.get("character_id") == "IRONCLAD" and run.get("ascension") == 0) or (
        bridge.get("version") == MULTICHARACTER_BRIDGE
        and bridge.get("protocol_version") == "communicationmod-harness.v2")


def supported_observation(observation: dict) -> bool:
    run = observation.get("run")
    return supported_run(run) and supported_bridge(run, observation.get("bridge") or {})


def gameplay_capabilities() -> dict:
    return {"character_ids": list(CHARACTER_IDS), "minimum_ascension": MIN_ASCENSION,
            "maximum_ascension": MAX_ASCENSION, "expanded_scope_bridge": MULTICHARACTER_BRIDGE}
