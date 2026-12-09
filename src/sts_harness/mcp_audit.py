"""Versioned, public-only MCP evidence. Native raw evidence stays in H1."""
from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path

from .canonical import append_jsonl, atomic_write_json, sha256_document

SOURCE_FILES = (
    "action_verify.py", "canonical.py", "client.py", "h1b_verify.py",
    "legal_actions.py", "live_runtime.py", "mcp_audit.py", "mcp_server.py",
    "mcp_verify.py", "observation.py", "replay_checkpoint.py", "replay_verify.py",
    "runtime.py", "transition.py", "gameplay_scope.py", "live_connection.py",
    "operator_plan.py", "operator_workflows.py", "plan_schema.py", "operator_view.py", "lethal_risk.py",
)


def source_hashes() -> dict[str, str]:
    root = Path(__file__).parent
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest().upper()
            for name in SOURCE_FILES}


def transition_reference(transition: dict | None) -> dict | None:
    if not transition:
        return None
    observation = transition.get("observation") or {}
    return {
        "episode_id": transition.get("episode_id", observation.get("episode_id")),
        "native_session_id": observation.get("native_session_id"),
        "environment_fingerprint_id": transition.get("environment_fingerprint_id"),
        "transition_index": transition.get("transition_index"),
        "state_seq": transition.get("state_seq", observation.get("state_seq")),
        "hashes": deepcopy(transition.get("hashes", {})),
    }


class McpAudit:
    """Writers are serialized by the adapter's control lock."""

    def __init__(self, directory: Path, metadata: dict):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.metadata = {
            **metadata, "schema_version": "sts-mcp-session.v2", "sources": source_hashes(),
            "attachments": [], "closed": False, "event_count": 0,
            "final_event_hash": None, "request_count": 0, "requests_hash": sha256_document([]),
        }
        self.request_hashes: list[str] = []
        self.flush()

    def flush(self):
        content = {k: v for k, v in self.metadata.items() if k != "session_hash"}
        self.metadata["session_hash"] = sha256_document(content)
        atomic_write_json(self.directory / "session.json", self.metadata)

    def append(self, event: dict):
        row = {**deepcopy(event), "schema_version": "sts-mcp-event.v2",
               "mcp_session_id": self.metadata["mcp_session_id"],
               "event_index": self.metadata["event_count"],
               "previous_event_hash": self.metadata["final_event_hash"]}
        row["event_hash"] = sha256_document(row)
        append_jsonl(self.directory / "mcp-events.jsonl", row)
        self.metadata["event_count"] += 1
        self.metadata["final_event_hash"] = row["event_hash"]
        self.flush()

    def request(self, request: dict) -> dict:
        row = {**deepcopy(request), "schema_version": "sts-mcp-h1-request.v1",
               "request_index": len(self.request_hashes)}
        row["request_hash"] = sha256_document(row)
        # Durable intent precedes env.step, so a lost reply cannot disappear.
        append_jsonl(self.directory / "h1-requests.jsonl", row)
        self.request_hashes.append(row["request_hash"])
        self.metadata.update(request_count=len(self.request_hashes), requests_hash=sha256_document(self.request_hashes))
        self.flush()
        return row
