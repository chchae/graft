"""Balanced 2D planning, immutable selection and exactly-once 3D admission.

Synthetic geometry/results verify scheduling and recovery, not affinity.
"""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import time

import pytest
from rdkit import Chem, DataStructs

from graft import database
from graft.config import CREM_CANDIDATE_SELECTION
from graft.chemistry.combichem3d import crem_selection as selection, frames, history
from graft.chemistry.combichem3d.assembly import assemble
from graft.stages.crem_selection import run_job
from test_combichem_crem import project as growth_project


def test_water_fill_equal_shares_exhaustion_and_existing_reservations():
    assert set(selection.balanced_targets([(p,0,5000) for p in range(100)],50000).values())=={500}
    assert selection.balanced_targets([(1,0,0),(2,0,5000),(3,0,5000)],1000)=={1:0,2:500,3:500}
    assert selection.balanced_targets([(1,10,10),(2,0,10),(3,0,10)],15)=={1:10,2:3,3:2}
    assert selection.balanced_targets([(1,0,2),(2,1,2)],50)=={1:2,2:3}
    with pytest.raises(ValueError,match='exceed'):
        selection.balanced_targets([(1,3,10)],2)


def test_pool_is_balanced_globally_unique_bounded_and_repeatable():
    parents=[]
    for pid in (1,2):
        operations=[dict(site='a',fragment='*C',crem_smiles=s) for s in
                    ('CC','CCC','CCCC','CCCCC','CCCCCC','CCCCCCC','CCCCCCCC')]
        parents.append(dict(id=pid,smiles='C',plan=dict(operations=operations)))
    settings=dict(CREM_CANDIDATE_SELECTION,pool_multiplier=2)
    a=selection.build_pool(parents,{'CC'},2,17,settings,time.time()+30)
    b=selection.build_pool(parents,{'CC'},2,17,settings,time.time()+30)
    assert a==b and len(a)==4
    assert len({r['smiles'] for r in a})==4
    assert [r['parent_pose'] for r in a]==[1,2,1,2]
    assert not {'C','CC'} & {r['smiles'] for r in a}
    assert all(r['fingerprint'] and r['sa']>=1 for r in a)
    with pytest.raises(TimeoutError):
        selection.build_pool(parents,set(),2,17,settings,0)


def test_diverse_picks_keep_best_quality_and_avoid_close_neighbors():
    def fp(bits):
        value=DataStructs.ExplicitBitVect(2048)
        for bit in bits:value.SetBit(bit)
        return value.ToBinary()
    candidates=[dict(id=i,fingerprint=fp(bits)) for i,bits in enumerate(
        ([1],[1,2],[900],[1,3],[1,4],[1,5]))]
    assert selection.pick_candidates(candidates,[fp([1])],2,17)==[0,2]
    assert selection.pick_candidates(candidates,[],6,17)==list(range(6))


@pytest.fixture
def balanced(growth_project,tmp_path):
    cfg=dict(growth_project,**{'crem-selection':dict(CREM_CANDIDATE_SELECTION),
        'pipeline-generation':True,'target-count':4,'stop-mode':'target','max-iteration':1,
        'max-seconds':300,'batch-size':2})
    mol,h=frames.initial_frame(cfg['parents'],cfg['reference-mcs'],growth_mode='fixed-frame')
    parents=[]
    for index in range(2):
        lineage=copy.deepcopy(h);lineage['lineage_id']=f'parent-{index}'
        lineage['generation_parent_id']=1000+index
        parents.append(dict(smiles=history.canonical_smiles(mol),molblock=Chem.MolToMolBlock(mol),history=lineage))
    db=tmp_path/'balanced.sqlite'
    database.growth_initialize(db,cfg,'test-fingerprint',parents,external_iteration=1)
    database.growth_start_session(db,cfg)
    return db,cfg


def complete_plans(db):
    first=database.growth_claim(db,1,2,101)
    second=database.growth_claim(db,1,2,102)
    assert first['kind']==second['kind']=='plan'
    assert database.growth_claim(db,1,2,103)==dict(kind='wait')
    for job in (first,second):
        row=database.growth_parent(db,job['parent_pose'])
        parent=Chem.MolFromMolBlock(row['molblock'],removeHs=False)
        parent=history.restore(parent,row['history'])
        uid=row['history']['attachments'][0]
        ops=[]
        for fragment in ('*C','*CC','*CCC','*CCCC','*N','*NC','*O','*OC','*F','*Cl','*C=O','*C#N'):
            mol,_=assemble(parent,row['history'],[uid],[fragment],'candidate')
            ops.append(dict(site=uid,fragment=fragment,crem_smiles=history.canonical_smiles(mol)))
        database.growth_save_plan(db,job['parent_pose'],dict(kind='crem_single_addition',operations=ops,
            total=len(ops),sites=[uid],pools=[]),[])
        if job is first:
            assert database.growth_claim(db,1,2,103)==dict(kind='wait')


def prepare_pool(db,cfg):
    complete_plans(db)
    job=database.growth_claim(db,1,2,101)
    assert job['kind']=='crem_pool'
    run_job(db,cfg,job,time.time()+60)
    with database.connect(db) as conn:
        assert conn.execute('SELECT COUNT(*) FROM combichem3d_attempt').fetchone()==(0,)
        assert conn.execute('SELECT COUNT(*) FROM combichem3d_crem_candidate').fetchone()==(12,)


def outcome(db,job,ordinal,passed=True):
    payload=None
    report=dict(status='CLASH_REJECT',reason='synthetic clash',iteration=1)
    if passed:
        row=database.growth_parent(db,job['parent_pose'])
        parent=history.restore(Chem.MolFromMolBlock(row['molblock'],removeHs=False),row['history'])
        operation=row['plan']['operations'][row['plan']['order'][ordinal]]
        mol,birth=assemble(parent,row['history'],[operation['site']],[operation['fragment']],f"c{operation['source_ordinal']}")
        payload=dict(smiles=history.canonical_smiles(mol),molblock=Chem.MolToMolBlock(mol),
            history=history.snapshot(mol,birth),properties={},output_passed=True)
        report=dict(status='PASS',reason='synthetic valid pose',iteration=1,output_passed=True)
    return ordinal,report,payload


def run_to_end(db,cfg,fail_parent=None):
    for _ in range(100):
        job=database.growth_claim(db,1,2,101)
        if job is None:return
        if job['kind'] in ('crem_pool','crem_select'):
            run_job(db,cfg,job,time.time()+60)
        elif job['kind']=='batch':
            results=[outcome(db,job,n,job['parent_pose']!=fail_parent) for n in range(int(job['cursor']),int(job['stop']))]
            database.growth_save_attempts(db,job,results,finish=True)
        else:pytest.fail(f'Unexpected claim {job}')
    pytest.fail('Balanced generation did not terminate')


def test_equal_parent_admission_and_quota_redistribution(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    run_to_end(db,cfg)
    with database.connect(db) as conn:
        assert conn.execute('SELECT accepted FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()==[(2,),(2,)]
        assert conn.execute('SELECT unique_count FROM combichem3d_run').fetchone()==(4,)
        assert conn.execute("SELECT COUNT(*) FROM combichem3d_crem_candidate WHERE state='done'").fetchone()==(4,)
        assert conn.execute("SELECT COUNT(*) FROM combichem3d_crem_candidate WHERE state='pending'").fetchone()==(8,)


def test_failed_parent_exhausts_and_other_parent_fills_deficit(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    run_to_end(db,cfg,fail_parent=1)
    with database.connect(db) as conn:
        assert conn.execute('SELECT accepted,reserved FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()==[(0,0),(4,0)]
        assert conn.execute('SELECT unique_count FROM combichem3d_run').fetchone()==(4,)


def test_partial_result_replay_and_restart_keep_selected_ordinals(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    selection_job=database.growth_claim(db,1,2,101)
    run_job(db,cfg,selection_job,time.time()+60)
    job=database.growth_claim(db,1,2,101)
    result=outcome(db,job,0)
    database.growth_save_attempts(db,job,[result])
    before=database.growth_parent(db,job['parent_pose'])['plan']
    database.growth_start_session(db,cfg)
    recovered=database.growth_claim(db,1,2,102)
    assert recovered['id']==job['id'] and recovered['cursor']=='1'
    assert database.growth_parent(db,job['parent_pose'])['plan']==before
    database.growth_save_attempts(db,job,[result])
    with database.connect(db) as conn:
        assert conn.execute('SELECT accepted,reserved FROM combichem3d_crem_parent WHERE parent_pose=1').fetchone()==(1,1)
    database.growth_save_attempts(db,recovered,[outcome(db,recovered,1)],finish=True)
    run_to_end(db,cfg)
    assert database.growth_run_info(db)['unique_count']==4


def test_abandoned_diversity_claim_restarts_without_consuming_candidates(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    job=database.growth_claim(db,1,2,101)
    candidates,anchors=database.growth_crem_selection_input(db,job,256)
    picked=selection.pick_candidates(candidates,anchors,job['count'],cfg['seed'])
    database.growth_start_session(db,cfg)
    with pytest.raises(RuntimeError,match='matching claim'):
        database.growth_crem_publish_selection(db,job,picked)
    recovered=database.growth_claim(db,1,2,102)
    after,anchors=database.growth_crem_selection_input(db,recovered,256)
    assert selection.pick_candidates(after,anchors,recovered['count'],cfg['seed'])==picked
    run_job(db,cfg,recovered,time.time()+60)


def test_concurrent_claims_have_one_selector_and_reserved_quota(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs=list(pool.map(lambda owner:database.growth_claim(db,1,2,owner),range(4)))
    assert [j['kind'] for j in jobs].count('crem_select')==1
    assert [j['kind'] for j in jobs].count('wait')==3
    run_job(db,cfg,next(j for j in jobs if j['kind']=='crem_select'),time.time()+60)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs=list(pool.map(lambda owner:database.growth_claim(db,1,2,owner),range(4)))
    assert [j['kind'] for j in jobs].count('batch')==1
    with database.connect(db) as conn:
        assert conn.execute('SELECT reserved,quota FROM combichem3d_crem_parent WHERE parent_pose=1').fetchone()==(2,2)


@pytest.mark.parametrize('phase', ['planning', 'pool', 'selecting', 'reserved'])
def test_idle_crem_claim_does_not_wait_for_an_unrelated_writer(balanced, phase):
    db,cfg=balanced
    if phase=='planning':
        assert database.growth_claim(db,1,2,101)['kind']=='plan'
        assert database.growth_claim(db,1,2,102)['kind']=='plan'
    elif phase=='pool':
        complete_plans(db)
        assert database.growth_claim(db,1,2,101)['kind']=='crem_pool'
    else:
        prepare_pool(db,cfg)
        if phase=='selecting':
            assert database.growth_claim(db,1,2,101)['kind']=='crem_select'
        else:
            for _ in range(2):
                job=database.growth_claim(db,1,2,101)
                assert job['kind']=='crem_select'
                run_job(db,cfg,job,time.time()+60)
                assert database.growth_claim(db,1,2,101)['kind']=='batch'
    # WAL readers can wait for native work while another owner holds the
    # writer gate. Former idle polling tried BEGIN IMMEDIATE and blocked here.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.connect(db) as writer:
            writer.execute('BEGIN IMMEDIATE')
            future=pool.submit(database.growth_claim,db,1,2,103)
            try:
                assert future.result(timeout=2)=={'kind':'wait'}
            finally:
                writer.rollback()


def test_selection_publication_is_claimable_after_a_stale_wait_hint(balanced,monkeypatch):
    from graft._persistence import growth
    db,cfg=balanced
    prepare_pool(db,cfg)
    job=database.growth_claim(db,1,2,101)
    original=growth._growth_crem_waiting
    def publish_after_observation(conn,iteration,settings,**kwargs):
        assert original(conn,iteration,settings,**kwargs)
        run_job(db,cfg,job,time.time()+60)
        return True
    monkeypatch.setattr(growth,'_growth_crem_waiting',publish_after_observation)
    assert database.growth_claim(db,1,2,102)=={'kind':'wait'}
    monkeypatch.setattr(growth,'_growth_crem_waiting',original)
    batch=database.growth_claim(db,1,2,102)
    assert batch['kind']=='batch'
    assert (batch['parent_pose'],batch['cursor'],batch['stop'])==(job['parent_pose'],'0','2')
    # Its reservation is unique even after the read/publication race.
    with ThreadPoolExecutor(max_workers=4) as pool:
        more=list(pool.map(lambda owner:database.growth_claim(db,1,2,owner),range(200,204)))
    assert all(j.get('id')!=batch['id'] for j in more)


@pytest.mark.parametrize('stop', ['deadline', 'target'])
def test_idle_hint_cannot_hide_a_stop_transition(balanced,stop):
    db,cfg=balanced
    prepare_pool(db,cfg)
    assert database.growth_claim(db,1,2,101)['kind']=='crem_select'
    with database.connect(db) as conn:
        if stop=='deadline':conn.execute('UPDATE combichem3d_run SET deadline=0')
        else:conn.execute('UPDATE combichem3d_run SET unique_count=4')
    assert database.growth_claim(db,1,2,102) is None
    assert database.growth_run_info(db)['stop_reason']==('time_limit' if stop=='deadline' else 'target_count')


def test_repeated_selection_keeps_unchanged_parent_quotas_unwritten(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    job=database.growth_claim(db,1,2,101)
    run_job(db,cfg,job,time.time()+60)
    assert database.growth_claim(db,1,2,101)['kind']=='batch'
    with database.connect(db) as conn:
        conn.execute('CREATE TABLE quota_writes (parent INTEGER)')
        conn.execute('CREATE TRIGGER record_quota_update AFTER UPDATE OF quota ON combichem3d_crem_parent '
                     'BEGIN INSERT INTO quota_writes VALUES (NEW.parent_pose); END')
    second=database.growth_claim(db,1,2,102)
    assert second['kind']=='crem_select' and second['parent_pose']!=job['parent_pose']
    with database.connect(db) as conn:
        assert conn.execute('SELECT * FROM quota_writes').fetchall()==[]
        assert conn.execute('SELECT quota FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()==[(2,),(2,)]


def test_pool_publication_is_atomic_and_rejects_changed_operations(balanced):
    db,cfg=balanced
    complete_plans(db)
    job=database.growth_claim(db,1,2,101)
    parents,excluded=database.growth_crem_pool_input(db,job['token'])
    candidates=selection.build_pool(parents,excluded,4,cfg['seed'],cfg['crem-selection'],time.time()+60)
    bad=copy.deepcopy(candidates);bad[-1]['operation']['fragment']='*Br'
    with pytest.raises(ValueError,match='changed'):
        database.growth_crem_publish_pool(db,job['token'],bad)
    with database.connect(db) as conn:
        assert conn.execute('SELECT COUNT(*) FROM combichem3d_crem_candidate').fetchone()==(0,)
    database.growth_crem_publish_pool(db,job['token'],candidates)


def test_foreign_result_identity_does_not_consume_reservation(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    job=database.growth_claim(db,1,2,101);run_job(db,cfg,job,time.time()+60)
    batch=database.growth_claim(db,1,2,101)
    ordinal,report,payload=outcome(db,batch,0);payload['smiles']='CC'
    with pytest.raises(RuntimeError,match='identity differs'):
        database.growth_save_attempts(db,batch,[(ordinal,report,payload)])
    with database.connect(db) as conn:
        assert conn.execute('SELECT accepted,reserved FROM combichem3d_crem_parent WHERE parent_pose=1').fetchone()==(0,2)


@pytest.mark.parametrize('expected,actual,matches', [
    ('CC(O)F', 'C[C@H](O)F', True),
    ('CC(O)F', 'C[C@@H](O)F', True),
    ('CC(O)F', 'FC(O)C', True),
    ('C[C@H](O)F', 'C[C@@H](O)F', False),
    ('C[C@H](O)F', 'CC(O)F', False),
    ('FC=CF', 'F/C=C/F', True),
    ('F/C=C/F', 'F/C=C\\F', False),
    ('F/C=C/F', 'FC=CF', False),
    ('CC(O)F', 'CC(N)F', False),
    ('CC(O)F', '[13CH3]C(O)F', False),
    ('CN', 'C[NH3+]', False),
    ('CC=O', 'CCO', False),
    # Actual iter01 journal: the 3D search resolves an unspecified center.
    ('Cc1ccc(-c2cc3c(NC(=O)C(N)C(C)C)ncnc3[nH]2)cc1',
     'Cc1ccc(-c2cc3c(NC(=O)[C@H](N)C(C)C)ncnc3[nH]2)cc1', True),
])
def test_frozen_identity_allows_only_unspecified_stereo_assignment(expected, actual, matches):
    assert database._growth_candidate_identity_matches(expected, actual) == matches


def test_stereo_refinement_journal_replay_preserves_identity_and_quota(balanced):
    from graft.stages.combichem_buffer import _append_journal, recover
    db,cfg=balanced
    prepare_pool(db,cfg)
    job=database.growth_claim(db,1,2,101);run_job(db,cfg,job,time.time()+60)
    batch=database.growth_claim(db,1,2,101)
    ordinal,report,payload=outcome(db,batch,0)
    expected='CC(O)F';actual='C[C@H](O)F'
    with database.connect(db) as conn:
        conn.execute('UPDATE combichem3d_crem_candidate SET smiles=? WHERE parent_pose=? AND ordinal=?',
                     (expected,batch['parent_pose'],ordinal))
    # Synthetic geometry exercises persistence; this does not validate pose search.
    payload['smiles']=actual
    journal=db.parent/'result-buffer'/f"batch-{batch['id']}.jsonl"
    row=dict(batch=batch,ordinal=ordinal,report=report,payload=payload)
    _append_journal(journal,row)
    recover(db)
    # Replay after a crash between commit and unlink must remain idempotent.
    _append_journal(journal,row)
    recover(db)
    with database.connect(db) as conn:
        assert conn.execute('SELECT accepted,reserved FROM combichem3d_crem_parent WHERE parent_pose=?',
                            (batch['parent_pose'],)).fetchone()==(1,1)
        assert conn.execute('SELECT smiles,state FROM combichem3d_crem_candidate WHERE parent_pose=? AND ordinal=?',
                            (batch['parent_pose'],ordinal)).fetchone()==(expected,'done')
        assert conn.execute('SELECT COUNT(*) FROM compound WHERE smiles=?',(actual,)).fetchone()==(1,)


def test_slurm_selection_fills_both_nodes_before_first_batch_completes(balanced,monkeypatch):
    """A batch cannot finish until all four assigned calculator slots start."""
    import threading
    from graft.stages import combichem_slurm_worker as worker
    db,cfg=balanced
    prepare_pool(db,cfg)
    cfg.update({'batch-size':1,'coordinator-processes':1,'slurm-worker-index':0,
                'slurm-allocated-hosts':{'cpu1':2,'cpu2':2}})
    with database.connect(db) as conn:
        parents={json.loads(h)['lineage_id']:pid for pid,h in
                 conn.execute('SELECT id,history FROM combichem3d_pose WHERE generated=0')}
    barrier=threading.Barrier(4,timeout=5)
    started=[]
    class Calculator:
        def __init__(self,host,cfg):self.host=host
        def probe(self,*args,**kwargs):raise AssertionError('Already planned')
        def select_mcs(self,*args,**kwargs):raise AssertionError('Already planned')
        def exchange(self,request,product):
            assert request['kind']=='batch'
            started.append(self.host)
            barrier.wait()
            job={'parent_pose':parents[request['history']['lineage_id']]}
            for ordinal in range(request['cursor'],request['stop']):
                _,report,payload=outcome(db,job,ordinal)
                product(dict(_product=ordinal,report=report,payload=payload))
            return {'batch_done':True}
        def close(self):pass
    monkeypatch.setattr(worker,'SlurmSearch',Calculator)
    worker.worker_loop(db,cfg,1)
    assert sorted(started)==['cpu1','cpu1','cpu2','cpu2']
    with database.connect(db) as conn:
        assert conn.execute('SELECT attempted,unique_count FROM combichem3d_run').fetchone()==(4,4)
        assert conn.execute('SELECT accepted,reserved FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()==[(2,0),(2,0)]
        assert conn.execute("SELECT COUNT(*) FROM combichem3d_batch WHERE state!='done'").fetchone()==(0,)
