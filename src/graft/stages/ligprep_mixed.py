"""Restartable LigPrep shards using the existing native recovery protocol."""
from pathlib import Path

from graft import _core as c
from graft.config import schrodinger_job_options
from graft.glide_local import _client, backend_settings
from graft.ligprep_recovery import _save, job_file
from graft.second_server import shared_directory
from graft.stages.ligprep_flow import conditions_summary

MODE = 'mixed_ligprep_v1'


def create(args, directory, rows):
    second = args.second_server
    primary = schrodinger_job_options(getattr(args, 'ligprep_host', args.host),
                                    getattr(args, 'ligprep_cpus', None))[1]
    slots = [item.partition(':')[2] for item in primary.split()]
    # A bare JobServer host retains its native slot defaults. Without an
    # explicit primary count, start both destinations with equal input shares.
    cores = sum(map(int, slots)) if all(value.isdigit() for value in slots) else second['cpus']
    split = max(1, min(len(rows)-1, round(len(rows)*cores/(cores+second['cpus']))))
    root = shared_directory(second, 'ligprep')
    transport = dict(host=second['host'], remote_suite=args.glide_local_schrodinger,
                     local_suite=str(Path(args.schrodinger).resolve()), forward_project_licenses=False)
    suite = _client(root, transport, programs=('ligprep',))
    from graft.schrodinger_guard import verify_submission_host
    verify_submission_host(suite, 'localhost')
    settings = dict(ph=args.ligprep_ph, pht=args.ligprep_pht, max_states=args.ligprep_max_states,
                    max_stereo=args.ligprep_max_stereo, ring_confs=args.ligprep_ring_confs)
    shards = []
    for group, folder, endpoint, host in (
            (rows[:split], directory/'slurm', args.schrodinger, primary),
            (rows[split:], root/'primer', suite, f'localhost:{second["cpus"]}')):
        folder = folder.resolve()
        folder.mkdir()
        (folder/'input_all.smi').write_text(''.join(f'{smiles}\tCMPID_{cid}\n' for cid, _, smiles in group))
        shards.append(dict(directory=str(folder), suite=str(endpoint), host=host,
                           ids=[row[0] for row in group]))
    record = dict(mode=MODE, compound_ids=[row[0] for row in rows], shards=shards,
                  transport=transport, settings=settings)
    _save(directory, record)
    print(conditions_summary(**settings), flush=True)
    return record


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
            if shard['host'].startswith('localhost:') and backend_settings(suite) != record['transport']:
                raise RuntimeError('Saved second-server LigPrep client missing or changed')
            if marker.exists() and (not output.is_file() or not output.stat().st_size):
                raise RuntimeError(f'Verified LigPrep output missing: {output}')
            if not marker.exists():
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
