"""Worker-owned shared-frame transport, Prime submission and committed cleanup."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

from graft import database, md_gbsa
from graft.md_gbsa_native import save
from graft.second_server import remote_path, weighted_shards


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def prime_protocol(args):
    if not getattr(args, 'md_gbsa_local_compute', False):
        return {}
    if getattr(args, 'md_gbsa_snapshot_minimize', True):
        return dict(prime_job_type='REAL_MIN', prime_flexdist=6.0, prime_flexgroup='residue')
    return dict(prime_job_type='ENERGY')


def add_settings(args, settings):
    if not getattr(args, 'md_gbsa_local_compute', False):
        return settings
    servers = getattr(args, 'md_gbsa_second_servers', ())
    ids = settings.get('ranking_ids')
    if servers and ids == []:
        return settings
    if servers:
        if ids is None:
            parts = [(servers[0], None)]
        else:
            # Spread early GPU completions over the CPU pools in their assigned proportions.
            shards = list(weighted_shards(ids, servers))
            positions = sorted(((i+.5)/len(shard), index)
                               for index, (_, shard) in enumerate(shards) for i in range(len(shard)))
            parts = [(server, []) for server, _ in shards]
            for cid, (_, index) in zip(ids, positions, strict=True):
                parts[index][1].append(cid)
    else:
        parts = [(dict(host=args.md_gbsa_local_host, directory=args.md_gbsa_local_work_dir,
                       cpus=args.md_gbsa_local_cpus), None)]
    files = {name: digest(Path(__file__).with_name(name)) for name in
             ('md_gbsa_native.py', 'md_gbsa_local_native.py')}
    routes = []
    for index, (server, part_ids) in enumerate(parts, 1):
        name = 'graft-'+Path(settings['root']).name
        if servers:
            name += f'-md-prime-{index}'
        shared = Path(server['directory'])/name
        root = str(remote_path(shared) if servers else shared)
        route = dict(mode='adam_prime_v1', ssh_host=server['host'],
                     suite=args.md_gbsa_local_schrodinger, root=root,
                     helper=root+'/md_gbsa_local_native.py', slots=server['cpus'], files=files)
        if str(shared) != root:
            route['shared_root'] = str(shared)
        if part_ids is not None:
            route['ids'] = part_ids
        routes.append(route)
    settings['local_compute'] = routes[0]
    if len(routes) > 1:
        settings['local_compute_peers'] = routes[1:]
    settings['protocol'].update(prime_protocol(args))
    return settings


def backends(settings):
    first = settings.get('local_compute')
    return (first, *settings.get('local_compute_peers', ())) if first else ()


def backend_for(settings, cid):
    for backend in backends(settings):
        if 'ids' not in backend or cid in backend['ids']:
            return backend
    raise RuntimeError(f'CMPID_{cid}: no saved MD snapshot Prime endpoint')


def shared_root(backend):
    return Path(backend.get('shared_root', backend['root']))


def call(backend, action, path, *extra):
    remote = Path(backend['root']) / Path(path).relative_to(shared_root(backend))
    return md_gbsa.response(md_gbsa.remote_call(backend, action, str(remote), *extra))


def owner(settings, backend=None):
    return dict(mode='adam_prime_v1', source_root=settings['root'],
                local=settings['local_compute'] if backend is None else backend)


def control_helper(settings):
    """Versioned operational adapter; frozen scientific helpers stay untouched."""
    root = shared_root(settings)
    marker = json.loads((root/'owner.json').read_text())
    local = marker.get('local', {})
    if any(local.get(key) != settings.get(key) for key in ('root','helper','suite','ssh_host')):
        raise RuntimeError('Prime control adapter ownership mismatch')
    source = Path(__file__).with_name('md_gbsa_jobcontrol.py')
    expected = digest(source)
    target = root/'control'/('jobcontrol-'+expected+'.py')
    if not target.exists():
        atomic_copy(source, target)
    if digest(target) != expected:
        raise RuntimeError('Prime operational adapter checksum differs')
    return target


def prepare(settings, *, recover=False):
    for backend in backends(settings):
        if recover and 'ids' in backend and not (shared_root(backend)/'owner.json').is_file():
            raise RuntimeError('Saved MD snapshot Prime directory is missing; launch reconciliation required')
        prepare_backend(settings, backend)


def prepare_backend(settings, local):
    root = shared_root(local)
    # A random, frozen child of the configured share is the only writable tree.
    root.mkdir(parents=True, exist_ok=True)
    marker = root/'owner.json'
    if marker.exists():
        if json.loads(marker.read_text()) != owner(settings, local):
            raise RuntimeError('Shared Prime directory belongs to another request')
    else:
        if any(root.iterdir()):
            raise RuntimeError('Unowned shared Prime directory; retained')
        save(marker, owner(settings, local))
    for name, expected in local['files'].items():
        target = root/name
        if target.exists():
            if digest(target) != expected:
                raise RuntimeError('Frozen Prime helper changed')
        else:
            source = Path(__file__).with_name(name)
            if digest(source) != expected:
                raise RuntimeError('Cannot recover missing frozen Prime helper with changed source')
            atomic_copy(source, target)
    result = call(local, 'check', root)
    if result.get('owner') != owner(settings, local):
        raise RuntimeError('Prime does not see the configured shared directory')


def atomic_copy(source, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=target.name+'.')
    try:
        with os.fdopen(fd, 'wb') as output, open(source, 'rb') as stream:
            shutil.copyfileobj(stream, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def download(host, source, target, expected):
    target = Path(target)
    if target.exists():
        if digest(target) != expected:
            raise RuntimeError('Frozen shared frame/input differs: '+str(target))
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=target.name+'.')
    try:
        with os.fdopen(fd, 'wb') as output:
            result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                host, 'cat -- '+shlex.quote(source)], stdout=output, stderr=subprocess.PIPE, timeout=240)
            output.flush()
            os.fsync(output.fileno())
        if result.returncode or digest(temporary) != expected:
            raise RuntimeError('MD frame transfer failed or checksum differs; no Prime submission')
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def task_root(settings, cid, replica):
    return shared_root(backend_for(settings, cid))/f'CMPID_{cid}'/f'replica{replica+1:02d}'


def prepare_frames(settings, cid, replica, remote_root):
    """Verify native MD completion and publish a checksummed Prime input marker."""
    # Reverify upstream native completion on its own JobServer before using frames.
    result = md_gbsa.response(md_gbsa.remote_call(settings, 'frames', remote_root))
    if result['status'] != 'frames':
        return result
    local = backend_for(settings, cid)
    root = task_root(settings, cid, replica)
    protocol = dict(settings['protocol'], seed=1+(settings['protocol']['seed']+replica-1)%2147483647)
    config = dict(mode='adam_prime_v1', id=cid, slots=local['slots'], protocol=protocol,
                  files=result['files'], source_root=remote_root)
    marker = root/'input.json'
    if marker.exists() and json.loads(marker.read_text()) != config:
        raise RuntimeError('Frozen Prime request differs; no resubmission')
    required = {'prime/frames.maegz', 'frames.json', 'identity.json', 'md/md.job.json'}
    if set(config['files']) != required:
        raise RuntimeError('Unexpected MD snapshot transfer manifest')
    for name, expected in config['files'].items():
        download(settings['ssh_host'], remote_root+'/'+name, root/name, expected)
    if not marker.exists():
        save(marker, config)  # Publish only once every checksummed input exists.
    return dict(status='pending', phase='prime', frames_prepared=True,
                reason='Frames prepared for pooled Prime batch')


def collect_result(settings, cid, replica, archive, result=None):
    """Reverify native Prime completion before collecting one complete ensemble."""
    root = task_root(settings, cid, replica)
    if result is None:
        result = call(backend_for(settings, cid), 'verify', root)
    if result['status'] == 'done':
        protocol = dict(settings['protocol'], seed=1+(settings['protocol']['seed']+replica-1)%2147483647)
        if result['id'] != cid or result['protocol'] != protocol:
            raise RuntimeError('Prime result identity/protocol mismatch')
        # Collect coordinates and launch evidence before the database can commit.
        destination = Path(archive)/f'CMPID_{cid}'/f'replica{replica+1:02d}'
        for name in ('prime/prime_mmgbsa-out.maegz', 'prime/prime.job.json',
                     'prime/prime.launch.log', 'md/md.job.json', 'input.json', 'result.json', 'frames.json'):
            source = root/name
            if source.is_file():
                atomic_copy(source, destination/name)
        if not (destination/'prime/prime_mmgbsa-out.maegz').is_file():
            raise RuntimeError('Prime output coordinates not collected; inputs retained')
        save(destination/'collected.json', dict(output_sha256=digest(destination/'prime/prime_mmgbsa-out.maegz'),
                                                result=result))
    return result


def poll(settings, cid, replica, remote_root, archive, *, allow_submit=True,
         prepare_only=False, prepared=False, collect=True, existing=False):
    root = task_root(settings, cid, replica)
    if not allow_submit and not prepare_only and not (root/'prime/prime.job.json').exists():
        return dict(status='pending', phase='prime', reason='Cross-project Prime submission fence')
    if not prepared:
        result = prepare_frames(settings, cid, replica, remote_root)
        if result.get('phase') != 'prime' or result.get('status') != 'pending':
            return result
    if prepare_only:
        return dict(status='pending', phase='prime', reason='Frames prepared for pooled Prime batch')
    action = 'poll-existing' if existing else 'poll'
    result = call(backend_for(settings, cid), action, root)
    return collect_result(settings, cid, replica, archive, result) if collect else result


def cleanup_committed(args, iteration, settings, directory):
    """Never remove failed, uncommitted, uncertain or foreign shared work."""
    pending = database.pending_md_local_cleanup_ids(args.db_path, iteration)
    for backend in backends(settings):
        ids = [cid for cid in pending if backend_for(settings, cid) is backend]
        cleanup_backend(args, iteration, settings, directory, backend, ids)


def cleanup_backend(args, iteration, settings, directory, local, pending):
    base = shared_root(local)
    expected_owner = owner(settings, local)
    if not base.exists():
        if pending:
            raise RuntimeError('Prime shared inputs disappeared before verified cleanup; reconcile collected results')
        return
    if json.loads((base/'owner.json').read_text()) != expected_owner:
        raise RuntimeError('Refusing cleanup of unowned Prime directory')
    for cid in pending:
        target = base/f'CMPID_{cid}'
        tombstone = base/f'.collected-CMPID_{cid}'
        receipt = Path(directory)/'adam-results'/f'CMPID_{cid}'/'cleanup.json'
        if target.exists():
            results = []
            for replica in range(settings['replicates']):
                archive = receipt.parent/f'replica{replica+1:02d}'
                collected = json.loads((archive/'collected.json').read_text())
                if digest(archive/'prime/prime_mmgbsa-out.maegz') != collected['output_sha256']:
                    raise RuntimeError('Collected Prime coordinates changed; shared files retained')
                verified = call(local, 'verify', task_root(settings, cid, replica))
                if verified != collected['result']:
                    raise RuntimeError('Prime result differs from collected result; shared files retained')
                results.append(verified)
            save(receipt, dict(owner=expected_owner, id=cid, results=results))
            target.rename(tombstone)
        if tombstone.exists():
            if json.loads(receipt.read_text())['owner'] != expected_owner:
                raise RuntimeError('Missing committed cleanup receipt')
            shutil.rmtree(tombstone)
        if receipt.exists():
            if json.loads(receipt.read_text())['owner'] != expected_owner:
                raise RuntimeError('Prime cleanup receipt belongs to another request')
            database.finish_md_local_cleanup(args.db_path, iteration, cid)
        else:
            raise RuntimeError('Missing Prime cleanup receipt; shared inputs retained')
    cleanup_pools(args, iteration, settings, directory, local)


def cleanup_pools(args, iteration, settings, directory, backend=None):
    """Retire pooled inputs only after EVERY member has been committed/collected."""
    backend = settings['local_compute'] if backend is None else backend
    base = shared_root(backend)
    expected_owner = owner(settings, backend)
    scored=database.completed_md_ids(args.db_path,iteration)
    pending=database.pending_md_local_cleanup_ids(args.db_path,iteration)
    for request in base.glob('pools/batch-*/request.json'):
        batch=request.parent
        data=json.loads(request.read_text())
        if not (batch/'published.json').exists():
            continue
        ready=True
        for member in data['members']:
            cid=member['id']
            receipt=Path(directory)/'adam-results'/f'CMPID_{cid}'/'cleanup.json'
            if (cid not in scored or cid in pending or (base/f'CMPID_{cid}').exists()
                    or not receipt.exists() or json.loads(receipt.read_text())['owner']!=expected_owner):
                ready=False
                break
        if not ready:
            continue
        archive=Path(directory)/'adam-results/pools'/batch.name
        for name in ('request.json','input.json','published.json','prime/prime.job.json',
                     'prime/prime.launch.log','prime/prime_mmgbsa.log'):
            if (batch/name).is_file():
                atomic_copy(batch/name,archive/name)
        save(archive/'cleanup.json',dict(owner=expected_owner,batch=batch.name,members=data['members']))
        batch.rename(base/('.collected-pool-'+batch.name))
    for tombstone in base.glob('.collected-pool-batch-*'):
        name=tombstone.name.removeprefix('.collected-pool-')
        receipt=Path(directory)/'adam-results/pools'/name/'cleanup.json'
        if not receipt.exists() or json.loads(receipt.read_text())['owner']!=expected_owner:
            raise RuntimeError('Missing pooled cleanup receipt; inputs retained')
        shutil.rmtree(tombstone)


def finish_cleanup(settings, ids):
    """Called only after unregistering a resolved run with all results collected."""
    for backend in backends(settings):
        base = shared_root(backend)
        if not base.exists():
            continue
        if json.loads((base/'owner.json').read_text()) != owner(settings, backend):
            raise RuntimeError('Refusing cleanup of unowned Prime run')
        if any((base/f'CMPID_{cid}').exists() or (base/f'.collected-CMPID_{cid}').exists() for cid in ids):
            continue  # Failed calculations retain their inputs, logs and checkpoints.
        shutil.rmtree(base)
