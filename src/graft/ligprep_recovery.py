"""Durable LigPrep submission identity for crash/restart recovery."""
from graft.schrodinger_queries import decode_job_rows, job_tree_problem
import json
import re
import stat
import subprocess
import time
from pathlib import Path

from graft.stages._logging import command_display, detail, job_elapsed, format_elapsed, current_time


class LigPrepReconciliationPending(RuntimeError):
    """An existing launch cannot safely be repeated yet."""


def job_file(directory):
    return Path(directory) / 'ligprep_job.json'


def load_job(directory):
    path = job_file(directory)
    return json.loads(path.read_text()) if path.exists() else None


def _save(directory, record):
    from graft._job_record import save_job_record
    save_job_record(job_file(directory), record)


def _job_label(job_id):
    if re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', job_id, re.IGNORECASE):
        return job_id[:8]
    return job_id


def input_summary(command, compound_count):
    """Describe the requested split without guessing individual native sizes."""
    summary = f'{compound_count:,} original compounds'
    if '-NJOBS' in command:
        index = command.index('-NJOBS') + 1
        if index < len(command) and str(command[index]).isdigit() and (jobs := int(command[index])) > 0:
            summary += f', {jobs:,} requested subjobs, ~{compound_count/jobs:.1f} compounds/subjob'
    return summary


def prepare_new_calculation(suite, directory, compound_ids):
    """Clear old LigPrep artifacts only after verifying all saved/logged jobs ended."""
    from graft.schrodinger_guard import job_details, active_jobs, belongs_to_directory, TERMINAL
    directory = Path(directory)
    record = load_job(directory)
    if record is not None and set(record['compound_ids']) == set(compound_ids):
        return record  # The same submission still requires recovery/DB commit.
    if any(directory.iterdir()):
        try:
            live = active_jobs(suite)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            lines = str(exc).strip().splitlines()
            detail = lines[-1] if lines else type(exc).__name__
            raise LigPrepReconciliationPending(
                f'Cannot verify previous jobs; files retained for reconciliation: {detail}') from exc
        if any(belongs_to_directory(job, directory) for job in live):
            raise LigPrepReconciliationPending('Previous LigPrep job is still running; files retained for reconciliation.')
    job_ids = set()
    if record is not None:
        if not record.get('job_id'):
            raise RuntimeError('Uncertain LigPrep launch; files retained for reconciliation.')
        job_ids.add(record['job_id'])
    logs = list(directory.glob('*.log'))
    for log in logs:
        job_ids.update(re.findall(r'^JobId\s*:\s*(\S+)', log.read_text(errors='replace'),
                                 re.IGNORECASE | re.MULTILINE))
    if logs and not job_ids:
        raise RuntimeError('Legacy LigPrep logs have no JobId; files retained for reconciliation.')
    for job_id in job_ids:
        try:
            details = job_details(suite, job_id, directory)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            lines = str(exc).strip().splitlines()
            detail = lines[-1] if lines else type(exc).__name__
            raise LigPrepReconciliationPending(
                f'Cannot verify LigPrep job {job_id}; files retained for reconciliation: {detail}') from exc
        if any(job.get('status') not in TERMINAL for job in details):
            raise LigPrepReconciliationPending('Previous LigPrep job is still running; files retained for reconciliation.')
    if any(directory.iterdir()):
        archived = directory.with_name(f'{directory.name}.previous-{time.time_ns()}')
        directory.rename(archived)
        directory.mkdir()
        print(f'Cleared previous LigPrep files to {archived.name}; starting a fresh calculation.', flush=True)
    return None


def run_or_recover(command, directory, compound_ids, output, *, conditions=None):
    """Return False until verified native completion and output are available."""
    directory, output = Path(directory), Path(output)
    record = load_job(directory)
    elapsed = None
    if record is not None:
        if not record.get('job_id'):
            raise LigPrepReconciliationPending('Interrupted LigPrep launch without saved JobId; '
                               'reconcile ligprep_job.json with JobServer before resubmitting.')
        jsc = Path(record['command'][0]).parent / 'jsc'
        result = subprocess.run([str(jsc), 'info', '--tree', '--json', record['job_id']],
                                cwd=directory, check=True, capture_output=True, text=True)
        jobs = decode_job_rows(result.stdout)
        if job_tree_problem(jobs, record['job_id'], require_fields=True):
            raise LigPrepReconciliationPending('Incomplete LigPrep job tree; retain saved JobId for reconciliation.')
        parent = next(job for job in jobs if job['jobId'] == record['job_id'])
        status = parent['status']
        elapsed = job_elapsed(parent)
        if any(job.get('status') not in {'DONE', 'FAILED', 'CANCELED', 'STOPPED'} for job in jobs):
            summary = input_summary(record['command'], len(record['compound_ids']))
            print(f"LigPrep job {_job_label(record['job_id'])}: {status} ({summary}).", flush=True)
            return False
        subprocess.run([str(jsc), 'download', '--cwd', record['job_id']],
                       cwd=directory, check=True, capture_output=True, text=True)
        if status != 'DONE':
            job_file(directory).replace(Path(directory) / 'ligprep_job.failed.json')
            for log in directory.glob('*.log'):
                log.rename(log.with_suffix('.log.failed'))
            raise RuntimeError(f"LigPrep job {record['job_id']} ended with {status}")
    else:
        logs = list(directory.glob('*.log'))
        if logs:
            # Legacy -WAIT jobs may still be alive after a worker crash.
            for log in logs:
                match = re.search(r'^JobId\s*:\s*(\S+)', log.read_text(errors='replace'),
                                  re.IGNORECASE | re.MULTILINE)
                if match:
                    _save(directory, {'command': [str(value) for value in command],
                                      'compound_ids': list(compound_ids), 'job_id': match.group(1)})
                    return run_or_recover(command, directory, compound_ids, output)
            raise RuntimeError('Legacy LigPrep logs have no JobId; reconcile existing job before resubmitting.')
        command = [str(value) for value in command]
        record = {'command': command, 'compound_ids': list(compound_ids), 'job_id': None,
                  'submitted_at': time.time()}
        _save(directory, record)  # Write before launching, including uncertain launches.
        output.unlink(missing_ok=True)
        if conditions:
            print(conditions, flush=True)
        summary = input_summary(command, len(compound_ids))
        print(f'LigPrep submitting to {command[command.index("-HOST")+1]} ({summary}).'
              if '-HOST' in command else f'LigPrep submitting ({summary}).', flush=True)
        detail('$', command_display(command), flush=True)
        from graft.config import schrodinger_environment
        client_log = directory/'ligprep-client.out'
        with client_log.open('w') as log, subprocess.Popen(command, cwd=directory, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, bufsize=1,
                              env=schrodinger_environment()) as proc:
            for line in proc.stdout:
                log.write(line)
                detail(line, end='', flush=True)
                match = re.search(r'^JobId:\s*(\S+)', line, re.IGNORECASE)
                if match:
                    record['job_id'] = match.group(1)
                    _save(directory, record)
            code = proc.wait()
        if not record['job_id']:
            raise LigPrepReconciliationPending(f'LigPrep launch returned without a saved JobId; '
                                               f'see {client_log} before retrying.')
        # Submission exit (even zero) and local output never establish completion.
        # The next independently supervised worker verifies the saved native tree.
        message = f"LigPrep job {_job_label(record['job_id'])}: submitted"
        if code:
            message += f' (client exit={code}; see {client_log})'
        print(message+'.', flush=True)
        return False
    try:
        output_info = output.stat()
    except FileNotFoundError:
        output_info = None
    if output_info is None or not stat.S_ISREG(output_info.st_mode) or not output_info.st_size:
        print(f"LigPrep job {_job_label(record['job_id'])}: {status}; waiting for nonempty output {output.name}.",
              flush=True)
        return False
    if elapsed is None and record.get('submitted_at') is not None:
        elapsed = time.time() - record['submitted_at']
    if elapsed is not None:
        print(f'LigPrep calculation completed; elapsed={format_elapsed(elapsed)}; '
              f'current_time={current_time()}.', flush=True)
    return True  # Retain record until the stage commits its compound states.
