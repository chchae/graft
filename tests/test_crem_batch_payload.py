"""Compact wire plans keep existing native readers, seeds and pose results."""
import copy
import json
from queue import Queue
import socket
import time

import pytest

from graft import database
from graft.stages import combichem_product as product
from graft.stages import combichem_3d as stage, combichem_slurm as slurm, combichem_slurm_worker as worker
from graft.chemistry.combichem3d.assembly import assemble
from graft.chemistry.combichem3d.history import canonical_smiles
from test_combichem_slurm_pipeline import project, node


def test_compact_plan_retains_original_global_ordinals_without_mutation():
    plan=dict(kind='crem_single_addition',operations=[dict(source_ordinal=100+i) for i in range(1000)],
              order=list(reversed(range(1000))),sites=['uid'],pools=[])
    before=copy.deepcopy(plan)
    compact=product.batch_plan(plan,37,39)
    assert plan==before and len(compact['operations'])==2
    assert compact['order'][:37]==[None]*37
    for ordinal in (37,38):
        assert compact['operations'][compact['order'][ordinal]]==plan['operations'][plan['order'][ordinal]]
    assert len(json.dumps(compact))<len(json.dumps(plan))/10
    assert product.batch_plan(compact,37,39)==compact


@pytest.mark.parametrize('cursor,stop', [(-1,1),(2,1),(0,4)])
def test_compaction_rejects_foreign_ranges(cursor,stop):
    with pytest.raises(ValueError,match='outside'):
        product.batch_plan(dict(kind='crem_single_addition',operations=[{},{}]),cursor,stop)


def test_compaction_rejects_invalid_operations_and_keeps_legacy_combinations():
    with pytest.raises(ValueError,match='invalid'):
        product.batch_plan(dict(kind='crem_single_addition',operations=[{}],order=[None]),0,1)
    legacy=dict(sites=['uid'],pools=[['*C']])
    assert product.batch_plan(legacy,0,1) is legacy
    empty=product.batch_plan(dict(kind='crem_single_addition',operations=[{},{}]),2,2)
    assert empty['operations']==[] and empty['order']==[None,None]


def test_compact_native_batch_matches_full_plan_reports_poses_and_history(project,tmp_path,monkeypatch):
    _,cfg=project
    db,_=stage.prepare_project(cfg)
    row=database.growth_parent(db,1)
    parent=stage.restore_parent(row)
    uid=row['history']['attachments'][0]
    fragments=['*C','*CC','*N','*O']
    smiles=[canonical_smiles(assemble(parent,row['history'],[uid],[fragment],'check')[0]) for fragment in fragments]
    operations=[dict(site=uid,fragment=fragments[i%4],crem_smiles=smiles[i%4],source_ordinal=1000+i) for i in range(400)]
    plan=dict(kind='crem_single_addition',operations=operations,order=list(reversed(range(400))))
    row=dict(row,plan=plan)
    job=dict(id=1,kind='batch',parent_pose=1,cursor='37',stop='39')
    deadline=time.time()+60
    with node(cfg,tmp_path,monkeypatch):
        client=slurm.SlurmSearch(socket.gethostname(),cfg)
        try:
            expected=[]
            assert client.exchange(dict(kind='batch',molblock=row['molblock'],history=row['history'],plan=plan,
                cursor=37,stop=39,deadline=deadline),product=expected.append)=={'batch_done':True}
            assert any(value['payload'] is not None for value in expected)
            received=[]
            exchange=client.exchange
            def observed(request,*a,**kw):
                received.append(request)
                return exchange(request,*a,**kw)
            monkeypatch.setattr(client,'exchange',observed)
            events=Queue()
            worker.calculate(client,0,job,row,deadline,events)
            actual=[]
            while not events.empty():actual.append(events.get_nowait())
            assert [value for kind,slot,value in actual if kind=='product']==expected
            assert [(kind,slot) for kind,slot,value in actual]==[('product',0),('product',0),('done',0)]
            assert [r['_product'] for r in expected]==[37,38]
            assert len(json.dumps(received[0]['plan']))<len(json.dumps(plan))/10
            assert received[0]['history']==row['history']
        finally:
            client.close()
