from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Any

DEFAULT_MODEL = "opencode-go/deepseek-v4-flash"


class ModelFailure(RuntimeError):
    """Stable, non-secret controller/backend failure code."""


@dataclass(frozen=True)
class ModelTurn:
    session_id: str
    model: str
    text: str
    usage: dict[str, int | None]
    wall_ms: int


class ModelBackend(Protocol):
    model: str

    def new_session(self) -> str: ...

    def turn(self, session_id: str, prompt: dict[str, Any], timeout: float) -> ModelTurn: ...

    def close_session(self, session_id: str) -> None: ...
