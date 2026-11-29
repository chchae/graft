"""Read-only grouped status queries preserve every registered root's fence."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from graft import driver, md_gbsa, schrodinger_guard as guard, schrodinger_queries as queries


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    calls = []
    jobs = [dict(jobId='parent', status='RUNNING', jobName='glide')]
    servers = {}
    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1] == 'hosts':
            output = '  '+servers.get(cmd[0], 'server:8030')+'\n'
        elif cmd[1] == 'list':
            output = 'parent\n'
        elif cmd[1] == 'info':
            output = '\n'.join(json.dumps(j) for j in jobs)
        else:
            raise AssertionError(cmd)
        return subprocess.CompletedProcess(cmd, 0, output, '')
    monkeypatch.setattr(queries.subprocess, 'run', run)
    settings = [dict(ssh_host='submit', suite='/suite-a', root=str(tmp_path/'a'), helper='/a/native.py'),
                dict(ssh_host='submit', suite='/suite-b', root=str(tmp_path/'b'), helper='/b/native.py')]
    return settings, calls, jobs, servers


def test_same_actual_server_shares_tree_but_keeps_each_uncertain_root(snapshot):
    settings, calls, _, _ = snapshot
    for i, s in enumerate(settings):
        path = Path(s['root'])/'CMPID_1/replica01/prime/prime.job.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(job_id=None)))
    result = queries.query(settings)
    assert len([c for c in calls if c[1] == 'info']) == 1
    assert all(any(r['jobId'] == 'parent' for r in rows) for rows in result)
    assert all(any(r['status'] == 'UNCERTAIN' and s['root'] in r['jobId'] for r in rows)
               for s, rows in zip(settings, result))


def test_different_servers_never_share_native_identity(snapshot):
    settings, calls, _, servers = snapshot
    servers['/suite-b/jsc'] = 'other:8030'
    queries.query(settings)
    assert len([c for c in calls if c[1] == 'info']) == 2


def test_new_guard_cycle_never_reuses_old_snapshot(snapshot):
    settings, calls, jobs, _ = snapshot
    assert queries.query(settings)[0]
    jobs[0]['status'] = 'DONE'
    assert queries.query(settings) == [[], []]
    assert len([c for c in calls if c[1] == 'info']) == 2


def test_finished_parent_with_live_child_remains_visible(snapshot):
    settings, _, jobs, _ = snapshot
    jobs[0]['status'] = 'DONE'
    jobs.append(dict(jobId='child', parentJobId='parent', status='RUNNING', jobName='prime_mmgbsa'))
    assert queries.query(settings) == [[jobs[1]], [jobs[1]]]


def test_corrupt_second_root_cannot_return_partial_fence(snapshot):
    settings, _, _, _ = snapshot
    p = Path(settings[1]['root'])/'pools/batch-a/request.json'
    p.parent.mkdir(parents=True)
    p.write_text('{}')
    journal = p.parent/'prime/prime.job.json'
    journal.parent.mkdir()
    journal.write_text('invalid JSON')
    with pytest.raises(ValueError):
        queries.query(settings)


def test_global_lookup_failure_is_never_an_empty_queue(snapshot, monkeypatch):
    settings, _, _, _ = snapshot
    def failure(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd, stderr='offline')
    monkeypatch.setattr(queries.subprocess, 'run', failure)
    with pytest.raises(subprocess.CalledProcessError):
        queries.query(settings)


def test_unpublished_pool_request_reserves_host(snapshot):
    settings, _, _, _ = snapshot
    p = Path(settings[0]['root'])/'pools/batch-a/request.json'
    p.parent.mkdir(parents=True)
    p.write_text('{}')
    assert any(r['status'] == 'UNCERTAIN' for r in queries.query(settings)[0])


def test_grouped_transport_is_read_only_and_validates_every_result(monkeypatch):
    settings = [dict(ssh_host='submit', suite='/suite', helper='/gone/native.py', root='/gone/a'),
                dict(ssh_host='submit', suite='/suite', helper='/gone/native.py', root='/gone/b')]
    calls = []
    def ssh(host, command, **kw):
        calls.append((host, command, kw))
        return 'GRAFT_MD=[[], []]'
    monkeypatch.setattr(md_gbsa, 'ssh', ssh)
    assert md_gbsa.remote_jobs_batch(settings) == [[], []]
    assert len(calls) == 1 and 'schrodinger_queries' not in calls[0][1]
    assert 'class Query' in calls[0][2]['input']
    monkeypatch.setattr(md_gbsa, 'ssh', lambda *a, **kw: 'GRAFT_MD=[[]]')
    with pytest.raises(RuntimeError, match='Invalid grouped'):
        md_gbsa.remote_jobs_batch(settings)


def test_guard_batches_same_host_without_dropping_root_flags(tmp_path, monkeypatch):
    entries = {str(i):dict(ssh_host='submit', suite='/suite', root=f'/r{i}', helper=f'/r{i}/native.py') for i in range(3)}
    p = tmp_path/'registry.json';p.write_text(json.dumps(entries))
    monkeypatch.setattr(guard, '_md_registry', lambda:p)
    monkeypatch.setattr(guard, 'local_glide_registry', lambda:tmp_path/'absent')
    monkeypatch.setattr(guard, '_local_active_jobs', lambda *a:[])
    batches = []
    def batch(settings):
        batches.append(settings)
        return [[dict(jobId=str(i), status='RUNNING', jobName='prime_mmgbsa')] for i in range(3)]
    monkeypatch.setattr(md_gbsa, 'remote_jobs_batch', batch)
    rows = guard.active_jobs('/local')
    assert len(batches) == 1 and len(rows) == 3
    assert all(r['graft_md_remote'] for r in rows)


def test_duplicate_job_observations_do_not_promote_unmanaged_prime(tmp_path, monkeypatch):
    entries = {str(i):dict(ssh_host='submit', suite='/suite', root=f'/r{i}', helper=f'/r{i}/native.py') for i in range(2)}
    p = tmp_path/'registry.json';p.write_text(json.dumps(entries))
    job = dict(jobId='same', status='RUNNING', jobName='prime_mmgbsa')
    monkeypatch.setattr(guard, '_md_registry', lambda:p)
    monkeypatch.setattr(guard, 'local_glide_registry', lambda:tmp_path/'absent')
    monkeypatch.setattr(guard, '_local_active_jobs', lambda *a:[job])
    monkeypatch.setattr(md_gbsa, 'remote_jobs_batch', lambda settings:[[job], [job]])
    rows = guard.active_jobs('/local')
    assert len(rows) == 2
    assert sum(bool(r.get('graft_md_remote')) for r in rows) == 1
    assert any(not r.get('graft_md_remote') for r in rows)


@pytest.mark.parametrize('missing_child', [False, True])
def test_missing_saved_legacy_record_retains_reservation_without_blocking_unrelated_ligprep(
        snapshot, tmp_path, monkeypatch, missing_child):
    settings, _, _, _ = snapshot
    identity, child = 'prime-0-6b002d69', 'prime-0-6b002d70'
    journal = Path(settings[0]['root'])/'prime/prime.job.json'
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps(dict(job_id=identity)))
    before = journal.read_bytes()
    def job(jid):
        if not missing_child or jid == child:
            raise RuntimeError('MMJOB: Failed with error code: No such file or directory in opening file /jobdb/'+jid)
        return SimpleNamespace(JobId=identity, ParentJobId='', isComplete=lambda: True,
            Status='completed', ExitStatus='finished', Name='prime_mmgbsa',
            Commandline='prime_mmgbsa input.maegz', JobHost='localhost',
            Dir=str(journal.parent), SubJobs=[child])
    monkeypatch.setitem(sys.modules, 'schrodinger.job', SimpleNamespace(jobcontrol=SimpleNamespace(Job=job)))
    result = queries.query(settings)
    uncertain = [row for row in result[0] if row['status'] == 'UNCERTAIN']
    assert len(uncertain) == 1 and uncertain[0]['jobId'] == identity
    assert (child if missing_child else identity) in uncertain[0]['graft_status_error']
    assert uncertain[0]['graft_status_journal'] == str(journal)
    assert uncertain[0]['spec']['launchParams']['launchDirectory'] == str(journal.parent)
    assert journal.read_bytes() == before
    monkeypatch.setattr(guard, 'active_jobs', lambda *a:
        [dict(row, graft_md_remote=True, graft_prime_local_compute=True) for row in uncertain])
    args = SimpleNamespace(output=tmp_path/'current-project', schrodinger=Path('/suite'))
    assert driver.external_completion_reason(args, 1, 'ligprep') is None
    for stage in ('glide', 'prime_gbsa'):
        with pytest.raises(guard.SubmissionBlocked, match='completion remains uncertain'):
            with guard.submission_guard('/suite', stage):
                pytest.fail('Missing native record allowed a new submission')


def test_missing_record_in_global_active_listing_still_fails_closed(snapshot, monkeypatch):
    settings, _, _, _ = snapshot
    identity = 'prime-0-6b002d69'
    monkeypatch.setattr(queries.subprocess, 'run', lambda cmd, **kw:
        subprocess.CompletedProcess(cmd, 0, identity+'\n', ''))
    def missing(jid):
        raise RuntimeError('MMJOB: Failed with error code: No such file or directory in opening file /jobdb/'+jid)
    monkeypatch.setitem(sys.modules, 'schrodinger.job', SimpleNamespace(jobcontrol=SimpleNamespace(Job=missing)))
    with pytest.raises(queries.LegacyJobRecordMissing):
        queries.query(settings)


@pytest.mark.parametrize('message', ['MMJOB: Permission denied in opening file /jobdb/job',
                                   'No such file or directory', 'database corrupt'])
def test_other_saved_legacy_query_errors_still_fail_closed(snapshot, monkeypatch, message):
    settings, _, _, _ = snapshot
    journal = Path(settings[0]['root'])/'prime/prime.job.json'
    journal.parent.mkdir(parents=True)
    journal.write_text(json.dumps(dict(job_id='prime-0-6b002d69')))
    def failure(jid):
        raise RuntimeError(message)
    monkeypatch.setitem(sys.modules, 'schrodinger.job', SimpleNamespace(jobcontrol=SimpleNamespace(Job=failure)))
    with pytest.raises(RuntimeError, match=message):
        queries.query(settings)
