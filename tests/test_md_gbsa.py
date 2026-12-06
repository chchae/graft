"""Workflow regressions; mocked energies do not validate scientific calculations."""
from graft import completion
import json
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest
from graft import _core, database, driver, md_gbsa, md_gbsa_native as native
from graft.config import md_gbsa_settings
from graft.paths import stage_directory
from graft.states import CompoundState as State


@pytest.fixture
def db(tmp_path):
    path=tmp_path/'project.sqlite'
    with database.connect(path) as conn:
        _core.create_sqlite_schema(conn)
        conn.executemany('INSERT INTO compound(name,smiles,iteration,state,docking_score,prime_gbsa_score) '
                         'VALUES (?,\'C\',1,?,?,?)',
                         [(f'cmp{i}',State.PRIME_GBSA_DONE,-10+i,-60+i) for i in range(4)])
    return path


def freeze(db, **kw):
    settings=dict(protocol=dict(snapshots=20),replicates=1,root='/immutable')
    return database.freeze_md_gbsa_selection(db,1,settings,target_count=4,prime_count=4,**kw)


def result(cid,score):
    return dict(id=cid,mean=score,std=0.,snapshots=[dict(frame=i,score=score) for i in range(20)])


def test_final_prime_selection_is_frozen_before_claim_and_no_refill(db):
    saved=freeze(db)
    assert saved['ids']==[1,2]
    with database.connect(db) as conn:
        assert conn.execute('SELECT state FROM compound WHERE id=1').fetchone()[0]==State.MD_GBSA_RUNNING
        conn.execute('UPDATE compound SET prime_gbsa_score=-200 WHERE id=4')
        conn.execute('UPDATE compound SET state=?,failed_stage=? WHERE id=1',(State.FAILED,'md_gbsa'))
    assert freeze(db,count=4)['ids']==[1,2]
    assert database.md_gbsa_completion_reason(db,1)
    database.store_md_gbsa_result(db,1,2,result(2,-70))
    assert database.md_gbsa_completion_reason(db,1) is None
    assert 'need 2' in database.md_gbsa_completion_reason(db,1,2)


def test_versioned_default_does_not_rewrite_existing_native_selection(db):
    old = dict(protocol=dict(snapshots=20), replicates=1, root='/immutable',
               suite='/share/opt/schrodinger/saved-installation')
    saved = database.freeze_md_gbsa_selection(db, 1, old, target_count=4, prime_count=4)
    changed = old | {'suite': md_gbsa_settings({})['md_gbsa_schrodinger']}
    assert changed['suite'] == '/share/opt/schrodinger/2026-1'
    assert database.freeze_md_gbsa_selection(db, 1, changed, target_count=4, prime_count=4) == saved
    assert database.md_gbsa_selection(db, 1)['settings']['suite'] == old['suite']


def test_output_work_default_preserves_existing_remote_selection(db, tmp_path):
    old = dict(protocol=dict(snapshots=20), replicates=1,
               root='/homes1/user/graft-md-gbsa-runs/old-run',
               helper='/homes1/user/graft-md-gbsa-runs/old-run/native.py')
    saved = database.freeze_md_gbsa_selection(db, 1, old, target_count=4, prime_count=4)
    changed = md_gbsa_settings({'out-dir': 'output'}, tmp_path)['md_gbsa_remote_work_dir']
    proposed = old | dict(root=changed+'/new-run', helper=changed+'/new-run/native.py')
    assert database.freeze_md_gbsa_selection(db, 1, proposed, target_count=4, prime_count=4) == saved
    assert database.md_gbsa_selection(db, 1)['settings'] == old


def startup_restart_case(db):
    settings = dict(protocol=dict(snapshots=20), replicates=1, root='/old', helper='/old/native.py',
                    suite='/share/opt/schrodinger/saved-installation', source_sha256='same', helper_sha256='same')
    old = database.freeze_md_gbsa_selection(db,1,settings,target_count=4,prime_count=4)
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET state=?,failed_stage=? WHERE id IN (1,2)', (State.FAILED,'md_gbsa'))
    database.enable_md_cycle_retries(db,1)
    for cid, token in database.score_retry_requests(db,1,'md_gbsa'):
        database.finish_score_retry(db,1,'md_gbsa',cid,token,rearm=False)
    new = settings | dict(root='/new',helper='/new/native.py',suite='/share/opt/schrodinger/default')
    evidence = [dict(id=cid,replica=0,record=dict(job_id=str(cid)),jobs=[dict(jobId=str(cid),status='FAILED',
                    statusChangeReason='JOB_SUPERVISOR_NOT_STARTED',timeStarted=None)]) for cid in old['ids']]
    return old,new,evidence


def test_explicit_unstarted_md_restart_preserves_ranking_backup_and_retry_budget(db,tmp_path):
    old,new,evidence = startup_restart_case(db)
    with database.connect(db) as conn:
        unrelated = conn.execute('SELECT * FROM compound WHERE id>2 ORDER BY id').fetchall()
        retries = conn.execute('SELECT * FROM score_restart_retry ORDER BY compound_id').fetchall()
    backup = tmp_path/'before.sqlite'
    result = database.restart_unstarted_md_selection(db,1,old,new,evidence,backup)
    assert result == dict(ids=old['ids'],settings=new)
    assert database.md_gbsa_selection(backup,1)==old
    assert database.md_gbsa_completion_reason(db,1) is not None
    with database.connect(db) as conn:
        assert conn.execute('SELECT * FROM compound WHERE id>2 ORDER BY id').fetchall()==unrelated
        assert conn.execute('SELECT * FROM score_restart_retry ORDER BY compound_id').fetchall()==retries
        assert conn.execute('SELECT DISTINCT state FROM compound WHERE id<=2').fetchall()==[(State.MD_GBSA_RUNNING,)]
        assert conn.execute('SELECT previous_selection FROM md_startup_restart_history').fetchone()[0]==json.dumps(old)
    with pytest.raises(RuntimeError,match='selection changed'):
        database.restart_unstarted_md_selection(db,1,old,new,evidence,tmp_path/'again.sqlite')


@pytest.mark.parametrize('problem',['active','started','different_failure','missing','science','same_root','scored','pending_retry'])
def test_unstarted_md_restart_refuses_unsafe_or_changed_work(db,tmp_path,problem):
    old,new,evidence = startup_restart_case(db)
    if problem=='active':evidence[0]['jobs'][0]['status']='RUNNING'
    elif problem=='started':evidence[0]['jobs'][0]['timeStarted']='2026-11-06T01:00:00Z'
    elif problem=='different_failure':evidence[0]['jobs'][0]['statusChangeReason']='OTHER'
    elif problem=='missing':evidence.pop()
    elif problem=='science':new=copy.deepcopy(new);new['protocol']['snapshots']=10
    elif problem=='same_root':new['root']=old['settings']['root']
    else:
        with database.connect(db) as conn:
            if problem=='scored':conn.execute('UPDATE compound SET md_gbsa_score=-42 WHERE id=1')
            else:conn.execute("UPDATE score_restart_retry SET pending=1 WHERE compound_id=1")
    backup=tmp_path/'blocked.sqlite'
    with pytest.raises(RuntimeError):database.restart_unstarted_md_selection(db,1,old,new,evidence,backup)
    assert database.md_gbsa_selection(db,1)==old
    assert not backup.exists()


@pytest.mark.parametrize('state', [State.GLIDE_RUNNING,State.PRIME_GBSA_RUNNING,State.AMBER_RUNNING])
def test_no_selection_while_upstream_runs(db,state):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET state=? WHERE id=4',(state,))
    with pytest.raises(RuntimeError,match='waiting'):
        freeze(db)
    assert database.md_gbsa_selection(db,1) is None


def test_complete_ensemble_drives_elites_and_fep_without_overwriting_prime(db):
    freeze(db)
    database.store_md_gbsa_result(db,1,1,result(1,-50))
    database.store_md_gbsa_result(db,1,2,result(2,-80))
    assert [r[0] for r in database.iteration_md_gbsa_elites(db,1,2)]==[2,1]
    fep=database.fep_candidates(db,1,2,target_count=4,prime_count=4)
    assert [r['id'] for r in fep]==[2,1]
    assert all(r['ranking_source']=='md' for r in fep)
    assert fep[0]['prime_gbsa_score']==-59
    assert fep[0]['md_gbsa_score']==-80
    with database.connect(db) as conn:
        assert conn.execute('SELECT md_gbsa_snapshots,md_gbsa_std FROM compound WHERE id=2').fetchone()==(20,0)


def test_no_partial_ensemble_or_prime_fallback(db):
    freeze(db)
    with pytest.raises(RuntimeError,match='waiting'):
        database.fep_candidates(db,1,1,target_count=4,prime_count=4)
    partial=result(1,-50);partial['snapshots'].pop()
    with pytest.raises(ValueError,match='Incomplete'):
        database.store_md_gbsa_result(db,1,1,partial)
    assert database.md_gbsa_rows(db,1)[1][1] is None


def test_conflicting_results_rejected_but_identical_retry_is_safe(db):
    freeze(db)
    database.store_md_gbsa_result(db,1,1,result(1,-50))
    database.store_md_gbsa_result(db,1,1,result(1,-50))
    with pytest.raises(ValueError,match='Conflicting'):
        database.store_md_gbsa_result(db,1,1,result(1,-51))


def test_frozen_fep_is_not_silently_replaced_by_md(db):
    old=database.fep_candidates(db,1,2,target_count=4,prime_count=4)
    freeze(db)
    for cid in (1,2):
        database.store_md_gbsa_result(db,1,cid,result(cid,-50))
    with pytest.raises(RuntimeError,match='predates MD'):
        database.fep_candidates(db,1,2,target_count=4,prime_count=4)
    assert database.fep_candidates(db,1,2,for_import=True)[0]['id']==old[0]['id']


def test_enabled_driver_backfills_only_latest_and_recovers_when_disabled(db):
    args=SimpleNamespace(db_path=db,output=db.parent,target_count=4,prime_gbsa_input_count=4,
                         max_iteration=3,md_gbsa_enabled=True)
    assert driver.choose_iteration(args)==1
    freeze(db);args.md_gbsa_enabled=False
    assert driver.choose_iteration(args)==1
    for cid in (1,2):
        database.store_md_gbsa_result(db,1,cid,result(cid,-50))
    assert driver.choose_iteration(args)==2
    assert [s[0] for s in driver.build_stages(False,True,False,True)][-3:]==['prime_gbsa','md-gbsa','fep']


def test_flag_disabled_leaves_no_remote_work(db,monkeypatch):
    monkeypatch.setattr(md_gbsa,'ssh',lambda *a,**kw:pytest.fail('unexpected SSH'))
    md_gbsa.run(SimpleNamespace(db_path=db,md_gbsa_enabled=False),1)


@pytest.mark.parametrize('iteration,state,score', [
    (1, State.DRUGLIKE_REJECTED, None),
    (1, State.FAILED, None),
    (1, State.FAILED, -50.0),
    (0, State.FAILED, None),
])
def test_no_md_candidates_reports_blocker_before_source_or_remote_work(db, monkeypatch, capsys,
                                                                     iteration, state, score):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET iteration=?,state=?,docking_score=NULL,prime_gbsa_score=?',
                     (iteration, state, score))
        before = conn.execute('SELECT * FROM compound ORDER BY id').fetchall()
    monkeypatch.setattr(completion, 'external_completion_reason', lambda *a: None)
    monkeypatch.setattr('graft.prime_gbsa_async.load_job', lambda *a: None)
    monkeypatch.setattr(md_gbsa, 'settings_for', lambda *a: pytest.fail('Inspected nonexistent Prime file'))
    monkeypatch.setattr(md_gbsa, 'ssh', lambda *a, **kw: pytest.fail('Contacted remote host'))
    monkeypatch.setattr(md_gbsa, 'upload', lambda *a, **kw: pytest.fail('Uploaded MD inputs'))
    args = SimpleNamespace(db_path=db, output=db.parent, md_gbsa_enabled=True,
                           target_count=4, prime_gbsa_input_count=4)
    md_gbsa.run(args, iteration)
    assert 'no eligible compounds' in capsys.readouterr().out
    assert database.md_gbsa_selection(db, iteration) is None
    assert 'no eligible compounds' in database.stage_completion_reason(db, iteration, 'md-gbsa', 4, 4)
    assert database.md_gbsa_completion_reason(db, iteration) is not None
    with database.connect(db) as conn:
        assert conn.execute('SELECT * FROM compound ORDER BY id').fetchall() == before


@pytest.mark.parametrize('state', [State.GLIDE_RUNNING, State.PRIME_GBSA_RUNNING, State.AMBER_RUNNING])
def test_md_worker_waits_for_upstream_before_inspecting_source(db, monkeypatch, capsys, state):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET state=?,prime_gbsa_score=NULL WHERE id=4', (state,))
    monkeypatch.setattr(completion, 'external_completion_reason', lambda *a: None)
    monkeypatch.setattr('graft.prime_gbsa_async.load_job', lambda *a: None)
    monkeypatch.setattr(md_gbsa, 'settings_for', lambda *a: pytest.fail('Inspected source while upstream pending'))
    monkeypatch.setattr(md_gbsa, 'ssh', lambda *a, **kw: pytest.fail('Contacted remote host'))
    args = SimpleNamespace(db_path=db, output=db.parent, md_gbsa_enabled=True,
                           target_count=4, prime_gbsa_input_count=4)
    md_gbsa.run(args, 1)
    assert 'MD-GBSA waiting:' in capsys.readouterr().out
    assert database.md_gbsa_selection(db, 1) is None


def test_eligible_md_candidates_still_require_final_prime_coordinates(db, monkeypatch):
    monkeypatch.setattr(completion, 'external_completion_reason', lambda *a: None)
    monkeypatch.setattr('graft.prime_gbsa_async.load_job', lambda *a: None)
    monkeypatch.setattr(md_gbsa, 'ssh', lambda *a, **kw: pytest.fail('Contacted remote host without source'))
    args = SimpleNamespace(db_path=db, output=db.parent, md_gbsa_enabled=True,
                           target_count=4, prime_gbsa_input_count=4)
    with pytest.raises(RuntimeError, match='Missing final optimized Prime complex file'):
        md_gbsa.run(args, 1)
    assert database.md_gbsa_selection(db, 1) is None


@pytest.mark.parametrize('key,value', [
    ('snapshots',0),('snapshots',-1),('snapshots',True),('snapshots',20.0),('snapshots','20'),
    ('production-ns',0),('production-ns',float('nan')),
    ('equilibration-ns',-1),('replicates',False),('gpus',21),('cpus',385),('input-ratio',1.1),
    ('input-count',0),('analysis-start-fraction',1),('gpu-host','-bad'),('schrodinger','relative'),
])
def test_protocol_validation(key,value):
    with pytest.raises(ValueError,match='md-gbsa'):
        md_gbsa_settings({'md-gbsa-'+key:value})


@pytest.mark.parametrize('count',[1,2,5,19,20,100,101,1000000])
def test_snapshot_count_accepts_any_positive_integer(count):
    assert md_gbsa_settings({'md-gbsa-snapshots':count})['md_gbsa_snapshots']==count
    assert md_gbsa_settings({})['md_gbsa_snapshots']==20


@pytest.mark.parametrize('count',[1,2,5,20,101])
def test_snapshot_selection_is_distinct_and_single_frame_is_final(count):
    times=list(range(1001))
    protocol=dict(production_ns=1,analysis_start_fraction=.2,snapshots=count)
    indices=native.snapshot_indices(times,protocol)
    assert len(indices)==len(set(indices))==count
    assert indices[-1]==1000
    if count==1:
        assert indices==[1000]
    else:
        assert indices[0]==200


def test_snapshot_selection_still_rejects_short_or_insufficient_trajectories():
    protocol=dict(production_ns=1,analysis_start_fraction=.2,snapshots=1)
    with pytest.raises(ValueError,match='incomplete'):
        native.snapshot_indices([0,100],protocol)
    with pytest.raises(ValueError,match='Not enough distinct'):
        native.snapshot_indices([0,1000],dict(protocol,snapshots=2))


@pytest.mark.parametrize('count',[1,5,101])
def test_native_collector_handles_arbitrary_snapshot_count(tmp_path,monkeypatch,count):
    import sys
    import statistics
    structures=[SimpleNamespace(title=f'CMPID_1_FRAME_{i:04d}',
                    property={'r_psp_MMGBSA_dG_Bind':-float(i+1)}) for i in range(count)]
    monkeypatch.setitem(sys.modules,'schrodinger',SimpleNamespace(
        structure=SimpleNamespace(StructureReader=lambda path:iter(structures))))
    native.save(tmp_path/'identity.json',{'id':1})
    native.save(tmp_path/'frames.json',[dict(frame=i,time_ps=i,ligand_rmsd=.5) for i in range(count)])
    for phase in ('md','prime'):
        (tmp_path/phase).mkdir()
        native.save(tmp_path/phase/(phase+'.job.json'),{'job_id':phase})
    data=native.collect_scores(tmp_path,dict(snapshots=count))
    assert data['mean']==statistics.mean(-float(i+1) for i in range(count))
    assert data['std']==(statistics.stdev(-float(i+1) for i in range(count)) if count>1 else 0.)
    assert len(data['snapshots'])==count
    assert json.loads((tmp_path/'result.json').read_text())['std']==data['std']


def test_single_snapshot_db_validation_and_storage(db):
    settings=dict(protocol=dict(snapshots=1),replicates=1,root='/immutable')
    database.freeze_md_gbsa_selection(db,1,settings,count=1,target_count=4,prime_count=4)
    data=dict(id=1,mean=-50.,std=0.,snapshots=[dict(frame=0,score=-50.)])
    with pytest.raises(ValueError,match='standard deviation'):
        database.store_md_gbsa_result(db,1,1,dict(data,std=1.))
    database.store_md_gbsa_result(db,1,1,data)
    with database.connect(db) as conn:
        assert conn.execute('SELECT md_gbsa_score,md_gbsa_std,md_gbsa_snapshots FROM compound WHERE id=1').fetchone()==(-50.,0.,1)


def test_unknown_native_launch_never_resubmits(tmp_path,monkeypatch):
    command=['native','input']
    native.save(tmp_path/'md.job.json',dict(command=command,job_id=None,launching=True))
    monkeypatch.setattr(native.subprocess,'Popen',lambda *a,**kw:pytest.fail('duplicate submission'))
    monkeypatch.setattr(native.subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=1,stdout='',stderr='No jobs matching your search criteria were found.'))
    assert native.poll_job(tmp_path,'md',command,Path('/suite'))['status']=='pending'


def test_parent_done_is_insufficient_with_live_child(tmp_path,monkeypatch):
    native.save(tmp_path/'md.job.json',dict(command=['native'],job_id='saved'))
    monkeypatch.setattr(native,'native_rows',lambda *a:[dict(jobId='saved',status='DONE'),dict(jobId='child',status='RUNNING')])
    monkeypatch.setattr(native.subprocess,'run',lambda *a,**kw:pytest.fail('download of live job'))
    assert native.poll_job(tmp_path,'md',['native'],Path('/suite'))['status']=='running'


def test_zero_exit_and_cached_output_do_not_prove_completion(tmp_path,monkeypatch):
    native.save(tmp_path/'md.job.json',dict(command=['native'],job_id='saved',client_exit=0))
    (tmp_path/'md-out.cms').touch()
    monkeypatch.setattr(native,'native_rows',lambda *a:[dict(jobId='saved',status='FAILED')])
    assert native.poll_job(tmp_path,'md',['native'],Path('/suite'))['status']=='failed'


def test_preparation_refuses_changed_source_before_transfer(tmp_path,monkeypatch):
    settings=dict(root='/remote',ssh_host='slurm',source=str(tmp_path/'source'),source_sha256='wrong',helper_sha256='wrong')
    (tmp_path/'source').write_text('modified')
    monkeypatch.setattr(md_gbsa,'ssh',lambda *a,**kw:'')
    with pytest.raises(RuntimeError,match='Frozen MD input changed'):
        md_gbsa.prepare(settings,[1])


def test_md_output_keeps_legacy_fep_but_new_fep_follows_md(tmp_path):
    assert stage_directory(tmp_path,1,'fep').name=='09-fep'
    stage_directory(tmp_path,1,'md_gbsa').mkdir(parents=True)
    assert stage_directory(tmp_path,1,'fep').name=='10-fep'
    (tmp_path/'iter01/09-fep').mkdir()
    assert stage_directory(tmp_path,1,'fep').name=='09-fep'
    (tmp_path/'iter01/10-fep').mkdir()
    with pytest.raises(RuntimeError,match='Ambiguous'):
        stage_directory(tmp_path,1,'fep')


def test_remote_prime_fences_local_prime_and_glide_but_allows_md_recovery(monkeypatch):
    from graft import schrodinger_guard as guard
    remote=dict(jobId='remote-prime',jobName='prime_mmgbsa',graft_md_remote=True)
    monkeypatch.setattr(guard,'active_jobs',lambda suite:[remote])
    for stage in ('glide','prime_gbsa'):
        with pytest.raises(guard.SubmissionBlocked,match='prime_gbsa still active'):
            with guard.submission_guard('/suite',stage):
                pytest.fail('conflicting launch admitted')
    with guard.submission_guard('/suite','prime_gbsa',md_controller=True):
        pass


@pytest.mark.parametrize('client,ok', [('1.19.4',True),('1.21.2',False)])
def test_jobserver_version_preflight(client,ok,monkeypatch):
    def execute(command,**kw):
        if 'hosts' in command:
            return SimpleNamespace(stdout='  server:8030\n      Name: slurm-gpu\n      Name: slurm-cpu\n')
        return SimpleNamespace(stdout=f'Server API version: v1.19.4\nClient API version: v{client}\n')
    monkeypatch.setattr(native.subprocess,'run',execute)
    if ok:
        assert native.preflight(Path('/suite'),'slurm-gpu','slurm-cpu')['status']=='ready'
    else:
        with pytest.raises(RuntimeError,match='Incompatible JobServer'):
            native.preflight(Path('/suite'),'slurm-gpu','slurm-cpu')


def test_jobserver_preflight_reports_native_stderr_without_starting_services(monkeypatch):
    import subprocess
    commands = []
    def execute(command, **kw):
        commands.append(command)
        raise subprocess.CalledProcessError(1, command,
            stderr="No remote job servers configured. Run '$SCHRODINGER/jsc local-server-start'.")
    monkeypatch.setattr(native.subprocess, 'run', execute)
    with pytest.raises(RuntimeError, match='local-server-start'):
        native.preflight(Path('/suite'), 'localhost', 'localhost')
    assert commands == [['/suite/jsc', 'hosts', 'list', '--verbose']]


@pytest.mark.parametrize('host_line', ['      localhost', '      Name: localhost'])
def test_jobserver_preflight_supports_bare_and_named_host_entries(monkeypatch, host_line):
    def execute(command, **kw):
        if 'hosts' in command:
            return SimpleNamespace(stdout='Configured hosts:\n  localhost:41975\n'
                '    Hosts for /home/schrodinger/default (Source: launch-time SCHRODINGER):\n'+host_line+'\n')
        assert command[-1] == 'localhost:41975'
        return SimpleNamespace(stdout='Server API version:    v1.17.6\nClient API version:    v1.17.6\n')
    monkeypatch.setattr(native.subprocess, 'run', execute)
    assert native.preflight(Path('/suite'), 'localhost', 'localhost')['status'] == 'ready'


def test_jobserver_address_does_not_count_as_a_host_entry(monkeypatch):
    monkeypatch.setattr(native.subprocess, 'run', lambda *a, **kw:SimpleNamespace(
        stdout='Configured hosts:\n  localhost:41975\n    Hosts for /localhost:\n      other-host\n'))
    with pytest.raises(RuntimeError, match='Native host entry is missing: localhost'):
        native.preflight(Path('/suite'), 'localhost', 'localhost')


def test_duplicate_frame_identity_cannot_publish_mean(db):
    freeze(db)
    invalid=result(1,-50)
    invalid['snapshots'][1]['frame']=0
    with pytest.raises(ValueError,match='Duplicate'):
        database.store_md_gbsa_result(db,1,1,invalid)


def test_md_export_preserves_score_source_label(tmp_path,monkeypatch):
    monkeypatch.setattr(_core,'decompose_elite_for_libinvent',lambda *a:('C[*]','C*'))
    _core.write_elite_libinvent_training_files([(1,'x','CC',1,-10,-80)],'C[*]',tmp_path,score_source='md_gbsa')
    header=(tmp_path/'elite_selected.tsv').read_text().splitlines()[0]
    assert 'md_gbsa_score' in header and 'prime_gbsa_score' not in header


def test_concurrent_selection_has_one_frozen_owner(db):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        saved=list(pool.map(lambda n:freeze(db,count=n),[1,2,3,4]))
    assert all(s==saved[0] for s in saved)
    assert all(database.md_gbsa_rows(db,1)[cid][2]==State.MD_GBSA_RUNNING for cid in saved[0]['ids'])


@pytest.mark.parametrize('wrong_identity',[False,True])
@pytest.mark.parametrize('count',[1,5,20,101])
def test_controller_recovers_disabled_flag_and_publishes_complete_ensembles(db,monkeypatch,wrong_identity,count):
    from contextlib import nullcontext
    from graft import schrodinger_guard as guard
    settings=dict(protocol=dict(snapshots=count,seed=1),replicates=1,root='/frozen',
                  ssh_host='slurm',suite='/suite',helper='/helper',gpus=2)
    database.freeze_md_gbsa_selection(db,1,settings,target_count=4,prime_count=4)
    monkeypatch.setattr(md_gbsa,'prepare',lambda config,ids:None)
    monkeypatch.setattr(guard,'register_md_remote',lambda s:None)
    monkeypatch.setattr(guard,'unregister_md_remote',lambda s:None)
    monkeypatch.setattr(guard,'submission_guard',lambda *a,**kw:nullcontext())
    monkeypatch.setattr(guard,'active_jobs',lambda *a:[])
    def poll(config,action,root):
        if action == 'md-status':
            return 'GRAFT_MD='+json.dumps(dict(status='pending', phase='frames'))
        cid=int(root.split('/CMPID_')[1].split('/')[0])
        data=result(cid, -50.0 if cid==1 else -80.0)
        data['snapshots']=[dict(frame=i,score=data['mean']) for i in range(count)]
        data.update(status='done',protocol=settings['protocol'])
        if wrong_identity:
            data['id']=999
        for frame in data['snapshots']:
            frame['ligand_rmsd']=.5
        return 'GRAFT_MD='+json.dumps(data)
    monkeypatch.setattr(md_gbsa,'remote_call',poll)
    args=SimpleNamespace(db_path=db,output=db.parent,schrodinger=Path('/suite'),md_gbsa_enabled=False)
    if wrong_identity:
        with pytest.raises(RuntimeError,match='identity/protocol'):
            md_gbsa.run(args,1)
        assert database.md_gbsa_rows(db,1)[1][1] is None
    else:
        md_gbsa.run(args,1)
        assert database.md_gbsa_completion_reason(db,1) is None
        assert database.iteration_md_gbsa_elites(db,1,2)[0][0]==2
        assert (db.parent/'iter01/09-md_gbsa/CMPID_2.json').is_file()


def test_deleted_compounds_do_not_release_durable_remote_md_work(db,tmp_path):
    freeze(db)
    with database.connect(db) as conn:
        conn.execute('DELETE FROM compound')
    assert database.iteration_was_deleted(db,1)
    with pytest.raises(RuntimeError,match='durable MD work'):
        database.reset_deleted_iteration(db,1,tmp_path/'backup.sqlite')
    assert database.md_gbsa_selection(db,1)['ids']==[1,2]


@pytest.mark.parametrize('state', [State.REFERENCE, State.PRIME_GBSA_DONE])
def test_reference_md_is_scheduled_recovered_and_preserves_prime_scores(db, state):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET iteration=0,state=?,docking_score=NULL', (state,))
    args=SimpleNamespace(db_path=db,output=db.parent,target_count=10000,
                         prime_gbsa_input_count=100,max_iteration=3,md_gbsa_enabled=True)
    assert driver.choose_iteration(args)==0
    assert [s for s,_ in driver.reference_stages(args)]==['prime_gbsa','md-gbsa']
    saved=database.freeze_md_gbsa_selection(db,0,
        dict(protocol=dict(snapshots=20),replicates=1),target_count=10000,prime_count=100)
    assert saved['ids']==[1,2]
    args.md_gbsa_enabled=False
    assert driver.choose_iteration(args)==0
    assert [s for s,_ in driver.reference_stages(args)]==['prime_gbsa','md-gbsa']
    for cid in saved['ids']:
        database.store_md_gbsa_result(db,0,cid,result(cid,-80))
    assert database.md_gbsa_completion_reason(db,0) is None
    assert driver.choose_iteration(args)==1
    with database.connect(db) as conn:
        assert conn.execute('SELECT prime_gbsa_score FROM compound ORDER BY id').fetchall()==[
            (-60,),(-59,),(-58,),(-57,)]
        assert conn.execute('SELECT name FROM compound ORDER BY id').fetchall()==[
            ('cmp0',),('cmp1',),('cmp2',),('cmp3',)]


def test_reference_md_waits_for_every_prime_result_before_freezing(db):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET iteration=0,docking_score=NULL')
        conn.execute('UPDATE compound SET state=?,prime_gbsa_score=NULL WHERE id=4', (State.REFERENCE,))
    with pytest.raises(RuntimeError,match='all reference Prime results'):
        database.freeze_md_gbsa_selection(db,0,{},count=1)
    assert database.md_gbsa_selection(db,0) is None
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET state=?,failed_stage=? WHERE id=4', (State.FAILED,'prime_gbsa'))
    assert database.freeze_md_gbsa_selection(db,0,{},count=1)['ids']==[1]


def test_completed_references_skip_md_when_disabled(db):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET iteration=0')
    args=SimpleNamespace(db_path=db,output=db.parent,max_iteration=3,md_gbsa_enabled=False)
    assert driver.choose_iteration(args)==1
    assert [s for s,_ in driver.reference_stages(args)]==['prime_gbsa']


def resolved_md_failures(db, iteration, one_score=False):
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET iteration=?', (iteration,))
    saved=database.freeze_md_gbsa_selection(db,iteration,
        dict(protocol=dict(snapshots=20),replicates=1),count=4,target_count=4,prime_count=4)
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET state=?,failed_stage=?', (State.FAILED,'md_gbsa'))
    if one_score:
        database.store_md_gbsa_result(db,iteration,saved['ids'][0],result(saved['ids'][0],-80))
    database.enable_md_cycle_retries(db,iteration)
    for cid,token in database.score_retry_requests(db,iteration,'md_gbsa'):
        database.finish_score_retry(db,iteration,'md_gbsa',cid,token,rearm=False)
    return SimpleNamespace(db_path=db,output=db.parent,target_count=4,prime_gbsa_input_count=4,
                           max_iteration=3,md_gbsa_enabled=True,synthetic_feasibility_enabled=False)


@pytest.mark.parametrize('iteration',[0,1])
@pytest.mark.parametrize('one_score',[False,True])
@pytest.mark.parametrize('enabled',[False,True])
def test_iteration_advancement_requires_finite_md_score_only_when_enabled(db,iteration,one_score,enabled):
    args=resolved_md_failures(db,iteration,one_score)
    args.md_gbsa_enabled=enabled
    assert database.md_gbsa_completion_reason(db,iteration) is None  # terminal work remains resolved
    assert driver.choose_iteration(args)==(iteration+1 if one_score or not enabled else iteration)
    assert database.completed_md_ids(db,iteration)==({1} if one_score else set())


def test_supervisor_pauses_once_without_export_when_all_md_attempts_failed(db,monkeypatch,capsys):
    args=resolved_md_failures(db,0)
    calls=[]
    monkeypatch.setattr(driver,'stream_process',lambda stage,*a: calls.append(stage) or 0)
    assert not driver.supervise_iteration(args,db.parent/'missing.toml',0,
        [('md-gbsa','graft.stages.md_gbsa'),('fep','graft.stages.fep')],1,driver.StopFlag())
    assert calls==['md-gbsa']
    assert 'progression blocked: MD-GBSA has 0 finite results; need 1' in capsys.readouterr().out
    assert database.completed_md_ids(db,0)==set()
    assert database.score_retry_requests(db,0,'md_gbsa')==[]


def test_standalone_crem_bootstrap_waits_for_reference_md_scores_before_native_work(db,monkeypatch):
    from graft.stages import crem_generate
    args=resolved_md_failures(db,0)
    monkeypatch.setattr(crem_generate,'materialize_native_inputs',lambda *a:pytest.fail('native inputs must wait'))
    crem_generate.run_stage(args,1)
    assert database.crem_generation(db,1) is None
    assert not database.iteration_has_compounds(db,1)


def test_disabling_md_removes_score_gate_for_resolved_reference_selection(db,monkeypatch):
    from graft.stages import crem_generate
    args=resolved_md_failures(db,0)
    args.md_gbsa_enabled=False
    assert crem_generate._ready(args,1) is None
    monkeypatch.setattr(driver,'stream_process',lambda *a:0)
    assert driver.supervise_iteration(args,db.parent/'missing.toml',0,
        [('md-gbsa','graft.stages.md_gbsa')],1,driver.StopFlag())


@pytest.mark.parametrize('iteration',[0,1])
def test_disabling_md_still_waits_for_saved_pending_work(db,iteration):
    args=resolved_md_failures(db,iteration)
    args.md_gbsa_enabled=False
    with database.connect(db) as conn:
        conn.execute('UPDATE compound SET state=?,failed_stage=NULL WHERE id=1', (State.MD_GBSA_RUNNING,))
    assert driver.choose_iteration(args)==iteration


@pytest.mark.parametrize('local_compute', [False, True])
@pytest.mark.parametrize('replicas', [1, 2])
@pytest.mark.parametrize('cached', [False, True])
def test_md_commits_complete_molecule_before_slow_or_failed_peer(db, monkeypatch, local_compute, replicas, cached):
    from contextlib import nullcontext
    from graft import schrodinger_guard as guard, md_gbsa_local
    settings = dict(protocol=dict(snapshots=1,seed=1),replicates=replicas,root='/frozen',suite='/suite',gpus=2)
    if local_compute:
        settings['local_compute'] = dict(root=str(db.parent/'share'))
        for name in ('prepare','cleanup_committed','finish_cleanup'):
            monkeypatch.setattr(md_gbsa_local,name,lambda *a:None)
    selection = database.freeze_md_gbsa_selection(db,1,settings,count=2,target_count=4,prime_count=4)
    directory = db.parent/'iter01/09-md_gbsa'
    directory.mkdir(parents=True)
    def complete(cid, replica):
        score = -50.-replica
        return dict(status='done',id=cid,mean=score,std=0.,
                    protocol=dict(settings['protocol'],seed=replica+1),
                    snapshots=[dict(frame=0,score=score,ligand_rmsd=.5)])
    if cached:
        native.save(directory/'progress.json', {str((1,r)):complete(1,r) for r in range(replicas)})
    monkeypatch.setattr(md_gbsa,'prepare',lambda *a:None)
    monkeypatch.setattr(guard,'register_md_remote',lambda *a:None)
    monkeypatch.setattr(guard,'unregister_md_remote',lambda *a:None)
    monkeypatch.setattr(guard,'submission_guard',lambda *a,**kw:nullcontext())
    monkeypatch.setattr(guard,'active_jobs',lambda *a:[])
    first_failure = [True]
    def poll(cid, replica):
        if cid == 1:
            # Cached results are revalidated through the native/transport poll;
            # every replica must be checked again before the molecule commits.
            if not local_compute and replica < replicas-1:
                assert database.md_gbsa_rows(db,1)[1][1] is None
            return complete(cid,replica)
        with database.connect(db) as conn:
            assert conn.execute('SELECT md_gbsa_score,state FROM compound WHERE id=1').fetchone() == (
                -50.-(replicas-1)/2, 'md_gbsa_done')
            assert conn.execute('SELECT md_gbsa_score FROM compound WHERE id=2').fetchone() == (None,)
        assert (directory/'CMPID_1.json').is_file()
        if first_failure[0]:
            raise RuntimeError('later molecule transfer failed')
        return dict(phase='prime',status='running')
    def remote(config, action, root):
        if action == 'md-status':
            return 'GRAFT_MD='+json.dumps(dict(phase='frames',status='pending'))
        cid = int(root.split('CMPID_')[1].split('/')[0])
        replica = int(root.rsplit('replica',1)[1])-1
        return 'GRAFT_MD='+json.dumps(poll(cid,replica))
    monkeypatch.setattr(md_gbsa,'remote_call',remote)
    if local_compute:
        import threading
        committed = threading.Event()
        store = database.store_md_gbsa_result
        def store_then_signal(*a):
            store(*a)
            if a[2] == 1:
                committed.set()
        def prepare_frames(config,cid,replica,root):
            if cid == 2:
                assert committed.wait(3)
                poll(cid,replica)
                return dict(phase='md',status='running')
            target = md_gbsa_local.task_root(config,cid,replica)
            target.mkdir(parents=True,exist_ok=True)
            native.save(target/'input.json',{})
            native.save(target/'result.json',complete(cid,replica))
            return dict(phase='prime',status='pending',frames_prepared=True)
        monkeypatch.setattr(database,'store_md_gbsa_result',store_then_signal)
        monkeypatch.setattr(md_gbsa_local,'prepare_frames',prepare_frames)
        monkeypatch.setattr(md_gbsa_local,'collect_result',lambda config,cid,replica,*a:poll(cid,replica))
    args = SimpleNamespace(db_path=db,output=db.parent,schrodinger=Path('/suite'))
    with pytest.raises(RuntimeError,match='later molecule transfer failed'):
        md_gbsa.run(args,1)
    assert database.md_gbsa_selection(db,1) == selection
    assert database.completed_md_ids(db,1) == {1}
    first_failure[0] = False
    md_gbsa.run(args,1)
    assert database.completed_md_ids(db,1) == {1}
    with database.connect(db) as conn:
        assert conn.execute('SELECT COUNT(*) FROM compound_md_gbsa_result').fetchone() == (1,)


def test_cached_md_ensemble_with_wrong_identity_is_not_committed(db):
    settings = dict(protocol=dict(snapshots=1,seed=1),replicates=1,root='/frozen',suite='/suite')
    database.freeze_md_gbsa_selection(db,1,settings,count=1,target_count=4,prime_count=4)
    progress = {'(1, 0)':dict(status='done',id=999,protocol=settings['protocol'],
                            snapshots=[dict(frame=0,score=-50.,ligand_rmsd=.5)],mean=-50.)}
    args = SimpleNamespace(db_path=db)
    with pytest.raises(RuntimeError,match='identity/protocol'):
        md_gbsa.persist_ready_compound(args,1,1,settings,progress,db.parent)
    assert database.completed_md_ids(db,1) == set()
