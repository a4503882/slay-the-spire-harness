from __future__ import annotations

import pytest

from sts_harness.model_backend import DEFAULT_MODEL, ModelFailure
from sts_harness.opencode_backend import isolated_environment, parse_turn, validate_agent_step_limit


def document():
    return {"info": {"providerID": "opencode-go", "modelID": "deepseek-v4-flash",
                     "sessionID": "ses_test", "role": "assistant", "finish": "stop"},
            "parts": [{"type": "reasoning", "text": "private"}, {"type": "text", "text": "visible"}]}


def test_parse_only_visible_text_and_unknown_usage():
    result = parse_turn(document(), DEFAULT_MODEL, "ses_test", 15)
    assert result.text == "visible"
    assert all(v is None for v in result.usage.values())
    assert result.wall_ms == 15


@pytest.mark.parametrize("field,value,error", [
    ("modelID", "deepseek-v4-pro", "MODEL_MISMATCH"),
    ("sessionID", "ses_old", "SESSION_MISMATCH"),
    ("finish", "length", "INCOMPLETE_RESPONSE"),
    ("error", {"message": "credential-secret"}, "PROVIDER_ERROR"),
])
def test_provider_identity_and_completion(field, value, error):
    d = document()
    d["info"][field] = value
    with pytest.raises(ModelFailure, match=error) as exc:
        parse_turn(d, DEFAULT_MODEL, "ses_test", 0)
    assert "credential-secret" not in str(exc.value)


def test_tool_part_is_a_hard_failure():
    d = document()
    d["parts"].append({"type": "tool", "tool": "read"})
    with pytest.raises(ModelFailure, match="TOOL_CALL_FORBIDDEN"):
        parse_turn(d, DEFAULT_MODEL, "ses_test", 0)


def test_isolation_drops_inherited_config_and_permissions(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_CONFIG", "private.json")
    monkeypatch.setenv("OPENCODE_PERMISSION", '{"*":"allow"}')
    monkeypatch.setenv("OPENCODE_AUTO", "1")
    env = isolated_environment(tmp_path, DEFAULT_MODEL, "test-password")
    assert "OPENCODE_CONFIG" not in env and "OPENCODE_PERMISSION" not in env and "OPENCODE_AUTO" not in env
    assert env["XDG_CONFIG_HOME"] == str(tmp_path / "config")
    assert env["OPENCODE_SERVER_PASSWORD"] == "test-password"


@pytest.mark.parametrize("player", [{"steps": 1}, {"steps": 32}, {"maxSteps": 1}])
def test_effective_agent_cannot_inject_loop_limit_summary(player):
    with pytest.raises(ModelFailure, match="AGENT_STEP_LIMIT_FORBIDDEN"):
        validate_agent_step_limit(player)


def test_agent_without_loop_limit_is_allowed():
    validate_agent_step_limit({})
    validate_agent_step_limit({"steps": None})
