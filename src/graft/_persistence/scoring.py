"""Scoring SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations


def _docking_completion_reason(rows, target_count, conn=None, iteration=None, *, _api):
    if conn is not None:
        reason = _api._generation_readiness_reason(conn, iteration, target_count)
        if reason:
            return reason
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_retry'").fetchone():
            if conn.execute("SELECT 1 FROM glide_license_retry WHERE iteration=? AND state!='done' LIMIT 1",
                            (iteration,)).fetchone():
                return 'Glide license retry queue pending'
        if _api._glide_license_inspection_pending(conn, iteration):
            return 'Glide license failure inspection pending'
        if _api._glide_shared_publication_pending(conn, iteration):
            return 'Glide shared pose publication pending'
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_timeout_collection'").fetchone():
            if conn.execute('SELECT 1 FROM glide_timeout_collection WHERE iteration=? AND completed=0',
                            (iteration,)).fetchone():
                return 'Glide timeout result collection pending'
    elif len(rows) < target_count:
        return f"generation incomplete ({len(rows)}/{target_count} compounds)"
    unfinished = sum(state in _api._PRE_DOCKING_STATES for _, state, _, _ in rows)
    if unfinished:
        return f"{unfinished} compounds still awaiting LigPrep/Glide completion"
    return None


def docking_completion_reason(path, iteration, target_count, *, _api):
    """Wait for the entire iteration, including retryable upstream work."""
    with _api.connect(path) as conn:
        return _api._docking_completion_reason(_api._iteration_rows(conn, iteration), target_count, conn, iteration)


def stage_is_running(path, stage, *, _api):
    try:
        with _api.stage_lock(path, stage):
            return False
    except RuntimeError:
        return True


def upstream_completion_reason(path, iteration, target_count, stage,
                               synthetic_enabled=False, *, _api):
    """Require a full iteration and finished upstream workers before starting."""
    upstream = ['generate', 'druglike', 'synthetic_feasibility'] if stage == 'ligprep' else ['generate', 'druglike', 'synthetic_feasibility', 'ligprep']
    for worker in upstream:
        if _api.stage_is_running(path, worker):
            return f'{worker} worker still running'
    reason = _api.druglike_completion_reason(path, iteration)
    if reason:
        return reason
    with _api.connect(path) as conn:
        rows = _api._iteration_rows(conn, iteration)
        reason = _api._generation_readiness_reason(conn, iteration, target_count)
        if reason:
            return reason
        blocked = {_api.State.SYNTHETIC_RUNNING}
        if stage == 'glide':
            blocked.update((_api.State.GENERATED, _api.State.LIGPREP_RUNNING))
        if any(state in blocked for _, state, _, _ in rows):
            return 'upstream compounds still pending or running'
        if synthetic_enabled and conn.execute(
            'SELECT 1 FROM compound WHERE iteration=? AND state NOT IN (?,?,?) '
            'AND synthetic_feasibility IS NULL LIMIT 1', (iteration, _api.State.FAILED, _api.State.SA_REJECTED, _api.State.DRUGLIKE_REJECTED)
        ).fetchone():
            return 'synthetic feasibility assessment incomplete'
    return None


def reset_unsubmitted_prime_gbsa(path, iteration, protected_ids=(), *, _api):
    """Recover claims without a durable submission; caller holds prime_gbsa lock."""
    protected = set(protected_ids)
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        ids = [cid for (cid,) in conn.execute(
            'SELECT id FROM compound WHERE iteration=? AND state=? AND prime_gbsa_score IS NULL',
            (iteration, _api.State.PRIME_GBSA_RUNNING)) if cid not in protected]
        for cid in ids:
            conn.execute('UPDATE compound SET state=?, modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         (_api.State.REFERENCE if iteration == 0 else _api.State.DOCKED, cid))
        return ids


def _attraction_policy(conn, iteration, stage, *, _api):
    import json
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_attraction_point'").fetchone():
        return None
    row = conn.execute('SELECT point,distances,source,source_sha256 FROM iteration_attraction_point '
                       'WHERE iteration=? AND stage=?', (iteration,stage)).fetchone()
    return (dict(point=json.loads(row[0]) if row[0] is not None else None,
                 distances=json.loads(row[1]),source=row[2],source_sha256=row[3]) if row else None)


def attraction_policy(path, iteration, stage, *, _api):
    with _api.connect(path) as conn:
        return _api._attraction_policy(conn, iteration, stage)


def freeze_glide_pose_policy(path, iteration, point, *, _api):
    """Freeze pose selection once; already scored iterations retain legacy reduction."""
    import json
    from graft.glide_pose_selection import validate_point
    point = validate_point(point)
    if iteration < 1:
        return None
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_attraction_point ('
                     'iteration INTEGER NOT NULL,stage TEXT NOT NULL,point TEXT,distances TEXT NOT NULL,'
                     'source TEXT,source_sha256 TEXT,PRIMARY KEY(iteration,stage))')
        saved = _api._attraction_policy(conn, iteration, 'glide_pose')
        if saved is not None:
            return saved['point']
        if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND docking_score IS NOT NULL LIMIT 1',
                        (iteration,)).fetchone():
            point = None
        conn.execute('INSERT INTO iteration_attraction_point VALUES (?,?,?,?,?,?)',
                     (iteration,'glide_pose',json.dumps(point) if point is not None else None,'{}',None,None))
        return list(point) if point is not None else None


def _attraction_input_rows(conn, iteration, *, _api):
    rows = conn.execute('SELECT id,name,docking_score FROM compound WHERE iteration=? ORDER BY id',
                        (iteration,)).fetchall()
    return [r for r in rows if iteration == 0 or (r[2] is not None and _api.math.isfinite(r[2]))]


def attraction_input_rows(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return _api._attraction_input_rows(conn, iteration)


def _attraction_stage_started(conn, iteration, stage, *, _api):
    if (conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_score_selection'").fetchone()
            and conn.execute('SELECT 1 FROM iteration_score_selection WHERE iteration=? AND stage=?',
                             (iteration, stage)).fetchone()):
        return True
    column, state = {'amber_gbsa':('amber_gbsa_score',_api.State.AMBER_RUNNING),
                     'prime_gbsa':('prime_gbsa_score',_api.State.PRIME_GBSA_RUNNING),
                     'md_gbsa':('md_gbsa_score',_api.State.MD_GBSA_RUNNING),
                     'fep':('fep_score',_api.State.FEP_RUNNING)}[stage]
    if conn.execute(f'SELECT 1 FROM compound WHERE iteration=? AND '
                    f'({column} IS NOT NULL OR state=? OR failed_stage=?) LIMIT 1',
                    (iteration,state,stage)).fetchone():
        return True
    table = {'md_gbsa':'iteration_md_gbsa_selection','fep':'iteration_fep_selection'}.get(stage)
    return bool(table and conn.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone()
                and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=?',(iteration,)).fetchone())


def attraction_stage_started(path, iteration, stage, *, _api):
    with _api.connect(path) as conn:
        return _api._attraction_stage_started(conn, iteration, stage)


def freeze_attraction_policy(path, iteration, stage, point, distances, source=None, source_sha256=None,
                             expected_rows=None, *, _api):
    """Freeze a stage's pose preference before atomic candidate ranking/claims."""
    import json
    if stage not in {'amber_gbsa','prime_gbsa','md_gbsa','fep'}:
        raise ValueError('Unknown attraction-point selection stage')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_attraction_point ('
                     'iteration INTEGER NOT NULL,stage TEXT NOT NULL,point TEXT,distances TEXT NOT NULL,'
                     'source TEXT,source_sha256 TEXT,PRIMARY KEY(iteration,stage))')
        saved = _api._attraction_policy(conn, iteration, stage)
        if saved is not None:
            return saved
        if point is not None:
            if _api._attraction_stage_started(conn, iteration, stage):
                raise RuntimeError('Downstream selection started during attraction-point preparation')
            if expected_rows is not None and _api._attraction_input_rows(conn, iteration) != expected_rows:
                raise RuntimeError('Glide inputs/scores changed during attraction-point preparation')
            if set(distances) != {str(r[0]) for r in _api._attraction_input_rows(conn, iteration)}:
                raise ValueError('Attraction-point measurements do not cover the exact source population')
            if any(isinstance(x,bool) or not isinstance(x,(int,float)) or not _api.math.isfinite(x) or x < 0
                   for x in distances.values()):
                raise ValueError('Invalid attraction-point distance')
        conn.execute('INSERT INTO iteration_attraction_point VALUES (?,?,?,?,?,?)',
                     (iteration,stage,json.dumps(point) if point is not None else None,
                      json.dumps(distances,sort_keys=True),source,source_sha256))
        return _api._attraction_policy(conn, iteration, stage)


def _attraction_order(conn, iteration, stage, rows, *, _api):
    """Stable two-tier preference; retain the caller's scientific score order."""
    policy = _api._attraction_policy(conn, iteration, stage)
    if policy is None or policy['point'] is None:
        return rows
    distances = policy['distances']
    if any(str(row[0]) not in distances for row in rows):
        raise RuntimeError('Missing frozen attraction-point measurement; selection blocked')
    return sorted(rows, key=lambda row: distances[str(row[0])] > 2.0)


def attraction_order_ids(path, iteration, stage, ids, *, _api):
    with _api.connect(path) as conn:
        return [r[0] for r in _api._attraction_order(conn,iteration,stage,[(cid,) for cid in ids])]


def _score_diverse_rows(conn, iteration, stage, ranked, count, *, _api):
    """Preserve contact tiers and score-source order while diversifying each tier."""
    from graft.chemistry.selection import score_diverse_ids
    if iteration == 0:
        return ranked[:count]
    policy = _api._attraction_policy(conn, iteration, stage)
    tiers = [ranked]
    if policy is not None and policy['point'] is not None:
        distances = policy['distances']
        if any(str(r[0]) not in distances for r in ranked):
            raise RuntimeError('Missing frozen attraction-point measurement; selection blocked')
        tiers = [[r for r in ranked if distances[str(r[0])] <= 2.0],
                 [r for r in ranked if distances[str(r[0])] > 2.0]]
    smiles = dict(conn.execute('SELECT id,smiles FROM compound WHERE iteration=?', (iteration,)))
    selected = []
    for tier in tiers:
        remaining = count - len(selected)
        if remaining <= 0:
            break
        ids = set(score_diverse_ids([(r[0], smiles[r[0]]) for r in tier], remaining,
                                   diversify_below_twice=stage=='prime_gbsa'))
        selected.extend(r for r in tier if r[0] in ids)
    return selected


def _stage_selected_rows(conn, iteration, stage, ranked, count, *, freeze=False, _api):
    """Amber/Prime shortlist ownership, independent of claims and partial results."""
    import json
    from graft.chemistry.selection import POLICY, PRIME_POLICY
    if iteration == 0:
        return ranked[:count]
    saved = None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_score_selection'").fetchone():
        saved = conn.execute('SELECT candidates FROM iteration_score_selection '
                             'WHERE iteration=? AND stage=?', (iteration, stage)).fetchone()
    if saved:
        ids = json.loads(saved[0])
        by_id = {r[0]: r for r in ranked}
        if any(cid not in by_id for cid in ids):
            raise RuntimeError('Frozen stage candidate is missing from its scoring population; no refill')
        return [by_id[cid] for cid in ids]
    legacy = _api._attraction_stage_started(conn, iteration, stage)
    selected = ranked[:count] if legacy else _api._score_diverse_rows(conn, iteration, stage, ranked, count)
    selection_policy = 'legacy_score_order' if legacy else PRIME_POLICY if stage=='prime_gbsa' else POLICY
    if freeze and selected:
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_score_selection ('
                     'iteration INTEGER NOT NULL,stage TEXT NOT NULL,requested_count INTEGER NOT NULL,'
                     'policy TEXT NOT NULL,candidates TEXT NOT NULL,PRIMARY KEY(iteration,stage))')
        conn.execute('INSERT INTO iteration_score_selection VALUES (?,?,?,?,?)',
                     (iteration, stage, count, selection_policy,
                      json.dumps([r[0] for r in selected])))
        print(f'Iteration {iteration}: {stage} selection frozen; candidates={len(ranked)}, '
              f'selected={len(selected)}; policy={selection_policy}.', flush=True)
    return selected


def amber_keep_count(args, *, _api):
    return getattr(args, 'amber_keep_count', 500) if getattr(args, 'amber_gbsa_enabled', False) else None


def generation_completion_reason(args, iteration, elite_count, *, _api):
    if getattr(args, 'generation_method', None) == 'crem':
        with _api.connect(args.db_path) as conn:
            if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND state IN (?,?) LIMIT 1',
                            (iteration, _api.State.MD_GBSA_RUNNING, _api.State.FEP_RUNNING)).fetchone():
                return 'Existing MD-GBSA/FEP claims still running'
    options = {} if getattr(args, 'prime_gbsa_enabled', True) else {'prime_enabled': False}
    return _api.iteration_completion_reason(args.db_path, iteration, args.target_count,
                                       args.prime_gbsa_input_count, elite_count, _api.amber_keep_count(args), **options)


def _amber_rows(conn, iteration, keep_count=None, *, freeze=False, _api):
    rows = conn.execute(
        'SELECT id,name,state,docking_score,amber_gbsa_score,prime_gbsa_score,fep_score,failed_stage '
        'FROM compound WHERE iteration=? AND (iteration=0 OR docking_score IS NOT NULL) ORDER BY id',
        (iteration,),
    ).fetchall()
    if iteration == 0:
        return _api._attraction_order(conn,iteration,'amber_gbsa',rows)
    if keep_count is None:
        return rows
    # Rank the final Glide population before excluding scored/failed/claimed
    # rows: they retain their positions and cannot trigger lower-ranked refill.
    ranked = sorted((r for r in rows if _api.math.isfinite(r[3])), key=lambda r: (r[3],r[0]))
    ranked = _api._attraction_order(conn,iteration,'amber_gbsa',ranked)
    return _api._stage_selected_rows(conn, iteration, 'amber_gbsa', ranked, keep_count, freeze=freeze)


def _remember_amber_failure(conn, cid, message, *, _api):
    conn.execute('CREATE TABLE IF NOT EXISTS amber_failure ('
                 'compound_id INTEGER PRIMARY KEY REFERENCES compound(id),message TEXT NOT NULL)')
    conn.execute('INSERT INTO amber_failure VALUES (?,?) ON CONFLICT(compound_id) DO NOTHING',
                 (cid, message or 'Amber calculation failed'))


def _amber_failure_ids(conn, iteration, *, _api):
    ids = {row[0] for row in conn.execute(
        "SELECT id FROM compound WHERE iteration=? AND failed_stage='amber_gbsa'", (iteration,))}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='amber_failure'").fetchone():
        ids.update(row[0] for row in conn.execute('SELECT c.id FROM compound c JOIN amber_failure f '
                                                 'ON f.compound_id=c.id WHERE c.iteration=?', (iteration,)))
    return ids


def _amber_completion_reason(conn, iteration, target_count, keep_count=500, *, _api):
    reason = _api._docking_completion_reason(_api._iteration_rows(conn, iteration), target_count, conn, iteration) if iteration > 0 else None
    if reason:
        return reason
    running = sum(r[2] == _api.State.AMBER_RUNNING for r in _api._amber_rows(conn, iteration))
    if running:
        # A saved legacy all-pose run may include compounds outside the new
        # Glide shortlist. Its claims still require recovery, never abandonment.
        return f'{running} compounds still running Amber GBSA screening'
    rows = _api._amber_rows(conn, iteration, keep_count)
    failed_ids = _api._amber_failure_ids(conn, iteration)
    pending = sum(
        state == _api.State.AMBER_RUNNING or
        (state != _api.State.FAILED and cid not in failed_ids and (score is None or not _api.math.isfinite(score)))
        for cid, _, state, _, score, _, _, failed_stage in rows
    )
    return f'{pending} compounds await Amber GBSA screening' if pending else None


def amber_completion_reason(path, iteration, target_count, keep_count=500, *, _api):
    with _api.connect(path) as conn:
        return _api._amber_completion_reason(conn, iteration, target_count, keep_count)


def _prime_ranked_rows(conn, iteration, rows, amber_keep_count, *, _api):
    docking = sorted((r for r in rows if r[2] is not None and _api.math.isfinite(r[2])), key=lambda r: (r[2], r[0]))
    if iteration == 0:
        return _api._attraction_order(conn,iteration,'prime_gbsa',docking)
    scores = {r[0]: r[4] for r in _api._amber_rows(conn, iteration, amber_keep_count)
              if r[4] is not None and _api.math.isfinite(r[4])}
    if not scores:
        return _api._attraction_order(conn,iteration,'prime_gbsa',docking)
    ranked = sorted((r for r in rows if r[0] in scores), key=lambda r:(scores[r[0]],r[2],r[0]))
    return _api._attraction_order(conn,iteration,'prime_gbsa',ranked)


def prime_selection_rows(path, iteration, count, amber_keep_count=None, *, _api):
    with _api.connect(path) as conn:
        ranked = _api._prime_ranked_rows(conn, iteration, _api._iteration_rows(conn, iteration), amber_keep_count)
        ranked = _api._stage_selected_rows(conn, iteration, 'prime_gbsa', ranked, count)
        names = dict(conn.execute('SELECT id,name FROM compound WHERE iteration=?', (iteration,)))
        return [(r[0], names[r[0]], r[2]) for r in ranked]


def claim_amber_candidates(path, iteration, target_count, keep_count=500, *, _api):
    """Atomically rank the final Glide top-N, then claim its unscored members."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if iteration > 0 and _api._docking_completion_reason(_api._iteration_rows(conn, iteration), target_count, conn, iteration):
            return []
        failed_ids = _api._amber_failure_ids(conn, iteration)
        rows = [r for r in _api._amber_rows(conn, iteration, keep_count, freeze=True)
                if r[2] in ((_api.State.REFERENCE, _api.State.DOCKED, _api.State.PRIME_GBSA_DONE, _api.State.FEP_DONE) if iteration == 0
                            else (_api.State.DOCKED, _api.State.PRIME_GBSA_DONE, _api.State.FEP_DONE)) and r[4] is None
                and r[0] not in failed_ids]
        for cid, *_ in rows:
            conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         (_api.State.AMBER_RUNNING, cid))
        return [r[0] for r in rows]


def reset_unsubmitted_amber(path, iteration, *, _api):
    """Only call with the Amber stage lock and no durable local submission."""
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'UPDATE compound SET state=CASE WHEN fep_score IS NOT NULL THEN ? '
            'WHEN prime_gbsa_score IS NOT NULL THEN ? ELSE ? END,modified_at=CURRENT_TIMESTAMP '
            'WHERE iteration=? AND state=?',
            (_api.State.FEP_DONE, _api.State.PRIME_GBSA_DONE, _api.State.REFERENCE if iteration == 0 else _api.State.DOCKED, iteration, _api.State.AMBER_RUNNING))


def amber_rankings(path, iteration, keep_count=None, *, _api):
    with _api.connect(path) as conn:
        rows = [(r[0], r[1], r[3], r[4], r[5])
                for r in _api._amber_rows(conn, iteration, keep_count)
                if r[4] is not None and _api.math.isfinite(r[4])]
        ranked = sorted(rows, key=lambda r: (r[3], r[2] if r[2] is not None else float('-inf'), r[0]))
        return ranked[:keep_count] if keep_count is not None else ranked


def amber_identity_rows(path, iteration, ids, *, _api):
    wanted = set(ids)
    with _api.connect(path) as conn:
        return [tuple(r) for r in conn.execute(
            'SELECT id,name,smiles FROM compound WHERE iteration=? ORDER BY id', (iteration,)) if r[0] in wanted]


def failed_amber_retry_ids(path, iteration, allowed_ids, *, _api):
    """Select only unscored, terminal Amber failures from an owned finished run."""
    allowed = set(allowed_ids)
    with _api.connect(path) as conn:
        return [r[0] for r in conn.execute(
            'SELECT id FROM compound WHERE iteration=? AND state=? AND failed_stage=? '
            'AND amber_gbsa_score IS NULL ORDER BY id', (iteration, _api.State.FAILED, 'amber_gbsa'))
                if r[0] in allowed]


def store_amber_results(path, iteration, results, allowed_ids, *, retry_run_id=None, _api):
    """Validate the whole batch before committing; never overwrite Prime/FEP scores."""
    allowed = set(allowed_ids)
    if len({r['id'] for r in results}) != len(results):
        raise ValueError('Duplicate Amber result IDs')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        updated = 0
        for result in results:
            cid = result['id']
            if isinstance(cid, bool) or not isinstance(cid, int) or cid < 1:
                raise ValueError(f'Invalid Amber compound ID: {cid}')
            row = conn.execute(
                'SELECT amber_gbsa_score,state,prime_gbsa_score,fep_score,failed_stage,failure_message '
                'FROM compound WHERE id=? AND iteration=?',
                (cid, iteration),
            ).fetchone()
            if cid not in allowed or row is None:
                raise ValueError(f'Unsubmitted Amber compound: {cid}')
            score = result.get('score')
            error = result.get('error')
            if ((score is None) == (error is None)
                    or (score is not None and (isinstance(score, bool)
                        or not isinstance(score, (float, int)) or not _api.math.isfinite(score)))
                    or (error is not None and (not isinstance(error, str) or not error.strip()))):
                raise ValueError(f'Invalid Amber result: {cid}')
            if row[0] is not None and score is not None and row[0] != score:
                raise ValueError(f'Conflicting Amber score: {cid}')
            if row[0] is not None:
                continue
            if retry_run_id is not None:
                import json
                if row[1:2] != (_api.State.FAILED,) or row[4] != 'amber_gbsa':
                    raise ValueError(f'Amber retry refuses to change a live/unrelated compound: {cid}')
                conn.execute('CREATE TABLE IF NOT EXISTS amber_retry_result ('
                             'run_id TEXT NOT NULL,compound_id INTEGER NOT NULL REFERENCES compound(id),'
                             'previous_failure TEXT,result_json TEXT NOT NULL,'
                             'created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,'
                             'PRIMARY KEY(run_id,compound_id))')
                conn.execute('INSERT INTO amber_retry_result(run_id,compound_id,previous_failure,result_json) '
                             'VALUES (?,?,?,?) ON CONFLICT(run_id,compound_id) DO NOTHING',
                             (retry_run_id, cid, row[5], json.dumps(result, allow_nan=False)))
            state = _api.State.FEP_DONE if row[3] is not None else _api.State.PRIME_GBSA_DONE if row[2] is not None else _api.State.REFERENCE if iteration == 0 else _api.State.DOCKED
            if score is not None:
                updated += conn.execute(
                    'UPDATE compound SET amber_gbsa_score=?,state=CASE WHEN state=? THEN ? ELSE state END,'
                    'modified_at=CURRENT_TIMESTAMP WHERE id=?',
                    (score, _api.State.AMBER_RUNNING, state, cid),
                ).rowcount
                if retry_run_id is not None:
                    conn.execute('UPDATE compound SET state=?,failed_stage=NULL,failure_message=NULL WHERE id=?',
                                 (state, cid))
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='amber_failure'").fetchone():
                        conn.execute('DELETE FROM amber_failure WHERE compound_id=?', (cid,))
            else:
                # Terminal parameterization/calculation failures cannot supply a ranking score.
                _api._remember_amber_failure(conn, cid, error)
                conn.execute('UPDATE compound SET state=?,failed_stage=?,failure_message=?,'
                             'modified_at=CURRENT_TIMESTAMP WHERE id=? AND state=?',
                             (state if row[2] is not None else _api.State.FAILED, 'amber_gbsa', error,
                              cid, _api.State.AMBER_RUNNING))
        return updated


def _prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count=None, *, freeze=False, _api):
    rows = _api._iteration_rows(conn, iteration)
    md_done = _api._completed_md_ids(conn,iteration)
    if md_done:
        return []
    if any(state == _api.State.AMBER_RUNNING for _, state, _, _ in rows):
        return []
    if iteration == 0:
        if amber_keep_count is not None and _api._amber_completion_reason(conn, iteration, target_count, amber_keep_count):
            return []
        return [cid for cid, state, _, score in _api._attraction_order(conn,iteration,'prime_gbsa',rows)
                if cid not in md_done and score is None and state in (_api.State.REFERENCE, _api.State.DOCKED)]
    if iteration < 0 or _api._docking_completion_reason(rows, target_count, conn, iteration) is not None:
        return []
    if amber_keep_count is not None and _api._amber_completion_reason(conn, iteration, target_count, amber_keep_count):
        return []
    docked = _api._prime_ranked_rows(conn, iteration, rows, amber_keep_count)
    docked = _api._stage_selected_rows(conn, iteration, 'prime_gbsa', docked, count, freeze=freeze)
    amber_failed = {row[0] for row in conn.execute(
        "SELECT id FROM compound WHERE iteration=? AND state=? AND failed_stage='amber_gbsa'",
        (iteration, _api.State.FAILED))}
    return [cid for cid, state, _, score in docked
            if cid not in md_done and score is None and (state == _api.State.DOCKED or cid in amber_failed)]


def prime_gbsa_candidates(path: str | Path, iteration: int, count: int,
                      target_count: int = 1, amber_keep_count=None, *, _api) -> list[int]:
    """Select unscored final top-N only after all upstream work has finished."""
    with _api.connect(path) as conn:
        return _api._prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count)


def claim_prime_gbsa_candidates(path, iteration, count, target_count, amber_keep_count=None, *, _api):
    """Check completion, rank and claim in one SQLite write transaction."""
    with _api.connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = _api._prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count, freeze=True)
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for cid, message in conn.execute(
                    f"SELECT id,failure_message FROM compound WHERE id IN ({marks}) AND failed_stage='amber_gbsa'", batch):
                _api._remember_amber_failure(conn, cid, message)
            conn.execute(
                f"UPDATE compound SET state=?, failed_stage=NULL, failure_message=NULL, "
                f"modified_at=CURRENT_TIMESTAMP WHERE id IN ({marks})",
                [_api.State.PRIME_GBSA_RUNNING, *batch],
            )
        return ids


def iteration_completion_reason(path, iteration, target_count, input_count, elite_count, amber_keep_count=None,
                                *, prime_enabled=True, _api):
    """Return a blocking reason until docking and all selected GBSA work finish.

    Terminal failures count as processed, but cannot supply an elite. Docked
    compounds outside the final top-N need no GBSA result. A single SQLite read
    keeps the readiness decision consistent with the persisted workflow state.
    """
    with _api.connect(path) as conn:
        rows = _api._iteration_rows(conn, iteration)
        running_amber = sum(state == _api.State.AMBER_RUNNING for _, state, _, _ in rows)
        if running_amber:
            return f'{running_amber} compounds still running Amber GBSA screening'
        if amber_keep_count is not None:
            reason = _api._amber_completion_reason(conn, iteration, target_count, amber_keep_count)
            if reason:
                return reason
        reason = _api._docking_completion_reason(rows, target_count, conn, iteration)
        docked = _api._prime_ranked_rows(conn, iteration, rows, amber_keep_count)
        docked = _api._stage_selected_rows(conn, iteration, 'prime_gbsa', docked, input_count)
        md_done = _api._completed_md_ids(conn,iteration)
        amber_failed = {row[0] for row in conn.execute(
            "SELECT id FROM compound WHERE iteration=? AND state=? AND failed_stage='amber_gbsa'",
            (iteration, _api.State.FAILED))}
    if reason is not None:
        return reason
    running = sum(state == _api.State.PRIME_GBSA_RUNNING for _, state, _, _ in rows)
    if running:
        return f"prime_gbsa still running for {running} compounds"
    if not prime_enabled:
        if any(state == _api.State.MD_GBSA_RUNNING for _, state, _, _ in rows):
            return 'Existing MD-GBSA claims still running'
        valid = sum(score is not None and _api.math.isfinite(score) for _, _, score, _ in rows)
        return f'only {valid}/{elite_count} finite Glide scores for elite selection' if valid < elite_count else None
    pending = sum(
        not md_done and (state != _api.State.FAILED or cid in amber_failed) and (score is None or not _api.math.isfinite(score))
        for cid, state, _, score in docked
    )
    if pending:
        ranking = 'Amber' if amber_keep_count is not None else 'docking'
        return f"final {ranking} top-{input_count} has {pending} unfinished prime_gbsa results"
    valid = sum(score is not None and _api.math.isfinite(score) for _, _, _, score in rows)
    if valid < elite_count:
        return f"only {valid}/{elite_count} valid prime_gbsa results for elite selection"
    return None


def iteration_prime_gbsa_elites(path, iteration, count, *, _api):
    """Select lowest finite GBSA scores from exactly the completed iteration."""
    with _api.connect(path) as conn:
        rows = conn.execute(
            "SELECT id,name,smiles,iteration,docking_score,prime_gbsa_score FROM compound "
            "WHERE iteration=? AND prime_gbsa_score IS NOT NULL "
            "ORDER BY prime_gbsa_score ASC, docking_score ASC, id ASC",
            (iteration,),
        ).fetchall()
    return [row for row in rows if _api.math.isfinite(row[5])][:count]


def mark_prime_gbsa_atomtyping_failures(path, compound_ids, message, *, _api):
    """Preserve scores and later states when recording permanent Prime failures."""
    ids = sorted(set(compound_ids))
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    with _api.connect(path) as conn:
        cursor = conn.execute(
            f"UPDATE compound SET state=?, failed_stage='prime_gbsa', failure_message=?, "
            f"modified_at=CURRENT_TIMESTAMP WHERE id IN ({marks}) "
            "AND prime_gbsa_score IS NULL AND state IN (?, ?)",
            [_api.State.FAILED, message, *ids, _api.State.DOCKED, _api.State.PRIME_GBSA_RUNNING],
        )
        return cursor.rowcount


def prime_gbsa_submission_rows(path, compound_ids, *, _api):
    """Inspect saved submission identity against the current project database."""
    ids = sorted(set(compound_ids))
    rows = {}
    with _api.connect(path) as conn:
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for cid, iteration, state, score in conn.execute(
                f"SELECT id,iteration,state,prime_gbsa_score FROM compound WHERE id IN ({marks})", batch
            ):
                rows[cid] = (iteration, state, score)
    return rows


def has_running_prime_gbsa(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return conn.execute('SELECT 1 FROM compound WHERE iteration=? AND state=? LIMIT 1',
                            (iteration, _api.State.PRIME_GBSA_RUNNING)).fetchone() is not None


def prime_gbsa_progress_counts(path, iteration, *, _api):
    """Read iteration-wide running claims and finite persisted GBSA results."""
    with _api.connect(path) as conn:
        rows = conn.execute('SELECT state,prime_gbsa_score FROM compound WHERE iteration=?',
                            (iteration,)).fetchall()
    running = sum(state == _api.State.PRIME_GBSA_RUNNING for state, _ in rows)
    saved = sum(score is not None and _api.math.isfinite(score) for _, score in rows)
    return running, saved


def prime_gbsa_scored_ids(path, iteration, *, _api):
    """IDs whose finite Prime scores may be paired with native coordinates."""
    with _api.connect(path) as conn:
        rows = conn.execute('SELECT id,prime_gbsa_score FROM compound WHERE iteration=? ORDER BY id',
                            (iteration,)).fetchall()
    return [cid for cid, score in rows if score is not None and _api.math.isfinite(score)]


def stage_completion_reason(path, iteration, stage, target_count, input_count,
                            synthetic_enabled=False, amber_keep_count=None, prime_enabled=True, *, _api):
    """Driver readiness from persisted state, never worker exit status alone."""
    if stage == 'prime_gbsa' and _api.score_retry_requests(path, iteration, 'prime_gbsa'):
        return 'Prime restart recovery pending'
    if stage == 'md-gbsa':
        if _api.md_gbsa_selection(path, iteration) is None:
            reason = _api.md_gbsa_readiness_reason(path, iteration, target_count=target_count,
                                            prime_count=input_count, amber_keep_count=amber_keep_count,
                                            prime_enabled=prime_enabled)
            if reason:
                return reason
        return _api.md_gbsa_completion_reason(path, iteration)
    if stage == 'prime_gbsa-recovery':
        return 'Existing Prime claims still running' if _api.has_running_prime_gbsa(path, iteration) else None
    if stage == 'amber-gbsa-recovery':
        with _api.connect(path) as conn:
            return ('Existing Amber claims still running' if any(
                state == _api.State.AMBER_RUNNING for _, state, _, _ in _api._iteration_rows(conn, iteration)) else None)
    if stage == 'amber-gbsa':
        return _api.amber_completion_reason(path, iteration, target_count,
                                       amber_keep_count if amber_keep_count is not None else 500)
    if stage == 'prime_gbsa' and iteration == 0:
        return _api.reference_prime_gbsa_completion_reason(path)
    if stage == 'prime_gbsa':
        # Ending a single iteration does not require enough elites for N+1.
        return _api.iteration_completion_reason(path, iteration, target_count, input_count, 0, amber_keep_count)
    if stage == 'fep':
        # Current FEP stage exports candidates; no automated calculation exists.
        return None
    if stage == 'druglike':
        return _api.druglike_completion_reason(path, iteration)
    if stage in {'synthetic', 'ligprep', 'glide'}:
        reason = _api.druglike_completion_reason(path, iteration)
        if reason:
            return reason
    with _api.connect(path) as conn:
        rows = _api._iteration_rows(conn, iteration)
        reason = _api._generation_readiness_reason(conn, iteration, target_count)
        if reason:
            return reason
        if stage == 'generate':
            return None
        if stage == 'synthetic':
            pending = conn.execute(
                'SELECT COUNT(*) FROM compound WHERE iteration=? AND state NOT IN (?,?,?) '
                'AND (synthetic_feasibility IS NULL OR sa_score IS NULL OR state=?)',
                (iteration, _api.State.FAILED, _api.State.SA_REJECTED, _api.State.DRUGLIKE_REJECTED, _api.State.SYNTHETIC_RUNNING),
            ).fetchone()[0]
            return f'{pending} compounds await synthetic assessment' if pending else None
        if stage == 'ligprep':
            blocked = {_api.State.GENERATED, _api.State.SYNTHETIC_RUNNING, _api.State.LIGPREP_RUNNING}
            pending = sum(state in blocked for _, state, _, _ in rows)
            if pending:
                return f'{pending} compounds await LigPrep completion'
            if synthetic_enabled and conn.execute(
                'SELECT 1 FROM compound WHERE iteration=? AND state NOT IN (?,?,?) '
                'AND synthetic_feasibility IS NULL LIMIT 1', (iteration, _api.State.FAILED, _api.State.SA_REJECTED, _api.State.DRUGLIKE_REJECTED)
            ).fetchone():
                return 'synthetic assessment incomplete'
            return None
        if stage == 'glide':
            return _api._docking_completion_reason(rows, target_count, conn, iteration)
    raise ValueError(f'Unknown stage: {stage}')


def glide_timeout_failed_ids(path, iteration, *, _api):
    """Original compounds still failed after a recorded Glide runtime timeout."""
    with _api.connect(path) as conn:
        rows = conn.execute(
            'SELECT id,docking_score FROM compound WHERE iteration=? AND state=? '
            "AND failed_stage='glide' AND failure_message LIKE 'Glide job exceeded %s;%'",
            (iteration, _api.State.FAILED),
        ).fetchall()
    return {cid for cid, score in rows if score is None or not _api.math.isfinite(score)}
