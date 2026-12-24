"""Distribute a frozen Prime selection across native SSH batches."""
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from graft import _core as core, prime_gbsa_async as prime, prime_gbsa_local as local
from graft.md_gbsa_local import atomic_copy
from graft.second_server import weighted_shards

MODE = 'ssh_prime_batches_v1'


def create_batch(args, directory, ids):
    # Each child freezes its input and endpoint before the project manifest is
    # published. A crash during preparation cannot have submitted any child.
    from graft.prime_gbsa_batch import other_submission
    from graft.schrodinger_guard import SubmissionBlocked

    if prime.load_job(directory) is not None or other_submission(args, directory):
        raise SubmissionBlocked('Saved Prime submission requires recovery')
    run_dir = 'ssh-batches-' + uuid.uuid4().hex
    parts = []
    for index, (server, part_ids) in enumerate(weighted_shards(ids, args.prime_gbsa_second_servers)):
        folder = directory/run_dir/f'batch-{index+1}'
        folder.mkdir(parents=True)
        parts.append(dict(folder=str(folder.relative_to(directory)), ids=part_ids, server=server))

    # Read the original validated PV once and copy the receptor into each shard.
    request = directory/run_dir/'split.json'
    request.write_text(json.dumps([dict(ids=part['ids'], output=str(directory/part['folder']/'prime_gbsa_input.maegz'))
                                   for part in parts]))
    helper = Path(__file__).with_name('prime_gbsa_split_native.py')
    core.run_command([args.schrodinger/'run', helper, directory/'prime_gbsa_input.maegz', request], cwd=directory)
    for part in parts:
        server = part.pop('server')
        child_args = SimpleNamespace(**vars(args))
        child_args.prime_gbsa_local_host = server['host']
        child_args.prime_gbsa_local_work_dir = server['directory']
        child_args.prime_gbsa_local_cpus = server['cpus']
        child = local.create_batch(child_args, directory/part['folder'], part['ids'])
        part['owner'] = child['owner']
    record = dict(mode=MODE, compound_ids=ids, parts=parts,
                  schrodinger=args.prime_gbsa_local_schrodinger,
                  prime_gbsa_flexdist=parts[0]['owner']['prime_gbsa_flexdist'])
    prime._save(directory, record)
    return record


def poll_batch(iteration, args, directory, record):
    updated = 0
    for part in record['parts']:
        folder = directory/part['folder']
        child = prime.load_job(folder)
        completed = list(folder.glob('adam-batch-*.completed.json'))
        if child is None and len(completed) == 1:
            evidence = json.loads(completed[0].read_text())
        else:
            evidence = child if not completed else None
        owner = part['owner']
        if (evidence is None or evidence.get('owner') != owner
                or evidence.get('compound_ids') != part['ids']
                or evidence.get('backend') != owner['backend']
                or evidence.get('command') != owner['command']
                or (child is None and not evidence.get('collected'))):
            raise prime.PrimeReconciliationPending(f'Missing or changed Prime shard journal: {folder}')
        if child is None:
            continue
        # Keep the existing one-native-parent reservation for the project.
        # Later shards start only after the preceding native batch retires.
        result = local.poll_batch(iteration, args, folder, child, publication_dir=directory)
        if result is None:
            return None
        updated += result
    atomic_copy(directory/record['parts'][-1]['folder']/'prime_gbsa_top.tsv', directory/'prime_gbsa_top.tsv')
    return local.retire(directory, record, updated)
