"""Pure parent subprocesses, ordered results and durable completed mappings."""
import copy
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
import time
from types import SimpleNamespace

import pytest
from rdkit import Chem

from graft import _core, config, database
from graft.stages import crem_parent_pose as stage
from test_crem_parent_pose import parent


@pytest.fixture
def mapping(tmp_path, parent):
    row, mol = parent
    args = SimpleNamespace(db_path=tmp_path/'project.sqlite', mcs_cpus=2, mcs_timeout=5)
    parents = [dict(copy.deepcopy(row), compound_id=cid) for cid in (42,43,44)]
    poses = {p['compound_id']:Chem.RenumberAtoms(mol, list(reversed(range(mol.GetNumAtoms())))) for p in parents}
    scores = {p['compound_id']:-8.0 for p in parents}
    with database.connect(args.db_path) as conn:
        _core.create_sqlite_schema(conn)
        for p in parents:
            conn.execute('INSERT INTO compound(id,name,smiles,iteration,state) VALUES (?,?,?,?,?)',
                         (p['compound_id'],f"CMPID_{p['compound_id']}",'CCc1ccccc1',3,'generated'))
    return args, parents, poses, scores


def run(mapping, source='source'):
    args, parents, poses, scores = mapping
    return stage._map_parents(args, 4, parents, poses, source, scores)


def test_spawn_matches_serial_and_reuses_completed_results(mapping, monkeypatch):
    args, parents, poses, scores = mapping
    expected = [stage.constrain_parent(p, poses[p['compound_id']], timeout=5) for p in parents]
    environment = {k:os.environ.get(k) for k in ('OMP_NUM_THREADS','MKL_NUM_THREADS','OPENBLAS_NUM_THREADS')}
    actual = run(mapping)
    assert actual == expected
    assert environment == {k:os.environ.get(k) for k in environment}
    assert len(database.crem_parent_mapping_cache(args.db_path,4)) == 3
    monkeypatch.setattr(stage,'_map_parent',lambda *a:pytest.fail('Completed mappings must be reused'))
    for pose in poses.values():
        pose.SetProp('_MolFileInfo','fresh export timestamp')
        pose.SetProp('_MolFileComments','fresh export comment')
    args.mcs_cpus = 1  # Operational parallelism does not invalidate the cache.
    assert run(mapping) == expected


@contextmanager
def threaded(workers):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        yield pool


def test_completion_order_persists_immediately_but_preserves_elite_order(mapping, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger='graft.combichem3d')
    original = stage._map_parent
    def compute(parent, *a):
        if parent['compound_id']==42:
            # The faster parent must be committed before the slow first elite.
            until = time.monotonic()+10
            while not database.crem_parent_mapping_cache(mapping[0].db_path,4):
                assert time.monotonic()<until
                time.sleep(.01)
        return original(parent,*a)
    monkeypatch.setattr(stage,'_mapping_pool',threaded)
    monkeypatch.setattr(stage,'_map_parent',compute)
    persisted=[]
    save=database.save_crem_parent_mapping
    def record(*a):
        save(*a);persisted.append(a[3])
    monkeypatch.setattr(database,'save_crem_parent_mapping',record)
    rows=run(mapping)
    assert persisted[0]==43
    assert [r['compound_id'] for r in rows]==[42,43,44]
    assert 'progress=3/3' in caplog.text and 'seconds=' in caplog.text


def test_failure_keeps_other_completed_results_for_restart(mapping, monkeypatch):
    original=stage._map_parent
    def compute(parent,*a):
        if parent['compound_id']==42:
            raise ValueError('CMPID_42 injected mapping failure')
        return original(parent,*a)
    monkeypatch.setattr(stage,'_mapping_pool',threaded)
    monkeypatch.setattr(stage,'_map_parent',compute)
    with pytest.raises(ValueError,match='CMPID_42'):
        run(mapping)
    cache=database.crem_parent_mapping_cache(mapping[0].db_path,4)
    assert {r['compound_id'] for r in cache.values()}=={43}
    seen=[]
    def retry(parent,*a):
        seen.append(parent['compound_id']);return original(parent,*a)
    monkeypatch.setattr(stage,'_map_parent',retry)
    assert [r['compound_id'] for r in run(mapping)]==[42,43,44]
    assert set(seen)=={42,44}


@pytest.mark.parametrize('changed',['timeout','history','pose','source','score','protocol'])
def test_cache_requires_identical_scientific_inputs(mapping,monkeypatch,changed):
    args,parents,poses,scores=mapping
    args.mcs_cpus=1
    run(mapping)
    if changed=='timeout':args.mcs_timeout+=1
    elif changed=='history':
        for p in parents:p['history']['lineage_id']='different'
    elif changed=='pose':
        for mol in poses.values():
            xyz=mol.GetConformer().GetAtomPosition(0);xyz.x+=.01
            mol.GetConformer().SetAtomPosition(0,xyz)
    elif changed=='score':scores.update({cid:-9. for cid in scores})
    elif changed=='protocol':monkeypatch.setattr(stage,'_mapping_protocol',lambda:{'version':'changed'})
    original=stage._map_parent;seen=[]
    def compute(parent,*a):
        seen.append(parent['compound_id']);return original(parent,*a)
    monkeypatch.setattr(stage,'_map_parent',compute)
    run(mapping,source='new' if changed=='source' else 'source')
    assert seen==[42,43,44]
    assert len(database.crem_parent_mapping_cache(args.db_path,4))==6


def test_cache_corruption_and_conflicting_results_fail_closed(mapping):
    args,*_=mapping
    args.mcs_cpus=1
    row=run(mapping)[0]
    cached=database.crem_parent_mapping_cache(args.db_path,4)
    key=next(k for k,v in cached.items() if v['compound_id']==42)
    database.save_crem_parent_mapping(args.db_path,4,key,42,row)
    changed=copy.deepcopy(row);changed['history']['lineage_id']='wrong'
    with pytest.raises(RuntimeError,match='existing result retained'):
        database.save_crem_parent_mapping(args.db_path,4,key,42,changed)
    with database.connect(args.db_path) as conn:
        conn.execute("UPDATE crem_parent_mapping SET result='{}' WHERE fingerprint=?",(key,))
    with pytest.raises(RuntimeError,match='Corrupt completed parent mapping'):
        run(mapping)


@pytest.mark.parametrize('value',[False,0,-1,1.5,'4'])
def test_mcs_cpu_config_rejects_invalid_limits(tmp_path,value):
    with pytest.raises(ValueError,match='mcs-cpus must be a positive integer'):
        config.generation_settings({'mcs-cpus':value},tmp_path)


def test_mcs_cpu_default_and_override(tmp_path):
    assert config.generation_settings({},tmp_path)['mcs_cpus']==32
    assert config.generation_settings({'mcs-cpus':1},tmp_path)['mcs_cpus']==1
