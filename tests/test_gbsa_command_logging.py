"""Console submission commands without real calculators or scheduler jobs."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from graft import amber_gbsa, amber_slurm, md_gbsa
from graft import md_gbsa_jobcontrol as control, md_gbsa_native as native
from graft.stages import _logging


@pytest.mark.parametrize('level', [1, 2, 3])
def test_remote_native_command_relay_preserves_response(monkeypatch, capsys, level):
    command = ['/suite/prime_mmgbsa', '/work/input poses.maegz', '-HOST', 'localhost:192']
    result = 'GRAFT_COMMAND='+json.dumps(command)+'\nGRAFT_MD={"status":"running"}\n'
    monkeypatch.setattr(md_gbsa, 'ssh', lambda *a, **kw: result)
    settings = dict(ssh_host='adam', suite='/suite', helper='/frozen/prime_gbsa_local_native.py')
    token = _logging.set_log_level(level)
    try:
        output = md_gbsa.remote_call(settings, 'poll', '/frozen')
    finally:
        _logging._log_level.reset(token)
    assert output == result
    assert md_gbsa.response(output) == dict(status='running')
    assert capsys.readouterr().out == "$ prime_mmgbsa 'input poses.maegz' -HOST localhost:192\n"
    monkeypatch.setattr(md_gbsa, 'ssh', lambda *a, **kw: 'GRAFT_MD={"status":"running"}\n')
    md_gbsa.remote_call(settings, 'poll', '/frozen')
    assert capsys.readouterr().out == ''


def test_prime_adapter_announces_only_new_launch(tmp_path, monkeypatch, capsys):
    command = ['/suite/prime_mmgbsa', 'frames.maegz', '-NJOBS', '100']
    launches = []
    def launch(actual, **kwargs):
        launches.append(actual)
        assert json.loads((tmp_path/'prime.job.json').read_text())['command'] == actual
        return SimpleNamespace(stdout=['JobId: native-id\n'], wait=lambda: 0)
    monkeypatch.setattr(control.subprocess, 'Popen', launch)
    fake = SimpleNamespace(save=native.save, native_rows=lambda *a: [], active_jobs=lambda *a: [],
                           poll_job=lambda *a: dict(status='running'), TERMINAL=native.TERMINAL)
    control.install(fake)
    for _ in range(2):
        assert fake.poll_job(tmp_path, 'prime', command, Path('/suite'))['status'] == 'running'
    assert launches == [command]
    assert capsys.readouterr().out == 'GRAFT_COMMAND='+json.dumps(command)+'\n'


@pytest.mark.parametrize('saved_command', [None, ['sbatch', '--array', '0-999%384', '/remote/amber.sbatch']])
def test_amber_submission_command_is_not_repeated_on_status_poll(tmp_path, monkeypatch, capsys, saved_command):
    submitted = dict(job_id='123')
    if saved_command is not None:
        submitted['command'] = saved_command
    replies = iter([submitted, dict(active=True), dict(active=True)])
    monkeypatch.setattr(amber_gbsa, 'ssh', lambda *a, **kw: SimpleNamespace(stdout=json.dumps(next(replies))))
    record = dict(settings={}, remote_dir='/remote', mode=amber_slurm.SINGLE)
    for _ in range(2):
        assert amber_slurm.job_state(tmp_path, record) == dict(active=True)
    assert capsys.readouterr().out == ('$ sbatch --array 0-999%384 amber.sbatch\n' if saved_command else '')
    assert json.loads((tmp_path/'amber_job.json').read_text())['slurm_job_id'] == '123'
