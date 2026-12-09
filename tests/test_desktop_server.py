from contextlib import contextmanager
from copy import deepcopy
from html.parser import HTMLParser
import http.client
import json
from pathlib import Path
import threading

import pytest

from sts_harness.desktop_server import ASSETS, create_server
from sts_harness.desktop_state import DEFAULT_LIMITS, DesktopConflict, DesktopState


@contextmanager
def live_server(tmp_path):
    release, started = threading.Event(), threading.Event()
    launches = []
    def runner(project, seed, limits, control, **gameplay):
        launches.append((seed, limits, control, gameplay))
        control.emit('state', observation={'run': {'current_hp': 74}}, native_actions=0)
        started.set()
        release.wait(5)
        control.emit('worker_done')
    state = DesktopState(tmp_path, runner)
    server = create_server(state)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    thread.start()
    def request(path, body=None, headers=None, authenticated=True):
        client = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=2)
        defaults = {'X-Spire-Token': server.capability} if authenticated else {}
        if body is not None: defaults['Content-Type'] = 'application/json'
        client.request('POST' if body is not None else 'GET', path, json.dumps(body) if body is not None else None,
                       headers={**defaults, **(headers or {})})
        response = client.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        client.close()
        return result
    try:
        yield state, server, request, launches, started
    finally:
        state.close()
        release.set()
        if state.worker: state.worker.join(2)
        server.shutdown(); server.server_close(); thread.join(2)


def command(state, action, payload=None, request_id='request_0001'):
    return {'instance_id': state.instance_id, 'run_key': state.run_key, 'request_id': request_id,
            'action': action, 'payload': payload or {}}


def test_status_requires_capability_and_polling_never_starts_a_run(tmp_path):
    with live_server(tmp_path) as (state, server, request, launches, _):
        assert request('/api/state', authenticated=False)[0] == 403
        for _ in range(3):
            code, headers, body = request('/api/state')
            assert code == 200
            assert json.loads(body)['model_calls'] == 0
            assert server.capability.encode() not in body
        assert launches == [] and state.worker is None


@pytest.mark.parametrize('headers',[{'Origin':'https://untrusted.example'}, {'Host':'untrusted.example'}])
def test_cross_origin_or_host_cannot_control_even_with_token(tmp_path, headers):
    with live_server(tmp_path) as (state, _, request, launches, _):
        body=command(state,'start',{'seed':'AMIYA','limits':DEFAULT_LIMITS})
        assert request('/api/command',body,headers=headers)[0] == 403
        assert launches == []


def test_static_allowlist_and_csp(tmp_path):
    with live_server(tmp_path) as (_, _, request, _, _):
        for path in ASSETS:
            code, headers, body=request(path,authenticated=False)
            assert code == 200 and body
            assert "script-src 'self'" in headers['Content-Security-Policy']
            assert headers['X-Content-Type-Options'] == 'nosniff'
        assert request('/../model-backend.json')[0] == 404
        assert request('/src/sts_harness/model_driver.py')[0] == 404


def test_start_paused_idempotency_and_stale_run_rejection(tmp_path):
    with live_server(tmp_path) as (state, _, request, launches, started):
        body=command(state,'start',{'seed':'AMIYA','limits':DEFAULT_LIMITS})
        assert request('/api/command',body)[0] == 200
        assert started.wait(1)
        assert launches[0][2].paused
        assert request('/api/command',body)[0] == 200
        assert len(launches) == 1
        stale=command(state,'resume',request_id='request_0002');stale['run_key']='old_run'
        assert request('/api/command',stale)[0] == 409
        assert state.control.paused
        reused={**body,'action':'stop','payload':{}}
        assert request('/api/command',reused)[0] == 409


def test_character_and_ascension_are_forwarded_and_read_back(tmp_path):
    with live_server(tmp_path) as (state, _, request, launches, started):
        body = command(state, 'start', {'seed': 'SCOPE2026', 'limits': DEFAULT_LIMITS,
                                       'character_id': 'WATCHER', 'ascension': 20})
        assert request('/api/command', body)[0] == 200
        assert started.wait(1)
        assert launches[0][3] == {'character_id': 'WATCHER', 'ascension': 20}
        assert state.character_id == 'WATCHER' and state.ascension == 20
        assert state.control.paused


def test_discussion_pauses_and_duplicate_send_is_not_queued_twice(tmp_path):
    with live_server(tmp_path) as (state, _, request, _, started):
        request('/api/command',command(state,'start',{'seed':'AMIYA','limits':DEFAULT_LIMITS}))
        assert started.wait(1)
        request('/api/command',command(state,'resume',request_id='request_0002'))
        assert not state.control.paused
        chat=command(state,'chat',{'message':'先看看防御选择'},request_id='request_0003')
        assert request('/api/command',chat)[0] == 200
        assert request('/api/command',chat)[0] == 200
        assert state.control.paused and len(state.control.messages) == 1
        state.close()
        assert state.control.stopped and state.snapshot()['status'] == 'closing'


def test_only_explicit_commands_accepted_and_bad_limits_rejected(tmp_path):
    state=DesktopState(tmp_path)
    for limits in ({**DEFAULT_LIMITS,'model_calls':True},{**DEFAULT_LIMITS,'seconds':0}):
        with pytest.raises(ValueError):
            state.command(command(state,'start',{'seed':'AMIYA','limits':limits}))
    assert state.worker is None
    with pytest.raises(DesktopConflict):
        state.command(command(state,'native_command',{'command':'play 1'}))


def test_cursor_preserves_literal_model_text_without_exposing_prompts(tmp_path):
    state=DesktopState(tmp_path)
    state.emit({'kind':'audit','row':{'event':'model_request','prompt':{'secret_test':'private'},'call_index':1}})
    state.emit({'kind':'audit','row':{'event':'model_response','text':json.dumps({'reply':'<script>bad()</script>'}),
                                   'usage':{'total':5},'wall_ms':10}})
    snapshot=state.snapshot()
    assert snapshot['entries'][0]['text'] == '<script>bad()</script>'
    assert 'private' not in json.dumps(snapshot)
    assert state.snapshot(snapshot['cursor'])['entries'] == []


def test_html_ids_are_unique_and_dynamic_client_uses_no_html_evaluation():
    root=Path(__file__).resolve().parents[1]/'src/sts_harness/desktop_web'
    class Parser(HTMLParser):
        def __init__(self): super().__init__();self.ids=[];self.refs=[]
        def handle_starttag(self,tag,attrs):
            attr=dict(attrs)
            if 'id' in attr:self.ids.append(attr['id'])
            for key in ('for','aria-controls'):
                if key in attr:self.refs.append(attr[key])
    parser=Parser();parser.feed((root/'index.html').read_text(encoding='utf-8'))
    assert len(parser.ids)==len(set(parser.ids))
    assert set(parser.refs)<=set(parser.ids)
    client=(root/'app.mjs').read_text(encoding='utf-8')
    assert '.innerHTML' not in client and 'eval(' not in client
