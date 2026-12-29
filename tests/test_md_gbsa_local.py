"""Prime transport/recovery regressions; mocked energies do not validate science."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from graft import _core, database, md_gbsa, md_gbsa_local as local
from graft import md_gbsa_local_native as calculator, md_gbsa_native as native
from graft import schrodinger_guard as guard
from graft.config import md_gbsa_settings


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())


@pytest.fixture
def task(tmp_path, monkeypatch):
    root = tmp_path/'share/graft-run/CMPID_1/replica01'
    files = {'prime/frames.maegz': b'frames', 'frames.json': [dict(frame=0,time_ps=1000,ligand_rmsd=.2)],
             'identity.json': dict(id=1), 'md/md.job.json': dict(job_id='upstream',downloaded=True)}
    for name, value in files.items():
        write(root/name, value)
    config = dict(mode='adam_prime_v1',id=1,slots=16,source_root='/md/run/CMPID_1/replica01',
                  protocol=dict(snapshots=1,seed=1,prime_job_type='REAL_MIN',prime_flexdist=6.0,
                                prime_flexgroup='residue'),
                  files={name:local.digest(root/name) for name in files})
    write(root/'input.json',config)
    monkeypatch.setattr(calculator, 'frame_count', lambda path: config['protocol']['snapshots'])
    return root, config


@pytest.mark.parametrize('key,value', [('local-compute',1),('local-compute','true'),
    ('local-cpus',193),('local-cpus',0),('local-cpus',True),('local-cpus',2.5),
    ('local-host','-adam'),('local-work-dir','relative'),('local-schrodinger','relative')])
def test_config_rejects_invalid_local_settings(key,value):
    with pytest.raises(ValueError, match='md-gbsa'):
        md_gbsa_settings({'md-gbsa-'+key:value})


def test_local_defaults_and_legacy_protocol_stays_separate():
    config = md_gbsa_settings({})
    assert config['md_gbsa_local_compute'] is False
    assert config['md_gbsa_local_cpus'] == 16
    assert config['md_gbsa_local_host'] == 'primer'
    assert config['md_gbsa_local_work_dir'] == '/home1/prime_share'
    settings = dict(root='/remote/run',protocol=dict(seed=1))
    assert local.add_settings(SimpleNamespace(),settings) == settings
    assert 'prime_job_type' not in settings['protocol']


def test_second_server_routes_pin_cpu_budget_and_export_paths(tmp_path, monkeypatch):
    config = {
        'second-server': f'primer1:192:{tmp_path}/one;primer2:128:{tmp_path}/two;',
        'prime-gbsa-local-schrodinger': '/prime/suite',
        'prime-gbsa-local-cpus': 160,
        'md-gbsa-local-cpus': 144,
    }
    args = SimpleNamespace(**md_gbsa_settings(config))
    monkeypatch.setattr(local, 'remote_path', lambda path: Path('/export')/path.parent.name/path.name)
    settings = local.add_settings(args, dict(root='/slurm/run', ranking_ids=list(range(1, 9)), protocol={}))
    ports = local.backends(settings)
    assert [(p['ssh_host'], p['slots'], p['suite']) for p in ports] == [
        ('primer1', 144, '/prime/suite'), ('primer2', 128, '/prime/suite')]
    assert [p['ids'] for p in ports] == [[1, 3, 5, 7], [2, 4, 6, 8]]
    assert settings['protocol'] == {'prime_job_type': 'ENERGY'}

    calls = []
    def remote(backend, action, root, *extra):
        calls.append((backend['ssh_host'], action, root))
        return 'GRAFT_MD='+json.dumps(dict(owner=local.owner(settings, backend)))
    monkeypatch.setattr(md_gbsa, 'remote_call', remote)
    local.prepare(settings)
    backend = local.backend_for(settings, 2)
    local.call(backend, 'verify', local.task_root(settings, 2, 0))
    assert calls == [
        ('primer1', 'check', ports[0]['root']),
        ('primer2', 'check', ports[1]['root']),
        ('primer2', 'verify', ports[1]['root']+'/CMPID_2/replica01')]
    assert Path(ports[1]['shared_root'], 'owner.json').is_file()
    Path(ports[1]['shared_root'], 'owner.json').unlink()
    with pytest.raises(RuntimeError, match='launch reconciliation required'):
        local.prepare(settings, recover=True)
    assert not md_gbsa_settings(dict(config, **{'md-gbsa-local-compute': False}))['md_gbsa_local_compute']


def test_second_server_pool_preserves_frozen_energy_protocol(task):
    from graft.md_gbsa_jobcontrol import pool_command

    root, config = task
    config['protocol'] = dict(snapshots=1, seed=1, prime_job_type='ENERGY')
    write(root/'input.json', config)
    assert calculator.validate_input(root) == config
    command = pool_command(Path('/suite'), 192, 200, config['protocol']['prime_job_type'])
    assert command[command.index('-job_type')+1:command.index('-job_type')+3] == ['ENERGY', '-frozen']
    assert command[command.index('-HOST')+1] == 'localhost:192'
    assert command[command.index('-NJOBS')+1] == '200'


def test_adam_command_is_local_minimization_with_sixteen_slots(task,monkeypatch):
    root, config = task
    commands = []
    monkeypatch.setattr(native,'active_jobs',lambda *a:[])
    monkeypatch.setattr(native,'poll_job',lambda folder,phase,cmd,suite:
                        commands.append(cmd) or dict(status='running'))
    assert calculator.poll(root,Path('/adam/suite'))['status'] == 'running'
    cmd = commands[0]
    assert cmd[cmd.index('-HOST')+1] == 'localhost:16'
    assert cmd[cmd.index('-NJOBS')+1] == '1'
    assert cmd[cmd.index('-job_type')+1] == 'REAL_MIN'
    assert cmd[cmd.index('-rflexdist')+1] == '6.0'
    assert cmd[cmd.index('-rflexgroup')+1] == 'residue'
    assert '-frozen' not in cmd and not any('slurm' in part for part in cmd)


def test_changed_frames_cannot_launch(task,monkeypatch):
    root,_ = task
    (root/'prime/frames.maegz').write_bytes(b'changed')
    monkeypatch.setattr(native,'poll_job',lambda *a:pytest.fail('invalid input submitted'))
    with pytest.raises(RuntimeError,match='Frozen Prime input changed'):
        calculator.poll(root,Path('/suite'))


@pytest.mark.parametrize('status',['glide','prime_mmgbsa'])
def test_existing_adam_job_prevents_another_parent(task,monkeypatch,status):
    root,_ = task
    monkeypatch.setattr(native,'active_jobs',lambda *a:[dict(jobName=status)])
    monkeypatch.setattr(native,'poll_job',lambda *a:pytest.fail('conflicting submission'))
    assert calculator.poll(root,Path('/suite'))['status'] == 'pending'


def test_uncertain_other_project_reserves_adam_without_registered_native_job(task,monkeypatch):
    root,_ = task
    write(root.parents[2]/'graft-other/CMPID_8/replica01/prime/prime.job.json',dict(job_id=None,launching=True))
    monkeypatch.setattr(native,'active_jobs',lambda *a:[])
    monkeypatch.setattr(native,'poll_job',lambda *a:pytest.fail('uncertain launch ignored'))
    assert calculator.poll(root,Path('/suite'))['reason'] == 'Uncertain Prime launch'


def test_saved_active_parent_reserves_slots_even_when_absent_from_active_list(task,monkeypatch):
    root,_ = task
    write(root.parents[2]/'graft-other/CMPID_8/replica01/prime/prime.job.json',dict(job_id='saved'))
    monkeypatch.setattr(native,'active_jobs',lambda *a:[])
    monkeypatch.setattr(native,'native_rows',lambda *a:[dict(jobId='saved',status='RUNNING')])
    monkeypatch.setattr(native,'poll_job',lambda *a:pytest.fail('sixteen-slot reservation ignored'))
    assert calculator.poll(root,Path('/suite'))['status'] == 'pending'


def test_download_validates_before_publish_and_does_not_overwrite(task,monkeypatch,tmp_path):
    def transfer(command,stdout,**kw):
        stdout.write(b'frames')
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(local.subprocess,'run',transfer)
    target = tmp_path/'transfer/frames.maegz'
    with pytest.raises(RuntimeError,match='checksum'):
        local.download('slurm','/source',target,'wrong')
    assert not target.exists()
    local.download('slurm','/source',target,hashlib.sha256(b'frames').hexdigest())
    target.write_bytes(b'changed')
    with pytest.raises(RuntimeError,match='Frozen shared frame'):
        local.download('slurm','/source',target,hashlib.sha256(b'frames').hexdigest())
    assert target.read_bytes() == b'changed'


@pytest.mark.parametrize('status',['RUNNING','FAILED'])
def test_verification_refuses_live_or_failed_native_parent(task,monkeypatch,status):
    root,config = task
    write(root/'prime/prime.job.json',dict(job_id='prime'))
    monkeypatch.setattr(native,'native_rows',lambda *a:[dict(jobId='prime',status=status)])
    with pytest.raises(RuntimeError,match='active, failed or uncertain'):
        calculator.verify(root,Path('/suite'))


def test_retry_archives_only_prime_and_resumes_interrupted_moves(task,monkeypatch):
    root,config = task
    token = 'a'*32
    write(root/'prime/prime.job.json',dict(job_id='failed'))
    monkeypatch.setattr(native,'native_rows',lambda *a:[dict(jobId='failed',status='FAILED')])
    assert calculator.retry(root,Path('/suite'),token)['status'] == 'ready'
    assert (root/'md/md.job.json').exists()
    assert (root/'retry_history'/token/'prime/prime.job.json').exists()
    assert not (root/'prime/prime.job.json').exists()
    # Simulate a stop after the directory move, before copying frames back.
    (root/'prime/frames.maegz').unlink()
    assert calculator.retry(root,Path('/suite'),token)['status'] == 'ready'
    assert local.digest(root/'prime/frames.maegz') == config['files']['prime/frames.maegz']


@pytest.mark.parametrize('job_id,status',[(None,'DONE'),('job','RUNNING')])
def test_retry_never_rearms_uncertain_or_live_work(task,monkeypatch,job_id,status):
    root,_ = task
    write(root/'prime/prime.job.json',dict(job_id=job_id))
    monkeypatch.setattr(native,'native_rows',lambda *a:[dict(jobId='job',status=status)])
    with pytest.raises(RuntimeError,match='JobId|active or uncertain'):
        calculator.retry(root,Path('/suite'),'b'*32)
    assert not (root/'retry_history').exists()


@pytest.fixture
def project(task,tmp_path,monkeypatch):
    root,config = task
    db = tmp_path/'project.sqlite'
    with database.connect(db) as conn:
        _core.create_sqlite_schema(conn)
        conn.execute("INSERT INTO compound(name,smiles,iteration,state,docking_score,prime_gbsa_score) "
                     "VALUES ('one','C',1,'prime_gbsa_done',-10,-50)")
    settings = dict(root='/md/run',protocol=config['protocol'],replicates=1,ssh_host='slurm',
        suite='/md/suite',helper='/md/native',gpus=1,
        local_compute=dict(mode='adam_prime_v1',root=str(root.parents[1]),ssh_host='adam',
                           suite='/adam/suite',helper='/adam/helper',slots=16))
    write(root.parents[1]/'owner.json',local.owner(settings))
    database.freeze_md_gbsa_selection(db,1,settings,count=1,target_count=1,prime_count=1)
    args = SimpleNamespace(db_path=db,output=tmp_path,schrodinger=Path('/suite'),md_gbsa_enabled=True)
    directory = tmp_path/'iter01/09-md_gbsa'
    data = dict(status='done',id=1,mean=-70.,std=0.,protocol=config['protocol'],
                snapshots=[dict(frame=0,score=-70.,ligand_rmsd=.2)])
    archive = directory/'adam-results/CMPID_1/replica01'
    write(archive/'prime/prime_mmgbsa-out.maegz',b'coordinates')
    write(archive/'collected.json',dict(result=data,output_sha256=local.digest(archive/'prime/prime_mmgbsa-out.maegz')))
    monkeypatch.setattr(md_gbsa,'remote_call',lambda *a,**kw:'GRAFT_MD='+json.dumps(data))
    return args,settings,directory,data,root


def test_cleanup_only_after_database_commit_and_keeps_other_runs(project):
    args,settings,directory,data,root = project
    sibling = root.parents[2]/'another-project'
    sibling.mkdir()
    local.cleanup_committed(args,1,settings,directory)
    assert root.exists()  # Even validated/collected native output cannot delete inputs yet.
    database.store_md_gbsa_result(args.db_path,1,1,data)
    assert 'cleanup pending' in database.md_gbsa_completion_reason(args.db_path,1)
    local.cleanup_committed(args,1,settings,directory)
    assert not root.parent.exists()
    assert sibling.exists()
    assert database.md_gbsa_completion_reason(args.db_path,1) is None
    local.cleanup_committed(args,1,settings,directory)  # Idempotent after deletion.
    local.finish_cleanup(settings,[1])
    assert not Path(settings['local_compute']['root']).exists()
    assert (directory/'adam-results/CMPID_1/replica01/prime/prime_mmgbsa-out.maegz').exists()


def test_cleanup_retains_files_on_collection_corruption_or_unknown_native_status(project,monkeypatch):
    args,settings,directory,data,root = project
    database.store_md_gbsa_result(args.db_path,1,1,data)
    def unknown(*a,**kw):
        raise RuntimeError('JobServer unavailable')
    monkeypatch.setattr(md_gbsa,'remote_call',unknown)
    with pytest.raises(RuntimeError,match='JobServer unavailable'):
        local.cleanup_committed(args,1,settings,directory)
    assert root.exists()
    assert database.md_gbsa_completion_reason(args.db_path,1)
    (directory/'adam-results/CMPID_1/replica01/prime/prime_mmgbsa-out.maegz').write_bytes(b'corrupt')
    with pytest.raises(RuntimeError,match='coordinates changed'):
        local.cleanup_committed(args,1,settings,directory)
    assert root.exists()


def test_cleanup_restart_after_atomic_rename_needs_no_remote_job(project,monkeypatch):
    args,settings,directory,data,root = project
    database.store_md_gbsa_result(args.db_path,1,1,data)
    write(directory/'adam-results/CMPID_1/cleanup.json',dict(owner=local.owner(settings),id=1,results=[data]))
    root.parent.rename(root.parents[1]/'.collected-CMPID_1')
    monkeypatch.setattr(md_gbsa,'remote_call',lambda *a:pytest.fail('already verified before rename'))
    local.cleanup_committed(args,1,settings,directory)
    assert database.md_gbsa_completion_reason(args.db_path,1) is None
    assert not (root.parents[1]/'.collected-CMPID_1').exists()


def test_worker_restart_finishes_cleanup_without_recomputing(project,monkeypatch):
    args,settings,directory,data,root = project
    database.store_md_gbsa_result(args.db_path,1,1,data)
    monkeypatch.setattr(guard,'unregister_md_remote',lambda *a:None)
    monkeypatch.setattr(md_gbsa,'prepare',lambda *a:pytest.fail('recomputed committed MD'))
    md_gbsa.run(args,1)
    assert database.md_gbsa_completion_reason(args.db_path,1) is None
    assert not root.parents[1].exists()


def test_missing_shared_inputs_without_cleanup_receipt_stays_pending(project):
    import shutil
    args,settings,directory,data,root = project
    database.store_md_gbsa_result(args.db_path,1,1,data)
    shutil.rmtree(root.parents[1])
    with pytest.raises(RuntimeError,match='disappeared before verified cleanup'):
        local.cleanup_committed(args,1,settings,directory)
    assert database.pending_md_local_cleanup_ids(args.db_path,1) == {1}
    assert database.md_gbsa_completion_reason(args.db_path,1)


@pytest.mark.parametrize('has_uncollected_member',[False,True])
def test_pooled_inputs_wait_for_every_member_before_cleanup(project,has_uncollected_member):
    args,settings,directory,data,root=project
    batch=root.parents[1]/'pools'/('batch-'+'a'*32)
    members=[dict(id=1,path='CMPID_1/replica01')]
    if has_uncollected_member:
        members.append(dict(id=999,path='CMPID_999/replica01'))
    write(batch/'request.json',dict(members=members))
    write(batch/'published.json',dict(members=members))
    write(batch/'prime/prime_mmgbsa-out.maegz',b'pooled coordinates')
    database.store_md_gbsa_result(args.db_path,1,1,data)
    local.cleanup_committed(args,1,settings,directory)
    assert batch.exists()==has_uncollected_member
    assert (directory/'adam-results/CMPID_1/replica01/prime/prime_mmgbsa-out.maegz').exists()
    if not has_uncollected_member:
        assert (directory/'adam-results/pools'/batch.name/'cleanup.json').exists()


def test_registry_includes_adam_and_slurm_and_unregisters_both(tmp_path,monkeypatch):
    registry = tmp_path/'registry.json'
    monkeypatch.setattr(guard,'_md_registry',lambda:registry)
    settings = dict(ssh_host='slurm',suite='/md',root='/md/run',helper='/md/helper',
        local_compute=dict(ssh_host='adam',suite='/adam',root='/share/run',helper='/share/helper'))
    guard.register_md_remote(settings)
    assert {s['ssh_host'] for s in json.loads(registry.read_text()).values()} == {'slurm','adam'}
    guard.unregister_md_remote(settings)
    assert json.loads(registry.read_text()) == {}


@pytest.mark.parametrize('fail_commit',[False,True])
def test_worker_transfers_collects_commits_then_cleans_and_recovers_commit_failure(project,monkeypatch,fail_commit):
    args,settings,directory,data,root = project
    config = json.loads((root/'input.json').read_text())
    write(root/'prime/prime_mmgbsa-out.maegz',b'actual coordinates')
    write(root/'prime/prime.job.json',dict(job_id='adam-job'))
    write(root/'result.json',data)
    monkeypatch.setattr(md_gbsa,'prepare',lambda *a:None)
    monkeypatch.setattr(local,'prepare',lambda *a:None)
    monkeypatch.setattr(guard,'register_md_remote',lambda *a:None)
    monkeypatch.setattr(guard,'unregister_md_remote',lambda *a:None)
    monkeypatch.setattr(guard,'submission_guard',lambda *a,**kw:nullcontext())
    monkeypatch.setattr(guard,'active_jobs',lambda *a:[])
    def remote(config_,action,path,*extra):
        if action == 'md-status':
            return 'GRAFT_MD='+json.dumps(dict(status='pending', phase='frames'))
        if action=='frames':
            return 'GRAFT_MD='+json.dumps(dict(status='frames',files=config['files']))
        assert action in ('poll','verify')
        return 'GRAFT_MD='+json.dumps(data)
    monkeypatch.setattr(md_gbsa,'remote_call',remote)
    original = database.store_md_gbsa_result
    if fail_commit:
        def failed(*a):
            raise RuntimeError('commit interrupted')
        monkeypatch.setattr(database,'store_md_gbsa_result',failed)
        with pytest.raises(RuntimeError,match='commit interrupted'):
            md_gbsa.run(args,1)
        assert root.exists()
        assert database.md_gbsa_rows(args.db_path,1)[1][1] is None
        monkeypatch.setattr(database,'store_md_gbsa_result',original)
    md_gbsa.run(args,1)
    assert database.md_gbsa_completion_reason(args.db_path,1) is None
    assert not root.parents[1].exists()
    assert (directory/'adam-results/CMPID_1/replica01/prime/prime_mmgbsa-out.maegz').read_bytes() == b'actual coordinates'


def test_cross_project_fence_allows_md_frame_preparation_but_no_adam_submission(task,monkeypatch):
    root,config = task
    settings = dict(local_compute=dict(root=str(root.parents[1])), protocol=config['protocol'])
    (root/'prime/frames.maegz').unlink()
    monkeypatch.setattr(md_gbsa,'remote_call',lambda *a:'GRAFT_MD='+json.dumps(dict(status='frames')))
    assert local.poll(settings,1,0,'/md',root/'archive',allow_submit=False)['status'] == 'pending'


def test_prepare_checks_same_shared_mount_and_preserves_frozen_helpers(tmp_path,monkeypatch):
    args = SimpleNamespace(md_gbsa_local_compute=True, md_gbsa_local_host='adam',
        md_gbsa_local_work_dir=str(tmp_path), md_gbsa_local_schrodinger='/suite',md_gbsa_local_cpus=16)
    settings = local.add_settings(args,dict(root='/md/run',protocol=dict(seed=1)))
    monkeypatch.setattr(md_gbsa,'remote_call',lambda *a:'GRAFT_MD='+json.dumps(dict(owner={'foreign':True})))
    with pytest.raises(RuntimeError,match='does not see'):
        local.prepare(settings)
    monkeypatch.setattr(md_gbsa,'remote_call',lambda *a:'GRAFT_MD='+json.dumps(dict(owner=local.owner(settings))))
    local.prepare(settings)
    helper = Path(settings['local_compute']['helper'])
    helper.write_text('modified')
    with pytest.raises(RuntimeError,match='helper changed'):
        local.prepare(settings)


@pytest.mark.parametrize('slots', [1, 16, 180, 192])
def test_local_cpu_budget_reaches_native_command(task, monkeypatch, slots):
    root, config = task
    config['slots'] = slots
    write(root/'input.json', config)
    assert md_gbsa_settings({'md-gbsa-local-cpus': slots})['md_gbsa_local_cpus'] == slots
    commands = []
    monkeypatch.setattr(native, 'active_jobs', lambda *a: [])
    monkeypatch.setattr(native, 'poll_job', lambda folder, phase, cmd, suite:
                        commands.append(cmd) or dict(status='running'))
    calculator.poll(root, Path('/suite'))
    assert commands[0][commands[0].index('-HOST')+1] == f'localhost:{slots}'


def test_actual_frame_count_mismatch_blocks_submission(task, monkeypatch):
    root, config = task
    monkeypatch.setattr(calculator, 'frame_count', lambda path: 7)
    monkeypatch.setattr(native, 'poll_job', lambda *a: pytest.fail('mismatched frames submitted'))
    with pytest.raises(RuntimeError, match='MAEGZ frame count'):
        calculator.poll(root, Path('/suite'))


@pytest.mark.parametrize('slots', [0, 193, True, 1.5])
def test_remote_cpu_validation_rejects_invalid_budget(task, slots):
    root, config = task
    config['slots'] = slots
    write(root/'input.json', config)
    with pytest.raises(RuntimeError, match='Invalid Prime request'):
        calculator.validate_input(root)


@pytest.mark.parametrize('count', [1, 7, 20, 33])
def test_frame_count_reads_actual_maegz_entries(tmp_path, monkeypatch, count):
    import sys
    seen = []
    def reader(path):
        seen.append(path)
        return iter(range(count))
    monkeypatch.setitem(sys.modules, 'schrodinger', SimpleNamespace(
        structure=SimpleNamespace(StructureReader=reader)))
    path = tmp_path/'frames.maegz'
    assert calculator.frame_count(path) == count
    assert seen == [str(path)]


def test_empty_frame_maegz_is_rejected(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, 'schrodinger', SimpleNamespace(
        structure=SimpleNamespace(StructureReader=lambda path: iter(()))))
    with pytest.raises(RuntimeError, match='Empty Prime snapshot MAEGZ'):
        calculator.frame_count(tmp_path/'frames.maegz')


def test_single_molecule_recovery_keeps_saved_command(task, monkeypatch):
    root, config = task
    command = ['/suite/prime_mmgbsa', 'frames.maegz', '-HOST', 'localhost:16', '-NJOBS', '1']
    write(root/'prime/prime.job.json', dict(command=command, job_id='saved'))
    monkeypatch.setattr(calculator, 'frame_count', lambda *a: pytest.fail('recounted submitted input'))
    commands = []
    monkeypatch.setattr(native, 'poll_job', lambda folder, phase, cmd, suite:
                        commands.append(cmd) or dict(status='running'))
    calculator.poll(root, Path('/new-suite'))
    assert commands == [command]
