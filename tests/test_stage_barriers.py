import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from graft import _core, database, ligprep_recovery as recovery, prime_gbsa_async
from graft.stages import ligprep, glide, prime_gbsa
from graft.states import CompoundState as State


def project(tmp_path, states):
    db = tmp_path / 'project.sqlite'
    with sqlite3.connect(db) as conn:
        _core.create_sqlite_schema(conn)
        conn.executemany('INSERT INTO compound(name,smiles,iteration,state,docking_score) '
                         "VALUES (?,'C',1,?,?)",
                         [(str(i), state, -10+i if state in (State.DOCKED, State.PRIME_GBSA_RUNNING) else None)
                          for i, state in enumerate(states)])
    return SimpleNamespace(db_path=db, output=tmp_path, target_count=2,
                           synthetic_feasibility_enabled=False, prime_gbsa_input_count=200)


def test_generation_barrier_blocks_partial_iteration_and_live_generator(tmp_path, monkeypatch):
    args = project(tmp_path, [State.GENERATED])
    monkeypatch.setattr(_core, 'run_ligprep_once', lambda **kw: pytest.fail('early LigPrep'))
    ligprep._run_stage(args, 1)
    args.target_count = 1
    with database.stage_lock(args.db_path, 'generate'):
        ligprep._run_stage(args, 1)
    assert database.upstream_completion_reason(args.db_path, 1, 1, 'ligprep') is None


@pytest.mark.parametrize('state', [State.GENERATED, State.SYNTHETIC_RUNNING, State.LIGPREP_RUNNING])
def test_glide_barrier_blocks_every_unfinished_ligprep_state(tmp_path, monkeypatch, state):
    args = project(tmp_path, [State.LIGPREPPED, state])
    monkeypatch.setattr(_core, 'assign_reference_compounds', lambda *a: pytest.fail('early Glide'))
    glide._run_stage(args, SimpleNamespace(iteration=1, poll_interval=1,
                                          completion_fraction=.95, tail_timeout=1))


def test_glide_waits_until_ligprep_worker_exits(tmp_path):
    args = project(tmp_path, [State.LIGPREPPED, State.FAILED])
    with database.stage_lock(args.db_path, 'ligprep'):
        assert 'worker still running' in database.upstream_completion_reason(args.db_path, 1, 2, 'glide')
    assert database.upstream_completion_reason(args.db_path, 1, 2, 'glide') is None


def test_concurrent_prime_gbsa_claims_are_disjoint_and_top_200_is_fixed(tmp_path):
    args = project(tmp_path, [State.DOCKED]*205)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: database.claim_prime_gbsa_candidates(args.db_path, 1, 200, 205), range(2)))
    assert sorted(map(len, results)) == [0, 200]
    assert set(results[0]).isdisjoint(results[1])
    assert database.prime_gbsa_candidates(args.db_path, 1, 200, 205) == []


def test_restart_resets_only_claims_without_saved_submission(tmp_path, monkeypatch):
    args = project(tmp_path, [State.PRIME_GBSA_RUNNING, State.PRIME_GBSA_RUNNING])
    directory = tmp_path / 'iter1/prime_gbsa'; directory.mkdir(parents=True)
    prime_gbsa_async._save(directory, {'command': ['/suite/prime_mmgbsa'], 'compound_ids': [1], 'job_id': 'live'})
    calls = []
    monkeypatch.setattr(_core, 'run_iteration_prime_gbsa', lambda **kw: calls.append(kw['compound_ids']))
    prime_gbsa._run_stage(args, 1)
    assert calls == [[1]]
    with sqlite3.connect(args.db_path) as conn:
        assert conn.execute('SELECT state FROM compound ORDER BY id').fetchall() == [('prime_gbsa_running',), ('docked',)]
    assert database.claim_prime_gbsa_candidates(args.db_path, 1, 200, 2) == [2]


@pytest.mark.parametrize(('job_id', 'label'), [
    ('57e48728-fb93-11f1-9476-ece7a713a41c', '57e48728'),
    ('legacy-host-104-643011aa', 'legacy-host-104-643011aa'),
])
def test_ligprep_restart_polls_live_job_then_downloads_completed_output(
        tmp_path, monkeypatch, capsys, job_id, label):
    output = tmp_path / 'ligprep.maegz'
    recovery._save(tmp_path, {'command': ['/suite/ligprep', '-NJOBS', '2'],
                              'compound_ids': [1, 2, 3, 4, 5], 'job_id': job_id})
    calls = []
    status = 'RUNNING'
    def query(cmd, **kw):
        calls.append(cmd)
        if cmd[1] == 'download':
            output.write_text('prepared')
            return SimpleNamespace(stdout='')
        return SimpleNamespace(stdout=json.dumps({'jobId':'child','status':'DONE'})+'\n'+
                               json.dumps({'jobId':job_id,'status':status}))
    monkeypatch.setattr(recovery.subprocess, 'run', query)
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: pytest.fail('duplicate LigPrep'))
    assert recovery.run_or_recover([], tmp_path, [1], output) is False
    assert len(calls) == 1
    assert calls[0] == ['/suite/jsc', 'info', '--tree', '--json', job_id]
    assert capsys.readouterr().out.strip() == (
        f'LigPrep job {label}: RUNNING (5 original compounds, 2 requested subjobs, ~2.5 compounds/subjob).')
    status = 'DONE'
    assert recovery.run_or_recover([], tmp_path, [1], output) is True
    assert calls[-1] == ['/suite/jsc', 'download', '--cwd', job_id]
    assert recovery.load_job(tmp_path)['job_id'] == job_id  # DB commit must precede deletion.


@pytest.mark.parametrize('empty_file', [False, True])
def test_ligprep_done_waits_for_output_and_retries_same_job(tmp_path, monkeypatch, capsys, empty_file):
    output = tmp_path/'ligprep.maegz'
    saved = {'command': ['/saved-suite/ligprep'], 'compound_ids': [1], 'job_id': 'saved-job',
             'submitted_at': 1234}
    recovery._save(tmp_path, saved)
    downloads = []

    def query(cmd, **kwargs):
        if cmd == ['/saved-suite/jsc', 'info', '--tree', '--json', 'saved-job']:
            return SimpleNamespace(stdout=json.dumps({'jobId': 'saved-job', 'status': 'DONE'}))
        assert cmd == ['/saved-suite/jsc', 'download', '--cwd', 'saved-job']
        downloads.append(cmd)
        if len(downloads) == 2:
            output.write_bytes(b'prepared')
        elif empty_file:
            output.touch()
        return SimpleNamespace(stdout='')

    monkeypatch.setattr(recovery.subprocess, 'run', query)
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: pytest.fail('duplicate LigPrep'))
    assert recovery.run_or_recover(['/other-suite/ligprep'], tmp_path, [1], output) is False
    assert recovery.load_job(tmp_path) == saved
    assert 'DONE; waiting for nonempty output ligprep.maegz' in capsys.readouterr().out
    assert recovery.run_or_recover(['/other-suite/ligprep'], tmp_path, [1], output) is True
    assert len(downloads) == 2
    assert recovery.load_job(tmp_path) == saved


@pytest.mark.parametrize('status', ['FAILED', 'CANCELED', 'STOPPED'])
def test_ligprep_terminal_failure_allows_safe_retry(tmp_path, monkeypatch, status):
    recovery._save(tmp_path, {'command': ['/suite/ligprep'], 'compound_ids':[1], 'job_id':'old'})
    monkeypatch.setattr(recovery.subprocess, 'run', lambda *a, **kw:
                        SimpleNamespace(stdout=json.dumps({'jobId':'old','status':status})))
    with pytest.raises(RuntimeError, match='ended with'):
        recovery.run_or_recover([], tmp_path, [1], tmp_path/'ligprep.maegz')
    assert recovery.load_job(tmp_path) is None


def test_ligprep_uncertain_launch_and_status_failure_never_reset_or_resubmit(tmp_path, monkeypatch):
    recovery._save(tmp_path, {'command':['/suite/ligprep'], 'compound_ids':[1], 'job_id':None})
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: pytest.fail('duplicate'))
    with pytest.raises(RuntimeError, match='without saved JobId'):
        recovery.run_or_recover([], tmp_path, [1], tmp_path/'output')
    assert recovery.load_job(tmp_path) is not None


@pytest.mark.parametrize('exit_code', [0, 1])
def test_new_ligprep_submission_saves_job_id_and_needs_native_completion(tmp_path, monkeypatch, capsys, exit_code):
    output = tmp_path/'ligprep.maegz'
    class Process:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        @property
        def stdout(self):
            yield 'Repeated native conditions\n'
            yield 'JobId: job-1\n'
            assert recovery.load_job(tmp_path)['job_id'] == 'job-1'
            output.write_text('complete')
        def wait(self): return exit_code
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: Process())
    command = ['/suite/ligprep', '-HOST', 'slurm-cpu:1', '-NJOBS', '4']
    assert not recovery.run_or_recover(command, tmp_path, list(range(1, 11)), output,
                                       conditions='LigPrep settings: pH 7.4')
    assert recovery.load_job(tmp_path)['job_id'] == 'job-1'
    console = capsys.readouterr().out
    assert console.count('LigPrep settings') == 1
    assert '10 original compounds, 4 requested subjobs, ~2.5 compounds/subjob' in console
    assert 'Repeated native conditions' not in console
    assert 'Repeated native conditions' in (tmp_path/'ligprep-client.out').read_text()
    monkeypatch.setattr(recovery.subprocess, 'run', lambda *a, **k:
                        SimpleNamespace(stdout=json.dumps({'jobId': 'job-1', 'status': 'RUNNING'})))
    assert not recovery.run_or_recover(command, tmp_path, list(range(1, 11)), output,
                                       conditions='LigPrep settings: pH 7.4')
    assert 'LigPrep settings' not in capsys.readouterr().out


def test_driver_suppresses_duplicate_ligprep_pending_summary(capsys):
    from graft.driver import _report_pending_stage
    reason = '50000 compounds await LigPrep completion'
    previous = _report_pending_stage(None, 3, 'ligprep', 0, reason, None)
    _report_pending_stage(None, 3, 'ligprep', 0, reason, previous)
    _report_pending_stage(None, 3, 'ligprep', 1, 'worker exited with status 1', previous)
    output = capsys.readouterr().out
    assert output.count(reason) == 1
    assert 'worker exited with status 1' in output


@pytest.mark.parametrize('exit_code', [0, 1])
def test_ligprep_launch_without_jobid_retains_uncertain_intent(tmp_path, monkeypatch, exit_code):
    class Process:
        stdout = iter(['TLS connection error\n'])
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def wait(self): return exit_code
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: Process())
    with pytest.raises(recovery.LigPrepReconciliationPending, match='without a saved JobId'):
        recovery.run_or_recover(['/suite/ligprep'], tmp_path, [1], tmp_path/'output')
    before = recovery.job_file(tmp_path).read_bytes()
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: pytest.fail('duplicate'))
    with pytest.raises(recovery.LigPrepReconciliationPending):
        recovery.run_or_recover(['/suite/ligprep'], tmp_path, [1], tmp_path/'output')
    assert recovery.job_file(tmp_path).read_bytes() == before


@pytest.mark.parametrize('jobs', [[], [{'jobId':'child','status':'DONE'}],
    [{'jobId':'live'}], [{'jobId':'live','status':'DONE'}, {'status':'DONE'}]])
def test_ligprep_incomplete_tree_never_downloads_cached_output(tmp_path, monkeypatch, jobs):
    recovery._save(tmp_path, {'command':['/suite/ligprep'], 'compound_ids':[1], 'job_id':'live'})
    output = tmp_path/'ligprep.maegz'
    output.write_text('cached')
    def query(cmd, **kw):
        assert cmd[1] == 'info'
        return SimpleNamespace(stdout='\n'.join(json.dumps(j) for j in jobs))
    monkeypatch.setattr(recovery.subprocess, 'run', query)
    with pytest.raises(recovery.LigPrepReconciliationPending, match='Incomplete'):
        recovery.run_or_recover([], tmp_path, [1], output)
    assert recovery.load_job(tmp_path)['job_id'] == 'live'


def test_prime_gbsa_recovers_job_record_after_scores_committed(tmp_path, monkeypatch):
    args = project(tmp_path, [State.DOCKED, State.DOCKED])
    with sqlite3.connect(args.db_path) as conn:
        conn.execute("UPDATE compound SET state='prime_gbsa_done',prime_gbsa_score=-40")
    directory = tmp_path/'iter1/prime_gbsa'; directory.mkdir(parents=True)
    prime_gbsa_async._save(directory, {'command':['/suite/prime_mmgbsa'], 'compound_ids':[1,2], 'job_id':'done'})
    def recover(**kw):
        assert kw['compound_ids'] == [1,2]
        prime_gbsa_async.job_file(directory).unlink()
        return 0
    monkeypatch.setattr(_core, 'run_iteration_prime_gbsa', recover)
    prime_gbsa._run_stage(args, 1)
    assert prime_gbsa_async.load_job(directory) is None
    with sqlite3.connect(args.db_path) as conn:
        assert conn.execute('SELECT state,prime_gbsa_score FROM compound').fetchall() == [('prime_gbsa_done',-40),('prime_gbsa_done',-40)]


def test_ligprep_status_failure_retains_record(tmp_path, monkeypatch):
    recovery._save(tmp_path, {'command':['/suite/ligprep'], 'compound_ids':[1], 'job_id':'live'})
    def offline(*a, **kw):
        raise recovery.subprocess.CalledProcessError(1, 'jsc')
    monkeypatch.setattr(recovery.subprocess, 'run', offline)
    with pytest.raises(recovery.subprocess.CalledProcessError):
        recovery.run_or_recover([], tmp_path, [1], tmp_path/'output')
    assert recovery.load_job(tmp_path)['job_id'] == 'live'


def test_legacy_ligprep_job_is_polled_without_resubmission(tmp_path, monkeypatch):
    (tmp_path/'ligprep.log').write_text('JobId: legacy\n')
    monkeypatch.setattr(recovery.subprocess, 'run', lambda *a, **kw:
                        SimpleNamespace(stdout=json.dumps({'jobId':'legacy','status':'RUNNING'})))
    monkeypatch.setattr(recovery.subprocess, 'Popen', lambda *a, **kw: pytest.fail('legacy job duplicate'))
    assert recovery.run_or_recover(['/suite/ligprep'], tmp_path, [1], tmp_path/'output') is False
    assert recovery.load_job(tmp_path)['job_id'] == 'legacy'
