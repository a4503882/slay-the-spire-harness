import json
import time
from copy import deepcopy

import pytest

from sts_harness.gui import display_reply, state_text
from sts_harness.interactive_control import InteractiveControl
from sts_harness.model_backend import ModelFailure
from sts_harness.model_controller import build_chat_prompt, parse_chat_response
from test_h2c_full_run import MEMORY
from test_model_controller import controller, reseal, response
from test_scripted_baseline import initial_transition


def test_pause_gates_new_actions_and_never_revives_old_generation():
    gate = InteractiveControl()
    assert gate.paused
    gate.resume()
    _, generation, _ = gate.next_work(time.monotonic() + 1)
    assert gate.begin_native(generation)
    gate.pause()
    assert gate.native_in_flight and not gate.begin_native(generation)
    gate.end_native()
    gate.resume()
    assert not gate.begin_native(generation)
    _, new_generation, _ = gate.next_work(time.monotonic() + 1)
    assert gate.begin_native(new_generation)


def test_chat_queue_pauses_and_is_processed_before_resumed_autoplay():
    gate = InteractiveControl()
    gate.resume()
    gate.send_chat("先看一下手牌")
    assert gate.paused
    gate.resume()
    kind, _, message = gate.next_work(time.monotonic() + 1)
    assert (kind, message) == ("chat", "先看一下手牌")
    assert gate.next_work(time.monotonic() + 1)[0] == "auto"


def test_stop_wins_over_queued_chat_and_resume():
    gate = InteractiveControl()
    gate.send_chat("hello")
    gate.stop()
    gate.resume()
    with pytest.raises(ModelFailure, match="OPERATOR_STOPPED"):
        gate.next_work(time.monotonic() + 1)


def test_pause_time_is_part_of_wall_budget():
    with pytest.raises(ModelFailure, match="TIME_LIMIT"):
        InteractiveControl().next_work(time.monotonic() - 1)


def test_chat_response_with_actions_is_rejected():
    prompt = build_chat_prompt(initial_transition(), "讨论策略", None)
    response = {"schema_version": "sts-model-chat-response.v1", "request_id": prompt["request_id"],
                "expected_observation_hash": prompt["expected_observation_hash"], "reply": "好的", "run_memory": None,
                "actions": ["play"]}
    with pytest.raises(ModelFailure, match="ACTION_FORBIDDEN"):
        parse_chat_response(json.dumps(response), prompt)


@pytest.mark.parametrize("change", ["room", "act", "run"])
def test_memory_survives_rooms_and_acts_but_not_new_native_run(tmp_path, change):
    c, backend = controller(tmp_path)
    t = initial_transition()
    backend.answer = lambda p: json.dumps({**response(p), "run_memory": MEMORY})
    c.next_action(t, lambda: t)
    after = deepcopy(t)
    if change == "room": after["observation"]["room_id"] = "next_room"
    elif change == "act": after["observation"]["run"]["act"] = 2
    else: after["observation"]["run_id"] = "next_run"
    after = reseal(after)
    backend.answer = lambda p: json.dumps(response(p))
    c.next_action(after, lambda: after)
    prompt = backend.calls[-1][1]
    assert prompt["state"]["mode"] == "baseline"
    assert prompt["run_memory"] == (None if change == "run" else MEMORY)
    assert len(backend.created) == 2 and backend.closed == ["ses_0"]


def test_gui_rendering_is_text_only_and_passive():
    assert display_reply({"text": '{"reply":"<script>run()</script>"}'}) == "<script>run()</script>"
    t = initial_transition()
    before = deepcopy(t)
    assert "手牌" in state_text(t["observation"])
    assert t == before
