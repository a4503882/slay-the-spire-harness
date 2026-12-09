from __future__ import annotations

from typing import Any

USAGE_FIELDS = ("input", "output", "reasoning", "cache_read", "cache_write", "total")


class ModelUsage:
    """Add reported categories independently; never infer or double-sum total."""

    def __init__(self):
        self.responses = 0
        self.sums = {key: 0 for key in USAGE_FIELDS}
        self.reported = {key: 0 for key in USAGE_FIELDS}
        self.wall_ms = 0

    def add(self, usage: dict[str, Any], wall_ms: int) -> None:
        if type(wall_ms) is not int or wall_ms < 0:
            raise ValueError("invalid model wall latency")
        self.responses += 1
        self.wall_ms += wall_ms
        for key in USAGE_FIELDS:
            value = usage.get(key)
            if value is None:
                continue
            if type(value) is not int or value < 0:
                raise ValueError("invalid model usage")
            self.sums[key] += value
            self.reported[key] += 1

    def document(self) -> dict:
        return {"responses": self.responses, "provider_wall_ms": self.wall_ms,
                "tokens": {key: self.sums[key] if self.responses and self.reported[key] == self.responses else None
                           for key in USAGE_FIELDS},
                "reported_responses": self.reported.copy()}
