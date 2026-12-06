"""One read-only query session for registered runs on a remote submission host.

No scientific helpers or run directories are executed or modified. Caches live
only for this invocation inside the caller's submission fence.
"""
from concurrent.futures import Future, ThreadPoolExecutor
import getpass
import json
from pathlib import Path
import re
import subprocess
import threading

TERMINAL = {'DONE', 'FAILED', 'STOPPED', 'CANCELED'}
LEGACY = r'[A-Za-z0-9_.-]+-[0-9]+-[0-9a-fA-F]{8}'


def decode_job_rows(text):
    """Decode nonblank native JSON lines; leave evidence policy to the caller."""
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def parent_present(rows, identity):
    return any(row.get('jobId') == identity for row in rows)


def job_tree_problem(rows, identity, *, require_fields=False):
    """Classify incomplete modern tree evidence using the caller's old policy."""
    if (require_fields and not rows) or not all(
            isinstance(row, dict) and (not require_fields or
                row.get('jobId') and row.get('status')) for row in rows):
        return 'invalid'
    if not parent_present(rows, identity):
        return 'parent'
    return None


class LegacyJobRecordMissing(RuntimeError):
    """A saved native identity has lost its legacy DB record, not its ownership."""

    def __init__(self, identity):
        self.identity = identity
        super().__init__(f'Legacy JobControl record missing: {identity}; completion remains uncertain')


class Query:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.scopes, self.trees, self.globals = {}, {}, {}
        self.lock = threading.Lock()

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def scope(self, suite):
        suite = str(Path(suite).resolve())
        if suite not in self.scopes:
            result = subprocess.run([suite+'/jsc', 'hosts', 'list', '--verbose'],
                                    check=True, capture_output=True, text=True, timeout=30)
            servers = tuple(sorted(set(re.findall(r'^  (\S+:\d+)\s*$', result.stdout, re.M))))
            # Without an endpoint identity, never share trees across clients.
            self.scopes[suite] = (getpass.getuser(), servers or (suite,))
        return self.scopes[suite]

    def _tree(self, suite, identity):
        if re.fullmatch(LEGACY, identity):
            from schrodinger.job import jobcontrol
            rows, seen = [], set()
            def visit(jid, parent=''):
                if jid in seen:
                    raise RuntimeError('Repeated legacy job identity')
                seen.add(jid)
                try:
                    job = jobcontrol.Job(jid)
                except RuntimeError as exc:
                    message = str(exc)
                    if message.startswith('MMJOB:') and 'No such file or directory in opening file ' in message:
                        raise LegacyJobRecordMissing(jid) from exc
                    raise
                if job.JobId != jid or parent and job.ParentJobId not in ('', None, parent):
                    raise RuntimeError('Legacy job identity mismatch')
                complete = job.isComplete() and job.Status == 'completed'
                rows.append(dict(jobId=jid, parentJobId=parent,
                    status=('DONE' if job.ExitStatus == 'finished' else 'FAILED') if complete else 'RUNNING',
                    jobName=job.Name, commandLine=job.Commandline, jobHost=job.JobHost,
                    spec=dict(launchParams=dict(launchDirectory=job.Dir))))
                for child in job.SubJobs:
                    visit(child, jid)
            visit(identity)
            return rows
        result = subprocess.run([str(Path(suite)/'jsc'), 'info', '--json', '--tree', identity],
                                check=True, capture_output=True, text=True, timeout=30)
        rows = decode_job_rows(result.stdout)
        problem = job_tree_problem(rows, identity, require_fields=True)
        if problem == 'invalid':
            raise RuntimeError('Invalid native job tree')
        if problem == 'parent':
            raise RuntimeError('Native parent missing from complete tree')
        return rows

    def tree(self, suite, identity):
        # Legacy JobControl uses the Python installation's own local database;
        # never merge its IDs with a modern JobServer or another installation.
        namespace = ('legacy', str(Path(suite).resolve())) if re.fullmatch(LEGACY, identity) else self.scope(suite)
        key = namespace, identity
        with self.lock:
            if key not in self.trees:
                if re.fullmatch(LEGACY, identity):
                    # The installed legacy Python database API is not assumed
                    # thread-safe. Modern CLI queries use independent processes.
                    future = Future()
                    try:
                        future.set_result(self._tree(suite, identity))
                    except Exception as exc:
                        future.set_exception(exc)
                    self.trees[key] = future
                else:
                    self.trees[key] = self.pool.submit(self._tree, suite, identity)
            return self.trees[key]

    def active(self, suite, legacy):
        key = str(Path(suite).resolve()), legacy
        if key not in self.globals:
            result = subprocess.run([str(Path(suite)/'jsc'), 'list', '--id-only'],
                                    capture_output=True, text=True, timeout=30)
            if result.returncode:
                if result.returncode != 1 or (result.stdout+result.stderr).strip() != 'No jobs matching your search criteria were found.':
                    result.check_returncode()
            identities = set(result.stdout.split()) if not result.returncode else set()
            if legacy:
                listing = subprocess.run([str(Path(suite)/'jobcontrol'), '-list', '-children', 'active'],
                                         check=True, capture_output=True, text=True, timeout=30)
                found = set(re.findall(r'(?<![A-Za-z0-9_.-])('+LEGACY+r')(?![A-Za-z0-9_.-])', listing.stdout))
                if not found and listing.stdout.strip() not in (
                        '', '** no active jobs were found **', '** no matching jobs were found **',
                        "** no jobs were found that match 'active' **"):
                    raise RuntimeError('Unrecognized legacy active-job listing')
                identities.update(found)
            rows, inspected = {}, set()
            pending = sorted(identities)
            width = 1
            while pending:
                selected = []
                while pending and len(selected) < width:
                    identity = pending.pop(0)
                    if identity not in inspected:
                        selected.append(self.tree(suite, identity))
                for future in selected:
                    for row in future.result():
                        inspected.add(row['jobId'])
                        if row['status'] not in TERMINAL:
                            rows[row['jobId']] = row
                width = 4
            self.globals[key] = list(rows.values())
        return self.globals[key]

    def run(self, settings):
        suite, root = settings['suite'], Path(settings['root'])
        legacy = Path(settings['helper']).name != 'native.py'
        rows = list(self.active(suite, legacy))
        # Every registered root is inspected even when its global query is
        # shared. Missing roots still retain the complete native global query.
        paths = list(root.glob('CMPID_*/replica*/prime/prime.job.json'))
        paths += list(root.glob('pools/*/prime/prime.job.json'))
        if (root/'prime/prime.job.json').exists():
            paths.append(root/'prime/prime.job.json')
        futures = []
        for path in paths:
            record = json.loads(path.read_text())
            identity = record.get('job_id')
            if not identity:
                rows.append(dict(jobId='uncertain:'+str(path), status='UNCERTAIN', jobName='prime_mmgbsa'))
            else:
                saved_suite = str(Path(record['command'][0]).parent) if record.get('command') else suite
                futures.append((path, identity, self.tree(saved_suite, identity)))
        for path, identity, future in futures:
            try:
                rows.extend(r for r in future.result() if r['status'] not in TERMINAL)
            except LegacyJobRecordMissing as exc:
                # Global active listings were still verified above. Retain this
                # saved reservation, including its launch scope, so unrelated
                # stage completion can proceed without permitting new native
                # submissions or certifying the missing parent/child as done.
                rows.append(dict(jobId=identity, status='UNCERTAIN', jobName='prime_mmgbsa',
                    spec=dict(launchParams=dict(launchDirectory=str(path.parent))),
                    graft_status_error=str(exc), graft_status_journal=str(path)))
        for path in root.glob('pools/*/request.json'):
            if not (path.parent/'prime/prime.job.json').exists():
                rows.append(dict(jobId='uncertain:'+str(path), status='UNCERTAIN', jobName='prime_mmgbsa'))
        return rows


def query(settings):
    client = Query()
    try:
        return [client.run(item) for item in settings]
    finally:
        client.close()
