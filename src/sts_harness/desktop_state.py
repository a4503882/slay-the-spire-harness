from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from copy import deepcopy
from pathlib import Path
from typing import Callable

from .canonical import sha256_document
from .gameplay_scope import supported_observation, supported_run
from .gui_runtime import display_reply, run_gui_episode
from .interactive_control import InteractiveControl
from .model_backend import DEFAULT_MODEL
from .model_usage import ModelUsage

DEFAULT_LIMITS = {"model_calls": 256, "native_actions": 2000, "seconds": 7200}


class DesktopConflict(ValueError):
    pass


class DesktopState:
    def __init__(self, project: Path, runner: Callable = run_gui_episode):
        self.project, self.runner = project, runner
        self.lock = threading.RLock()
        self.command_lock = threading.Lock()
        self.instance_id = uuid.uuid4().hex
        self.run_key = None
        self.control: InteractiveControl | None = None
        self.worker: threading.Thread | None = None
        self.closing = False
        self.entries = deque(maxlen=2000)
        self.sequence = self.revision = 0
        self.requests: dict[str, tuple[str, dict]] = {}
        self.live_link = None
        self._reset()

    def _reset(self):
        self.observation = None
        self.phase = "准备开始一场新的冒险"
        self.busy = False
        self.started_at = self.request_started = None
        self.finished_at = None
        self.history_truncated = False
        self.run_path = ""
        self.model_calls = self.native_actions = 0
        self.usage = ModelUsage()
        self.result = None
        self.seed = "AMIYA20260904"
        self.character_id, self.ascension = "IRONCLAD", 0
        self.limits = DEFAULT_LIMITS.copy()

    def _entry(self, kind: str, text: str, **metadata):
        if len(self.entries) == self.entries.maxlen:
            self.history_truncated = True
        self.sequence += 1
        self.entries.append({"id": self.sequence, "kind": kind, "text": str(text),
                             "time": time.strftime("%H:%M"), **metadata})

    def emit(self, event: dict):
        with self.lock:
            kind = event["kind"]
            if kind == "phase":
                self.phase = event["text"]
            elif kind == "run":
                self.run_path = event["path"]
            elif kind == "user":
                self._entry("user", event["text"])
            elif kind == "state":
                if self.live_link:
                    old_run = (self.observation or {}).get("run_id") if (self.observation or {}).get("run") else None
                    new_run = event["observation"].get("run_id") if event["observation"].get("run") else None
                    if old_run != new_run:
                        self.run_key = uuid.uuid4().hex
                self.observation = deepcopy(event["observation"])
                self.native_actions = event["native_actions"]
            elif kind == "audit":
                row = event["row"]
                audit = row["event"]
                if audit in {"model_request", "chat_request"}:
                    self.busy = True
                    self.request_started = time.monotonic()
                    self.model_calls += 1
                    self.phase = "正在回复你的消息" if audit == "chat_request" else "正在思考下一步"
                elif audit in {"model_response", "chat_response"}:
                    self.busy = False
                    self.request_started = None
                    self.usage.add(row["usage"], row["wall_ms"])
                    self._entry("assistant", display_reply(row), mode="chat" if audit == "chat_response" else "decision",
                                usage=deepcopy(row["usage"]), wall_ms=row["wall_ms"])
                elif audit == "native_step":
                    results = row.get("action_results", [])
                    verified = bool(results) and all(r.get("verified") is True for r in results)
                    action = row["action"]
                    self._entry("action", action.get("label") or action["type"], verified=verified,
                                action_type=action["type"], transition=row["after_transition"])
                elif audit == "decision_cancelled":
                    self._entry("notice", "原计划已作废。继续后，模型会根据当前状态重新决策。")
                elif audit == "format_repair":
                    self._entry("notice", "返回格式有误，正在进行一次格式修复。")
            elif kind == "finished":
                self.busy = False
                report = event["report"]
                driver = report.get("driver") or {}
                verification = event.get("verification") or {}
                self.result = {"status": report["status"], "episode_status": driver.get("episode_status"),
                               "outcome": driver.get("outcome"), "valid": verification.get("valid"),
                               "error": driver.get("error") or report.get("launch_error"),
                               "guard_unchanged": (report.get("normal_guard") or {}).get("unchanged")}
                if driver.get("episode_status") == "stopped":
                    self.phase = "本局已由 Master 结束"
                elif verification.get("valid") is True:
                    self.phase = "本局已结束，独立验证通过"
                else:
                    self.phase = "本局已停止，请查看运行结果"
                self._entry("result", self.phase, result=deepcopy(self.result))
            elif kind == "error":
                self.busy = False
                self.phase = "运行遇到问题"
                self._entry("error", event["text"])
            elif kind == "worker_done":
                self.busy = False
                self.finished_at = time.monotonic()
            self.revision += 1

    def active(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def snapshot(self, after: int = 0) -> dict:
        # Never hold the state lock while acquiring the control lock: worker
        # phase notifications are emitted while the control condition is held.
        control = self.control
        if control:
            with control.condition:
                paused, stopped, in_flight = control.paused, control.stopped, control.native_in_flight
                queued = len(control.messages)
        else:
            paused, stopped, in_flight, queued = True, False, False, 0
        with self.lock:
            active = self.active()
            ready = active and self.observation is not None and not stopped and not self.closing
            if self.live_link:
                run = (self.observation or {}).get("run") or {}
                ready = ready and supported_observation(self.observation) and self.observation.get("ready_for_action") is True
            status = ("closing" if self.closing else "stopping" if active and stopped else
                      "starting" if active and self.observation is None else
                      "pausing" if active and paused and (self.busy or in_flight) else
                      "paused" if active and paused else "thinking" if active and self.busy else
                      "playing" if active else "finished" if self.result else "idle")
            return {"instance_id": self.instance_id, "run_key": self.run_key, "revision": self.revision,
                    "cursor": self.sequence, "history_start": self.entries[0]["id"] if self.entries else 0,
                    "history_truncated": self.history_truncated,
                    "entries": deepcopy([e for e in self.entries if e["id"] > after]),
                    "active": active, "ready": ready, "status": status, "paused": paused, "busy": self.busy,
                    "phase": "正在结束当前请求并清理本局，完成后窗口会关闭" if self.closing else self.phase,
                    "queued_messages": queued, "model": DEFAULT_MODEL, "policy_mode": "human_supervised",
                    "runtime_mode": "steam_live" if self.live_link else "isolated",
                    "observation": deepcopy(self.observation), "model_calls": self.model_calls,
                    "native_actions": self.native_actions, "usage": self.usage.document(),
                    "limits": self.limits.copy(), "seed": self.seed, "run_path": self.run_path,
                    "character_id": self.character_id, "ascension": self.ascension,
                    "result": deepcopy(self.result),
                    "elapsed_seconds": round((self.finished_at or time.monotonic()) - self.started_at) if self.started_at else 0,
                    "request_seconds": round(time.monotonic() - self.request_started) if self.request_started and self.busy else None}

    def command(self, body: dict) -> dict:
        with self.command_lock:
            if not isinstance(body, dict) or set(body) != {"instance_id", "run_key", "request_id", "action", "payload"}:
                raise ValueError("请求格式不正确")
            request_id = body["request_id"]
            if not isinstance(request_id, str) or not 8 <= len(request_id) <= 80:
                raise ValueError("请求标识不正确")
            digest = sha256_document(body)
            if request_id in self.requests:
                recorded_digest, response = self.requests[request_id]
                if recorded_digest != digest:
                    raise DesktopConflict("同一请求标识不能用于不同操作")
                return response.copy()
            if body["instance_id"] != self.instance_id or body["run_key"] != self.run_key:
                raise DesktopConflict("运行已变化，请等待界面刷新后再操作")
            if self.closing:
                raise DesktopConflict("窗口正在关闭")
            action, payload = body["action"], body["payload"]
            if not isinstance(payload, dict):
                raise ValueError("操作参数必须是对象")
            if action == "start":
                if self.live_link:
                    raise DesktopConflict("当前连接的是 Steam 游戏，请在游戏内开始或继续冒险")
                self._start(payload)
            else:
                if not self.active() or not self.control:
                    raise DesktopConflict("当前没有正在进行的游戏")
                if action == "chat":
                    if set(payload) != {"message"} or self.observation is None:
                        raise ValueError("请等待游戏准备好后发送消息")
                    self.control.send_chat(payload["message"])
                elif action in {"pause", "resume", "stop"} and payload == {}:
                    if action != "stop" and self.observation is None:
                        raise DesktopConflict("游戏尚在启动，请稍候")
                    {"pause": self.control.pause, "resume": self.control.resume,
                     "stop": self.control.pause if self.live_link else self.control.stop}[action]()
                    if action == "stop" and self.live_link:
                        self.control.emit("phase", text="已交还手动控制，游戏继续保持运行")
                else:
                    raise ValueError("不支持的操作")
            with self.lock:
                self.revision += 1
                response = {"ok": True, "run_key": self.run_key}
                self.requests[request_id] = (digest, response.copy())
            return response

    def _start(self, payload: dict):
        if self.active():
            raise DesktopConflict("当前游戏尚未结束")
        if not {"seed", "limits"} <= set(payload) or set(payload) - {"seed", "limits", "character_id", "ascension"}:
            raise ValueError("新局需要种子与预算")
        seed = payload["seed"]
        limits = payload["limits"]
        character_id, ascension = payload.get("character_id", "IRONCLAD"), payload.get("ascension", 0)
        if not supported_run({"character_id": character_id, "ascension": ascension}):
            raise ValueError("Choose a vanilla character and an integer ascension from 0 to 20")
        if not isinstance(seed, str) or not 1 <= len(seed) <= 64 or not seed.isascii() or not seed.isalnum():
            raise ValueError("种子应为 1–64 个英文字母或数字")
        if not isinstance(limits, dict) or set(limits) != set(DEFAULT_LIMITS):
            raise ValueError("预算格式不正确")
        for name, maximum in (("model_calls", 1024), ("native_actions", 10000), ("seconds", 14400)):
            if type(limits[name]) is not int or not 1 <= limits[name] <= maximum:
                raise ValueError(f"{name} 的范围为 1–{maximum}")
        with self.lock:
            self._reset()
            self.entries.clear()
            self.seed, self.limits = seed, limits.copy()
            self.character_id, self.ascension = character_id, ascension
            self.run_key = uuid.uuid4().hex
            self.started_at = time.monotonic()
            self.phase = "正在准备独立游戏"
            self.control = InteractiveControl(self.emit)
            self._entry("notice", "新局将从暂停状态开始。可以先讨论策略，再继续冒险。")
            self.worker = threading.Thread(target=self.runner, args=(self.project, seed,
                (limits["model_calls"], limits["native_actions"], limits["seconds"]), self.control),
                kwargs={"character_id": character_id, "ascension": ascension},
                name="sts-desktop-game", daemon=False)
            self.worker.start()

    def close(self):
        with self.command_lock:
            self.closing = True
            if self.control and self.active():
                self.control.stop()
            with self.lock:
                self.revision += 1

    def attach_live(self, link: dict) -> None:
        from .live_connection import make_live_runner
        with self.command_lock:
            if self.active() or self.closing or self.live_link:
                raise DesktopConflict("当前窗口不能替换正在进行的连接")
            with self.lock:
                self.live_link = deepcopy(link)
                self.run_key = uuid.uuid4().hex
                self.seed = "STEAM"
                self.started_at = time.monotonic()
                self.control = InteractiveControl(self.emit)
                self.phase = "正在连接 Steam 当前游戏"
                self._entry("notice", "已切换到 Steam 实时连接。游戏使用正常存档；默认只观察，点击继续才由模型接管。")
                self.worker = threading.Thread(target=make_live_runner(link), args=(self.project, "STEAM",
                    (self.limits["model_calls"], self.limits["native_actions"], self.limits["seconds"]), self.control),
                    name="sts-steam-live-gui", daemon=False)
                self.worker.start()
                self.revision += 1
