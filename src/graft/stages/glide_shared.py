"""One SQLite work pool across references; native JobControl owns calculations.

No pickle restart can reset live native jobs. The single collector publishes
poses while the submitter fills a bounded, cross-project-fenced admission wave.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import datetime
import os
from pathlib import Path
from threading import Event
import subprocess
import time

from graft import _core as c, database
from graft.config import (GLIDE_SHARED_CPU_RESERVATION, GLIDE_SHARED_TARGET_SECONDS,
                          GLIDE_SHARED_MIN_COMPOUNDS, GLIDE_SHARED_BATCH_MULTIPLIER,
                          GLIDE_SHARED_QUERY_WORKERS, GLIDE_SHARED_PLAN_WORKERS,
                          GLIDE_SHARED_PREPARE_WORKERS,
                          GLIDE_SHARED_ADMISSION_WAVE, GLIDE_SHARED_POLL_SECONDS,
                          GLIDE_SLURM_MAX_JOBS, GLIDE_SLURM_MEMORY_MB,
                          GLIDE_LICENSE_RETRY_DELAY_SECONDS,
                          schrodinger_job_options)
from graft.glide_capacity import license_capacity
from graft.glide_license_inputs import license_exhausted, license_failure_inputs
from graft.glide_recovery import (load_record, save_record, output_paths, group_status,
                                  submission_batch, has_timeouts, timeout_pose_files)
from graft.schrodinger_guard import TERMINAL, SubmissionBlocked, JobStatusUnavailable, job_details
from graft.stages import glide_license_retry as retry
from graft.stages._logging import work_started


def enroll(args, iteration, entries, inputs, default_batch):
    if not entries:
        return
    started = time.monotonic()
    baseline = database.glide_observed_batch_size(args.db_path, iteration, default_batch, GLIDE_SHARED_TARGET_SECONDS)
    target = baseline * GLIDE_SHARED_BATCH_MULTIPLIER
    available = len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 1)
    workers = min(len(entries), GLIDE_SHARED_PLAN_WORKERS, available)
    print(f'Glide shared queue: adaptive target {target} prepared states/batch; '
          f'{GLIDE_SHARED_BATCH_MULTIPLIER}x baseline {baseline}; '
          f'minimum {GLIDE_SHARED_MIN_COMPOUNDS} compounds/batch within each reference '
          f'(smaller references stay together); planning {len(entries)} references '
          f'with {workers} local workers.', flush=True)

    def plan(job, ligands):
        folder = job['group_dir']
        if load_record(folder):
            raise RuntimeError('Cannot convert an existing native Glide parent to shared tasks')
        request = dict(action='ordinary_plan', input=str(inputs[job['reference_id']].resolve()),
                       ligands=str(ligands.resolve()), ids=[r[0] for r in job['compounds']],
                       batch_size=target, min_compounds=GLIDE_SHARED_MIN_COMPOUNDS)
        return retry._helper(args, folder, request)

    entries_iter = iter(entries)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='glide-plan') as pool:
        def dispatch(entry):
            job, ligands = entry
            return job['reference_id'], pool.submit(copy_context().run, plan, job, ligands)

        pending = deque(dispatch(next(entries_iter)) for _ in range(workers))
        # Publish in the same reference order so task IDs and admission priority
        # do not depend on the order in which local processes finish.
        while pending:
            reference_id, future = pending.popleft()
            result = future.result()
            database.freeze_glide_shared_plan(args.db_path, iteration, reference_id, result['source'],
                                              result['tasks'], result['missing'])
            entry = next(entries_iter, None)
            if entry is not None:
                pending.append(dispatch(entry))
    print(f'Glide timing: plan {len(entries)} references with {workers} local workers='
          f'{time.monotonic()-started:.2f}s.', flush=True)


def attempt_directory(root, task):
    # Retain paths of previously enrolled license retries, including uncertain
    # intents saved before the shared scheduler was installed.
    return root/'license-retries'/f"task_{task['id']}"/f"attempt_{task['attempts']}"


def _second_attempt(backend, folder):
    return Path(backend['transport']['shared_root'])/'attempts'/folder.parent.name/folder.name


def _attempt_suite(args, folder):
    if not folder.is_symlink():
        if folder.with_name(folder.name+'.second').exists():
            raise RuntimeError(f'Saved second-server Glide attempt link is missing: {folder}')
        return args.schrodinger
    backend = getattr(args, 'glide_mixed_backend', None)
    if not backend or folder.resolve() != _second_attempt(backend, folder) or not folder.is_dir():
        raise RuntimeError(f'Saved second-server Glide attempt is missing or changed: {folder}')
    return Path(backend['suite'])


def _runtime(args, iteration, task, folder, rows=None):
    record = load_record(folder)
    rows = job_details(_attempt_suite(args, folder), record['job_id'], folder) if rows is None else rows
    parent = next(r for r in rows if r['jobId'] == record['job_id'])
    try:
        start = datetime.fromisoformat(parent['timeStarted'].replace('Z', '+00:00'))
        end = datetime.fromisoformat(parent['statusUpdated'].replace('Z', '+00:00'))
    except (KeyError, TypeError, ValueError):
        return
    database.record_glide_batch_runtime(args.db_path, task, iteration, (end-start).total_seconds())


def reconcile(args, iteration, root, merger, merge_best, *, wakeup=None):
    """Only the collector calls this; never infer terminal state from output."""
    changed = database.glide_shared_publication(args.db_path, iteration)
    probes = []
    with ThreadPoolExecutor(max_workers=GLIDE_SHARED_QUERY_WORKERS) as pool:
        futures = {}
        for task in database.glide_license_retries(args.db_path, iteration, state='running'):
            folder = attempt_directory(root, task)
            suite = _attempt_suite(args, folder)
            record = load_record(folder)
            if not record or not record.get('job_id'):
                continue  # Claims and uncertain launch intents keep their reservation.
            future = pool.submit(copy_context().run, job_details, suite, record['job_id'], folder)
            futures[future] = task, folder, record, suite
        for future in as_completed(futures):
            task, folder, record, suite = futures[future]
            try:
                rows = future.result()
            except (JobStatusUnavailable, subprocess.SubprocessError) as exc:
                print(f'Glide shared status unavailable for task {task["id"]}; reservation retained: {exc}', flush=True)
                continue
            if rows and all(row.get('status') in TERMINAL for row in rows):
                database.record_glide_native_terminal(args.db_path, task, record['job_id'], rows)
                if wakeup is not None:
                    wakeup.set()
            probes.append((task, folder, rows, suite))
    # Only this collector publishes scores/poses. Native queries above may
    # release CPU capacity, but never mark scientific work complete.
    for task, folder, rows, suite in probes:
        log, output = output_paths(folder)
        status = group_status(suite, folder, log, output, [],
                              timeout_seconds=getattr(args, 'glide_job_timeout', 1800), jobs=rows,
                              compound_count=len(set(task['payload']['ids'])),
                              job_label=f"task {task['id']}")
        if status not in TERMINAL:
            continue
        record = load_record(folder)
        if not record.get('downloaded'):
            subprocess.run([str(suite/'jsc'), 'download', '--cwd', record['job_id']], cwd=folder,
                           check=True, capture_output=True, text=True, timeout=60)
            record['downloaded'] = True
            save_record(folder, record)
        if not log.exists():
            raise RuntimeError('Missing terminal shared Glide log; native identity retained')
        text = log.read_text(errors='replace')
        if "has failed after" in text:
            failed_license = bool(license_failure_inputs(text, log.with_name(log.stem+'_subjobs.tar.gz')))
        else:
            failed_license = license_exhausted(text) and (status != 'DONE' or not output.exists() or not output.stat().st_size)
        if failed_license:
            database.finish_glide_license_retry(args.db_path, task['id'], license_error=True, now=time.time())
            print(f'Glide shared pool: task {task["id"]} license checkout exhausted; '
                  f'retry eligible in {GLIDE_LICENSE_RETRY_DELAY_SECONDS}s when CPU/license slots are available.', flush=True)
        elif status == 'DONE' or has_timeouts(record):
            # Group files are published immediately. A separate SQLite barrier
            # fences GBSA until the root merged library has caught up as well.
            database.glide_shared_publication(args.db_path, iteration, True)
            sources = timeout_pose_files(suite, folder) if has_timeouts(record) else None
            retry._collect(args, iteration, root, task, folder, output, lambda *a: None, merger,
                           pose_inputs=sources)
            changed = True
            if has_timeouts(record):
                record = load_record(folder)
                record['timeout_results_imported'] = True
                save_record(folder, record)
            else:
                _runtime(args, iteration, task, folder, rows)
        else:
            database.finish_glide_license_retry(args.db_path, task['id'])
    if changed:
        merge_best(args, root, merger)
        database.glide_shared_publication(args.db_path, iteration, False)


def _cpu_capacity(args, root):
    """Reserve legacy parents until their full native trees are terminal."""
    host = getattr(args, 'glide_host', args.host)
    backend = getattr(args, 'glide_mixed_backend', None)
    explicit = backend['primary'] if backend else schrodinger_job_options(host, getattr(args, 'glide_cpus', None))[1]
    hosts = {}
    for entry in explicit.split():
        name, colon, n = entry.rpartition(':')
        if not colon or not n.isdigit() or int(n) < 1:
            raise RuntimeError('Shared Glide requires an explicit CPU budget')
        hosts[name] = hosts.get(name, 0)+int(n)
    primary_slots = sum(hosts.values())
    for path in root.glob('ref_*/glide_job.json'):
        record = load_record(path.parent)
        if not record or not record.get('job_id'):
            return {}, 0
        if record.get('downloaded') and (not has_timeouts(record) or record.get('timeout_results_imported')):
            continue
        rows = job_details(args.schrodinger, record['job_id'], path.parent)
        if all(row['status'] in TERMINAL for row in rows):
            continue
        command = record.get('command', [])
        if '-HOST' not in command:
            return {}, 0
        for entry in command[command.index('-HOST')+1].split():
            name, colon, n = entry.rpartition(':')
            if not colon or not n.isdigit() or name not in hosts:
                return {}, 0
            hosts[name] -= int(n)
    if not all(n >= 0 for n in hosts.values()):
        return {}, 0
    available_primary_slots = sum(hosts.values())
    primary_capacity = available_primary_slots//GLIDE_SHARED_CPU_RESERVATION
    if backend or getattr(args, 'use_slurm', False):
        legacy_slots = primary_slots-available_primary_slots
        primary_capacity = max(0, min(primary_capacity, GLIDE_SLURM_MAX_JOBS-legacy_slots))
    if backend:
        hosts['localhost'] = backend['cpus']
    return hosts, primary_capacity


def _admit(args, iteration, root, future, capacity_hint):
    if future.done():
        future.result()
    if getattr(args, 'glide_mixed_admission_blocked', False):
        return
    counts = database.glide_queue_counts(args.db_path, iteration, time.time())
    released = database.glide_terminal_reservations(args.db_path, iteration)
    computing = counts['running']-len(released)
    if not counts['pending'] and not counts['running']:
        return
    if (capacity_hint and capacity_hint[0] > 0 and
            time.monotonic()-capacity_hint[1] < 30 and computing >= capacity_hint[0]):
        return  # A hint can only withhold launches, never authorize one.
    if not counts['ready'] and not counts['running']:
        return
    if database.glide_license_inspection_pending(args.db_path, iteration):
        return
    if future.done():
        future.result()
    backend = getattr(args, 'glide_mixed_backend', None)
    additional = {'additional_suites': (Path(backend['suite']),)} if backend else {}
    try:
        with submission_batch(args.schrodinger, **additional) as (_, launch):
            try:
                inventory = license_capacity(args.schrodinger)
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
                print(f'Glide shared admission waiting: cannot verify licenses: {exc}', flush=True)
                if not backend:
                    return
                inventory = dict(total=0, available=0)  # Only the Slurm route uses this inventory.
            hosts, primary_cpu_capacity = _cpu_capacity(args, root)
            second_slots = hosts.get('localhost', 0) if backend else 0
            primary_capacity = min(primary_cpu_capacity, inventory['total'])
            capacity = primary_capacity + second_slots//GLIDE_SHARED_CPU_RESERVATION
            # The per-host and per-license limits below enforce the mixed budget.
            # Existing Slurm jobs must not consume primer's independent allowance.
            claim_limit = sum(hosts.values())//GLIDE_SHARED_CPU_RESERVATION if backend else capacity
            capacity_hint[:] = [claim_limit, time.monotonic()]
            released = database.glide_terminal_reservations(args.db_path, iteration)
            running = database.glide_license_retries(args.db_path, iteration, state='running')
            active, unlaunched = [], []
            primary_running = 0
            for task in running:
                folder = attempt_directory(root, task)
                suite = _attempt_suite(args, folder)
                record = load_record(folder)
                if task['id'] in released:
                    if not record or record.get('job_id') != released[task['id']]:
                        raise RuntimeError('Glide terminal reservation differs from the saved native JobId')
                    continue
                active.append(task)
                if record and not record.get('job_id'):
                    print('Glide shared admission waiting for an uncertain native launch.', flush=True)
                    return
                if not record:
                    unlaunched.append(task)
                    continue
                host = record['command'][record['command'].index('-HOST')+1].split(':')[0]
                if backend and (host == 'localhost') != (suite == Path(backend['suite'])):
                    raise RuntimeError('Saved Glide HOST differs from the pinned attempt backend')
                if host not in hosts:
                    return
                if not backend or host != 'localhost':
                    primary_running += 1
                hosts[host] -= GLIDE_SHARED_CPU_RESERVATION
            primary_free = min(max(0, primary_capacity-primary_running), inventory['available'])
            second_free = max(0, hosts.get('localhost', 0))//GLIDE_SHARED_CPU_RESERVATION if backend else 0
            free = min(primary_free+second_free, GLIDE_SHARED_ADMISSION_WAVE)
            license_label = 'slurm-licenses' if backend else 'licenses'
            print(f'Glide pool: running={len(active)}/{capacity}, collecting={len(released)}, '
                  f'{license_label}={inventory["available"]}, submit<={free}.', flush=True)
            if not backend and inventory['available'] == 0:
                print(f'Glide shared pool: waiting for free licenses; '
                      f'recheck in {getattr(args, "poll_interval", 30)}s.', flush=True)
                return
            claimed = []
            for _ in range(free):
                available = [h for h, n in hosts.items() if n >= GLIDE_SHARED_CPU_RESERVATION
                             and (primary_free or (backend and h == 'localhost'))]
                if not available:
                    break
                task, host = None, None
                for candidate in unlaunched:
                    folder = attempt_directory(root, candidate)
                    eligible = available
                    if backend and (folder.is_symlink() or folder.exists()):
                        eligible = [h for h in available if (h == 'localhost') == folder.is_symlink()]
                    if eligible:
                        task, host = candidate, max(eligible, key=hosts.get) if backend else eligible[0]
                        unlaunched.remove(candidate)
                        break
                if task is None:
                    host = max(available, key=hosts.get) if backend else available[0]
                    tid = database.claim_glide_license_retry(args.db_path, iteration, time.time(),
                                                            max_running=claim_limit, computing_only=True)
                    if tid is None:
                        break
                    task = database.glide_license_retries(args.db_path, iteration, task_id=tid)[0]
                folder = attempt_directory(root, task)
                if backend and host == 'localhost' and not folder.is_symlink():
                    target = _second_attempt(backend, folder)
                    target.mkdir(parents=True, exist_ok=True)
                    folder.parent.mkdir(parents=True, exist_ok=True)
                    folder.symlink_to(target, target_is_directory=True)
                else:
                    folder.mkdir(parents=True, exist_ok=True)
                if backend and host == 'localhost':
                    folder.with_name(folder.name+'.second').touch()
                claimed.append((task, folder, host, _attempt_suite(args, folder)))
                hosts[host] -= GLIDE_SHARED_CPU_RESERVATION
                if not backend or host != 'localhost':
                    primary_free -= 1
            with ThreadPoolExecutor(max_workers=GLIDE_SHARED_PREPARE_WORKERS) as inputs:
                prepared = []
                for task, folder, host, suite in claimed:
                    request = dict(action='prepare', payload=task['payload'], output=str(folder.resolve()))
                    if backend and host == 'localhost':
                        request['shared_inputs'] = str(Path(backend['transport']['shared_root'])/'inputs')
                    prepared.append(inputs.submit(copy_context().run, retry._helper, args, folder, request))
                try:
                    for (task, folder, host, suite), preparation in zip(claimed, prepared):
                        if future.done():
                            future.result()
                        result = preparation.result()
                        if future.done():
                            future.result()
                        work_started(f'Glide shared pool: submitting task {task["id"]}, '
                                     f'reference {task["reference_id"]}, '
                                     f'compounds={len(set(task["payload"]["ids"]))}.')
                        if backend:
                            print(f'Glide task {task["id"]}: execution host='
                                  f'{backend["transport"]["host"] if host == "localhost" else host}.', flush=True)
                        c.submit_glide(suite, Path(result['input']), folder, host+':1',
                            memory_mb=GLIDE_SLURM_MEMORY_MB if getattr(args, 'use_slurm', False)
                            and (not backend or host != 'localhost') else None,
                            submitter=launch)
                finally:
                    for preparation in prepared:
                        preparation.cancel()
    except SubmissionBlocked as exc:
        print(f'Glide shared submissions pending: {exc}', flush=True)


def _collect_loop(args, iteration, root, merger, merge_best, pending, extractor,
                  collect_legacy, done, wakeup):
    try:
        while True:
            if pending and collect_legacy:
                remaining, _ = collect_legacy(iteration, args, pending, extractor, merger, root, native_snapshot=[])
                pending[:] = remaining
            reconcile(args, iteration, root, merger, merge_best, wakeup=wakeup)
            if done.is_set():
                return
            done.wait(GLIDE_SHARED_POLL_SECONDS)
    finally:
        wakeup.set()  # Surface collector errors without waiting for a new poll.


def service_pass(args, iteration, root, merger, merge_best, legacy_jobs=(), extractor=None,
                 collect_legacy=None, capacity_hint=None, *, collector_future=None):
    """One finite admission wave; the stage service keeps its collector alive."""
    hint = capacity_hint if capacity_hint is not None else []
    if collector_future is not None:
        return _admit(args, iteration, root, collector_future, hint)
    done, wakeup = Event(), Event()
    pending = list(legacy_jobs)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='glide-shared-collector') as pool:
        future = pool.submit(copy_context().run, _collect_loop, args, iteration, root, merger,
                             merge_best, pending, extractor, collect_legacy, done, wakeup)
        try:
            _admit(args, iteration, root, future, hint)
        finally:
            done.set()
            future.result()
            if isinstance(legacy_jobs, list):
                legacy_jobs[:] = pending


def service(args, iteration, root, merger, merge_best, legacy_jobs=(), extractor=None, collect_legacy=None):
    """Continuous native-slot backfill, independent of score/pose collection."""
    pending, capacity_hint = list(legacy_jobs), []
    done, wakeup = Event(), Event()
    tail_started = None
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='glide-shared-collector') as pool:
        future = pool.submit(copy_context().run, _collect_loop, args, iteration, root, merger,
                             merge_best, pending, extractor, collect_legacy, done, wakeup)
        try:
            while True:
                service_pass(args, iteration, root, merger, merge_best, pending, extractor,
                             collect_legacy, capacity_hint, collector_future=future)
                if getattr(args, 'glide_mixed_admission_blocked', False):
                    return  # Let the next worker recheck builds after collecting saved work.
                counts = database.glide_queue_counts(args.db_path, iteration, time.time())
                if not counts['pending'] and not counts['running'] and not pending:
                    return
                total = counts['pending']+counts['running']+counts['done']
                if total and counts['done']/total >= getattr(args, 'completion_fraction', .95):
                    tail_started = tail_started or time.monotonic()
                if tail_started is not None and time.monotonic()-tail_started >= getattr(args, 'tail_timeout',300):
                    print('Glide shared tail: leaving saved jobs/queue for the next worker pass.', flush=True)
                    return
                print(f'Glide shared queue: pending={counts["pending"]}, '
                      f'running={counts["running"]}, done={counts["done"]}.', flush=True)
                wakeup.wait(GLIDE_SHARED_POLL_SECONDS)
                wakeup.clear()
        finally:
            done.set()
            future.result()
