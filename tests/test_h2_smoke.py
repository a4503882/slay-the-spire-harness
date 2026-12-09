import json

import pytest

from sts_harness.h2_cli import smoke_session
from sts_harness.model_backend import DEFAULT_MODEL, ModelFailure, ModelTurn


class FakeBackend:
    def __init__(self, fail_second=False):
        self.sessions = []
        self.fail_second = fail_second

    def turn(self, session, prompt, timeout):
        self.sessions.append(session)
        text = ("CRITICAL - MAXIMUM STEPS REACHED" if self.fail_second and len(self.sessions) == 2
                else json.dumps(prompt["response"]))
        return ModelTurn(session, DEFAULT_MODEL, text, {"input": None}, 1)


def test_smoke_uses_three_json_turns_in_same_session():
    backend = FakeBackend()
    result = {}
    smoke_session(backend, "ses_same", result)
    assert backend.sessions == ["ses_same"] * 3
    assert [t["turn"] for t in result["smoke_turns"]] == [1, 2, 3]


def test_smoke_catches_summary_after_first_valid_reply_without_retry():
    backend = FakeBackend(fail_second=True)
    result = {}
    with pytest.raises(ModelFailure, match="SMOKE_REPLY_NOT_JSON"):
        smoke_session(backend, "ses_same", result)
    assert backend.sessions == ["ses_same"] * 2
    assert len(result["smoke_turns"]) == 2
    assert "MAXIMUM STEPS" in result["smoke_turns"][-1]["reply"]
