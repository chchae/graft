"""Track native Glide identity; cached output never proves a live job finished."""
import json
import hashlib
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from graft.stages._logging import detail
from graft.glide_timing import record as record_timing

from graft.schrodinger_guard import (active_jobs, belongs_to_directory,
    job_details, job_kind, submission_guard, TERMINAL, JobStatusUnavailable, native_error_message)


class GlideResultsPending(RuntimeError):
    """Native work/result merging is unresolved; no scientific import is allowed."""


def record_file(directory):
    return Path(directory) / 'glide_job.json'


def load_record(directory):
    path = record_file(directory)
    return json.loads(path.read_text()) if path.exists() else None


def supervisor_completion_reason(directory: Path, args, *, queries) -> str | None:
    """Inspect saved/native evidence without claiming, collecting or submitting.

    The supervisor supplies its query binding and retains exception reporting.
    Resolve args.schrodinger only when a native query is needed: local recovery
    evidence and completed cleanup receipts must short-circuit first.
    """
    from graft.glide_local_cleanup import pending_cleanup, cleanup_completed
    if pending_cleanup(directory):
        return 'Prime Glide results/shared cleanup still require recovery'
    if cleanup_completed(directory):
        return None
    # Capture both bindings once, matching the former driver's local import.
    record_loader, timeout_checker = load_record, has_timeouts
    for record_path in directory.glob('*/glide_job.json'):
        record = record_loader(record_path.parent)
        if not record.get('job_id'):
            return 'Glide launch identity remains uncertain'
        if timeout_checker(record) and not record.get('timeout_results_imported'):
            return f"Glide timeout results require recovery: {record['job_id']}"
        if not record.get('downloaded'):
            details = queries.job_details(args.schrodinger, record['job_id'])
            if any(job.get('status') not in queries.TERMINAL for job in details):
                return f"saved Glide job still active: {record['job_id']}"
    jobs = queries.active_jobs(args.schrodinger)
    directory = directory.resolve()
    for job in jobs:
        launch = job.get('spec', {}).get('launchParams', {}).get('launchDirectory')
        belongs = (launch and Path(launch).resolve().is_relative_to(directory)) or (
            str(directory) + '/' in job.get('commandLine', '')
        )
        if belongs:
            return f"external job still active: {job['jobId']}"
    return None


def output_paths(directory):
    """Follow the saved input basename; retain legacy and lost-record recovery."""
    directory = Path(directory)
    saved = load_record(directory) or {}
    command = saved.get('command', [])
    if len(command) > 1 and Path(command[1]).suffix == '.in':
        basename = Path(command[1]).stem
    elif saved.get('job_name'):
        basename = saved['job_name']
        if Path(basename).name != basename:
            raise RuntimeError('Invalid recovered Glide job name')
    else:
        reference = re.fullmatch(r'ref_(\d+)', directory.name)
        # A legacy log must still be reconciled, even if new inputs were prepared.
        candidates = (['glide', f'glide_ref_{int(reference[1]):02d}',
                       f'glide_{int(reference[1]):02d}'] if reference else ['glide'])
        basename = next((name for name in candidates if (directory/f'{name}.log').exists()), 'glide')
    return directory/f'{basename}.log', directory/f'{basename}_lib.maegz'


def save_record(directory, record):
    from graft._job_record import save_job_record
    save_job_record(record_file(directory), record)


def discard_terminal_results(directory):
    """Caller has verified termination; retain JobId evidence and clear old results."""
    directory = Path(directory)
    if record_file(directory).exists():
        record_file(directory).replace(directory / f'glide_job.previous-{time.time_ns()}.json')
    for pattern in ('glide*.log', '*_lib.maegz', 'best_poses.maegz', 'docking_scores.tsv'):
        for path in directory.glob(pattern):
            if path.is_file():
                path.unlink()
    print(f'Removed previous Glide results in {directory.name}; starting a fresh calculation.', flush=True)


def _native_recovery_command(command, directory, timeout):
    """Distinguish an unavailable native RPC from local persistence failures."""
    try:
        return subprocess.run(command, cwd=directory, check=True,
                              capture_output=True, text=True, timeout=timeout)
    except (subprocess.SubprocessError, OSError) as exc:
        raise JobStatusUnavailable(f'Glide jsc {command[1]} unavailable: {native_error_message(exc)}') from exc


def _enforce_tree_timeout(suite, directory, record, timeout_seconds, *,
                          jobs=None, compound_count=None, job_label=None):
    """Stop a timed-out native tree; retain claims until every job terminates."""
    if not record or not record.get('job_id'):
        return None
    if timeout_seconds <= 0 and not record.get('timeout_requested_at'):
        return None
    jobs = job_details(suite, record['job_id'], directory) if jobs is None else jobs
    parent = next(j for j in jobs if j['jobId'] == record['job_id'])
    running = [j['jobId'] for j in jobs if j.get('status') not in TERMINAL]
    if not running:
        return 'STOPPED' if record.get('timeout_requested_at') else None
    started = parent.get('timeStarted')
    try:
        started = datetime.fromisoformat(started.replace('Z', '+00:00')).timestamp() if started else record.get('submitted_at')
    except (ValueError, TypeError):
        started = record.get('submitted_at')
    now = time.time()
    if not record.get('timeout_requested_at'):
        if started is None or now - started < timeout_seconds:
            return None
        # Persist intent before stopping; collect partial results only after
        # the native parent and every child have terminated.
        record['timeout_requested_at'] = now
        record['timeout_seconds'] = timeout_seconds
        save_record(directory, record)
    if now - record.get('timeout_stop_sent_at', 0) >= 30:
        # Include live children even if their parent has already terminated.
        _native_recovery_command([str(Path(suite) / 'jsc'), 'stop', *running], directory, 30)
        record['timeout_stop_sent_at'] = now
        save_record(directory, record)
        from graft.stages._formatters import glide_timeout_message
        print(glide_timeout_message(job_label or record['job_id'], record['timeout_seconds'],
                                    compound_count=compound_count), flush=True)
    return 'RUNNING'


def has_timeouts(record):
    return bool(record and (record.get('timeout_requested_at') or record.get('subjob_timeouts')))


def _started_at(job):
    try:
        value = datetime.fromisoformat(job['timeStarted'].replace('Z', '+00:00'))
        return value.timestamp() if value.tzinfo is not None else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def enforce_timeout(suite, directory, record, timeout_seconds, *,
                    jobs=None, compound_count=None, job_label=None):
    """Stop only overrun computing children, allowing their parent to merge.

    Older durable whole-tree stop intents retain their original reconciliation.
    A serial job with no driver/children is itself the scientific calculation.
    """
    if not record or not record.get('job_id'):
        return None
    if record.get('timeout_requested_at'):
        return _enforce_tree_timeout(suite, directory, record, timeout_seconds,
                                     jobs=jobs, compound_count=compound_count, job_label=job_label)
    intents = record.get('subjob_timeouts', {})
    if timeout_seconds <= 0 and not intents:
        return None
    jobs = job_details(suite, record['job_id'], directory) if jobs is None else jobs
    parent = next(j for j in jobs if j['jobId'] == record['job_id'])
    children = [j for j in jobs if j['jobId'] != record['job_id']]
    if not children and not intents:
        command = record.get('command', [])
        native = parent.get('spec', {}).get('taskSpec', {}).get('commandLineArguments', [])
        driver = any(Path(str(arg)).name == 'glide_driver.py' for arg in native)
        if '-NJOBS' in command:
            driver = driver or int(command[command.index('-NJOBS')+1]) > 1
        started = _started_at(parent)
        if (driver or parent.get('status') != 'RUNNING' or started is None or
                timeout_seconds <= 0 or time.time()-started < timeout_seconds):
            return None
        return _enforce_tree_timeout(suite, directory, record, timeout_seconds,
                                     jobs=jobs, compound_count=compound_count, job_label=job_label)

    now = time.time()
    limit = record.get('timeout_seconds', timeout_seconds)
    ancestors = {j.get('parentJobId') for j in jobs if j.get('parentJobId')}
    changed = False
    for child in children:
        identity = child['jobId']
        # No timer for queued, unknown, or intermediate driver jobs. A retry
        # has a new native identity and must prove its own actual start time.
        if (identity in intents or identity in ancestors or child.get('status') != 'RUNNING' or
                timeout_seconds <= 0):
            continue
        started = _started_at(child)
        if started is None or now-started < limit:
            continue
        name = child.get('jobName')
        if not name or Path(name).name != name:
            raise RuntimeError('Cannot identify overrun Glide child for result exclusion')
        intents[identity] = dict(job_name=name, started_at=started, requested_at=now,
                                 timeout_seconds=limit)
        changed = True
    if changed:
        record['subjob_timeouts'] = intents
        record['timeout_seconds'] = limit
        save_record(directory, record)  # Durable exclusion before any native stop.
    running = {j['jobId'] for j in children if j.get('status') == 'RUNNING'}
    stop = [identity for identity, intent in intents.items() if identity in running and
            now-intent.get('stop_sent_at', 0) >= 30]
    if stop:
        _native_recovery_command([str(Path(suite)/'jsc'), 'stop', *stop], directory, 30)
        for identity in stop:
            intents[identity]['stop_sent_at'] = now
        save_record(directory, record)
        print(f"Glide {record['job_id']}: {limit}s subjob timeout; stop requested for "
              f"{len(stop)} child job(s); parent retained to merge completed results.", flush=True)
    return 'RUNNING' if any(j.get('status') not in TERMINAL for j in jobs) and intents else None


def group_status(suite, directory, log_file, output_file, live=None, timeout_seconds=0, *,
                 jobs=None, compound_count=None, job_label=None):
    """Return a native status, UNKNOWN, or None for an unsubmitted group."""
    try:
        return _group_status(suite, directory, log_file, output_file, live, timeout_seconds,
                             jobs=jobs, compound_count=compound_count, job_label=job_label)
    except (JobStatusUnavailable, subprocess.SubprocessError) as exc:
        print(f'[WARNING] Glide {Path(directory).name}: native status/recovery unavailable; '
              f'keeping UNKNOWN for retry: {native_error_message(exc)}', flush=True)
        return 'UNKNOWN'


def _group_status(suite, directory, log_file, output_file, live=None, timeout_seconds=0, *,
                  jobs=None, compound_count=None, job_label=None):
    directory = Path(directory)
    live = active_jobs(suite) if live is None else live
    matches = [j for j in live if job_kind(j) == 'glide' and
               belongs_to_directory(j, directory)]
    record = load_record(directory)
    if jobs is not None and (not record or not record.get('job_id') or
                            not any(j.get('jobId') == record['job_id'] for j in jobs)):
        raise JobStatusUnavailable('Native snapshot does not match the saved Glide parent')
    if matches:
        parents = [j for j in matches if not j.get('parentJobId')]
        if parents:
            # Recover a legacy/duplicate launch even if the local log is older.
            parent = max(parents, key=lambda j: j.get('timeCreated', ''))
            if record is None or record.get('job_id') and record['job_id'] != parent['jobId']:
                record = {'job_id': parent['jobId'], 'job_name': parent.get('jobName'),
                          'recovered': True, 'downloaded': False}
                save_record(directory, record)
        if record and record.get('job_id') and (timeout_seconds > 0 or has_timeouts(record)):
            jobs = job_details(suite, record['job_id'], directory)
        timeout_status = enforce_timeout(suite, directory, record, timeout_seconds,
                                         jobs=jobs, compound_count=compound_count, job_label=job_label)
        if timeout_status is not None and timeout_status != 'STOPPED':
            return timeout_status
        if timeout_status != 'STOPPED':
            return 'RUNNING'
    if record is None and log_file.exists():
        match = re.search(r'^JobId\s*:\s*(\S+)', log_file.read_text(errors='replace'), re.MULTILINE)
        if match:
            record = {'job_id': match.group(1), 'job_name': log_file.stem,
                      'recovered': True, 'downloaded': False}
            save_record(directory, record)
    if record is not None:
        if not record.get('job_id'):
            return 'UNKNOWN'  # Never repeat an uncertain launch.
        jobs = job_details(suite, record['job_id'], directory) if jobs is None else jobs
        timeout_status = enforce_timeout(suite, directory, record, timeout_seconds,
                                         jobs=jobs, compound_count=compound_count, job_label=job_label)
        if timeout_status is not None:
            return timeout_status
        if any(j.get('status') not in TERMINAL for j in jobs):
            return 'RUNNING'
        parent = next(j for j in jobs if j['jobId'] == record['job_id'])
        if parent['status'] == 'DONE' and not record.get('downloaded'):
            _native_recovery_command([str(Path(suite) / 'jsc'), 'download', '--cwd', record['job_id']], directory, 60)
            record['downloaded'] = True
            save_record(directory, record)
        return parent['status']
    # A result file without a submission identity cannot satisfy new work.
    if log_file.exists():
        return 'UNKNOWN'
    return None


def timeout_pose_files(suite, directory):
    """Download a stopped tree into fresh JobId-scoped directories.

    Never accept the group's potentially stale cached output as evidence.
    Download failures retain the durable recovery intent for the next pass.
    """
    directory = Path(directory)
    record = load_record(directory)
    if not record or not record.get('job_id') or not record.get('timeout_requested_at'):
        raise RuntimeError('Partial Glide recovery requires a saved timeout JobId')
    jobs = job_details(suite, record['job_id'], directory)
    if any(job.get('status') not in TERMINAL for job in jobs):
        raise RuntimeError('Partial Glide recovery waits for all parent/child jobs to terminate')
    if not any(job.get('jobId') == record['job_id'] for job in jobs):
        raise RuntimeError('Partial Glide recovery cannot verify its native parent')
    downloaded = set(record.get('timeout_downloaded_ids', []))
    files = []
    for job in jobs:
        identity = job['jobId']
        if not identity or Path(identity).name != identity or identity in {'.', '..'}:
            raise RuntimeError('Invalid native Glide output identity')
        folder = directory / 'timeout-results' / identity
        if (directory / 'timeout-results').is_symlink() or not folder.resolve().is_relative_to(directory.resolve()):
            raise RuntimeError('Glide timeout output directory points outside its group')
        folder.mkdir(parents=True, exist_ok=True)
        if folder.is_symlink():
            raise RuntimeError('Glide timeout output directory is a symlink')
        if identity not in downloaded:
            _native_recovery_command([str(Path(suite) / 'jsc'), 'download', '--cwd', identity], folder, 60)
            downloaded.add(identity)
            record['timeout_downloaded_ids'] = sorted(downloaded)
            save_record(directory, record)
        for path in sorted(folder.rglob('*.maegz')):
            if path.name.endswith(('_lib.maegz', '_pv.maegz')):
                if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
                    raise RuntimeError('Glide timeout output points outside its native directory')
                if path.is_file() and path.stat().st_size:
                    files.append(path)
    record['timeout_sources'] = [dict(path=str(path.relative_to(directory)),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest()) for path in files]
    record['timeout_native_status'] = next(job['status'] for job in jobs if job['jobId'] == record['job_id'])
    record['downloaded'] = True
    save_record(directory, record)
    return files


def submit(suite, command, directory):
    with submission_guard(suite, 'glide') as live:
        return _submit_guarded(suite, command, directory, live)


@contextmanager
def submission_batch(suite, *, additional_suites=()):
    """Keep the cross-project fence locked for a finite admission wave.

    Never export/cache a native snapshot beyond this context. Every native
    intent and returned JobId is persisted before the next launch in the wave.
    """
    with submission_guard(suite, 'glide') as live:
        valid = True
        allowed = {Path(item).resolve() for item in (suite, *additional_suites)}
        def launch(requested_suite, command, directory):
            if not valid or Path(requested_suite).resolve() not in allowed:
                raise RuntimeError('Expired or mismatched Glide submission fence')
            return _submit_guarded(requested_suite, command, directory, live)
        try:
            yield live, launch
        finally:
            valid = False


def _submit_guarded(suite, command, directory, live):
    directory = Path(directory)
    started = time.monotonic()
    # Recheck under the same submission mutex as prime_gbsa.
    # Reuse the guard's fresh query under this lock, not a second full
    # native/remote scan or a snapshot from a previous submission.
    if any(job_kind(j) == 'glide' and belongs_to_directory(j, directory) for j in live):
        raise RuntimeError('Glide group already has a live external job; recover it instead')
    existing = load_record(directory)
    if existing and not existing.get('job_id'):
        raise RuntimeError('Glide launch has no saved JobId; reconcile before resubmission')
    if existing:
        if any(j.get('status') not in TERMINAL for j in job_details(suite, existing['job_id'], directory)):
            raise RuntimeError('Glide group saved job still running')
    archive = directory / f'previous-{time.time_ns()}'
    old = [path for path in directory.glob('glide*')
           if path.name != Path(command[1]).name]
    old += [path for name in ('best_poses.maegz', 'docking_scores.tsv', 'glide_launch.log')
            if (path := directory / name).exists()]
    if old:
        archive.mkdir()
        for path in old:
            path.replace(archive / path.name)
    record = {'command': [str(x) for x in command], 'job_id': None,
              'submitted_at': time.time(), 'downloaded': False}
    save_record(directory, record)
    verified = time.monotonic()
    from graft.config import schrodinger_environment
    result = subprocess.run(record['command'], cwd=directory, check=True,
                            capture_output=True, text=True, env=schrodinger_environment())
    with (directory / 'glide_launch.log').open('a') as log:
        log.write(result.stdout)
        log.write(result.stderr or '')
    detail(result.stdout, end='', flush=True)
    if result.stderr:
        detail(result.stderr, end='', flush=True)
    match = re.search(r'^JobId:\s*(\S+)', result.stdout, re.MULTILINE | re.IGNORECASE)
    if not match:
        raise RuntimeError('Glide submission returned no JobId; reconcile before retrying')
    record['job_id'] = match.group(1)
    save_record(directory, record)
    launched = time.monotonic()
    record_timing(directory, 'safety_recovery', verified-started)
    record_timing(directory, 'native_launch', launched-verified)
    print(f'Glide timing: {directory.name} safety/recovery={verified-started:.2f}s, '
          f'native launch={launched-verified:.2f}s.', flush=True)
    live.append(dict(jobId=record['job_id'], jobName='glide_shared_batch', status='RUNNING',
                     spec=dict(launchParams=dict(launchDirectory=str(directory.resolve())))))
    return record['job_id']


def amber_upstream_reason(args, iteration):
    """Retain Amber's saved-Glide checks, including its download short circuit."""
    from graft.paths import stage_directory
    from graft import schrodinger_guard as guard
    for path in (stage_directory(args.output, iteration, 'glide')).glob('*/glide_job.json'):
        record = load_record(path.parent)
        if record.get('downloaded'):
            continue
        if not record.get('job_id'):
            return 'saved Glide submission identity uncertain.'
        details = guard.job_details(args.schrodinger, record['job_id'])
        if not details or any(job.get('status') not in guard.TERMINAL for job in details):
            return f'saved Glide parent/children still active: {record["job_id"]}'
    return None
