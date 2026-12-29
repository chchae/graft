"""Native batching and worker I/O scheduling; fake energies do not validate science."""
from contextlib import nullcontext
import json
from itertools import count
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from graft import _core, database, md_gbsa_local as local
from graft.md_gbsa_native import save
from graft.stages import md_gbsa_pipeline as pipeline


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, '_POLL_SECONDS', 0.)
    def create(count, *, slow_failure=False, running_first=False, two_servers=False):
        db = tmp_path/'project.sqlite'
        with database.connect(db) as conn:
            _core.create_sqlite_schema(conn)
            conn.executemany("INSERT INTO compound(name,smiles,iteration,state,prime_gbsa_score) "
                             "VALUES (?,'CC',1,'prime_gbsa_done',-50)",
                             [(f'c{i}',) for i in range(count)])
        settings = dict(root='/md', suite='/suite', protocol=dict(snapshots=5, seed=1), replicates=1,
                        local_compute=dict(root=str(tmp_path/'share'), slots=192))
        if two_servers:
            settings['local_compute'].update(ssh_host='primer1', ids=list(range(1, count+1, 2)))
            settings['local_compute_peers'] = [
                dict(root=str(tmp_path/'share2'), slots=192, ssh_host='primer2', ids=list(range(2, count+1, 2)))]
        saved = database.freeze_md_gbsa_selection(db, 1, settings, count=count,
                                                  target_count=count, prime_count=count)
        tasks = [(cid, 0, f'/md/CMPID_{cid}/replica01') for cid in saved['ids']]
        progress = {str((cid, r)): dict(phase='frames', status='pending') for cid, r, _ in tasks}
        directory = tmp_path/'iter01/09-md_gbsa'
        directory.mkdir(parents=True)
        state = dict(batches=[], prepared_threads=set(), collected_threads=set(),
                     committed=[], started=threading.Event(), guard_queries=0, polls=[])
        owner = threading.get_ident()
        def write(path, value):
            path.parent.mkdir(parents=True, exist_ok=True)
            save(path, value)
        def prepare(config, cid, replica, root):
            state['prepared_threads'].add(threading.get_ident())
            if slow_failure and cid == count:
                assert state['started'].wait(5), 'full batch waited for an unrelated slow frame'
                raise RuntimeError('later frame transfer failed')
            write(local.task_root(config, cid, replica)/'input.json', dict(id=cid))
            return dict(phase='prime', status='pending', frames_prepared=True)
        def result(cid):
            return dict(status='done', id=cid, protocol=settings['protocol'], mean=-50., std=0.,
                        snapshots=[dict(frame=i, score=-50., ligand_rmsd=.2) for i in range(5)])
        def poll(config, cid, replica, root, archive, **kw):
            assert threading.get_ident() == owner
            assert kw['prepared'] and not kw['collect']
            state['polls'].append(kw)
            current = local.task_root(config, cid, replica)
            base = current.parents[1]
            if (current/'prime/pool.json').exists():
                assert kw.get('existing'), 'identified parent used the submission path'
                batch = json.loads((current/'prime/pool.json').read_text())['batch']
                if two_servers:
                    assert len(state['batches']) == 2, 'a batch was polled to completion before its peer started'
                for p in base.glob('CMPID_*/replica*/prime/pool.json'):
                    if json.loads(p.read_text())['batch'] == batch:
                        identity = json.loads((p.parent.parent/'input.json').read_text())['id']
                        write(p.parent.parent/'result.json', result(identity))
                return result(cid)
            members = [p.parent for p in base.glob('CMPID_*/replica*/input.json')
                       if not (p.parent/'prime/pool.json').exists()]
            batch = f'batch-{len(state["batches"]):032x}'
            state['batches'].append([json.loads((p/'input.json').read_text())['id'] for p in members])
            journal = dict(job_id='saved-'+batch)
            write(base/'pools'/batch/'prime/prime.job.json', journal)
            for p in members:
                identity = json.loads((p/'input.json').read_text())['id']
                write(p/'prime/pool.json', dict(batch=batch))
                write(p/'prime/prime.job.json', journal)
                if not running_first:
                    write(p/'result.json', result(identity))
            state['started'].set()
            if running_first:
                return dict(phase='prime', status='running')
            return result(cid)
        def collect(config, cid, replica, archive, native_result=None):
            state['collected_threads'].add(threading.get_ident())
            return native_result or json.loads((local.task_root(config, cid, replica)/'result.json').read_text())
        original_store = database.store_md_gbsa_result
        def store(*args):
            assert threading.get_ident() == owner, 'SQLite escaped the owner thread'
            original_store(*args)
            state['committed'].append(args[2])
        monkeypatch.setattr(local, 'prepare_frames', prepare)
        monkeypatch.setattr(local, 'poll', poll)
        monkeypatch.setattr(local, 'collect_result', collect)
        monkeypatch.setattr(database, 'store_md_gbsa_result', store)
        monkeypatch.setattr(pipeline.guard, 'submission_guard', lambda *a, **kw: nullcontext())
        def active_jobs(*a):
            state['guard_queries'] += 1
            return []
        monkeypatch.setattr(pipeline.guard, 'active_jobs', active_jobs)
        args = SimpleNamespace(db_path=db, schrodinger='/suite')
        def run():
            pipeline.run(args, 1, settings, tasks, progress, directory/'progress.json',
                         directory, set(), threading.Lock(), [])
        return run, state, db, settings, progress
    return create


def test_full_192_slot_wave_and_immediate_owner_commits(project, monkeypatch):
    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=lambda: 0.))
    run, state, db, _, _ = project(40)
    run()
    assert len(state['batches'][0])*5 >= 192
    assert sorted(cid for batch in state['batches'] for cid in batch) == list(range(1, 41))
    assert len(state['committed']) == 40
    assert database.completed_md_ids(db, 1) == set(range(1, 41))
    assert threading.get_ident() not in state['prepared_threads'] | state['collected_threads']
    assert not any(t.name.startswith(('graft-md-frames', 'graft-md-collect')) for t in threading.enumerate())


def test_native_batches_overlap_on_independent_endpoints(project, monkeypatch):
    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=lambda: 0.))
    run, state, db, _, _ = project(8, running_first=True, two_servers=True)
    run()
    assert sorted(sorted(batch) for batch in state['batches']) == [[1, 3, 5, 7], [2, 4, 6, 8]]
    assert database.completed_md_ids(db, 1) == set(range(1, 9))


def test_small_final_wave_does_not_wait_for_192_snapshots(project, monkeypatch):
    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=lambda: 0.))
    run, state, db, _, _ = project(3)
    run()
    assert len(state['batches']) == 1 and len(state['batches'][0]) == 3
    assert database.completed_md_ids(db, 1) == {1, 2, 3}


def test_partial_wave_starts_while_last_md_is_still_running(project, monkeypatch):
    run, state, db, _, progress = project(24)
    progress[str((24, 0))] = dict(phase='md', status='running')
    ticks = count(step=5)
    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=lambda: float(next(ticks))))
    original = local.poll

    def poll(*args, **kwargs):
        if not state['batches']:
            assert progress[str((24, 0))]['phase'] == 'md'
            progress[str((24, 0))] = dict(phase='frames', status='pending')
        return original(*args, **kwargs)

    monkeypatch.setattr(local, 'poll', poll)
    # Release the deliberately stalled MD even if the old all-MD barrier returns.
    watchdog = threading.Timer(3., lambda: progress.update({
        str((24, 0)): dict(phase='frames', status='pending')}))
    watchdog.start()
    try:
        run()
    finally:
        watchdog.cancel()
        watchdog.join()
    assert 24 not in state['batches'][0]
    assert sorted(cid for batch in state['batches'] for cid in batch) == list(range(1, 25))
    assert database.completed_md_ids(db, 1) == set(range(1, 25))


def test_partial_batch_deadline_survives_new_arrivals_and_submission_fence(project, monkeypatch):
    # Isolate the hard ceiling from the shorter quiet-period dispatch path.
    monkeypatch.setattr(pipeline, '_BATCH_QUIET_SECONDS', 100.)
    run, state, db, _, progress = project(3)
    progress[str((2, 0))] = dict(phase='md', status='running')
    progress[str((3, 0))] = dict(phase='md', status='running')
    clock = [0.]
    first_ready = []
    attempts = []

    def monotonic():
        clock[0] += 10.
        if progress[str((1, 0))].get('frames_prepared'):
            if not first_ready:
                first_ready.append(clock[0])
            if clock[0] >= first_ready[0] + 50.:
                # A later MD becomes ready just before the original deadline.
                if progress[str((2, 0))]['phase'] == 'md':
                    progress[str((2, 0))] = dict(phase='frames', status='pending')
        assert clock[0] < 200 or state['started'].is_set(), 'partial batch deadline kept resetting'
        return clock[0]

    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=monotonic))
    original = local.poll

    def poll(*args, **kwargs):
        if not state['batches']:
            attempts.append(clock[0])
            assert progress[str((3, 0))]['phase'] == 'md'
            assert pipeline._BATCH_MAX_SECONDS <= attempts[0] - first_ready[0] <= 70.
            if len(attempts) == 1:
                return dict(phase='prime', status='pending', reason='Prime pooled slot reservation')
            assert attempts[1] - attempts[0] < pipeline._BATCH_MAX_SECONDS
            progress[str((3, 0))] = dict(phase='frames', status='pending')
        return original(*args, **kwargs)

    monkeypatch.setattr(local, 'poll', poll)
    run()
    assert len(attempts) == 2
    assert database.completed_md_ids(db, 1) == {1, 2, 3}


def test_partial_wave_does_not_wait_for_slow_failed_preparation(project, monkeypatch):
    run, state, db, _, _ = project(3, slow_failure=True)
    ticks = count(step=10)
    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=lambda: float(next(ticks))))
    with pytest.raises(RuntimeError, match='later frame transfer failed'):
        run()
    assert sorted(state['batches'][0]) == [1, 2]
    assert database.completed_md_ids(db, 1) == {1, 2}


def test_quiet_period_coalesces_later_frames_before_next_md_finishes(project, monkeypatch):
    run, state, db, _, progress = project(3)
    progress[str((3, 0))] = dict(phase='md', status='running')
    release = threading.Event()
    first_ready, last_ready = [], []
    clock = [0.]
    original_prepare, original_poll = local.prepare_frames, local.poll

    def prepare(config, cid, replica, root):
        if cid == 2:
            assert release.wait(3), 'later frame preparation did not resume'
        return original_prepare(config, cid, replica, root)

    def monotonic():
        clock[0] += 5.
        if progress[str((1, 0))].get('frames_prepared') and not first_ready:
            first_ready.append(clock[0])
        if first_ready and clock[0] >= first_ready[0] + 10.:
            release.set()
        if progress[str((2, 0))].get('frames_prepared') and not last_ready:
            last_ready.append(clock[0])
        return clock[0]

    def poll(*args, **kwargs):
        if not state['batches']:
            assert last_ready, 'batch launched before the in-flight frames arrived'
            assert clock[0] - last_ready[0] >= pipeline._BATCH_QUIET_SECONDS
            assert clock[0] - first_ready[0] < pipeline._BATCH_MAX_SECONDS
            assert progress[str((3, 0))]['phase'] == 'md'
            progress[str((3, 0))] = dict(phase='frames', status='pending')
        return original_poll(*args, **kwargs)

    monkeypatch.setattr(local, 'prepare_frames', prepare)
    monkeypatch.setattr(local, 'poll', poll)
    monkeypatch.setattr(pipeline, 'time', SimpleNamespace(monotonic=monotonic))
    run()
    assert sorted(state['batches'][0]) == [1, 2]
    assert database.completed_md_ids(db, 1) == {1, 2, 3}


def test_identified_batch_poll_avoids_global_admission_queries(project):
    run, state, db, _, _ = project(3, running_first=True)
    run()
    assert state['guard_queries'] == 1
    assert len(state['polls']) == 2
    assert state['polls'][1]['existing'] and not state['polls'][1]['allow_submit']
    assert database.completed_md_ids(db, 1) == {1, 2, 3}


def test_full_wave_and_results_do_not_wait_for_later_slow_failed_frame(project):
    run, state, db, _, _ = project(40, slow_failure=True)
    with pytest.raises(RuntimeError, match='later frame transfer failed'):
        run()
    assert len(state['batches']) == 1
    assert len(state['batches'][0]) == 39
    assert database.completed_md_ids(db, 1) == set(range(1, 40))
    assert not any(t.name.startswith(('graft-md-frames', 'graft-md-collect')) for t in threading.enumerate())


def test_preparation_cannot_import_cached_ensemble_as_complete(project, monkeypatch):
    run, _, db, _, _ = project(1)
    monkeypatch.setattr(local, 'prepare_frames', lambda *a: dict(status='done', id=1))
    with pytest.raises(RuntimeError, match='cannot establish ensemble completion'):
        run()
    assert not database.completed_md_ids(db, 1)
