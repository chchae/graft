"""Worker-owned frame preparation, native Prime batching and result collection."""
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import threading
import time

from graft import md_gbsa, md_gbsa_local as local, schrodinger_guard as guard

_IO_WORKERS = 4
_POLL_SECONDS = 5.
_BATCH_QUIET_SECONDS = 15.
_BATCH_MAX_SECONDS = 60.



def task_binding(settings,key):
    root = local.task_root(settings, *key)
    pool = root/'prime/pool.json'
    if pool.exists():
        return 'pool:'+json.loads(pool.read_text())['batch']
    if (root/'prime/prime.job.json').exists():
        return 'legacy:'+str(root)
    return None

def identified_parent(settings,key,token):
    root = local.task_root(settings, *key)
    member = root/'prime/prime.job.json'
    parent = (root.parents[1]/'pools'/token[5:]/'prime/prime.job.json'
              if token.startswith('pool:') else member)
    if not member.exists() or not parent.exists():
        return False
    identity = json.loads(member.read_text()).get('job_id')
    return bool(identity) and identity == json.loads(parent.read_text()).get('job_id')



def coalescing_due(ready_since, now, preparing):
    """Pure batch timing decision; retain both quiet and absolute deadlines."""
    return bool(ready_since) and (
        now-min(ready_since.values())>=_BATCH_MAX_SECONDS or
        (not preparing and now-max(ready_since.values())>=_BATCH_QUIET_SECONDS))

class _OtherPrimeWork(Exception):
    """Stop this poll without accepting or submitting a result."""


def poll_prime(args, settings, key, token, cid, replica, root, archive):
    if token != 'new' and identified_parent(settings,key,token):
        # The remote adapter enforces an identified journal
        # at the actual native call. No submission is possible,
        # so unrelated GPU/global admission queries are avoided.
        result = local.poll(settings, cid, replica, root, archive,
            prepared=True, collect=False, allow_submit=False, existing=True)
    else:
        result = None
    if result is None:
        with guard.submission_guard(args.schrodinger, 'prime_gbsa', md_controller=True):
            jobs = guard.active_jobs(args.schrodinger)
            if any(guard.job_kind(j) == 'prime_gbsa' and not j.get('graft_md_remote')
                   for j in jobs):
                print('MD-GBSA waiting for other Prime work.')
                raise _OtherPrimeWork
            result = local.poll(settings, cid, replica, root, archive,
                prepared=True, collect=False,
                allow_submit=not any(guard.job_kind(j) == 'prime_gbsa' and
                    not j.get('graft_md_local_compute') for j in jobs))
    return result


def run(args, iteration, settings, tasks, progress, status_file, directory,
        resolved, progress_lock, admission_errors):
    """Keep scientific I/O off the single SQLite/submission owner.

    Coalesce ready frames until input has been quiet for fifteen seconds, with
    a sixty-second ceiling. Full CPU waves and final waves need no extra delay.
    Existing bindings/journals always recover before considering a new batch.
    """
    remaining = {(cid, replica): (cid, replica, root) for cid, replica, root in tasks
                 if cid not in resolved}
    routes = {key: local.backend_for(settings, key[0]) for key in remaining}
    endpoint = {key: (route.get('ssh_host'), route['root']) for key, route in routes.items()}
    prepared = set()
    preparing, collecting = {}, {}
    archive = directory/'adam-results'
    next_poll = {}
    ready_since = {}
    failures, failed_io = [], set()
    terminal = set()

    def accept(key, result):
        cid, replica = key
        if result.get('status') == 'done':
            protocol = dict(settings['protocol'],
                            seed=1+(settings['protocol']['seed']+replica-1)%2147483647)
            if result.get('id') != cid or result.get('protocol') != protocol:
                raise RuntimeError('Remote MD ensemble identity/protocol does not match the frozen task')
        md_gbsa._record_progress(progress, str(key), result, status_file, progress_lock)
        if result.get('status') in ('done', 'failed'):
            terminal.add(key)
            verified = all((cid, r) in terminal for r in range(settings['replicates']))
            if verified and md_gbsa.persist_ready_compound(args, iteration, cid, settings,
                    md_gbsa._progress_snapshot(progress, progress_lock), directory):
                resolved.add(cid)
            remaining.pop(key, None)
            prepared.discard(key)

    # A per-compound controller runs in only one I/O future at a time. Native
    # submissions and all SQLite mutations stay in this thread, under the guard.
    with ThreadPoolExecutor(max_workers=_IO_WORKERS, thread_name_prefix='graft-md-frames') as frames, \
         ThreadPoolExecutor(max_workers=_IO_WORKERS, thread_name_prefix='graft-md-collect') as outputs:
        try:
            while remaining:
                if admission_errors:
                    raise admission_errors[0]
                for futures, is_preparation in ((collecting, False), (preparing, True)):
                    for future, key in list(futures.items()):
                        if not future.done():
                            continue
                        del futures[future]
                        try:
                            result = future.result()
                            if is_preparation and result.get('status') == 'done':
                                raise RuntimeError('Frame preparation cannot establish ensemble completion')
                        except Exception as exc:
                            failures.append(exc)
                            failed_io.add(key)
                            continue
                        if is_preparation and result.get('frames_prepared'):
                            prepared.add(key)
                        accept(key, result)
                snapshot = md_gbsa._progress_snapshot(progress, progress_lock)
                busy = set(preparing.values()) | set(collecting.values())
                for key, task in list(remaining.items()):
                    if failures or key in prepared or key in busy:
                        continue
                    prior = snapshot[str(key)]
                    if prior.get('phase') == 'md':
                        if prior.get('status') == 'failed':
                            accept(key, prior)
                        continue
                    if len(preparing) < _IO_WORKERS:
                        preparing[frames.submit(local.prepare_frames, settings, *task)] = key

                # A published result is only a collection candidate. Each I/O
                # task rechecks native parent/children and copies coordinates;
                # only then may the owner commit its validated full ensemble.
                for key in remaining:
                    if key not in prepared or key in collecting.values() or key in failed_io:
                        continue
                    root = local.task_root(settings, *key)
                    if (root/'result.json').exists() and len(collecting) < _IO_WORKERS:
                        collecting[outputs.submit(local.collect_result, settings, *key, archive)] = key

                if failures:
                    # No further submissions or preparation after an I/O error.
                    # Drain verified ready outputs so an unrelated failure does
                    # not prevent their immediate SQLite persistence.
                    if not preparing and not collecting:
                        raise failures[0]
                    wait(list(preparing)+list(collecting), timeout=.2, return_when=FIRST_COMPLETED)
                    continue

                bound, unbound = [], defaultdict(list)
                incoming = {endpoint[key] for key in remaining
                            if key not in prepared and key not in collecting.values()}
                transferring = {endpoint[key] for key in preparing.values()}
                for key in remaining:
                    if key not in prepared or key in collecting.values():
                        continue
                    if (local.task_root(settings, *key)/'result.json').exists():
                        continue  # Wait for a collection slot, never poll/submit again.
                    token = task_binding(settings,key)
                    if token:
                        bound.append((key, token))
                    else:
                        unbound[endpoint[key]].append(key)
                now = time.monotonic()
                # Track each waiting task, so new arrivals or a fenced launch
                # cannot postpone the oldest prepared input indefinitely.
                ready_since = {key: ready_since.get(key, now) for keys in unbound.values() for key in keys}
                candidate = next(((key, token) for key, token in bound
                                  if time.monotonic() >= next_poll.get((endpoint[key], token), 0)), None)
                busy_endpoints = {endpoint[key] for key, _ in bound}
                for route, keys in unbound.items():
                    if route in busy_endpoints:
                        continue
                    key = keys[0]
                    ready_frames = len({cid for cid, _ in keys}) * settings['protocol']['snapshots']
                    batch_due = coalescing_due({k: ready_since[k] for k in keys}, now, route in transferring)
                    if (ready_frames >= routes[key]['slots'] or route not in incoming or batch_due):
                        if time.monotonic() >= next_poll.get((route, 'new'), 0):
                            candidate = key, 'new'
                            break
                if candidate is not None:
                    key, token = candidate
                    cid, replica, root = remaining[key]
                    try:
                        result = poll_prime(args, settings, key, token, cid, replica, root, archive)
                    except _OtherPrimeWork:
                        return
                    except guard.SubmissionBlocked as exc:
                        print(str(exc))
                        return
                    route = endpoint[key]
                    deadline = time.monotonic()+_POLL_SECONDS
                    next_poll[route, token] = deadline
                    actual = task_binding(settings,key)
                    if actual:
                        next_poll[route, actual] = deadline
                        if token == 'new' and actual.startswith('pool:'):
                            request = local.task_root(settings, cid, replica).parents[1]/'pools'/actual[5:]/'request.json'
                            if request.exists():
                                batch = json.loads(request.read_text())
                                host = routes[key].get('ssh_host', 'localhost')
                                print(f'MD-GBSA Prime batch on {host}: compounds={len(batch["members"])}, '
                                      f'snapshots={sum(m["snapshots"] for m in batch["members"])}, '
                                      f'cpu_slots={batch["slots"]}.', flush=True)
                    if result.get('status') == 'done':
                        if len(collecting) < _IO_WORKERS:
                            collecting[outputs.submit(local.collect_result, settings,
                                                       cid, replica, archive, result)] = key
                    else:
                        accept(key, result)
                if not remaining:
                    break
                if not prepared and not preparing and not collecting:
                    return  # GPU-only work resumes through normal driver polling.
                futures = list(preparing)+list(collecting)
                if futures:
                    wait(futures, timeout=.2, return_when=FIRST_COMPLETED)
                else:
                    threading.Event().wait(.2)
        finally:
            for future in list(preparing)+list(collecting):
                future.cancel()
