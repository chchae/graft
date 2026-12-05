"""Md SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations


def score_retry_requests(path, iteration, stage, *, _api):
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='score_restart_retry'").fetchone():
            return []
        return conn.execute('SELECT compound_id,token FROM score_restart_retry '
                            'WHERE iteration=? AND stage=? AND pending=1 ORDER BY compound_id',
                            (iteration, stage)).fetchall()


def _ensure_score_retry_schema(conn, *, _api):
    conn.execute('CREATE TABLE IF NOT EXISTS score_restart_retry ('
                 'iteration INTEGER NOT NULL,stage TEXT NOT NULL,'
                 'compound_id INTEGER NOT NULL REFERENCES compound(id) ON DELETE CASCADE,'
                 'token TEXT NOT NULL,pending INTEGER NOT NULL,'
                 'previous_state TEXT,previous_failure TEXT,'
                 'PRIMARY KEY(iteration,stage,compound_id))')


def _md_retry_policy(conn, iteration, *, _api):
    return (conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_retry_policy'").fetchone()
            and conn.execute('SELECT 1 FROM iteration_md_retry_policy WHERE iteration=?',
                             (iteration,)).fetchone())


def _request_md_retries(conn, iteration, *, _api):
    """One durable retry per selected compound, independent of driver restarts."""
    import json
    import uuid
    _api._ensure_score_retry_schema(conn)
    saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                         (iteration,)).fetchone()
    if saved is None:
        return
    for cid in json.loads(saved[0]):
        row = conn.execute('SELECT state,failed_stage,failure_message,md_gbsa_score FROM compound '
                           'WHERE id=? AND iteration=?', (cid, iteration)).fetchone()
        if row and row[3] is None and row[:2] == (_api.State.FAILED, 'md_gbsa'):
            conn.execute('INSERT OR IGNORE INTO score_restart_retry VALUES (?,?,?,?,1,?,?)',
                         (iteration, 'md_gbsa', cid, uuid.uuid4().hex, row[0], row[2]))


def enable_md_cycle_retries(path, iteration, *, _api):
    """Adopt one in-cycle retry without changing frozen science or native jobs."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                             (iteration,)).fetchone()
        if saved is None:
            return
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_md_retry_policy ('
                     'iteration INTEGER PRIMARY KEY, refresh_fep INTEGER NOT NULL DEFAULT 0)')
        first = conn.execute('INSERT OR IGNORE INTO iteration_md_retry_policy(iteration) VALUES (?)',
                             (iteration,)).rowcount
        _api._request_md_retries(conn, iteration)
        if not first:
            return
        # Existing consumed retry rows count as the single retry, including live
        # work started by the former restart policy. Never grant a third attempt.
        unfinished = False
        for cid in json.loads(saved[0]):
            row = conn.execute('SELECT md_gbsa_score,state,failed_stage FROM compound '
                               'WHERE id=? AND iteration=?', (cid, iteration)).fetchone()
            retry = conn.execute("SELECT pending FROM score_restart_retry WHERE iteration=? "
                                 "AND stage='md_gbsa' AND compound_id=?", (iteration, cid)).fetchone()
            if row is None or (row[0] is None and
                    (row[1:] != (_api.State.FAILED, 'md_gbsa') or not retry or retry[0])):
                unfinished = True
        if not unfinished:
            return
        # Keep falsely early completions as audit, while the authoritative finish
        # remains unset until the in-cycle retry has resolved.
        conn.execute('CREATE TABLE IF NOT EXISTS score_completion_history ('
                     'iteration INTEGER NOT NULL,stage TEXT NOT NULL,started_at REAL NOT NULL,'
                     'finished_at REAL NOT NULL,PRIMARY KEY(iteration,stage,finished_at))')
        for table, condition, params, stage in (
                ('stage_timing', 'iteration=? AND stage=?', (iteration, 'md-gbsa'), 'md-gbsa'),
                ('iteration_timing', 'iteration=?', (iteration,), 'iteration')):
            if conn.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
                for start, finish in conn.execute(
                        f'SELECT started_at,finished_at FROM {table} WHERE {condition} AND finished_at IS NOT NULL', params):
                    conn.execute('INSERT OR IGNORE INTO score_completion_history VALUES (?,?,?,?)',
                                 (iteration, stage, start, finish))
                conn.execute(f'UPDATE {table} SET finished_at=NULL WHERE {condition}', params)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_fep_selection'").fetchone():
            conn.execute('UPDATE iteration_md_retry_policy SET refresh_fep=1 WHERE iteration=? '
                         'AND EXISTS (SELECT 1 FROM iteration_fep_selection WHERE iteration=?)',
                         (iteration, iteration))


def request_md_cycle_retries(path, iteration, *, _api):
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if _api._md_retry_policy(conn, iteration):
            _api._request_md_retries(conn, iteration)


def request_authorized_md_retries(path, iteration, compound_ids, *, _api):
    """Queue explicit operator retries; workers still prove native termination."""
    import json
    import uuid
    ids = list(dict.fromkeys(compound_ids))
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                             (iteration,)).fetchone()
        if not saved or not set(ids) <= set(json.loads(saved[0])):
            raise ValueError('Manual MD retry must belong to the frozen selection')
        _api._ensure_score_retry_schema(conn)
        conn.execute('CREATE TABLE IF NOT EXISTS md_manual_retry_history ('
                     'iteration INTEGER NOT NULL,compound_id INTEGER NOT NULL,token TEXT NOT NULL,'
                     'previous_record TEXT,requested_at REAL NOT NULL,PRIMARY KEY(iteration,compound_id,token))')
        tokens = {}
        for cid in ids:
            row = conn.execute('SELECT state,failed_stage,failure_message,md_gbsa_score FROM compound '
                               'WHERE iteration=? AND id=?', (iteration,cid)).fetchone()
            if not row or row[3] is not None or row[:2] != (_api.State.FAILED,'md_gbsa'):
                raise ValueError(f'CMPID_{cid}: only unscored failed MD compounds can be retried')
            previous = conn.execute('SELECT * FROM score_restart_retry WHERE iteration=? '
                                    "AND stage='md_gbsa' AND compound_id=?", (iteration,cid)).fetchone()
            if previous and previous[4]:
                tokens[cid] = previous[3]
                continue
            token = uuid.uuid4().hex
            conn.execute('INSERT INTO md_manual_retry_history VALUES (?,?,?,?,?)',
                         (iteration,cid,token,json.dumps(previous),_api.time.time()))
            conn.execute("INSERT INTO score_restart_retry VALUES (?,'md_gbsa',?,?,1,?,?) "
                         'ON CONFLICT(iteration,stage,compound_id) DO UPDATE SET token=excluded.token,'
                         'pending=1,previous_state=excluded.previous_state,previous_failure=excluded.previous_failure',
                         (iteration,cid,token,row[0],row[2]))
            tokens[cid] = token
        return tokens


def restart_unstarted_md_selection(path, iteration, expected, settings, evidence, backup, *, _api):
    """Explicit operator recovery of an all-failed supervisor-startup selection.

    Caller holds driver/all-stage locks, verifies remote journals and archives
    local progress before starting the fresh run. Never an automatic retry.
    """
    import json
    import copy
    ids = expected['ids']
    old = expected['settings']
    if not ids or settings['root'] == old['root'] or settings['suite'] == old['suite']:
        raise RuntimeError('Startup recovery requires a fresh run and explicit changed execution installation')
    def science(value):
        value = copy.deepcopy(value)
        for key in ('root', 'helper', 'suite'):
            value.pop(key, None)
        if value.get('local_compute'):
            for key in ('root', 'helper'):
                value['local_compute'].pop(key, None)
        return value
    if science(old) != science(settings):
        raise RuntimeError('Startup recovery must preserve scientific settings, inputs and helpers')
    required = {(cid, replica) for cid in ids for replica in range(old['replicates'])}
    if len(evidence) != len(required) or {(r['id'], r['replica']) for r in evidence} != required:
        raise RuntimeError('Missing startup-failure evidence; no recovery')
    for entry in evidence:
        jobs = entry['jobs']
        if (len(jobs) != 1 or jobs[0].get('jobId') != entry['record'].get('job_id')
                or jobs[0].get('status') != 'FAILED' or jobs[0].get('timeStarted')
                or jobs[0].get('statusChangeReason') != 'JOB_SUPERVISOR_NOT_STARTED'):
            raise RuntimeError('Native MD started, active or uncertain; no startup recovery')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?', (iteration,)).fetchone()
        saved = dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None
        if saved != expected:
            raise RuntimeError('Frozen MD selection changed; recovery stopped')
        if conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0] != iteration:
            raise RuntimeError('Later compounds depend on this MD selection; recovery stopped')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_crem'").fetchone() and conn.execute(
                'SELECT 1 FROM iteration_crem WHERE iteration>?', (iteration,)).fetchone():
            raise RuntimeError('Later frozen generation depends on this MD selection; recovery stopped')
        for cid in ids:
            state = conn.execute('SELECT state,failed_stage,md_gbsa_score FROM compound WHERE id=? AND iteration=?', (cid,iteration)).fetchone()
            if state != (_api.State.FAILED, 'md_gbsa', None) or conn.execute(
                    'SELECT 1 FROM compound_md_gbsa_result WHERE compound_id=?', (cid,)).fetchone():
                raise RuntimeError('Only unscored failed MD compounds permit startup recovery')
        if _api.score_retry_requests(path, iteration, 'md_gbsa'):
            raise RuntimeError('An existing MD retry still requires recovery; no startup restart')
        backup = _api.Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite startup recovery backup: {backup}')
        with _api.sqlite3.connect(_api.Path(path).resolve().as_uri()+'?mode=ro', uri=True) as source:
            with _api.sqlite3.connect(backup) as target:
                source.backup(target)
        conn.execute('CREATE TABLE IF NOT EXISTS md_startup_restart_history ('
                     'id INTEGER PRIMARY KEY,iteration INTEGER NOT NULL,previous_selection TEXT NOT NULL,'
                     'replacement_settings TEXT NOT NULL,evidence TEXT NOT NULL,created REAL NOT NULL)')
        conn.execute('INSERT INTO md_startup_restart_history(iteration,previous_selection,replacement_settings,evidence,created) '
                     'VALUES (?,?,?,?,?)', (iteration,json.dumps(expected),json.dumps(settings),json.dumps(evidence),_api.time.time()))
        conn.execute('UPDATE iteration_md_gbsa_selection SET settings=? WHERE iteration=?', (json.dumps(settings,sort_keys=True),iteration))
        conn.executemany('UPDATE compound SET state=?,failed_stage=NULL,failure_message=NULL,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         ((_api.State.MD_GBSA_RUNNING,cid) for cid in ids))
        # Retain consumed automatic retry tokens: this grants one explicit new
        # attempt, without silently replenishing the automatic retry budget.
        for table, condition, params in (
                ('stage_timing', 'iteration=? AND stage=?', (iteration,'md-gbsa')),
                ('iteration_timing', 'iteration=?', (iteration,))):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                conn.execute(f'UPDATE {table} SET finished_at=NULL WHERE {condition}', params)
        if _api._md_retry_policy(conn, iteration):
            conn.execute('UPDATE iteration_md_retry_policy SET refresh_fep=1 WHERE iteration=?', (iteration,))
        return dict(ids=ids, settings=settings)


def _completed_md_ids(conn, iteration, *, _api):
    if 'md_gbsa_score' not in {r[1] for r in conn.execute('PRAGMA table_info(compound)')}:
        return set()
    return {cid for cid,score in conn.execute('SELECT id,md_gbsa_score FROM compound WHERE iteration=?',
                                             (iteration,)) if score is not None and _api.math.isfinite(score)}


def completed_md_ids(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return _api._completed_md_ids(conn,iteration)


def ensure_md_gbsa_schema(conn, *, _api):
    columns = {r[1] for r in conn.execute('PRAGMA table_info(compound)')}
    for name, kind in [('md_gbsa_score','REAL'), ('md_gbsa_std','REAL'), ('md_gbsa_snapshots','INTEGER')]:
        if name not in columns:
            conn.execute(f'ALTER TABLE compound ADD COLUMN {name} {kind}')
    conn.execute('CREATE TABLE IF NOT EXISTS iteration_md_gbsa_selection ('
                 'iteration INTEGER PRIMARY KEY, candidates TEXT NOT NULL, settings TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS compound_md_gbsa_result ('
                 'compound_id INTEGER PRIMARY KEY REFERENCES compound(id), result TEXT NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS md_gbsa_local_cleanup ('
                 'compound_id INTEGER PRIMARY KEY REFERENCES compound(id), '
                 'iteration INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0)')
    conn.execute('CREATE TABLE IF NOT EXISTS md_gbsa_remote_cleanup ('
                 'compound_id INTEGER PRIMARY KEY REFERENCES compound(id), '
                 'iteration INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0)')
    conn.execute('CREATE TABLE IF NOT EXISTS md_gbsa_run_cleanup ('
                 'iteration INTEGER PRIMARY KEY, request TEXT NOT NULL, '
                 'completed INTEGER NOT NULL DEFAULT 0)')


def md_gbsa_selection(path, iteration, *, _api):
    import json
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_gbsa_selection'").fetchone():
            return None
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?', (iteration,)).fetchone()
        return dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None


def _md_gbsa_completed_prime_rows(conn, iteration, *, _api):
    rows = conn.execute('SELECT id,prime_gbsa_score,state FROM compound WHERE iteration=? '
                        'AND prime_gbsa_score IS NOT NULL ORDER BY prime_gbsa_score,id', (iteration,)).fetchall()
    completed_states = (_api.State.PRIME_GBSA_DONE, _api.State.FEP_DONE, _api.State.MD_GBSA_DONE)
    if iteration == 0:
        completed_states += (_api.State.REFERENCE,)
    return [r for r in rows if _api.math.isfinite(r[1]) and r[2] in completed_states]


def _md_gbsa_ranked_rows(conn, iteration, prime_enabled, *, _api):
    if prime_enabled:
        rows = _api._md_gbsa_completed_prime_rows(conn, iteration)
        if rows:
            return 'prime_gbsa', _api._attraction_order(conn,iteration,'md_gbsa',rows)
    rows = conn.execute('SELECT id,amber_gbsa_score,docking_score,state,failed_stage '
                        'FROM compound WHERE iteration=?', (iteration,)).fetchall()
    completed = {_api.State.DOCKED, _api.State.PRIME_GBSA_DONE, _api.State.FEP_DONE, _api.State.MD_GBSA_DONE}
    if iteration == 0:
        completed.add(_api.State.REFERENCE)
    eligible = [r for r in rows if r[3] in completed or
                (r[3] == _api.State.FAILED and r[4] in {'amber_gbsa', 'prime_gbsa', 'md_gbsa', 'fep'})]
    for source, column in (('amber_gbsa', 1), ('docking', 2)):
        ranked = sorted((r for r in eligible if r[column] is not None and _api.math.isfinite(r[column])),
                        key=lambda r: (r[column], r[0]))
        if ranked:
            return source, _api._attraction_order(conn,iteration,'md_gbsa',[(r[0], r[column], r[3]) for r in ranked])
    return None, []


def _md_gbsa_upstream_reason(conn, iteration, target_count, prime_count, amber_keep_count, prime_enabled, *, _api):
    if iteration > 0:
        reason = _api._docking_completion_reason(_api._iteration_rows(conn, iteration), target_count, conn, iteration)
        if reason:
            return reason
    if amber_keep_count is not None:
        reason = _api._amber_completion_reason(conn, iteration, target_count, amber_keep_count)
        if reason:
            return reason
    if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND state IN (?,?,?,?)',
                    (iteration, _api.State.PRIME_GBSA_RUNNING, _api.State.AMBER_RUNNING,
                     _api.State.MD_GBSA_RUNNING, _api.State.FEP_RUNNING)).fetchone():
        return 'active upstream claims'
    if prime_enabled:
        if iteration == 0:
            if any(state != _api.State.FAILED and (score is None or not _api.math.isfinite(score))
                   for _, state, _, score in _api._iteration_rows(conn, 0)):
                return 'all reference Prime results are required'
        else:
            if _api._prime_gbsa_candidates(conn, iteration, prime_count, target_count, amber_keep_count):
                return 'final Prime candidates are unfinished'
            ranked = _api._prime_ranked_rows(conn, iteration, _api._iteration_rows(conn, iteration), amber_keep_count)
            ranked = _api._stage_selected_rows(conn, iteration, 'prime_gbsa', ranked, prime_count)
            if any(state != _api.State.FAILED and (score is None or not _api.math.isfinite(score))
                   for _, state, _, score in ranked):
                return 'finite final Prime results are required'
    return None


def md_gbsa_readiness_reason(path, iteration, *, target_count=1, prime_count=1,
                             amber_keep_count=None, prime_enabled=True, _api):
    """Check required work before inspecting source files or contacting hosts."""
    if _api.score_retry_requests(path, iteration, 'prime_gbsa'):
        return 'MD-GBSA waiting: Prime restart recovery pending'
    with _api.connect(path) as conn:
        reason = _api._md_gbsa_upstream_reason(conn, iteration, target_count, prime_count,
                                          amber_keep_count, prime_enabled)
        if reason:
            return 'MD-GBSA waiting: ' + reason
        if not _api._md_gbsa_ranked_rows(conn, iteration, prime_enabled)[1]:
            return ('MD-GBSA requires finite completed scoring results; no eligible compounds '
                    '(check drug-likeness rejections and upstream failures)')
    return None


def _md_gbsa_candidate_ids(conn, iteration, rows, count, ratio, *, _api):
    count = count if count is not None else max(1, _api.math.ceil(len(rows)*ratio))
    return [r[0] for r in _api._score_diverse_rows(conn, iteration, 'md_gbsa', rows, count)]


def md_gbsa_candidates(path, iteration, *, count=None, ratio=.5, prime_enabled=True, _api):
    """Preview inputs; the freeze transaction rechecks this exact source and order."""
    with _api.connect(path) as conn:
        source, rows = _api._md_gbsa_ranked_rows(conn, iteration, prime_enabled)
        saved = _api.md_gbsa_selection(path, iteration)
        if saved:
            source = saved['settings'].get('ranking_source', source)
            ids = saved['ids']
        else:
            ids = _api._md_gbsa_candidate_ids(conn, iteration, rows, count, ratio)
        selected = set(ids)
        names = {name: cid for cid, name in conn.execute(
            'SELECT id,name FROM compound WHERE iteration=?', (iteration,)) if cid in selected}
    return dict(ranking_source=source, ids=ids, reference_ids=names if iteration == 0 else None)


def freeze_md_gbsa_selection(path, iteration, settings, *, count=None, ratio=.5,
                             target_count=1, prime_count=1, amber_keep_count=None, prime_enabled=True, _api):
    """Recheck required stages, rank and claim once in the same transaction."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api.ensure_md_gbsa_schema(conn)
        saved = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?', (iteration,)).fetchone()
        if saved:
            return dict(ids=json.loads(saved[0]), settings=json.loads(saved[1]))
        if _api.score_retry_requests(path, iteration, 'prime_gbsa'):
            raise RuntimeError('MD-GBSA waiting for Prime restart recovery')
        reason = _api._md_gbsa_upstream_reason(conn, iteration, target_count, prime_count,
                                          amber_keep_count, prime_enabled)
        if reason:
            raise RuntimeError('MD-GBSA waiting: '+reason)
        source, rows = _api._md_gbsa_ranked_rows(conn, iteration, prime_enabled)
        if not rows:
            raise RuntimeError('MD-GBSA requires finite completed scoring results')
        ids = _api._md_gbsa_candidate_ids(conn, iteration, rows, count, ratio)
        if ('ranking_source' in settings and (settings['ranking_source'] != source
                or settings.get('ranking_ids') != ids)):
            raise RuntimeError('MD-GBSA ranking changed during input preparation; no compounds claimed')
        conn.execute('INSERT INTO iteration_md_gbsa_selection VALUES (?,?,?)',
                     (iteration,json.dumps(ids),json.dumps(settings,sort_keys=True)))
        for cid in ids:
            conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP '
                         'WHERE id=? AND md_gbsa_score IS NULL', (_api.State.MD_GBSA_RUNNING,cid))
        return dict(ids=ids,settings=settings)


def extend_reference_md_gbsa_selection(path, expected, settings, ids, *, _api):
    """Explicit operator extension after completion; never rerank/recompute scores.

    Caller holds generate/MD stage locks, verifies native retirement and backs up
    the database. New inputs use a fresh run; the old selection remains in history.
    This maintenance operation is never invoked by ordinary stage polling.
    """
    import json
    ids = list(ids)
    if not ids or any(type(cid) is not int for cid in ids) or len(set(ids)) != len(ids):
        raise ValueError('Additional reference IDs must be nonempty unique integers')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api.ensure_md_gbsa_schema(conn)
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=0').fetchone()
        saved = dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None
        if saved is None or saved != expected:
            raise RuntimeError('Reference MD selection changed; extension blocked')
        old = saved['settings']
        for key in ('protocol', 'replicates', 'source_sha256'):
            if old.get(key) != settings.get(key):
                raise RuntimeError('Reference MD scientific inputs/settings changed; extension blocked')
        if old['root'] == settings['root']:
            raise RuntimeError('Reference MD extension requires a fresh run directory')
        if old.get('local_compute') and (not settings.get('local_compute') or
                old['local_compute']['root'] == settings['local_compute']['root']):
            raise RuntimeError('Reference MD extension requires a fresh local run directory')
        if conn.execute('SELECT 1 FROM md_gbsa_local_cleanup WHERE iteration=0 AND completed=0').fetchone():
            raise RuntimeError('Reference MD cleanup is pending; extension blocked')
        if conn.execute('SELECT 1 FROM md_gbsa_remote_cleanup WHERE iteration=0 AND completed=0').fetchone():
            raise RuntimeError('Reference MD remote cleanup is pending; extension blocked')
        if conn.execute('SELECT 1 FROM md_gbsa_run_cleanup WHERE iteration=0 AND completed=0').fetchone():
            raise RuntimeError('Reference MD run cleanup is pending; extension blocked')
        rows = {r[0]: r for r in conn.execute(
            'SELECT id,md_gbsa_score,state,prime_gbsa_score FROM compound WHERE iteration=0')}
        for cid in saved['ids']:
            value = rows.get(cid)
            if (value is None or value[1] is None or not _api.math.isfinite(value[1])
                    or value[2] not in (_api.State.MD_GBSA_DONE, _api.State.FEP_DONE)):
                raise RuntimeError('Original reference MD work is incomplete; extension blocked')
        for cid in ids:
            value = rows.get(cid)
            if (cid in saved['ids'] or value is None or value[1] is not None
                    or value[2] not in (_api.State.REFERENCE, _api.State.PRIME_GBSA_DONE)
                    or value[3] is None or not _api.math.isfinite(value[3])):
                raise RuntimeError('Additional reference is already scored, active or ineligible')
        conn.execute('CREATE TABLE IF NOT EXISTS md_gbsa_selection_history ('
                     'id INTEGER PRIMARY KEY, iteration INTEGER NOT NULL, '
                     'candidates TEXT NOT NULL, settings TEXT NOT NULL, added_ids TEXT NOT NULL, '
                     'created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
        conn.execute('INSERT INTO md_gbsa_selection_history(iteration,candidates,settings,added_ids) VALUES (0,?,?,?)',
                     (row[0], row[1], json.dumps(ids)))
        combined = saved['ids'] + ids
        conn.execute('UPDATE iteration_md_gbsa_selection SET candidates=?,settings=? WHERE iteration=0',
                     (json.dumps(combined), json.dumps(settings, sort_keys=True)))
        conn.executemany('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         ((_api.State.MD_GBSA_RUNNING, cid) for cid in ids))
        return dict(ids=combined, settings=settings)


def md_gbsa_completion_reason(path, iteration, minimum=0, *, _api):
    if _api.score_retry_requests(path, iteration, 'md_gbsa'):
        return 'MD-GBSA restart recovery pending'
    selection = _api.md_gbsa_selection(path, iteration)
    if selection is None:
        return 'MD-GBSA candidates have not been selected'
    if _api.pending_md_remote_cleanup_ids(path, iteration):
        return 'MD-GBSA remote trajectory cleanup pending'
    cleanup = _api.md_run_cleanup_record(path, iteration)
    if cleanup is not None and not cleanup['completed']:
        return 'MD-GBSA remote run directory cleanup pending'
    with _api.connect(path) as conn:
        rows = {r[0]:r for r in conn.execute('SELECT id,md_gbsa_score,state,failed_stage FROM compound WHERE iteration=?', (iteration,))}
        if selection['settings'].get('local_compute') and conn.execute(
                'SELECT 1 FROM md_gbsa_local_cleanup WHERE iteration=? AND completed=0', (iteration,)).fetchone():
            return 'MD-GBSA Prime result collection/cleanup pending'
        policy = _api._md_retry_policy(conn, iteration)
        retried = ({r[0] for r in conn.execute("SELECT compound_id FROM score_restart_retry "
                    "WHERE iteration=? AND stage='md_gbsa' AND pending=0", (iteration,))}
                   if policy else set())
    scored = 0
    for cid in selection['ids']:
        row = rows.get(cid)
        if row is None:
            return f'MD-GBSA selected compound {cid} is missing'
        if row[1] is not None and _api.math.isfinite(row[1]):
            scored += 1
        elif row[2:] != (_api.State.FAILED,'md_gbsa'):
            return f'MD-GBSA still pending for compound {cid}'
        elif policy and cid not in retried:
            return f'MD-GBSA in-cycle retry required for compound {cid}'
    return f'MD-GBSA has {scored} finite results; need {minimum}' if scored < minimum else None


def store_md_gbsa_result(path, iteration, cid, result, *, _api):
    import json
    # Complete ensembles only; preserve every frame and Prime score.
    frames = result['snapshots']
    if (result.get('id') != cid or not frames or not all(_api.math.isfinite(f['score']) for f in frames)
            or not _api.math.isfinite(result['mean']) or not _api.math.isfinite(result['std'])):
        raise ValueError('Invalid or incomplete MD-GBSA result')
    settings = _api.md_gbsa_selection(path, iteration)
    if settings is None or cid not in settings['ids']:
        raise ValueError('MD-GBSA result is not in the frozen selection')
    protocol = settings['settings']['protocol']
    if len(frames) != protocol['snapshots'] * settings['settings']['replicates']:
        raise ValueError('Incomplete MD-GBSA ensemble')
    identities=[(f.get('replica',1),f.get('frame')) for f in frames]
    expected={(replica,frame) for replica in range(1,settings['settings']['replicates']+1)
              for frame in range(protocol['snapshots'])}
    if len(set(identities))!=len(frames) or set(identities)!=expected:
        raise ValueError('Duplicate or missing MD-GBSA frame identity')
    import statistics
    expected_std = statistics.stdev(f['score'] for f in frames) if len(frames)>1 else 0.0
    if not _api.math.isclose(expected_std,result['std'],abs_tol=1e-10):
        raise ValueError('MD-GBSA standard deviation does not match snapshot energies')
    if not _api.math.isclose(statistics.mean(f['score'] for f in frames),result['mean'],abs_tol=1e-10):
        raise ValueError('MD-GBSA mean does not match snapshot energies')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        old = conn.execute('SELECT result FROM compound_md_gbsa_result WHERE compound_id=?',(cid,)).fetchone()
        encoded=json.dumps(result,sort_keys=True)
        if old and old[0] != encoded:
            raise ValueError('Conflicting saved MD-GBSA result')
        conn.execute('INSERT OR IGNORE INTO compound_md_gbsa_result VALUES (?,?)',(cid,encoded))
        if settings['settings'].get('local_compute'):
            conn.execute('INSERT OR IGNORE INTO md_gbsa_local_cleanup(compound_id,iteration) VALUES (?,?)',
                         (cid,iteration))
        if (settings['settings'].get('ssh_host') and result.get('native') and
                len(result['native']) == settings['settings']['replicates'] and
                all(r.get('md', {}).get('job_id') for r in result['native'])):
            conn.execute('INSERT OR IGNORE INTO md_gbsa_remote_cleanup(compound_id,iteration) VALUES (?,?)',
                         (cid,iteration))
        conn.execute('UPDATE compound SET md_gbsa_score=?,md_gbsa_std=?,md_gbsa_snapshots=?,state=CASE WHEN fep_score IS NOT NULL THEN ? ELSE ? END, '
                     'failed_stage=NULL,failure_message=NULL,modified_at=CURRENT_TIMESTAMP WHERE id=? AND iteration=? '
                     'AND md_gbsa_score IS NULL',
                     (result['mean'],result['std'],len(frames),_api.State.FEP_DONE,_api.State.MD_GBSA_DONE,cid,iteration))


def pending_md_remote_cleanup_ids(path, iteration, *, _api):
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='md_gbsa_remote_cleanup'").fetchone():
            return set()
        return {r[0] for r in conn.execute(
            'SELECT compound_id FROM md_gbsa_remote_cleanup WHERE iteration=? AND completed=0', (iteration,))}


def md_run_cleanup_record(path, iteration, *, _api):
    import json
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='md_gbsa_run_cleanup'").fetchone():
            return None
        row = conn.execute('SELECT request,completed FROM md_gbsa_run_cleanup WHERE iteration=?',
                           (iteration,)).fetchone()
        return dict(request=json.loads(row[0]), completed=bool(row[1])) if row else None


def _md_run_cleanup_ready(conn, iteration, selection, *, _api):
    """Historical scores alone never authorize deleting an old working tree."""
    ids = set(selection['ids'])
    if not ids:
        return False
    rows = {row[0]: row[1:] for row in conn.execute(
        'SELECT c.id,c.md_gbsa_score,r.completed FROM compound c '
        'JOIN md_gbsa_remote_cleanup r ON r.compound_id=c.id '
        'WHERE c.iteration=? AND r.iteration=?', (iteration, iteration))}
    if not all(cid in rows and rows[cid][0] is not None and _api.math.isfinite(rows[cid][0])
               and rows[cid][1] == 1 for cid in ids):
        return False
    if conn.execute('SELECT 1 FROM md_gbsa_local_cleanup WHERE iteration=? AND completed=0',
                    (iteration,)).fetchone():
        return False
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='score_restart_retry'").fetchone():
        if conn.execute("SELECT 1 FROM score_restart_retry WHERE iteration=? AND stage='md_gbsa' "
                        'AND pending=1', (iteration,)).fetchone():
            return False
    return True


def md_run_cleanup_ready(path, iteration, *, _api):
    selection = _api.md_gbsa_selection(path, iteration)
    with _api.connect(path) as conn:
        return selection is not None and _api._md_run_cleanup_ready(conn, iteration, selection)


def begin_md_run_cleanup(path, iteration, request, *, _api):
    """Recheck all commits/cleanup acknowledgments and save intent atomically."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _api.ensure_md_gbsa_schema(conn)
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?',
                           (iteration,)).fetchone()
        selection = dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None
        if selection is None or selection != request['selection'] or not _api._md_run_cleanup_ready(conn, iteration, selection):
            raise RuntimeError('MD run cleanup requires all selected results committed and collected')
        encoded = json.dumps(request, sort_keys=True)
        old = conn.execute('SELECT request FROM md_gbsa_run_cleanup WHERE iteration=?', (iteration,)).fetchone()
        if old and old[0] != encoded:
            raise RuntimeError('MD run cleanup intent changed')
        conn.execute('INSERT OR IGNORE INTO md_gbsa_run_cleanup(iteration,request) VALUES (?,?)',
                     (iteration, encoded))


def finish_md_run_cleanup(path, iteration, request, *, _api):
    import json
    with _api.connect(path) as conn:
        updated = conn.execute('UPDATE md_gbsa_run_cleanup SET completed=1 WHERE iteration=? AND request=?',
                               (iteration, json.dumps(request, sort_keys=True))).rowcount
        if not updated:
            raise RuntimeError('MD run cleanup acknowledgment does not match saved intent')


def md_cleanup_result(path, iteration, cid, *, _api):
    import json
    with _api.connect(path) as conn:
        row = conn.execute('SELECT r.result,c.md_gbsa_score FROM compound_md_gbsa_result r '
                           'JOIN compound c ON c.id=r.compound_id WHERE c.id=? AND c.iteration=?',
                           (cid, iteration)).fetchone()
        if row and row[1] is not None and _api.math.isfinite(row[1]):
            result = json.loads(row[0])
            if result['mean'] == row[1]:
                return result
    return None


def finish_md_remote_cleanup(path, iteration, cid, *, _api):
    with _api.connect(path) as conn:
        conn.execute('UPDATE md_gbsa_remote_cleanup SET completed=1 WHERE compound_id=? AND iteration=? '
                     'AND EXISTS (SELECT 1 FROM compound WHERE id=? AND md_gbsa_score IS NOT NULL)',
                     (cid, iteration, cid))


def amber_cleanup_scores(path, iteration, ids, *, _api):
    wanted = set(ids)
    with _api.connect(path) as conn:
        return {cid: score for cid, score in conn.execute(
            'SELECT id,amber_gbsa_score FROM compound WHERE iteration=?', (iteration,))
                if cid in wanted and score is not None and _api.math.isfinite(score)}


def finish_md_local_cleanup(path, iteration, cid, *, _api):
    """Acknowledge worker-verified collection/deletion after scientific commit."""
    with _api.connect(path) as conn:
        conn.execute('UPDATE md_gbsa_local_cleanup SET completed=1 WHERE compound_id=? AND iteration=? '
                     'AND EXISTS (SELECT 1 FROM compound WHERE id=? AND md_gbsa_score IS NOT NULL)',
                     (cid,iteration,cid))


def pending_md_local_cleanup_ids(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return {row[0] for row in conn.execute(
            'SELECT compound_id FROM md_gbsa_local_cleanup WHERE iteration=? AND completed=0', (iteration,))}


def md_gbsa_rows(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return {r[0]:r for r in conn.execute('SELECT id,md_gbsa_score,state,failed_stage FROM compound WHERE iteration=?',(iteration,))}


def iteration_md_gbsa_elites(path, iteration, count, *, _api):
    reason = _api.md_gbsa_completion_reason(path,iteration,count)
    if reason:
        raise RuntimeError(reason)
    selection = _api.md_gbsa_selection(path,iteration)
    with _api.connect(path) as conn:
        rows=conn.execute('SELECT id,name,smiles,iteration,docking_score,md_gbsa_score FROM compound '
                          'WHERE iteration=? AND md_gbsa_score IS NOT NULL ORDER BY md_gbsa_score,id',(iteration,)).fetchall()
    return [r for r in rows if r[0] in selection['ids'] and _api.math.isfinite(r[5])][:count]
