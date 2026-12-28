"""CReM on pure node calculators; toy receptors/scores do not validate affinity."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rdkit import Chem

from graft import database
from graft.config import combichem_3d_settings
from graft.chemistry.combichem3d import crem_growth
from graft.chemistry.combichem3d.clashes import BumpChecker, load_receptor
from graft.chemistry.combichem3d.evaluation import Evaluator
from graft.stages import combichem_3d as stage, combichem_compute as compute
from graft.stages import combichem_product as product, combichem_slurm as slurm
from graft.stages import crem_generate, generate, druglike
from test_combichem_crem import project as growth_project
from test_crem_pipeline import project as pipeline_project, _score_generation
from test_combichem_slurm_pipeline import node


def slurm_config(args, tmp_path):
    env=tmp_path/'generate-env.sh'
    env.write_text('export PATH=/home1/conda/envs/graft/bin:$PATH\n')
    path=args.toml_file
    path.write_text(path.read_text()+f'''
execution-backend = "slurm"
remote-env-script = "{env}"
slurm-host = "slurm"
slurm-nodes = 1
slurm-cpus-per-node = 2
slurm-memory-mb = 4096
slurm-time-limit = 600
slurm-poll-seconds = 1.0
coordinator-processes = 1
''')
    return combichem_3d_settings(path)


def test_crem_slurm_configuration_and_scientific_fingerprint(pipeline_project,tmp_path):
    args=pipeline_project
    cfg=slurm_config(args,tmp_path)
    assert cfg['processes']==2 and cfg['coordinator-processes']==1
    assert cfg['generation-backend']=='crem' and cfg['growth-mode']=='fixed-frame'
    cfg=crem_generate.settings(args,1,tmp_path/'run')
    # Materialization is normally done by the integrated stage; the fixture
    # already uses SDF inputs, so source files are suitable fingerprint inputs.
    before=crem_generate._fingerprint(cfg,[])
    Path(cfg['remote-env-script']).write_text('export PATH=/different/bin:$PATH\n')
    assert crem_generate._fingerprint(cfg,[])!=before


def test_crem_second_server_is_pinned_only_for_fresh_work(tmp_path):
    from graft.stages import crem_second_server
    settings = dict(host='primer', cpus=2, directory='/home1/prime_share')
    args = SimpleNamespace(second_server=settings, generate_second_python='/conda/graft/bin/python')
    assert crem_second_server.configure(args, tmp_path, saved={'plan': {}}) is None
    pinned = crem_second_server.configure(args, tmp_path, saved=None)
    assert pinned == dict(settings, python=args.generate_second_python)
    args.second_server = None
    assert crem_second_server.configure(args, tmp_path, saved={'plan': {}}) == pinned


def test_generate_passes_second_server_slots_to_crem_supervisor(pipeline_project, tmp_path, monkeypatch):
    from graft.stages import crem_second_server
    args = pipeline_project
    slurm_config(args, tmp_path)
    args.second_server = dict(host='primer', cpus=192, directory=str(tmp_path))
    calls = []

    @contextmanager
    def allocate(cfg, flags):
        cfg['slurm-allocated-hosts'] = {'slurm-node': 2}
        yield SimpleNamespace(result=None)

    @contextmanager
    def calculators(cfg, second):
        assert second['host'] == 'primer'
        assert Path(cfg['excluded-smiles-path']).is_file()
        cfg['slurm-allocated-hosts']['127.0.0.1'] = second['cpus']
        yield

    def supervise(cfg, db, iteration):
        calls.append((iteration, dict(cfg['slurm-allocated-hosts'])))
        raise RuntimeError('test stop before any calculation')

    monkeypatch.setattr(slurm, 'allocation', allocate)
    monkeypatch.setattr(crem_second_server, 'calculators', calculators)
    monkeypatch.setattr(stage, 'supervise', supervise)
    with pytest.raises(RuntimeError, match='test stop before any calculation'):
        generate._run_stage(args, 1)
    assert calls == [(1, {'slurm-node': 2, '127.0.0.1': 192})]


def test_crem_slurm_products_match_local_including_exclusions(growth_project,tmp_path,monkeypatch):
    cfg=growth_project
    cfg['max-iteration']=1
    db,first=stage.prepare_project(cfg)
    # Plan locally, then execute the exact saved ordinal range both ways.
    stage.supervise(cfg,db,first)
    row=database.growth_parent(db,1)
    assert row['plan']['kind']=='crem_single_addition' and row['plan']['operations']
    parent=stage.restore_parent(row)
    checker=BumpChecker(load_receptor(cfg['receptor'],cfg),cfg)
    deadline=time.time()+60
    count=min(4,len(row['plan']['operations']))
    evaluator=Evaluator(cfg['reference-smiles'],cfg['filters'])
    initial=[product.evaluate_product(parent,row['history'],row['plan'],i,cfg,checker,evaluator,deadline)
             for i in range(count)]
    excluded=[payload['smiles'] for _,payload in initial if payload]
    assert excluded
    snapshot=tmp_path/'excluded.json'
    snapshot.write_text(json.dumps(excluded))
    cfg.update({'pipeline-generation':True,'excluded-smiles-path':str(snapshot),
                'excluded-smiles-sha256':hashlib.sha256(snapshot.read_bytes()).hexdigest()})
    evaluator=Evaluator(cfg['reference-smiles'],cfg['filters'],excluded_smiles=excluded)
    expected=[product.evaluate_product(parent,row['history'],row['plan'],i,cfg,checker,evaluator,deadline)
              for i in range(count)]
    assert any('already_in_project' in report.get('filter_rejections',[]) for report,_ in expected)
    with node(cfg,tmp_path/'native',monkeypatch):
        remote=slurm.SlurmSearch(socket.gethostname(),cfg)
        try:
            received=[]
            result=remote.exchange(dict(kind='batch',molblock=row['molblock'],history=row['history'],
                plan=row['plan'],cursor=0,stop=count,deadline=deadline),product=received.append)
            assert result=={'batch_done':True}
            assert [(r['report'],r['payload']) for r in received]==expected
        finally:
            remote.close()


def test_node_crem_candidates_match_local_and_resume_after_lost_reply(growth_project,tmp_path,monkeypatch):
    cfg=growth_project
    db,_=stage.prepare_project(cfg)
    database.growth_start_session(db,cfg)
    row=database.growth_parent(db,1)
    parent=stage.restore_parent(row)
    sites=crem_growth.candidate_sites(parent,row['history'])
    expected={uid:crem_growth.site_candidates(parent,row['history'],uid,cfg) for uid in sites}
    assert any(expected.values())
    calls=[]
    with node(cfg,tmp_path/'native-candidates',monkeypatch):
        remote=slurm.SlurmSearch(socket.gethostname(),cfg)
        try:
            monkeypatch.setattr(crem_growth,'site_candidates',Mock(side_effect=AssertionError('No local candidates')))
            def candidates(parent,history,uid,settings):
                result=remote.crem_candidates(parent,history,uid,settings)
                assert result==expected[uid]
                calls.append(uid)
                if len(calls)==2:
                    raise slurm.RemoteCalculationError('lost candidate reply')
                return result
            def plan():
                crem_growth.plan_parent(db,dict(parent_pose=1),cfg,None,time.time()+60,
                    probe_fn=lambda *a:dict(status='PASS',reason='synthetic',pose=None),
                    candidates_fn=candidates)
            with pytest.raises(slurm.RemoteCalculationError,match='lost candidate reply'):
                plan()
            saved=database.growth_parent(db,1)
            assert saved['plan'] is None
            assert saved['probes'][sites[0]]['crem_candidates']==expected[sites[0]]
            assert 'crem_candidates' not in saved['probes'][sites[1]]
            assert saved['probes'][sites[1]]['status']=='PASS'  # Transport is not UNRESOLVED.
            plan()
            saved=database.growth_parent(db,1)
            assert saved['plan']['operations']==[op for uid in sites for op in expected[uid]]
            assert calls==[sites[0],sites[1],*sites[1:]]
            plan()  # Saved candidate pools must never be recalculated.
            assert calls==[sites[0],sites[1],*sites[1:]]
        finally:
            remote.close()


def test_node_crem_library_error_retains_radius_history_and_calculator(growth_project,tmp_path,monkeypatch):
    cfg=growth_project
    db,_=stage.prepare_project(cfg)
    database.growth_start_session(db,cfg)
    cfg=cfg | {'crem-radius':3}
    def candidates(parent,history,uid,settings):
        if settings['crem-radius']==2:
            raise sqlite3.OperationalError('no such table: radius2')
        return []
    monkeypatch.setattr(crem_growth,'site_candidates',candidates)
    with node(cfg,tmp_path/'native-error',monkeypatch):
        remote=slurm.SlurmSearch(socket.gethostname(),cfg)
        try:
            monkeypatch.setattr(crem_growth,'site_candidates',Mock(side_effect=AssertionError('No local candidates')))
            crem_growth.plan_parent(db,dict(parent_pose=1),cfg,None,time.time()+60,
                probe_fn=lambda *a:dict(status='PASS',reason='synthetic',pose=None),
                candidates_fn=remote.crem_candidates)
            saved=database.growth_parent(db,1)
            assert saved['plan']['total']==0
            for report in saved['probes'].values():
                assert report['status']=='UNRESOLVED' and report['failed_stage']=='crem_generation'
                assert report['reason']=='no such table: radius2'
                assert report['crem_radius_attempts']==[dict(radius=3,candidate_count=0)]
                assert 'crem_candidates' not in report
            # A scientific error must not kill the persistent calculator.
            row=database.growth_parent(db,1)
            assert remote.crem_candidates(stage.restore_parent(row),row['history'],
                                          row['history']['attachments'][0],cfg)==[]
        finally:
            remote.close()


@pytest.mark.parametrize('reply',[None, [], {}, {'candidates':None}, {'candidates':[{}]}])
def test_bad_candidate_reply_retains_claim_without_scientific_failure(monkeypatch,reply):
    remote=slurm.SlurmSearch('unused',{})
    monkeypatch.setattr(remote,'exchange',lambda request:reply)
    mol=Chem.MolFromSmiles('C')
    monkeypatch.setattr(slurm.provenance,'snapshot',lambda *a:{})
    with pytest.raises(slurm.RemoteCalculationError,match='claim retained'):
        remote.crem_candidates(mol,{},'site',{'crem-radius':1})


def test_calculator_rejects_crem_version_or_changed_exclusion_before_ready(growth_project,tmp_path):
    cfg=growth_project
    cfg['runtime-versions']=stage.versions() | {'crem':'wrong-version'}
    output=io.StringIO()
    with pytest.raises(RuntimeError,match='versions differ'):
        compute.serve(io.StringIO(json.dumps(cfg)+'\n'),output)
    assert output.getvalue()==''
    cfg['runtime-versions']['crem']=crem_growth.validate_database(cfg)
    path=tmp_path/'excluded.json';path.write_text('[]')
    cfg.update({'pipeline-generation':True,'excluded-smiles-path':str(path),'excluded-smiles-sha256':'wrong'})
    with pytest.raises(RuntimeError,match='exclusion snapshot changed'):
        compute.serve(io.StringIO(json.dumps(cfg)+'\n'),output)
    assert output.getvalue()==''


def test_integrated_slurm_two_iterations_preserve_parent_constraints_and_completed_results(
        pipeline_project,tmp_path,monkeypatch):
    args=pipeline_project
    slurm_config(args,tmp_path)
    calls=[]
    pool_stats = {}
    @contextmanager
    def allocated(cfg,flags):
        # Initialization/exclusion publication precedes native allocation;
        # project population import must follow verified native shutdown.
        assert database.growth_saved_settings(Path(cfg['out-dir'])/'combichem3d.sqlite')
        cfg['slurm-allocated-hosts']={socket.gethostname():2}
        session=SimpleNamespace(result=None)
        with node(cfg,tmp_path/f"native-{cfg['max-iteration']}",monkeypatch):
            with monkeypatch.context() as patch:
                patch.setattr(stage,'load_library',Mock(side_effect=AssertionError('No SMI library for CReM')))
                patch.setattr(stage,'BumpChecker',Mock(side_effect=AssertionError('No local geometry calculation')))
                patch.setattr(crem_growth,'methyl_probe',Mock(side_effect=AssertionError('Probe must run on node')))
                patch.setattr(crem_growth,'site_candidates',Mock(side_effect=AssertionError('Candidates must run on node')))
                patch.setattr(product,'evaluate_product',Mock(side_effect=AssertionError('Product must run on node')))
                yield session
            assert session.result['stop_reason']=='exhausted'
            with database.connect(args.db_path) as conn:
                assert conn.execute('SELECT count(*) FROM compound WHERE iteration=?',
                                    (cfg['max-iteration'],)).fetchone()[0]==0
        calls.append(cfg['max-iteration'])
        # Inspect the live scratch schema at the handoff boundary, before retirement.
        growth_db = Path(cfg['out-dir'])/'combichem3d.sqlite'
        with database.growth_connection(growth_db) as conn:
            report = json.loads(conn.execute('SELECT report FROM combichem3d_crem_selection').fetchone()[0])
            counts = conn.execute('SELECT SUM(accepted),SUM(reserved) FROM combichem3d_crem_parent').fetchone()
        pool_stats[cfg['max-iteration']] = report['pool_count'], counts
    monkeypatch.setattr(slurm,'allocation',allocated)
    generate._run_stage(args,1)
    druglike._run_stage(args,1)
    ids=_score_generation(args,1)
    generate._run_stage(args,2)
    saved=database.crem_generation(args.db_path,2)
    assert saved['state']=='done' and saved['population_count']>0
    assert [p['compound_id'] for p in saved['plan']['parents']]==list(reversed(ids))
    with database.connect(args.db_path) as conn:
        histories=[json.loads(r[0]) for r in conn.execute('SELECT history FROM crem_compound_pose WHERE iteration=2')]
    assert histories and all(h['constraint_reference']['compound_id'] in ids for h in histories)
    # The integrated policy is active through real node TCP calculations too.
    # 2D candidates have no 3D pose until a worker reserves a diverse batch.
    pool_count, counts = pool_stats[2]
    assert pool_count <= 10*args.target_count
    assert counts == (saved['population_count'], 0)
    assert not (args.output/'iter02/02-generate/crem/combichem3d.sqlite').exists()
    assert calls==[1,2]
    # Completed generation skips allocation and all fresh fingerprint checks.
    generate._run_stage(args,2)
    assert calls==[1,2]


@pytest.mark.parametrize('fault',['missing_completion','native_failure'])
def test_integrated_failure_retains_results_and_retries_without_duplicate_import(
        pipeline_project,tmp_path,monkeypatch,fault):
    args=pipeline_project
    slurm_config(args,tmp_path)
    passes=[]
    recovered_rows = []
    @contextmanager
    def allocated(cfg,flags):
        index=len(passes)
        passes.append(index)
        cfg['slurm-allocated-hosts']={socket.gethostname():2}
        session=SimpleNamespace(result=None)
        with node(cfg,tmp_path/f'native-{index}',monkeypatch):
            with monkeypatch.context() as patch:
                if index==0 and fault=='missing_completion':
                    original=slurm.SlurmSearch.exchange
                    def incomplete(self,request,*a,**kw):
                        result=original(self,request,*a,**kw)
                        return {} if request.get('kind')=='batch' else result
                    patch.setattr(slurm.SlurmSearch,'exchange',incomplete)
                yield session
        if index==0 and fault=='native_failure':
            raise RuntimeError('Native allocation failed; results retained')
        if index:
            recovered_rows.extend(database.growth_rows(
                Path(cfg['out-dir'])/'combichem3d.sqlite', 'combichem3d_attempt',
            ))
    monkeypatch.setattr(slurm,'allocation',allocated)
    with pytest.raises(RuntimeError,match='incomplete|allocation failed'):
        generate._run_stage(args,1)
    with database.connect(args.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM compound WHERE iteration=1').fetchone()[0]==0
    db=args.output/'iter01/02-generate/crem/combichem3d.sqlite'
    attempts=database.growth_run_info(db)['attempted']
    assert attempts>0
    generate._run_stage(args,1)
    assert database.crem_generation(args.db_path,1)['state']=='done'
    rows = recovered_rows
    assert len({(r['parent_pose'],r['ordinal']) for r in rows})==len(rows)
    assert len(rows)>=attempts
    assert not db.exists()
    with database.connect(args.db_path) as conn:
        count=conn.execute('SELECT count(*) FROM compound WHERE iteration=1').fetchone()[0]
        assert count==database.crem_generation(args.db_path,1)['population_count']>0


@pytest.mark.skipif(os.environ.get('GRAFT_TEST_SLURM')!='1',reason='Explicit real Slurm smoke only')
def test_native_allocation_smoke(pipeline_project,tmp_path):
    args=pipeline_project
    slurm_config(args,tmp_path)
    generate._run_stage(args,1)
    saved=database.crem_generation(args.db_path,1)
    assert saved['state']=='done' and saved['population_count']>0
    root=args.output/'iter01/02-generate/crem/slurm'
    sessions=list(root.glob('run-*'))
    assert len(sessions)==1
    receipt=json.loads((sessions[0]/'completed.json').read_text())
    assert receipt['stop_reason']=='exhausted' and receipt['attempted']>0
    assert receipt['coordinator']==socket.gethostname()
    generate._run_stage(args,1)
    assert len(list(root.glob('run-*')))==1
    print('NATIVE_SLURM_SMOKE='+json.dumps(dict(receipt=receipt,population=saved['population_count'],
        session=str(sessions[0])),sort_keys=True))


def test_crem_calculator_tunnels_have_distinct_pinned_identities(tmp_path, monkeypatch):
    from graft.stages import crem_second_server

    servers = [dict(host=host, cpus=3, directory='/share') for host in ('primer', 'primer1', 'primer2')]
    args = SimpleNamespace(second_server=servers[0], second_servers=servers)
    saved = crem_second_server.configure(args, tmp_path, saved=None)
    args.second_server = None
    args.second_servers = []
    assert crem_second_server.configure(args, tmp_path, saved={'plan': {}}) == saved
    cfg = {'slurm-allocated-hosts': {'slurm-node': 2}}
    started = {}

    @contextmanager
    def calculator(config, server, host):
        assert host not in started
        started[host] = server['host']
        try:
            yield
        finally:
            del started[host]

    monkeypatch.setattr(crem_second_server, '_calculator_pool', calculator)
    with crem_second_server.calculators(cfg, saved):
        assert list(started.values()) == ['primer', 'primer1', 'primer2']
    assert not started
