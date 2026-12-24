"""Shared capacity, native-fenced waves and recoverable atomic publication."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess
import time
import threading

import pytest

from graft import _core, database, glide_capacity, glide_recovery
from graft import glide_license_inputs as native
from graft.stages import glide_shared as shared
from test_glide_license_retry import project, structures, Pose, write_poses


def status(main, sp, main_used=0, sp_used=0):
    return (f'Users of GLIDE_MAIN: (Total of {main} licenses issued; Total of {main_used} licenses in use; Total of {main-main_used} licenses available)\n'
            f'Users of GLIDE_SP_DOCKING: (Total of {sp} licenses issued; Total of {sp_used} licenses in use; Total of {sp-sp_used} licenses available)\n')


def test_verified_native_license_units_and_invalid_inventory():
    assert glide_capacity.parse_license_status(status(125,425)) == dict(total=106,available=106)
    assert glide_capacity.parse_license_status(status(532,432,sp_used=4)) == dict(total=108,available=107)
    with pytest.raises(ValueError): glide_capacity.parse_license_status('not a license snapshot')
    with pytest.raises(ValueError): glide_capacity.parse_license_status(status(5,20).replace('Total of 20 licenses available','Total of 21 licenses available'))


def test_whole_compound_states_are_kept_together_and_plan_is_immutable(project):
    args, root, group = project
    result = native.ordinary_plan(dict(input=str(group/'glide_10.in'), ligands=str(group/'ligprep_group.maegz'),
                                      ids=[1,2,3], batch_size=2), structures())
    assert [r['ids'] for r in result['tasks'].values()] == [[1],[2],[3]]
    assert [r['indices'] for r in result['tasks'].values()] == [[1],[2,3],[4]]
    inp=group/'glide_10.in'
    inp.write_text(inp.read_text().replace('PRECISION SP','PRECISION XP'))
    with pytest.raises(ValueError,match='SP protocol'):
        native.ordinary_plan(dict(input=str(inp),ligands=str(group/'ligprep_group.maegz'),
                                  ids=[1,2,3],batch_size=2),structures())


def test_reference_planning_runs_concurrently_and_freezes_in_reference_order(tmp_path, monkeypatch):
    args = SimpleNamespace(db_path=tmp_path/'project.sqlite')
    entries, inputs = [], {}
    for ref in (20, 10):
        folder = tmp_path/f'ref_{ref}'
        folder.mkdir()
        inputs[ref] = folder/'glide.in'
        entries.append((dict(reference_id=ref, group_dir=folder, compounds=[(ref,)]),
                        folder/'ligprep_group.maegz'))
    second_ready = threading.Event()
    completed, frozen = [], []
    owner = threading.get_ident()

    def plan(args, folder, request):
        ref = request['ids'][0]
        if ref == 20:
            assert second_ready.wait(timeout=3)
        completed.append(ref)
        if ref == 10:
            second_ready.set()
        return dict(source=f'shared:{ref}', tasks={}, missing=[])

    def freeze(path, iteration, ref, source, tasks, missing):
        assert threading.get_ident() == owner
        frozen.append((ref, source))

    monkeypatch.setattr(shared.os, 'sched_getaffinity', lambda _: {0, 1}, raising=False)
    monkeypatch.setattr(shared.retry, '_helper', plan)
    monkeypatch.setattr(database, 'glide_observed_batch_size', lambda *args: 50)
    monkeypatch.setattr(database, 'freeze_glide_shared_plan', freeze)
    shared.enroll(args, 1, entries, inputs, 50)
    assert completed == [10, 20]
    assert frozen == [(20, 'shared:20'), (10, 'shared:10')]


@pytest.fixture
def shared_project(project, monkeypatch):
    args, root, group = project
    (group/'glide_job.json').unlink();(group/'best_poses.maegz').unlink()
    args.glide_cpus = 2;args.glide_shared_queue = True
    with database.connect(args.db_path) as conn:
        conn.execute("UPDATE compound SET state='glide_running',docking_score=NULL,failed_stage=NULL,failure_message=NULL WHERE iteration=1")
    plan = native.ordinary_plan(dict(input=str(group/'glide_10.in'), ligands=str(group/'ligprep_group.maegz'),
                                    ids=[1,2,3], batch_size=2), structures())
    database.freeze_glide_shared_plan(args.db_path,1,10,plan['source'],plan['tasks'],plan['missing'])
    launches = []
    @contextmanager
    def batch(suite, *, additional_suites=()):
        def launch(suite, command, directory):
            jid = f'native-{len(launches)}'
            launches.append((jid,command,directory))
            glide_recovery.save_record(directory,dict(job_id=jid,command=[str(x) for x in command],downloaded=False))
            return jid
        yield [],launch
    monkeypatch.setattr(shared,'submission_batch',batch)
    monkeypatch.setattr(shared,'license_capacity',lambda *a:dict(total=100,available=100))
    monkeypatch.setattr(shared,'group_status',lambda *a,**k:'RUNNING')
    monkeypatch.setattr(shared,'job_details',lambda suite,jid,folder:
                        [dict(jobId=jid,status=shared.group_status(suite,folder,None,None,[]))])
    monkeypatch.setattr(shared,'_runtime',lambda *a:None)
    return args,root,group,launches,plan


def test_pool_uses_global_cpu_budget_and_multiple_concurrent_claims(shared_project, capsys):
    args,root,group,launches,plan = shared_project
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    tasks=database.glide_license_retries(args.db_path,1)
    assert len(launches)==2  # serial NJOBS=1 uses one native calculation per slot
    assert sum(t['state']=='running' for t in tasks)==2
    assert sum(t['state']=='pending' for t in tasks)==1
    assert all(c[c.index('-HOST')+1]=='slurm-cpu:1' for _,c,_ in launches)
    assert all(c[c.index('-NJOBS')+1]=='1' for _,c,_ in launches)
    submission_lines = [line for line in capsys.readouterr().out.splitlines() if 'submitting task' in line]
    assert len(submission_lines) == 2
    for task in tasks:
        if task['state'] == 'running':
            # CMPID_2 has two prepared states but is one original compound.
            assert (f'Glide shared pool: submitting task {task["id"]}, reference 10, compounds=1.'
                    in submission_lines)
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    assert len(launches)==2
    with pytest.raises(RuntimeError,match='plan changed'):
        database.freeze_glide_shared_plan(args.db_path,1,10,'changed',plan['tasks'],[])


@pytest.mark.parametrize('slurm_licenses', [1, 0, None])
def test_mixed_pool_uses_independent_licenses_and_collects_from_pinned_server(
        shared_project, monkeypatch, tmp_path, slurm_licenses):
    args, root, _, launches, _ = shared_project
    remote = tmp_path/'share'
    suite = remote/'client'
    args.glide_mixed_backend = dict(primary='slurm-cpu:1', suite=str(suite), cpus=1,
                                   transport=dict(host='primer', shared_root=str(remote)))
    original_fence = shared.submission_batch
    @contextmanager
    def fence(primary, *, additional_suites):
        assert primary == args.schrodinger and additional_suites == (suite,)
        with original_fence(primary) as value:
            yield value
    monkeypatch.setattr(shared, 'submission_batch', fence)
    inventory = []
    def capacity(client):
        inventory.append(client)
        if slurm_licenses is None:
            raise OSError('Slurm license check unavailable')
        return dict(total=1, available=slurm_licenses)
    monkeypatch.setattr(shared, 'license_capacity', capacity)

    shared.service_pass(args, 1, root, 'merge', lambda *a: None)

    assert inventory == [args.schrodinger]
    assert len(launches) == (2 if slurm_licenses else 1)
    if slurm_licenses:
        assert launches[0][1][0] == args.schrodinger/'glide' and 'slurm-cpu:1' in launches[0][1]
    secondary = launches[-1]
    assert secondary[1][0] == suite/'glide' and 'localhost:1' in secondary[1]
    assert '-QARGS' not in secondary[1]
    folder = secondary[2]
    assert folder.is_symlink()
    for field in ('GRIDFILE', 'REF_LIGAND_FILE', 'LIGANDFILE'):
        value = native.fields((folder/'glide.in').read_text())[field]
        assert Path(value).is_relative_to(remote) and Path(value).is_file()
    ready = next(t for t in database.glide_license_retries(args.db_path, 1, state='running')
                 if shared.attempt_directory(root, t) == folder)
    record = glide_recovery.load_record(folder)
    record['downloaded'] = True
    glide_recovery.save_record(folder, record)
    log, out = glide_recovery.output_paths(folder)
    log.write_text('native DONE')
    write_poses(out, [Pose(ready['payload']['ids'][0], -12, index=1)])
    def status_rows(client, jid, directory):
        assert client == (suite if directory == folder else args.schrodinger)
        return [dict(jobId=jid, status='DONE' if directory == folder else 'RUNNING')]
    monkeypatch.setattr(shared, 'job_details', status_rows)
    def group_status(client, directory, *positional, jobs, **kwargs):
        assert client == (suite if directory == folder else args.schrodinger)
        return jobs[0]['status']
    monkeypatch.setattr(shared, 'group_status', group_status)
    shared.reconcile(args, 1, root, 'merge', lambda *a: None)
    assert database.glide_license_retries(args.db_path, 1, task_id=ready['id'], state='done')
    assert len(launches) == (2 if slurm_licenses else 1)


def test_missing_second_server_attempt_link_cannot_switch_backends(shared_project, tmp_path):
    args, root, _, _, _ = shared_project
    args.glide_mixed_backend = dict(suite=str(tmp_path/'client'),
                                   transport=dict(shared_root=str(tmp_path/'share')))
    task = database.glide_license_retries(args.db_path, 1)[0]
    folder = shared.attempt_directory(root, task)
    folder.parent.mkdir(parents=True)
    folder.with_name(folder.name+'.second').touch()
    with pytest.raises(RuntimeError, match='attempt link is missing'):
        shared._attempt_suite(args, folder)


def test_second_server_only_preserves_slurm_job_and_remotely_launches_pending_work(
        shared_project, monkeypatch, tmp_path):
    args, root, _, launches, _ = shared_project
    args.use_slurm, args.glide_cpus = True, 1
    shared.service_pass(args, 1, root, 'merge', lambda *a: None)
    _, command, original = launches[0]
    assert 'slurm-cpu:1' in command
    saved = glide_recovery.load_record(original)
    task_id = database.claim_glide_license_retry(args.db_path, 1, time.time(), max_running=3)
    task = database.glide_license_retries(args.db_path, 1, task_id=task_id)[0]
    prepared = shared.attempt_directory(root, task)
    prepared.mkdir(parents=True)
    (prepared/'glide.in').write_text('local preparation')
    remote = tmp_path/'share'
    args.glide_mixed_backend = dict(primary='slurm-cpu:10', suite=str(remote/'client'), cpus=2,
                                   transport=dict(host='primer', shared_root=str(remote)))
    args.glide_second_only = True
    monkeypatch.setattr(shared, 'license_capacity', lambda *a: pytest.fail('queried Slurm licenses'))

    shared.service_pass(args, 1, root, 'merge', lambda *a: None)

    assert glide_recovery.load_record(original) == saved
    assert len(launches) == 3
    for _, command, attempt in launches[1:]:
        assert command[0] == remote/'client/glide'
        assert 'localhost:1' in command and '-QARGS' not in command
        assert attempt.is_symlink()
    archived = next(prepared.parent.glob(f'{prepared.name}.local-inputs-*'))
    assert (archived/'glide.in').read_text() == 'local preparation'


@pytest.mark.parametrize('mixed', [False, True])
def test_slurm_glide_cap_counts_legacy_reservations_and_excludes_primer(
        shared_project, monkeypatch, tmp_path, mixed):
    args, root, group, launches, _ = shared_project
    args.use_slurm = True
    args.glide_cpus = 400
    if mixed:
        remote = tmp_path/'share'
        args.glide_mixed_backend = dict(primary='slurm-cpu:400', suite=str(remote/'client'), cpus=2,
                                       transport=dict(host='primer', shared_root=str(remote)))
    monkeypatch.setattr(shared, 'license_capacity', lambda *_: dict(total=400, available=400))
    glide_recovery.save_record(group, dict(job_id='legacy', command=['glide', '-HOST', 'slurm-cpu:191'],
                                          downloaded=False))
    shared.service_pass(args, 1, root, 'merge', lambda *a: None)
    shared.service_pass(args, 1, root, 'merge', lambda *a: None)
    hosts = [command[command.index('-HOST')+1] for _, command, _ in launches]
    assert hosts.count('slurm-cpu:1') == 1
    assert hosts.count('localhost:1') == (2 if mixed else 0)


def test_pool_honors_licenses_and_retains_uncertain_launch(shared_project,monkeypatch):
    args,root,group,launches,_=shared_project
    monkeypatch.setattr(shared,'license_capacity',lambda *a:dict(total=1,available=1))
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    assert len(launches)==1
    task=next(t for t in database.glide_license_retries(args.db_path,1) if t['state']=='running')
    folder=shared.attempt_directory(root,task)
    record=glide_recovery.load_record(folder);record['job_id']=None;glide_recovery.save_record(folder,record)
    monkeypatch.setattr(shared,'license_capacity',lambda *a:dict(total=100,available=100))
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    assert len(launches)==1


def test_license_shortage_waits_without_claiming_and_refills_when_available(shared_project, monkeypatch, capsys):
    args,root,_,launches,_ = shared_project
    inventory = [dict(total=2,available=0), dict(total=2,available=2)]
    monkeypatch.setattr(shared, 'license_capacity', lambda *a: inventory.pop(0))
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    assert not launches
    assert database.glide_queue_counts(args.db_path,1,0) == dict(pending=3,running=0,done=0,ready=3)
    assert 'waiting for free licenses; recheck in 30s.' in capsys.readouterr().out
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    assert len(launches) == 2


def test_multiple_claimers_respect_one_global_limit(shared_project):
    args,_,_,_,_=shared_project
    with ThreadPoolExecutor(max_workers=3) as pool:
        claims=list(pool.map(lambda _:database.claim_glide_license_retry(args.db_path,1,0,max_running=2),range(3)))
    assert len({x for x in claims if x is not None})==2
    assert claims.count(None)==1


def test_terminal_native_capacity_is_separate_from_unpublished_scores(shared_project):
    args, root, _, _, _ = shared_project
    shared.service_pass(args, 1, root, 'merge', lambda *a:None)
    task = database.glide_license_retries(args.db_path, 1, state='running')[0]
    record = glide_recovery.load_record(shared.attempt_directory(root, task))
    with pytest.raises(ValueError, match='complete terminal native tree'):
        database.record_glide_native_terminal(args.db_path, task, record['job_id'], [
            dict(jobId=record['job_id'], status='DONE'), dict(jobId='child', status='RUNNING')])
    assert not database.glide_terminal_reservations(args.db_path, 1)
    database.record_glide_native_terminal(args.db_path, task, record['job_id'],
                                         [dict(jobId=record['job_id'], status='DONE')])
    assert database.claim_glide_license_retry(args.db_path, 1, time.time(), max_running=2) is None
    with ThreadPoolExecutor(max_workers=3) as pool:
        claims = list(pool.map(lambda _:database.claim_glide_license_retry(
            args.db_path, 1, time.time(), max_running=2, computing_only=True), range(3)))
    assert sum(v is not None for v in claims) == 1
    assert database.glide_queue_counts(args.db_path, 1, 0)['running'] == 3
    assert database.docking_completion_reason(args.db_path, 1, 3) is not None
    with database.connect(args.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM compound WHERE iteration=1 AND docking_score IS NOT NULL').fetchone()[0] == 0


def test_terminal_evidence_cannot_release_a_new_retry_attempt(shared_project):
    args, root, _, _, _ = shared_project
    tid = database.claim_glide_license_retry(args.db_path, 1, 0, max_running=1)
    task = database.glide_license_retries(args.db_path, 1, task_id=tid)[0]
    database.record_glide_native_terminal(args.db_path, task, 'old', [dict(jobId='old', status='FAILED')])
    database.finish_glide_license_retry(args.db_path, tid, license_error=True, now=0)
    # Retire the two ordinary tasks, so the retry is next after its cooldown.
    for _ in range(2):
        other = database.claim_glide_license_retry(args.db_path, 1, 0)
        database.finish_glide_license_retry(args.db_path, other)
    assert database.claim_glide_license_retry(args.db_path, 1, 31) == tid
    assert database.glide_license_retries(args.db_path, 1, task_id=tid)[0]['attempts'] == 2
    assert not database.glide_terminal_reservations(args.db_path, 1)
    with pytest.raises(RuntimeError, match='attempt changed'):
        database.record_glide_native_terminal(args.db_path, task, 'old', [dict(jobId='old', status='DONE')])


def test_continuous_refill_does_not_wait_for_slow_result_collection(shared_project, monkeypatch):
    args, root, _, launches, _ = shared_project
    initial = threading.Event()
    refilled = threading.Event()
    original = shared.c.submit_glide
    def submit(*a, **kw):
        result = original(*a, **kw)
        if len(launches) >= 2:
            initial.set()
        if len(launches) >= 3:
            refilled.set()
        return result
    def collect(*a, wakeup=None, **kw):
        assert initial.wait(3)
        task = database.glide_license_retries(args.db_path, 1, state='running')[0]
        record = glide_recovery.load_record(shared.attempt_directory(root, task))
        database.record_glide_native_terminal(args.db_path, task, record['job_id'],
                                             [dict(jobId=record['job_id'], status='DONE')])
        wakeup.set()
        assert refilled.wait(3), 'new launch waited for unrelated score/pose collection'
        raise RuntimeError('verified refill before collection')
    monkeypatch.setattr(shared.c, 'submit_glide', submit)
    monkeypatch.setattr(shared, 'reconcile', collect)
    monkeypatch.setattr(shared, 'GLIDE_SHARED_POLL_SECONDS', .01)
    with pytest.raises(RuntimeError, match='verified refill before collection'):
        shared.service(args, 1, root, 'merge', lambda *a:None)
    assert len(launches) == 3
    assert database.glide_queue_counts(args.db_path, 1, 0)['done'] == 0
    assert not any(t.name.startswith('glide-shared-collector') for t in threading.enumerate())


def test_claimed_wave_prepares_inputs_concurrently_but_launches_serially(shared_project, monkeypatch):
    args, root, _, launches, _ = shared_project
    prepare = shared.retry._helper
    barrier = threading.Barrier(2)
    owner = threading.get_ident()
    threads = []
    def helper(*a, **kw):
        threads.append(threading.get_ident())
        barrier.wait(3)
        return prepare(*a, **kw)
    submit = shared.c.submit_glide
    def launch(*a, **kw):
        assert threading.get_ident() == owner
        return submit(*a, **kw)
    monkeypatch.setattr(shared.retry, '_helper', helper)
    monkeypatch.setattr(shared.c, 'submit_glide', launch)
    shared.service_pass(args, 1, root, 'merge', lambda *a:None)
    assert len(set(threads)) == 2 and owner not in threads
    assert len(launches) == 2


def test_batch_ordinals_share_capacity_across_references(shared_project):
    args,_,_,_,plan=shared_project
    with database.connect(args.db_path) as conn:
        conn.execute("INSERT INTO compound(id,name,smiles,iteration,state) VALUES(20,'REF20','C',0,'reference')")
        for cid in (4,5):
            conn.execute("INSERT INTO compound(id,name,smiles,iteration,state,similar_to) VALUES(?,?,?,1,'glide_running',20)",
                         (cid,f'CMPID_{cid}','CC'))
    first=next(iter(plan['tasks'].values()))
    tasks={f'glide_batch_{i:06d}':dict(first,ids=[cid]) for i,cid in enumerate((4,5),1)}
    database.freeze_glide_shared_plan(args.db_path,1,20,'second-reference',tasks,[])
    order=[]
    for _ in range(5):
        task_id=database.claim_glide_license_retry(args.db_path,1,0,max_running=5)
        task=database.glide_license_retries(args.db_path,1,task_id=task_id)[0]
        order.append(task['payload']['ids'][0])
    assert order==[1,4,2,5,3]


def test_free_slot_refills_without_waiting_for_other_active_jobs(shared_project):
    args,root,_,launches,_=shared_project
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    tasks=database.glide_license_retries(args.db_path,1,state='running')
    database.finish_glide_license_retry(args.db_path,tasks[0]['id'],license_error=True,now=time.time())
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    assert len(launches)==3
    counts=database.glide_queue_counts(args.db_path,1,time.time())
    assert counts==dict(pending=1,running=2,done=0,ready=0)
    failed=database.glide_license_retries(args.db_path,1,task_id=tasks[0]['id'])[0]
    assert failed['kind']=='license' and failed['attempts']==1


def test_zero_and_expired_capacity_hints_refresh_inventory(shared_project,monkeypatch):
    args,root,_,launches,_=shared_project
    hint=[0,time.monotonic()]
    shared.service_pass(args,1,root,'merger',lambda *a:None,capacity_hint=hint)
    assert len(launches)==2 and hint[0]==2
    called=[]
    monkeypatch.setattr(shared,'license_capacity',lambda *a:called.append(True) or dict(total=100,available=100))
    shared.service_pass(args,1,root,'merger',lambda *a:None,capacity_hint=hint)
    assert not called
    hint[1]-=31
    shared.service_pass(args,1,root,'merger',lambda *a:None,capacity_hint=hint)
    assert called==[True] and len(launches)==2


def test_group_pose_publication_and_root_barrier_survive_crash(shared_project,monkeypatch):
    args,root,group,launches,_=shared_project
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    tasks=database.glide_license_retries(args.db_path,1)
    for task in tasks:
        if task['state']!='running':continue
        folder=shared.attempt_directory(root,task);record=glide_recovery.load_record(folder)
        record['downloaded']=True;glide_recovery.save_record(folder,record)
        log,output=glide_recovery.output_paths(folder);log.write_text('native DONE')
        poses=[Pose(cid,-10-cid,index=i+1) for i,cid in enumerate(task['payload']['ids'])]
        # All states of CMPID_2 are consecutive; its first state is input 1.
        write_poses(output,poses)
    monkeypatch.setattr(shared,'group_status',lambda *a,**k:'DONE')
    def broken(*a):raise OSError('root publication interrupted')
    with pytest.raises(OSError):shared.reconcile(args,1,root,'merge',broken)
    assert database.glide_shared_publication(args.db_path,1)
    assert database.docking_completion_reason(args.db_path,1,3) is not None
    with database.connect(args.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM compound WHERE iteration=1 AND docking_score IS NOT NULL').fetchone()[0]==2
    called=[];shared.reconcile(args,1,root,'merge',lambda *a:called.append(True))
    assert called==[True] and not database.glide_shared_publication(args.db_path,1)


def test_runtime_feedback_only_changes_new_plans(shared_project):
    args,_,_,_,plan=shared_project
    task=database.glide_license_retries(args.db_path,1)[0];task['attempts']=1
    database.record_glide_batch_runtime(args.db_path,task,1,120)
    assert database.glide_observed_batch_size(args.db_path,2,24,300)==2
    assert database.glide_observed_batch_size(args.db_path,1,24,300)==24
    assert database.glide_shared_references(args.db_path,1)=={10}


def test_serial_timeout_log_shows_task_and_original_compounds(shared_project, monkeypatch, capsys):
    args, root, _, _, _ = shared_project
    shared.service_pass(args, 1, root, 'merger', lambda *a: None)
    tasks = database.glide_license_retries(args.db_path, 1, state='running')
    task = next(task for task in tasks if task['payload']['ids'] == [2])
    assert len(task['payload']['indices']) == 2
    folder = shared.attempt_directory(root, task)
    job_id = glide_recovery.load_record(folder)['job_id']
    monkeypatch.setattr(shared, 'group_status', glide_recovery.group_status)
    monkeypatch.setattr(shared, 'job_details', lambda suite, jid, folder: [
        dict(jobId=jid, status='RUNNING', timeStarted='1970-01-01T00:00:01Z')
        if jid == job_id else dict(jobId=jid, status='SUBMITTED')])
    calls = []
    monkeypatch.setattr(glide_recovery, '_native_recovery_command',
                        lambda command, *args: calls.append(command))

    shared.reconcile(args, 1, root, 'merger', lambda *a: None)

    assert [command[1:] for command in calls] == [['stop', job_id]]
    lines = [line for line in capsys.readouterr().out.splitlines() if 'timeout' in line]
    assert lines == [f"Glide task {task['id']}: 1800s timeout (compounds=1); stopping."]


def test_timed_out_serial_batch_imports_fresh_partial_poses(shared_project,monkeypatch):
    args,root,_,_,_=shared_project
    shared.service_pass(args,1,root,'merger',lambda *a:None)
    task=database.glide_license_retries(args.db_path,1,state='running')[0]
    folder=shared.attempt_directory(root,task)
    record=glide_recovery.load_record(folder)
    record.update(downloaded=True,timeout_requested_at=1)
    glide_recovery.save_record(folder,record)
    log,output=glide_recovery.output_paths(folder)
    log.write_text('Native job stopped at timeout')
    write_poses(output,[Pose(999,-99,index=1)])  # cached output cannot establish a result
    fresh=folder/'downloaded_lib.maegz'
    write_poses(fresh,[Pose(1,-11,index=1)])
    monkeypatch.setattr(shared,'group_status',lambda suite,directory,*a,**k:'STOPPED' if directory==folder else 'RUNNING')
    monkeypatch.setattr(shared,'timeout_pose_files',lambda *a:[fresh])
    shared.reconcile(args,1,root,'merger',lambda *a:None)
    with database.connect(args.db_path) as conn:
        assert conn.execute('SELECT state,docking_score FROM compound WHERE id=1').fetchone()==('docked',-11)
    assert glide_recovery.load_record(folder)['timeout_results_imported']
    assert database.glide_queue_counts(args.db_path,1,0)['running']==1


def test_worker_discovers_queue_and_publication_without_unscored_compound_states(shared_project):
    args,_,_,_,_=shared_project
    with database.connect(args.db_path) as conn:
        conn.execute("UPDATE compound SET state='failed',failed_stage='glide' WHERE iteration=1")
    assert database.find_iteration_for_state('glide',args.db_path)==1
    with database.connect(args.db_path) as conn:
        conn.execute("UPDATE glide_license_retry SET state='done'")
    database.glide_shared_publication(args.db_path,1,True)
    assert database.find_iteration_for_state('glide',args.db_path)==1
    database.glide_shared_publication(args.db_path,1,False)
    assert database.find_iteration_for_state('glide',args.db_path) is None


def test_native_batch_fence_cannot_escape_context_or_duplicate_identity(tmp_path,monkeypatch):
    calls=[]
    @contextmanager
    def fence(*a):yield []
    monkeypatch.setattr(glide_recovery,'submission_guard',fence)
    monkeypatch.setattr(glide_recovery.subprocess,'run',lambda *a,**k:type('R',(),dict(stdout='JobId: saved\n',stderr=''))())
    with glide_recovery.submission_batch('/suite') as (live,launch):
        folder=tmp_path/'one';folder.mkdir()
        launch('/suite',['/suite/glide','input.in'],folder)
        assert len(live)==1
        with pytest.raises(RuntimeError,match='live external'):
            launch('/suite',['/suite/glide','input.in'],folder)
    with pytest.raises(RuntimeError,match='Expired'):
        launch('/suite',['/suite/glide','input.in'],folder)


def test_glide_fills_each_ssh_budget_and_rejects_repointed_attempt(shared_project, monkeypatch, tmp_path):
    args, root, _, launches, _ = shared_project
    endpoints = []
    for hostname in ('primer', 'primer1', 'primer2'):
        share = tmp_path/hostname
        endpoints.append(dict(primary='', suite=str(share/'client'), cpus=1,
                              transport=dict(host=hostname, shared_root=str(share),
                                             remote_root=f'/exports/{hostname}')))
    args.glide_mixed_backend = dict(endpoints[0], additional=endpoints[1:])
    args.glide_second_only = True
    monkeypatch.setattr(shared, 'license_capacity', lambda *a: pytest.fail('queried Slurm licenses'))

    shared.service_pass(args, 1, root, 'merge', lambda *a: None)
    assert [command[0] for _, command, _ in launches] == [Path(e['suite'])/'glide' for e in endpoints]
    for (_, command, folder), endpoint in zip(launches, endpoints):
        assert 'localhost:1' in command
        assert shared._attempt_suite(args, folder) == Path(endpoint['suite'])
        for name in ('GRIDFILE', 'REF_LIGAND_FILE', 'LIGANDFILE'):
            value = Path(native.fields((folder/'glide.in').read_text())[name])
            assert not value.is_absolute() and (folder/value).is_file()
    shared.service_pass(args, 1, root, 'merge', lambda *a: None)
    assert len(launches) == 3

    folder = launches[1][2]
    moved = shared._second_attempt(endpoints[0], folder)
    moved.mkdir(parents=True)
    folder.unlink()
    folder.symlink_to(moved, target_is_directory=True)
    with pytest.raises(RuntimeError, match='missing or changed'):
        shared._attempt_suite(args, folder)
