"""Bounded worker result buffers with durable, idempotent restart journals."""
import json
import hashlib
import os
from pathlib import Path
import time

from graft import database
from graft._persistence.contracts import ProbeReport
from graft.chemistry.combichem3d.logging_utils import logger


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _append_journal(path, row):
    created = not path.exists()
    path.parent.mkdir(exist_ok=True)
    encoded = (json.dumps(row) + '\n').encode('utf-8')
    with path.open('ab') as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    if created:
        _sync_directory(path.parent)
        _sync_directory(path.parent.parent)


class ResultBuffer:
    def __init__(self, db, batch, cfg, *, writer=None):
        self.db, self.batch = db, batch
        self.writer = writer
        self.submitted = False
        self.limit = cfg.get('result-buffer-size', 16)
        self.interval = cfg.get('result-buffer-seconds', 2.)
        self.path = Path(db).parent / 'result-buffer' / f"batch-{batch['id']}.jsonl"
        self.records = []
        self.started = time.monotonic()

    def __enter__(self):
        if self.path.exists():
            raise RuntimeError('Unrecovered result journal; restart under the stage lock')
        return self

    def append(self, ordinal, report, payload):
        if self.submitted:
            raise RuntimeError('Cannot append to a completed batch buffer')
        # Each journal is owned by one claimed batch. Fsync before exposing the
        # result as buffered, so SIGKILL/failed DB commits retain completed work.
        row = dict(batch=self.batch, ordinal=ordinal, report=report, payload=payload)
        _append_journal(self.path, row)
        self.records.append((ordinal, report, payload))
        if self.writer is None and (len(self.records) >= self.limit or time.monotonic() - self.started >= self.interval):
            self.flush()

    def flush(self, *, finish=False):
        if self.writer is not None:
            if finish:
                raise RuntimeError('Native batch finalization requires its claim owner')
            if not self.submitted:
                from graft.stages.combichem_writer import submit
                submit(self, self.writer)
                self.submitted = True
            return
        if not self.records:
            if finish:
                database.growth_finish_batch(self.db, self.batch)
            return
        if finish:
            database.growth_save_attempts(self.db, self.batch, self.records, finish=True)
        else:
            database.growth_save_attempts(self.db, self.batch, self.records)
        # If killed after commit but before unlink, replay deduplicates ordinals.
        self.path.unlink()
        _sync_directory(self.path.parent)
        logger.debug('result buffer committed batch=%s count=%s', self.batch['id'], len(self.records))
        self.records.clear()
        self.started = time.monotonic()

    def __exit__(self, *exc):
        self.flush()


class ProbeBuffer:
    """One claimed CReM parent's probe updates, durable before generation."""
    def __init__(self, db, parent_pose, cfg, *, site=None):
        self.db, self.parent_pose = db, parent_pose
        self.limit = cfg.get('result-buffer-size', 64)
        self.interval = cfg.get('result-buffer-seconds', 5.)
        suffix='-'+hashlib.sha256(site.encode()).hexdigest() if site is not None else ''
        self.path = Path(db).parent / 'result-buffer' / f'probe-{parent_pose}{suffix}.jsonl'
        self.records = []
        self.started = time.monotonic()

    def __enter__(self):
        if self.path.exists():
            raise RuntimeError('Unrecovered probe journal; restart under the stage lock')
        return self

    def save(self, uid: str, report: ProbeReport):
        # Snapshot before callers add candidates to the same report dictionary.
        row = json.loads(json.dumps(dict(parent_pose=self.parent_pose, site=uid, report=report)))
        _append_journal(self.path, row)
        self.records.append((uid, row['report']))
        if len(self.records) >= self.limit or time.monotonic()-self.started >= self.interval:
            self.flush()

    def flush(self):
        if not self.records:
            return
        database.growth_save_probes(self.db, self.parent_pose, self.records)
        self.path.unlink()
        _sync_directory(self.path.parent)
        logger.debug('probe buffer committed parent_pose=%s count=%s', self.parent_pose, len(self.records))
        self.records.clear()
        self.started = time.monotonic()

    def __exit__(self, *exc):
        self.flush()


def recover(db):
    """Recovery worker runs alone, before session claims can be rearmed."""
    directory = Path(db).parent / 'result-buffer'
    from graft.stages.combichem_writer import commit_ready
    for path in sorted(directory.glob('batch-*.ready')):
        commit_ready(db, path)
    for path in sorted(directory.glob('probe-*.jsonl')):
        rows = []
        with path.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n'):
                    logger.warning('Incomplete probe journal tail retained for recalculation: %s', path.name)
                    break
                rows.append(json.loads(line))
        if rows:
            parent = rows[0]['parent_pose']
            site=rows[0]['site']
            site_name=f'probe-{parent}-'+hashlib.sha256(site.encode()).hexdigest()+'.jsonl'
            valid_name=(path.name==f'probe-{parent}.jsonl' or
                        path.name==site_name and all(r['site']==site for r in rows))
            if not valid_name or any(r['parent_pose']!=parent for r in rows):
                raise ValueError(f'Inconsistent probe journal: {path}')
            database.growth_save_probes(db, parent, [(r['site'], r['report']) for r in rows])
            logger.info('recovered probe buffer parent_pose=%s count=%s', parent, len(rows))
        path.unlink()
        _sync_directory(directory)
    for path in sorted(directory.glob('batch-*.jsonl')):
        rows = []
        with path.open('rb') as stream:
            for line in stream:
                if not line.endswith(b'\n'):
                    logger.warning('Incomplete result journal tail retained for recalculation: %s', path.name)
                    break
                rows.append(json.loads(line))
        if rows:
            batch = rows[0]['batch']
            if path.name != f"batch-{batch['id']}.jsonl" or any(r['batch'] != batch for r in rows):
                raise ValueError(f'Inconsistent result journal: {path}')
            ordinals = [r['ordinal'] for r in rows]
            if ordinals != list(range(ordinals[0], ordinals[0] + len(rows))):
                raise ValueError(f'Non-contiguous result journal: {path}')
            database.growth_save_attempts(db, batch,
                [(r['ordinal'], r['report'], r['payload']) for r in rows])
            database.growth_finish_batch(db, batch)
            logger.info('recovered result buffer batch=%s count=%s', batch['id'], len(rows))
        path.unlink()
        _sync_directory(directory)
