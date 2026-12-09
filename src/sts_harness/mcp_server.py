"""MCP operator adapter over stdio. Contract: docs/MCP_ADAPTER.md.

The adapter is a thin shell over the accepted H1 live sidecar. It adds no
action authority of its own: every mutation reaches the game only through the
existing H1 ``env.step`` validation and verification path.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TextIO

from .canonical import sha256_document, strict_json_loads
from .client import H1Client, H1ClientFailure
from .legal_actions import submission_from_public_action
from .live_connection import game_alive, load_live_link, supported_transition
from .mcp_audit import McpAudit, transition_reference
from .operator_plan import PlanExecutor
from .plan_schema import plan_input_schema
from .operator_view import play_view, project_state

MCP_PROTOCOL_VERSION = "2025-06-18"
ADAPTER_VERSION = "0.3.0"
ADAPTER_NAME = "sts-harness-operator"
MAX_TOOL_RESULT_BYTES = 1 * 1024 * 1024
MAX_STDIO_LINE_BYTES = 4 * 1024 * 1024

CONTROL_OBSERVING = "observing"
CONTROL_CONTROLLING = "controlling"
CONTROL_PAUSED = "paused"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class McpFailure(Exception):
    """Adapter-owned failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str, *, identity: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.identity = identity or {}


class LiveAdapter:
    """Live-attach control plane exposed as MCP tools.

    Dependency seams (`link_loader`, `client_factory`, `alive_checker`) exist so
    tests can drive the adapter without a running game.
    """

    def __init__(
        self,
        project: Path,
        *,
        link_path: Path | None = None,
        audit_root: Path | None = None,
        link_loader: Callable[[], dict] | None = None,
        client_factory: Callable[[Path, float], Any] | None = None,
        alive_checker: Callable[[dict], bool] | None = None,
    ) -> None:
        self.project = project.resolve()
        self.link_path = (link_path or self.project / "artifacts" / "steam-live" / "current.json").resolve()
        self.session_id = f"mcp_{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.audit_dir = (audit_root or self.project / "artifacts" / "mcp-sessions" / self.session_id).resolve()
        self._load_link = link_loader or (lambda: load_live_link(self.link_path, self.project))
        self._client_factory = client_factory or (
            lambda descriptor, timeout: H1Client.from_descriptor(descriptor, timeout_seconds=timeout)
        )
        self._alive = alive_checker or game_alive

        self._link: dict[str, Any] | None = None
        self._client: Any = None
        self._capabilities: dict[str, Any] | None = None
        self._attach_error: str | None = None

        self._control_state = CONTROL_OBSERVING
        self._bound_run_id: str | None = None
        self._generation = 0
        self._last_identity: dict[str, Any] = {}
        self._last_transition: dict | None = None
        self._published_state: dict | None = None
        self._uncertain_native_session: str | None = None
        self._h1_correlation: dict | None = None
        self._call_request_id: Any = None
        self._call_arguments: dict = {}
        self._monitor_client: Any = None
        self._monitor_stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._closed = False
        self.lock = threading.RLock()
        self.audit = McpAudit(self.audit_dir, {
            "mcp_session_id": self.session_id,
            "adapter": {"name": ADAPTER_NAME, "version": ADAPTER_VERSION},
            "mcp_protocol_version": MCP_PROTOCOL_VERSION,
            "policy_label": "human_supervised",
            "started_at": utc_now(),
            "client_tool_confirmation": None,
        })

    def start_monitor(self, interval: float = 0.25) -> None:
        with self.lock:
            if self._monitor_thread is not None or self._closed:
                return
            def monitor():
                while not self._monitor_stop.wait(interval):
                    self.monitor_once()
            self._monitor_thread = threading.Thread(target=monitor, name="sts-mcp-observer", daemon=True)
            self._monitor_thread.start()

    def monitor_once(self) -> None:
        # Never attach, launch, query a model, or send a native command here.
        # Tool calls and passive identity updates share the authority lock.
        with self.lock:
            if self._closed or self._link is None or self._monitor_client is None:
                return
            before = self._control_document()
            before_identity = self._identity_document()
            error = None
            try:
                if not self._alive(self._link):
                    raise McpFailure("GAME_NOT_RUNNING", "the attached game exited")
                transition = self._monitor_client.invoke("env.observe")
                if not isinstance(transition, dict) or not isinstance(transition.get("observation"), dict):
                    raise McpFailure("SIDECAR_ERROR", "invalid passive observation")
                self._last_transition = transition
                self._track_identity(transition["observation"])
            except Exception as exc:
                error = exc.code if isinstance(exc, McpFailure) else "LIVE_MONITOR_UNAVAILABLE"
                self._drop_attachment(error)
            if before != self._control_document() or error:
                self._audit(tool=None, request_id=None, arguments={}, control_before=before,
                            h1_method=None, elapsed_ms=0, error_code=error,
                            event_type="authority_monitor", identity_before=before_identity)

    def close(self) -> None:
        self._monitor_stop.set()
        if self._monitor_thread is not None:
            self._monitor_thread.join(timeout=3)
        with self.lock:
            if self._closed:
                return
            before = self._control_document()
            if self._bound_run_id is not None:
                self._revoke_authority("client disconnected")
            self._audit(tool=None, request_id=None, arguments={}, control_before=before,
                        h1_method=None, elapsed_ms=0, error_code=None, event_type="session_closed")
            self._closed = True
            self.audit.metadata.update(closed=True, closed_at=utc_now())
            self.audit.flush()

    # ------------------------------------------------------------------ attach

    @property
    def capture_frame_available(self) -> bool:
        methods = (self._capabilities or {}).get("methods", [])
        return "capture_frame" in methods

    def _drop_attachment(self, reason: str) -> None:
        self._link = None
        self._client = None
        self._monitor_client = None
        self._capabilities = None
        self._attach_error = reason
        if self._control_state != CONTROL_OBSERVING:
            self._revoke_authority("attachment lost")

    def _ensure_attached(self) -> None:
        if self._link is not None and self._client is not None:
            if self._alive(self._link):
                return
            self._drop_attachment("recorded game is no longer running")
            raise McpFailure("GAME_NOT_RUNNING", "the attached game process exited", identity=self._identity_document())
        try:
            link = self._load_link()
        except FileNotFoundError as exc:
            raise McpFailure(
                "LIVE_ATTACH_UNAVAILABLE",
                "no valid live discovery pointer",
            ) from exc
        except ValueError as exc:
            if "no longer running" in str(exc):
                raise McpFailure("GAME_NOT_RUNNING", "the recorded game is no longer running") from exc
            raise McpFailure("LIVE_ATTACH_UNAVAILABLE", "live attachment validation failed") from exc
        except OSError as exc:
            raise McpFailure("LIVE_ATTACH_UNAVAILABLE", "live discovery is unavailable") from exc
        try:
            client = self._client_factory(Path(link["descriptor"]), 30.0)
            capabilities = client.invoke("capabilities")
            status = client.invoke("bridge.status")
        except H1ClientFailure as exc:
            raise McpFailure("LIVE_ATTACH_UNAVAILABLE", "live sidecar handshake failed") from exc
        if capabilities.get("mode") != "live" or capabilities.get("raw_command_submission") is not False:
            raise McpFailure(
                "LIVE_ATTACH_UNAVAILABLE",
                "the attached sidecar is not a live-mode sidecar",
            )
        self._link = link
        self._client = client
        self._capabilities = capabilities
        self._monitor_client = self._client_factory(Path(link["descriptor"]), 2.0)
        self._attach_error = None
        if not self._alive(self._link):
            self._drop_attachment("recorded game is no longer running")
            raise McpFailure("GAME_NOT_RUNNING", "the attached game process exited",
                             identity=self._identity_document())
        attachment = {
            "live_link_sha256": sha256_document(link),
            "native_session_id": status.get("native_session_id"),
            "environment_fingerprint_id": status.get("environment_fingerprint_id"),
            "sidecar": {key: capabilities.get(key) for key in ("schema_version", "protocol", "mode")},
            "bridge": {key: value for key, value in (status.get("bridge") or {}).items()
                       if key in {"version", "protocol", "bridge_version", "protocol_version"}},
        }
        if attachment not in self.audit.metadata["attachments"]:
            self.audit.metadata["attachments"].append(attachment)
            self.audit.flush()

    # ------------------------------------------------------------------ helpers

    def _identity_document(self) -> dict[str, Any]:
        return dict(self._last_identity)

    def _control_document(self) -> dict[str, Any]:
        return {
            "state": self._control_state,
            "bound_run_id": self._bound_run_id,
            "generation": self._generation,
        }

    def _revoke_authority(self, reason: str) -> None:
        self._control_state = CONTROL_OBSERVING
        self._bound_run_id = None
        self._generation += 1

    def _h1_failure(self, exc: H1ClientFailure) -> McpFailure:
        error = exc.error if isinstance(exc.error, dict) else {}
        message = error.get("message")
        code = message.split()[0] if isinstance(message, str) and message.split() else "SIDECAR_ERROR"
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,95}", code):
            code = "SIDECAR_ERROR"
        return McpFailure(code, f"H1 rejected the request: {code}", identity=self._identity_document())

    def _observe_transition(self) -> dict[str, Any]:
        assert self._client is not None
        try:
            transition = self._client.invoke("env.observe")
        except H1ClientFailure as exc:
            raise self._h1_failure(exc) from exc
        if not isinstance(transition, dict) or not isinstance(transition.get("observation"), dict):
            raise McpFailure("SIDECAR_ERROR", "env.observe returned a malformed transition")
        self._track_identity(transition["observation"])
        self._last_transition = transition
        return transition

    def _track_identity(self, observation: dict[str, Any]) -> None:
        run = observation.get("run")
        run_id = observation.get("run_id") if isinstance(run, dict) else None
        if self._bound_run_id is not None and run_id != self._bound_run_id:
            self._revoke_authority("run identity changed")
        self._last_identity = {
            "native_session_id": observation.get("native_session_id"),
            "run_id": run_id,
            "room_id": observation.get("room_id"),
            "decision_id": observation.get("decision_id"),
            "state_seq": observation.get("state_seq"),
        }

    def _audit(
        self,
        *,
        tool: str | None,
        request_id: Any,
        arguments: dict[str, Any],
        control_before: dict[str, Any],
        h1_method: str | None,
        elapsed_ms: int,
        error_code: str | None,
        event_type: str = "tool_call",
        identity_before: dict | None = None,
        result_sha256: str | None = None,
    ) -> None:
        self.audit.append({
            "event_type": event_type,
            "recorded_at": utc_now(),
            "mcp_session_id": self.session_id,
            "mcp_request_id": request_id,
            "tool": tool,
            "argument_sha256": sha256_document(arguments),
            "identity": self._identity_document(),
            "identity_before": identity_before,
            "control_before": control_before,
            "control_after": self._control_document(),
            "h1_method": h1_method,
            "h1_correlation": self._h1_correlation if event_type == "tool_call" else None,
            "transition": transition_reference(self._last_transition),
            "result_sha256": result_sha256,
            "result": "error" if error_code else "ok",
            "error_code": error_code,
            "elapsed_ms": elapsed_ms,
        })

    # ------------------------------------------------------------------ tools

    def tool_status(self) -> dict[str, Any]:
        try:
            self._ensure_attached()
        except McpFailure as exc:
            self._attach_error = exc.message
        attached = self._client is not None and self._link is not None
        sidecar = None
        if attached and self._capabilities is not None:
            sidecar = {
                "protocol": self._capabilities.get("protocol"),
                "mode": self._capabilities.get("mode"),
                "max_actions_per_step": self._capabilities.get("max_actions_per_step"),
                "fairness_profiles": self._capabilities.get("fairness_profiles"),
            }
            try:
                status = self._client.invoke("bridge.status")
                sidecar["ready"] = status.get("ready")
                sidecar["bridge"] = status.get("bridge")
            except H1ClientFailure:
                sidecar["ready"] = None
        return {
            "schema_version": "sts-mcp-status.v1",
            "adapter": {"name": ADAPTER_NAME, "version": ADAPTER_VERSION},
            "attached": attached,
            "game_alive": bool(attached and self._link is not None and self._alive(self._link)),
            "attach_error": self._attach_error,
            "sidecar": sidecar,
            "identity": self._identity_document(),
            "control": self._control_document(),
            "fairness_profile": "player_visible.v1",
            "policy_label": "human_supervised",
        }

    def tool_observe(self) -> dict[str, Any]:
        self._ensure_attached()
        transition = self._observe_transition()
        state = {
            "schema_version": "sts-mcp-observation.v1",
            "authority": {
                "control_state": self._control_state,
                "may_submit": self._control_state == CONTROL_CONTROLLING,
            },
            "control_generation": self._generation,
            "observation": transition["observation"],
            "legal_actions": transition.get("legal_actions"),
        }
        self._published_state = deepcopy(state)
        return state

    def tool_take_control(self) -> dict[str, Any]:
        self._ensure_attached()
        transition = self._observe_transition()
        observation = transition["observation"]
        if observation.get("native_session_id") == self._uncertain_native_session:
            raise McpFailure("NATIVE_ACTION_OUTCOME_UNKNOWN", "this native session has an unresolved action; no resubmission is allowed")
        run = observation.get("run")
        run_id = observation.get("run_id") if isinstance(run, dict) else None
        if run_id is None:
            raise McpFailure(
                "NO_ACTIVE_RUN",
                "no in-run identity is observed; start or continue a run in the game first",
                identity=self._identity_document(),
            )
        if not supported_transition(transition):
            raise McpFailure(
                "UNSUPPORTED_RUN",
                "model control supports IRONCLAD, THE_SILENT, DEFECT and WATCHER at A0-A20; "
                "expanded scope requires bridge 1.2.1-sts-harness.4 and an actionable state",
                identity=self._identity_document(),
            )
        if self._control_state == CONTROL_CONTROLLING and self._bound_run_id == run_id:
            idempotent = True
        else:
            self._control_state = CONTROL_CONTROLLING
            self._bound_run_id = run_id
            self._generation += 1
            idempotent = False
        self._published_state = {
            "schema_version": "sts-mcp-observation.v1",
            "authority": {"control_state": self._control_state, "may_submit": True},
            "control_generation": self._generation,
            "observation": deepcopy(observation), "legal_actions": deepcopy(transition.get("legal_actions")),
        }
        result = {
            "schema_version": "sts-mcp-control.v1",
            "control": self._control_document(),
            "idempotent": idempotent,
            "identity": self._identity_document(),
        }
        return result

    def tool_pause(self) -> dict[str, Any]:
        changed = self._control_state == CONTROL_CONTROLLING
        if changed:
            self._control_state = CONTROL_PAUSED
            self._generation += 1
        return {
            "schema_version": "sts-mcp-control.v1",
            "control": self._control_document(),
            "idempotent": not changed,
            "identity": self._identity_document(),
        }

    def tool_release(self) -> dict[str, Any]:
        was_bound = self._control_state != CONTROL_OBSERVING
        if was_bound:
            self._revoke_authority("operator release")
        return {
            "schema_version": "sts-mcp-control.v1",
            "control": self._control_document(),
            "idempotent": not was_bound,
            "identity": self._identity_document(),
        }

    def tool_submit_actions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "decision_id",
            "expected_observation_hash",
            "expected_legal_actions_hash",
            "control_generation",
            "stop_on_failure",
            "actions",
        }
        required = allowed - {"stop_on_failure"}
        unknown = set(arguments) - allowed
        if unknown:
            raise McpFailure("ACTION_SCHEMA_ERROR", f"unknown submit fields: {sorted(unknown)}")
        missing = required - set(arguments)
        if missing:
            raise McpFailure("ACTION_SCHEMA_ERROR", f"missing submit fields: {sorted(missing)}")
        decision_id = arguments["decision_id"]
        expected_observation_hash = arguments["expected_observation_hash"]
        expected_legal_actions_hash = arguments["expected_legal_actions_hash"]
        control_generation = arguments["control_generation"]
        actions = arguments["actions"]
        if not isinstance(decision_id, str) or not decision_id:
            raise McpFailure("ACTION_SCHEMA_ERROR", "decision_id must be a non-empty string")
        for label, value in (
            ("expected_observation_hash", expected_observation_hash),
            ("expected_legal_actions_hash", expected_legal_actions_hash),
        ):
            if not isinstance(value, str) or not value.startswith("sha256:"):
                raise McpFailure("ACTION_SCHEMA_ERROR", f"{label} must be a sha256: document hash")
        if not isinstance(control_generation, int) or isinstance(control_generation, bool):
            raise McpFailure("ACTION_SCHEMA_ERROR", "control_generation must be an integer")
        if arguments.get("stop_on_failure", True) is not True:
            raise McpFailure("ACTION_SCHEMA_ERROR", "stop_on_failure must be true in v1")
        if (
            not isinstance(actions, list)
            or not 1 <= len(actions) <= 12
            or any(not isinstance(item, str) or not item for item in actions)
        ):
            raise McpFailure("ACTION_SCHEMA_ERROR", "actions must be 1-12 non-empty action_id strings")

        self._ensure_attached()
        if self._control_state == CONTROL_PAUSED:
            raise McpFailure("CONTROL_PAUSED", "submissions are frozen until take_control resumes this run",
                             identity=self._identity_document())
        if self._control_state != CONTROL_CONTROLLING:
            raise McpFailure("CONTROL_NOT_GRANTED", "take_control has not granted authority for this run",
                             identity=self._identity_document())

        bound_run = self._bound_run_id
        transition = self._observe_transition()
        observation = transition["observation"]
        legal = transition.get("legal_actions") or {}
        run = observation.get("run")
        run_id = observation.get("run_id") if isinstance(run, dict) else None
        if run_id != bound_run or self._control_state != CONTROL_CONTROLLING:
            raise McpFailure("RUN_AUTHORITY_REVOKED", "the bound run identity changed; authority was revoked",
                             identity=self._identity_document())
        if control_generation != self._generation:
            raise McpFailure("STALE_CONTROL_GENERATION",
                             f"generation {control_generation} predates current {self._generation}; re-observe",
                             identity=self._identity_document())
        if (
            observation.get("decision_id") != decision_id
            or observation.get("observation_hash") != expected_observation_hash
            or legal.get("legal_actions_hash") != expected_legal_actions_hash
        ):
            raise McpFailure("STALE_OBSERVATION",
                             "decision or hashes are no longer current; call sts_observe again",
                             identity=self._identity_document())
        if observation.get("decision_kind") != "combat" and len(actions) != 1:
            raise McpFailure("ACTION_SCHEMA_ERROR", "a non-combat decision submits exactly one action",
                             identity=self._identity_document())

        legal_by_id = {
            action.get("action_id"): action
            for action in legal.get("actions", [])
            if isinstance(action, dict)
        }
        submissions = []
        for action_id in actions:
            action = legal_by_id.get(action_id)
            if action is None:
                raise McpFailure("ACTION_NOT_LEGAL", f"action_id {action_id!r} is not in the current legal snapshot",
                                 identity=self._identity_document())
            submissions.append(submission_from_public_action(action))

        params = {
            "episode_id": observation["episode_id"],
            "native_session_id": observation["native_session_id"],
            "run_id": run_id,
            "expected_decision_id": decision_id,
            "expected_observation_hash": expected_observation_hash,
            "expected_legal_actions_hash": expected_legal_actions_hash,
            "actions": submissions,
            "stop_on_failure": True,
            "request_id": f"{self.session_id}:{uuid.uuid4().hex}",
        }
        intent = self.audit.request({
            "mcp_request_id": self._call_request_id, "recorded_at": utc_now(),
            "argument_sha256": sha256_document(self._call_arguments),
            "control": self._control_document(), "before": transition_reference(transition),
            "params": params,
        })
        self._h1_correlation = {"request_id": params["request_id"], "request_hash": intent["request_hash"],
                                "response": None}
        try:
            after = self._client.invoke("env.step", params, mutating=True)
        except H1ClientFailure as exc:
            self._revoke_authority("H1 request failed")
            failure = self._h1_failure(exc)
            if failure.code in {"NATIVE_ACTION_OUTCOME_UNKNOWN", "SIDECAR_ERROR"}:
                self._uncertain_native_session = observation.get("native_session_id")
            raise failure from exc
        except (OSError, TimeoutError) as exc:
            self._revoke_authority("H1 outcome unknown")
            self._uncertain_native_session = observation.get("native_session_id")
            raise McpFailure("NATIVE_ACTION_OUTCOME_UNKNOWN", "H1 response unavailable; do not retry") from exc
        if isinstance(after, dict) and isinstance(after.get("observation"), dict):
            self._track_identity(after["observation"])
            self._last_transition = after
        self._h1_correlation["response"] = transition_reference(after)
        self._h1_correlation["action_results_sha256"] = sha256_document(after.get("action_results", []))
        if any(row.get("status") == "unverified" for row in after.get("action_results", [])):
            self.tool_pause()
        result = {
            "schema_version": "sts-mcp-step-result.v1",
            "authority": {
                "control_state": self._control_state,
                "may_submit": self._control_state == CONTROL_CONTROLLING,
            },
            "control_generation": self._generation,
            "transition": after,
        }
        self._published_state = {"schema_version": "sts-mcp-observation.v1",
                                 "authority": deepcopy(result["authority"]), "control_generation": self._generation,
                                 "observation": deepcopy(after["observation"]), "legal_actions": deepcopy(after.get("legal_actions"))}
        return result

    def tool_capture_frame(self) -> dict[str, Any]:
        self._ensure_attached()
        if not self.capture_frame_available:
            raise McpFailure("LIVE_FEATURE_UNAVAILABLE", "the attached sidecar does not implement capture_frame")
        raise McpFailure("LIVE_FEATURE_UNAVAILABLE", "capture_frame is not implemented by the accepted bridge")


# ---------------------------------------------------------------------- stdio

_TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "sts_status",
        "description": (
            "Report adapter attachment, live game, and control state. Read-only; "
            "never changes the game."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "sts_observe",
        "description": (
            "Observe the current live Slay the Spire state (player-visible) and the exact "
            "legal-action set. Read-only. Returns the observation and legal-action documents "
            "whose hashes sts_submit_actions requires."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "view": {"type": "string", "enum": ["raw", "decision", "play"]}, "full_context": {"type": "boolean"}}},
    },
    {
        "name": "sts_take_control",
        "description": (
            "Grant this session action authority over the currently observed live run, on the "
            "operator's explicit request. Also resumes a paused session. Never starts or "
            "closes the game."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "view": {"type": "string", "enum": ["raw", "decision", "play"]}, "full_context": {"type": "boolean"}}},
    },
    {
        "name": "sts_pause",
        "description": (
            "Freeze action submission while keeping the run binding. The game stays at its "
            "current decision and remains manually playable."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "sts_release",
        "description": (
            "Relinquish all action authority over the live run. The game remains running "
            "under manual control."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "sts_submit_actions",
        "description": (
            "Submit 1-12 legal action_id strings for the current decision (exactly one for a "
            "non-combat decision). Requires sts_take_control, the current control_generation, "
            "and fresh hashes from sts_observe."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "decision_id",
                "expected_observation_hash",
                "expected_legal_actions_hash",
                "control_generation",
                "actions",
            ],
            "properties": {
                "decision_id": {"type": "string"},
                "expected_observation_hash": {"type": "string"},
                "expected_legal_actions_hash": {"type": "string"},
                "control_generation": {"type": "integer"},
                "stop_on_failure": {"type": "boolean"},
                "actions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 12,
                },
            },
        },
    },
]

_PLAN_DEF = {
    "name": "sts_plan",
    "description": "Execute an explicit bounded plan through the same H1 native checks as sts_submit_actions. "
                   "Bind the hash and control_generation from take_control/observe. Stop at new decisions, "
                   "room/turn boundaries, interruptions or any unverified result; never retry mutations. "
                   "Returns receipts, stop_reason and the latest play view; full_context recovers all public context.",
    "inputSchema": plan_input_schema(),
}
_PLAN_DEF["inputSchema"]["required"].append("control_generation")
_PLAN_DEF["inputSchema"]["properties"].update({
    "control_generation": {"type": "integer", "minimum": 0},
    "view": {"type": "string", "enum": ["raw", "decision", "play"]},
    "full_context": {"type": "boolean"},
})
_TOOL_DEFS.append(_PLAN_DEF)

_CAPTURE_FRAME_DEF = {
    "name": "sts_capture_frame",
    "description": (
        "Capture the current native game frame as an image, when the attached sidecar "
        "implements capture_frame. Auxiliary context only; it never expands authority."
    ),
    "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
}


class AdapterPlanSession:
    """Use one published snapshot and audit every native step via the MCP path."""
    def __init__(self, server: "StdioMcpServer") -> None:
        self.server = server
        self._state = None
        self.request_id = None
        self.sequence = 0

    @property
    def last_observe(self):
        with self.server.adapter.lock:
            if self._state is None:
                return None
            state = deepcopy(self._state)
            adapter = self.server.adapter
            state["authority"] = {"control_state": adapter._control_state, "may_submit": adapter._control_state == CONTROL_CONTROLLING}
            state["control_generation"] = adapter._generation
            return state

    @last_observe.setter
    def last_observe(self, value):
        self._state = deepcopy(value)

    def submit(self, action_ids: list[str]) -> dict:
        with self.server.adapter.lock:
            if self.server._plan_interrupt.is_set():
                raise McpFailure("OPERATOR_INTERRUPT", "plan interrupted before native submission")
            state = self.last_observe
            if state is None:
                raise McpFailure("OBSERVATION_REQUIRED", "no published observation")
            obs, legal = state["observation"], state["legal_actions"]
            arguments = {"decision_id": obs["decision_id"], "expected_observation_hash": obs["observation_hash"],
                         "expected_legal_actions_hash": legal["legal_actions_hash"],
                         "control_generation": state["control_generation"], "actions": action_ids}
            step_id = f"{self.request_id}:native:{self.sequence}"
            self.sequence += 1
            response = self.server._call_tool_locked(step_id, {"name": "sts_submit_actions", "arguments": arguments}, plan_step=True)
            payload = strict_json_loads(response["content"][0]["text"])
            if response.get("isError"):
                error = payload["error"]
                raise McpFailure(error["code"], error["message"], identity=error.get("identity"))
            self.last_observe = self.server.adapter._published_state
            return payload


class StdioMcpServer:
    """Minimal MCP stdio server: newline-delimited JSON-RPC 2.0.

    stdout carries protocol messages only; diagnostics go to stderr or the
    adapter audit files.
    """

    def __init__(
        self,
        adapter: LiveAdapter,
        *,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self.adapter = adapter
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        self._send_lock = threading.Lock()
        self._plan_gate = threading.Lock()
        self._plan_interrupt = threading.Event()
        self._active_plan = None
        self._active_plan_request_id = None
        self._workers: list[threading.Thread] = []
        self._plan_session = AdapterPlanSession(self)
        self._plan_executor = PlanExecutor(self._plan_session)

    def serve(self) -> int:
        self.adapter.start_monitor()
        try:
            return self._serve_loop()
        finally:
            # Closing the MCP transport only stops our observer and seals the
            # evidence. It never invokes env.close/quit or signals the game.
            self.adapter.close()

    def _serve_loop(self) -> int:
        for line in self.stdin:
            line = line.strip()
            if not line:
                continue
            if len(line.encode("utf-8")) > MAX_STDIO_LINE_BYTES:
                self._send_error(None, -32600, "Request line exceeds the size limit")
                continue
            try:
                message = strict_json_loads(line)
            except ValueError:
                self._send_error(None, -32700, "Parse error")
                continue
            if isinstance(message, dict) and message.get("jsonrpc") == "2.0" and message.get("method") == "notifications/cancelled":
                cancel = message.get("params")
                if (isinstance(cancel, dict) and "requestId" in cancel and self._active_plan is not None
                        and cancel["requestId"] == self._active_plan_request_id):
                    self._plan_interrupt.set()
                continue
            if (isinstance(message, dict) and message.get("method") == "tools/call"
                    and isinstance(message.get("params"), dict) and message["params"].get("name") == "sts_plan"):
                # Only the bounded long tool runs asynchronously. Control tools
                # remain on the reader thread and can interrupt between steps.
                worker = threading.Thread(target=self._dispatch_plan, args=(message,), name="sts-mcp-plan", daemon=True)
                self._workers = [w for w in self._workers if w.is_alive()]
                self._workers.append(worker)
                worker.start()
                continue
            response = self._handle(message)
            if response is not None:
                self._send(response)
        self._plan_interrupt.set()
        for worker in self._workers:
            worker.join()
        return 0

    def _dispatch_plan(self, message: dict) -> None:
        response = self._handle(message)
        if response is not None:
            self._send(response)

    def _send(self, document: dict[str, Any]) -> None:
        with self._send_lock:
            self.stdout.write(json.dumps(document, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.stdout.flush()

    def _send_error(self, request_id: Any, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})

    def _handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        request_id = message.get("id")
        is_notification = "id" not in message
        if request_id is not None and (not isinstance(request_id, (str, int)) or isinstance(request_id, bool)):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request id"}}
        if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32600, "message": "Invalid Request"}}
        method = message["method"]
        if method.startswith("notifications/"):
            return None
        params = message.get("params", {})
        if not isinstance(params, dict):
            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "Invalid params"}}
        if is_notification:
            return None
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": request_id, "result": self._initialize_result(params)}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": request_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": self._tool_list()}}
        if method == "tools/call":
            return {"jsonrpc": "2.0", "id": request_id, "result": self._call_tool(request_id, params)}
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}

    def _initialize_result(self, params: dict[str, Any]) -> dict[str, Any]:
        client_info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
        with self.adapter.lock:
            self.adapter.audit.metadata["client"] = {
                key: value[:128] if isinstance(value := client_info.get(key), str) else None
                for key in ("name", "version")
            }
            declaration = params
            for key in ("capabilities", "experimental", "stsHarness", "toolConfirmation"):
                declaration = declaration.get(key) if isinstance(declaration, dict) else None
            confirmation = declaration
            self.adapter.audit.metadata["client_tool_confirmation"] = (
                confirmation if confirmation in ("always", "per_tool", "none") else None)
            self.adapter.audit.flush()
        return {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": ADAPTER_NAME,
                "title": "Slay the Spire Harness operator adapter",
                "version": ADAPTER_VERSION,
            },
        }

    def _tool_list(self) -> list[dict[str, Any]]:
        tools = list(_TOOL_DEFS)
        if self.adapter.capture_frame_available:
            tools.append(_CAPTURE_FRAME_DEF)
        return tools

    def _call_tool(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if name == "sts_plan":
            return self._call_plan(request_id, params.get("arguments", {}))
        if name in {"sts_pause", "sts_release"}:
            self._plan_interrupt.set()
        busy_on_arrival = name in {"sts_submit_actions", "sts_take_control"} and self._plan_gate.locked()
        with self.adapter.lock:
            return self._call_tool_locked(request_id, params, busy_on_arrival=busy_on_arrival)

    def _call_tool_locked(self, request_id: Any, params: dict[str, Any], *, plan_step: bool = False, busy_on_arrival: bool = False) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments", {})
        self.adapter._call_request_id = request_id
        self.adapter._call_arguments = arguments if isinstance(arguments, dict) else {}
        self.adapter._h1_correlation = None
        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "sts_status": self.adapter.tool_status,
            "sts_observe": self.adapter.tool_observe,
            "sts_take_control": self.adapter.tool_take_control,
            "sts_pause": self.adapter.tool_pause,
            "sts_release": self.adapter.tool_release,
            "sts_submit_actions": lambda: self.adapter.tool_submit_actions(arguments),
            "sts_capture_frame": self.adapter.tool_capture_frame,
        }
        control_before = self.adapter._control_document()
        identity_before = self.adapter._identity_document()
        started = time.monotonic()
        code = None
        try:
            if self.adapter._closed:
                raise McpFailure("SESSION_CLOSED", "this MCP session is closed")
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise McpFailure("ACTION_SCHEMA_ERROR", "tools/call requires a string name and object arguments")
            if (self._active_plan is not None or busy_on_arrival) and name in {"sts_submit_actions", "sts_take_control"} and not plan_step:
                raise McpFailure("PLAN_IN_PROGRESS", "another plan owns mutation authority; pause or release first")
            handler = handlers.get(name)
            if handler is None or (name == "sts_capture_frame" and not self.adapter.capture_frame_available):
                raise McpFailure("ACTION_SCHEMA_ERROR", "unknown or unavailable tool")
            if name in {"sts_observe", "sts_take_control"}:
                view, full = self._view_options(arguments, default="play" if name == "sts_take_control" else "raw")
            elif name != "sts_submit_actions" and arguments:
                raise McpFailure("ACTION_SCHEMA_ERROR", "this tool accepts no arguments")
            result = handler()
            if name in {"sts_observe", "sts_take_control"}:
                if name == "sts_take_control":
                    result["state"] = self._render_state(self.adapter._published_state, view, full)
                elif view != "raw":
                    result = {"schema_version": "sts-mcp-observation-view.v1",
                              "state": self._render_state(self.adapter._published_state, view, full)}
            text = json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True)
            if len(text.encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
                raise McpFailure("OBSERVATION_TOO_LARGE", "tool result exceeded the size limit")
            response = {"content": [{"type": "text", "text": text}], "isError": False}
        except McpFailure as exc:
            code = exc.code
            response = self._tool_error(code, exc.message, identity=exc.identity)
        except Exception as exc:  # defensive adapter boundary
            code = "ADAPTER_INTERNAL_ERROR"
            if self.adapter._h1_correlation:
                self.adapter._revoke_authority("action result unavailable")
                if self.adapter._h1_correlation.get("response") is None:
                    self.adapter._uncertain_native_session = self.adapter._last_identity.get("native_session_id")
            print(f"mcp adapter failure: {type(exc).__name__}", file=self.stderr)
            response = self._tool_error(code, "adapter request failed; inspect local evidence")
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self.adapter._audit(tool=name if isinstance(name, str) else None, request_id=request_id,
                            arguments=arguments if isinstance(arguments, dict) else {},
                            control_before=control_before, identity_before=identity_before,
                            h1_method="env.step" if self.adapter._h1_correlation else None,
                            elapsed_ms=elapsed_ms, error_code=code, result_sha256=sha256_document(response))
        return response

    def _view_options(self, arguments: dict, *, default: str) -> tuple[str, bool]:
        if set(arguments) - {"view", "full_context"}:
            raise McpFailure("ACTION_SCHEMA_ERROR", "unknown view arguments")
        view, full = arguments.get("view", default), arguments.get("full_context", False)
        if not isinstance(view, str) or view not in {"raw", "decision", "play"} or type(full) is not bool:
            raise McpFailure("ACTION_SCHEMA_ERROR", "invalid view or full_context")
        return view, full

    def _render_state(self, state: dict | None, view: str, full: bool) -> dict:
        if state is None:
            return {"mode": "unavailable", "requires_observe": True}
        data = deepcopy(state)
        data["authority"] = {"control_state": self.adapter._control_state, "may_submit": self.adapter._control_state == CONTROL_CONTROLLING}
        data["control_generation"] = self.adapter._generation
        # Direct tool responses are self-contained compact baselines. The CLI
        # saved-response path can safely use deltas against its verified history.
        rendered = data if view == "raw" else (play_view(data, full_context=full) if view == "play" else project_state(data, full_context=True))
        return {"mode": view, "id": sha256_document(data), "data": rendered}

    def _call_plan(self, request_id: Any, arguments: Any) -> dict:
        if not self._plan_gate.acquire(blocking=False):
            with self.adapter.lock:
                return self._audit_plan_result(request_id, arguments, self._tool_error("PLAN_IN_PROGRESS", "another plan is executing"), "PLAN_IN_PROGRESS", 0)
        started = time.monotonic()
        code = None
        try:
            with self.adapter.lock:
                if self.adapter._closed:
                    raise McpFailure("SESSION_CLOSED", "this MCP session is closed")
                if not isinstance(arguments, dict):
                    raise McpFailure("PLAN_SCHEMA", "plan arguments must be an object")
                view, full = self._view_options({key: arguments[key] for key in ("view", "full_context") if key in arguments}, default="play")
                generation = arguments.get("control_generation")
                if type(generation) is not int or generation < 0:
                    raise McpFailure("PLAN_SCHEMA", "control_generation is required and must be a nonnegative integer")
                if generation != self.adapter._generation:
                    raise McpFailure("STALE_CONTROL_GENERATION", "re-observe after control changes")
                self._active_plan = object()  # Authority owner is separate from nullable JSON-RPC ID.
                self._active_plan_request_id = request_id
                self._plan_interrupt.clear()
                self._plan_session.last_observe = self.adapter._published_state
                self._plan_session.request_id, self._plan_session.sequence = request_id, 0
                plan = {key: value for key, value in arguments.items() if key not in {"control_generation", "view", "full_context"}}
            result = self._plan_executor.execute(plan, interrupted=self._plan_interrupt.is_set)
            with self.adapter.lock:
                result["schema_version"] = "sts-mcp-plan-result.v1"
                result["state"] = self._render_state(self._plan_session.last_observe, view, full)
                text = json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True)
                if len(text.encode("utf-8")) > MAX_TOOL_RESULT_BYTES:
                    raise McpFailure("OBSERVATION_TOO_LARGE", "tool result exceeded the size limit; do not resubmit")
                response = {"content": [{"type": "text", "text": text}], "isError": False}
        except (McpFailure, ValueError) as exc:
            code = exc.code if isinstance(exc, McpFailure) else str(exc).split(":", 1)[0]
            response = self._tool_error(code, exc.message if isinstance(exc, McpFailure) else str(exc))
        except Exception as exc:
            code = "ADAPTER_INTERNAL_ERROR"
            print(f"mcp plan failure: {type(exc).__name__}", file=self.stderr)
            response = self._tool_error(code, "plan failed; inspect local evidence and do not resubmit")
        finally:
            with self.adapter.lock:
                self._active_plan = None
                self._active_plan_request_id = None
            self._plan_gate.release()
        with self.adapter.lock:
            return self._audit_plan_result(request_id, arguments, response, code, int((time.monotonic() - started) * 1000))

    def _audit_plan_result(self, request_id, arguments, response, code, elapsed):
        # Native children already have individual H1 intent/result events. This
        # summary is recorded at its actual completion state, preserving the
        # authority event chain even when pause/release interleaved.
        self.adapter._h1_correlation = None
        self.adapter._audit(tool="sts_plan", request_id=request_id, arguments=arguments if isinstance(arguments, dict) else {},
                            control_before=self.adapter._control_document(), identity_before=self.adapter._identity_document(),
                            h1_method=None, elapsed_ms=elapsed, error_code=code, result_sha256=sha256_document(response))
        return response

    def _tool_error(
        self,
        code: str,
        message: str,
        *,
        identity: dict[str, Any] | None = None,
        request_id: Any = None,
        tool: str | None = None,
        arguments: dict[str, Any] | None = None,
        audited: bool = False,
    ) -> dict[str, Any]:
        document = {
            "schema_version": "sts-mcp-error.v1",
            "error": {
                "code": code,
                "message": message,
                "identity": identity or {},
            },
        }
        return {
            "content": [{"type": "text", "text": json.dumps(document, ensure_ascii=False, sort_keys=True)}],
            "isError": True,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Slay the Spire Harness MCP operator adapter (stdio)")
    parser.add_argument(
        "--project",
        type=Path,
        default=Path.cwd(),
        help="project root containing artifacts/steam-live (default: current directory)",
    )
    parser.add_argument(
        "--link",
        type=Path,
        default=None,
        help="explicit live discovery pointer (default: <project>/artifacts/steam-live/current.json)",
    )
    args = parser.parse_args(argv)
    # MCP stdio frames are UTF-8 newline-delimited JSON; on Windows the process
    # default locale encoding (GBK/cp936) would corrupt non-ASCII game text.
    for stream, mode in ((sys.stdin, "r"), (sys.stdout, "w"), (sys.stderr, "w")):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="strict", newline="" if mode == "w" else None)
    adapter = LiveAdapter(args.project, link_path=args.link)
    server = StdioMcpServer(adapter)
    return server.serve()


if __name__ == "__main__":
    raise SystemExit(main())
