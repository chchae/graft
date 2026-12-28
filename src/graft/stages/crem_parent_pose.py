"""Freeze selected parent docking poses before a new CReM generation plan."""
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import time
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager

from rdkit import Chem, rdBase

from graft import _core, database
from graft.paths import stage_directory
from graft.chemistry.combichem3d.parent_pose import constrain_parent
from graft.chemistry.combichem3d.logging_utils import logger


def _mapping_protocol():
    from graft._growth_source import compatible_output_digest

    chemistry = Path(__file__).resolve().parents[1] / 'chemistry/combichem3d'
    sources = [Path(__file__), *sorted(chemistry.glob('*.py'))]
    digests = {p.name: compatible_output_digest(hashlib.sha256(p.read_bytes()).hexdigest()) for p in sources}
    return dict(rdkit=rdBase.rdkitVersion, sources=digests)


def _mapping_key(parent, pose, timeout, source_hash, score, protocol):
    inputs = dict(parent=parent, pose=pose.hex(), timeout=timeout,
                  source=source_hash, score=score, protocol=protocol)
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _map_parent(parent, pose, timeout):
    """Pure subprocess calculation; never open a workflow DB or submit jobs."""
    started = time.monotonic()
    try:
        row = constrain_parent(parent, Chem.Mol(pose), timeout=timeout)
    except ValueError as exc:
        raise ValueError(f"Elite CMPID_{parent['compound_id']} docking pose mapping failed: {exc}") from exc
    return row, time.monotonic()-started


@contextmanager
def _mapping_pool(workers):
    # Spawn avoids forking a threaded RDKit/BLAS parent. Limit native libraries
    # before imports in spawned interpreters; each MCS task uses one CPU.
    keys = ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS')
    previous = {key:os.environ.get(key) for key in keys}
    try:
        os.environ.update({key:'1' for key in keys})
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn')) as pool:
            yield pool
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _map_parents(args, iteration, parents, poses, source_hash, scores):
    """Persist in completion order, then return the original elite order."""
    available = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    limit = getattr(args, 'mcs_cpus', 32)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError('mcs-cpus must be a positive integer')
    cached = database.crem_parent_mapping_cache(args.db_path, iteration)
    protocol = _mapping_protocol()
    results = [None]*len(parents)
    jobs = []
    for index, parent in enumerate(parents):
        cid = parent['compound_id']
        docked = Chem.Mol(poses[cid])
        # Export timestamps/comments are not molecular inputs. Ignore only
        # these header fields so a fresh export can reuse identical poses.
        for name in ('_MolFileInfo', '_MolFileComments'):
            if docked.HasProp(name):
                docked.ClearProp(name)
        pose = docked.ToBinary(Chem.PropertyPickleOptions.AllProps | Chem.PropertyPickleOptions.CoordsAsDouble)
        key = _mapping_key(parent, pose, args.mcs_timeout, source_hash, scores[cid], protocol)
        if key in cached:
            results[index] = cached[key]
            logger.info('parent mapping cached: CMPID_%s (%s/%s)', cid, index+1, len(parents))
        else:
            jobs.append((index, key, parent, pose))
    workers = min(limit, available, len(jobs))
    completed = len(parents)-len(jobs)
    started = time.monotonic()
    logger.info('parent mapping: parents=%s cached=%s pending=%s processes=%s MCS_timeout=%ss',
                len(parents), completed, len(jobs), workers, args.mcs_timeout)

    def persist(job, value):
        nonlocal completed
        index, key, parent, pose = job
        row, elapsed = value
        database.save_crem_parent_mapping(args.db_path, iteration, key, parent['compound_id'], row)
        results[index] = row
        completed += 1
        reference = row['docking_reference']
        policy = reference.get('partial_mapping', reference.get('tautomer_mapping', {})).get('policy', 'full_parent')
        logger.info('parent mapping done: CMPID_%s seconds=%.2f policy=%s progress=%s/%s total_seconds=%.1f',
                    parent['compound_id'], elapsed, policy, completed, len(parents), time.monotonic()-started)

    if workers == 1:
        for job in jobs:
            logger.info('parent mapping start: CMPID_%s', job[2]['compound_id'])
            persist(job, _map_parent(job[2], job[3], args.mcs_timeout))
    elif workers > 1:
        pending = {}
        remaining = iter(jobs)
        error = None
        with _mapping_pool(workers) as pool:
            def submit():
                job = next(remaining, None)
                if job is not None:
                    future = pool.submit(_map_parent, job[2], job[3], args.mcs_timeout)
                    pending[future] = (job, time.monotonic())
                    logger.info('parent mapping dispatched: CMPID_%s', job[2]['compound_id'])
            for _ in range(workers):
                submit()
            while pending:
                done, _ = wait(pending, timeout=10, return_when=FIRST_COMPLETED)
                if not done:
                    active = [(job[2]['compound_id'], round(time.monotonic()-at, 1)) for job, at in pending.values()]
                    logger.info('parent mapping waiting: progress=%s/%s active_CMPID_seconds=%s', completed, len(parents), active)
                for future in done:
                    job, _ = pending.pop(future)
                    try:
                        value = future.result()
                    except Exception as exc:
                        logger.error('parent mapping failed: CMPID_%s: %s', job[2]['compound_id'], exc)
                        if error is None:
                            error = exc
                    else:
                        persist(job, value)
                if error is None:
                    for _ in done:
                        submit()
            if error is not None:
                raise error
    return results


def bind_parents(args, iteration, folder, parents):
    source = stage_directory(args.output, iteration - 1, 'glide') / 'best_poses.maegz'
    if not source.is_file():
        raise RuntimeError('Selected elite best Glide pose file is missing; no reference fallback')
    scores = database.crem_parent_docking_scores(args.db_path, iteration - 1,
                                               [p['compound_id'] for p in parents])
    output = folder / 'parent_docking_poses.sdf'
    request = folder / 'parent_docking_request.json'
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    request.write_text(json.dumps(dict(source=str(source.resolve()), output=str(output.resolve()), scores=scores)))
    helper = Path(__file__).resolve().parents[1] / 'crem_docking_poses.py'
    _core.run_command([args.schrodinger / 'run', helper, request.resolve()], cwd=folder)
    if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
        raise RuntimeError('Elite Glide pose source changed while preparing references')
    poses = {}
    for mol in Chem.SDMolSupplier(str(output), removeHs=False):
        if mol is None:
            raise ValueError('Invalid elite docking SDF')
        cid = int(mol.GetProp('_Name').removeprefix('CMPID_'))
        if cid not in scores or cid in poses:
            raise ValueError('Unexpected or duplicate elite docking SDF identity')
        poses[cid] = mol
    if set(poses) != set(scores):
        raise ValueError('Incomplete elite docking SDF')
    checksum = hashlib.sha256(output.read_bytes()).hexdigest()
    bound = []
    mapped = _map_parents(args, iteration, parents, poses, source_hash, scores)
    for parent, row in zip(parents, mapped):
        row['docking_reference'].update(source=str(output.resolve()), sha256=checksum,
            source_glide_sha256=source_hash, docking_score=scores[parent['compound_id']])
        row['history']['constraint_reference'] = dict(row['docking_reference'])
        if 'partial_mapping' in row['docking_reference']:
            proof = row['docking_reference']['partial_mapping']
            print(f"Elite CMPID_{parent['compound_id']}: exact partial pose mapping; "
                  f"matched atoms={proof['matched_atoms']}/{proof['original_atoms']}; "
                  f"policy={proof['policy']}; declared reference core retained.")
        if 'tautomer_mapping' in row['docking_reference']:
            proof = row['docking_reference']['tautomer_mapping']
            print(f"Elite CMPID_{parent['compound_id']}: verified keto/enol pose mapping; "
                  f"charge {proof['original_charge']} -> {proof['pose_charge']}; "
                  f"full atoms={len(proof['parent_atom_indices'])}; "
                  f"unchanged constrained atoms={len(row['docking_reference']['parent_atom_indices'])}.")
            if proof.get('protonated_amine_parent_atom_indices'):
                print(f"Elite CMPID_{parent['compound_id']}: verified paired alpha-amine protonation; "
                      f"parent atom indices={proof['protonated_amine_parent_atom_indices']}; "
                      f"policy={proof['policy']}.")
        bound.append(row)
    return bound
