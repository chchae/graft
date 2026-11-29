"""Serialize submissions and fence live Glide/Prime jobs using JobServer."""
import fcntl
import json
import re
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

TERMINAL = {'DONE', 'FAILED', 'CANCELED', 'STOPPED'}


class SubmissionBlocked(RuntimeError):
    pass


class JobStatusUnavailable(RuntimeError):
    """A native query failed; it proves neither completion nor absence."""


def native_error_message(exc):
    text = getattr(exc, 'stderr', None) or getattr(exc, 'stdout', None) or str(exc)
    if isinstance(text, bytes):
        text = text.decode(errors='replace')
    return ' '.join(text.split())[:1000]


def verify_submission_host(suite, host):
    """Read-only compatibility preflight before making a new native launch intent."""
    from graft.config import schrodinger_environment
    executable = str(Path(suite)/'jsc')
    result = subprocess.run([executable,'hosts','list','--verbose'], check=True,
                            capture_output=True,text=True,timeout=30,env=schrodinger_environment())
    names = {entry.split(':',1)[0] for entry in host.split()}
    headers = list(re.finditer(r'^  (\S+:\d+)\s*$',result.stdout,re.M))
    found = set()
    for index, header in enumerate(headers):
        body = result.stdout[header.end():headers[index+1].start() if index+1<len(headers) else len(result.stdout)]
        matching = {name for name in names if re.search(r'^\s+(?:Name:\s*)?'+re.escape(name)+r'\s*$',body,re.M)}
        if not matching:
            continue
        found.update(matching)
        server = header[1]
        info = subprocess.run([executable,'server-info',server],check=True,
                              capture_output=True,text=True,timeout=30,env=schrodinger_environment()).stdout
        versions = {key:tuple(map(int,value.split('.'))) for key,value in
                    re.findall(r'(Server|Client) API version:\s+v([0-9.]+)',info)}
        if set(versions) != {'Server','Client'}:
            raise SubmissionBlocked(f'Cannot verify native API compatibility for {server}; no job submitted')
        if versions['Client'] > versions['Server']:
            version = lambda key: '.'.join(map(str,versions[key]))
            raise SubmissionBlocked(f"Host {host}: JobServer {server} API {version('Server')} is older "
                                    f"than client API {version('Client')}; upgrade the server before new submissions")
    if found != names:
        raise SubmissionBlocked(f'Native hosts not available through registered JobServers: {sorted(names-found)}')


def job_details(suite, job_id, directory=None):
    from graft.config import schrodinger_environment
    try:
        result = subprocess.run([str(Path(suite) / 'jsc'), 'info', '--json', '--tree', job_id],
                                cwd=directory, check=True, capture_output=True, text=True, timeout=30,
                                env=schrodinger_environment())
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise JobStatusUnavailable(f'JobServer query for {job_id} unavailable: {native_error_message(exc)}') from exc
    if not all(isinstance(row,dict) for row in rows) or not any(row.get('jobId') == job_id for row in rows):
        raise JobStatusUnavailable(f'JobServer returned no valid parent {job_id}')
    return rows


def job_kind(job):
    name = job.get('jobName', '').lower()
    command = job.get('commandLine', '').lower()
    program = job.get('spec', {}).get('taskSpec', {}).get('programName', '').lower()
    if ('prime_gbsa' in name or 'mmgbsa' in name or 'prime_mmgbsa' in command
            or 'prime_gbsa' in program or 'mmgbsa' in program):
        return 'prime_gbsa'
    if name.startswith('glide') or '/glide ' in command or 'glide_wrap.py' in command or program == 'glide':
        return 'glide'
    return None


def _local_active_jobs(suite):
    from graft.config import schrodinger_environment
    result = subprocess.run([str(Path(suite) / 'jsc'), 'list', '--id-only'],
                            capture_output=True, text=True, timeout=30,env=schrodinger_environment())
    if getattr(result, 'returncode', 0):
        message = (result.stdout + result.stderr).strip()
        if result.returncode == 1 and message == 'No jobs matching your search criteria were found.':
            return []
        result.check_returncode()
    rows, inspected = {}, set()
    pending = list(dict.fromkeys(result.stdout.split()))
    with ThreadPoolExecutor(max_workers=4) as pool:
        width = 1
        while pending:
            selected = []
            while pending and len(selected) < width:
                identity = pending.pop(0)
                if identity not in inspected:
                    selected.append(pool.submit(job_details, suite, identity))
            for future in selected:
                for job in future.result():
                    inspected.add(job['jobId'])
                    if job.get('status') not in TERMINAL:
                        rows[job['jobId']] = job
            width = 4
    return list(rows.values())



def _md_registry():
    return Path.home() / '.cache' / 'graft' / 'md-remotes.json'


def register_md_remote(settings):
    # Same submission mutex as Glide/Prime. Registrations remain durable so a
    # controller crash cannot hide active or uncertain Slurm jobs.
    path = Path(tempfile.gettempdir()) / f'graft-schrodinger-submit-{os.getuid()}.lock'
    with path.open('a') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        registry = _md_registry()
        registry.parent.mkdir(parents=True,exist_ok=True)
        saved = json.loads(registry.read_text()) if registry.exists() else {}
        for remote in (settings, settings.get('local_compute')):
            if remote:
                saved[remote['ssh_host']+'|'+remote['suite']+'|'+remote['root']] = {
                    key:remote[key] for key in ('ssh_host','suite','helper','root')}
        from graft.md_gbsa_native import save
        save(registry,saved)



def unregister_md_remote(settings):
    path = Path(tempfile.gettempdir()) / f'graft-schrodinger-submit-{os.getuid()}.lock'
    with path.open('a') as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        registry = _md_registry()
        if registry.exists():
            saved=json.loads(registry.read_text())
            for remote in (settings, settings.get('local_compute')):
                if remote:
                    saved.pop(remote['ssh_host']+'|'+remote['suite']+'|'+remote['root'],None)
            from graft.md_gbsa_native import save
            save(registry,saved)

def local_glide_registry():
    return Path.home() / '.cache' / 'graft' / 'glide-local-clients.json'


def active_jobs(suite):
    from graft.glide_local import backend_settings
    backend = backend_settings(suite)
    rows = _local_active_jobs(backend['local_suite'] if backend else suite)
    clients = local_glide_registry()
    saved = json.loads(clients.read_text()) if clients.exists() else []
    if backend and str(Path(suite).resolve()) not in saved:
        saved.append(str(Path(suite).resolve()))
    inspected = set()
    for client in saved:
        remote = backend_settings(client)
        if remote is None:
            raise JobStatusUnavailable(f'Registered Prime Glide client missing: {client}; submissions withheld')
        identity = (remote['host'], remote['remote_suite'])
        if identity not in inspected:
            rows.extend(_local_active_jobs(client))
            inspected.add(identity)
    registry = _md_registry()
    if registry.exists():
        from graft.md_gbsa import remote_call, response, remote_jobs_batch
        groups = {}
        for settings in json.loads(registry.read_text()).values():
            runtime = 'modern' if Path(settings['helper']).name == 'native.py' else settings['suite']
            groups.setdefault((settings['ssh_host'], runtime), []).append(settings)
        for settings_group in groups.values():
            supported = {'native.py', 'md_gbsa_local_native.py', 'prime_gbsa_local_native.py'}
            if len(settings_group) > 1 and all(Path(s['helper']).name in supported for s in settings_group):
                results = remote_jobs_batch(settings_group)
            else:
                results = [response(remote_call(s, 'jobs', s['root'])) for s in settings_group]
            for settings, jobs in zip(settings_group, results):
                for job in jobs:
                    rows.append(dict(job,graft_md_remote=True,
                        graft_md_local_compute=settings['helper'].endswith('/md_gbsa_local_native.py'),
                        graft_prime_local_compute=settings['helper'].endswith('/prime_gbsa_local_native.py')))
    # Preserve qualifier flags when deduplicating: an unmanaged observation
    # must never become MD-owned merely because another client sees its JobId.
    unique = {}
    for row in rows:
        unique.setdefault(json.dumps(row, sort_keys=True), row)
    return list(unique.values())

def belongs_to_directory(job, directory):
    launch = job.get('spec', {}).get('launchParams', {}).get('launchDirectory')
    if launch:
        if Path(launch).resolve() == Path(directory).resolve():
            return True
        # Prime's shared mount can have a different canonical path (e.g.
        # /home1/prime_share -> /home/prime_share). Compare the pinned roots.
        from graft.glide_local import backend_settings
        registry = local_glide_registry()
        clients = json.loads(registry.read_text()) if registry.exists() else []
        for client in clients:
            backend = backend_settings(client)
            if backend and Path(launch).is_relative_to(backend['remote_root']):
                relative = Path(launch).relative_to(backend['remote_root'])
                if (Path(backend['shared_root']) / relative).resolve() == Path(directory).resolve():
                    return True
        return False
    return str(Path(directory).resolve()) + '/' in job.get('commandLine', '')


@contextmanager
def submission_guard(suite, stage, *, md_controller=False):
    # Shared across projects for this user, not held while calculations run.
    path = Path(tempfile.gettempdir()) / f'graft-schrodinger-submit-{os.getuid()}.lock'
    with path.open('a') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SubmissionBlocked('Another Schrödinger submission check is in progress') from exc
        try:
            opposite = 'glide' if stage == 'prime_gbsa' else 'prime_gbsa'
            try:
                jobs = active_jobs(suite)
            except Exception as exc:
                raise SubmissionBlocked(f'Cannot verify external jobs; submissions withheld: {exc}') from exc
            live = [j for j in jobs if job_kind(j) == opposite or
                    (stage == 'prime_gbsa' and not md_controller and
                     j.get('graft_md_remote') and job_kind(j) == 'prime_gbsa')]
            if live:
                uncertain = next((job for job in live if job.get('status') == 'UNCERTAIN'), None)
                if uncertain:
                    raise SubmissionBlocked(
                        f"{job_kind(uncertain)} completion remains uncertain: {uncertain['jobId']}; "
                        f"{uncertain.get('graft_status_error', 'saved launch requires reconciliation')}; "
                        f"journal={uncertain.get('graft_status_journal', 'unknown')}")
                raise SubmissionBlocked(f"{job_kind(live[0])} still active in JobServer: " +
                                        ', '.join(j['jobId'] for j in live))
            # Consumers may reuse this fresh snapshot while holding the mutex;
            # it must never be cached beyond the guarded submission.
            yield jobs
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
