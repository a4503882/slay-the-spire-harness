from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from .model_backend import ModelFailure


class DecisionCancelled(ModelFailure):
    pass


class InteractiveControl:
    """Thread-safe operator gate, bound to exactly one launcher/run instance."""

    def __init__(self, event_sink: Callable[[dict], None] | None = None):
        self.condition = threading.Condition()
        self.paused = True
        self.stopped = False
        self.generation = 0
        self.native_in_flight = False
        self.messages: deque[str] = deque()
        self.event_sink = event_sink or (lambda _: None)

    def emit(self, kind: str, **fields) -> None:
        self.event_sink({"kind": kind, **fields})

    def pause(self) -> None:
        with self.condition:
            self.paused = True
            self.generation += 1
            self.condition.notify_all()
            in_flight = self.native_in_flight
        self.emit("phase", text="暂停已请求；当前游戏动作确认后暂停" if in_flight else "已阻止后续动作；等待当前请求结束")

    def resume(self) -> None:
        with self.condition:
            if self.stopped:
                return
            self.paused = False
            self.condition.notify_all()
        self.emit("phase", text="继续自动决策")

    def send_chat(self, message: str) -> None:
        if not isinstance(message, str) or not message.strip() or len(message.encode("utf-8")) > 8192:
            raise ValueError("消息应为 1–8192 字节的文本")
        with self.condition:
            if self.stopped:
                raise ValueError("本局已经结束")
            if len(self.messages) >= 8:
                raise ValueError("等待中的消息较多，请先等模型回复")
            self.paused = True
            self.generation += 1
            self.messages.append(message.strip())
            self.condition.notify_all()
        self.emit("user", text=message.strip())

    def stop(self) -> None:
        with self.condition:
            self.stopped = True
            self.paused = True
            self.generation += 1
            self.condition.notify_all()
        self.emit("phase", text="正在结束本局；等待当前请求安全收尾")

    def current(self, generation: int) -> bool:
        with self.condition:
            return not self.stopped and not self.paused and generation == self.generation

    def next_work(self, deadline: float) -> tuple[str, int, str | None]:
        with self.condition:
            while True:
                if self.stopped:
                    raise ModelFailure("OPERATOR_STOPPED")
                if time.monotonic() >= deadline:
                    raise ModelFailure("MODEL_EPISODE_TIME_LIMIT")
                if self.messages:
                    return "chat", self.generation, self.messages.popleft()
                if not self.paused:
                    return "auto", self.generation, None
                self.emit("phase", text="已暂停，可以与模型讨论；继续后重新决策")
                self.condition.wait(timeout=max(0.01, deadline - time.monotonic()))

    def begin_native(self, generation: int) -> bool:
        with self.condition:
            if not self.current(generation):
                return False
            self.native_in_flight = True
            return True

    def end_native(self) -> None:
        with self.condition:
            self.native_in_flight = False
            self.condition.notify_all()
