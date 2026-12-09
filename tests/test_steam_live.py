from copy import deepcopy
import json
from pathlib import Path

import pytest

from sts_harness.canonical import atomic_write_json
from sts_harness.h1_baseline import _step_params
from sts_harness.live_runtime import LiveRuntime
from sts_harness.live_connection import supported_transition, game_alive
from sts_harness.observation import BRIDGE_VERSION, BRIDGE_PROTOCOL_VERSION
from sts_harness.rpc_protocol import RpcFailure
from sts_harness.steam_launch import steam_environment
from sts_harness.steam_install import configured_game, BOOTSTRAP_CLASS
from test_legal_actions import combat_raw


def menu():
    return {"bridge_version": BRIDGE_VERSION, "protocol_version": BRIDGE_PROTOCOL_VERSION,
            "available_commands": ["start", "state"], "ready_for_command": True, "in_game": False}


def runtime(tmp_path, sink=lambda _: None):
    return LiveRuntime(run_dir=tmp_path, episode_id="ep_live_test", native_session_id="native_live_test",
                       environment_fingerprint_id="sha256:live", controller_nonce="secret", command_sink=sink)


def test_live_observation_tracks_manual_game_without_starting_or_resetting_it(tmp_path):
    commands=[]
    rt=runtime(tmp_path,commands.append)
    rt.ingest_bridge_document(menu())
    assert rt.observe()["observation"]["run"] is None
    rt.ingest_bridge_document(combat_raw())
    before=rt.observe()
    changed=deepcopy(combat_raw())
    changed["game_state"]["combat_state"]["player"]["energy"]=1
    rt.ingest_bridge_document(changed)
    after=rt.observe()
    assert after["observation"]["observation_hash"] != before["observation"]["observation_hash"]
    assert after["legal_actions"] == rt.legal_actions()
    assert commands == []


@pytest.mark.parametrize('method',['env.reset','env.close','quit'])
def test_live_lifecycle_never_resets_or_closes_user_game(tmp_path,method):
    rt=runtime(tmp_path)
    with pytest.raises(RpcFailure,match='USER_OWNED'):
        rt.dispatch(method,{"controller_nonce":"secret"})
    assert not rt.close_requested


def test_new_manual_run_has_new_identity(tmp_path):
    rt=runtime(tmp_path)
    rt.ingest_bridge_document(combat_raw())
    first=rt.observe()["observation"]["run_id"]
    rt.ingest_bridge_document(menu())
    rt.ingest_bridge_document(combat_raw())
    second=rt.observe()["observation"]["run_id"]
    assert first != second


def test_live_step_preserves_native_verification_and_no_extra_passive_transition(tmp_path):
    holder={}
    post=deepcopy(combat_raw())
    post["game_state"]["combat_state"]["hand"]=post["game_state"]["combat_state"]["hand"][1:]
    post["game_state"]["combat_state"]["player"]["energy"]=2
    def sink(command):
        assert command.startswith('play ')
        holder['runtime'].ingest_bridge_document(post)
    rt=runtime(tmp_path,sink);holder['runtime']=rt
    rt.ingest_bridge_document(combat_raw())
    before=rt.observe()
    action=next(a for a in before['legal_actions']['actions'] if a['type']=='play_card')
    after=rt.step(_step_params(before,action))
    assert after['transition_index']==before['transition_index']+1
    assert after['action_results'][0]['verified']
    assert rt.observe()==after


def test_steam_environment_preserves_normal_profile_and_enables_steam(monkeypatch,tmp_path):
    monkeypatch.setenv('STS_HARNESS_EPISODE_ID','formal_episode')
    monkeypatch.setenv('APPDATA','normal_appdata')
    monkeypatch.setenv('USERPROFILE','normal_profile')
    env=steam_environment(tmp_path,tmp_path/'run','identity','sha256:test')
    assert 'STS_HARNESS_EPISODE_ID' not in env
    assert env['APPDATA']=='normal_appdata' and env['USERPROFILE']=='normal_profile'
    assert env['STS_HARNESS_AUTOSTART']=='1'
    assert env['STS_HARNESS_WORKER'].endswith('live_bridge_worker.py')


@pytest.mark.parametrize('platform,expected_name', [('win32', 'pythonw.exe'), ('linux', 'python.exe')])
def test_live_bridge_uses_windowless_python_only_on_windows(monkeypatch, tmp_path, platform, expected_name):
    from sts_harness import steam_launch
    monkeypatch.setattr(steam_launch.sys, 'platform', platform)
    monkeypatch.setattr(steam_launch, '_launchable_python_executable', lambda: tmp_path / 'python.exe')
    (tmp_path / 'pythonw.exe').write_bytes(b'test runtime')
    env = steam_environment(tmp_path, tmp_path / 'run', 'identity', 'sha256:test')
    assert Path(env['STS_HARNESS_PYTHON']).name == expected_name


def test_live_bridge_missing_windowless_runtime_fails_before_launch(monkeypatch, tmp_path):
    from sts_harness import steam_launch
    monkeypatch.setattr(steam_launch.sys, 'platform', 'win32')
    monkeypatch.setattr(steam_launch, '_launchable_python_executable', lambda: tmp_path / 'python.exe')
    with pytest.raises(RuntimeError, match='pythonw.exe is required'):
        steam_environment(tmp_path, tmp_path / 'run', 'identity', 'sha256:test')


def test_real_windowless_worker_preserves_ready_and_stdio_protocol(tmp_path):
    import subprocess
    import sys
    if sys.platform != 'win32':
        pytest.skip('Windows pythonw pipe integration')
    project = Path(__file__).resolve().parents[1]
    env = steam_environment(project, tmp_path, 'offline_background_test', 'sha256:offline')
    result = subprocess.run([env['STS_HARNESS_PYTHON'], '-u', env['STS_HARNESS_WORKER']],
                            input=json.dumps(menu()) + '\n', capture_output=True, text=True,
                            encoding='utf-8', env=env, cwd=project, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout == 'ready\n'
    assert not (tmp_path / 'sidecar.json').exists()


def test_game_launch_enables_log_window_agent_before_mts(tmp_path):
    from sts_harness.steam_launch import steam_game_command
    installed = tmp_path / 'sts_harness'
    command = steam_game_command(tmp_path / 'java.exe', installed)
    agent = f'-javaagent:{installed / "steam-bootstrap.jar"}'
    assert command.count(agent) == 1 and command.index(agent) < command.index('-jar')
    assert command[command.index('-jar') + 1] == str(installed / 'ModTheSpire.jar')
    assert command[command.index('--mods') + 1] == 'basemod,CommunicationMod'
    mods = tmp_path / 'mods'
    mods.mkdir()
    (mods / 'TimeMachine.jar').write_bytes(b'optional existing mod')
    existing_install = steam_game_command(tmp_path / 'java.exe', installed)
    assert existing_install[existing_install.index('--mods') + 1] == 'basemod,CommunicationMod,timemachine'


def test_bootstrap_window_agent_builds_and_verifies_on_java8_without_ui(tmp_path):
    import shutil
    import zipfile
    from sts_harness.steam_install import build_bootstrap
    from sts_harness.episode_launcher import GAME_ROOT, WORKSHOP_ROOT
    import os
    jdk = Path(os.environ.get('STS_HARNESS_JDK') or os.environ.get('JAVA_HOME')
               or r'C:\Users\a4503\.jdks\jbr-21.0.11')
    if not (jdk / 'bin/javac.exe').is_file() or not (GAME_ROOT / 'jre/bin/java.exe').is_file():
        pytest.skip('Local Java 8 runtime and build JDK required')
    if not (WORKSHOP_ROOT / '1605060445/ModTheSpire.jar').is_file():
        pytest.skip('Pinned local ModTheSpire required')
    project = Path(__file__).resolve().parents[1]
    source_dir = tmp_path / 'tools/steam_bootstrap'
    source_dir.mkdir(parents=True)
    for name in ['SteamBootstrap.java', 'MtsWindowAgent.java']:
        shutil.copy2(project / 'tools/steam_bootstrap' / name, source_dir / name)
    artifact = build_bootstrap(tmp_path)
    with zipfile.ZipFile(artifact) as jar:
        assert b'Premain-Class: sts.harness.MtsWindowAgent' in jar.read('META-INF/MANIFEST.MF')
        assert 'sts/harness/MtsWindowAgent.class' in jar.namelist()
        assert 'sts/harness/SteamBootstrap.class' in jar.namelist()


def test_launcher_config_changes_only_entrypoint_and_adds_owned_arguments(tmp_path):
    original={'classPath':['desktop-1.0.jar'],'mainClass':'com.megacrit.cardcrawl.desktop.DesktopLauncher',
              'vmArgs':['-Xmx1G','-Dcustom=keep'],'unrelated':{'keep':True}}
    result=configured_game(original,tmp_path,tmp_path/'pythonw.exe')
    assert result['mainClass']==BOOTSTRAP_CLASS and result['unrelated']==original['unrelated']
    assert result['classPath'][:-1]==original['classPath']
    assert result['vmArgs'][:2]==original['vmArgs']
    assert original['mainClass']!='sts.harness.SteamBootstrap'


def test_unknown_launcher_config_is_not_overwritten(tmp_path):
    with pytest.raises(ValueError,match='mainClass'):
        configured_game({'mainClass':'AnotherLauncher'},tmp_path,tmp_path/'pythonw.exe')


def test_live_model_only_controls_supported_active_run(tmp_path):
    rt=runtime(tmp_path)
    rt.ingest_bridge_document(menu())
    assert not supported_transition(rt.observe())
    rt.ingest_bridge_document(combat_raw())
    t=rt.observe()
    assert supported_transition(t)
    t['observation']['run']['character_id']='THE_SILENT'
    assert not supported_transition(t)


def test_live_pid_reuse_cannot_attach_another_process(monkeypatch,tmp_path):
    from sts_harness import live_connection
    class Process:
        def is_running(self): return True
        def create_time(self): return 200
        def exe(self): return str(tmp_path/'java.exe')
    monkeypatch.setattr(live_connection.psutil,'Process',lambda _:Process())
    assert not game_alive({'game_pid':1,'game_created':100,'game_executable':str(tmp_path/'java.exe')})
    assert game_alive({'game_pid':1,'game_created':200,'game_executable':str(tmp_path/'java.exe')})


def _load_steam_play_entry():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'steam_live_entry', Path(__file__).parent.parent / 'tools' / 'steam_live_entry.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_steam_play_entry_replaces_vanilla_command(monkeypatch,tmp_path):
    module=_load_steam_play_entry()
    captured={}
    monkeypatch.setattr(module,'launch',
                        lambda project,**kw: captured.update({'project':project,**kw}) or {'status':'running'})
    vanilla=['F:\\SteamLibrary\\steamapps\\common\\SlayTheSpire\\jre\\bin\\javaw.exe','-jar','desktop-1.0.jar']
    assert module.main(vanilla,project=tmp_path)==0
    assert captured['project']==tmp_path
    assert captured['start_gui'] is False
    assert captured['original_command']==vanilla


def test_steam_play_entry_failure_writes_failed_report(monkeypatch,tmp_path):
    module=_load_steam_play_entry()
    def boom(project,**kw): raise RuntimeError('ENVIRONMENT_MISMATCH: game jar changed')
    monkeypatch.setattr(module,'launch',boom)
    assert module.main(['javaw.exe','-jar','desktop-1.0.jar'],project=tmp_path)==2
    report=json.loads((tmp_path/'artifacts/steam-live/last-launch.json').read_text(encoding='utf-8'))
    assert report['status']=='failed' and report['entry']=='steam_play_launch_option'
    assert 'ENVIRONMENT_MISMATCH' in report['error']
    assert report['original_command']==['javaw.exe','-jar','desktop-1.0.jar']


def test_steam_play_entry_failed_launch_returns_nonzero(monkeypatch,tmp_path):
    module=_load_steam_play_entry()
    monkeypatch.setattr(module,'launch',lambda project,**kw:{'status':'failed'})
    assert module.main([],project=tmp_path)==2
