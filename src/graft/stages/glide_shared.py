"""One SQLite work pool across references; native JobControl owns calculations.

No pickle restart can reset live native jobs. The single collector publishes
poses while the submitter fills a bounded, cross-project-fenced admission wave.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from datetime import datetime
from pathlib import Path
from threading import Event
import subprocess
import time

from graft import _core as c, database
from graft.config import (GLIDE_SHARED_CPU_RESERVATION, GLIDE_SHARED_TARGET_SECONDS,
                          GLIDE_SHARED_MIN_COMPOUNDS, GLIDE_SHARED_BATCH_MULTIPLIER,
                          GLIDE_SHARED_QUERY_WORKERS, GLIDE_SHARED_PREPARE_WORKERS,
                          GLIDE_SHARED_ADMISSION_WAVE, GLIDE_SHARED_POLL_SECONDS,
                          GLIDE_SLURM_MEMORY_MB, GLIDE_LICENSE_RETRY_DELAY_SECONDS,
                          schrodinger_job_options)
from graft.glide_capacity import license_capacity
from graft.glide_license_inputs import license_exhausted, license_failure_inputs
from graft.glide_recovery import (load_record, save_record, output_paths, group_status,
                                  submission_batch, has_timeouts, timeout_pose_files)
from graft.schrodinger_guard import TERMINAL, SubmissionBlocked, JobStatusUnavailable, job_details
from graft.stages import glide_license_retry as retry
from graft.stages._logging import work_started


def enroll(args, iteration, entries, inputs, default_batch):
    baseline = database.glide_observed_batch_size(args.db_path, iteration, default_batch, GLIDE_SHARED_TARGET_SECONDS)
    target = baseline * GLIDE_SHARED_BATCH_MULTIPLIER
    print(f'Glide shared queue: adaptive target {target} prepared states/batch; '
          f'{GLIDE_SHARED_BATCH_MULTIPLIER}x baseline {baseline}; '
          f'minimum {GLIDE_SHARED_MIN_COMPOUNDS} compounds/batch within each reference '
          '(smaller references stay together); complete compound state sets stay together.', flush=True)
    for job, ligands in entries:
        folder = job['group_dir']
        if load_record(folder):
            raise RuntimeError('Cannot convert an existing native Glide parent to shared tasks')
        result = retry._helper(args, folder, dict(action='ordinary_plan', input=str(inputs[job['reference_id']].resolve()),
             ligands=str(ligands.resolve()), ids=[r[0] for r in job['compounds']], batch_size=target,
             min_compounds=GLIDE_SHARED_MIN_COMPOUNDS))
        database.freeze_glide_shared_plan(args.db_path, iteration, job['reference_id'], result['source'],
                                          result['tasks'], result['missing'])


def attempt_directory(root, task):
    # Retain paths of previously enrolled license retries, including uncertain
    # intents saved before the shared scheduler was installed.
    return root/'license-retries'/f"task_{task['id']}"/f"attempt_{task['attempts']}"


def _runtime(args, iteration, task, folder, rows=None):
    record = load_record(folder)
    rows = job_details(args.schrodinger, record['job_id'], folder) if rows is None else rows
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
            record = load_record(folder)
            if not record or not record.get('job_id'):
                continue  # Claims and uncertain launch intents keep their reservation.
            future = pool.submit(copy_context().run, job_details, args.schrodinger, record['job_id'], folder)
            futures[future] = task, folder, record
        for future in as_completed(futures):
            task, folder, record = futures[future]
            try:
                rows = future.result()
            except (JobStatusUnavailable, subprocess.SubprocessError) as exc:
                print(f'Glide shared status unavailable for task {task["id"]}; reservation retained: {exc}', flush=True)
                continue
            if rows and all(row.get('status') in TERMINAL for row in rows):
                database.record_glide_native_terminal(args.db_path, task, record['job_id'], rows)
                if wakeup is not None:
                    wakeup.set()
            probes.append((task, folder, rows))
    # Only this collector publishes scores/poses. Native queries above may
    # release CPU capacity, but never mark scientific work complete.
    for task, folder, rows in probes:
        log, output = output_paths(folder)
        status = group_status(args.schrodinger, folder, log, output, [],
                              timeout_seconds=getattr(args, 'glide_job_timeout', 1800), jobs=rows)
        if status not in TERMINAL:
            continue
        record = load_record(folder)
        if not record.get('downloaded'):
            subprocess.run([str(args.schrodinger/'jsc'), 'download', '--cwd', record['job_id']], cwd=folder,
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
            sources = timeout_pose_files(args.schrodinger, folder) if has_timeouts(record) else None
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
    explicit = schrodinger_job_options(host, getattr(args, 'glide_cpus', None))[1]
    hosts = {}
    for entry in explicit.split():
        name, colon, n = entry.rpartition(':')
        if not colon or not n.isdigit() or int(n) < 1:
            raise RuntimeError('Shared Glide requires an explicit CPU budget')
        hosts[name] = hosts.get(name, 0)+int(n)
    for path in root.glob('ref_*/glide_job.json'):
        record = load_record(path.parent)
        if not record or not record.get('job_id'):
            return {}
        if record.get('downloaded') and (not has_timeouts(record) or record.get('timeout_results_imported')):
            continue
        rows = job_details(args.schrodinger, record['job_id'], path.parent)
        if all(row['status'] in TERMINAL for row in rows):
            continue
        command = record.get('command', [])
        if '-HOST' not in command:
            return {}
        for entry in command[command.index('-HOST')+1].split():
            name, colon, n = entry.rpartition(':')
            if not colon or not n.isdigit() or name not in hosts:
                return {}
            hosts[name] -= int(n)
    return hosts if all(n >= 0 for n in hosts.values()) else {}


def _admit(args, iteration, root, future, capacity_hint):
    if future.done():
        future.result()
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
    started = time.monotonic()
    try:
        with submission_batch(args.schrodinger) as (_, launch):
            checked = time.monotonic()
            try:
                inventory = license_capacity(args.schrodinger)
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                print(f'Glide shared admission waiting: cannot verify licenses: {exc}', flush=True)
                return
            hosts = _cpu_capacity(args, root)
            capacity = min(sum(hosts.values())//GLIDE_SHARED_CPU_RESERVATION, inventory['total'])
            capacity_hint[:] = [capacity, time.monotonic()]
            released = database.glide_terminal_reservations(args.db_path, iteration)
            running = database.glide_license_retries(args.db_path, iteration, state='running')
            active, unlaunched = [], []
            for task in running:
                record = load_record(attempt_directory(root, task))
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
                if host not in hosts:
                    return
                hosts[host] -= GLIDE_SHARED_CPU_RESERVATION
            free = min(max(0, capacity-len(active))+len(unlaunched), inventory['available'],
                       GLIDE_SHARED_ADMISSION_WAVE)
            print(f'Glide shared pool: active={len(active)}, collecting={len(released)}, '
                  f'capacity={capacity}, license_free={inventory["available"]}, '
                  f'new_admissions<={free}, guard={checked-started:.2f}s.', flush=True)
            if inventory['available'] == 0:
                print(f'Glide shared pool: waiting for free licenses; '
                      f'recheck in {getattr(args, "poll_interval", 30)}s.', flush=True)
                return
            claimed = []
            for _ in range(free):
                if unlaunched:
                    task = unlaunched.pop(0)
                else:
                    tid = database.claim_glide_license_retry(args.db_path, iteration, time.time(),
                                                            max_running=capacity, computing_only=True)
                    if tid is None:
                        break
                    task = database.glide_license_retries(args.db_path, iteration, task_id=tid)[0]
                host = next((h for h, n in hosts.items() if n >= GLIDE_SHARED_CPU_RESERVATION), None)
                if host is None:
                    break  # The durable unlaunched claim is recovered on the next pass.
                folder = attempt_directory(root, task)
                folder.mkdir(parents=True, exist_ok=True)
                claimed.append((task, folder, host))
                hosts[host] -= GLIDE_SHARED_CPU_RESERVATION
            with ThreadPoolExecutor(max_workers=GLIDE_SHARED_PREPARE_WORKERS) as inputs:
                prepared = []
                for task, folder, host in claimed:
                    request = dict(action='prepare', payload=task['payload'], output=str(folder.resolve()))
                    prepared.append(inputs.submit(copy_context().run, retry._helper, args, folder, request))
                try:
                    for (task, folder, host), preparation in zip(claimed, prepared):
                        if future.done():
                            future.result()
                        result = preparation.result()
                        if future.done():
                            future.result()
                        work_started(f'Glide shared pool: submitting task {task["id"]}, '
                                     f'reference {task["reference_id"]}, '
                                     f'compounds={len(set(task["payload"]["ids"]))}.')
                        c.submit_glide(args.schrodinger, Path(result['input']), folder, host+':1',
                            memory_mb=GLIDE_SLURM_MEMORY_MB if getattr(args, 'use_slurm', False) else None,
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
