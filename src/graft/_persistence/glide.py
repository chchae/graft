"""Glide SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations


def reset_latest_glide_after_native_retirement(path, iteration, backup, *, _api):
    """Explicit maintenance only; caller holds stage locks and verifies native retirement.

    Archive the owned Glide directory separately. Never invoke automatically.
    Keep upstream science and every earlier iteration; refuse downstream science.
    """
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if iteration < 1 or conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0] != iteration:
            raise RuntimeError('Only the latest non-reference Glide iteration can be reset')
        if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND '
                        '(prime_gbsa_score IS NOT NULL OR amber_gbsa_score IS NOT NULL '
                        'OR md_gbsa_score IS NOT NULL OR fep_score IS NOT NULL) LIMIT 1', (iteration,)).fetchone():
            raise RuntimeError('Cannot reset Glide after downstream scientific results exist')
        if conn.execute("SELECT 1 FROM compound WHERE iteration=? AND NOT "
                        "(state IN ('ligprepped','glide_running','docked') OR "
                        "(state='failed' AND COALESCE(failed_stage,'')='glide')) LIMIT 1", (iteration,)).fetchone():
            raise RuntimeError('Glide reset requires completed upstream processing for every compound')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ('iteration_score_selection', 'iteration_md_gbsa_selection', 'iteration_fep_selection'):
            if table in tables and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=? LIMIT 1', (iteration,)).fetchone():
                raise RuntimeError('Cannot reset Glide after downstream selection was frozen')
        backup = _api.Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite Glide restart backup: {backup}')
        with _api.sqlite3.connect(_api.Path(path).resolve().as_uri()+'?mode=ro', uri=True) as source:
            with _api.sqlite3.connect(backup) as destination:
                source.backup(destination)
        count = conn.execute('UPDATE compound SET docking_score=NULL,state=?,failed_stage=NULL,'
                             'failure_message=NULL,modified_at=CURRENT_TIMESTAMP WHERE iteration=?',
                             (_api.State.LIGPREPPED, iteration)).rowcount
        for table in ('glide_timeout_collection', 'glide_license_retry', 'glide_license_audit',
                      'glide_shared_plan', 'glide_shared_publication', 'glide_batch_runtime',
                      'glide_native_terminal'):
            if table in tables:
                conn.execute(f'DELETE FROM {table} WHERE iteration=?', (iteration,))
        if 'stage_timing' in tables:
            conn.execute("DELETE FROM stage_timing WHERE iteration=? AND stage='glide'", (iteration,))
        return count


def glide_input_rotatable_bonds(path, iteration, *, _api):
    """Original Glide population, including completed/failed docking on restart.

    Exclude upstream rejects/failures. Each original ID contributes once, regardless
    of its prepared state count or whether its reference group is already complete.
    """
    states = (_api.State.LIGPREPPED, _api.State.GLIDE_RUNNING, _api.State.DOCKED,
              _api.State.AMBER_RUNNING, _api.State.PRIME_GBSA_RUNNING, _api.State.PRIME_GBSA_DONE,
              _api.State.MD_GBSA_RUNNING, _api.State.MD_GBSA_DONE, _api.State.FEP_RUNNING, _api.State.FEP_DONE)
    with _api.connect(path) as conn:
        return conn.execute(
            'SELECT id,smiles,rdk_rotatable_bonds FROM compound WHERE iteration=? '
            f"AND (state IN ({','.join('?' for _ in states)}) OR docking_score IS NOT NULL "
            "OR (state=? AND failed_stage IN ('glide','amber_gbsa','prime_gbsa','md_gbsa','fep'))) "
            'ORDER BY id', (iteration, *states, _api.State.FAILED)).fetchall()


def glide_pending_rows(path, iteration, *, _api):
    """Priority order also orders reference groups by their best pending molecule."""
    with _api.connect(path) as conn:
        order = _api._druglike_order(conn, iteration)
        if order == 'id':
            order = 'similar_to,id'
        return conn.execute(
            'SELECT id,name,smiles,similar_to,similarity FROM compound '
            'WHERE iteration=? AND state IN (?,?) AND docking_score IS NULL '
            f'AND similar_to IS NOT NULL ORDER BY {order}',
            (iteration, _api.State.LIGPREPPED, _api.State.GLIDE_RUNNING)).fetchall()


def _ensure_glide_license_retry(conn, *, _api):
    conn.execute('CREATE TABLE IF NOT EXISTS glide_license_retry ('
                 'id INTEGER PRIMARY KEY,iteration INTEGER NOT NULL,reference_id INTEGER NOT NULL,'
                 'source_job_id TEXT NOT NULL,source_job_name TEXT NOT NULL,payload TEXT NOT NULL,'
                 "state TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,"
                 'not_before REAL NOT NULL DEFAULT 0,last_error TEXT,'
                 'UNIQUE(iteration,reference_id,source_job_id,source_job_name))')
    if 'kind' not in {r[1] for r in conn.execute('PRAGMA table_info(glide_license_retry)')}:
        conn.execute("ALTER TABLE glide_license_retry ADD COLUMN kind TEXT NOT NULL DEFAULT 'license'")
    conn.execute('CREATE TABLE IF NOT EXISTS glide_shared_plan ('
                 'iteration INTEGER NOT NULL,reference_id INTEGER NOT NULL,source TEXT NOT NULL,'
                 'PRIMARY KEY(iteration,reference_id))')
    conn.execute('CREATE TABLE IF NOT EXISTS glide_shared_publication ('
                 'iteration INTEGER PRIMARY KEY,pending INTEGER NOT NULL DEFAULT 0)')
    conn.execute('CREATE TABLE IF NOT EXISTS glide_batch_runtime ('
                 'task_id INTEGER NOT NULL,attempt INTEGER NOT NULL,iteration INTEGER NOT NULL,'
                 'seconds REAL NOT NULL,structures INTEGER NOT NULL,PRIMARY KEY(task_id,attempt))')
    conn.execute('CREATE TABLE IF NOT EXISTS glide_native_terminal ('
                 'task_id INTEGER NOT NULL REFERENCES glide_license_retry(id) ON DELETE CASCADE,'
                 'attempt INTEGER NOT NULL,iteration INTEGER NOT NULL,job_id TEXT NOT NULL,'
                 'verified_at REAL NOT NULL,proof TEXT NOT NULL,PRIMARY KEY(task_id,attempt))')
    conn.execute('CREATE TABLE IF NOT EXISTS glide_license_audit ('
                 'iteration INTEGER NOT NULL,reference_id INTEGER NOT NULL,source_job_id TEXT NOT NULL,'
                 'completed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(iteration,reference_id,source_job_id))')


def _glide_license_inspection_pending(conn, iteration, *, _api):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_audit'").fetchone()
                and conn.execute('SELECT 1 FROM glide_license_audit WHERE iteration=? AND completed=0 LIMIT 1',
                                 (iteration,)).fetchone())


def glide_license_inspection_pending(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return _api._glide_license_inspection_pending(conn, iteration)


def begin_glide_license_inspection(path, iteration, reference_id, source_job_id, *, _api):
    """Fence downstream atomic claims before slow native failure/input inspection."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._ensure_glide_license_retry(conn)
        row = conn.execute('SELECT completed FROM glide_license_audit WHERE iteration=? AND reference_id=? AND source_job_id=?',
                           (iteration, reference_id, source_job_id)).fetchone()
        if row and row[0]:
            return
        _api._check_glide_license_admission(conn, iteration)
        conn.execute('INSERT OR IGNORE INTO glide_license_audit(iteration,reference_id,source_job_id) VALUES (?,?,?)',
                     (iteration, reference_id, source_job_id))


def _check_glide_license_admission(conn, iteration, *, _api):
    _api._check_glide_timeout_admission(conn, iteration)
    for table in ('iteration_score_selection', 'iteration_md_gbsa_selection'):
        if (conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()
                and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=? LIMIT 1', (iteration,)).fetchone()):
            raise RuntimeError('Cannot retry Glide licenses after downstream selection was frozen')
    if conn.execute('SELECT 1 FROM compound WHERE iteration>? LIMIT 1', (iteration,)).fetchone():
        raise RuntimeError('Cannot retry Glide licenses after a later iteration started')


def enqueue_glide_license_retries(path, iteration, reference_id, source_job_id, tasks, *, _api):
    """Freeze proven failed prepared-state ranges without resetting compounds."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._ensure_glide_license_retry(conn)
        for name, payload in tasks.items():
            old = conn.execute('SELECT payload FROM glide_license_retry WHERE iteration=? AND reference_id=? '
                               'AND source_job_id=? AND source_job_name=?',
                               (iteration, reference_id, source_job_id, name)).fetchone()
            encoded = json.dumps(payload, sort_keys=True)
            if old:
                if old[0] != encoded:
                    raise RuntimeError('Frozen Glide license retry inputs changed')
                continue
            _api._check_glide_license_admission(conn, iteration)
            ids = payload['ids']
            actual = {row[0] for row in conn.execute('SELECT id FROM compound WHERE iteration=? AND similar_to=?',
                                                    (iteration, reference_id))}
            if not ids or not set(ids) <= actual:
                raise RuntimeError('Glide license retry contains foreign compound IDs')
            conn.execute('INSERT INTO glide_license_retry(iteration,reference_id,source_job_id,source_job_name,payload,kind) '
                         'VALUES (?,?,?,?,?,?)', (iteration, reference_id, source_job_id, name, encoded,
                                                payload.get('kind', 'license')))
        conn.execute('UPDATE glide_license_audit SET completed=1 WHERE iteration=? AND reference_id=? AND source_job_id=?',
                     (iteration, reference_id, source_job_id))


def glide_license_retries(path, iteration, *, pending_only=True, state=None, task_id=None, _api):
    import json
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_retry'").fetchone():
            return []
        kind = 'kind' if 'kind' in {r[1] for r in conn.execute('PRAGMA table_info(glide_license_retry)')} else "'license'"
        where, params = 'iteration=?', [iteration]
        if task_id is not None:
            where += ' AND id=?';params.append(task_id)
        if state is not None:
            where += ' AND state=?';params.append(state)
        elif pending_only:
            where += " AND state!='done'"
        rows = conn.execute('SELECT id,reference_id,source_job_id,source_job_name,payload,state,attempts,not_before,'+kind+' '
                            'FROM glide_license_retry WHERE '+where+' ORDER BY id', params).fetchall()
    return [dict(id=r[0], reference_id=r[1], source_job_id=r[2], source_job_name=r[3],
                 payload=json.loads(r[4]), state=r[5], attempts=r[6], not_before=r[7], kind=r[8]) for r in rows]


def glide_queue_counts(path, iteration, now, *, _api):
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_retry'").fetchone():
            return dict(pending=0,running=0,done=0,ready=0)
        counts = dict(conn.execute('SELECT state,count(*) FROM glide_license_retry WHERE iteration=? GROUP BY state', (iteration,)))
        counts['ready'] = conn.execute("SELECT count(*) FROM glide_license_retry WHERE iteration=? AND state='pending' AND not_before<=?", (iteration,now)).fetchone()[0]
        return dict(pending=counts.get('pending',0),running=counts.get('running',0),done=counts.get('done',0),ready=counts['ready'])


def glide_shared_references(path, iteration, *, _api):
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_shared_plan'").fetchone():
            return set()
        return {r[0] for r in conn.execute('SELECT reference_id FROM glide_shared_plan WHERE iteration=?', (iteration,))}


def freeze_glide_shared_plan(path, iteration, reference_id, source, tasks, missing, *, _api):
    """Enroll new groups only; never convert a saved native parent."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._ensure_glide_license_retry(conn)
        old = conn.execute('SELECT source FROM glide_shared_plan WHERE iteration=? AND reference_id=?',
                           (iteration, reference_id)).fetchone()
        if old:
            if old[0] != source:
                raise RuntimeError('Frozen shared Glide plan changed')
            return
        _api._check_glide_license_admission(conn, iteration)
        allowed = {r[0] for r in conn.execute('SELECT id FROM compound WHERE iteration=? AND similar_to=? '
                    'AND docking_score IS NULL AND state IN (?,?)',
                    (iteration, reference_id, _api.State.LIGPREPPED, _api.State.GLIDE_RUNNING))}
        task_ids = [cid for payload in tasks.values() for cid in payload['ids']]
        if len(task_ids) != len(set(task_ids)) or set(task_ids) & set(missing) or set(task_ids)|set(missing) != allowed:
            raise RuntimeError('Shared Glide plan must partition every original compound and all its states')
        conn.execute('INSERT INTO glide_shared_plan VALUES (?,?,?)', (iteration, reference_id, source))
        for name, payload in tasks.items():
            conn.execute('INSERT INTO glide_license_retry(iteration,reference_id,source_job_id,source_job_name,payload,kind) '
                         "VALUES (?,?,?,?,?,'ordinary')", (iteration, reference_id, source, name, json.dumps(payload, sort_keys=True)))
        conn.executemany('UPDATE compound SET state=?,failed_stage=?,failure_message=? WHERE id=?',
                         [(_api.State.FAILED, 'glide', 'No Glide pose', cid) for cid in missing])


def _glide_shared_publication_pending(conn, iteration, *, _api):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_shared_publication'").fetchone()
                and conn.execute('SELECT 1 FROM glide_shared_publication WHERE iteration=? AND pending=1', (iteration,)).fetchone())


def glide_shared_publication(path, iteration, pending=None, *, _api):
    with _api.connect(path) as conn:
        if pending is None:
            return _api._glide_shared_publication_pending(conn, iteration)
        conn.execute('BEGIN IMMEDIATE')
        _api._ensure_glide_license_retry(conn)
        conn.execute('INSERT INTO glide_shared_publication VALUES (?,?) ON CONFLICT(iteration) '
                     'DO UPDATE SET pending=excluded.pending', (iteration, int(pending)))


def record_glide_batch_runtime(path, task, iteration, seconds, *, _api):
    if not _api.math.isfinite(seconds) or seconds <= 0:
        return
    with _api.connect(path) as conn:
        _api._ensure_glide_license_retry(conn)
        conn.execute('INSERT OR IGNORE INTO glide_batch_runtime VALUES (?,?,?,?,?)',
                     (task['id'], task['attempts'], iteration, seconds, len(task['payload']['indices'])))


def glide_observed_batch_size(path, iteration, default, target_seconds, *, _api):
    import statistics
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_batch_runtime'").fetchone():
            return default
        rates = [s/n for s,n in conn.execute('SELECT seconds,structures FROM glide_batch_runtime '
                    'WHERE iteration=? AND structures>0 AND seconds>0', (iteration-1,))]
    return min(default, max(1, int(target_seconds/statistics.median(rates)))) if rates else default


def glide_terminal_reservations(path, iteration, *, _api):
    """Positive native termination evidence, separate from score publication."""
    with _api.connect(path) as conn:
        _api._ensure_glide_license_retry(conn)
        return dict(conn.execute('SELECT q.id,t.job_id FROM glide_license_retry q '
                    'JOIN glide_native_terminal t ON t.task_id=q.id AND t.attempt=q.attempts '
                    "WHERE q.iteration=? AND q.state='running'", (iteration,)))


def record_glide_native_terminal(path, task, job_id, jobs, *, _api):
    import json
    import time
    terminal = {'DONE', 'FAILED', 'STOPPED', 'CANCELED'}
    if (not job_id or not jobs or not any(r.get('jobId') == job_id for r in jobs)
            or any(not r.get('jobId') or r.get('status') not in terminal for r in jobs)):
        raise ValueError('A complete terminal native tree is required to release Glide capacity')
    proof = json.dumps([dict(jobId=r['jobId'], status=r['status']) for r in jobs], sort_keys=True)
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._ensure_glide_license_retry(conn)
        row = conn.execute('SELECT attempts,state,iteration FROM glide_license_retry WHERE id=?', (task['id'],)).fetchone()
        if row is None or row[:2] != (task['attempts'], 'running'):
            raise RuntimeError('Glide attempt changed while verifying native termination')
        old = conn.execute('SELECT job_id FROM glide_native_terminal WHERE task_id=? AND attempt=?',
                           (task['id'], task['attempts'])).fetchone()
        if old and old[0] != job_id:
            raise RuntimeError('Glide terminal evidence belongs to a different native JobId')
        conn.execute('INSERT OR IGNORE INTO glide_native_terminal VALUES (?,?,?,?,?,?)',
                     (task['id'], task['attempts'], row[2], job_id, time.time(), proof))


def claim_glide_license_retry(path, iteration, now, max_running=1, *, computing_only=False, _api):
    """Atomically claim within the caller's verified shared capacity."""
    if isinstance(max_running, bool) or not isinstance(max_running, int) or max_running < 1:
        raise ValueError('Glide capacity must be a positive integer')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._ensure_glide_license_retry(conn)
        active = "SELECT COUNT(*) FROM glide_license_retry q WHERE iteration=? AND state='running'"
        if computing_only:
            active += (' AND NOT EXISTS (SELECT 1 FROM glide_native_terminal t '
                       'WHERE t.task_id=q.id AND t.attempt=q.attempts)')
        if conn.execute(active, (iteration,)).fetchone()[0] >= max_running:
            return None
        row = conn.execute("SELECT id FROM glide_license_retry WHERE iteration=? AND state='pending' "
                           "AND not_before<=? ORDER BY CASE kind WHEN 'ordinary' THEN 0 ELSE 1 END,"
                           'attempts,source_job_name,id LIMIT 1', (iteration, now)).fetchone()
        if row is None:
            return None
        _api._check_glide_license_admission(conn, iteration)
        conn.execute("UPDATE glide_license_retry SET state='running',attempts=attempts+1 WHERE id=?", row)
        return row[0]


def finish_glide_license_retry(path, task_id, *, license_error=False, now=0, _api):
    """A license error remains queued; scientific failure finishes the attempt."""
    from graft.config import GLIDE_LICENSE_RETRY_DELAY_SECONDS
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT iteration,state FROM glide_license_retry WHERE id=?', (task_id,)).fetchone()
        if row is None or row[1] == 'done':
            return
        if row[1] != 'running':
            raise RuntimeError('Glide license retry is not claimed')
        _api._check_glide_license_admission(conn, row[0])
        conn.execute('UPDATE glide_license_retry SET state=?,not_before=?,last_error=? WHERE id=?',
                     (_api.GlideRetry.PENDING if license_error else _api.GlideRetry.DONE,
                      now+GLIDE_LICENSE_RETRY_DELAY_SECONDS if license_error else 0,
                      'Native Glide license checkout exhausted' if license_error else None, task_id))
        if license_error:
            conn.execute("UPDATE glide_license_retry SET kind='license' WHERE id=?", (task_id,))
        else:
            _api._finish_glide_unscored_inputs(conn, task_id)


def regroup_unsubmitted_glide_tasks(path, iteration, root, minimum, *, _api):
    """Explicit maintenance under driver/stage locks; coalesce untried work only.

    Caller backs up SQLite and checks frozen input files first. Preserve all
    compound rows, existing native attempts and reference source fingerprints.
    """
    import hashlib
    import json
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        raise ValueError('Glide minimum compound count must be a positive integer')
    root = _api.Path(root)
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if iteration < 1 or _api.latest_compound_iteration(conn) != iteration:
            raise RuntimeError('Only the latest Glide iteration can be regrouped')
        _api._check_glide_license_admission(conn, iteration)
        rows = conn.execute('SELECT id,reference_id,source_job_id,payload,state,attempts,kind '
                            'FROM glide_license_retry WHERE iteration=? ORDER BY id', (iteration,)).fetchall()
        protected = {cid for row in rows if row[4:] != ('pending',0,'ordinary')
                     for cid in json.loads(row[3])['ids']}
        compounds = {r[0]:r[1:] for r in conn.execute('SELECT id,similar_to,state,docking_score,failed_stage '
                                                    'FROM compound WHERE iteration=?', (iteration,))}
        runtime = {r[0] for r in conn.execute('SELECT task_id FROM glide_batch_runtime WHERE iteration=?', (iteration,))}
        groups, seen = {}, set()
        for task_id,reference,source,encoded,state,attempts,kind in rows:
            if (state,attempts,kind) != ('pending',0,'ordinary'):
                continue
            if (root/'license-retries'/f'task_{task_id}').exists() or task_id in runtime:
                raise RuntimeError('Unsubmitted Glide task has native artifacts/runtime; retained')
            payload = json.loads(encoded)
            ids = payload['ids']
            if not ids or len(set(ids)) != len(ids) or set(ids) & (seen | protected):
                raise RuntimeError('Unsubmitted Glide compound membership overlaps existing work')
            for cid in ids:
                row = compounds.get(cid)
                if (not row or row[0] != reference or row[2] is not None
                        or (row[1] not in (_api.State.LIGPREPPED,_api.State.GLIDE_RUNNING)
                            and (row[1],row[3]) != (_api.State.FAILED,'glide'))):
                    raise RuntimeError('Unsubmitted Glide task contains scored or incompatible compounds')
            seen.update(ids)
            metadata = {k:v for k,v in payload.items() if k not in ('ids','indices','regrouped_from_task_ids','min_compounds')}
            key = (reference,json.dumps(metadata,sort_keys=True))
            groups.setdefault(key,[]).append((task_id,payload))
        retired, created, new_ids = [], 0, []
        for (reference,encoded_metadata),items in groups.items():
            packs, ids, indices, originals = [], [], [], []
            all_indices = [i for _,p in items for i in p['indices']]
            if len(all_indices) != len(set(all_indices)) or any(not p['indices'] for _,p in items):
                raise RuntimeError('Unsubmitted Glide prepared states overlap or are empty')
            for task_id,payload in items:
                ids.extend(payload['ids']);indices.extend(payload['indices']);originals.append(task_id)
                if len(ids) >= minimum:
                    packs.append(dict(ids=ids,indices=indices,regrouped_from_task_ids=originals))
                    ids,indices,originals = [],[],[]
            if ids:
                if packs:
                    for key,values in [('ids',ids),('indices',indices),('regrouped_from_task_ids',originals)]:
                        packs[-1][key].extend(values)
                else:
                    packs.append(dict(ids=ids,indices=indices,regrouped_from_task_ids=originals))
            if len(packs) == len(items):
                continue
            source = 'regrouped:'+hashlib.sha256(json.dumps(dict(reference=reference,minimum=minimum,
                originals=[i for i,_ in items],metadata=encoded_metadata),sort_keys=True).encode()).hexdigest()
            metadata = json.loads(encoded_metadata)
            for ordinal,pack in enumerate(packs,1):
                payload = dict(metadata,**pack,min_compounds=minimum)
                cur = conn.execute('INSERT INTO glide_license_retry(iteration,reference_id,source_job_id,source_job_name,payload,kind) '
                    "VALUES (?,?,?,?,?,'ordinary')", (iteration,reference,source,f'glide_batch_{ordinal:06d}',json.dumps(payload,sort_keys=True)))
                if (root/'license-retries'/f'task_{cur.lastrowid}').exists():
                    raise RuntimeError('Replacement Glide task ID has existing native artifacts')
                new_ids.append(cur.lastrowid)
            retired.extend(i for i,_ in items)
            created += len(packs)
        conn.executemany('DELETE FROM glide_license_retry WHERE id=?', [(tid,) for tid in retired])
        return dict(retired_unsubmitted_tasks=len(retired),new_tasks=created,new_task_ids=new_ids)


def requeue_stopped_glide_tasks(path, iteration, evidence, *, scheduler_cancelled=False, _api):
    """Explicit maintenance only; caller holds driver/stage locks and native evidence.

    Retain old attempts, JobIds and all scientific rows. Never call this as an
    automatic retry policy for arbitrary STOPPED or uncertain native jobs.
    scheduler_cancelled requires explicit authorization and caller-verified
    Slurm cancellation evidence matching each FAILED native parent's batch ID.
    """
    import json
    from graft.glide_recovery import load_record, has_timeouts
    from graft.schrodinger_guard import TERMINAL
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._check_glide_license_admission(conn, iteration)
        seen = set()
        for item in evidence:
            task_id = item['task_id']
            if task_id in seen:
                raise RuntimeError('Duplicate stopped Glide task')
            seen.add(task_id)
            record = load_record(_api.Path(item['directory']))
            jobs = item['native']
            status = 'FAILED' if scheduler_cancelled else 'STOPPED'
            parent = next((j for j in jobs if j.get('jobId') == item['job_id']), {})
            if scheduler_cancelled:
                scheduler = item.get('scheduler', {})
                if (parent.get('statusChangeReason') != 'DISAPPEARED_FROM_HPC_QUEUE'
                        or not parent.get('batchId')
                        or scheduler.get('batch_id') != parent['batchId']
                        or scheduler.get('state') != 'CANCELLED'):
                    raise RuntimeError('Failed Glide task lacks matching scheduler cancellation evidence')
            if (not record or not record.get('job_id') or record['job_id'] != item['job_id']
                    or has_timeouts(record) or not jobs
                    or parent.get('status') != status
                    or any(j.get('status') not in TERMINAL for j in jobs)):
                raise RuntimeError('Stopped Glide task lacks verified terminal native identity')
            row = conn.execute('SELECT state,attempts,payload,reference_id FROM glide_license_retry '
                               'WHERE iteration=? AND id=?', (iteration, task_id)).fetchone()
            if not row or row[:2] != ('running', item['attempt']):
                raise RuntimeError('Stopped Glide task claim changed')
            ids = set(json.loads(row[2])['ids'])
            compounds = conn.execute('SELECT id,state,docking_score,failed_stage FROM compound '
                                     'WHERE iteration=? AND similar_to=?', (iteration, row[3])).fetchall()
            members = [r for r in compounds if r[0] in ids]
            if (not ids or len(members) != len(ids) or any(r[2] is not None for r in members)
                    or any(r[1] not in (_api.State.LIGPREPPED, _api.State.GLIDE_RUNNING)
                           and (r[1], r[3]) != (_api.State.FAILED, 'glide') for r in members)):
                raise RuntimeError('Stopped Glide task contains scored or incompatible compounds')
            conn.execute("UPDATE glide_license_retry SET state='pending',not_before=0,last_error=? WHERE id=?",
                         (f'Explicit restart after verified native {status}'
                          + (' / scheduler CANCELLED' if scheduler_cancelled else '')
                          + '; previous JobId='+item['job_id'], task_id))
    return len(seen)


def _finish_glide_unscored_inputs(conn, task_id, *, _api):
    import json
    payload = json.loads(conn.execute('SELECT payload FROM glide_license_retry WHERE id=?', (task_id,)).fetchone()[0])
    conn.executemany('UPDATE compound SET state=?,failed_stage=?,failure_message=?,modified_at=CURRENT_TIMESTAMP '
                     'WHERE id=? AND docking_score IS NULL AND state IN (?,?)',
                     [(_api.State.FAILED, 'glide', 'No Glide pose', cid, _api.State.LIGPREPPED, _api.State.GLIDE_RUNNING)
                      for cid in payload['ids']])


def _validate_glide_license_retry_scores(conn, task_id, scores, *, _api):
    row = conn.execute('SELECT iteration,reference_id,state FROM glide_license_retry WHERE id=?',
                       (task_id,)).fetchone()
    if row is None:
        raise RuntimeError('Unknown Glide license retry')
    if row[2] == _api.GlideRetry.DONE:
        return False
    if row[2] != _api.GlideRetry.RUNNING:
        raise RuntimeError('Glide license retry is not claimed')
    _api._check_glide_license_admission(conn, row[0])
    original = conn.execute('SELECT id,docking_score,state,failed_stage FROM compound WHERE iteration=? AND similar_to=?',
                            row[:2]).fetchall()
    ids = {r[0] for r in original}
    scored = {r[0] for r in original if r[1] is not None and _api.math.isfinite(r[1])}
    if not set(scores) <= ids or not scored <= set(scores) or any(not _api.math.isfinite(s) for s in scores.values()):
        raise RuntimeError('Glide license retry would lose or mix existing scientific results')
    if any(cid in scores and state not in (_api.State.DOCKED, _api.State.LIGPREPPED, _api.State.GLIDE_RUNNING)
           and (state, stage) != (_api.State.FAILED, 'glide') for cid, _, state, stage in original):
        raise RuntimeError('Glide license retry belongs to unrelated failed or active work')
    return True


def validate_glide_license_retry_scores(path, task_id, scores, *, _api):
    with _api.connect(path) as conn:
        _api._validate_glide_license_retry_scores(conn, task_id, scores)


def store_glide_license_retry_scores(path, task_id, scores, *, _api):
    """Commit the merged original+retry best poses and finish one claimed task."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not _api._validate_glide_license_retry_scores(conn, task_id, scores):
            return
        conn.executemany('UPDATE compound SET docking_score=?,state=?,failed_stage=NULL,failure_message=NULL,'
                         'modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         [(score, _api.State.DOCKED, cid) for cid, score in scores.items()])
        conn.execute("UPDATE glide_license_retry SET state='done',not_before=0,last_error=NULL WHERE id=?", (task_id,))
        _api._finish_glide_unscored_inputs(conn, task_id)


def glide_timeout_rows(path, iteration, reference_id, *, _api):
    with _api.connect(path) as conn:
        return conn.execute('SELECT id,name,smiles,similarity FROM compound '
                            'WHERE iteration=? AND similar_to=?', (iteration, reference_id)).fetchall()


def _check_glide_timeout_admission(conn, iteration, *, _api):
    if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND '
                    '(amber_gbsa_score IS NOT NULL OR prime_gbsa_score IS NOT NULL OR '
                    'md_gbsa_score IS NOT NULL OR fep_score IS NOT NULL OR state IN (?,?,?,?) OR '
                    "failed_stage IN ('amber_gbsa','prime_gbsa','md_gbsa','fep')) LIMIT 1",
                    (iteration, _api.State.AMBER_RUNNING, _api.State.PRIME_GBSA_RUNNING,
                     _api.State.MD_GBSA_RUNNING, _api.State.FEP_RUNNING)).fetchone():
        raise RuntimeError('Cannot import Glide timeout results after downstream scoring has started')
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_fep_selection'").fetchone():
        if conn.execute('SELECT 1 FROM iteration_fep_selection WHERE iteration=?', (iteration,)).fetchone():
            raise RuntimeError('Cannot import Glide timeout results after downstream export has started')


def begin_glide_timeout_collection(path, iteration, reference_id, job_id, *, _api):
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS glide_timeout_collection ('
                     'iteration INTEGER NOT NULL,reference_id INTEGER NOT NULL,job_id TEXT NOT NULL,'
                     'completed INTEGER NOT NULL DEFAULT 0,summary TEXT,'
                     'PRIMARY KEY(iteration,reference_id,job_id))')
        old = conn.execute('SELECT completed,summary FROM glide_timeout_collection '
                           'WHERE iteration=? AND reference_id=? AND job_id=?',
                           (iteration, reference_id, job_id)).fetchone()
        if old and old[0]:
            return json.loads(old[1])
        _api._check_glide_timeout_admission(conn, iteration)
        conn.execute('INSERT OR IGNORE INTO glide_timeout_collection(iteration,reference_id,job_id) '
                     'VALUES (?,?,?)', (iteration, reference_id, job_id))
        return None


def validate_glide_timeout_scores(path, iteration, reference_id, scores, *, _api):
    with _api.connect(path) as conn:
        _api._validate_glide_timeout_scores(conn, iteration, reference_id, scores)


def _validate_glide_timeout_scores(conn, iteration, reference_id, scores, *, _api):
    _api._check_glide_timeout_admission(conn, iteration)
    rows = {row[0]: row[1:] for row in conn.execute(
        'SELECT id,docking_score,state,failed_stage,failure_message FROM compound '
        'WHERE iteration=? AND similar_to=?', (iteration, reference_id))}
    for cid, score in scores.items():
        if cid not in rows or not _api.math.isfinite(score):
            raise ValueError('Glide timeout score has a foreign identity or nonfinite value')
        old, state, stage, message = rows[cid]
        if old is not None and old != score:
            raise RuntimeError('Glide timeout result conflicts with an existing scientific score')
        if old is None and state not in {_api.State.LIGPREPPED, _api.State.GLIDE_RUNNING} and not (
                state == _api.State.FAILED and stage == 'glide' and (message or '').startswith('Glide job exceeded ')):
            raise RuntimeError('Glide timeout result belongs to unrelated failed or active work')


def store_glide_timeout_scores(path, iteration, reference_id, job_id, scores, timeout_seconds, summary,
                               *, timeout_ids=None, _api):
    """Publish real scores and resolve unscored timeout members atomically."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api._validate_glide_timeout_scores(conn, iteration, reference_id, scores)
        if not conn.execute('SELECT 1 FROM glide_timeout_collection WHERE iteration=? AND reference_id=? '
                            'AND job_id=? AND completed=0', (iteration, reference_id, job_id)).fetchone():
            raise RuntimeError('Glide timeout collection has no pending ownership')
        if timeout_ids is not None:
            members = {row[0] for row in conn.execute('SELECT id FROM compound WHERE iteration=? AND similar_to=?',
                                                    (iteration, reference_id))}
            if not set(timeout_ids) <= members:
                raise ValueError('Glide subjob timeout has a foreign compound identity')
        for cid, score in scores.items():
            conn.execute('UPDATE compound SET docking_score=?,state=?,failed_stage=NULL,failure_message=NULL,'
                         'modified_at=CURRENT_TIMESTAMP WHERE id=? AND docking_score IS NULL',
                         (score, _api.State.DOCKED, cid))
        message = f'Glide job exceeded {timeout_seconds}s; no valid score/pose recovered'
        marks = ','.join('?' for _ in timeout_ids) if timeout_ids is not None else ''
        failure = f"CASE WHEN id IN ({marks}) THEN ? ELSE 'No Glide pose' END" if marks else '?'
        failure_values = [*timeout_ids, message] if marks else [message if timeout_ids is None else 'No Glide pose']
        conn.execute(f'UPDATE compound SET state=?,failed_stage=?,failure_message={failure},modified_at=CURRENT_TIMESTAMP '
                     'WHERE iteration=? AND similar_to=? AND docking_score IS NULL AND '
                     '(state IN (?,?) OR (state=? AND failed_stage=? AND failure_message LIKE ?))',
                     (_api.State.FAILED, 'glide', *failure_values,
                      iteration, reference_id, _api.State.LIGPREPPED, _api.State.GLIDE_RUNNING, _api.State.FAILED,
                      'glide', 'Glide job exceeded %'))
        conn.execute('UPDATE glide_timeout_collection SET completed=1,summary=? WHERE iteration=? '
                     'AND reference_id=? AND job_id=?',
                     (json.dumps(summary, sort_keys=True), iteration, reference_id, job_id))
