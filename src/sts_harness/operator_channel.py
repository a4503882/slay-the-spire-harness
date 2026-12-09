"""Local blocking request/reply channel for one persistent MCP client.

Waiting happens in these processes, not in a model's tool-polling loop. Files
also retain the exact request and response when a caller times out. This module
does not open a network listener, choose game actions, or retry requests.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Callable

import psutil

from .canonical import strict_json_loads
from .operator_plan import PlanExecutor, StateView

OPERATIONS = {"status", "observe", "take_control", "pause", "release", "plan", "close"}
INTERRUPTS = {"pause", "release", "close"}


def write_document(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(temporary, path)


def read_document(path: Path) -> dict:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("REQUEST_TOO_LARGE")
    result = strict_json_loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(result, dict):
        raise ValueError("REQUEST_SCHEMA: expected an object")
    return result


def validate_request(request: dict) -> None:
    if not isinstance(request, dict) or not isinstance(request.get("op"), str) or request["op"] not in OPERATIONS:
        raise ValueError("REQUEST_SCHEMA: unknown operation")
    allowed = {"op", "plan"} if request["op"] == "plan" else {"op"}
    if set(request) != allowed:
        raise ValueError("REQUEST_SCHEMA: unexpected or missing fields")


def is_alive(directory: Path) -> bool:
    try:
        ready = read_document(directory / "ready.json")
        process = psutil.Process(ready["pid"])
        return process.is_running() and process.create_time() == ready["process_created_at"]
    except (OSError, ValueError, KeyError, psutil.Error):
        return False


def wait_result(directory: Path, request_id: str, *, timeout: float = 90) -> dict:
    if not request_id or any(c not in "0123456789abcdef-" for c in request_id):
        raise ValueError("invalid request ID")
    response_path = directory / "responses" / (request_id + ".json")
    deadline = time.monotonic() + timeout
    while True:
        if response_path.is_file():
            return read_document(response_path)
        if not is_alive(directory) or time.monotonic() >= deadline:
            raise RuntimeError(
                f"RESPONSE_PENDING_OR_UNKNOWN: request_id={request_id}; read this request's result; do not resubmit"
            )
        time.sleep(0.05)


def request(directory: Path, payload: dict, *, timeout: float = 90) -> dict:
    validate_request(payload)
    if not is_alive(directory):
        raise RuntimeError("OPERATOR_NOT_RUNNING")
    # One outstanding normal request prevents callers from queuing stale plans.
    # Pause/release/close may interrupt at the next verified action boundary.
    lock_path = directory / "request.lock"
    if payload["op"] not in INTERRUPTS:
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise RuntimeError("REQUEST_IN_PROGRESS: inspect the outstanding result first") from exc
        os.close(descriptor)
    request_id = f"{time.time_ns():020x}-{uuid.uuid4().hex}"
    try:
        write_document(directory / "requests" / (request_id + ".json"), payload)
    except Exception:
        if payload["op"] not in INTERRUPTS:
            lock_path.unlink(missing_ok=True)
        raise
    return wait_result(directory, request_id, timeout=timeout)


class Operator:
    def __init__(self, session, *, max_plans: int = 80) -> None:
        self.session = session
        self.executor = PlanExecutor(session, max_plans=max_plans)
        self.view = StateView()
        self.requests = 0

    def dispatch(self, request: dict, interrupted: Callable[[], bool] = lambda: False) -> dict:
        self.requests += 1
        validate_request(request)
        op = request["op"]
        if op == "plan":
            result = self.executor.execute(request["plan"], interrupted=interrupted)
            ok = result["completed"] or result["stop_reason"] in {"REQUESTED_YIELD", "END_TURN", "COMBAT_BOUNDARY_CHANGED", "ROOM_OR_RUN_CHANGED", "GAME_OVER", "EPISODE_ENDED", "OPERATOR_INTERRUPT"}
            # A clean terminal stop must not hide a failed action verification.
            ok = ok and all(receipt["verified"] for receipt in result["receipts"])
        elif op == "close":
            result = self.session.call("sts_release")
            ok = True
        elif op == "observe":
            self.session.observe()
            result, ok = {}, True
        else:
            result = self.session.call("sts_" + op)
            if op == "take_control":
                # Establish current state AND the new authority generation once.
                self.session.observe()
            ok = True
        return {"schema_version": "sts-operator-response.v1", "op": op, "ok": ok,
                "result": result,
                "state": self.view.render(self.session.last_observe, baseline=op in {"observe", "take_control"}),
                "local_calls": dict(self.session.call_counts),
                "counters": {"operator_requests": self.requests,
                             "plan_requests": self.executor.plans, "plan_budget": self.executor.max_plans,
                             "verified_actions": self.executor.verified_actions}}


def serve(directory: Path, session_factory: Callable, *, max_plans: int = 80) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    # Never restart/replay an old mailbox after a crash, or attach two workers
    # to it. The marker deliberately survives a normal close as well.
    try:
        owner = os.open(directory / "worker.lock", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError("OPERATOR_SESSION_ALREADY_USED: start a new session") from exc
    os.close(owner)
    for name in ("requests", "running", "responses"):
        (directory / name).mkdir(exist_ok=True)
    session = session_factory()
    operator = Operator(session, max_plans=max_plans)
    write_document(directory / "ready.json", {"pid": os.getpid(), "process_created_at": psutil.Process().create_time()})

    def pending_interrupts() -> list[Path]:
        paths = []
        for path in sorted((directory / "requests").glob("*.json")):
            try:
                op = read_document(path).get("op")
                if isinstance(op, str) and op in INTERRUPTS:
                    paths.append(path)
            except (OSError, ValueError):
                pass
        return paths

    try:
        while True:
            paths = pending_interrupts() or sorted((directory / "requests").glob("*.json"))
            if not paths:
                time.sleep(0.05)
                continue
            path = paths[0]
            running = directory / "running" / path.name
            path.rename(running)
            payload = {}
            try:
                payload = read_document(running)
                response = operator.dispatch(payload, interrupted=lambda: bool(pending_interrupts()))
            except Exception as exc:
                response = {"schema_version": "sts-operator-response.v1", "ok": False,
                            "error": str(exc), "state": operator.view.render(session.last_observe),
                            "counters": {"operator_requests": operator.requests,
                                         "plan_requests": operator.executor.plans, "plan_budget": operator.executor.max_plans,
                                         "verified_actions": operator.executor.verified_actions}}
            response["request_id"] = running.stem
            operation = payload.get("op") if isinstance(payload.get("op"), str) else None
            if operation not in INTERRUPTS:
                (directory / "request.lock").unlink(missing_ok=True)
            write_document(directory / "responses" / path.name, response)
            if operation == "close":
                break
    finally:
        session.close()
        (directory / "ready.json").unlink(missing_ok=True)
