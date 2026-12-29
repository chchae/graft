"""Independent MD ensemble worker: durable SQLite ownership and remote journals."""
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import shlex
import statistics
import subprocess
import threading
import uuid

from graft import database
from graft.paths import stage_directory
from graft.states import CompoundState as State
from graft.stages._logging import progress as log_progress

_dispatch_uploaded = set()
_dispatch_upload_lock = threading.Lock()
_MD_ADMISSION_INTERVAL = 5.0


def report_pending(reason):
    """Ordinary compound polling is verbose; operational blockers stay visible."""
    (log_progress if reason.startswith('MD-GBSA still pending for compound ') else print)(reason)


def ssh(host, command, *, input=None, timeout=240):
    from graft.config import schrodinger_license_servers
    # Export in this SSH session only, including descendants of frozen helpers.
    servers = schrodinger_license_servers()
    if servers is not None:
        command = 'export SCHRODINGER_LICENSE_SERVERS='+shlex.quote(servers)+'; '+command
    result = subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=15',host,command],
                            input=input,capture_output=True,text=True,timeout=timeout)
    if result.returncode:
        raise RuntimeError(f'MD remote operation failed: {result.stderr[-3000:]} {result.stdout[-1000:]}')
    return result.stdout


def upload(host, source, destination):
    # Send bytes over SSH rather than interpolating remote scp paths.
    with open(source,'rb') as stream:
        result = subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=15',host,
                                 'cat > '+shlex.quote(str(destination))+'.upload && mv '+
                                 shlex.quote(str(destination))+'.upload '+shlex.quote(str(destination))],
                                 stdin=stream,capture_output=True,timeout=180)
    if result.returncode:
        raise RuntimeError('MD input transfer failed: '+result.stderr.decode()[-1000:])


def response(text):
    lines=[line[len('GRAFT_MD='):] for line in text.splitlines() if line.startswith('GRAFT_MD=')]
    if len(lines)!=1:
        raise RuntimeError('Missing or ambiguous MD native response')
    return json.loads(lines[0])


def remote_jobs_batch(settings):
    """Group read-only registered-root queries without replacing frozen helpers."""
    if len({item['ssh_host'] for item in settings}) != 1:
        raise ValueError('Remote query batch must use one submission host')
    source = Path(__file__).with_name('schrodinger_queries.py').read_text()
    script = source+'\nprint("GRAFT_MD="+json.dumps(query('+repr(settings)+')))\n'
    result = response(ssh(settings[0]['ssh_host'],
        shlex.join([settings[0]['suite']+'/run', 'python3', '-']), input=script))
    if (not isinstance(result, list) or len(result) != len(settings)
            or not all(isinstance(rows, list) and all(isinstance(row, dict) and
                       row.get('jobId') and row.get('status') for row in rows) for rows in result)):
        raise RuntimeError('Invalid grouped native query; submissions withheld')
    return result


def remote_call(settings, action, root, *extra):
    helper = settings['helper']
    if action == 'jobs' and Path(helper).name in ('prime_gbsa_local_native.py', 'md_gbsa_local_native.py'):
        # Single registrations need the same independent read-only query as
        # grouped registrations. A retired run may no longer contain its
        # frozen helper; keep inspecting native jobs and surviving journals.
        rows = remote_jobs_batch([dict(settings, root=str(root))])[0]
        return 'GRAFT_MD='+json.dumps(rows)
    if action == 'jobs' and Path(helper).name == 'native.py':
        # Queue inspection must survive removal of an old run directory.
        # Stream only the read-only jobs action through the registered suite;
        # retain its global native queries and any surviving uncertain journals.
        # Scientific actions still use the exact frozen helper on disk.
        source = Path(__file__).with_name('md_gbsa_native.py')
        return ssh(settings['ssh_host'], shlex.join([
            settings['suite']+'/run', 'python3', '-', 'jobs', root, *extra]),
            input=source.read_text())
    if action in ('md-status', 'md-start'):
        source = Path(__file__).with_name('md_gbsa_dispatch.py')
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        helper = settings['root']+'/control/md-dispatch-'+digest+'.py'
        key = (settings['ssh_host'], helper)
        with _dispatch_upload_lock:
            if key not in _dispatch_uploaded:
                ssh(settings['ssh_host'], 'mkdir -p '+shlex.quote(settings['root']+'/control'))
                upload(settings['ssh_host'], source, helper)
                _dispatch_uploaded.add(key)
    elif Path(helper).name == 'md_gbsa_local_native.py':
        from graft.md_gbsa_local import control_helper, shared_root
        helper = str(Path(settings['root']) / control_helper(settings).relative_to(shared_root(settings)))
    output = ssh(settings['ssh_host'],shlex.join([settings['suite']+'/run',helper,action,root,*extra]))
    # Native adapters announce launches separately from the machine response.
    # Polling saved jobs emits no command and cannot look like a new submission.
    from graft.stages._logging import command_display
    for line in output.splitlines():
        if line.startswith('GRAFT_COMMAND='):
            print('$', command_display(json.loads(line[len('GRAFT_COMMAND='):])), flush=True)
    return output


def _progress_snapshot(progress, lock=None):
    with lock if lock is not None else nullcontext():
        return dict(progress)


def _record_progress(progress, key, result, status_file, lock=None):
    from graft.md_gbsa_native import save
    with lock if lock is not None else nullcontext():
        progress[key] = result
        save(status_file, progress)


@contextmanager
def _continuous_md_admission(settings, tasks, progress, status_file):
    """Keep GPU admission independent of slow CPU extraction/Prime operations.

    Only the main thread accesses SQLite or CPU postprocessing. The monitor owns
    MD-phase updates; both writers serialize the complete progress checkpoint.
    On any admission error stop submitting, retain reservations and propagate the
    error after the in-flight CPU operation. Never leave a monitor behind.
    """
    stop = threading.Event()
    lock = threading.Lock()
    errors = []
    tasks = tuple(tasks)

    def monitor():
        try:
            while not stop.wait(_MD_ADMISSION_INTERVAL):
                admit_md(settings, tasks, progress, status_file, lock=lock,
                         reconcile_unstarted=False, stop=stop)
        except BaseException as exc:
            errors.append(exc)
            stop.set()

    thread = threading.Thread(target=monitor, name='graft-md-admission')
    thread.start()
    failed = False
    try:
        yield lock, errors
    except BaseException:
        failed = True
        raise
    finally:
        stop.set()
        thread.join()
        if errors and not failed:
            raise errors[0]


def admit_md(settings, tasks, progress, status_file, *, lock=None, reconcile_unstarted=True, stop=None):
    """Recover ownership, then refill each verified vacancy as status replies arrive."""
    tasks = tuple(tasks)

    def stopping():
        return stop is not None and stop.is_set()

    def poll(action, root):
        result = response(remote_call(settings, action, root))
        valid = (result.get('phase') == 'frames' and result.get('status') == 'pending' or
                 result.get('phase') == 'md' and result.get('status') in
                 (('running', 'pending', 'failed', 'unstarted') if action == 'md-status'
                  else ('running', 'pending', 'failed')))
        if not valid:
            raise RuntimeError('Invalid MD admission response; GPU ownership retained')
        return result

    def statuses(selected):
        if not selected or stopping():
            return
        # Only read-only native queries run concurrently. The admission owner
        # alone records replies and submits jobs; slow peers cannot hold up a
        # verified completion. Bound JobServer/SSH load independently of GPUs.
        with ThreadPoolExecutor(max_workers=min(4, settings['gpus']),
                                thread_name_prefix='graft-md-status') as pool:
            futures = {pool.submit(poll, 'md-status', task[2]): task for task in selected}
            try:
                for future in as_completed(futures):
                    if stopping():
                        return
                    yield futures[future], future.result()
            finally:
                for future in futures:
                    future.cancel()

    def record(task, result):
        cid, replica, root = task
        key = str((cid, replica))
        _record_progress(progress, key, result, status_file, lock)
        # Unknown launch intents retain capacity. Reconcile their own native
        # journal without authorizing a second task to use that reservation.
        if result.get('phase') == 'md' and result.get('status') == 'pending' and not stopping():
            _record_progress(progress, key, poll('md-start', root), status_file, lock)

    def refill():
        snapshot = _progress_snapshot(progress, lock)
        active = sum(snapshot[str((cid, replica))].get('phase') == 'md' and
                     snapshot[str((cid, replica))].get('status') in ('running', 'pending')
                     for cid, replica, root in tasks)
        for cid, replica, root in tasks:
            if stopping() or active >= settings['gpus']:
                return
            key = str((cid, replica))
            if snapshot[key].get('status') != 'unstarted':
                continue
            # Persist intent before SSH. A lost reply retains this slot and
            # stops admission; native journals recover it on the next pass.
            _record_progress(progress, key,
                             dict(phase='md', status='pending', reason='MD admission in progress'),
                             status_file, lock)
            result = poll('md-start', root)
            _record_progress(progress, key, result, status_file, lock)
            if result.get('phase') == 'md' and result.get('status') in ('running', 'pending'):
                active += 1
            (print if result['status']=='failed' else log_progress)(
                f"CMPID_{cid} replica {replica+1}: {result.get('phase','md')} {result['status']}")

    snapshot = _progress_snapshot(progress, lock)
    recovery, owners = [], []
    for task in tasks:
        prior = snapshot.get(str(task[:2]), {})
        if not prior or (reconcile_unstarted and prior.get('status') == 'unstarted'):
            recovery.append(task)
        elif prior.get('phase') == 'md' and prior.get('status') in ('running', 'pending'):
            owners.append(task)
    # Missing/stale queued records may hide native jobs. Establish their
    # reservations before any fresh launch, including recovery after lost progress.
    for task, result in statuses(recovery):
        record(task, result)
    if stopping():
        return
    refill()
    for task, result in statuses(owners):
        record(task, result)
        refill()


def pose_source(args, iteration, ranking, run):
    """Pair original Glide/reference poses with a receptor, without Prime scoring."""
    from graft import _core
    folder = stage_directory(args.output, iteration, 'md_gbsa')/'inputs'/run
    folder.mkdir(parents=True, exist_ok=True)
    poses = (args.reference_poses if iteration == 0 else
             stage_directory(args.output, iteration, 'glide')/'best_poses.maegz')
    if not poses.is_file():
        raise FileNotFoundError(f'Missing MD source poses: {poses}')
    receptor = getattr(args, 'prime_gbsa_receptor', None) or getattr(args, 'amber_receptor', None)
    default = stage_directory(args.output, 0, 'prime_gbsa')/'receptor.maegz'
    if receptor is None or (receptor == default and not receptor.is_file()):
        receptor = folder/'receptor.maegz'
        extractor = _core.create_grid_receptor_extractor(folder)
        _core.run_command([args.schrodinger/'run', extractor, args.grid, receptor], cwd=folder)
    if not receptor.is_file():
        raise FileNotFoundError(f'Missing MD receptor: {receptor}')
    ids_file = folder/'ids.txt'
    ids_file.write_text(''.join(f'{cid}\n' for cid in ranking['ids']))
    source = folder/'md_input.maegz'
    builder = _core.create_prime_gbsa_pv_builder(folder)
    command = [args.schrodinger/'run', builder, receptor, poses, ids_file, source]
    if iteration == 0:
        reference_map = folder/'reference_ids.json'
        reference_map.write_text(json.dumps(ranking['reference_ids']))
        command.append(reference_map)
    _core.run_command(command, cwd=folder)
    if not source.is_file():
        raise RuntimeError(f'MD input builder did not publish a pose file: {source}')
    # Validate every CMPID and receptor/ligand pair before remote work or claims.
    # Reuse the exact native exporter without changing frozen scientific helpers.
    validated = folder/'validated'
    validated.mkdir()
    _core.run_command([args.schrodinger/'run', Path(__file__).with_name('md_gbsa_native.py'),
                       'export', validated, '--source', source, '--ids', json.dumps(ranking['ids'])], cwd=folder)
    return source


def settings_for(args, iteration, ranking=None):
    run=uuid.uuid4().hex
    source=stage_directory(args.output,iteration,'prime_gbsa')/'prime_gbsa_final.maegz'
    if ranking is not None and ranking['ranking_source'] != 'prime_gbsa':
        source = pose_source(args, iteration, ranking, run)
    elif not source.is_file():
        raise RuntimeError(f'Missing final optimized Prime complex file: {source}')
    helper=Path(__file__).with_name('md_gbsa_native.py')
    root=args.md_gbsa_remote_work_dir.rstrip('/')+'/'+run
    settings = dict(ssh_host=args.md_gbsa_ssh_host,suite=args.md_gbsa_schrodinger,
                gpu_host=args.md_gbsa_gpu_host,cpu_host=args.md_gbsa_cpu_host,
                gpus=args.md_gbsa_gpus,prime_slots=min(7,args.md_gbsa_cpus),
                root=root,helper=root+'/native.py',source=str(source),
                source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                helper_sha256=hashlib.sha256(helper.read_bytes()).hexdigest(),
                replicates=args.md_gbsa_replicates,
                protocol={key:getattr(args,'md_gbsa_'+key) for key in
                          ('production_ns','equilibration_ns','snapshots','analysis_start_fraction','seed')})
    if ranking is not None:
        settings.update(ranking_source=ranking['ranking_source'], ranking_ids=ranking['ids'])
    from graft.md_gbsa_local import add_settings
    return add_settings(args, settings)


def prepare(settings, ids):
    """Immutable remote inputs; ready marker appears only after every file exists."""
    root=settings['root']; host=settings['ssh_host']
    ready=ssh(host,'test -f '+shlex.quote(root+'/ready.json')+' && cat '+shlex.quote(root+'/ready.json')+' || true')
    if ready:
        if json.loads(ready)!=dict(settings=settings,ids=ids):
            raise RuntimeError('Remote frozen MD inputs differ from SQLite selection')
        return
    # Never overwrite a run that might already have launched.
    uncertain=ssh(host,'find '+shlex.quote(root)+" -name '*.job.json' -print 2>/dev/null || true")
    if uncertain.strip():
        raise RuntimeError('Remote native journal exists without preparation marker; reconcile manually')
    source=Path(settings['source']); helper=Path(__file__).with_name('md_gbsa_native.py')
    for path,expected in ((source,settings['source_sha256']),(helper,settings['helper_sha256'])):
        if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
            raise RuntimeError(f'Frozen MD input changed: {path}')
    ssh(host,'mkdir -p '+shlex.quote(root))
    upload(host,helper,settings['helper']); upload(host,source,root+'/prime_final.maegz')
    remote_call(settings,'export',root,'--source',root+'/prime_final.maegz','--ids',json.dumps(ids))
    for cid in ids:
        base=root+f'/CMPID_{cid}'
        for replica in range(settings['replicates']):
            folder=base+f'/replica{replica+1:02d}'
            ssh(host,'mkdir -p '+shlex.quote(folder)+' && cp '+shlex.join([base+'/complex.maegz',base+'/identity.json',folder+'/']))
            protocol=dict(settings['protocol'],seed=1+(settings['protocol']['seed']+replica-1)%2147483647)
            data=dict(protocol=protocol,gpu_host=settings['gpu_host'],cpu_host=settings['cpu_host'],prime_slots=settings['prime_slots'])
            ssh(host,'cat > '+shlex.quote(folder+'/input.json'),input=json.dumps(data))
    ssh(host,'cat > '+shlex.quote(root+'/ready.json.upload')+' && mv '+shlex.join([root+'/ready.json.upload',root+'/ready.json']),
        input=json.dumps(dict(settings=settings,ids=ids)))


def persist_ready_compound(args, iteration, cid, settings, progress, directory):
    """Commit a complete molecule ensemble before inspecting unrelated peers."""
    from graft.md_gbsa_native import save
    results=[progress.get(str((cid,r))) for r in range(settings['replicates'])]
    if all(v and v['status']=='done' for v in results):
        for replica, result in enumerate(results):
            expected = dict(settings['protocol'], seed=1+(settings['protocol']['seed']+replica-1)%2147483647)
            if result.get('id') != cid or result.get('protocol') != expected:
                raise RuntimeError('Remote MD ensemble identity/protocol does not match the frozen task')
        frames=[dict(frame,replica=r+1) for r,v in enumerate(results) for frame in v['snapshots']]
        values=[f['score'] for f in frames]
        merged=dict(id=cid,mean=statistics.mean(values),std=statistics.stdev(values) if len(values)>1 else 0.0,snapshots=frames,
                    protocol=settings['protocol'],replicate_means=[v['mean'] for v in results],
                    qc=dict(ligand_rmsd_mean=statistics.mean(f['ligand_rmsd'] for f in frames),
                            ligand_rmsd_max=max(f['ligand_rmsd'] for f in frames)),
                    remote_root=settings['root'],suite=settings['suite'],
                    native=[v.get('native',{}) for v in results])
        if settings.get('local_compute'):
            from graft.md_gbsa_local import backend_for
            merged['local_compute'] = backend_for(settings, cid)
        save(directory/f'CMPID_{cid}.json',merged)
        database.store_md_gbsa_result(args.db_path,iteration,cid,merged)
        print(f'MD-GBSA CMPID_{cid}: DB committed; snapshots={len(frames)}.', flush=True)
        return True
    elif all(v and v['status'] in ('done','failed') for v in results) and any(v['status']=='failed' for v in results):
        from graft import _core
        _core.set_compound_state([cid],State.FAILED,failed_stage='md_gbsa',
                                 failure_message='; '.join(v.get('error','Native calculation failed') for v in results if v['status']=='failed')[:4000],db_path=args.db_path)
        return True
    return False


def _md_upstream_ready(args, iteration: int) -> bool:
    """Keep new MD selections behind saved native work and upstream workers."""
    # Retire native upstream work before freezing any final score ranking.
    from graft.prime_gbsa_async import load_job
    from graft.completion import external_completion_reason
    if load_job(stage_directory(args.output,iteration,'prime_gbsa')) is not None:
        print('MD-GBSA waiting for Prime submission recovery.'); return False
    for stage in ('ligprep', 'glide', 'amber-gbsa', 'prime_gbsa'):
        reason=external_completion_reason(args,iteration,stage)
        if reason:
            print('MD-GBSA waiting: '+reason); return False
    for worker in ('generate', 'druglike', 'synthetic_feasibility', 'ligprep', 'glide', 'amber_gbsa', 'prime_gbsa', 'fep'):
        if database.stage_is_running(args.db_path, worker):
            print(f'MD-GBSA waiting: {worker} worker is still running'); return False
    return True


def _freeze_new_md_selection(args, iteration: int, prime_enabled: bool):
    """Prepare/check new native inputs before the existing atomic selection claim."""
    from graft.attraction_point import prepare as prepare_priority
    prepare_priority(args, iteration, 'md_gbsa')
    ranking = database.md_gbsa_candidates(args.db_path, iteration,
                count=getattr(args, 'md_gbsa_input_count', None),
                ratio=getattr(args, 'md_gbsa_input_ratio', .5), prime_enabled=prime_enabled)
    proposed=settings_for(args,iteration,ranking)
    # Read-only compatibility check precedes SQLite claims and job launch.
    ssh(proposed['ssh_host'],'mkdir -p '+shlex.quote(proposed['root']))
    upload(proposed['ssh_host'],Path(__file__).with_name('md_gbsa_native.py'),proposed['helper'])
    response(remote_call(proposed,'check',proposed['root'],'--ids',json.dumps(proposed)))
    if proposed.get('local_compute'):
        from graft import md_gbsa_local
        md_gbsa_local.prepare(proposed)
    return database.freeze_md_gbsa_selection(args.db_path,iteration,proposed,
                count=args.md_gbsa_input_count,ratio=args.md_gbsa_input_ratio,
                target_count=args.target_count,prime_count=args.prime_gbsa_input_count,
                amber_keep_count=database.amber_keep_count(args), prime_enabled=prime_enabled)


def run(args, iteration):
    saved=database.md_gbsa_selection(args.db_path,iteration)
    if saved is not None and saved['settings'].get('reference_score_cache'):
        reason = database.md_gbsa_completion_reason(args.db_path, iteration)
        if reason:
            raise RuntimeError('Imported reference MD cache is incomplete: '+reason)
        print(f'MD-GBSA reference cache reused: {len(saved["ids"])} compounds; no native jobs required.')
        return
    if saved is None and not getattr(args,'md_gbsa_enabled',False):
        print('MD-GBSA disabled; no saved work to recover.')
        return
    if saved is None:
        if not _md_upstream_ready(args, iteration):
            return
        prime_enabled = getattr(args, 'prime_gbsa_enabled', True)
        reason=database.md_gbsa_readiness_reason(args.db_path,iteration,
                    target_count=args.target_count,prime_count=args.prime_gbsa_input_count,
                    amber_keep_count=database.amber_keep_count(args), prime_enabled=prime_enabled)
        if reason:
            print(reason); return
        saved = _freeze_new_md_selection(args, iteration, prime_enabled)
    settings=saved['settings']
    directory=stage_directory(args.output,iteration,'md_gbsa')
    if settings.get('local_compute'):
        from graft import md_gbsa_local
        md_gbsa_local.cleanup_committed(args, iteration, settings, directory)
    from graft import remote_cleanup
    remote_cleanup.md(args, iteration, settings, directory)
    remote_cleanup.md_run(args, iteration, settings, directory)
    database.enable_md_cycle_retries(args.db_path,iteration)
    from graft.score_recovery import recover_md
    recover_md(args,iteration,saved)
    if database.md_gbsa_completion_reason(args.db_path,iteration) is None:
        from graft import schrodinger_guard as guard
        guard.unregister_md_remote(settings)
        if settings.get('local_compute'):
            md_gbsa_local.finish_cleanup(settings,saved['ids'])
        scored=len(set(saved['ids']) & database.completed_md_ids(args.db_path,iteration))
        print(f'MD-GBSA already resolved: selected={len(saved["ids"])}, scored={scored}, '
              f'final_failed={len(saved["ids"])-scored}; no further automatic retries.')
        return
    directory=stage_directory(args.output,iteration,'md_gbsa')
    directory.mkdir(parents=True,exist_ok=True)
    from graft.md_gbsa_native import save
    save(directory/'selection.json',saved)
    prepare(settings,saved['ids'])
    if settings.get('local_compute'):
        if 'ids' in settings['local_compute']:
            md_gbsa_local.prepare(settings, recover=True)
        else:
            md_gbsa_local.prepare(settings)
    from graft import schrodinger_guard as guard
    guard.register_md_remote(settings)
    rows=database.md_gbsa_rows(args.db_path,iteration)
    # Poll existing runs first; uncertain responses remain owned, never relaunched.
    status_file=directory/'progress.json'
    progress=json.loads(status_file.read_text()) if status_file.exists() else {}
    tasks=[(cid,r,settings['root']+f'/CMPID_{cid}/replica{r+1:02d}')
           for cid in saved['ids'] for r in range(settings['replicates'])
           if rows[cid][1] is None and rows[cid][2:]!=(State.FAILED,'md_gbsa')]
    tasks.sort(key=lambda t: str((t[0],t[1])) not in progress)
    admit_md(settings, tasks, progress, status_file)
    resolved = {cid for cid, row in rows.items()
                if row[1] is not None or row[2:] == (State.FAILED, 'md_gbsa')}
    terminal_replicas = set()
    # Revalidate cached completed ensembles/collected coordinates first. A saved
    # progress snapshot alone must never bypass native/transport verification.
    tasks.sort(key=lambda t: progress.get(str((t[0],t[1])),{}).get('status') != 'done')
    # Local Prime overlaps bounded frame preparation and result collection with
    # full native CPU waves. The remote-only backend retains its existing poll.
    remaining = list(tasks)
    with _continuous_md_admission(settings, tasks, progress, status_file) as (progress_lock, admission_errors):
        if settings.get('local_compute'):
            from graft.stages import md_gbsa_pipeline
            md_gbsa_pipeline.run(args, iteration, settings, tasks, progress, status_file,
                                 directory, resolved, progress_lock, admission_errors)
            remaining.clear()
        while remaining:
            if admission_errors:
                raise admission_errors[0]
            snapshot = _progress_snapshot(progress, progress_lock)
            ready = next((task for task in remaining
                          if snapshot[str((task[0], task[1]))].get('phase') != 'md'
                          or snapshot[str((task[0], task[1]))].get('status') == 'failed'), None)
            if ready is None:
                break  # Driver polling handles an entirely GPU-bound pass.
            remaining.remove(ready)
            cid, replica, root = ready
            if cid in resolved:
                continue
            key=str((cid,replica)); prior=progress.get(key)
            # Running/uncertain MDs were already polled in the admission pass.
            # Unstarted tasks stay queued; only terminal MD work enters GBSA.
            if prior.get('phase') == 'md':
                if prior.get('status') == 'failed':
                    terminal_replicas.add((cid,replica))
                    if all((cid,r) in terminal_replicas for r in range(settings['replicates'])):
                        if persist_ready_compound(args, iteration, cid, settings, _progress_snapshot(progress, progress_lock), directory):
                            resolved.add(cid)
                continue
            # Local cross-project lock and registry bridge local/remote JobServers.
            # Native Prime parents are serialized (legacy: 7 slots; local: up to 192).
            try:
                with guard.submission_guard(args.schrodinger,'prime_gbsa',md_controller=True):
                    local=guard.active_jobs(args.schrodinger)
                    if any(guard.job_kind(j)=='prime_gbsa' and (not j.get('graft_md_remote') or
                           ((j.get('graft_md_local_compute') or j.get('graft_prime_local_compute'))
                            and not settings.get('local_compute'))) for j in local):
                        print('MD-GBSA waiting for other Prime work.'); return
                    if settings.get('local_compute'):
                        result=md_gbsa_local.poll(settings,cid,replica,root,directory/'adam-results',
                            allow_submit=not any(guard.job_kind(j)=='prime_gbsa' and
                                not j.get('graft_md_local_compute') for j in local))
                    else:
                        result=response(remote_call(settings,'poll',root))
                    expected_protocol=dict(settings['protocol'],seed=1+(settings['protocol']['seed']+replica-1)%2147483647)
                    if result.get('status')=='done' and (result.get('id')!=cid or result.get('protocol')!=expected_protocol):
                        raise RuntimeError('Remote MD ensemble identity/protocol does not match the frozen task')
            except guard.SubmissionBlocked as exc:
                print(str(exc)); return
            _record_progress(progress, key, result, status_file, progress_lock)
            if result['status'] in ('done','failed'):
                terminal_replicas.add((cid,replica))
            if all((cid,r) in terminal_replicas for r in range(settings['replicates'])):
                if persist_ready_compound(args, iteration, cid, settings, _progress_snapshot(progress, progress_lock), directory):
                    resolved.add(cid)
            (print if result['status']=='failed' else log_progress)(
                f"CMPID_{cid} replica {replica+1}: {result.get('phase','ensemble')} {result['status']}")
            if result['status']=='failed':
                # Keep the selected compound owned until every submitted replica retires.
                continue
    database.request_md_cycle_retries(args.db_path,iteration)
    if settings.get('local_compute'):
        md_gbsa_local.cleanup_committed(args, iteration, settings, directory)
    remote_cleanup.md(args, iteration, settings, directory)
    remote_cleanup.md_run(args, iteration, settings, directory)
    reason=database.md_gbsa_completion_reason(args.db_path,iteration)
    if reason is None:
        guard.unregister_md_remote(settings)
        if settings.get('local_compute'):
            md_gbsa_local.finish_cleanup(settings,saved['ids'])
    if reason:
        report_pending(reason)
    else:
        scored=len(set(saved['ids']) & database.completed_md_ids(args.db_path,iteration))
        print(f'MD-GBSA resolved: selected={len(saved["ids"])}, scored={scored}, '
              f'final_failed={len(saved["ids"])-scored}; no further automatic retries.')
