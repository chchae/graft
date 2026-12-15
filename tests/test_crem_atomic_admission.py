"""Single-pick admission preserves frozen choices, atomic quotas and recovery."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import time

import pytest

from graft import database
from graft.chemistry.combichem3d import crem_selection as selection
from test_crem_selection import balanced, growth_project, prepare_pool, run_job


def test_single_pick_matches_picker_and_uses_one_transaction(balanced,monkeypatch):
    db,cfg=balanced
    prepare_pool(db,cfg)
    with database.connect(db) as conn:
        rows=conn.execute("SELECT id,fingerprint FROM combichem3d_crem_candidate WHERE parent_pose=1 AND state='pending' "
                          'ORDER BY ro5,qed DESC,sa,smiles').fetchall()
    expected=selection.pick_candidates([dict(id=i,fingerprint=fp) for i,fp in rows],[],1,cfg['seed'])
    original=database.connect;sql=[]
    def connect(path):
        conn=original(path);conn.set_trace_callback(sql.append);return conn
    monkeypatch.setattr(database,'connect',connect)
    job=database.growth_claim(db,1,1,123)
    assert job['kind']=='batch' and (job['cursor'],job['stop'])==('0','1')
    assert sql.count('BEGIN IMMEDIATE')==1 and sql.count('COMMIT')==1
    assert not any('SELECT fingerprint FROM (' in statement for statement in sql)
    with database.connect(db) as conn:
        assert conn.execute("SELECT id FROM combichem3d_crem_candidate WHERE state='selected'").fetchall()==[(expected[0],)]
        assert conn.execute('SELECT state,owner FROM combichem3d_batch WHERE id=?',(job['id'],)).fetchone()==('running',123)
        assert conn.execute('SELECT reserved,quota FROM combichem3d_crem_parent WHERE parent_pose=1').fetchone()==(1,2)
        assert conn.execute('SELECT state,owner,token FROM combichem3d_crem_selection').fetchone()==('ready',None,None)


def test_concurrent_single_picks_never_overreserve_or_duplicate_ordinals(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs=list(pool.map(lambda owner:database.growth_claim(db,1,1,owner),range(8)))
    batches=[job for job in jobs if job['kind']=='batch']
    assert len(batches)==4 and len({job['id'] for job in batches})==4
    assert len({(job['parent_pose'],job['cursor']) for job in batches})==4
    assert all(job['kind'] in ('batch','wait') for job in jobs)
    with database.connect(db) as conn:
        assert conn.execute('SELECT accepted,reserved,quota FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()==[(0,2,2),(0,2,2)]
        assert conn.execute("SELECT count(*) FROM combichem3d_crem_candidate WHERE state='selected'").fetchone()==(4,)


def test_single_pick_does_not_bypass_selector_or_pending_fifo(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    selector=database.growth_claim(db,1,2,100)
    assert selector['kind']=='crem_select'
    assert database.growth_claim(db,1,1,101)=={'kind':'wait'}
    run_job(db,cfg,selector,time.time()+60)
    with database.connect(db) as conn:
        oldest=conn.execute('SELECT id FROM combichem3d_batch ORDER BY id LIMIT 1').fetchone()[0]
    recovered=database.growth_claim(db,1,1,101)
    assert recovered['id']==oldest and recovered['stop']=='2'


def test_failed_atomic_claim_rolls_back_selection_and_freeze(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    with database.connect(db) as conn:
        before=conn.execute('SELECT id,plan,allocated FROM combichem3d_pose ORDER BY id').fetchall()
        conn.execute("CREATE TRIGGER reject_native_claim BEFORE UPDATE OF state ON combichem3d_batch "
                     "WHEN NEW.state='running' BEGIN SELECT RAISE(ABORT,'injected claim failure'); END")
    with pytest.raises(sqlite3.IntegrityError,match='injected claim failure'):
        database.growth_claim(db,1,1,123)
    with database.connect(db) as conn:
        assert conn.execute('SELECT id,plan,allocated FROM combichem3d_pose ORDER BY id').fetchall()==before
        assert conn.execute('SELECT state,owner,token FROM combichem3d_crem_selection').fetchone()==('ready',None,None)
        assert conn.execute('SELECT sum(reserved) FROM combichem3d_crem_parent').fetchone()==(0,)
        assert conn.execute("SELECT count(*) FROM combichem3d_crem_candidate WHERE state='selected'").fetchone()==(0,)
        assert conn.execute('SELECT count(*) FROM combichem3d_batch').fetchone()==(0,)
        conn.execute('DROP TRIGGER reject_native_claim')
    assert database.growth_claim(db,1,1,124)['kind']=='batch'


def test_abandoned_atomic_batch_resumes_same_choice_and_ordinal(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    first=database.growth_claim(db,1,1,123)
    with database.connect(db) as conn:
        selected=conn.execute("SELECT id,parent_pose,ordinal FROM combichem3d_crem_candidate WHERE state='selected'").fetchall()
        plan=conn.execute('SELECT plan FROM combichem3d_pose WHERE id=?',(first['parent_pose'],)).fetchone()
    database.growth_start_session(db,cfg)
    recovered=database.growth_claim(db,1,1,124)
    assert recovered==first
    with database.connect(db) as conn:
        assert conn.execute("SELECT id,parent_pose,ordinal FROM combichem3d_crem_candidate WHERE state='selected'").fetchall()==selected
        assert conn.execute('SELECT plan FROM combichem3d_pose WHERE id=?',(first['parent_pose'],)).fetchone()==plan


@pytest.mark.parametrize('stop', ['deadline','target'])
def test_single_pick_does_not_admit_after_stop(balanced,stop):
    db,cfg=balanced
    prepare_pool(db,cfg)
    with database.connect(db) as conn:
        if stop=='deadline':conn.execute('UPDATE combichem3d_run SET deadline=0')
        else:conn.execute('UPDATE combichem3d_run SET unique_count=4')
    assert database.growth_claim(db,1,1,123) is None
    with database.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM combichem3d_batch').fetchone()==(0,)
        assert conn.execute("SELECT count(*) FROM combichem3d_crem_candidate WHERE state='selected'").fetchone()==(0,)


def test_parent_index_migration_preserves_live_claim_and_uses_covering_search(balanced):
    db,cfg=balanced
    prepare_pool(db,cfg)
    claimed=database.growth_claim(db,1,1,123)
    with database.connect(db) as conn:
        conn.execute('DROP INDEX combichem3d_original_parent_state')
        before={table:conn.execute(f'SELECT * FROM {table}').fetchall() for table in
                ('compound','combichem3d_pose','combichem3d_batch','combichem3d_crem_candidate','combichem3d_crem_parent')}
    assert not database.growth_initialize(db,cfg,'test-fingerprint',[])
    with database.connect(db) as conn:
        for table,rows in before.items():assert conn.execute(f'SELECT * FROM {table}').fetchall()==rows
        for state in ('pending','running'):
            plan=conn.execute('EXPLAIN QUERY PLAN SELECT 1 FROM combichem3d_pose WHERE generated=0 AND plan_state=? LIMIT 1',(state,)).fetchall()
            assert any('SEARCH' in row[3] and 'combichem3d_original_parent_state' in row[3] for row in plan)
        assert conn.execute('SELECT owner,state FROM combichem3d_batch WHERE id=?',(claimed['id'],)).fetchone()==(123,'running')
