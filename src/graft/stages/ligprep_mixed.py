"""Restartable LigPrep shards using the existing native recovery protocol."""
from pathlib import Path

from graft import _core as c
from graft.glide_local import _client, backend_settings
from graft.ligprep_recovery import _save, job_file, load_job
from graft.md_gbsa_local import atomic_copy
from graft.second_server import remote_path, shared_directory, weighted_shards
from graft.stages.ligprep_flow import conditions_summary

MODE = 'mixed_ligprep_v1'


def create(args, directory, rows):
    from graft.schrodinger_guard import verify_submission_host
    servers = getattr(args, 'second_servers', None) or [args.second_server]
    settings = dict(ph=args.ligprep_ph, pht=args.ligprep_pht, max_states=args.ligprep_max_states,
                    max_stereo=args.ligprep_max_stereo, ring_confs=args.ligprep_ring_confs)
    shards = []
    for second, part in weighted_shards(rows, servers):
        root = shared_directory(second, 'ligprep')
        transport = dict(host=second['host'], remote_suite=args.glide_local_schrodinger,
                         local_suite=str(Path(args.schrodinger).resolve()), forward_project_licenses=False)
        remote = remote_path(root)
        if remote != root:
            transport.update(shared_root=str(root), remote_root=str(remote))
        suite = _client(root, transport, programs=('ligprep',))
        verify_submission_host(suite, 'localhost')
        folder = root/('primer' if len(servers) == 1 else 'ligprep')
        folder.mkdir()
        (folder/'input_all.smi').write_text(''.join(f'{smiles}\tCMPID_{cid}\n' for cid, _, smiles in part))
        shards.append(dict(directory=str(folder), suite=str(suite), host=f'localhost:{second["cpus"]}',
                           ids=[row[0] for row in part], transport=transport))
    record = dict(mode=MODE, compound_ids=[row[0] for row in rows], shards=shards,
                  transport=shards[0]['transport'], settings=settings)
    if len(shards) == 1:
        shards[0].pop('transport')  # Preserve the original single-shard manifest format.
    _save(directory, record)
    print(conditions_summary(**settings), flush=True)
    return record


def _redirect_unsubmitted_shard(directory, record, shard, folder):
    # Historical split manifest, before this shard recorded a native intent.
    # Keep the old input and any failed attempt for audit.
    if ((folder/'ligprep-client.out').exists() and not (folder/'ligprep_job.failed.json').is_file()):
        raise RuntimeError(f'Cannot verify unsubmitted LigPrep shard: {folder}')
    remote = next(part for part in record['shards'] if part['host'].startswith('localhost:'))
    suite = Path(remote['suite'])
    if backend_settings(suite) != remote.get('transport', record['transport']):
        raise RuntimeError('Saved second-server LigPrep client missing or changed')
    destination = suite.parent/'remaining-ligprep'
    source, target = folder/'input_all.smi', destination/'input_all.smi'
    if target.exists():
        if target.read_bytes() != source.read_bytes():
            raise RuntimeError('Saved second-server LigPrep input changed')
    else:
        atomic_copy(source, target)
    shard.update(directory=str(destination), suite=str(suite), host=remote['host'],
                 transport=remote.get('transport', record['transport']))
    _save(directory, record)
    return destination, suite


def poll(args, directory, record):
    completed, errors = 0, []
    for shard in record['shards']:
        folder = Path(shard['directory'])
        suite = Path(shard['suite'])
        marker = folder/'verified-output'
        output = folder/'ligprep.maegz'
        try:
            if not folder.is_dir() or not (folder/'input_all.smi').is_file():
                raise RuntimeError(f'Saved LigPrep shard missing: {folder}')
            if shard['host'].startswith('localhost:') and backend_settings(suite) != shard.get('transport', record['transport']):
                raise RuntimeError('Saved second-server LigPrep client missing or changed')
            if marker.exists() and (not output.is_file() or not output.stat().st_size):
                raise RuntimeError(f'Verified LigPrep output missing: {output}')
            if not marker.exists():
                if (getattr(args, 'second_server', None) and not shard['host'].startswith('localhost:')
                        and load_job(folder) is None and not any(folder.glob('*.log'))):
                    folder, suite = _redirect_unsubmitted_shard(directory, record, shard, folder)
                    marker = folder/'verified-output'
                if 'transport' in shard:
                    print(f'LigPrep shard on {shard["transport"]["host"]}.', flush=True)
                result = c.run_ligprep_once(suite, folder/'input_all.smi', folder, shard['host'],
                                            compound_ids=shard['ids'], report_conditions=False,
                                            **record['settings'])
                if result is None:
                    continue
                marker.touch()
            completed += 1
        except (OSError, RuntimeError) as exc:
            errors.append(exc)
    if errors:
        raise RuntimeError('Mixed LigPrep recovery pending: ' + '; '.join(map(str, errors))) from errors[0]
    if completed != len(record['shards']):
        return None
    merged = directory/'ligprep.maegz'
    pending = directory/'ligprep.pending.maegz'
    helper = Path(__file__).with_name('ligprep_merge_native.py')
    c.run_command([args.schrodinger/'run', helper, pending, job_file(directory)], cwd=directory)
    pending.replace(merged)
    return merged
