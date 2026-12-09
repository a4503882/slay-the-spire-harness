"""Interactive MCP client for the Slay the Spire Harness live operator adapter.

Drives `python -m sts_harness.mcp_server` over stdio in one long-lived session
so control state (authority generation, run binding) persists across commands.
The caller (an agent or operator) makes the decisions; this client only relays
them and automatically threads the freshest decision identity, document hashes
and control generation into `submit`.

Usage:

    python tools/mcp_live_client.py status
    python tools/mcp_live_client.py take_control observe
    python tools/mcp_live_client.py submit:<action_id>[,<action_id>...]
    python tools/mcp_live_client.py pause
    python tools/mcp_live_client.py release

Recommended low-cost operator workflow (persistent client, blocking replies):

    python tools/mcp_live_client.py start --max-plans 80
    # Pipe one JSON request directly on stdin; no separate request file needed.
    python tools/mcp_live_client.py request <session-directory> --view decision
    python tools/mcp_live_client.py result <session-directory> <request-id> --view decision

Send explicit take_control, observe, plan, pause, release or close operations.
One plan executes locally to completion/yield and returns one state delta.
See docs/OPERATOR_PLANS.md for request examples and waiting semantics.

Legacy commands run left to right in one session. `submit` reuses the most recent
`observe` result in the same session. Read-only by default: it never grants
control unless `take_control` is an explicit command.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from sts_harness.canonical import strict_json_loads
from sts_harness.operator_channel import read_document, request, serve, wait_result
from sts_harness.operator_plan import PlanExecutor
from sts_harness.operator_view import decision_response, play_response

REAL_PYTHON = (
    Path(r"C:\Users\a4503\AppData\Local\Programs\Python\Python310\python.exe")
    if Path(r"C:\Users\a4503\AppData\Local\Programs\Python\Python310\python.exe").is_file()
    else Path(sys.executable)
)


class McpCallError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class McpSession:
    def __init__(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT / "src")
        env["PYTHONIOENCODING"] = "utf-8"
        self.proc = subprocess.Popen(
            [str(REAL_PYTHON), "-m", "sts_harness.mcp_server", "--project", str(PROJECT)],
            cwd=PROJECT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._next_id = 0
        self._request("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "mcp-live-client", "version": "0.1.0"},
        })
        self._notify("notifications/initialized")
        self.last_observe: dict[str, Any] | None = None
        self.call_counts: Counter = Counter()
        self.plan_executor = PlanExecutor(self)

    def _notify(self, method: str) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        request: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            request["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(request) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("mcp server closed stdout")
            message = json.loads(line)
            if message.get("id") == self._next_id:
                if "error" in message:
                    raise RuntimeError(f"rpc error: {message['error']}")
                return message["result"]

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self.call_counts[tool] += 1
        result = self._request("tools/call", {"name": tool, "arguments": arguments or {}})
        payload = json.loads(result["content"][0]["text"])
        if result.get("isError"):
            if tool == "sts_submit_actions":
                self.last_observe = None
            raise McpCallError(payload['error']['code'], payload['error']['message'])
        if tool == "sts_observe":
            self.last_observe = payload
        elif isinstance(payload.get("transition", {}).get("observation"), dict):
            self.last_observe = {
                "authority": payload.get("authority"), "control_generation": payload.get("control_generation"),
                "observation": payload["transition"]["observation"],
                "legal_actions": payload["transition"].get("legal_actions"),
            }
        elif isinstance(payload.get("control"), dict) and self.last_observe is not None:
            control = payload["control"]
            self.last_observe["control_generation"] = control["generation"]
            self.last_observe["authority"] = {"control_state": control["state"], "may_submit": control["state"] == "controlling"}
        return payload

    def observe(self) -> dict[str, Any]:
        self.last_observe = self.call("sts_observe")
        return self.last_observe

    def submit(self, action_ids: list[str]) -> dict[str, Any]:
        if self.last_observe is None:
            self.observe()
        assert self.last_observe is not None
        obs = self.last_observe["observation"]
        legal = self.last_observe["legal_actions"]
        result = self.call("sts_submit_actions", {
            "decision_id": obs["decision_id"],
            "expected_observation_hash": obs["observation_hash"],
            "expected_legal_actions_hash": legal["legal_actions_hash"],
            "control_generation": self.last_observe["control_generation"],
            "actions": action_ids,
        })
        return result

    def execute_plan(self, plan: dict) -> dict:
        return self.plan_executor.execute(plan)

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def brief(payload: dict[str, Any]) -> str:
    schema = payload.get("schema_version", "?")
    if schema == "sts-mcp-status.v1":
        sidecar = payload.get("sidecar") or {}
        return (f"status: attached={payload['attached']} alive={payload['game_alive']} "
                f"ready={sidecar.get('ready')} control={payload['control']['state']}")
    if schema == "sts-mcp-control.v1":
        control = payload["control"]
        return f"control: {control['state']} gen={control['generation']} bound={control['bound_run_id']}"
    if schema == "sts-mcp-observation.v1":
        obs = payload["observation"]
        run = obs.get("run") or {}
        lines = [
            f"observe: {obs.get('decision_kind')} {obs.get('decision_id')} "
            f"gen={payload['control_generation']} may_submit={payload['authority']['may_submit']}",
            f"  run: {run.get('character_id')} A{run.get('ascension')} act={run.get('act')} "
            f"floor={run.get('floor')} hp={run.get('current_hp')}/{run.get('max_hp')} gold={run.get('gold')}",
        ]
        combat = obs.get("combat")
        if combat:
            lines.append(
                f"  combat: turn={combat.get('turn')} energy={combat.get('energy')} "
                f"block={combat.get('player_block')}")
            for monster in combat.get("monsters", []):
                lines.append(
                    f"    mob {monster.get('target_id')}: {monster.get('name')} "
                    f"hp={monster.get('current_hp')}/{monster.get('max_hp')} "
                    f"intent={monster.get('intent')} dmg={monster.get('intent_damage')}")
        screen = obs.get("screen") or {}
        event = screen.get("event") or {}
        if event.get("event_name"):
            lines.append(f"  event: {event.get('event_name')}")
        legal = payload.get("legal_actions") or {}
        for action in legal.get("actions", []):
            lines.append(
                f"  [{action['action_id']}] {action['type']} | {action.get('label')} "
                f"| {json.dumps(action.get('payload'), ensure_ascii=False)}")
        return "\n".join(lines)
    if schema == "sts-mcp-step-result.v1":
        transition = payload.get("transition") or {}
        results = transition.get("action_results", [])
        parts = [f"step: {[r.get('status') + ('/verified' if r.get('verified') else '') for r in results]}"]
        obs = transition.get("observation") or {}
        parts.append(f"  now: {obs.get('decision_kind')} {obs.get('decision_id')} "
                     f"terminal={transition.get('terminal')}")
        return "\n".join(parts)
    return json.dumps(payload, ensure_ascii=False)[:400]


def operator_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Persistent local operator: one blocking request per action plan")
    commands = parser.add_subparsers(dest="operation", required=True)
    for name in ("start", "serve"):
        command = commands.add_parser(name)
        command.add_argument("--max-plans", type=int, default=80)
        if name == "serve":
            command.add_argument("directory", type=Path)
    command = commands.add_parser("request")
    command.add_argument("directory", type=Path)
    command.add_argument("--file", type=Path, help="JSON request; omit to read stdin")
    command.add_argument("--view", choices=("raw", "decision", "play"), default="raw")
    command.add_argument("--full-context", action="store_true", help="include deck, relics and map even when unchanged")
    command = commands.add_parser("result")
    command.add_argument("directory", type=Path)
    command.add_argument("request_id")
    command.add_argument("--view", choices=("raw", "decision", "play"), default="raw")
    command.add_argument("--full-context", action="store_true", help="recover complete public context without observing the game")
    args = parser.parse_args(argv)
    try:
        if args.operation in {"start", "serve"} and args.max_plans < 1:
            raise ValueError("max-plans must be positive")
        if args.operation == "start":
            directory = PROJECT / "artifacts" / "operator-sessions" / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
            directory.mkdir(parents=True)
            with (directory / "worker.log").open("w", encoding="utf-8") as output:
                child = subprocess.Popen(
                    [str(REAL_PYTHON), str(Path(__file__).resolve()), "serve", str(directory), "--max-plans", str(args.max_plans)],
                    cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                    creationflags=(
                        getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        | getattr(subprocess, "DETACHED_PROCESS", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    ),
                )
            deadline = time.monotonic() + 10
            while not (directory / "ready.json").is_file():
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"OPERATOR_START_FAILED: inspect {directory / 'worker.log'}")
                time.sleep(0.05)
            result = {"ok": True, "session_directory": str(directory), "max_plans": args.max_plans, "control": "observing"}
        elif args.operation == "serve":
            serve(args.directory.resolve(), McpSession, max_plans=args.max_plans)
            return 0
        elif args.operation == "request":
            if args.file:
                payload = read_document(args.file)
            else:
                raw = sys.stdin.buffer.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("REQUEST_TOO_LARGE")
                payload = strict_json_loads(raw.decode("utf-8-sig"))
            result = request(args.directory.resolve(), payload)
        else:
            result = wait_result(args.directory.resolve(), args.request_id)
        if args.operation in {"request", "result"} and args.view in {"decision", "play"}:
            renderer = play_response if args.view == "play" else decision_response
            result = renderer(args.directory.resolve(), result, full_context=args.full_context)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
        if result.get("view_error"):
            return 2
        return 0 if result.get("ok") else 1
    except (ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), flush=True)
        return 2


def main(argv: list[str]) -> int:
    if argv and argv[0] in {"start", "serve", "request", "result"}:
        return operator_main(argv)
    if not argv:
        print(__doc__)
        return 2
    session = McpSession()
    try:
        for command in argv:
            if command == "status":
                print(brief(session.call("sts_status")))
            elif command == "observe":
                print(brief(session.observe()))
            elif command == "take_control":
                print(brief(session.call("sts_take_control")))
            elif command == "pause":
                print(brief(session.call("sts_pause")))
            elif command == "release":
                print(brief(session.call("sts_release")))
            elif command.startswith("submit:"):
                action_ids = [item for item in command[len("submit:"):].split(",") if item]
                print(brief(session.submit(action_ids)))
            else:
                print(f"unknown command: {command}")
                return 2
    except RuntimeError as exc:
        print(f"FAILED: {exc}")
        return 1
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main(sys.argv[1:]))
