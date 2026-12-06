"""Parallel scheduling preserves frozen chemistry, durable probes and admission."""
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
from importlib.metadata import version
import json
import multiprocessing
from pathlib import Path
import socket
import threading
import time
from unittest.mock import Mock

import pytest
from rdkit import Chem

from graft import database
from graft.config import CREM_CANDIDATE_SELECTION
from graft.chemistry.combichem3d import crem_growth,crem_selection as selection
from graft.stages import combichem_slurm as slurm,combichem_slurm_worker as worker
from graft.stages import combichem_slurm_planning as planning,combichem_3d as stage
from graft.stages.combichem_buffer import ProbeBuffer,recover
from test_crem_selection import balanced
from test_combichem_crem import project as growth_project
from test_combichem_slurm_pipeline import node


def prepare_sites(db,cfg):
    parents=[]
    while True:
        job=database.growth_claim(db,1,2,100)
        if job['kind']!='plan':break
        row=database.growth_parent(db,job['parent_pose'])
        sites=crem_growth.candidate_sites(stage.restore_parent(row),row['history'])
        database.growth_prepare_crem_sites(db,row['id'],sites)
        parents.append((row['id'],sites))
    return parents,job


def report(site):
    return dict(status='PASS',reason='synthetic probe',crem_candidates=[
        dict(site=site,fragment='*C',crem_smiles='CC')],crem_radius=1,
        crem_radius_attempts=[dict(radius=1,candidate_count=1)])


def test_site_claims_are_unique_and_parent_plan_waits_for_every_site(balanced):
    db,cfg=balanced
    parents,first=prepare_sites(db,cfg)
    assert first['kind']=='crem_site'
    jobs=[first]
    with ThreadPoolExecutor(max_workers=8) as pool:
        claimed=list(pool.map(lambda owner:database.growth_claim(db,1,2,owner),range(101,109)))
    jobs.extend(j for j in claimed if j['kind']=='crem_site')
    assert len(jobs)==sum(len(sites) for _,sites in parents)
    assert len({(j['parent_pose'],j['site']) for j in jobs})==len(jobs)
    assert database.growth_claim(db,1,2,200)=={'kind':'wait'}
    # Finish in reverse native completion order; original site/operation order wins.
    for job in reversed(jobs):
        database.growth_save_probe(db,job['parent_pose'],job['site'],report(job['site']))
        database.growth_finish_crem_site(db,job)
    for parent,sites in parents:
        plan=database.growth_parent(db,parent)['plan']
        assert plan['sites']==sites
        assert [o['site'] for o in plan['operations']]==sites
    with pytest.raises(RuntimeError,match='matching claim'):
        database.growth_finish_crem_site(db,jobs[0])
    assert database.growth_claim(db,1,2,201)['kind']=='crem_pool'


def test_site_journal_recovery_and_rearming_never_repeats_completed_candidates(balanced):
    db,cfg=balanced
    parents,job=prepare_sites(db,cfg)
    uid=job['site']
    buffer=ProbeBuffer(db,job['parent_pose'],cfg,site=uid).__enter__()
    buffer.save(uid,report(uid))  # Simulate death before DB flush/final acknowledgment.
    assert buffer.path.exists()
    recover(db)
    database.growth_end_session(db,'worker_error')
    database.growth_start_session(db,cfg)
    # Re-register reset parents while preserving completed site reports.
    _,recovered=prepare_sites(db,cfg)
    assert (recovered['parent_pose'],recovered['site'])==(job['parent_pose'],uid)
    row=database.growth_parent(db,job['parent_pose'])
    result=crem_growth.plan_site(stage.restore_parent(row),row['history'],uid,row['probes'][uid],cfg,
        None,time.time()+30,probe_fn=Mock(side_effect=AssertionError('Repeated probe')),
        candidates_fn=Mock(side_effect=AssertionError('Repeated CReM')))
    assert result['crem_candidates']==report(uid)['crem_candidates']
    database.growth_finish_crem_site(db,recovered)
    with pytest.raises(RuntimeError,match='matching claim'):
        database.growth_finish_crem_site(db,job)  # Stale owner is fenced.
    assert not buffer.path.exists()


def test_concurrent_site_journals_of_one_parent_do_not_overwrite(balanced):
    db,cfg=balanced
    parents,first=prepare_sites(db,cfg)
    second=database.growth_claim(db,1,2,101)
    assert first['parent_pose']==second['parent_pose']
    buffers=[ProbeBuffer(db,j['parent_pose'],cfg,site=j['site']).__enter__() for j in (first,second)]
    for b,j in zip(buffers,(first,second)):b.save(j['site'],report(j['site']))
    assert buffers[0].path!=buffers[1].path
    recover(db)
    saved=database.growth_parent(db,first['parent_pose'])['probes']
    assert all(saved[j['site']]['crem_candidates'] for j in (first,second))


def test_interrupted_site_cannot_publish_a_finished_plan(balanced):
    db,cfg=balanced
    _,job=prepare_sites(db,cfg)
    database.growth_save_probe(db,job['parent_pose'],job['site'],dict(status='PASS',budget_interrupted=True))
    with pytest.raises(RuntimeError,match='completed durable'):
        database.growth_finish_crem_site(db,job)
    assert database.growth_parent(db,job['parent_pose'])['plan'] is None
    assert database.growth_claim(db,1,2,300)['kind'] in ('crem_site','wait')


def test_pool_mapper_is_parallel_bounded_ordered_and_closes_clients(monkeypatch):
    lock=threading.Lock();counts=dict(active=0,peak=0,closed=0)
    barrier=threading.Barrier(4)
    class Client:
        def __init__(self,*args):pass
        def crem_pool_chunk(self,phase,values,*args):
            with lock:
                counts['active']+=1;counts['peak']=max(counts['peak'],counts['active'])
            try:
                if values[0]<4:barrier.wait(timeout=5)
                time.sleep(.002*(8-values[0]))
                return values
            finally:
                with lock:counts['active']-=1
        def close(self):counts['closed']+=1
    monkeypatch.setattr(planning,'SlurmSearch',Client)
    with planning.pool_chunks({'slurm-allocated-hosts':{'cpu1':2,'cpu2':2}}) as mapper:
        assert list(mapper('canonical',([i] for i in range(8)),0,{},time.time()+10))==[[i] for i in range(8)]
    assert counts['peak']==4 and counts['closed']==4


def pool_parents():
    values=['CC','CCC','CCCC','CCCCC','CCCCCC','CCN','CCO','CCCl','CCBr','c1ccccc1',
            'C[C@H](O)F','C[C@@H](O)F','[13CH3]CO','F/C=C/F','F/C=C\\F']
    return [dict(id=pid,smiles='C',plan=dict(operations=[
        dict(site=f'site-{i%3}',fragment='*C',crem_smiles=value)
        for i,value in enumerate(values*20)])) for pid in (1,2,3)]


def test_native_pool_chunks_match_serial_pool_exactly(growth_project,tmp_path,monkeypatch):
    cfg=growth_project
    cfg['runtime-versions']=stage.versions() | {'crem':version('crem')}
    parents=pool_parents();settings=dict(CREM_CANDIDATE_SELECTION,pool_multiplier=2)
    deadline=time.time()+60
    expected=selection.build_pool(parents,{'CC'},5,17,settings,deadline)
    with node(cfg,tmp_path/'pool-node',monkeypatch):
        monkeypatch.setattr(selection,'canonical_chunk',Mock(side_effect=AssertionError('No local normalization')))
        monkeypatch.setattr(selection,'quality_chunk',Mock(side_effect=AssertionError('No local descriptors')))
        cfg['slurm-allocated-hosts']={socket.gethostname():2}
        with planning.pool_chunks(cfg) as mapper:
            actual=selection.build_pool(parents,{'CC'},5,17,settings,deadline,map_chunks=mapper)
    assert actual==expected  # Includes order, ownership, source ordinal, quality and FP bytes.


@pytest.mark.parametrize('fault',['disconnect','bad_reply','expired'])
def test_pool_chunk_failure_cannot_return_partial_pool(monkeypatch,fault):
    def transform(kind,batches,seed,settings,deadline):
        for index,values in enumerate(batches):
            if index==1:
                if fault=='disconnect':raise slurm.RemoteCalculationError('lost connection')
                if fault=='expired':raise TimeoutError('budget')
                yield []
            else:yield selection.canonical_chunk(values,deadline)
    with pytest.raises((slurm.RemoteCalculationError,TimeoutError,ValueError)):
        selection.build_pool(pool_parents(),set(),5,17,CREM_CANDIDATE_SELECTION,time.time()+30,map_chunks=transform)


def native_config(cfg,tmp_path):
    cfg.update({'target-count':2,'execution-backend':'slurm','worker-hosts':{socket.gethostname():2},
                'slurm-allocated-hosts':{socket.gethostname():2},'coordinator-processes':1,
                'slurm-worker-index':0,'runtime-versions':stage.versions() | {'crem':version('crem')}})
    references=tmp_path/'references.smi';references.write_text('CCc1ccc(CC)cc1\n')
    cfg['reference-smiles']=str(references)
    excluded=tmp_path/'excluded.json';excluded.write_text('[]')
    cfg.update({'excluded-smiles-path':str(excluded),'excluded-smiles-sha256':hashlib.sha256(excluded.read_bytes()).hexdigest()})


def test_balanced_worker_executes_sites_and_pool_on_nodes(balanced,tmp_path,monkeypatch):
    db,cfg=balanced;native_config(cfg,tmp_path)
    counts=dict(site=0,pool=0,active=0,peak=0);lock=threading.Lock();barrier=threading.Barrier(2)
    with node(cfg,tmp_path/'node',monkeypatch):
        for module,name in [(crem_growth,'plan_site'),(selection,'canonical_chunk'),(selection,'quality_chunk')]:
            monkeypatch.setattr(module,name,Mock(side_effect=AssertionError('Scientific work on coordinator')))
        original=slurm.SlurmSearch.exchange
        def observed(self,request,*args,**kwargs):
            kind=request.get('kind')
            if kind=='crem_pool_chunk':counts['pool']+=1
            if kind!='crem_site':return original(self,request,*args,**kwargs)
            with lock:
                counts['site']+=1;counts['active']+=1;counts['peak']=max(counts['peak'],counts['active'])
                first=counts['site']<=2
            try:
                if first:barrier.wait(timeout=5)
                return original(self,request,*args,**kwargs)
            finally:
                with lock:counts['active']-=1
        monkeypatch.setattr(slurm.SlurmSearch,'exchange',observed)
        database.growth_start_session(db,cfg)
        worker.worker_loop(db,cfg,1)
    assert counts['peak']==2 and counts['site']>=4 and counts['pool']>=2
    assert database.growth_run_info(db)['unique_count']==2
    assert not any(r['kind']=='worker_error' for r in database.growth_rows(db,'combichem3d_event'))
    assert not list((Path(db).parent/'result-buffer').glob('*.jsonl'))


@pytest.mark.parametrize('fault',['disconnect','persistence','expired'])
def test_parallel_site_failure_preserves_reports_and_resumes(balanced,tmp_path,monkeypatch,fault):
    db,cfg=balanced;native_config(cfg,tmp_path)
    with node(cfg,tmp_path/'recovery-node',monkeypatch):
        database.growth_start_session(db,cfg)
        with monkeypatch.context() as patch:
            original=slurm.SlurmSearch.exchange
            chosen=[False];lock=threading.Lock()
            if fault=='persistence':
                patch.setattr(database,'growth_save_probes',Mock(side_effect=OSError('storage unavailable')))
            else:
                def interrupted(self,request,*args,**kwargs):
                    if request.get('kind')!='crem_site':return original(self,request,*args,**kwargs)
                    with lock:
                        fail=not chosen[0];chosen[0]=True
                    if fail and fault=='expired':request=dict(request,deadline=time.time()-1)
                    if fail and fault=='disconnect':
                        checkpoint=kwargs['checkpoint']
                        def lost(report):
                            checkpoint(report)
                            raise slurm.RemoteCalculationError('lost site reply')
                        kwargs['checkpoint']=lost
                    return original(self,request,*args,**kwargs)
                patch.setattr(slurm.SlurmSearch,'exchange',interrupted)
            if fault=='expired':worker.worker_loop(db,cfg,1)
            else:
                with pytest.raises(OSError):worker.worker_loop(db,cfg,1)
        assert database.growth_run_info(db)['stop_reason']==('time_limit' if fault=='expired' else 'worker_error')
        if fault=='persistence':
            assert list((Path(db).parent/'result-buffer').glob('probe-*.jsonl'))
            recover(db)
        database.growth_end_session(db,'worker_error')
        database.growth_start_session(db,cfg)
        worker.worker_loop(db,cfg,1)
        assert database.growth_run_info(db)['unique_count']==2
        with database.connect(db) as conn:
            assert conn.execute("SELECT DISTINCT state FROM combichem3d_crem_site").fetchall()==[('done',)]
        assert not list((Path(db).parent/'result-buffer').glob('*.jsonl'))


def test_two_owners_release_idle_sessions_for_global_pool_phase(balanced,tmp_path,monkeypatch):
    db,cfg=balanced;native_config(cfg,tmp_path);cfg['coordinator-processes']=2
    with node(cfg,tmp_path/'two-owner-node',monkeypatch):
        database.growth_start_session(db,cfg)
        processes=[multiprocessing.get_context('fork').Process(target=worker.worker_loop,
                   args=(db,dict(cfg,**{'slurm-worker-index':index}),1)) for index in range(2)]
        try:
            for process in processes:process.start()
            until=time.monotonic()+20
            for process in processes:process.join(max(0,until-time.monotonic()))
            assert [p.exitcode for p in processes]==[0,0], 'Native pool phase stalled on another owner session'
        finally:
            for process in processes:
                if process.is_alive():process.terminate();process.join(5)
        assert database.growth_run_info(db)['unique_count']==2


def test_existing_selection_database_migrates_without_resetting_results(balanced):
    db,cfg=balanced
    with database.connect(db) as conn:
        conn.execute('DROP TABLE combichem3d_crem_site')
        before=conn.execute('SELECT id,molblock,history FROM combichem3d_pose ORDER BY id').fetchall()
    database.growth_start_session(db,cfg)
    with database.connect(db) as conn:
        assert conn.execute('SELECT id,molblock,history FROM combichem3d_pose ORDER BY id').fetchall()==before
        assert conn.execute('SELECT count(*) FROM combichem3d_crem_site').fetchone()==(0,)
    _,job=prepare_sites(db,cfg)
    assert job['kind']=='crem_site'


def test_zero_site_parent_finishes_without_blocking_remaining_parents(balanced):
    db,cfg=balanced
    job=database.growth_claim(db,1,2,101)
    database.growth_prepare_crem_sites(db,job['parent_pose'],[])
    saved=database.growth_parent(db,job['parent_pose'])
    assert saved['plan']['operations']==[] and saved['plan']['total']==0
    assert database.growth_claim(db,1,2,102)['kind']=='plan'


def test_parallel_native_parent_plans_and_probe_histories_match_serial(balanced,tmp_path,monkeypatch):
    import sqlite3
    from graft.chemistry.combichem3d.clashes import BumpChecker,load_receptor
    db,cfg=balanced;native_config(cfg,tmp_path)
    database.growth_start_session(db,cfg)
    serial=tmp_path/'serial.sqlite'
    with sqlite3.connect(str(db)) as source,sqlite3.connect(str(serial)) as target:source.backup(target)
    checker=BumpChecker(load_receptor(cfg['receptor'],cfg),cfg)
    expected={}
    for _ in range(2):
        job=database.growth_claim(serial,1,2,101)
        crem_growth.plan_parent(serial,job,cfg,checker,time.time()+60)
        expected[job['parent_pose']]=database.growth_parent(serial,job['parent_pose'])
    with node(cfg,tmp_path/'equivalent-node',monkeypatch):
        monkeypatch.setattr(crem_growth,'plan_site',Mock(side_effect=AssertionError('No local site science')))
        worker.worker_loop(db,cfg,1)
    with database.connect(db) as conn:
        plans={pid:json.loads(plan) for pid,plan in conn.execute('SELECT parent_pose,raw_plan FROM combichem3d_crem_parent')}
    for pid,before in expected.items():
        assert plans[pid]==before['plan']
        assert database.growth_parent(db,pid)['probes']==before['probes']
