from __future__ import annotations

from copy import deepcopy
import time

from .observation import StateNormalizer
from .rpc_protocol import RpcFailure
from .runtime import H1Runtime


class LiveRuntime(H1Runtime):
    """Observe a user-owned native process; no reset, quit or save manipulation."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._reset_called = True
        self._episode_started_monotonic = time.monotonic()
        self._max_episode_seconds = 7 * 24 * 3600
        self._max_episode_decisions = 1_000_000
        self._metrics.configure(seed="LIVE_NOT_A_BENCHMARK", policy_mode="human_supervised")
        self._live_step = False
        self._was_in_game = False
        self._live_run_number = 0

    def ingest_bridge_document(self, document: dict) -> None:
        with self._condition:
            previous = self._snapshot
            if isinstance(document, dict) and "in_game" in document:
                in_game = document.get("in_game") is True
                if in_game and not self._was_in_game:
                    self._live_run_number += 1
                    self._normalizer = StateNormalizer(self.episode_id, self.native_session_id)
                    self._normalizer.identities.run_id = f"run_live_{self.native_session_id}_{self._live_run_number}"
                self._was_in_game = in_game
            super().ingest_bridge_document(document)
            if self._snapshot is not None and self._snapshot is not previous and not self._live_step and self._episode_failure is None:
                self._record_transition(previous=previous, current=self._snapshot, submitted_batch=None,
                                        action_results=[], events=[{"type": "live_observation", "non_benchmark": True}])

    def step(self, params: dict) -> dict:
        # Synchronize external publication with native step ownership. Parent
        # step still verifies exact state identity and the native post-state.
        with self._condition:
            if self._live_step:
                raise RpcFailure(-32030, "LIVE_ACTION_IN_PROGRESS")
            self._live_step = True
        try:
            return super().step(params)
        finally:
            with self._condition:
                self._live_step = False

    def dispatch(self, method: str, params: dict):
        if method in {"env.reset", "env.close", "quit"}:
            raise RpcFailure(-32031, "LIVE_GAME_LIFECYCLE_IS_USER_OWNED")
        result = super().dispatch(method, params)
        if method == "capabilities":
            result = deepcopy(result)
            result["mode"] = "live"
            result["normal_save_progress"] = True
            result["methods"] = [m for m in result["methods"] if m not in {"env.reset", "env.close", "quit"}]
        return result
