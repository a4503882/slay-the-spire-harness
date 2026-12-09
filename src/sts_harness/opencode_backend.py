from __future__ import annotations

import base64
import fnmatch
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .model_backend import DEFAULT_MODEL, ModelFailure, ModelTurn

AGENT = "sts-player"
SYSTEM = (
    "You play Slay the Spire using only the supplied player-visible JSON. "
    "You have no tools. Never access files, commands or external data. "
    "Return only the requested JSON response, with a short visible rationale. "
    "Do not output private reasoning. Follow the current game's legal actions. "
    "Write visible explanations in concise natural Chinese."
)


def opencode_command() -> str:
    binary = Path(os.environ.get("APPDATA", "")) / "npm/node_modules/opencode-ai/bin/opencode.exe"
    if binary.is_file():
        return str(binary)
    binary_name = shutil.which("opencode.exe") or shutil.which("opencode")
    if not binary_name:
        raise ModelFailure("OPENCODE_NOT_FOUND")
    return binary_name


def policy_config(model: str) -> dict[str, Any]:
    # `steps` is an agent-loop limit, not a provider-call budget. At the limit
    # OpenCode injects a summary instruction that overrides decision JSON.
    # Keep it unset; ModelController owns call/action/time budgets.
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": model, "small_model": model,
        "enabled_providers": [model.split("/", 1)[0]],
        "default_agent": AGENT, "permission": {"*": "deny"},
        "agent": {AGENT: {"mode": "primary", "prompt": SYSTEM,
                           "permission": {"*": "deny"}}},
        "instructions": [], "mcp": {}, "plugin": [], "share": "disabled",
        "autoupdate": False, "snapshot": False,
        "compaction": {"auto": False, "prune": False},
    }


def validate_agent_step_limit(player: dict[str, Any]) -> None:
    if any(player.get(key) is not None for key in ("steps", "maxSteps")):
        raise ModelFailure("OPENCODE_AGENT_STEP_LIMIT_FORBIDDEN")


def isolated_environment(root: Path, model: str, password: str) -> dict[str, str]:
    env = os.environ.copy()
    # Remove inherited overrides, including permissive run switches. Keep the
    # normal auth data location so no credentials need copying or serialization.
    for key in list(env):
        if key.startswith("OPENCODE_"):
            del env[key]
    env.update({
        "XDG_CONFIG_HOME": str(root / "config"),
        "OPENCODE_CONFIG_DIR": str(root / "config/opencode"),
        "OPENCODE_CONFIG_CONTENT": json.dumps(policy_config(model)),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_SERVER_USERNAME": "sts-harness",
        "OPENCODE_SERVER_PASSWORD": password,
    })
    return env


def parse_turn(document: dict[str, Any], model: str, session_id: str, wall_ms: int) -> ModelTurn:
    info = document.get("info", {})
    if info.get("error"):
        # Provider errors may include request details. Never copy them to prompts.
        raise ModelFailure("PROVIDER_ERROR")
    if f"{info.get('providerID')}/{info.get('modelID')}" != model:
        raise ModelFailure("PROVIDER_MODEL_MISMATCH")
    if info.get("sessionID") != session_id or info.get("role") != "assistant":
        raise ModelFailure("PROVIDER_SESSION_MISMATCH")
    parts = document.get("parts", [])
    if any(p.get("type") == "tool" for p in parts):
        raise ModelFailure("PROVIDER_TOOL_CALL_FORBIDDEN")
    if info.get("finish") not in {"stop", "end_turn"}:
        raise ModelFailure("PROVIDER_INCOMPLETE_RESPONSE")
    text = "".join(p.get("text", "") for p in parts if p.get("type") == "text")
    if len(text.encode("utf-8")) > 65536:
        raise ModelFailure("PROVIDER_RESPONSE_TOO_LARGE")
    tokens = info.get("tokens") or {}
    cache = tokens.get("cache") or {}
    usage = {"input": tokens.get("input"), "output": tokens.get("output"),
             "reasoning": tokens.get("reasoning"), "total": tokens.get("total"),
             "cache_read": cache.get("read"), "cache_write": cache.get("write")}
    for value in usage.values():
        if value is not None and (type(value) is not int or value < 0):
            raise ModelFailure("PROVIDER_USAGE_INVALID")
    return ModelTurn(session_id, model, text, usage, wall_ms)


class OpenCodeBackend:
    """Owns one isolated OpenCode 1.x process; never attaches to shared services."""

    def __init__(self, model: str = DEFAULT_MODEL):
        if model != DEFAULT_MODEL:
            raise ModelFailure("H2B_MODEL_NOT_CONFIGURED")
        self.model = model
        self.root = Path(tempfile.mkdtemp(prefix="sts-model-"))
        (self.root / "config/opencode").mkdir(parents=True)
        self.process: subprocess.Popen | None = None
        self.sessions: set[str] = set()
        self.url = ""
        self.password = secrets.token_urlsafe(32)
        self.evidence: dict[str, Any] = {}
        self.tool_ids: list[str] = []
        self._log = None

    def _api(self, method: str, path: str, body: Any = None, timeout: float = 15) -> Any:
        auth = base64.b64encode(f"sts-harness:{self.password}".encode()).decode()
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
            method=method,
        )
        try:
            # Never send loopback credentials through an inherited HTTP proxy.
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout) as response:
                data = response.read(4 * 1024 * 1024 + 1)
                if len(data) > 4 * 1024 * 1024:
                    raise ModelFailure("PROVIDER_DOCUMENT_TOO_LARGE")
                return json.loads(data) if data else None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise ModelFailure("OPENCODE_HTTP_FAILED") from exc

    def start(self) -> dict[str, Any]:
        import re

        if self.process is not None:
            raise ModelFailure("OPENCODE_ALREADY_STARTED")
        log_path = self.root / "server.log"
        self._log = log_path.open("wb")
        try:
            self.process = subprocess.Popen(
                [opencode_command(), "serve", "--pure", "--hostname", "127.0.0.1", "--port", "0"],
                cwd=self.root, env=isolated_environment(self.root, self.model, self.password),
                stdin=subprocess.DEVNULL, stdout=self._log, stderr=self._log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                match = re.search(r"http://127\.0\.0\.1:\d+", log_path.read_text(errors="replace"))
                if match:
                    self.url = match.group()
                    break
                if self.process.poll() is not None:
                    raise ModelFailure("OPENCODE_START_FAILED")
                time.sleep(0.1)
            if not self.url:
                raise ModelFailure("OPENCODE_START_TIMEOUT")
            health = self._api("GET", "/global/health")
            config = self._api("GET", "/config")
            if (config.get("permission") != {"*": "deny"}
                    or config.get("mcp") not in ({}, None)
                    or config.get("plugin") not in ([], None)
                    or config.get("instructions") not in ([], None)
                    or config.get("share") != "disabled"
                    or config.get("compaction", {}).get("auto") is not False):
                raise ModelFailure("OPENCODE_ISOLATION_CONFIG_MISMATCH")
            agents = self._api("GET", "/agent")
            player = next((a for a in agents if a.get("name") == AGENT), None)
            self.tool_ids = self._api("GET", "/experimental/tool/ids")
            # OpenCode evaluates last matching permission. Built-in rules are
            # retained before our wildcard deny; external_directory alone is
            # not a tool and cannot override a denied read/bash capability.
            def denied(tool: str) -> bool:
                rules = [p for p in (player or {}).get("permission", [])
                         if fnmatch.fnmatchcase(tool, p.get("permission", ""))]
                return bool(rules) and rules[-1].get("action") == "deny" and rules[-1].get("pattern") == "*"

            if not player or not self.tool_ids or not all(denied(t) for t in self.tool_ids):
                raise ModelFailure("OPENCODE_AGENT_PERMISSION_MISMATCH")
            validate_agent_step_limit(player)
            catalog = self._api("GET", "/provider")
            provider, model_id = self.model.split("/", 1)
            row = next((p for p in catalog["all"] if p.get("id") == provider), {})
            if model_id not in row.get("models", {}) or provider not in catalog.get("connected", []):
                raise ModelFailure("EXACT_MODEL_NOT_CONNECTED")
            self.evidence = {"backend": "opencode-v1", "version": health.get("version"),
                             "model": self.model, "catalog_present": True, "connected": True,
                             "tools_denied": True, "isolated_config": True, "plugins_disabled": True,
                             "agent_step_limit_unset": True}
            return self.evidence.copy()
        except BaseException:
            self.close()
            raise

    def new_session(self) -> str:
        result = self._api("POST", "/session", {"title": "STS H2 player",
                            "permission": [{"permission": "*", "pattern": "*", "action": "deny"}]})
        session_id = result["id"]
        self.sessions.add(session_id)
        if result.get("permission") != [{"permission": "*", "pattern": "*", "action": "deny"}]:
            self.close_session(session_id)
            raise ModelFailure("OPENCODE_SESSION_PERMISSION_MISMATCH")
        return session_id

    def turn(self, session_id: str, prompt: dict[str, Any], timeout: float = 180) -> ModelTurn:
        if session_id not in self.sessions:
            raise ModelFailure("UNKNOWN_MODEL_SESSION")
        provider, model_id = self.model.split("/", 1)
        start = time.monotonic()
        try:
            result = self._api("POST", f"/session/{session_id}/message", {
                "model": {"providerID": provider, "modelID": model_id}, "agent": AGENT,
                "tools": {tool: False for tool in self.tool_ids},
                "system": SYSTEM, "parts": [{"type": "text", "text": json.dumps(prompt, ensure_ascii=False)}],
            }, timeout=timeout)
            return parse_turn(result, self.model, session_id, round((time.monotonic() - start) * 1000))
        except BaseException:
            self.close_session(session_id)
            raise

    def close_session(self, session_id: str) -> None:
        if session_id in self.sessions:
            try:
                self._api("POST", f"/session/{session_id}/abort", timeout=5)
            finally:
                self.sessions.discard(session_id)

    def close(self) -> None:
        try:
            for session in list(self.sessions):
                self.close_session(session)
        finally:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            if self._log:
                self._log.close()
            # Keep owned logs/config for diagnosis; no broad temp cleanup.

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.close()
