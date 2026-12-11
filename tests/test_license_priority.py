"""Process-scoped SLM order; fake calculations do not validate checkout capacity."""
from contextlib import nullcontext
import json
import os
import shlex
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from graft import _core, driver, glide_recovery, ligprep_recovery, md_gbsa, schrodinger_retry
from graft import config, glide_capacity, glide_local
from graft.config import schrodinger_environment
from graft.stages import _logging

TEST_LICENSE_SERVERS = 'preferred.example:53000;fallback.example:53000'


@pytest.fixture
def license_options(monkeypatch):
    monkeypatch.setattr(config, '_project_license_servers', None)
    monkeypatch.delenv('SCHROD_LICENSE', raising=False)
    monkeypatch.delenv('SCHRODINGER_LICENSE_SERVERS', raising=False)


@pytest.mark.parametrize('alias,project,vendor,expected', [
    ('env:1', 'project:2', 'vendor:3', 'vendor:3'),
    (None, 'project:2', 'vendor:3', 'vendor:3'),
    ('env:1', 'project:2', None, 'env:1'),
    (None, 'project:2', None, 'project:2'),
    (None, None, 'vendor:3', 'vendor:3'),
    (None, None, None, None),
])
def test_license_source_precedence_and_parent_isolation(license_options, monkeypatch,
                                                       alias, project, vendor, expected):
    for name, value in (('SCHROD_LICENSE', alias), ('SCHRODINGER_LICENSE_SERVERS', vendor)):
        if value is not None:
            monkeypatch.setenv(name, value)
    before = dict(os.environ)
    config.set_schrodinger_license_servers(project)
    assert config.schrodinger_license_servers() == expected
    assert schrodinger_environment().get('SCHRODINGER_LICENSE_SERVERS') == expected
    assert dict(os.environ) == before
    # I/O threads must retain the project's option without changing os.environ.
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(schrodinger_environment).result().get('SCHRODINGER_LICENSE_SERVERS') == expected


@pytest.mark.parametrize('value', [True, 12, [], '', 'a:1;;b:2', 'a:1\nb:2', 'a:1;', 'a:1\0'])
def test_license_option_rejects_invalid_server_lists(license_options, value):
    with pytest.raises(ValueError, match='schrodinger-license-servers'):
        config.set_schrodinger_license_servers(value)


def test_toml_option_is_loaded_purely_and_applied_before_initialization(license_options, tmp_path, monkeypatch):
    from test_project_config import PROJECT_TOML
    from graft import project
    path = tmp_path/'project.toml'
    path.write_text(PROJECT_TOML+'schrodinger-license-servers = " first:1 ; second:2 "\n')
    before = dict(os.environ)
    settings = config.load_project_toml(path)
    assert settings['schrodinger_license_servers'] == 'first:1;second:2'
    assert config.schrodinger_license_servers() is None  # Loading alone has no runtime effects.
    calls = []
    monkeypatch.setattr(project, 'initialize_project', lambda args:
        calls.append(schrodinger_environment()['SCHRODINGER_LICENSE_SERVERS']))
    _core.configure_project(path, tmp_path/'suite')
    assert calls == ['first:1;second:2']
    assert dict(os.environ) == before
    # Loading another project must not inherit the previous project's option.
    path.write_text(PROJECT_TOML)
    monkeypatch.setattr(project, 'initialize_project', lambda args: None)
    _core.configure_project(path, tmp_path/'suite')
    assert config.schrodinger_license_servers() is None


def test_no_override_leaves_remote_license_discovery_unchanged(license_options, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, 'run', lambda cmd, **kw:
        calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, 'ok', ''))
    md_gbsa.ssh('remote', 'existing command')
    assert calls[0][-1] == 'existing command'
    settings = dict(remote_suite='/suite', host='remote')
    command = glide_local.remote_command(settings, 'jsc', ['list'], '/')[-1]
    assert 'SCHRODINGER_LICENSE_SERVERS' not in command
    with pytest.raises(RuntimeError, match='Glide license capacity requires'):
        glide_capacity.license_capacity('/suite')
    assert len(calls) == 1  # No guessed server or native query when capacity is unknown.


@pytest.mark.parametrize('source', ['env', 'toml'])
def test_remote_shell_uses_selected_licenses_for_both_transports(license_options, monkeypatch, source):
    if source == 'env':
        monkeypatch.setenv('SCHROD_LICENSE', TEST_LICENSE_SERVERS)
    else:
        config.set_schrodinger_license_servers(TEST_LICENSE_SERVERS)
    real_run = subprocess.run
    monkeypatch.setattr(subprocess, 'run', lambda cmd, **kw: real_run(['bash', '-c', cmd[-1]], **kw))
    command = shlex.join([sys.executable, '-c', 'import os; print(os.environ["SCHRODINGER_LICENSE_SERVERS"])'])
    assert md_gbsa.ssh('unused', command).strip() == TEST_LICENSE_SERVERS
    # Exercise the actual quoted Glide SSH export, replacing only its executable.
    remote = glide_local.remote_command(dict(remote_suite='/suite', host='unused'), 'jsc', ['list'], '/')[-1]
    exports = remote.split('; cd ', 1)[0]
    result = real_run(['bash', '-c', exports+'; '+command], check=True, capture_output=True, text=True)
    assert result.stdout.strip() == TEST_LICENSE_SERVERS


def test_capacity_queries_configured_servers_in_order_without_combining_tokens(license_options, monkeypatch):
    config.set_schrodinger_license_servers('first:1;second:2;first:1')
    calls = []
    text = ('Users of GLIDE_MAIN: (Total of 10 licenses issued; Total of 0 licenses in use; Total of 10 licenses available)\n'
            'Users of GLIDE_SP_DOCKING: (Total of 2 licenses issued; Total of 0 licenses in use; Total of 2 licenses available)\n')
    def run(command, **kwargs):
        calls.append(command)
        assert kwargs['env']['SCHRODINGER_LICENSE_SERVERS'] == 'first:1;second:2;first:1'
        return subprocess.CompletedProcess(command, 0, text, '')
    monkeypatch.setattr(subprocess, 'run', run)
    assert glide_capacity.license_capacity('/suite') == dict(total=0, available=0)
    assert [command[-1] for command in calls] == ['first:1', 'second:2']


@pytest.fixture
def parent_env(monkeypatch):
    monkeypatch.setattr(config, '_project_license_servers', None)
    monkeypatch.setenv('SCHROD_LICENSE', 'other.example:53000')
    monkeypatch.setenv('SCHRODINGER_LICENSE_SERVERS', TEST_LICENSE_SERVERS)
    monkeypatch.setenv('GRAFT_TEST_ENV_SENTINEL','retained')
    return {k:v for k,v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}


def probe_script(output):
    return ('import json,os; from pathlib import Path; '
            f'Path({str(output)!r}).write_text(json.dumps(dict('
            'priority=os.environ.get("SCHRODINGER_LICENSE_SERVERS"),'
            'sentinel=os.environ.get("GRAFT_TEST_ENV_SENTINEL")))); '
            'print("JobId: fake-native",flush=True)')


def check_probe(path,parent_env):
    assert json.loads(path.read_text())==dict(priority=TEST_LICENSE_SERVERS,sentinel='retained')
    assert {k:v for k,v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}==parent_env


def test_environment_is_copied_without_import_or_parent_mutation(parent_env):
    child=schrodinger_environment()
    assert child['SCHRODINGER_LICENSE_SERVERS']==TEST_LICENSE_SERVERS
    child['GRAFT_TEST_ENV_SENTINEL']='changed child'
    assert {k:v for k,v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}==parent_env


@pytest.mark.parametrize('verbose',[False,True])
def test_common_scientific_runner_uses_priority_in_both_logging_modes(
        tmp_path,monkeypatch,parent_env,verbose):
    monkeypatch.setattr(_logging,'enabled',lambda level:verbose)
    path=tmp_path/'env.json'
    _core.run_command([sys.executable,'-c',probe_script(path)],cwd=tmp_path)
    check_probe(path,parent_env)


def test_supervised_worker_gets_priority_without_changing_driver_environment(tmp_path,parent_env):
    path=tmp_path/'env.json'
    assert driver.stream_process('glide',[sys.executable,'-c',probe_script(path)],
                                 tmp_path,threading.Event())==0
    check_probe(path,parent_env)


def test_glide_submission_keeps_exact_command_and_applies_child_environment(tmp_path,monkeypatch,parent_env):
    monkeypatch.setattr(glide_recovery,'submission_guard',lambda *a:nullcontext([]))
    path=tmp_path/'env.json'
    command=[sys.executable,'-c',probe_script(path)]
    assert glide_recovery.submit('/unused',command,tmp_path)=='fake-native'
    saved=glide_recovery.load_record(tmp_path)
    assert saved['command']==command and saved['job_id']=='fake-native'
    check_probe(path,parent_env)
    before=glide_recovery.record_file(tmp_path).read_bytes()
    with pytest.raises(RuntimeError,match='still running'):
        monkeypatch.setattr(glide_recovery,'job_details',lambda *a:[dict(jobId='fake-native',status='RUNNING')])
        glide_recovery.submit('/unused',command,tmp_path)
    assert glide_recovery.record_file(tmp_path).read_bytes()==before


def test_ligprep_submission_keeps_journal_and_recovery_does_not_relaunch(tmp_path,monkeypatch,parent_env):
    path=tmp_path/'env.json'
    output=tmp_path/'ligprep.maegz'
    script=probe_script(path)+f'; Path({str(output)!r}).write_text("fake prepared structures")'
    command=[sys.executable,'-c',script]
    assert not ligprep_recovery.run_or_recover(command,tmp_path,[1],output)
    saved=ligprep_recovery.load_job(tmp_path)
    assert saved['command']==command and saved['job_id']=='fake-native'
    check_probe(path,parent_env)
    before=ligprep_recovery.job_file(tmp_path).read_bytes()
    monkeypatch.setattr(subprocess,'run',lambda cmd,**kw:subprocess.CompletedProcess(
        cmd,0,json.dumps(dict(jobId='fake-native',status='RUNNING'))))
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**kw:pytest.fail('Saved job was relaunched'))
    assert not ligprep_recovery.run_or_recover(command,tmp_path,[1],output)
    assert ligprep_recovery.job_file(tmp_path).read_bytes()==before


def test_prime_launch_uses_priority_and_preserves_jobid_checkpoint(tmp_path,parent_env):
    path=tmp_path/'env.json'
    seen=[]
    code,text=schrodinger_retry._run_attempt([sys.executable,'-c',probe_script(path)],tmp_path,seen.append)
    assert code==0 and 'JobId: fake-native' in text and seen==['JobId: fake-native\n']
    check_probe(path,parent_env)


def test_ssh_exports_priority_for_frozen_helpers_without_mutating_parent(tmp_path,monkeypatch,parent_env):
    path=tmp_path/'env with spaces.json'
    real_run=subprocess.run
    def local_ssh(cmd,**kwargs):
        assert cmd[:2]==['ssh','-o']
        # Execute the actual quoted remote shell payload in a disposable child.
        return real_run(['bash','-c',cmd[-1]],**kwargs)
    monkeypatch.setattr(subprocess,'run',local_ssh)
    result=md_gbsa.ssh('unused-host',shlex.join([sys.executable,'-c',probe_script(path)]))
    assert 'JobId: fake-native' in result
    check_probe(path,parent_env)


def test_ssh_stdin_is_preserved_for_streamed_readonly_helpers(monkeypatch,parent_env):
    real_run=subprocess.run
    monkeypatch.setattr(subprocess,'run',lambda cmd,**kwargs:real_run(['bash','-c',cmd[-1]],**kwargs))
    result=md_gbsa.ssh('unused-host',shlex.join([sys.executable,'-']),input=(
        'import os; print(os.environ["SCHRODINGER_LICENSE_SERVERS"])\n'))
    assert result.strip()==TEST_LICENSE_SERVERS
    assert {k:v for k,v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}==parent_env
