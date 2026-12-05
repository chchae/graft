"""Reporting SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations


def insert_reference_compounds(conn, references, *, _api):
    """Import supplied finite reference energies independently of execution settings."""
    _api.ensure_md_gbsa_schema(conn)
    conn.executemany(
        'INSERT INTO compound (name,smiles,iteration,dG_exp,docking_score,'
        'prime_gbsa_score,amber_gbsa_score,md_gbsa_score,state) '
        "VALUES (?,?,?,?,?,?,?,?,'reference')", references)


def reference_score_records(path, *, _api):
    """Original reference identities and committed ensembles for file export."""
    import json
    with _api.connect(path) as conn:
        rows = conn.execute('SELECT id,name,smiles,amber_gbsa_score,prime_gbsa_score,md_gbsa_score '
                            'FROM compound WHERE iteration=0 ORDER BY id').fetchall()
        results = (dict(conn.execute('SELECT r.compound_id,r.result FROM compound_md_gbsa_result r '
                                     'JOIN compound c ON c.id=r.compound_id WHERE c.iteration=0'))
                   if conn.execute("SELECT 1 FROM sqlite_master WHERE name='compound_md_gbsa_result'").fetchone() else {})
    fields = ('id','name','smiles','amber_gbsa_score','prime_gbsa_score','md_gbsa_score')
    return [dict(zip(fields,r), result=json.loads(results[r[0]]) if r[0] in results else None) for r in rows]


def mark_reference_cache_import(conn, *, _api):
    """A failed initialization must retry cache restoration before any claims."""
    conn.execute('CREATE TABLE IF NOT EXISTS reference_score_cache_import ('
                 'id INTEGER PRIMARY KEY CHECK(id=1),pending INTEGER NOT NULL)')
    conn.execute('INSERT OR IGNORE INTO reference_score_cache_import VALUES (1,1)')


def reference_cache_import_pending(path, *, _api):
    with _api.connect(path) as conn:
        return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='reference_score_cache_import'").fetchone()
                    and conn.execute('SELECT 1 FROM reference_score_cache_import WHERE id=1 AND pending=1').fetchone())


def _finish_reference_cache_import(conn, *, _api):
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='reference_score_cache_import'").fetchone():
        conn.execute('UPDATE reference_score_cache_import SET pending=0 WHERE id=1')


def finish_reference_cache_import(path, *, _api):
    with _api.connect(path) as conn:
        _api._finish_reference_cache_import(conn)


def restore_reference_score_records(path, updates, md, *, _api):
    """Atomically seed only fresh reference rows; never alter live scientific work."""
    import json
    from graft.reference_scores import validate_result
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        rows = {r[1]:r for r in conn.execute('SELECT id,name,smiles,state,iteration FROM compound')}
        if any(r[3:] != (_api.State.REFERENCE,0) for r in rows.values()):
            raise RuntimeError('Reference cache import requires a fresh, unclaimed reference database')
        if _api.md_gbsa_selection(path,0) is not None:
            raise RuntimeError('Reference cache cannot replace an existing MD selection')
        updated_names = set()
        for name, item in updates.items():
            if name not in rows or rows[name][2] != item['smiles']:
                raise ValueError('Cached reference identity does not match SQLite')
            changed = False
            for column, score in item['scores'].items():
                if column not in ('amber_gbsa_score','prime_gbsa_score'):
                    raise ValueError('Invalid reference score field')
                if score is not None:
                    if isinstance(score,bool) or not isinstance(score,(int,float)) or not _api.math.isfinite(score):
                        raise ValueError('Cached reference score must be finite')
                    conn.execute(f'UPDATE compound SET {column}=? WHERE id=?', (score,rows[name][0]))
                    changed = True
            if changed:
                updated_names.add(name)
        if md is not None:
            _api.ensure_md_gbsa_schema(conn)
            names = md['names']
            if not names or len(set(names)) != len(names) or not set(names) <= set(rows):
                raise ValueError('Invalid cached reference MD selection')
            ids = [rows[name][0] for name in names]
            updated_names.update(names)
            settings = md['settings']
            conn.execute('INSERT INTO iteration_md_gbsa_selection VALUES (0,?,?)',
                         (json.dumps(ids),json.dumps(settings,sort_keys=True)))
            for name, cid in zip(names,ids):
                result = dict(md['results'][name])
                validate_result(result, settings)
                # Retain energies and full frame provenance; old native JobIds
                # do not own work or cleanup in this new project.
                for key in ('native','remote_root','local_compute'):
                    result.pop(key,None)
                result.update(id=cid, source_reference_cache=settings['reference_score_cache'],
                              reference_cache_original_id=result.get('id'))
                conn.execute('INSERT INTO compound_md_gbsa_result VALUES (?,?)',
                             (cid,json.dumps(result,sort_keys=True)))
                conn.execute('UPDATE compound SET md_gbsa_score=?,md_gbsa_std=?,md_gbsa_snapshots=?,state=? WHERE id=?',
                             (result['mean'],result['std'],len(result['snapshots']),_api.State.MD_GBSA_DONE,cid))
        _api._finish_reference_cache_import(conn)
        return len(updated_names)


def distribution_snapshot(path, iteration=None, *, _api):
    """Read one consistent diagnostic snapshot, without migrations or claims."""
    import json

    conn = _api.sqlite3.connect(_api.Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    conn.row_factory = _api.sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('PRAGMA busy_timeout=30000')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('BEGIN')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(compound)')}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        wanted = ['id', 'name', 'smiles', 'iteration', 'state', 'failed_stage',
                  'docking_score', 'amber_gbsa_score', 'prime_gbsa_score', 'fep_score',
                  'sa_score', *_api.RDK_DESCRIPTOR_TYPES]
        fields = ','.join(f'c.{name}' if name in columns else f'NULL AS {name}' for name in wanted)
        selected = 's.passed' if 'compound_druglike_selection' in tables else 'NULL'
        join = ('LEFT JOIN compound_druglike_selection s ON s.compound_id=c.id'
                if 'compound_druglike_selection' in tables else '')
        rows = [dict(row) for row in conn.execute(
            f'SELECT {fields}, {selected} AS druglike_selected FROM compound c {join} '
            'WHERE c.iteration>=0 AND (? IS NULL OR c.iteration<=?) ORDER BY c.iteration,c.id',
            (iteration, iteration))]
        scaffolds = {}
        if 'iteration_scaffold' in tables:
            scaffolds = {row[0]: json.loads(row[1]) for row in conn.execute(
                'SELECT iteration,snapshot FROM iteration_scaffold '
                'WHERE ? IS NULL OR iteration<=? ORDER BY iteration', (iteration, iteration))}
        return rows, scaffolds
    finally:
        conn.close()


def stage_summary_results(path, iteration, stage, *, _api):
    """Read result identities for display only; never claim or change work."""
    with _api.connect(path) as conn:
        rows = conn.execute(
            'SELECT id,state,failed_stage,docking_score,amber_gbsa_score,prime_gbsa_score,md_gbsa_score '
            'FROM compound WHERE iteration=?', (iteration,),
        ).fetchall()
    failure_stage = {'prime_gbsa': 'prime_gbsa', 'amber-gbsa': 'amber_gbsa', 'md-gbsa':'md_gbsa'}.get(stage, stage)
    failures = {cid for cid, state, failed, *_ in rows
                if failed == failure_stage and (state == _api.State.FAILED or stage == 'amber-gbsa')}
    if stage == 'generate':
        successes = {row[0] for row in rows if row[1] not in {_api.State.SA_REJECTED, _api.State.DRUGLIKE_REJECTED}}
        if _api.uses_raw_generation(path, iteration):
            successes = {row[0] for row in rows}
    elif stage == 'ligprep':
        advanced = {_api.State.LIGPREPPED, _api.State.GLIDE_RUNNING, _api.State.DOCKED,
                    _api.State.AMBER_RUNNING, _api.State.PRIME_GBSA_RUNNING, _api.State.PRIME_GBSA_DONE,
                    _api.State.FEP_RUNNING, _api.State.FEP_DONE, _api.State.MD_GBSA_RUNNING, _api.State.MD_GBSA_DONE}
        successes = {cid for cid, state, failed, *_ in rows
                     if state in advanced or
                     (state == _api.State.FAILED and failed in {'glide', 'amber_gbsa', 'prime_gbsa', 'fep'})}
    else:
        column = {'glide': 3, 'amber-gbsa': 4, 'prime_gbsa': 5, 'md-gbsa':6}[stage]
        successes = {row[0] for row in rows
                     if row[column] is not None and _api.math.isfinite(row[column])}
    return successes, failures - successes


def stage_timeout_failed_ids(path, iteration, stage, *, _api):
    """Count only persisted stage failures with explicit calculation deadlines."""
    import re
    if stage == 'glide':
        return _api.glide_timeout_failed_ids(path, iteration)
    failure_stage = {'amber-gbsa': 'amber_gbsa', 'md-gbsa': 'md_gbsa'}.get(stage, stage)
    with _api.connect(path) as conn:
        rows = conn.execute(
            'SELECT id,failure_message FROM compound WHERE iteration=? AND failed_stage=?',
            (iteration, failure_stage),
        ).fetchall()
    # Poll/transport deadlines are not evidence that a scientific calculation
    # exhausted its runtime. Valid checkpoint scores are excluded by the caller.
    communication = re.compile(r'\b(?:ssh|connection|socket|polling|poll|status query)\b|'
                               r'timed out waiting|TimeoutExpired', re.I)
    deadline = re.compile(r'\bTIMEOUT\b|\btime[ -]limit\b|\bwall[ -]?time\b.*\bexceed|'
                          r'\b(?:calculation|job|charge generation|minimization|runtime)\b'
                          r'.*\b(?:timed out|exceeded)\b', re.I)
    return {cid for cid, message in rows if message and deadline.search(message)
            and not communication.search(message)}


def start_stage_timer(path, iteration, stage, *, _api):
    """Keep the first supervised stage start across polls and driver restarts."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'CREATE TABLE IF NOT EXISTS stage_timing ('
            'iteration INTEGER NOT NULL, stage TEXT NOT NULL, started_at REAL NOT NULL, '
            'finished_at REAL, PRIMARY KEY (iteration, stage))'
        )
        conn.execute(
            'INSERT INTO stage_timing(iteration,stage,started_at) VALUES (?,?,?) '
            'ON CONFLICT(iteration,stage) DO NOTHING', (iteration, stage, _api.time.time()),
        )


def finish_stage_timer(path, iteration, stage, *, _api):
    """Record verified full-stage completion once, including wait/restart downtime."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'UPDATE stage_timing SET finished_at=COALESCE(finished_at, ?) '
            'WHERE iteration=? AND stage=?', (_api.time.time(), iteration, stage),
        )
        row = conn.execute(
            'SELECT started_at,finished_at FROM stage_timing WHERE iteration=? AND stage=?',
            (iteration, stage),
        ).fetchone()
        if row is None:
            raise RuntimeError(f'Iteration {iteration} stage {stage} has no start time')
        return max(0, row[1] - row[0])


def stage_elapsed(path, iteration, stage, *, _api):
    """Read the persisted full-stage clock without resetting it on each poll."""
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='stage_timing'").fetchone():
            return None
        row = conn.execute(
            'SELECT started_at,finished_at FROM stage_timing WHERE iteration=? AND stage=?',
            (iteration, stage),
        ).fetchone()
    if row is None:
        return None
    return max(0., (row[1] if row[1] is not None else _api.time.time()) - row[0])


def start_iteration_timer(path, iteration, *, _api):
    """Persist the original start across driver restarts; preserve old results."""
    now = _api.time.time()
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            "CREATE TABLE IF NOT EXISTS iteration_timing ("
            "iteration INTEGER PRIMARY KEY, started_at REAL NOT NULL, "
            "finished_at REAL, start_source TEXT NOT NULL)"
        )
        existing = conn.execute(
            'SELECT started_at FROM iteration_timing WHERE iteration=?', (iteration,)
        ).fetchone()
        if existing:
            return existing[0]
        # Existing iterations predate the timer: report an explicitly estimated
        # duration from their earliest compound creation (SQLite UTC timestamps).
        earliest = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compound'").fetchone():
            earliest = conn.execute(
                "SELECT MIN(CAST(strftime('%s', created_at) AS REAL)) "
                "FROM compound WHERE iteration=?", (iteration,)
            ).fetchone()[0]
        started = min(now, earliest) if earliest is not None else now
        conn.execute(
            'INSERT INTO iteration_timing(iteration,started_at,start_source) VALUES (?,?,?)',
            (iteration, started, 'compound_created_at' if earliest is not None else 'driver'),
        )
        return started


def finish_iteration_timer(path, iteration, *, _api):
    """Checkpoint verified completion once; include wait/recovery/downtime."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'UPDATE iteration_timing SET finished_at=COALESCE(finished_at, ?) WHERE iteration=?',
            (_api.time.time(), iteration),
        )
        row = conn.execute(
            'SELECT started_at,finished_at,start_source FROM iteration_timing WHERE iteration=?',
            (iteration,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f'Iteration {iteration} has no start time')
        return max(0, row[1] - row[0]), row[2] == 'compound_created_at'


def reference_prime_gbsa_completion_reason(path, *, _api):
    """All references need a score or terminal failure, independent of top-N."""
    if _api.score_retry_requests(path, 0, 'prime_gbsa'):
        return 'Prime restart recovery pending'
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compound'").fetchone():
            return None
        rows = _api._iteration_rows(conn, 0)
        md_done = _api._completed_md_ids(conn,0)
    pending = sum(cid not in md_done and state != _api.State.FAILED and score is None for cid, state, _, score in rows)
    running = sum(state == _api.State.PRIME_GBSA_RUNNING for _, state, _, _ in rows)
    if running:
        return f'reference prime_gbsa still running for {running} compounds'
    if md_done:
        return None
    return f'{pending} reference compounds await prime_gbsa results' if pending else None


def fep_candidate_iterations(path, *, _api):
    with _api.connect(path) as conn:
        return [row[0] for row in conn.execute(
            'SELECT DISTINCT iteration FROM compound WHERE iteration>0 AND '
            '(prime_gbsa_score IS NOT NULL OR amber_gbsa_score IS NOT NULL OR docking_score IS NOT NULL) ORDER BY iteration')]


def fep_selection_pending(path, iteration, count, *, _api):
    import json
    with _api.connect(path) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_fep_selection'").fetchone():
            saved = conn.execute('SELECT candidates FROM iteration_fep_selection WHERE iteration=?', (iteration,)).fetchone()
            if saved:
                ids = {item['id'] for item in json.loads(saved[0])}
                return any(cid in ids and score is None for cid, score in conn.execute(
                    'SELECT id,fep_score FROM compound WHERE iteration=?', (iteration,)))
        for column in ('prime_gbsa_score', 'amber_gbsa_score', 'docking_score'):
            rows = conn.execute(f'SELECT id,{column},fep_score FROM compound WHERE iteration=?', (iteration,)).fetchall()
            ranked = sorted((row for row in rows if row[1] is not None and _api.math.isfinite(row[1])),
                            key=lambda row: (row[1], row[0]))
            ranked = _api._attraction_order(conn, iteration, 'fep', ranked)
            if ranked:
                return any(row[2] is None for row in _api._score_diverse_rows(conn, iteration, 'fep', ranked, count))
    return False


def fep_candidates(path, iteration, count, *, target_count=1, prime_count=None,
                   amber_keep_count=None, for_import=False, docking_only=False, _api):
    """Freeze one score source and candidate list; never compare unlike energies."""
    import json
    if iteration <= 0:
        raise ValueError('FEP candidate selection requires iteration > 0')
    md = _api.md_gbsa_selection(path,iteration)
    if md is not None and not for_import:
        reason = _api.md_gbsa_completion_reason(path,iteration)
        if reason:
            raise RuntimeError('FEP waiting: '+reason)
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_fep_selection ('
                     'iteration INTEGER PRIMARY KEY,ranking_source TEXT NOT NULL,candidates TEXT NOT NULL)')
        saved = conn.execute('SELECT ranking_source,candidates FROM iteration_fep_selection WHERE iteration=?',
                             (iteration,)).fetchone()
        rows = conn.execute('SELECT id,name,smiles,docking_score,amber_gbsa_score,prime_gbsa_score,fep_score,state,md_gbsa_score '
                            'FROM compound WHERE iteration=? ORDER BY id', (iteration,)).fetchall()
        refresh = (_api._md_retry_policy(conn, iteration) and conn.execute(
            'SELECT refresh_fep FROM iteration_md_retry_policy WHERE iteration=?', (iteration,)).fetchone()[0]
                   and not for_import and md is not None)
        if saved and refresh:
            if saved[0] != 'md' or any(row[6] is not None for row in rows):
                raise RuntimeError('Existing FEP selection has imported scores or predates MD; '
                                   'explicit reconciliation required')
            conn.execute('CREATE TABLE IF NOT EXISTS iteration_fep_selection_history ('
                         'iteration INTEGER NOT NULL,archived_at INTEGER NOT NULL,'
                         'ranking_source TEXT NOT NULL,candidates TEXT NOT NULL,'
                         'PRIMARY KEY(iteration,archived_at))')
            conn.execute('INSERT INTO iteration_fep_selection_history VALUES (?,?,?,?)',
                         (iteration, _api.time.time_ns(), saved[0], saved[1]))
            saved = None
        if saved:
            source, selected = saved[0], json.loads(saved[1])
            if md is not None and source != 'md' and not for_import and not docking_only:
                raise RuntimeError('Existing frozen FEP selection predates MD; explicit reconciliation required')
        else:
            if for_import and _api._uses_raw_generation(conn, iteration):
                return []  # Imports cannot implicitly select an unexported raw iteration.
            if not for_import:
                reason = _api._docking_completion_reason(_api._iteration_rows(conn, iteration), target_count, conn, iteration)
                if reason:
                    raise RuntimeError(f'FEP waiting: {reason}')
                if _api._uses_raw_generation(conn, iteration):
                    if (not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone()
                            or not conn.execute('SELECT 1 FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone()):
                        raise RuntimeError('FEP waiting for drug likeness')
                if any(row[7] in {_api.State.AMBER_RUNNING, _api.State.PRIME_GBSA_RUNNING} for row in rows):
                    raise RuntimeError('FEP waiting for active Amber/Prime claims')
                if amber_keep_count is not None:
                    reason = _api._amber_completion_reason(conn, iteration, target_count, amber_keep_count)
                    if reason:
                        raise RuntimeError(f'FEP waiting: {reason}')
                if prime_count is not None and _api._prime_gbsa_candidates(conn, iteration, prime_count,
                                                                target_count, amber_keep_count):
                    raise RuntimeError('FEP waiting for unfinished Prime candidates')
            selected, source = [], 'docking'
            sources = [('prime', 5)] if for_import else [('prime', 5), ('amber', 4), ('docking', 3)]
            if docking_only and not for_import:
                sources = [('docking', 3)]
            elif md is not None:
                source = 'md'
                sources = [('md',8)]
            for name, column in sources:
                eligible = [row for row in rows if row[column] is not None and _api.math.isfinite(row[column])
                            and (md is None or docking_only or row[0] in md['ids'])]
                if eligible:
                    eligible.sort(key=lambda row: (row[column], row[0]))
                    eligible = _api._attraction_order(conn,iteration,'fep',eligible)
                    source = name
                    # Saved selections return above; imports retain legacy score-only behavior.
                    chosen = eligible[:count] if for_import else _api._score_diverse_rows(conn, iteration, 'fep', eligible, count)
                    selected = [dict(id=row[0], ranking_score=row[column]) for row in chosen]
                    break
            conn.execute('INSERT INTO iteration_fep_selection VALUES (?,?,?) '
                         'ON CONFLICT(iteration) DO UPDATE SET '
                         'ranking_source=excluded.ranking_source,candidates=excluded.candidates',
                         (iteration, source, json.dumps(selected)))
            if refresh:
                conn.execute('UPDATE iteration_md_retry_policy SET refresh_fep=0 WHERE iteration=?',
                             (iteration,))
        by_id = {row[0]: row for row in rows}
        fields = ['id', 'name', 'smiles', 'docking_score', 'amber_gbsa_score', 'prime_gbsa_score', 'fep_score', 'state', 'md_gbsa_score']
        result = []
        for item in selected:
            if item['id'] not in by_id:
                raise RuntimeError('Frozen FEP candidate is missing from its iteration')
            result.append(dict(zip(fields, by_id[item['id']]), ranking_source=source,
                               ranking_score=item['ranking_score']))
        return result


def store_fep_scores(path, updates, allowed_ids, *, _api):
    """Validate and import the entire batch without changing other scientific scores."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if set(updates) - set(allowed_ids):
            raise ValueError('FEP scores include IDs outside the selected candidate set')
        for cid, score in updates.items():
            if not _api.math.isfinite(score):
                raise ValueError(f'FEP score for {cid} must be finite')
            row = conn.execute('SELECT fep_score FROM compound WHERE id=? AND iteration>0', (cid,)).fetchone()
            if row is None:
                raise ValueError(f'Unknown FEP candidate {cid}')
            if row[0] is not None and row[0] != score:
                raise ValueError(f'Conflicting existing FEP score for {cid}')
        for cid, score in updates.items():
            conn.execute("UPDATE compound SET fep_score=?,state=?,modified_at=CURRENT_TIMESTAMP "
                         'WHERE id=? AND fep_score IS NULL', (score, _api.State.FEP_DONE, cid))
        return len(updates)
