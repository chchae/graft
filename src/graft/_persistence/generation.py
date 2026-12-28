"""Generation SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations
from graft._persistence.legacy_hooks import legacy_hooks


def restart_calculation_stage(path, iteration, *, _api):
    """The latest cycle resumes at its last entered GBSA stage, never by folder alone."""
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='compound'").fetchone():
            return None
        if conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0] != iteration:
            return None
        if _api._completed_md_ids(conn,iteration):
            return 'md-gbsa'
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_gbsa_selection'").fetchone():
            if conn.execute('SELECT 1 FROM iteration_md_gbsa_selection WHERE iteration=?',(iteration,)).fetchone():
                return 'md-gbsa'
        for stage,state,column in [('prime_gbsa',_api.State.PRIME_GBSA_RUNNING,'prime_gbsa_score'),
                                   ('amber-gbsa',_api.State.AMBER_RUNNING,'amber_gbsa_score')]:
            if conn.execute(f'SELECT 1 FROM compound WHERE iteration=? AND '
                            f'({column} IS NOT NULL OR state=? OR failed_stage=?) LIMIT 1',
                            (iteration,state,stage.replace('-','_'))).fetchone():
                return stage
    return None


def running_calculation_stages(path, iteration, *, _api):
    mapping = {_api.State.LIGPREP_RUNNING:'ligprep',_api.State.GLIDE_RUNNING:'glide',
               _api.State.AMBER_RUNNING:'amber-gbsa',_api.State.PRIME_GBSA_RUNNING:'prime_gbsa'}
    with _api.connect(path) as conn:
        return {mapping[state] for (state,) in conn.execute('SELECT DISTINCT state FROM compound WHERE iteration=?',
                                                           (iteration,)) if state in mapping}


def request_latest_score_retries(args, requested=None, *, _api):
    """Prime retries on restart; MD has one retry for the entire cycle."""
    import json
    import uuid
    with _api.connect(args.db_path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='compound'").fetchone():
            return None
        latest = conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0]
    if (latest is not None and (requested is None or requested == latest)
            and _api.md_gbsa_selection(args.db_path, latest) is not None):
        _api.enable_md_cycle_retries(args.db_path, latest)
    with _api.connect(args.db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compound'").fetchone():
            return None
        latest = conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0]
        if latest is None or (requested is not None and requested != latest):
            return None
        _api._ensure_score_retry_schema(conn)
        rows = {r[0]:r for r in conn.execute('SELECT id,state,failed_stage,failure_message,'
                        'prime_gbsa_score,md_gbsa_score FROM compound WHERE iteration=?',(latest,))}
        selected = {}
        saved = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_gbsa_selection'").fetchone():
            saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',(latest,)).fetchone()
            if saved:
                selected['md_gbsa'] = json.loads(saved[0])
        md_done = _api._completed_md_ids(conn,latest)
        if saved or md_done:
            # The frozen MD stage already owns this cycle; do not backfill Prime.
            conn.execute("UPDATE score_restart_retry SET pending=0 WHERE iteration=? AND stage='prime_gbsa'",(latest,))
        elif getattr(args,'prime_gbsa_enabled',True):
            ranked = _api._prime_ranked_rows(conn,latest,_api._iteration_rows(conn,latest),_api.amber_keep_count(args))
            ranked = _api._stage_selected_rows(conn, latest, 'prime_gbsa', ranked, args.prime_gbsa_input_count)
            selected['prime_gbsa'] = list(rows) if latest == 0 else [r[0] for r in ranked]
        for cid in md_done:
            conn.execute("UPDATE score_restart_retry SET pending=0 WHERE iteration=? AND stage='prime_gbsa' AND compound_id=?",(latest,cid))
        for stage, ids in selected.items():
            for cid in ids:
                row = rows.get(cid)
                if not row or row[4 if stage=='prime_gbsa' else 5] is not None:
                    continue
                if stage=='prime_gbsa' and cid in md_done:
                    continue
                # Upstream failures and live/uncertain claims retain ownership.
                if row[1] != _api.State.FAILED or row[2] != stage:
                    continue
                if stage == 'md_gbsa' and conn.execute(
                        'SELECT 1 FROM score_restart_retry WHERE iteration=? AND stage=? AND compound_id=?',
                        (latest, stage, cid)).fetchone():
                    continue
                conn.execute('INSERT INTO score_restart_retry VALUES (?,?,?,?,1,?,?) '
                             'ON CONFLICT(iteration,stage,compound_id) DO UPDATE SET '
                             'token=CASE WHEN pending=1 THEN token ELSE excluded.token END,'
                             'pending=1,previous_state=excluded.previous_state,previous_failure=excluded.previous_failure',
                             (latest,stage,cid,uuid.uuid4().hex,row[1],row[3]))
        pending = conn.execute('SELECT 1 FROM score_restart_retry WHERE iteration=? AND pending=1',(latest,)).fetchone()
        return latest if pending else None


def finish_score_retry(path, iteration, stage, cid, token, *, rearm=True, _api):
    """Rearm only the requested missing score; leave successful results intact."""
    column = {'prime_gbsa':'prime_gbsa_score','md_gbsa':'md_gbsa_score'}[stage]
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute('SELECT 1 FROM score_restart_retry WHERE iteration=? AND stage=? '
                            'AND compound_id=? AND token=? AND pending=1',(iteration,stage,cid,token)).fetchone():
            return
        state = _api.State.MD_GBSA_RUNNING if stage=='md_gbsa' else (_api.State.REFERENCE if iteration==0 else _api.State.DOCKED)
        if rearm and (stage!='prime_gbsa' or not _api._completed_md_ids(conn,iteration)):
            conn.execute(f'UPDATE compound SET state=?,failed_stage=NULL,failure_message=NULL,'
                         f'modified_at=CURRENT_TIMESTAMP WHERE id=? AND iteration=? AND {column} IS NULL '
                         'AND state=? AND failed_stage=?',(state,cid,iteration,_api.State.FAILED,stage))
        conn.execute('UPDATE score_restart_retry SET pending=0 WHERE iteration=? AND stage=? AND compound_id=? AND token=?',
                     (iteration,stage,cid,token))


def _iteration_rows(conn, iteration, *, _api):
    return conn.execute(
        "SELECT id,state,docking_score,prime_gbsa_score FROM compound WHERE iteration=?",
        (iteration,),
    ).fetchall()


def _crem_record(conn, iteration, *, _api):
    import json
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_crem'").fetchone():
        return None
    row = conn.execute('SELECT plan,state,population_count,stop_reason FROM iteration_crem WHERE iteration=?',
                       (iteration,)).fetchone()
    return dict(plan=json.loads(row[0]),state=row[1],population_count=row[2],stop_reason=row[3]) if row else None


def crem_generation(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return _api._crem_record(conn, iteration)


def crem_iterations(path, *, _api):
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_crem'").fetchone():
            return []
        return [r[0] for r in conn.execute('SELECT iteration FROM iteration_crem ORDER BY iteration')]


def crem_pending_iteration(path, *, _api):
    for iteration in _api.crem_iterations(path):
        if _api.crem_generation(path, iteration)['state'] != _api.Growth.DONE:
            return iteration
    return None


def _generation_readiness_reason(conn, iteration, target_count, *, _api):
    saved = _api._crem_record(conn, iteration)
    count = conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]
    if saved is not None:
        if saved['state'] != _api.Growth.DONE:
            return 'CReM generation/import incomplete'
        if count != saved['population_count']:
            if count == 0 and saved['population_count']:
                return 'Deleted CReM population requires verified workspace recovery'
            raise RuntimeError(f'Frozen CReM population changed for iteration {iteration} '
                               f"(expected={saved['population_count']}, actual={count}); "
                               'existing results retained. Restore the original population or explicitly '
                               'reconcile a confirmed deletion after backing up and checking native jobs.')
        return None
    return f'generation incomplete ({count}/{target_count} compounds)' if count < target_count else None


def generation_readiness_reason(path, iteration, target_count, *, _api):
    with _api.connect(path) as conn:
        return _api._generation_readiness_reason(conn, iteration, target_count)


def freeze_crem_generation(path, iteration, plan, *, _api):
    """Pin inputs and parents before calculator claims; never convert live work."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_crem ('
                     'iteration INTEGER PRIMARY KEY,plan TEXT NOT NULL,state TEXT NOT NULL,'
                     'population_count INTEGER,stop_reason TEXT)')
        conn.execute('CREATE TABLE IF NOT EXISTS crem_compound_pose ('
                     'compound_id INTEGER PRIMARY KEY REFERENCES compound(id),iteration INTEGER NOT NULL,'
                     'molblock TEXT NOT NULL,history TEXT NOT NULL,properties TEXT NOT NULL)')
        saved = _api._crem_record(conn, iteration)
        if saved:
            if saved['plan'] != plan:
                raise RuntimeError('Frozen CReM generation settings/parents changed; results retained')
            return saved
        if conn.execute('SELECT 1 FROM compound WHERE iteration=?', (iteration,)).fetchone():
            raise RuntimeError('Cannot convert an existing population to CReM')
        _api._mark_iteration_workspace_prepared(conn, iteration)
        conn.execute('INSERT INTO iteration_crem VALUES (?,?,?,NULL,NULL)',
                     (iteration,json.dumps(plan,sort_keys=True),_api.Growth.RUNNING))
        return _api._crem_record(conn, iteration)


def crem_parent_poses(path, iteration, count, *, _api):
    """Return the preceding elites with their original fixed-frame provenance."""
    return _api.crem_parent_selection(path, iteration, count)[1]


def crem_parent_selection(path, iteration, count, *, _api):
    """Choose one finite score source in priority order, never mix energies."""
    import json
    selection = _api.md_gbsa_selection(path, iteration)
    if selection is not None and _api.md_gbsa_completion_reason(path, iteration):
        raise RuntimeError('CReM parents require completed preceding MD-GBSA work')
    with _api.connect(path) as conn:
        rows = conn.execute('SELECT c.id,c.smiles,c.fep_score,c.md_gbsa_score,c.prime_gbsa_score,'
                            'c.amber_gbsa_score,c.docking_score,p.molblock,p.history,p.properties '
                            'FROM compound c LEFT JOIN crem_compound_pose p ON p.compound_id=c.id '
                            'WHERE c.iteration=?', (iteration,)).fetchall()
    sources = ('fep', 'md_gbsa', 'prime_gbsa', 'amber_gbsa', 'docking')
    for column, source in enumerate(sources, 2):
        ranked = [r for r in rows if r[column] is not None and _api.math.isfinite(r[column])]
        if source == 'md_gbsa' and ranked:
            if selection is None:
                raise RuntimeError('CReM MD-GBSA elites require a saved MD-GBSA selection')
            selected = set(selection['ids'])
            ranked = [r for r in ranked if r[0] in selected]
        if not ranked:
            continue
        ranked = sorted(ranked, key=lambda r: (r[column], r[0]))
        with _api.connect(path) as conn:
            ranked = _api._score_diverse_rows(conn, iteration, 'crem_elites', ranked, count)
        if any(r[7] is None for r in ranked):
            raise RuntimeError(f'Selected {source} elite is missing CReM pose provenance; no replacement parent selected')
        return source, [dict(compound_id=r[0],smiles=r[1],score=r[column],molblock=r[7],
                             history=json.loads(r[8]),properties=json.loads(r[9])) for r in ranked]
    return None, []


def _canonical_project_smiles(smiles, *, _api, parallel):
    if parallel and len(smiles) >= 2048:
        from graft.chemistry.smiles import canonicalize_smiles
        from graft.local_processes import calculate_batch

        # Each worker gets enough molecules to amortize interpreter startup.
        cpus = min(16, len(smiles) // 1024)
        return calculate_batch(canonicalize_smiles, smiles, cpus)
    canonicalize = legacy_hooks(_api).canonicalize_smiles
    return list(map(canonicalize, smiles))


def project_smiles(path, *, _api, parallel=False):
    from contextlib import closing

    with closing(_api.connect(path)) as conn:
        rows = conn.execute('SELECT id,smiles FROM compound ORDER BY id').fetchall()
    canonical = _canonical_project_smiles([smiles for _, smiles in rows], _api=_api, parallel=parallel)
    return [(cid, smiles) for (cid, _), smiles in zip(rows, canonical)]


def crem_parent_docking_scores(path, iteration, ids, *, _api):
    """Require exact preceding-iteration parent identities and finite Glide scores."""
    with _api.connect(path) as conn:
        rows = conn.execute('SELECT id,docking_score FROM compound WHERE iteration=?', (iteration,)).fetchall()
    wanted = set(ids)
    scores = {cid: score for cid, score in rows if cid in wanted}
    if set(scores) != wanted or any(v is None or not _api.math.isfinite(v) for v in scores.values()):
        raise RuntimeError('Selected elite lacks a finite preceding-iteration docking score')
    return scores


def crem_parent_mapping_cache(path, iteration, *, _api):
    """Only completed, checksummed calculations are reusable; no native claims."""
    import hashlib
    import json
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='crem_parent_mapping'").fetchone():
            return {}
        rows = conn.execute('SELECT fingerprint,compound_id,result,sha256 FROM crem_parent_mapping WHERE iteration=?',
                            (iteration,)).fetchall()
    results = {}
    for key, cid, payload, checksum in rows:
        if hashlib.sha256(payload.encode()).hexdigest() != checksum:
            raise RuntimeError(f'Corrupt completed parent mapping for CMPID_{cid}; results retained')
        result = json.loads(payload)
        if result['compound_id'] != cid:
            raise RuntimeError(f'Parent mapping identity mismatch for CMPID_{cid}; results retained')
        results[key] = result
    return results


def save_crem_parent_mapping(path, iteration, fingerprint, compound_id, result, *, _api):
    """Stage owner persists each pure calculation before admitting more work."""
    import hashlib
    import json
    if result['compound_id'] != compound_id:
        raise ValueError('Parent mapping result changed compound identity')
    payload = json.dumps(result, sort_keys=True, allow_nan=False)
    checksum = hashlib.sha256(payload.encode()).hexdigest()
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS crem_parent_mapping ('
                     'iteration INTEGER NOT NULL,fingerprint TEXT NOT NULL,'
                     'compound_id INTEGER NOT NULL REFERENCES compound(id),'
                     'result TEXT NOT NULL,sha256 TEXT NOT NULL,PRIMARY KEY(iteration,fingerprint))')
        saved = conn.execute('SELECT compound_id,result,sha256 FROM crem_parent_mapping WHERE iteration=? AND fingerprint=?',
                             (iteration,fingerprint)).fetchone()
        if saved:
            if saved != (compound_id,payload,checksum):
                raise RuntimeError('Completed parent mapping changed; existing result retained')
            return
        conn.execute('INSERT INTO crem_parent_mapping VALUES (?,?,?,?,?)',
                     (iteration,fingerprint,compound_id,payload,checksum))


def crem_glide_references(path, iteration, *, _api):
    """Read only the immutable parent-specific protocol; legacy plans keep their inputs."""
    saved = _api.crem_generation(path, iteration)
    if not saved or saved['plan']['protocol'] != 'crem_parent_docking_mcs_v1':
        return {}
    refs = {p['compound_id']: p['docking_reference'] for p in saved['plan']['parents']}
    if not refs or any(ref['compound_id'] != cid for cid, ref in refs.items()):
        raise RuntimeError('Invalid frozen CReM parent docking references')
    return refs


def validate_crem_parent_assignments(path, iteration, *, _api):
    import json
    refs = _api.crem_glide_references(path, iteration)
    if not refs:
        return False
    with _api.connect(path) as conn:
        rows = conn.execute('SELECT c.id,c.similar_to,p.history FROM compound c '
                            'LEFT JOIN crem_compound_pose p ON p.compound_id=c.id WHERE c.iteration=?',
                            (iteration,))
        for cid, parent, history in rows:
            if parent not in refs or history is None or json.loads(history).get('generation_parent_id') != parent:
                raise RuntimeError(f'CReM parent reference/ancestry mismatch for CMPID_{cid}')
    return True


def import_crem_results(path, iteration, records, stop_reason, *, _api, parallel=False):
    """Atomically publish raw novel identities, provenance and completion, even below target."""
    import json
    if stop_reason not in ('target_count', 'exhausted'):
        raise ValueError('CReM generation must finish or exhaust before importing results')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved = _api._crem_record(conn, iteration)
        if saved is None:
            raise RuntimeError('CReM generation has no frozen plan')
        if saved['state'] == _api.Growth.DONE:
            reason = _api._generation_readiness_reason(conn, iteration, saved['plan']['target_count'])
            if reason:
                raise RuntimeError(reason)
            return saved['population_count']
        # Retain the transaction through the duplicate check and all inserts.
        # Calculator processes receive only strings and never open this database.
        existing = set(_canonical_project_smiles(
            [smiles for (smiles,) in conn.execute('SELECT smiles FROM compound')],
            _api=_api, parallel=parallel,
        ))
        parent_ids = None
        if saved['plan']['protocol'] == 'crem_parent_docking_mcs_v1':
            parent_ids = {p['compound_id'] for p in saved['plan']['parents']}
            preceding = {r[0] for r in conn.execute('SELECT id FROM compound WHERE iteration=?', (iteration-1,))}
            if not parent_ids or not parent_ids <= preceding:
                raise ValueError('CReM generation parents are missing from the preceding iteration')
        count = 0
        for row in records:
            if row['history']['iteration'] != iteration:
                raise ValueError('CReM output belongs to a different iteration')
            smiles = legacy_hooks(_api).canonicalize_smiles(row['smiles'])
            if smiles in existing:
                continue
            if count >= saved['plan']['target_count']:
                break
            parent_id = None
            if parent_ids is not None:
                parent_id = row['history'].get('generation_parent_id')
                if parent_id not in parent_ids:
                    raise ValueError('CReM child has no valid frozen generation parent')
            cursor = conn.execute('INSERT INTO compound(name,smiles,iteration,state,similar_to) VALUES (?,?,?,?,?)',
                                 (f'CREM_I{iteration:02d}_{count+1:06d}',smiles,iteration,_api.State.GENERATED,parent_id))
            cid = cursor.lastrowid
            conn.execute('UPDATE compound SET name=? WHERE id=?', (f'CMPID_{cid}',cid))
            conn.execute('INSERT INTO crem_compound_pose VALUES (?,?,?,?,?)',
                         (cid,iteration,row['molblock'],json.dumps(row['history']),json.dumps(row['properties'])))
            existing.add(smiles)
            count += 1
        conn.execute('UPDATE iteration_crem SET state=?,population_count=?,stop_reason=? WHERE iteration=?',
                     (_api.Growth.DONE,count,stop_reason,iteration))
        return count


def iteration_docking_elites(path, iteration, count, *, _api):
    """Final finite Glide scores only; preserve the six-field elite interface."""
    with _api.connect(path) as conn:
        rows = conn.execute(
            'SELECT id,name,smiles,iteration,docking_score,docking_score FROM compound '
            'WHERE iteration=? AND docking_score IS NOT NULL ORDER BY docking_score,id',
            (iteration,)).fetchall()
    return [row for row in rows if _api.math.isfinite(row[4])][:count]


def iteration_scaffold(path, iteration, snapshot=None, *, _api):
    """Load or atomically initialize an immutable automatic iteration core."""
    import json

    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'CREATE TABLE IF NOT EXISTS iteration_scaffold ('
            'iteration INTEGER PRIMARY KEY, snapshot TEXT NOT NULL)'
        )
        if snapshot is not None:
            conn.execute(
                'INSERT INTO iteration_scaffold(iteration,snapshot) VALUES (?,?) '
                'ON CONFLICT(iteration) DO NOTHING',
                (iteration, json.dumps(snapshot, sort_keys=True)),
            )
        row = conn.execute(
            'SELECT snapshot FROM iteration_scaffold WHERE iteration=?', (iteration,),
        ).fetchone()
    return json.loads(row[0]) if row else None


def iteration_has_compounds(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return conn.execute(
            'SELECT 1 FROM compound WHERE iteration=? LIMIT 1', (iteration,),
        ).fetchone() is not None


def iteration_has_saved_work(path, iteration, *, _api):
    """Durable work/preparation pins iteration files; timing alone does not."""
    with _api.connect(path) as conn:
        for table in ('compound', 'iteration_scaffold', 'iteration_combichem',
                      'iteration_combichem_history', 'iteration_sa_selection', 'combichem_batch',
                      'iteration_crem', 'iteration_workspace', 'iteration_druglike_selection', 'iteration_druglike_priority', 'glide_timeout_collection', 'iteration_fep_selection', 'iteration_md_gbsa_selection', 'iteration_attraction_point', 'iteration_score_selection'):
            if (conn.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                             ('table', table)).fetchone()
                    and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=? LIMIT 1',
                                     (iteration,)).fetchone()):
                return True
    return False


def _deleted_iteration(conn, iteration, *, _api):
    crem = _api._crem_record(conn, iteration)
    if crem is not None:
        return (crem['state'] == _api.Growth.DONE and bool(crem['population_count'])
                and not conn.execute('SELECT 1 FROM compound WHERE iteration=? LIMIT 1',
                                     (iteration,)).fetchone())
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'compound' not in tables:
        return False
    if conn.execute('SELECT 1 FROM compound WHERE iteration=? LIMIT 1', (iteration,)).fetchone():
        return False
    for table in ('iteration_druglike_selection', 'iteration_druglike_priority', 'iteration_sa_selection', 'combichem_compound_origin', 'iteration_md_gbsa_selection'):
        if table in tables and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=? LIMIT 1',
                                            (iteration,)).fetchone():
            return True
    return ('combichem_batch' in tables and conn.execute(
        'SELECT 1 FROM combichem_batch WHERE iteration=? AND inserted>0 LIMIT 1',
        (iteration,)).fetchone() is not None)


def iteration_was_deleted(path, iteration, *, _api):
    """Zero rows plus evidence of prior compounds; a new zero-row plan is a resume."""
    with _api.connect(path) as conn:
        return _api._deleted_iteration(conn, iteration)


def deleted_crem_recovery_context(path, iteration, *, _api):
    """Read surviving ownership and timers after manual population deletion."""
    with _api.connect(path) as conn:
        crem = _api._crem_record(conn, iteration)
        if crem is None or not _api._deleted_iteration(conn, iteration):
            raise RuntimeError('Not an entirely deleted completed CReM population')
        ids = [r[0] for r in conn.execute(
            'SELECT compound_id FROM crem_compound_pose WHERE iteration=? ORDER BY compound_id', (iteration,))]
        if len(ids) != crem['population_count']:
            raise RuntimeError('Deleted CReM provenance is incomplete; recovery retained')
        timers = conn.execute('SELECT stage,started_at FROM stage_timing WHERE iteration=?', (iteration,)).fetchall()
        stages = [r[0] for r in timers]
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?',
                           (iteration,)).fetchone()
        import json
        md = dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None
        if md and (not md['ids'] or not set(md['ids']) <= set(ids)):
            raise RuntimeError('Deleted MD selection has foreign or missing ownership')
        return dict(ids=ids, stages=stages, since=min((r[1] for r in timers), default=None), md=md)


def reset_deleted_iteration(path, iteration, backup, report_ids=(), *, allow_deleted_crem=False,
                            delete_existing_crem=False, reconciled_md=None, _api):
    """Under all stage locks, back up SQLite/WAL and reset an owned iteration.

    The caller verifies native jobs and archives working files. Membership IDs
    must come from saved selection ownership, combichem origins or the original
    druglike report, never guessed ID ranges. Existing compounds are removed only
    with delete_existing_crem, for an explicitly requested latest-iteration reset.
    allow_deleted_crem requires verified terminal native/remote jobs and archived
    evidence, either for explicit reconciliation or for the user-directed deletion
    of all rows and the iteration folder. Incomplete or inconsistent runs stop.
    """
    if iteration < 1:
        raise ValueError('Cannot reset iteration zero')
    if delete_existing_crem and not allow_deleted_crem:
        raise ValueError('Existing CReM deletion requires explicit CReM reset authorization')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        crem = _api._crem_record(conn, iteration)
        crem_ids = set()
        if crem is not None and not allow_deleted_crem:
            raise RuntimeError('CReM reset requires verified workspace reconciliation')
        existing_ids = {row[0] for row in conn.execute('SELECT id FROM compound WHERE iteration=?', (iteration,))}
        if delete_existing_crem and (crem is None or not existing_ids):
            raise RuntimeError('Explicit existing reset requires a nonempty frozen CReM iteration')
        if allow_deleted_crem and crem is not None:
            if (crem['state'] != _api.Growth.DONE or not crem['population_count']
                    or (existing_ids and not delete_existing_crem)):
                raise RuntimeError('Only a fully deleted, completed CReM population can be explicitly reset')
            crem_ids = {row[0] for row in conn.execute(
                'SELECT compound_id FROM crem_compound_pose WHERE iteration=?', (iteration,))}
            if len(crem_ids) != crem['population_count']:
                raise RuntimeError('Deleted CReM provenance does not match its frozen population; reset blocked')
            if delete_existing_crem and existing_ids != crem_ids:
                raise RuntimeError('Existing CReM population differs from its provenance; reset blocked')
        elif not _api._deleted_iteration(conn, iteration):
            raise RuntimeError('Iteration is no longer empty/deleted; files and database retained')
        if conn.execute('SELECT 1 FROM compound WHERE iteration>? LIMIT 1', (iteration,)).fetchone():
            raise RuntimeError('Later iteration compounds depend on this iteration; reset blocked')
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if crem_ids:
            for table in ('iteration_crem', 'iteration_scaffold', 'iteration_md_gbsa_selection', 'iteration_fep_selection',
                          'iteration_workspace', 'iteration_druglike_selection', 'glide_timeout_collection',
                          'iteration_score_selection'):
                if table in tables and conn.execute(f'SELECT 1 FROM {table} WHERE iteration>? LIMIT 1', (iteration,)).fetchone():
                    raise RuntimeError('Later saved iteration work depends on this iteration; reset blocked')
        if 'iteration_md_gbsa_selection' in tables:
            row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?',
                               (iteration,)).fetchone()
            import json
            md = dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None
            if md is not None and (not allow_deleted_crem or not crem_ids or reconciled_md != md
                                   or not set(md['ids']) <= crem_ids):
                raise RuntimeError('Deleted iteration has durable MD work; reconcile remote jobs before reset')
            if reconciled_md is not None and md != reconciled_md:
                raise RuntimeError('MD selection changed since remote reconciliation; reset blocked')
        ids = {row[0] for row in conn.execute(
            'SELECT compound_id FROM combichem_compound_origin WHERE iteration=?', (iteration,))
               } if 'combichem_compound_origin' in tables else set()
        if crem_ids:
            if ids and ids != crem_ids:
                raise RuntimeError('Deleted CReM provenance and compound origins disagree; reset blocked')
            ids = crem_ids
        if ('compound_druglike_selection' in tables and 'iteration' in
                {row[1] for row in conn.execute('PRAGMA table_info(compound_druglike_selection)')}):
            selected = {row[0] for row in conn.execute(
                'SELECT compound_id FROM compound_druglike_selection WHERE iteration=?', (iteration,))}
            if ids and selected and ids != selected:
                raise RuntimeError('Saved selection ownership and compound origins disagree; reset blocked')
            ids = ids or selected
        reported = set(report_ids)
        if reported:
            if ids and reported != ids:
                raise RuntimeError('Druglike report and saved compound origins disagree; reset blocked')
            ids = reported
        saved = conn.execute('SELECT population_count FROM iteration_druglike_selection WHERE iteration=?',
                             (iteration,)).fetchone() if 'iteration_druglike_selection' in tables else None
        if saved and len(ids) != saved[0]:
            raise RuntimeError('Cannot identify deleted selection members; original druglike report, '
                               'saved selection ownership or compound origins required before reset')
        conn.execute('CREATE TEMP TABLE reset_compound_ids(id INTEGER PRIMARY KEY)')
        conn.executemany('INSERT INTO reset_compound_ids VALUES (?)', ((cid,) for cid in ids))
        if conn.execute('SELECT 1 FROM compound WHERE '
                        '(id IN (SELECT id FROM reset_compound_ids) AND ?=0) '
                        'OR (similar_to IN (SELECT id FROM reset_compound_ids) AND iteration!=?) LIMIT 1',
                        (int(delete_existing_crem), iteration)).fetchone():
            raise RuntimeError('Deleted iteration IDs are referenced by current compounds; reset blocked')
        backup = _api.Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite iteration backup: {backup}')
        # Use a separate reader: backing up the connection holding a write
        # transaction would wait on itself. SQLite backup includes committed WAL.
        with _api.sqlite3.connect(_api.Path(path).resolve().as_uri() + '?mode=ro', uri=True) as source:
            with _api.sqlite3.connect(backup) as target:
                source.backup(target)
        if crem_ids:
            conn.execute('DELETE FROM crem_compound_pose WHERE iteration=?', (iteration,))
            conn.execute('DELETE FROM iteration_crem WHERE iteration=?', (iteration,))
        for table in ('compound_druglike_selection', 'amber_failure'):
            if table in tables:
                conn.execute(f'DELETE FROM {table} WHERE compound_id IN (SELECT id FROM reset_compound_ids)')
        if delete_existing_crem or reconciled_md is not None:
            # Native retirement was verified by the caller. All scientific rows
            # remain recoverable in the mandatory SQLite backup made above.
            for table in ('compound_md_gbsa_result', 'md_gbsa_local_cleanup',
                          'md_gbsa_remote_cleanup', 'score_restart_retry'):
                if table in tables:
                    conn.execute(f'DELETE FROM {table} WHERE compound_id IN (SELECT id FROM reset_compound_ids)')
            if delete_existing_crem:
                conn.execute('DELETE FROM compound WHERE id IN (SELECT id FROM reset_compound_ids)')
        if reconciled_md is not None:
            for table in ('iteration_md_gbsa_selection', 'md_gbsa_run_cleanup', 'iteration_md_retry_policy',
                          'md_gbsa_selection_history', 'score_completion_history'):
                if table in tables:
                    conn.execute(f'DELETE FROM {table} WHERE iteration=?', (iteration,))
        for table in ('combichem_compound_origin', 'combichem_batch', 'iteration_combichem_history',
                      'iteration_combichem', 'iteration_druglike_selection', 'iteration_druglike_priority', 'glide_timeout_collection', 'iteration_sa_selection',
                      'iteration_fep_selection', 'iteration_scaffold', 'iteration_workspace', 'iteration_attraction_point', 'iteration_score_selection'):
            if table in tables:
                conn.execute(f'DELETE FROM {table} WHERE iteration=?', (iteration,))
        # The supervising driver already owns timing rows; restart their clocks
        # rather than deleting rows it will finish after the worker exits.
        now = _api.time.time()
        if 'iteration_timing' in tables:
            conn.execute("UPDATE iteration_timing SET started_at=?,finished_at=NULL,start_source='driver' "
                         'WHERE iteration=?', (now, iteration))
        if 'stage_timing' in tables:
            conn.execute('DELETE FROM stage_timing WHERE iteration=? AND stage!=?', (iteration, 'generate'))
            conn.execute('UPDATE stage_timing SET started_at=?,finished_at=NULL WHERE iteration=?',
                         (now, iteration))
        _api._mark_iteration_workspace_prepared(conn, iteration)


def reset_deleted_crem_iterations(path, iterations, backup, *, _api):
    """Explicit recovery when the user deleted *all* generated compound rows.

    The caller must hold the driver/stage locks, verify terminal native/remote
    jobs, and archive remaining files. Never called by automatic recovery.
    Completed MD results are preserved in the required full database backup;
    missing/uncertain MD results block this operation. Reference rows stay intact.
    """
    import json
    requested = set(iterations)
    if not requested or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 for i in requested):
        raise ValueError('Explicit positive deleted CReM iterations required')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM compound WHERE iteration>0 LIMIT 1').fetchone():
            raise RuntimeError('Generated compounds still exist; all-deleted recovery blocked')
        if not conn.execute('SELECT 1 FROM compound WHERE iteration=0 LIMIT 1').fetchone():
            raise RuntimeError('Reference population missing; recovery blocked')
        saved_iterations = {r[0] for r in conn.execute('SELECT iteration FROM iteration_crem')}
        if requested != saved_iterations:
            raise RuntimeError('Explicit deleted iterations do not match all frozen CReM plans')
        ids = set()
        for iteration in sorted(requested):
            saved = _api._crem_record(conn, iteration)
            owned = {r[0] for r in conn.execute(
                'SELECT compound_id FROM crem_compound_pose WHERE iteration=?', (iteration,))}
            if saved['state'] != _api.Growth.DONE or not saved['population_count'] or len(owned) != saved['population_count']:
                raise RuntimeError('Deleted CReM provenance is incomplete; recovery blocked')
            selection = conn.execute('SELECT population_count FROM iteration_druglike_selection WHERE iteration=?',
                                     (iteration,)).fetchone()
            members = {r[0] for r in conn.execute(
                'SELECT compound_id FROM compound_druglike_selection WHERE iteration=?', (iteration,))}
            if (selection and (selection[0] != len(owned) or members != owned)) or (not selection and members):
                raise RuntimeError('Deleted druglike ownership disagrees with CReM provenance')
            md = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                              (iteration,)).fetchone()
            for cid in json.loads(md[0]) if md else ():
                result = conn.execute('SELECT result FROM compound_md_gbsa_result WHERE compound_id=?', (cid,)).fetchone()
                payload = json.loads(result[0]) if result else {}
                mean = payload.get('mean')
                if (cid not in owned or payload.get('id') != cid or isinstance(mean, bool)
                        or not isinstance(mean, (int, float)) or not _api.math.isfinite(mean)):
                    raise RuntimeError('Deleted iteration has unresolved MD results; recovery blocked')
            ids.update(owned)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        iteration_tables = ('iteration_crem', 'iteration_workspace', 'iteration_scaffold', 'iteration_attraction_point', 'iteration_score_selection',
                            'iteration_druglike_selection', 'iteration_druglike_priority', 'iteration_sa_selection', 'iteration_fep_selection',
                            'iteration_md_gbsa_selection', 'md_gbsa_run_cleanup', 'glide_timeout_collection', 'iteration_md_retry_policy', 'iteration_timing',
                            'stage_timing', 'score_completion_history')
        for table in iteration_tables:
            if table in tables and any(r[0] not in requested for r in conn.execute(
                    f'SELECT DISTINCT iteration FROM {table} WHERE iteration>0')):
                raise RuntimeError('Unidentified later iteration records remain; recovery blocked')
        conn.execute('CREATE TEMP TABLE deleted_crem_ids(id INTEGER PRIMARY KEY)')
        conn.executemany('INSERT INTO deleted_crem_ids VALUES (?)', ((cid,) for cid in ids))
        if conn.execute('SELECT 1 FROM compound WHERE id IN (SELECT id FROM deleted_crem_ids) '
                        'OR similar_to IN (SELECT id FROM deleted_crem_ids) LIMIT 1').fetchone():
            raise RuntimeError('Deleted identities are referenced by retained compounds; recovery blocked')
        backup = _api.Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite recovery backup: {backup}')
        with _api.sqlite3.connect(_api.Path(path).resolve().as_uri()+'?mode=ro', uri=True) as source:
            with _api.sqlite3.connect(backup) as target:
                source.backup(target)
        for table in ('compound_md_gbsa_result', 'compound_druglike_selection', 'amber_failure',
                      'crem_compound_pose', 'md_gbsa_local_cleanup', 'md_gbsa_remote_cleanup', 'score_restart_retry'):
            if table in tables:
                conn.execute(f'DELETE FROM {table} WHERE compound_id IN (SELECT id FROM deleted_crem_ids)')
        for table in iteration_tables:
            if table in tables:
                conn.execute(f'DELETE FROM {table} WHERE iteration>0')
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('Unidentified orphan records remain; recovery rolled back, backup retained')
        return sorted(requested)


def mark_iteration_workspace_prepared(path, iteration, *, _api):
    """Checkpoint cleanup before generation so zero-row retries keep their files."""
    with _api.connect(path) as conn:
        _api._mark_iteration_workspace_prepared(conn, iteration)


def _mark_iteration_workspace_prepared(conn, iteration, *, _api):
    conn.execute('CREATE TABLE IF NOT EXISTS iteration_workspace ('
                 'iteration INTEGER PRIMARY KEY, prepared_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
    columns = {row[1] for row in conn.execute('PRAGMA table_info(iteration_workspace)')}
    if 'generation_policy' not in columns:
        conn.execute("ALTER TABLE iteration_workspace ADD COLUMN generation_policy TEXT NOT NULL DEFAULT 'legacy'")
    conn.execute("INSERT INTO iteration_workspace(iteration,generation_policy) VALUES (?,'raw_v1') ON CONFLICT(iteration) DO NOTHING",
                 (iteration,))


def _uses_raw_generation(conn, iteration, *, _api):
    columns = {row[1] for row in conn.execute('PRAGMA table_info(iteration_workspace)')}
    if 'generation_policy' not in columns:
        return False
    row = conn.execute('SELECT generation_policy FROM iteration_workspace WHERE iteration=?', (iteration,)).fetchone()
    return row is not None and row[0] == 'raw_v1'


def uses_raw_generation(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return _api._uses_raw_generation(conn, iteration)


def _validate_druglike_population(conn, iteration, *, _api):
    """Never reinterpret deleted/replaced rows as an unfinished generation."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone():
        return None
    saved = conn.execute('SELECT population_count FROM iteration_druglike_selection WHERE iteration=?',
                         (iteration,)).fetchone()
    if saved is None:
        return None
    actual = conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]
    selected = conn.execute('SELECT COUNT(*) FROM compound c JOIN compound_druglike_selection s '
                            'ON s.compound_id=c.id WHERE c.iteration=?', (iteration,)).fetchone()[0]
    if actual != saved[0] or selected != actual:
        raise RuntimeError(
            f'Iteration {iteration}: frozen drug likeness population is inconsistent '
            f'(expected={saved[0]}, compounds={actual}, selection members={selected}). '
            'Compound rows may have been manually deleted or replaced. '
            'Restore the original database or explicitly reset the whole iteration, '
            'including selection records, combichem progress and calculation files; '
            'automatic regeneration is blocked to preserve results and saved jobs.')
    return saved[0]


def validate_generation_population(path, iteration, target_count=None, *, _api):
    """Fail before expensive sampling when a frozen population cannot be resumed."""
    with _api.connect(path) as conn:
        count = _api._validate_druglike_population(conn, iteration)
        crem = _api._crem_record(conn, iteration)
        if crem is not None and crem['state'] == _api.Growth.DONE:
            if target_count is not None and target_count != crem['plan']['target_count']:
                raise RuntimeError('Cannot change target-count of a frozen CReM population')
            reason = _api._generation_readiness_reason(conn, iteration, target_count)
            if reason:
                raise RuntimeError(reason)
            count = None  # Explicitly exhausted CReM populations may be below target.
    if count is not None and target_count is not None and target_count > count:
        raise RuntimeError(f'Iteration {iteration}: cannot increase target-count to {target_count} '
                           f'after drug likeness froze {count} compounds; restore the original '
                           'target-count or start a new iteration.')


def druglike_completion_reason(path, iteration, *, _api):
    with _api.connect(path) as conn:
        _api._validate_druglike_population(conn, iteration)
        if not _api._uses_raw_generation(conn, iteration):
            return None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone():
            if conn.execute('SELECT 1 FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone():
                return None
        return 'iteration-wide drug likeness selection incomplete'


def _uses_druglike_priority(conn, iteration, *, _api):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_priority'").fetchone()
                and conn.execute('SELECT 1 FROM iteration_druglike_priority WHERE iteration=?',
                                 (iteration,)).fetchone())


def uses_druglike_priority(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return _api._uses_druglike_priority(conn, iteration)


def _druglike_order(conn, iteration, *, _api):
    if not _api._uses_druglike_priority(conn, iteration):
        return 'id'
    return 'rdk_ro5_violations, rdk_qed DESC, rdk_sa_score, id'


def _validate_unstarted_druglike_conversion(conn, iteration, *, _api):
    rows = conn.execute('SELECT state,failed_stage,failure_message,docking_score,amber_gbsa_score,'
                        'prime_gbsa_score,md_gbsa_score,fep_score,synthetic_feasibility '
                        'FROM compound WHERE iteration=?', (iteration,)).fetchall()
    if not rows or any(row[0] not in {_api.State.GENERATED, _api.State.DRUGLIKE_REJECTED}
                       or any(value is not None for value in row[1:]) for row in rows):
        raise RuntimeError('Cannot reprioritize an iteration with downstream work or failure records')
    if conn.execute('SELECT 1 FROM compound WHERE iteration>? LIMIT 1', (iteration,)).fetchone():
        raise RuntimeError('Cannot reprioritize an iteration with later compounds')
    for table in ('iteration_crem', 'iteration_scaffold', 'iteration_workspace', 'iteration_attraction_point', 'iteration_score_selection',
                  'iteration_fep_selection', 'iteration_md_gbsa_selection',
                  'iteration_sa_selection', 'iteration_combichem', 'iteration_combichem_history'):
        if conn.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
            condition = 'iteration>=?' if table in {
                'iteration_fep_selection', 'iteration_md_gbsa_selection', 'iteration_sa_selection',
                'iteration_score_selection'} else 'iteration>?'
            if conn.execute(f'SELECT 1 FROM {table} WHERE {condition} LIMIT 1', (iteration,)).fetchone():
                raise RuntimeError('Cannot reprioritize saved downstream or later iteration work')


def druglike_population(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return [dict(id=cid, smiles=smiles, qed=qed, sa_score=sa, ro5_violations=ro5)
                for cid, smiles, qed, sa, ro5 in conn.execute(
                    'SELECT id,smiles,rdk_qed,rdk_sa_score,rdk_ro5_violations '
                    'FROM compound WHERE iteration=? ORDER BY id', (iteration,))]


def druglike_report(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return conn.execute('SELECT c.id,c.smiles,c.rdk_qed,c.rdk_sa_score,c.rdk_ro5_violations,s.passed,s.reason '
                            'FROM compound c JOIN compound_druglike_selection s ON s.compound_id=c.id '
                            'WHERE c.iteration=? ORDER BY c.id', (iteration,)).fetchall()


def apply_druglike_selection(path, iteration, target_count, selections, sa_ratio=1.0,
                             *, priority_only=False, replace_unstarted=False, _api):
    """Freeze assessment atomically; priority mode admits the complete population.

    Saved decisions remain unchanged unless explicitly replacing an entirely
    unstarted latest iteration. Caller must hold driver/all-stage locks and back
    up SQLite before that explicit conversion; saved jobs must be absent.
    """
    from graft.config import sa_accepted_ratio
    sa_ratio = sa_accepted_ratio({'sa-accepted-ratio': sa_ratio})
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_druglike_selection ('
                     'iteration INTEGER PRIMARY KEY,population_count INTEGER NOT NULL,'
                     'accepted_count INTEGER NOT NULL,sa_ratio REAL NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS compound_druglike_selection ('
                     'compound_id INTEGER PRIMARY KEY REFERENCES compound(id),'
                     'passed INTEGER NOT NULL CHECK(passed IN (0,1)),reason TEXT,iteration INTEGER)')
        _api.ensure_druglike_selection_ownership(conn)
        saved = conn.execute('SELECT population_count,accepted_count,sa_ratio '
                             'FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone()
        if saved:
            _api._validate_druglike_population(conn, iteration)
            if not (priority_only and replace_unstarted) or _api._uses_druglike_priority(conn, iteration):
                return saved
            _api._validate_unstarted_druglike_conversion(conn, iteration)
        if not _api._uses_raw_generation(conn, iteration):
            return None
        rows = conn.execute('SELECT id,state FROM compound WHERE iteration=? ORDER BY id', (iteration,)).fetchall()
        if _api._generation_readiness_reason(conn, iteration, target_count):
            raise RuntimeError('Drug likeness waits for the complete generated population')
        allowed = {_api.State.GENERATED, _api.State.DRUGLIKE_REJECTED} if saved else {_api.State.GENERATED}
        if any(state not in allowed for _, state in rows):
            raise RuntimeError('Drug likeness cannot change an iteration with downstream work')
        if [cid for cid, _ in rows] != [row['id'] for row in selections]:
            raise RuntimeError('Drug likeness population changed before commit')
        if priority_only:
            if any(not row['druglike_selected'] for row in selections):
                raise ValueError('Priority assessment must include every molecule')
            values = conn.execute('SELECT rdk_ro5_violations,rdk_qed,rdk_sa_score '
                                  'FROM compound WHERE iteration=?', (iteration,)).fetchall()
            if any(value is None or not _api.math.isfinite(value) for row in values for value in row):
                raise RuntimeError('Drug likeness priority requires finite descriptors')
            conn.execute('CREATE TABLE IF NOT EXISTS iteration_druglike_priority ('
                         'iteration INTEGER PRIMARY KEY, previous_selection TEXT)')
            previous = None
            if saved:
                import json
                history = dict(summary=saved, compounds=conn.execute(
                    'SELECT compound_id,passed,reason,iteration FROM compound_druglike_selection '
                    'WHERE iteration=? ORDER BY compound_id', (iteration,)).fetchall())
                for table in ('stage_timing', 'iteration_timing'):
                    if conn.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
                        history[table] = conn.execute(f'SELECT * FROM {table} WHERE iteration=?',
                                                      (iteration,)).fetchall()
                        condition = " AND stage!='generate'" if table == 'stage_timing' else ''
                        conn.execute(f'UPDATE {table} SET finished_at=NULL WHERE iteration=?{condition}',
                                     (iteration,))
                previous = json.dumps(history)
                conn.execute('DELETE FROM compound_druglike_selection WHERE iteration=?', (iteration,))
                conn.execute('DELETE FROM iteration_druglike_selection WHERE iteration=?', (iteration,))
                conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP '
                             'WHERE iteration=? AND state=?',
                             (_api.State.GENERATED, iteration, _api.State.DRUGLIKE_REJECTED))
            conn.execute('INSERT INTO iteration_druglike_priority VALUES (?,?)', (iteration, previous))
            sa_ratio = 1.0  # SA contributes to ordering, never a population cutoff.
        chosen = [row for row in selections if row['druglike_selected']]
        chosen.sort(key=lambda row: (row['sa_score'], row['id']))
        sa_ids = {row['id'] for row in chosen[:_api.math.ceil(len(chosen) * sa_ratio)]}
        for row in selections:
            passed = row['druglike_selected'] and row['id'] in sa_ids
            reason = row['druglike_reject_reason'] if not row['druglike_selected'] else (None if passed else 'sa_rank')
            conn.execute('INSERT INTO compound_druglike_selection '
                         '(compound_id,passed,reason,iteration) VALUES (?,?,?,?)',
                         (row['id'], int(passed), reason, iteration))
            if not passed:
                conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                             (_api.State.DRUGLIKE_REJECTED, row['id']))
        conn.execute('INSERT INTO iteration_druglike_selection VALUES (?,?,?,?)',
                     (iteration, len(rows), len(sa_ids), sa_ratio))
        return len(rows), len(sa_ids), sa_ratio


def combichem_plan(path, iteration, plan=None, *, _api):
    """Persist immutable pools/parameters separately from the atomic cursor."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        # TEXT cursors also support products larger than SQLite's 64-bit range.
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_combichem ('
                     'iteration INTEGER PRIMARY KEY, plan TEXT NOT NULL, next_index TEXT NOT NULL)')
        if plan is not None:
            conn.execute('INSERT INTO iteration_combichem(iteration,plan,next_index) VALUES (?,?,?) '
                         'ON CONFLICT(iteration) DO NOTHING',
                         (iteration, json.dumps(plan, sort_keys=True), '0'))
        row = conn.execute('SELECT plan,next_index FROM iteration_combichem WHERE iteration=?',
                           (iteration,)).fetchone()
    return dict(json.loads(row[0]), next_index=int(row[1])) if row else None


def _combichem_empty_batches(conn, iteration, revision, *, _api):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='combichem_batch'").fetchone():
        return 0
    count = 0
    for (inserted,) in conn.execute(
        'SELECT inserted FROM combichem_batch WHERE iteration=? AND revision=? ORDER BY id DESC LIMIT 10',
        (iteration, revision),
    ):
        if inserted:
            break
        count += 1
    return count


def combichem_empty_batches(path, iteration, revision=0, *, _api):
    with _api.connect(path) as conn:
        return _api._combichem_empty_batches(conn, iteration, revision)


def combichem_plans(path, iteration, *, _api):
    """Read all tried round plans without changing their scientific provenance."""
    import json
    with _api.connect(path) as conn:
        plans = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_combichem_history'").fetchone():
            plans.extend(json.loads(row[0]) for row in conn.execute(
                'SELECT plan FROM iteration_combichem_history WHERE iteration=? ORDER BY round', (iteration,)))
        plans.extend(json.loads(row[0]) for row in conn.execute(
            'SELECT plan FROM iteration_combichem WHERE iteration=?', (iteration,)))
    return plans


def combichem_compound_scaffold(path, compound_id, *, _api):
    """Recover an elite's actual generation scaffold, including changed attachments."""
    import json
    with _api.connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='combichem_compound_origin'").fetchone():
            return None
        origin = conn.execute('SELECT iteration,round FROM combichem_compound_origin WHERE compound_id=?',
                              (compound_id,)).fetchone()
        if origin is None:
            return None  # Legacy compounds used the immutable iteration snapshot.
        row = conn.execute('SELECT plan FROM iteration_combichem WHERE iteration=?', (origin[0],)).fetchone()
        plan = json.loads(row[0]) if row else None
        if plan is None or plan.get('round', 0) != origin[1]:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_combichem_history'").fetchone():
                row = conn.execute('SELECT plan FROM iteration_combichem_history WHERE iteration=? AND round=?',
                                   origin).fetchone()
                plan = json.loads(row[0]) if row else None
            else:
                plan = None
        if plan is None:
            raise RuntimeError('Combichem compound origin has no saved round; restore its provenance')
    return plan.get('attachment_selection')


def advance_combichem_plan(path, iteration, previous, plan, target_count, *, change_attachments=False, _api):
    """Archive a completed/stalled round and atomically install the next plan."""
    import json
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT plan,next_index FROM iteration_combichem WHERE iteration=?',
                           (iteration,)).fetchone()
        if row is None:
            raise RuntimeError('Combichem refill has no saved plan')
        current = dict(json.loads(row[0]), next_index=int(row[1]))
        if current != previous:
            return current  # Another claimant already advanced this round.
        if not change_attachments and current['next_index'] != int(current['total_combinations']):
            raise RuntimeError('Cannot refill an unfinished combichem round')
        count = conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]
        if count >= target_count:
            return current
        pinned = ('library_path', 'library_sha256', 'attachment_labels',
                  'selection_weight', 'batch_size')
        if (any(plan[key] != current[key] for key in pinned)
                or plan.get('sidechain_max_heavy_atoms') != current.get('sidechain_max_heavy_atoms')):
            raise RuntimeError('Combichem refill differs from saved scaffold/library/parameters')
        revision = current.get('attachment_revision', 0)
        if change_attachments:
            if _api._combichem_empty_batches(conn, iteration, revision) < 10:
                raise RuntimeError('Attachment change requires 10 consecutive empty batches')
            original = conn.execute('SELECT snapshot FROM iteration_scaffold WHERE iteration=?', (iteration,)).fetchone()
            original = json.loads(original[0]) if original else {}
            selection = plan.get('attachment_selection', {})
            if (original.get('source') != 'single_elite_sidechain_replacement'
                    or plan.get('attachment_revision') != revision + 1
                    or plan.get('base_scaffold_smiles') != original.get('scaffold_smiles')
                    or selection.get('source') != original.get('source')
                    or selection.get('source_ids') != original.get('source_ids')
                    or selection.get('replacement_elite_smiles') != original.get('replacement_elite_smiles')
                    or selection.get('replacement_from_iteration') != original.get('replacement_from_iteration')
                    or selection.get('replacement_candidates') != original.get('replacement_candidates')
                    or selection.get('scaffold_smiles') != plan['scaffold_smiles']):
                raise RuntimeError('Invalid combichem attachment-change provenance')
            groups = original['replacement_candidates']
            if (len(selection['replacement_cuts']) != len(groups)
                    or any(cut not in group for cut, group in zip(selection['replacement_cuts'], groups))):
                raise RuntimeError('Invalid combichem attachment cuts')
            signature = [cut['bond_index'] for cut in selection['replacement_cuts']]
            tried = [original]
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_combichem_history'").fetchone():
                tried.extend(json.loads(row[0]).get('attachment_selection', original) for row in conn.execute(
                    'SELECT plan FROM iteration_combichem_history WHERE iteration=?', (iteration,)))
            tried.append(current.get('attachment_selection', original))
            if any([cut['bond_index'] for cut in prior['replacement_cuts']] == signature for prior in tried):
                raise RuntimeError('Combichem attachment combination was already tried')
        elif (plan['scaffold_smiles'] != current['scaffold_smiles']
              or plan.get('attachment_revision', 0) != revision
              or plan.get('attachment_selection') != current.get('attachment_selection')):
            raise RuntimeError('Combichem refill differs from saved scaffold/library/parameters')
        round_id = current.get('round', 0)
        following = dict(plan, round=round_id + 1)
        following.pop('next_index', None)
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_combichem_history ('
                     'iteration INTEGER NOT NULL, round INTEGER NOT NULL, plan TEXT NOT NULL, '
                     'next_index TEXT NOT NULL, PRIMARY KEY(iteration,round))')
        conn.execute('INSERT INTO iteration_combichem_history(iteration,round,plan,next_index) VALUES (?,?,?,?)',
                     (iteration, round_id, row[0], row[1]))
        conn.execute('UPDATE iteration_combichem SET plan=?,next_index=? WHERE iteration=?',
                     (json.dumps(following, sort_keys=True), '0', iteration))
    return dict(following, next_index=0)


def iteration_compound_count(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]


def elite_mcs_was_used(path, supplied, *, _api):
    """Check durable generation snapshots, excluding the fixed docking row."""
    import json
    # Ensure the non-destructive scaffold migration exists for older projects.
    _api.iteration_scaffold(path, 0)
    with _api.connect(path) as conn:
        return any(json.loads(snapshot).get('supplied_elite_mcs') == supplied
                   for (snapshot,) in conn.execute(
                       'SELECT snapshot FROM iteration_scaffold WHERE iteration>0'))


def prior_generation_exists(path, iteration, *, _api):
    """Recognize pre-marker generation history as well as current snapshots."""
    _api.iteration_scaffold(path, 0)
    with _api.connect(path) as conn:
        return conn.execute(
            'SELECT 1 FROM compound WHERE iteration>0 AND iteration<? '
            'UNION ALL SELECT 1 FROM iteration_scaffold WHERE iteration>0 AND iteration<? LIMIT 1',
            (iteration, iteration),
        ).fetchone() is not None


def fixed_generation_scaffold(path, iteration, supplied, *, _api):
    """Reuse the first pinned scaffold, or the original supplied scaffold."""
    import json
    _api.iteration_scaffold(path, 0)
    with _api.connect(path) as conn:
        snapshots = [(i, json.loads(s)) for i, s in conn.execute(
            'SELECT iteration,snapshot FROM iteration_scaffold '
            'WHERE iteration>0 AND iteration<? ORDER BY iteration', (iteration,))]
    for i, snapshot in snapshots:
        if snapshot.get('elite_mcs_fixed') is True:
            return i, snapshot
    if supplied is not None:
        for i, snapshot in snapshots:
            if (snapshot.get('supplied_elite_mcs') == supplied
                    or (snapshot.get('source') == 'user_initial_mcs'
                        and snapshot.get('mcs_smarts') == supplied)):
                return i, snapshot
    return None


def missing_sa_scores(path: str | Path, iteration: int, *, _api) -> list[tuple[int, str]]:
    with _api.connect(path) as conn:
        return conn.execute(
            "SELECT id, smiles FROM compound "
            "WHERE iteration=? AND iteration>0 AND COALESCE(rdk_sa_score,sa_score) IS NULL ORDER BY id",
            (iteration,),
        ).fetchall()


def missing_rdkit_descriptors(path, iteration, *, _api):
    missing = ' OR '.join(f'{name} IS NULL' for name in (*_api.RDK_DESCRIPTOR_TYPES, 'sa_score'))
    with _api.connect(path) as conn:
        return conn.execute(
            'SELECT id,smiles,COALESCE(rdk_sa_score,sa_score) FROM compound '
            f'WHERE iteration=? AND ({missing}) ORDER BY id', (iteration,),
        ).fetchall()


def novel_generated_smiles(path, smiles, *, _api):
    with _api.connect(path) as conn:
        existing = {legacy_hooks(_api).canonicalize_smiles(row[0]) for row in conn.execute('SELECT smiles FROM compound')}
    return [value for value in smiles if value not in existing]


def insert_generated_candidates(path, iteration, target_count, candidates, *, combichem_progress=None, raw=False, _api):
    """Recheck duplicates and atomically cap the iteration at its total target."""
    if iteration <= 0:
        raise ValueError('Generated candidates require a positive iteration')
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if raw and conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone():
            if conn.execute('SELECT 1 FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone():
                _api._validate_druglike_population(conn, iteration)
                raise RuntimeError('Cannot append compounds to a frozen drug likeness population')
        if combichem_progress is not None:
            start, end, *round_ids = combichem_progress
            row = conn.execute('SELECT next_index,plan FROM iteration_combichem WHERE iteration=?',
                               (iteration,)).fetchone()
            if row is None:
                raise RuntimeError('Combichem batch has no saved plan')
            import json
            plan = json.loads(row[1])
            round_id = round_ids[0] if len(round_ids) == 1 else 0
            if len(round_ids) > 1 or round_id != plan.get('round', 0):
                raise RuntimeError('Stale or invalid combichem batch round')
            total = int(plan['total_combinations'])
            if not 0 <= start < end <= total:
                raise RuntimeError('Invalid combichem batch bounds')
            current = int(row[0])
            if current == end:
                return 0  # Replay after commit: never readmit rejected batch rows.
            if current != start or end <= start:
                raise RuntimeError('Stale or invalid combichem batch cursor')
        existing = {legacy_hooks(_api).canonicalize_smiles(row[0]) for row in conn.execute('SELECT smiles FROM compound')}
        names = {row[0] for row in conn.execute('SELECT name FROM compound')}
        if combichem_progress is not None:
            conn.execute('CREATE TABLE IF NOT EXISTS combichem_batch ('
                         'id INTEGER PRIMARY KEY AUTOINCREMENT, iteration INTEGER NOT NULL, '
                         'round INTEGER NOT NULL, start_index TEXT NOT NULL, end_index TEXT NOT NULL, '
                         'revision INTEGER NOT NULL, inserted INTEGER NOT NULL, UNIQUE(iteration,round,start_index))')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_combichem_batch_revision '
                         'ON combichem_batch(iteration,revision,id)')
            conn.execute('CREATE TABLE IF NOT EXISTS combichem_compound_origin ('
                         'compound_id INTEGER PRIMARY KEY REFERENCES compound(id) ON DELETE CASCADE, '
                         'iteration INTEGER NOT NULL, round INTEGER NOT NULL)')
        count = conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]
        remaining = max(0, target_count - count)
        inserted = sequence = 0
        columns = tuple(_api.RDK_DESCRIPTOR_TYPES)
        for row in candidates:
            if inserted >= remaining:
                break
            smiles = row['smiles']
            if (not raw and not row['druglike_selected']) or smiles in existing:
                continue
            sequence += 1
            name = f'GEN_I{iteration:02d}_{sequence:06d}'
            while name in names:
                sequence += 1
                name = f'GEN_I{iteration:02d}_{sequence:06d}'
            values = [None if raw else row[column] for column in columns]
            if not raw and not all(_api.math.isfinite(value) for value in values):
                raise ValueError('Nonfinite RDKit property in generated candidate')
            marks = ','.join('?' for _ in range(len(columns) + 5))
            cursor = conn.execute(
                f'INSERT INTO compound(name,smiles,iteration,state,sa_score,{",".join(columns)}) '
                f'VALUES ({marks})',
                [name, smiles, iteration, _api.State.GENERATED, None if raw else row['rdk_sa_score'], *values],
            )
            if combichem_progress is not None:
                conn.execute('INSERT INTO combichem_compound_origin(compound_id,iteration,round) VALUES (?,?,?)',
                             (cursor.lastrowid, iteration, round_id))
            existing.add(smiles)
            names.add(name)
            inserted += 1
        if combichem_progress is not None:
            conn.execute('UPDATE iteration_combichem SET next_index=? WHERE iteration=?',
                         (str(end), iteration))
            conn.execute('INSERT INTO combichem_batch(iteration,round,start_index,end_index,revision,inserted) '
                         'VALUES (?,?,?,?,?,?)',
                         (iteration, round_id, str(start), str(end), plan.get('attachment_revision', 0), inserted))
        return inserted


def store_rdkit_descriptors(path, results, *, _api):
    """Commit a complete property batch, filling only missing values."""
    columns = tuple(_api.RDK_DESCRIPTOR_TYPES)
    assignments = ','.join(
        'rdk_sa_score=COALESCE(rdk_sa_score,sa_score,?)' if name == 'rdk_sa_score'
        else f'{name}=COALESCE({name},?)' for name in columns)
    missing = ' OR '.join(f'{name} IS NULL' for name in (*columns, 'sa_score'))
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        updated = 0
        for cid, values in results:
            if set(values) != set(columns) or not all(_api.math.isfinite(value) for value in values.values()):
                raise ValueError(f'Incomplete or nonfinite RDKit properties for compound {cid}')
            updated += conn.execute(
                f'UPDATE compound SET {assignments},sa_score=COALESCE(sa_score,rdk_sa_score,?),'
                f'modified_at=CURRENT_TIMESTAMP WHERE id=? AND ({missing})',
                [*(values[name] for name in columns), values['rdk_sa_score'], cid],
            ).rowcount
        return updated


def apply_sa_filter(path, iteration, target_count, ratio, *, _api):
    """Freeze final SA selection atomically, before any downstream work starts.

    Return a saved selection, or None for underfilled/legacy started iterations.
    Never modify running work, existing scientific results or failure records.
    """
    from graft.config import sa_accepted_ratio
    ratio = sa_accepted_ratio({'sa-accepted-ratio': ratio})
    if iteration <= 0:
        return None
    with _api.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if _api._uses_raw_generation(conn, iteration):
            return None  # New iterations apply optional SA selection within drug likeness.
        conn.execute(
            'CREATE TABLE IF NOT EXISTS iteration_sa_selection ('
            'iteration INTEGER PRIMARY KEY, ratio REAL NOT NULL, '
            'compound_count INTEGER NOT NULL, accepted_count INTEGER NOT NULL)'
        )
        saved = conn.execute(
            'SELECT ratio,compound_count,accepted_count FROM iteration_sa_selection WHERE iteration=?',
            (iteration,),
        ).fetchone()
        if saved:
            return saved
        rows = conn.execute(
            'SELECT id,COALESCE(rdk_sa_score,sa_score),state,docking_score,amber_gbsa_score,prime_gbsa_score,fep_score '
            'FROM compound WHERE iteration=? ORDER BY COALESCE(rdk_sa_score,sa_score),id', (iteration,),
        ).fetchall()
        if _api._generation_readiness_reason(conn, iteration, target_count):
            return None
        if any(state != _api.State.GENERATED or any(score is not None for score in results)
               for _, _, state, *results in rows):
            return None
        if any(score is None or not _api.math.isfinite(score) or not 1 <= score <= 10
               for _, score, *_ in rows):
            raise RuntimeError(f'Iteration {iteration}: SA selection requires all valid SA scores')
        accepted = _api.math.ceil(len(rows) * ratio)
        conn.executemany(
            'UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=? AND state=?',
            [(_api.State.SA_REJECTED, cid, _api.State.GENERATED) for cid, *_ in rows[accepted:]],
        )
        conn.execute(
            'INSERT INTO iteration_sa_selection VALUES (?,?,?,?)',
            (iteration, ratio, len(rows), accepted),
        )
        return ratio, len(rows), accepted


def ligprep_pending_rows(path, iteration, synthetic_enabled, *, _api):
    """Include only the known missing-input Glide failure for preparation retry."""
    with _api.connect(path) as conn:
        return conn.execute(
            "SELECT id,name,smiles FROM compound WHERE iteration=? "
            "AND (state IN (?,?) OR (state=? AND failed_stage='glide' "
            "AND failure_message='No LigPrep structures for reference group' "
            "AND docking_score IS NULL AND prime_gbsa_score IS NULL AND fep_score IS NULL)) "
            f"AND (?=0 OR synthetic_feasibility IS NOT NULL) ORDER BY {_api._druglike_order(conn, iteration)}",
            (iteration, _api.State.GENERATED, _api.State.LIGPREP_RUNNING, _api.State.FAILED, int(synthetic_enabled)),
        ).fetchall()


def fresh_glide_references(path, iteration, *, _api):
    with _api.connect(path) as conn:
        return {row[0] for row in conn.execute(
            'SELECT DISTINCT similar_to FROM compound WHERE iteration=? '
            'AND state=? AND docking_score IS NULL AND similar_to IS NOT NULL',
            (iteration, _api.State.LIGPREPPED),
        )}


def store_sa_scores(path: str | Path, scores: Iterable[tuple[int, float]], *, _api) -> int:
    """Persist a score batch atomically, preserving existing results and states."""
    with _api.connect(path) as conn:
        updated = 0
        for compound_id, score in scores:
            updated += conn.execute(
                "UPDATE compound SET rdk_sa_score=COALESCE(rdk_sa_score,sa_score,?), "
                "sa_score=COALESCE(sa_score,rdk_sa_score,?), modified_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND iteration>0 AND (sa_score IS NULL OR rdk_sa_score IS NULL)",
                (score, score, compound_id),
            ).rowcount
        return updated


def import_synthetic_results(path, iteration, results, sa_scores, *, _api):
    """Import a validated batch atomically without changing scientific states."""
    with _api.connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        updated = 0
        for compound_id, feasible in results:
            row = conn.execute(
                "SELECT synthetic_feasibility FROM compound WHERE id=? AND iteration=?",
                (compound_id, iteration),
            ).fetchone()
            if row is None or (row[0] is not None and row[0] != feasible):
                raise RuntimeError(f"Conflicting synthetic result for compound {compound_id}.")
            updated += conn.execute(
                "UPDATE compound SET synthetic_feasibility=?, modified_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND iteration=? AND synthetic_feasibility IS NULL",
                (feasible, compound_id, iteration),
            ).rowcount
        for compound_id, score in sa_scores:
            conn.execute(
                "UPDATE compound SET rdk_sa_score=COALESCE(rdk_sa_score,sa_score,?), "
                "sa_score=COALESCE(sa_score,rdk_sa_score,?), modified_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND iteration=? AND (sa_score IS NULL OR rdk_sa_score IS NULL)",
                (score, score, compound_id, iteration),
            )
        return updated
