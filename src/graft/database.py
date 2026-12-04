"""SQLite workflow-state API."""
import sqlite3
import math
import time
from contextlib import contextmanager
from collections.abc import Iterable, Iterator
import fcntl
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from graft import _core
from graft.states import CompoundState as State
from graft.states import GrowthTaskState as Growth
from graft.states import GlideRetryState as GlideRetry


RDK_DESCRIPTOR_TYPES = {
    'rdk_sa_score': 'REAL', 'rdk_qed': 'REAL', 'rdk_mw': 'REAL',
    'rdk_clogp': 'REAL', 'rdk_tpsa': 'REAL', 'rdk_hbd': 'INTEGER',
    'rdk_hba': 'INTEGER', 'rdk_rotatable_bonds': 'INTEGER',
    'rdk_formal_charge': 'INTEGER', 'rdk_heavy_atoms': 'INTEGER',
    'rdk_aromatic_rings': 'INTEGER', 'rdk_fraction_csp3': 'REAL',
    'rdk_ro5_violations': 'INTEGER', 'rdk_veber_pass': 'INTEGER',
    'rdk_pains_alerts': 'INTEGER', 'rdk_brenk_alerts': 'INTEGER',
}


def score_retry_requests(path, iteration, stage):
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='score_restart_retry'").fetchone():
            return []
        return conn.execute('SELECT compound_id,token FROM score_restart_retry '
                            'WHERE iteration=? AND stage=? AND pending=1 ORDER BY compound_id',
                            (iteration, stage)).fetchall()


def _ensure_score_retry_schema(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS score_restart_retry ('
                 'iteration INTEGER NOT NULL,stage TEXT NOT NULL,'
                 'compound_id INTEGER NOT NULL REFERENCES compound(id) ON DELETE CASCADE,'
                 'token TEXT NOT NULL,pending INTEGER NOT NULL,'
                 'previous_state TEXT,previous_failure TEXT,'
                 'PRIMARY KEY(iteration,stage,compound_id))')


def _md_retry_policy(conn, iteration):
    return (conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_retry_policy'").fetchone()
            and conn.execute('SELECT 1 FROM iteration_md_retry_policy WHERE iteration=?',
                             (iteration,)).fetchone())


def _request_md_retries(conn, iteration):
    """One durable retry per selected compound, independent of driver restarts."""
    import json
    import uuid
    _ensure_score_retry_schema(conn)
    saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                         (iteration,)).fetchone()
    if saved is None:
        return
    for cid in json.loads(saved[0]):
        row = conn.execute('SELECT state,failed_stage,failure_message,md_gbsa_score FROM compound '
                           'WHERE id=? AND iteration=?', (cid, iteration)).fetchone()
        if row and row[3] is None and row[:2] == (State.FAILED, 'md_gbsa'):
            conn.execute('INSERT OR IGNORE INTO score_restart_retry VALUES (?,?,?,?,1,?,?)',
                         (iteration, 'md_gbsa', cid, uuid.uuid4().hex, row[0], row[2]))


def enable_md_cycle_retries(path, iteration):
    """Adopt one in-cycle retry without changing frozen science or native jobs."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                             (iteration,)).fetchone()
        if saved is None:
            return
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_md_retry_policy ('
                     'iteration INTEGER PRIMARY KEY, refresh_fep INTEGER NOT NULL DEFAULT 0)')
        first = conn.execute('INSERT OR IGNORE INTO iteration_md_retry_policy(iteration) VALUES (?)',
                             (iteration,)).rowcount
        _request_md_retries(conn, iteration)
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
                    (row[1:] != (State.FAILED, 'md_gbsa') or not retry or retry[0])):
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


def request_md_cycle_retries(path, iteration):
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if _md_retry_policy(conn, iteration):
            _request_md_retries(conn, iteration)


def request_authorized_md_retries(path, iteration, compound_ids):
    """Queue explicit operator retries; workers still prove native termination."""
    import json
    import uuid
    ids = list(dict.fromkeys(compound_ids))
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',
                             (iteration,)).fetchone()
        if not saved or not set(ids) <= set(json.loads(saved[0])):
            raise ValueError('Manual MD retry must belong to the frozen selection')
        _ensure_score_retry_schema(conn)
        conn.execute('CREATE TABLE IF NOT EXISTS md_manual_retry_history ('
                     'iteration INTEGER NOT NULL,compound_id INTEGER NOT NULL,token TEXT NOT NULL,'
                     'previous_record TEXT,requested_at REAL NOT NULL,PRIMARY KEY(iteration,compound_id,token))')
        tokens = {}
        for cid in ids:
            row = conn.execute('SELECT state,failed_stage,failure_message,md_gbsa_score FROM compound '
                               'WHERE iteration=? AND id=?', (iteration,cid)).fetchone()
            if not row or row[3] is not None or row[:2] != (State.FAILED,'md_gbsa'):
                raise ValueError(f'CMPID_{cid}: only unscored failed MD compounds can be retried')
            previous = conn.execute('SELECT * FROM score_restart_retry WHERE iteration=? '
                                    "AND stage='md_gbsa' AND compound_id=?", (iteration,cid)).fetchone()
            if previous and previous[4]:
                tokens[cid] = previous[3]
                continue
            token = uuid.uuid4().hex
            conn.execute('INSERT INTO md_manual_retry_history VALUES (?,?,?,?,?)',
                         (iteration,cid,token,json.dumps(previous),time.time()))
            conn.execute("INSERT INTO score_restart_retry VALUES (?,'md_gbsa',?,?,1,?,?) "
                         'ON CONFLICT(iteration,stage,compound_id) DO UPDATE SET token=excluded.token,'
                         'pending=1,previous_state=excluded.previous_state,previous_failure=excluded.previous_failure',
                         (iteration,cid,token,row[0],row[2]))
            tokens[cid] = token
        return tokens


def restart_unstarted_md_selection(path, iteration, expected, settings, evidence, backup):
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
    with connect(path) as conn:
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
            if state != (State.FAILED, 'md_gbsa', None) or conn.execute(
                    'SELECT 1 FROM compound_md_gbsa_result WHERE compound_id=?', (cid,)).fetchone():
                raise RuntimeError('Only unscored failed MD compounds permit startup recovery')
        if score_retry_requests(path, iteration, 'md_gbsa'):
            raise RuntimeError('An existing MD retry still requires recovery; no startup restart')
        backup = Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite startup recovery backup: {backup}')
        with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True) as source:
            with sqlite3.connect(backup) as target:
                source.backup(target)
        conn.execute('CREATE TABLE IF NOT EXISTS md_startup_restart_history ('
                     'id INTEGER PRIMARY KEY,iteration INTEGER NOT NULL,previous_selection TEXT NOT NULL,'
                     'replacement_settings TEXT NOT NULL,evidence TEXT NOT NULL,created REAL NOT NULL)')
        conn.execute('INSERT INTO md_startup_restart_history(iteration,previous_selection,replacement_settings,evidence,created) '
                     'VALUES (?,?,?,?,?)', (iteration,json.dumps(expected),json.dumps(settings),json.dumps(evidence),time.time()))
        conn.execute('UPDATE iteration_md_gbsa_selection SET settings=? WHERE iteration=?', (json.dumps(settings,sort_keys=True),iteration))
        conn.executemany('UPDATE compound SET state=?,failed_stage=NULL,failure_message=NULL,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         ((State.MD_GBSA_RUNNING,cid) for cid in ids))
        # Retain consumed automatic retry tokens: this grants one explicit new
        # attempt, without silently replenishing the automatic retry budget.
        for table, condition, params in (
                ('stage_timing', 'iteration=? AND stage=?', (iteration,'md-gbsa')),
                ('iteration_timing', 'iteration=?', (iteration,))):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                conn.execute(f'UPDATE {table} SET finished_at=NULL WHERE {condition}', params)
        if _md_retry_policy(conn, iteration):
            conn.execute('UPDATE iteration_md_retry_policy SET refresh_fep=1 WHERE iteration=?', (iteration,))
        return dict(ids=ids, settings=settings)


def _completed_md_ids(conn, iteration):
    if 'md_gbsa_score' not in {r[1] for r in conn.execute('PRAGMA table_info(compound)')}:
        return set()
    return {cid for cid,score in conn.execute('SELECT id,md_gbsa_score FROM compound WHERE iteration=?',
                                             (iteration,)) if score is not None and math.isfinite(score)}


def completed_md_ids(path, iteration):
    with connect(path) as conn:
        return _completed_md_ids(conn,iteration)


def insert_reference_compounds(conn, references):
    """Import supplied finite reference energies independently of execution settings."""
    ensure_md_gbsa_schema(conn)
    conn.executemany(
        'INSERT INTO compound (name,smiles,iteration,dG_exp,docking_score,'
        'prime_gbsa_score,amber_gbsa_score,md_gbsa_score,state) '
        "VALUES (?,?,?,?,?,?,?,?,'reference')", references)


def reference_score_records(path):
    """Original reference identities and committed ensembles for file export."""
    import json
    with connect(path) as conn:
        rows = conn.execute('SELECT id,name,smiles,amber_gbsa_score,prime_gbsa_score,md_gbsa_score '
                            'FROM compound WHERE iteration=0 ORDER BY id').fetchall()
        results = (dict(conn.execute('SELECT r.compound_id,r.result FROM compound_md_gbsa_result r '
                                     'JOIN compound c ON c.id=r.compound_id WHERE c.iteration=0'))
                   if conn.execute("SELECT 1 FROM sqlite_master WHERE name='compound_md_gbsa_result'").fetchone() else {})
    fields = ('id','name','smiles','amber_gbsa_score','prime_gbsa_score','md_gbsa_score')
    return [dict(zip(fields,r), result=json.loads(results[r[0]]) if r[0] in results else None) for r in rows]


def mark_reference_cache_import(conn):
    """A failed initialization must retry cache restoration before any claims."""
    conn.execute('CREATE TABLE IF NOT EXISTS reference_score_cache_import ('
                 'id INTEGER PRIMARY KEY CHECK(id=1),pending INTEGER NOT NULL)')
    conn.execute('INSERT OR IGNORE INTO reference_score_cache_import VALUES (1,1)')


def reference_cache_import_pending(path):
    with connect(path) as conn:
        return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='reference_score_cache_import'").fetchone()
                    and conn.execute('SELECT 1 FROM reference_score_cache_import WHERE id=1 AND pending=1').fetchone())


def _finish_reference_cache_import(conn):
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='reference_score_cache_import'").fetchone():
        conn.execute('UPDATE reference_score_cache_import SET pending=0 WHERE id=1')


def finish_reference_cache_import(path):
    with connect(path) as conn:
        _finish_reference_cache_import(conn)


def restore_reference_score_records(path, updates, md):
    """Atomically seed only fresh reference rows; never alter live scientific work."""
    import json
    from graft.reference_scores import validate_result
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        rows = {r[1]:r for r in conn.execute('SELECT id,name,smiles,state,iteration FROM compound')}
        if any(r[3:] != (State.REFERENCE,0) for r in rows.values()):
            raise RuntimeError('Reference cache import requires a fresh, unclaimed reference database')
        if md_gbsa_selection(path,0) is not None:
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
                    if isinstance(score,bool) or not isinstance(score,(int,float)) or not math.isfinite(score):
                        raise ValueError('Cached reference score must be finite')
                    conn.execute(f'UPDATE compound SET {column}=? WHERE id=?', (score,rows[name][0]))
                    changed = True
            if changed:
                updated_names.add(name)
        if md is not None:
            ensure_md_gbsa_schema(conn)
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
                             (result['mean'],result['std'],len(result['snapshots']),State.MD_GBSA_DONE,cid))
        _finish_reference_cache_import(conn)
        return len(updated_names)


def reset_latest_glide_after_native_retirement(path, iteration, backup):
    """Explicit maintenance only; caller holds stage locks and verifies native retirement.

    Archive the owned Glide directory separately. Never invoke automatically.
    Keep upstream science and every earlier iteration; refuse downstream science.
    """
    with connect(path) as conn:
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
        backup = Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite Glide restart backup: {backup}')
        with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True) as source:
            with sqlite3.connect(backup) as destination:
                source.backup(destination)
        count = conn.execute('UPDATE compound SET docking_score=NULL,state=?,failed_stage=NULL,'
                             'failure_message=NULL,modified_at=CURRENT_TIMESTAMP WHERE iteration=?',
                             (State.LIGPREPPED, iteration)).rowcount
        for table in ('glide_timeout_collection', 'glide_license_retry', 'glide_license_audit',
                      'glide_shared_plan', 'glide_shared_publication', 'glide_batch_runtime',
                      'glide_native_terminal'):
            if table in tables:
                conn.execute(f'DELETE FROM {table} WHERE iteration=?', (iteration,))
        if 'stage_timing' in tables:
            conn.execute("DELETE FROM stage_timing WHERE iteration=? AND stage='glide'", (iteration,))
        return count


def restart_calculation_stage(path, iteration):
    """The latest cycle resumes at its last entered GBSA stage, never by folder alone."""
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='compound'").fetchone():
            return None
        if conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0] != iteration:
            return None
        if _completed_md_ids(conn,iteration):
            return 'md-gbsa'
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_gbsa_selection'").fetchone():
            if conn.execute('SELECT 1 FROM iteration_md_gbsa_selection WHERE iteration=?',(iteration,)).fetchone():
                return 'md-gbsa'
        for stage,state,column in [('prime_gbsa',State.PRIME_GBSA_RUNNING,'prime_gbsa_score'),
                                   ('amber-gbsa',State.AMBER_RUNNING,'amber_gbsa_score')]:
            if conn.execute(f'SELECT 1 FROM compound WHERE iteration=? AND '
                            f'({column} IS NOT NULL OR state=? OR failed_stage=?) LIMIT 1',
                            (iteration,state,stage.replace('-','_'))).fetchone():
                return stage
    return None


def running_calculation_stages(path, iteration):
    mapping = {State.LIGPREP_RUNNING:'ligprep',State.GLIDE_RUNNING:'glide',
               State.AMBER_RUNNING:'amber-gbsa',State.PRIME_GBSA_RUNNING:'prime_gbsa'}
    with connect(path) as conn:
        return {mapping[state] for (state,) in conn.execute('SELECT DISTINCT state FROM compound WHERE iteration=?',
                                                           (iteration,)) if state in mapping}


def request_latest_score_retries(args, requested=None):
    """Prime retries on restart; MD has one retry for the entire cycle."""
    import json
    import uuid
    with connect(args.db_path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='compound'").fetchone():
            return None
        latest = conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0]
    if (latest is not None and (requested is None or requested == latest)
            and md_gbsa_selection(args.db_path, latest) is not None):
        enable_md_cycle_retries(args.db_path, latest)
    with connect(args.db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compound'").fetchone():
            return None
        latest = conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0]
        if latest is None or (requested is not None and requested != latest):
            return None
        _ensure_score_retry_schema(conn)
        rows = {r[0]:r for r in conn.execute('SELECT id,state,failed_stage,failure_message,'
                        'prime_gbsa_score,md_gbsa_score FROM compound WHERE iteration=?',(latest,))}
        selected = {}
        saved = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_gbsa_selection'").fetchone():
            saved = conn.execute('SELECT candidates FROM iteration_md_gbsa_selection WHERE iteration=?',(latest,)).fetchone()
            if saved:
                selected['md_gbsa'] = json.loads(saved[0])
        md_done = _completed_md_ids(conn,latest)
        if saved or md_done:
            # The frozen MD stage already owns this cycle; do not backfill Prime.
            conn.execute("UPDATE score_restart_retry SET pending=0 WHERE iteration=? AND stage='prime_gbsa'",(latest,))
        elif getattr(args,'prime_gbsa_enabled',True):
            ranked = _prime_ranked_rows(conn,latest,_iteration_rows(conn,latest),amber_keep_count(args))
            ranked = _stage_selected_rows(conn, latest, 'prime_gbsa', ranked, args.prime_gbsa_input_count)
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
                if row[1] != State.FAILED or row[2] != stage:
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


def finish_score_retry(path, iteration, stage, cid, token, *, rearm=True):
    """Rearm only the requested missing score; leave successful results intact."""
    column = {'prime_gbsa':'prime_gbsa_score','md_gbsa':'md_gbsa_score'}[stage]
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute('SELECT 1 FROM score_restart_retry WHERE iteration=? AND stage=? '
                            'AND compound_id=? AND token=? AND pending=1',(iteration,stage,cid,token)).fetchone():
            return
        state = State.MD_GBSA_RUNNING if stage=='md_gbsa' else (State.REFERENCE if iteration==0 else State.DOCKED)
        if rearm and (stage!='prime_gbsa' or not _completed_md_ids(conn,iteration)):
            conn.execute(f'UPDATE compound SET state=?,failed_stage=NULL,failure_message=NULL,'
                         f'modified_at=CURRENT_TIMESTAMP WHERE id=? AND iteration=? AND {column} IS NULL '
                         'AND state=? AND failed_stage=?',(state,cid,iteration,State.FAILED,stage))
        conn.execute('UPDATE score_restart_retry SET pending=0 WHERE iteration=? AND stage=? AND compound_id=? AND token=?',
                     (iteration,stage,cid,token))


def ensure_rdkit_descriptor_columns(conn):
    """Add nullable properties without replacing rows, results or active claims."""
    columns = {row[1] for row in conn.execute('PRAGMA table_info(compound)')}
    for name, sql_type in RDK_DESCRIPTOR_TYPES.items():
        if name not in columns:
            conn.execute(f'ALTER TABLE compound ADD COLUMN {name} {sql_type}')
    if 'sa_score' in columns:
        conn.execute('UPDATE compound SET rdk_sa_score=sa_score '
                     'WHERE rdk_sa_score IS NULL AND sa_score BETWEEN 1 AND 10')
        conn.execute('UPDATE compound SET sa_score=rdk_sa_score '
                     'WHERE sa_score IS NULL AND rdk_sa_score BETWEEN 1 AND 10')


def ensure_druglike_selection_ownership(conn):
    """Retain iteration ownership after manual deletion of compound rows.

    Backfill only from surviving compounds during the non-destructive schema
    migration. Already orphaned legacy rows remain unattributed, never guessed.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='compound_druglike_selection'").fetchone():
        return
    columns = {row[1] for row in conn.execute('PRAGMA table_info(compound_druglike_selection)')}
    if 'iteration' in columns:
        return
    conn.execute('ALTER TABLE compound_druglike_selection ADD COLUMN iteration INTEGER')
    conn.execute('UPDATE compound_druglike_selection SET iteration='
                 '(SELECT c.iteration FROM compound c WHERE c.id=compound_id) '
                 'WHERE EXISTS (SELECT 1 FROM compound c WHERE c.id=compound_id)')


def connect(path: str | Path) -> sqlite3.Connection:
    return _core.open_sqlite(Path(path))


def distribution_snapshot(path, iteration=None):
    """Read one consistent diagnostic snapshot, without migrations or claims."""
    import json

    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('PRAGMA busy_timeout=30000')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('BEGIN')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(compound)')}
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        wanted = ['id', 'name', 'smiles', 'iteration', 'state', 'failed_stage',
                  'docking_score', 'amber_gbsa_score', 'prime_gbsa_score', 'fep_score',
                  'sa_score', *RDK_DESCRIPTOR_TYPES]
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


def lock_path(path: str | Path, suffix: str) -> Path:
    """Keep workflow locks beside the project SQLite file in its output folder."""
    db_path = Path(path).expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path.with_name(f"{db_path.name}.{suffix}.lock")


def migrate_project_database(legacy_path: str | Path, path: str | Path) -> bool:
    """Copy a legacy DB to the output directory, including committed WAL data."""
    legacy_path, path = Path(legacy_path), Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or not legacy_path.is_file():
        return False
    with lock_path(path, "migration").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if path.exists():
            return False
        fd, name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".migration", dir=path.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            source = sqlite3.connect(legacy_path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                target = sqlite3.connect(temporary)
                try:
                    source.backup(target)
                finally:
                    target.close()
            finally:
                source.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Copied existing project database to {path}; original retained at {legacy_path}.")
    return True


def initialize(
    project_toml: str | Path, schrodinger: str | Path | None = None
) -> SimpleNamespace:
    return _core.configure_project(project_toml, Path(schrodinger) if schrodinger else None)


@contextmanager
def stage_lock(path: str | Path, stage: str) -> Iterator[None]:
    """Prevent overlapping local invocations of one project stage."""
    lock_file = lock_path(path, f"{stage}.driver").open("a")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock_file.close()
        raise RuntimeError(f"Stage {stage} is already running for {path}") from exc
    try:
        yield
    finally:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def set_state(
    path: str | Path,
    ids: Iterable[int],
    state: str,
    failed_stage: str | None = None,
    failure_message: str | None = None,
) -> None:
    return _core.set_compound_state(
        ids,
        state,
        failed_stage,
        failure_message,
        db_path=path,
    )


def claim_compounds(
    path: str | Path,
    ids: Iterable[int],
    expected_state: str | tuple[str, ...],
    claimed_state: str,
) -> list[int]:
    """Atomically transition eligible compounds and return claimed IDs."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    expected_states = (
        (expected_state,) if isinstance(expected_state, str) else expected_state
    )
    if not expected_states:
        return []
    if expected_states == (claimed_state,):
        raise ValueError("Claimed state must differ from expected state")

    conn = _core.open_sqlite(Path(path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        state_marks = ",".join("?" for _ in expected_states)
        claimed_ids = []
        for start in range(0, len(ids), 500):
            batch = ids[start : start + 500]
            marks = ",".join("?" for _ in batch)
            eligible = conn.execute(
                f"SELECT id FROM compound WHERE state IN ({state_marks}) "
                f"AND id IN ({marks})",
                [*expected_states, *batch],
            ).fetchall()
            claimed_ids.extend(row[0] for row in eligible)
        if not claimed_ids:
            conn.commit()
            return []

        for start in range(0, len(claimed_ids), 500):
            batch = claimed_ids[start : start + 500]
            marks = ",".join("?" for _ in batch)
            conn.execute(
                f"""
                UPDATE compound
                SET state=?, failed_stage=NULL, failure_message=NULL,
                    modified_at=CURRENT_TIMESTAMP
                WHERE state IN ({state_marks}) AND id IN ({marks})
                """,
                [claimed_state, *expected_states, *batch],
            )
        conn.commit()
        return claimed_ids
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def find_iteration(stage: str, path: str | Path) -> int | None:
    return _core.find_iteration_for_state(stage, path)


_PRE_DOCKING_STATES = {
    State.GENERATED, State.SYNTHETIC_RUNNING, State.LIGPREP_RUNNING,
    State.LIGPREPPED, State.GLIDE_RUNNING,
}


def _iteration_rows(conn, iteration):
    return conn.execute(
        "SELECT id,state,docking_score,prime_gbsa_score FROM compound WHERE iteration=?",
        (iteration,),
    ).fetchall()


def _crem_record(conn, iteration):
    import json
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_crem'").fetchone():
        return None
    row = conn.execute('SELECT plan,state,population_count,stop_reason FROM iteration_crem WHERE iteration=?',
                       (iteration,)).fetchone()
    return dict(plan=json.loads(row[0]),state=row[1],population_count=row[2],stop_reason=row[3]) if row else None


def crem_generation(path, iteration):
    with connect(path) as conn:
        return _crem_record(conn, iteration)


def crem_iterations(path):
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_crem'").fetchone():
            return []
        return [r[0] for r in conn.execute('SELECT iteration FROM iteration_crem ORDER BY iteration')]


def crem_pending_iteration(path):
    for iteration in crem_iterations(path):
        if crem_generation(path, iteration)['state'] != Growth.DONE:
            return iteration
    return None


def _generation_readiness_reason(conn, iteration, target_count):
    saved = _crem_record(conn, iteration)
    count = conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]
    if saved is not None:
        if saved['state'] != Growth.DONE:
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


def generation_readiness_reason(path, iteration, target_count):
    with connect(path) as conn:
        return _generation_readiness_reason(conn, iteration, target_count)


def freeze_crem_generation(path, iteration, plan):
    """Pin inputs and parents before calculator claims; never convert live work."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_crem ('
                     'iteration INTEGER PRIMARY KEY,plan TEXT NOT NULL,state TEXT NOT NULL,'
                     'population_count INTEGER,stop_reason TEXT)')
        conn.execute('CREATE TABLE IF NOT EXISTS crem_compound_pose ('
                     'compound_id INTEGER PRIMARY KEY REFERENCES compound(id),iteration INTEGER NOT NULL,'
                     'molblock TEXT NOT NULL,history TEXT NOT NULL,properties TEXT NOT NULL)')
        saved = _crem_record(conn, iteration)
        if saved:
            if saved['plan'] != plan:
                raise RuntimeError('Frozen CReM generation settings/parents changed; results retained')
            return saved
        if conn.execute('SELECT 1 FROM compound WHERE iteration=?', (iteration,)).fetchone():
            raise RuntimeError('Cannot convert an existing population to CReM')
        _mark_iteration_workspace_prepared(conn, iteration)
        conn.execute('INSERT INTO iteration_crem VALUES (?,?,?,NULL,NULL)',
                     (iteration,json.dumps(plan,sort_keys=True),Growth.RUNNING))
        return _crem_record(conn, iteration)


def crem_parent_poses(path, iteration, count):
    """Return the preceding elites with their original fixed-frame provenance."""
    return crem_parent_selection(path, iteration, count)[1]


def crem_parent_selection(path, iteration, count):
    """Choose one finite score source in priority order, never mix energies."""
    import json
    selection = md_gbsa_selection(path, iteration)
    if selection is not None and md_gbsa_completion_reason(path, iteration):
        raise RuntimeError('CReM parents require completed preceding MD-GBSA work')
    with connect(path) as conn:
        rows = conn.execute('SELECT c.id,c.smiles,c.fep_score,c.md_gbsa_score,c.prime_gbsa_score,'
                            'c.amber_gbsa_score,c.docking_score,p.molblock,p.history,p.properties '
                            'FROM compound c LEFT JOIN crem_compound_pose p ON p.compound_id=c.id '
                            'WHERE c.iteration=?', (iteration,)).fetchall()
    sources = ('fep', 'md_gbsa', 'prime_gbsa', 'amber_gbsa', 'docking')
    for column, source in enumerate(sources, 2):
        ranked = [r for r in rows if r[column] is not None and math.isfinite(r[column])]
        if source == 'md_gbsa' and ranked:
            if selection is None:
                raise RuntimeError('CReM MD-GBSA elites require a saved MD-GBSA selection')
            selected = set(selection['ids'])
            ranked = [r for r in ranked if r[0] in selected]
        if not ranked:
            continue
        ranked = sorted(ranked, key=lambda r: (r[column], r[0]))
        with connect(path) as conn:
            ranked = _score_diverse_rows(conn, iteration, 'crem_elites', ranked, count)
        if any(r[7] is None for r in ranked):
            raise RuntimeError(f'Selected {source} elite is missing CReM pose provenance; no replacement parent selected')
        return source, [dict(compound_id=r[0],smiles=r[1],score=r[column],molblock=r[7],
                             history=json.loads(r[8]),properties=json.loads(r[9])) for r in ranked]
    return None, []


def project_smiles(path):
    with connect(path) as conn:
        return [(cid, _core.canonicalize_smiles(smiles)) for cid,smiles in
                conn.execute('SELECT id,smiles FROM compound ORDER BY id')]


def crem_parent_docking_scores(path, iteration, ids):
    """Require exact preceding-iteration parent identities and finite Glide scores."""
    with connect(path) as conn:
        rows = conn.execute('SELECT id,docking_score FROM compound WHERE iteration=?', (iteration,)).fetchall()
    wanted = set(ids)
    scores = {cid: score for cid, score in rows if cid in wanted}
    if set(scores) != wanted or any(v is None or not math.isfinite(v) for v in scores.values()):
        raise RuntimeError('Selected elite lacks a finite preceding-iteration docking score')
    return scores


def crem_glide_references(path, iteration):
    """Read only the immutable parent-specific protocol; legacy plans keep their inputs."""
    saved = crem_generation(path, iteration)
    if not saved or saved['plan']['protocol'] != 'crem_parent_docking_mcs_v1':
        return {}
    refs = {p['compound_id']: p['docking_reference'] for p in saved['plan']['parents']}
    if not refs or any(ref['compound_id'] != cid for cid, ref in refs.items()):
        raise RuntimeError('Invalid frozen CReM parent docking references')
    return refs


def validate_crem_parent_assignments(path, iteration):
    import json
    refs = crem_glide_references(path, iteration)
    if not refs:
        return False
    with connect(path) as conn:
        rows = conn.execute('SELECT c.id,c.similar_to,p.history FROM compound c '
                            'LEFT JOIN crem_compound_pose p ON p.compound_id=c.id WHERE c.iteration=?',
                            (iteration,))
        for cid, parent, history in rows:
            if parent not in refs or history is None or json.loads(history).get('generation_parent_id') != parent:
                raise RuntimeError(f'CReM parent reference/ancestry mismatch for CMPID_{cid}')
    return True


def growth_pipeline_results(path, iteration):
    """Stream a deterministic representative of each passing generated identity."""
    import json
    with growth_connection(path) as conn:
        for smiles,block,history,props in conn.execute(
                'SELECT c.smiles,p.molblock,p.history,p.properties FROM combichem3d_pose p '
                'JOIN compound c ON c.id=p.compound_id WHERE p.id IN '
                '(SELECT MIN(id) FROM combichem3d_pose WHERE generated=1 AND output_passed=1 '
                'AND iteration=? GROUP BY compound_id) ORDER BY p.id', (iteration,)):
            yield dict(smiles=smiles,molblock=block,history=json.loads(history),properties=json.loads(props))


def import_crem_results(path, iteration, records, stop_reason):
    """Atomically publish raw novel identities, provenance and completion, even below target."""
    import json
    if stop_reason not in ('target_count', 'exhausted'):
        raise ValueError('CReM generation must finish or exhaust before importing results')
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved = _crem_record(conn, iteration)
        if saved is None:
            raise RuntimeError('CReM generation has no frozen plan')
        if saved['state'] == Growth.DONE:
            reason = _generation_readiness_reason(conn, iteration, saved['plan']['target_count'])
            if reason:
                raise RuntimeError(reason)
            return saved['population_count']
        existing = {_core.canonicalize_smiles(r[0]) for r in conn.execute('SELECT smiles FROM compound')}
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
            smiles = _core.canonicalize_smiles(row['smiles'])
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
                                 (f'CREM_I{iteration:02d}_{count+1:06d}',smiles,iteration,State.GENERATED,parent_id))
            cid = cursor.lastrowid
            conn.execute('UPDATE compound SET name=? WHERE id=?', (f'CMPID_{cid}',cid))
            conn.execute('INSERT INTO crem_compound_pose VALUES (?,?,?,?,?)',
                         (cid,iteration,row['molblock'],json.dumps(row['history']),json.dumps(row['properties'])))
            existing.add(smiles)
            count += 1
        conn.execute('UPDATE iteration_crem SET state=?,population_count=?,stop_reason=? WHERE iteration=?',
                     (Growth.DONE,count,stop_reason,iteration))
        return count


def _docking_completion_reason(rows, target_count, conn=None, iteration=None):
    if conn is not None:
        reason = _generation_readiness_reason(conn, iteration, target_count)
        if reason:
            return reason
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_retry'").fetchone():
            if conn.execute("SELECT 1 FROM glide_license_retry WHERE iteration=? AND state!='done' LIMIT 1",
                            (iteration,)).fetchone():
                return 'Glide license retry queue pending'
        if _glide_license_inspection_pending(conn, iteration):
            return 'Glide license failure inspection pending'
        if _glide_shared_publication_pending(conn, iteration):
            return 'Glide shared pose publication pending'
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_timeout_collection'").fetchone():
            if conn.execute('SELECT 1 FROM glide_timeout_collection WHERE iteration=? AND completed=0',
                            (iteration,)).fetchone():
                return 'Glide timeout result collection pending'
    elif len(rows) < target_count:
        return f"generation incomplete ({len(rows)}/{target_count} compounds)"
    unfinished = sum(state in _PRE_DOCKING_STATES for _, state, _, _ in rows)
    if unfinished:
        return f"{unfinished} compounds still awaiting LigPrep/Glide completion"
    return None


def docking_completion_reason(path, iteration, target_count):
    """Wait for the entire iteration, including retryable upstream work."""
    with connect(path) as conn:
        return _docking_completion_reason(_iteration_rows(conn, iteration), target_count, conn, iteration)


def stage_is_running(path, stage):
    try:
        with stage_lock(path, stage):
            return False
    except RuntimeError:
        return True


def upstream_completion_reason(path, iteration, target_count, stage,
                               synthetic_enabled=False):
    """Require a full iteration and finished upstream workers before starting."""
    upstream = ['generate', 'druglike', 'synthetic_feasibility'] if stage == 'ligprep' else ['generate', 'druglike', 'synthetic_feasibility', 'ligprep']
    for worker in upstream:
        if stage_is_running(path, worker):
            return f'{worker} worker still running'
    reason = druglike_completion_reason(path, iteration)
    if reason:
        return reason
    with connect(path) as conn:
        rows = _iteration_rows(conn, iteration)
        reason = _generation_readiness_reason(conn, iteration, target_count)
        if reason:
            return reason
        blocked = {State.SYNTHETIC_RUNNING}
        if stage == 'glide':
            blocked.update((State.GENERATED, State.LIGPREP_RUNNING))
        if any(state in blocked for _, state, _, _ in rows):
            return 'upstream compounds still pending or running'
        if synthetic_enabled and conn.execute(
            'SELECT 1 FROM compound WHERE iteration=? AND state NOT IN (?,?,?) '
            'AND synthetic_feasibility IS NULL LIMIT 1', (iteration, State.FAILED, State.SA_REJECTED, State.DRUGLIKE_REJECTED)
        ).fetchone():
            return 'synthetic feasibility assessment incomplete'
    return None


def reset_unsubmitted_prime_gbsa(path, iteration, protected_ids=()):
    """Recover claims without a durable submission; caller holds prime_gbsa lock."""
    protected = set(protected_ids)
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        ids = [cid for (cid,) in conn.execute(
            'SELECT id FROM compound WHERE iteration=? AND state=? AND prime_gbsa_score IS NULL',
            (iteration, State.PRIME_GBSA_RUNNING)) if cid not in protected]
        for cid in ids:
            conn.execute('UPDATE compound SET state=?, modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         (State.REFERENCE if iteration == 0 else State.DOCKED, cid))
        return ids


def _attraction_policy(conn, iteration, stage):
    import json
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_attraction_point'").fetchone():
        return None
    row = conn.execute('SELECT point,distances,source,source_sha256 FROM iteration_attraction_point '
                       'WHERE iteration=? AND stage=?', (iteration,stage)).fetchone()
    return (dict(point=json.loads(row[0]) if row[0] is not None else None,
                 distances=json.loads(row[1]),source=row[2],source_sha256=row[3]) if row else None)


def attraction_policy(path, iteration, stage):
    with connect(path) as conn:
        return _attraction_policy(conn, iteration, stage)


def freeze_glide_pose_policy(path, iteration, point):
    """Freeze pose selection once; already scored iterations retain legacy reduction."""
    import json
    from graft.glide_pose_selection import validate_point
    point = validate_point(point)
    if iteration < 1:
        return None
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_attraction_point ('
                     'iteration INTEGER NOT NULL,stage TEXT NOT NULL,point TEXT,distances TEXT NOT NULL,'
                     'source TEXT,source_sha256 TEXT,PRIMARY KEY(iteration,stage))')
        saved = _attraction_policy(conn, iteration, 'glide_pose')
        if saved is not None:
            return saved['point']
        if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND docking_score IS NOT NULL LIMIT 1',
                        (iteration,)).fetchone():
            point = None
        conn.execute('INSERT INTO iteration_attraction_point VALUES (?,?,?,?,?,?)',
                     (iteration,'glide_pose',json.dumps(point) if point is not None else None,'{}',None,None))
        return list(point) if point is not None else None


def _attraction_input_rows(conn, iteration):
    rows = conn.execute('SELECT id,name,docking_score FROM compound WHERE iteration=? ORDER BY id',
                        (iteration,)).fetchall()
    return [r for r in rows if iteration == 0 or (r[2] is not None and math.isfinite(r[2]))]


def attraction_input_rows(path, iteration):
    with connect(path) as conn:
        return _attraction_input_rows(conn, iteration)


def _attraction_stage_started(conn, iteration, stage):
    if (conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_score_selection'").fetchone()
            and conn.execute('SELECT 1 FROM iteration_score_selection WHERE iteration=? AND stage=?',
                             (iteration, stage)).fetchone()):
        return True
    column, state = {'amber_gbsa':('amber_gbsa_score',State.AMBER_RUNNING),
                     'prime_gbsa':('prime_gbsa_score',State.PRIME_GBSA_RUNNING),
                     'md_gbsa':('md_gbsa_score',State.MD_GBSA_RUNNING),
                     'fep':('fep_score',State.FEP_RUNNING)}[stage]
    if conn.execute(f'SELECT 1 FROM compound WHERE iteration=? AND '
                    f'({column} IS NOT NULL OR state=? OR failed_stage=?) LIMIT 1',
                    (iteration,state,stage)).fetchone():
        return True
    table = {'md_gbsa':'iteration_md_gbsa_selection','fep':'iteration_fep_selection'}.get(stage)
    return bool(table and conn.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table,)).fetchone()
                and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=?',(iteration,)).fetchone())


def attraction_stage_started(path, iteration, stage):
    with connect(path) as conn:
        return _attraction_stage_started(conn, iteration, stage)


def freeze_attraction_policy(path, iteration, stage, point, distances, source=None, source_sha256=None,
                             expected_rows=None):
    """Freeze a stage's pose preference before atomic candidate ranking/claims."""
    import json
    if stage not in {'amber_gbsa','prime_gbsa','md_gbsa','fep'}:
        raise ValueError('Unknown attraction-point selection stage')
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_attraction_point ('
                     'iteration INTEGER NOT NULL,stage TEXT NOT NULL,point TEXT,distances TEXT NOT NULL,'
                     'source TEXT,source_sha256 TEXT,PRIMARY KEY(iteration,stage))')
        saved = _attraction_policy(conn, iteration, stage)
        if saved is not None:
            return saved
        if point is not None:
            if _attraction_stage_started(conn, iteration, stage):
                raise RuntimeError('Downstream selection started during attraction-point preparation')
            if expected_rows is not None and _attraction_input_rows(conn, iteration) != expected_rows:
                raise RuntimeError('Glide inputs/scores changed during attraction-point preparation')
            if set(distances) != {str(r[0]) for r in _attraction_input_rows(conn, iteration)}:
                raise ValueError('Attraction-point measurements do not cover the exact source population')
            if any(isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) or x < 0
                   for x in distances.values()):
                raise ValueError('Invalid attraction-point distance')
        conn.execute('INSERT INTO iteration_attraction_point VALUES (?,?,?,?,?,?)',
                     (iteration,stage,json.dumps(point) if point is not None else None,
                      json.dumps(distances,sort_keys=True),source,source_sha256))
        return _attraction_policy(conn, iteration, stage)


def _attraction_order(conn, iteration, stage, rows):
    """Stable two-tier preference; retain the caller's scientific score order."""
    policy = _attraction_policy(conn, iteration, stage)
    if policy is None or policy['point'] is None:
        return rows
    distances = policy['distances']
    if any(str(row[0]) not in distances for row in rows):
        raise RuntimeError('Missing frozen attraction-point measurement; selection blocked')
    return sorted(rows, key=lambda row: distances[str(row[0])] > 2.0)


def attraction_order_ids(path, iteration, stage, ids):
    with connect(path) as conn:
        return [r[0] for r in _attraction_order(conn,iteration,stage,[(cid,) for cid in ids])]


def _score_diverse_rows(conn, iteration, stage, ranked, count):
    """Preserve contact tiers and score-source order while diversifying each tier."""
    from graft.chemistry.selection import score_diverse_ids
    if iteration == 0:
        return ranked[:count]
    policy = _attraction_policy(conn, iteration, stage)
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


def _stage_selected_rows(conn, iteration, stage, ranked, count, *, freeze=False):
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
    legacy = _attraction_stage_started(conn, iteration, stage)
    selected = ranked[:count] if legacy else _score_diverse_rows(conn, iteration, stage, ranked, count)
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


def amber_keep_count(args):
    return getattr(args, 'amber_keep_count', 500) if getattr(args, 'amber_gbsa_enabled', False) else None


def generation_completion_reason(args, iteration, elite_count):
    if getattr(args, 'generation_method', None) == 'crem':
        with connect(args.db_path) as conn:
            if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND state IN (?,?) LIMIT 1',
                            (iteration, State.MD_GBSA_RUNNING, State.FEP_RUNNING)).fetchone():
                return 'Existing MD-GBSA/FEP claims still running'
    options = {} if getattr(args, 'prime_gbsa_enabled', True) else {'prime_enabled': False}
    return iteration_completion_reason(args.db_path, iteration, args.target_count,
                                       args.prime_gbsa_input_count, elite_count, amber_keep_count(args), **options)


def _amber_rows(conn, iteration, keep_count=None, *, freeze=False):
    rows = conn.execute(
        'SELECT id,name,state,docking_score,amber_gbsa_score,prime_gbsa_score,fep_score,failed_stage '
        'FROM compound WHERE iteration=? AND (iteration=0 OR docking_score IS NOT NULL) ORDER BY id',
        (iteration,),
    ).fetchall()
    if iteration == 0:
        return _attraction_order(conn,iteration,'amber_gbsa',rows)
    if keep_count is None:
        return rows
    # Rank the final Glide population before excluding scored/failed/claimed
    # rows: they retain their positions and cannot trigger lower-ranked refill.
    ranked = sorted((r for r in rows if math.isfinite(r[3])), key=lambda r: (r[3],r[0]))
    ranked = _attraction_order(conn,iteration,'amber_gbsa',ranked)
    return _stage_selected_rows(conn, iteration, 'amber_gbsa', ranked, keep_count, freeze=freeze)


def _remember_amber_failure(conn, cid, message):
    conn.execute('CREATE TABLE IF NOT EXISTS amber_failure ('
                 'compound_id INTEGER PRIMARY KEY REFERENCES compound(id),message TEXT NOT NULL)')
    conn.execute('INSERT INTO amber_failure VALUES (?,?) ON CONFLICT(compound_id) DO NOTHING',
                 (cid, message or 'Amber calculation failed'))


def _amber_failure_ids(conn, iteration):
    ids = {row[0] for row in conn.execute(
        "SELECT id FROM compound WHERE iteration=? AND failed_stage='amber_gbsa'", (iteration,))}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='amber_failure'").fetchone():
        ids.update(row[0] for row in conn.execute('SELECT c.id FROM compound c JOIN amber_failure f '
                                                 'ON f.compound_id=c.id WHERE c.iteration=?', (iteration,)))
    return ids


def _amber_completion_reason(conn, iteration, target_count, keep_count=500):
    reason = _docking_completion_reason(_iteration_rows(conn, iteration), target_count, conn, iteration) if iteration > 0 else None
    if reason:
        return reason
    running = sum(r[2] == State.AMBER_RUNNING for r in _amber_rows(conn, iteration))
    if running:
        # A saved legacy all-pose run may include compounds outside the new
        # Glide shortlist. Its claims still require recovery, never abandonment.
        return f'{running} compounds still running Amber GBSA screening'
    rows = _amber_rows(conn, iteration, keep_count)
    failed_ids = _amber_failure_ids(conn, iteration)
    pending = sum(
        state == State.AMBER_RUNNING or
        (state != State.FAILED and cid not in failed_ids and (score is None or not math.isfinite(score)))
        for cid, _, state, _, score, _, _, failed_stage in rows
    )
    return f'{pending} compounds await Amber GBSA screening' if pending else None


def amber_completion_reason(path, iteration, target_count, keep_count=500):
    with connect(path) as conn:
        return _amber_completion_reason(conn, iteration, target_count, keep_count)


def _prime_ranked_rows(conn, iteration, rows, amber_keep_count):
    docking = sorted((r for r in rows if r[2] is not None and math.isfinite(r[2])), key=lambda r: (r[2], r[0]))
    if iteration == 0:
        return _attraction_order(conn,iteration,'prime_gbsa',docking)
    scores = {r[0]: r[4] for r in _amber_rows(conn, iteration, amber_keep_count)
              if r[4] is not None and math.isfinite(r[4])}
    if not scores:
        return _attraction_order(conn,iteration,'prime_gbsa',docking)
    ranked = sorted((r for r in rows if r[0] in scores), key=lambda r:(scores[r[0]],r[2],r[0]))
    return _attraction_order(conn,iteration,'prime_gbsa',ranked)


def prime_selection_rows(path, iteration, count, amber_keep_count=None):
    with connect(path) as conn:
        ranked = _prime_ranked_rows(conn, iteration, _iteration_rows(conn, iteration), amber_keep_count)
        ranked = _stage_selected_rows(conn, iteration, 'prime_gbsa', ranked, count)
        names = dict(conn.execute('SELECT id,name FROM compound WHERE iteration=?', (iteration,)))
        return [(r[0], names[r[0]], r[2]) for r in ranked]


def claim_amber_candidates(path, iteration, target_count, keep_count=500):
    """Atomically rank the final Glide top-N, then claim its unscored members."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if iteration > 0 and _docking_completion_reason(_iteration_rows(conn, iteration), target_count, conn, iteration):
            return []
        failed_ids = _amber_failure_ids(conn, iteration)
        rows = [r for r in _amber_rows(conn, iteration, keep_count, freeze=True)
                if r[2] in ((State.REFERENCE, State.DOCKED, State.PRIME_GBSA_DONE, State.FEP_DONE) if iteration == 0
                            else (State.DOCKED, State.PRIME_GBSA_DONE, State.FEP_DONE)) and r[4] is None
                and r[0] not in failed_ids]
        for cid, *_ in rows:
            conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         (State.AMBER_RUNNING, cid))
        return [r[0] for r in rows]


def reset_unsubmitted_amber(path, iteration):
    """Only call with the Amber stage lock and no durable local submission."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'UPDATE compound SET state=CASE WHEN fep_score IS NOT NULL THEN ? '
            'WHEN prime_gbsa_score IS NOT NULL THEN ? ELSE ? END,modified_at=CURRENT_TIMESTAMP '
            'WHERE iteration=? AND state=?',
            (State.FEP_DONE, State.PRIME_GBSA_DONE, State.REFERENCE if iteration == 0 else State.DOCKED, iteration, State.AMBER_RUNNING))


def amber_rankings(path, iteration, keep_count=None):
    with connect(path) as conn:
        rows = [(r[0], r[1], r[3], r[4], r[5])
                for r in _amber_rows(conn, iteration, keep_count)
                if r[4] is not None and math.isfinite(r[4])]
        ranked = sorted(rows, key=lambda r: (r[3], r[2] if r[2] is not None else float('-inf'), r[0]))
        return ranked[:keep_count] if keep_count is not None else ranked


def amber_identity_rows(path, iteration, ids):
    wanted = set(ids)
    with connect(path) as conn:
        return [tuple(r) for r in conn.execute(
            'SELECT id,name,smiles FROM compound WHERE iteration=? ORDER BY id', (iteration,)) if r[0] in wanted]


def failed_amber_retry_ids(path, iteration, allowed_ids):
    """Select only unscored, terminal Amber failures from an owned finished run."""
    allowed = set(allowed_ids)
    with connect(path) as conn:
        return [r[0] for r in conn.execute(
            'SELECT id FROM compound WHERE iteration=? AND state=? AND failed_stage=? '
            'AND amber_gbsa_score IS NULL ORDER BY id', (iteration, State.FAILED, 'amber_gbsa'))
                if r[0] in allowed]


def store_amber_results(path, iteration, results, allowed_ids, *, retry_run_id=None):
    """Validate the whole batch before committing; never overwrite Prime/FEP scores."""
    allowed = set(allowed_ids)
    if len({r['id'] for r in results}) != len(results):
        raise ValueError('Duplicate Amber result IDs')
    with connect(path) as conn:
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
                        or not isinstance(score, (float, int)) or not math.isfinite(score)))
                    or (error is not None and (not isinstance(error, str) or not error.strip()))):
                raise ValueError(f'Invalid Amber result: {cid}')
            if row[0] is not None and score is not None and row[0] != score:
                raise ValueError(f'Conflicting Amber score: {cid}')
            if row[0] is not None:
                continue
            if retry_run_id is not None:
                import json
                if row[1:2] != (State.FAILED,) or row[4] != 'amber_gbsa':
                    raise ValueError(f'Amber retry refuses to change a live/unrelated compound: {cid}')
                conn.execute('CREATE TABLE IF NOT EXISTS amber_retry_result ('
                             'run_id TEXT NOT NULL,compound_id INTEGER NOT NULL REFERENCES compound(id),'
                             'previous_failure TEXT,result_json TEXT NOT NULL,'
                             'created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,'
                             'PRIMARY KEY(run_id,compound_id))')
                conn.execute('INSERT INTO amber_retry_result(run_id,compound_id,previous_failure,result_json) '
                             'VALUES (?,?,?,?) ON CONFLICT(run_id,compound_id) DO NOTHING',
                             (retry_run_id, cid, row[5], json.dumps(result, allow_nan=False)))
            state = State.FEP_DONE if row[3] is not None else State.PRIME_GBSA_DONE if row[2] is not None else State.REFERENCE if iteration == 0 else State.DOCKED
            if score is not None:
                updated += conn.execute(
                    'UPDATE compound SET amber_gbsa_score=?,state=CASE WHEN state=? THEN ? ELSE state END,'
                    'modified_at=CURRENT_TIMESTAMP WHERE id=?',
                    (score, State.AMBER_RUNNING, state, cid),
                ).rowcount
                if retry_run_id is not None:
                    conn.execute('UPDATE compound SET state=?,failed_stage=NULL,failure_message=NULL WHERE id=?',
                                 (state, cid))
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='amber_failure'").fetchone():
                        conn.execute('DELETE FROM amber_failure WHERE compound_id=?', (cid,))
            else:
                # Terminal parameterization/calculation failures cannot supply a ranking score.
                _remember_amber_failure(conn, cid, error)
                conn.execute('UPDATE compound SET state=?,failed_stage=?,failure_message=?,'
                             'modified_at=CURRENT_TIMESTAMP WHERE id=? AND state=?',
                             (state if row[2] is not None else State.FAILED, 'amber_gbsa', error,
                              cid, State.AMBER_RUNNING))
        return updated


def _prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count=None, *, freeze=False):
    rows = _iteration_rows(conn, iteration)
    md_done = _completed_md_ids(conn,iteration)
    if md_done:
        return []
    if any(state == State.AMBER_RUNNING for _, state, _, _ in rows):
        return []
    if iteration == 0:
        if amber_keep_count is not None and _amber_completion_reason(conn, iteration, target_count, amber_keep_count):
            return []
        return [cid for cid, state, _, score in _attraction_order(conn,iteration,'prime_gbsa',rows)
                if cid not in md_done and score is None and state in (State.REFERENCE, State.DOCKED)]
    if iteration < 0 or _docking_completion_reason(rows, target_count, conn, iteration) is not None:
        return []
    if amber_keep_count is not None and _amber_completion_reason(conn, iteration, target_count, amber_keep_count):
        return []
    docked = _prime_ranked_rows(conn, iteration, rows, amber_keep_count)
    docked = _stage_selected_rows(conn, iteration, 'prime_gbsa', docked, count, freeze=freeze)
    amber_failed = {row[0] for row in conn.execute(
        "SELECT id FROM compound WHERE iteration=? AND state=? AND failed_stage='amber_gbsa'",
        (iteration, State.FAILED))}
    return [cid for cid, state, _, score in docked
            if cid not in md_done and score is None and (state == State.DOCKED or cid in amber_failed)]


def prime_gbsa_candidates(path: str | Path, iteration: int, count: int,
                      target_count: int = 1, amber_keep_count=None) -> list[int]:
    """Select unscored final top-N only after all upstream work has finished."""
    with connect(path) as conn:
        return _prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count)


def claim_prime_gbsa_candidates(path, iteration, count, target_count, amber_keep_count=None):
    """Check completion, rank and claim in one SQLite write transaction."""
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = _prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count, freeze=True)
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for cid, message in conn.execute(
                    f"SELECT id,failure_message FROM compound WHERE id IN ({marks}) AND failed_stage='amber_gbsa'", batch):
                _remember_amber_failure(conn, cid, message)
            conn.execute(
                f"UPDATE compound SET state=?, failed_stage=NULL, failure_message=NULL, "
                f"modified_at=CURRENT_TIMESTAMP WHERE id IN ({marks})",
                [State.PRIME_GBSA_RUNNING, *batch],
            )
        return ids


def iteration_completion_reason(path, iteration, target_count, input_count, elite_count, amber_keep_count=None,
                                *, prime_enabled=True):
    """Return a blocking reason until docking and all selected GBSA work finish.

    Terminal failures count as processed, but cannot supply an elite. Docked
    compounds outside the final top-N need no GBSA result. A single SQLite read
    keeps the readiness decision consistent with the persisted workflow state.
    """
    with connect(path) as conn:
        rows = _iteration_rows(conn, iteration)
        running_amber = sum(state == State.AMBER_RUNNING for _, state, _, _ in rows)
        if running_amber:
            return f'{running_amber} compounds still running Amber GBSA screening'
        if amber_keep_count is not None:
            reason = _amber_completion_reason(conn, iteration, target_count, amber_keep_count)
            if reason:
                return reason
        reason = _docking_completion_reason(rows, target_count, conn, iteration)
        docked = _prime_ranked_rows(conn, iteration, rows, amber_keep_count)
        docked = _stage_selected_rows(conn, iteration, 'prime_gbsa', docked, input_count)
        md_done = _completed_md_ids(conn,iteration)
        amber_failed = {row[0] for row in conn.execute(
            "SELECT id FROM compound WHERE iteration=? AND state=? AND failed_stage='amber_gbsa'",
            (iteration, State.FAILED))}
    if reason is not None:
        return reason
    running = sum(state == State.PRIME_GBSA_RUNNING for _, state, _, _ in rows)
    if running:
        return f"prime_gbsa still running for {running} compounds"
    if not prime_enabled:
        if any(state == State.MD_GBSA_RUNNING for _, state, _, _ in rows):
            return 'Existing MD-GBSA claims still running'
        valid = sum(score is not None and math.isfinite(score) for _, _, score, _ in rows)
        return f'only {valid}/{elite_count} finite Glide scores for elite selection' if valid < elite_count else None
    pending = sum(
        not md_done and (state != State.FAILED or cid in amber_failed) and (score is None or not math.isfinite(score))
        for cid, state, _, score in docked
    )
    if pending:
        ranking = 'Amber' if amber_keep_count is not None else 'docking'
        return f"final {ranking} top-{input_count} has {pending} unfinished prime_gbsa results"
    valid = sum(score is not None and math.isfinite(score) for _, _, _, score in rows)
    if valid < elite_count:
        return f"only {valid}/{elite_count} valid prime_gbsa results for elite selection"
    return None


def iteration_prime_gbsa_elites(path, iteration, count):
    """Select lowest finite GBSA scores from exactly the completed iteration."""
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT id,name,smiles,iteration,docking_score,prime_gbsa_score FROM compound "
            "WHERE iteration=? AND prime_gbsa_score IS NOT NULL "
            "ORDER BY prime_gbsa_score ASC, docking_score ASC, id ASC",
            (iteration,),
        ).fetchall()
    return [row for row in rows if math.isfinite(row[5])][:count]


def iteration_docking_elites(path, iteration, count):
    """Final finite Glide scores only; preserve the six-field elite interface."""
    with connect(path) as conn:
        rows = conn.execute(
            'SELECT id,name,smiles,iteration,docking_score,docking_score FROM compound '
            'WHERE iteration=? AND docking_score IS NOT NULL ORDER BY docking_score,id',
            (iteration,)).fetchall()
    return [row for row in rows if math.isfinite(row[4])][:count]


def iteration_scaffold(path, iteration, snapshot=None):
    """Load or atomically initialize an immutable automatic iteration core."""
    import json

    with connect(path) as conn:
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


def iteration_has_compounds(path, iteration):
    with connect(path) as conn:
        return conn.execute(
            'SELECT 1 FROM compound WHERE iteration=? LIMIT 1', (iteration,),
        ).fetchone() is not None


def iteration_has_saved_work(path, iteration):
    """Durable work/preparation pins iteration files; timing alone does not."""
    with connect(path) as conn:
        for table in ('compound', 'iteration_scaffold', 'iteration_combichem',
                      'iteration_combichem_history', 'iteration_sa_selection', 'combichem_batch',
                      'iteration_crem', 'iteration_workspace', 'iteration_druglike_selection', 'iteration_druglike_priority', 'glide_timeout_collection', 'iteration_fep_selection', 'iteration_md_gbsa_selection', 'iteration_attraction_point', 'iteration_score_selection'):
            if (conn.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                             ('table', table)).fetchone()
                    and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=? LIMIT 1',
                                     (iteration,)).fetchone()):
                return True
    return False


def _deleted_iteration(conn, iteration):
    crem = _crem_record(conn, iteration)
    if crem is not None:
        return (crem['state'] == Growth.DONE and bool(crem['population_count'])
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


def iteration_was_deleted(path, iteration):
    """Zero rows plus evidence of prior compounds; a new zero-row plan is a resume."""
    with connect(path) as conn:
        return _deleted_iteration(conn, iteration)


def deleted_crem_recovery_context(path, iteration):
    """Read surviving ownership and timers after manual population deletion."""
    with connect(path) as conn:
        crem = _crem_record(conn, iteration)
        if crem is None or not _deleted_iteration(conn, iteration):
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
                            delete_existing_crem=False, reconciled_md=None):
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
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        crem = _crem_record(conn, iteration)
        crem_ids = set()
        if crem is not None and not allow_deleted_crem:
            raise RuntimeError('CReM reset requires verified workspace reconciliation')
        existing_ids = {row[0] for row in conn.execute('SELECT id FROM compound WHERE iteration=?', (iteration,))}
        if delete_existing_crem and (crem is None or not existing_ids):
            raise RuntimeError('Explicit existing reset requires a nonempty frozen CReM iteration')
        if allow_deleted_crem and crem is not None:
            if (crem['state'] != Growth.DONE or not crem['population_count']
                    or (existing_ids and not delete_existing_crem)):
                raise RuntimeError('Only a fully deleted, completed CReM population can be explicitly reset')
            crem_ids = {row[0] for row in conn.execute(
                'SELECT compound_id FROM crem_compound_pose WHERE iteration=?', (iteration,))}
            if len(crem_ids) != crem['population_count']:
                raise RuntimeError('Deleted CReM provenance does not match its frozen population; reset blocked')
            if delete_existing_crem and existing_ids != crem_ids:
                raise RuntimeError('Existing CReM population differs from its provenance; reset blocked')
        elif not _deleted_iteration(conn, iteration):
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
        backup = Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite iteration backup: {backup}')
        # Use a separate reader: backing up the connection holding a write
        # transaction would wait on itself. SQLite backup includes committed WAL.
        with sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True) as source:
            with sqlite3.connect(backup) as target:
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
        now = time.time()
        if 'iteration_timing' in tables:
            conn.execute("UPDATE iteration_timing SET started_at=?,finished_at=NULL,start_source='driver' "
                         'WHERE iteration=?', (now, iteration))
        if 'stage_timing' in tables:
            conn.execute('DELETE FROM stage_timing WHERE iteration=? AND stage!=?', (iteration, 'generate'))
            conn.execute('UPDATE stage_timing SET started_at=?,finished_at=NULL WHERE iteration=?',
                         (now, iteration))
        _mark_iteration_workspace_prepared(conn, iteration)


def reset_deleted_crem_iterations(path, iterations, backup):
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
    with connect(path) as conn:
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
            saved = _crem_record(conn, iteration)
            owned = {r[0] for r in conn.execute(
                'SELECT compound_id FROM crem_compound_pose WHERE iteration=?', (iteration,))}
            if saved['state'] != Growth.DONE or not saved['population_count'] or len(owned) != saved['population_count']:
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
                        or not isinstance(mean, (int, float)) or not math.isfinite(mean)):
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
        backup = Path(backup)
        if backup.exists():
            raise FileExistsError(f'Refusing to overwrite recovery backup: {backup}')
        with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True) as source:
            with sqlite3.connect(backup) as target:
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


def mark_iteration_workspace_prepared(path, iteration):
    """Checkpoint cleanup before generation so zero-row retries keep their files."""
    with connect(path) as conn:
        _mark_iteration_workspace_prepared(conn, iteration)


def _mark_iteration_workspace_prepared(conn, iteration):
    conn.execute('CREATE TABLE IF NOT EXISTS iteration_workspace ('
                 'iteration INTEGER PRIMARY KEY, prepared_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)')
    columns = {row[1] for row in conn.execute('PRAGMA table_info(iteration_workspace)')}
    if 'generation_policy' not in columns:
        conn.execute("ALTER TABLE iteration_workspace ADD COLUMN generation_policy TEXT NOT NULL DEFAULT 'legacy'")
    conn.execute("INSERT INTO iteration_workspace(iteration,generation_policy) VALUES (?,'raw_v1') ON CONFLICT(iteration) DO NOTHING",
                 (iteration,))

def _uses_raw_generation(conn, iteration):
    columns = {row[1] for row in conn.execute('PRAGMA table_info(iteration_workspace)')}
    if 'generation_policy' not in columns:
        return False
    row = conn.execute('SELECT generation_policy FROM iteration_workspace WHERE iteration=?', (iteration,)).fetchone()
    return row is not None and row[0] == 'raw_v1'


def uses_raw_generation(path, iteration):
    with connect(path) as conn:
        return _uses_raw_generation(conn, iteration)


def _validate_druglike_population(conn, iteration):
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


def validate_generation_population(path, iteration, target_count=None):
    """Fail before expensive sampling when a frozen population cannot be resumed."""
    with connect(path) as conn:
        count = _validate_druglike_population(conn, iteration)
        crem = _crem_record(conn, iteration)
        if crem is not None and crem['state'] == Growth.DONE:
            if target_count is not None and target_count != crem['plan']['target_count']:
                raise RuntimeError('Cannot change target-count of a frozen CReM population')
            reason = _generation_readiness_reason(conn, iteration, target_count)
            if reason:
                raise RuntimeError(reason)
            count = None  # Explicitly exhausted CReM populations may be below target.
    if count is not None and target_count is not None and target_count > count:
        raise RuntimeError(f'Iteration {iteration}: cannot increase target-count to {target_count} '
                           f'after drug likeness froze {count} compounds; restore the original '
                           'target-count or start a new iteration.')


def druglike_completion_reason(path, iteration):
    with connect(path) as conn:
        _validate_druglike_population(conn, iteration)
        if not _uses_raw_generation(conn, iteration):
            return None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone():
            if conn.execute('SELECT 1 FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone():
                return None
        return 'iteration-wide drug likeness selection incomplete'


def _uses_druglike_priority(conn, iteration):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_priority'").fetchone()
                and conn.execute('SELECT 1 FROM iteration_druglike_priority WHERE iteration=?',
                                 (iteration,)).fetchone())


def uses_druglike_priority(path, iteration):
    with connect(path) as conn:
        return _uses_druglike_priority(conn, iteration)


def _druglike_order(conn, iteration):
    if not _uses_druglike_priority(conn, iteration):
        return 'id'
    return 'rdk_ro5_violations, rdk_qed DESC, rdk_sa_score, id'


def _validate_unstarted_druglike_conversion(conn, iteration):
    rows = conn.execute('SELECT state,failed_stage,failure_message,docking_score,amber_gbsa_score,'
                        'prime_gbsa_score,md_gbsa_score,fep_score,synthetic_feasibility '
                        'FROM compound WHERE iteration=?', (iteration,)).fetchall()
    if not rows or any(row[0] not in {State.GENERATED, State.DRUGLIKE_REJECTED}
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


def druglike_population(path, iteration):
    with connect(path) as conn:
        return [dict(id=cid, smiles=smiles, qed=qed, sa_score=sa, ro5_violations=ro5)
                for cid, smiles, qed, sa, ro5 in conn.execute(
                    'SELECT id,smiles,rdk_qed,rdk_sa_score,rdk_ro5_violations '
                    'FROM compound WHERE iteration=? ORDER BY id', (iteration,))]


def druglike_report(path, iteration):
    with connect(path) as conn:
        return conn.execute('SELECT c.id,c.smiles,c.rdk_qed,c.rdk_sa_score,c.rdk_ro5_violations,s.passed,s.reason '
                            'FROM compound c JOIN compound_druglike_selection s ON s.compound_id=c.id '
                            'WHERE c.iteration=? ORDER BY c.id', (iteration,)).fetchall()


def apply_druglike_selection(path, iteration, target_count, selections, sa_ratio=1.0,
                             *, priority_only=False, replace_unstarted=False):
    """Freeze assessment atomically; priority mode admits the complete population.

    Saved decisions remain unchanged unless explicitly replacing an entirely
    unstarted latest iteration. Caller must hold driver/all-stage locks and back
    up SQLite before that explicit conversion; saved jobs must be absent.
    """
    from graft.config import sa_accepted_ratio
    sa_ratio = sa_accepted_ratio({'sa-accepted-ratio': sa_ratio})
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_druglike_selection ('
                     'iteration INTEGER PRIMARY KEY,population_count INTEGER NOT NULL,'
                     'accepted_count INTEGER NOT NULL,sa_ratio REAL NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS compound_druglike_selection ('
                     'compound_id INTEGER PRIMARY KEY REFERENCES compound(id),'
                     'passed INTEGER NOT NULL CHECK(passed IN (0,1)),reason TEXT,iteration INTEGER)')
        ensure_druglike_selection_ownership(conn)
        saved = conn.execute('SELECT population_count,accepted_count,sa_ratio '
                             'FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone()
        if saved:
            _validate_druglike_population(conn, iteration)
            if not (priority_only and replace_unstarted) or _uses_druglike_priority(conn, iteration):
                return saved
            _validate_unstarted_druglike_conversion(conn, iteration)
        if not _uses_raw_generation(conn, iteration):
            return None
        rows = conn.execute('SELECT id,state FROM compound WHERE iteration=? ORDER BY id', (iteration,)).fetchall()
        if _generation_readiness_reason(conn, iteration, target_count):
            raise RuntimeError('Drug likeness waits for the complete generated population')
        allowed = {State.GENERATED, State.DRUGLIKE_REJECTED} if saved else {State.GENERATED}
        if any(state not in allowed for _, state in rows):
            raise RuntimeError('Drug likeness cannot change an iteration with downstream work')
        if [cid for cid, _ in rows] != [row['id'] for row in selections]:
            raise RuntimeError('Drug likeness population changed before commit')
        if priority_only:
            if any(not row['druglike_selected'] for row in selections):
                raise ValueError('Priority assessment must include every molecule')
            values = conn.execute('SELECT rdk_ro5_violations,rdk_qed,rdk_sa_score '
                                  'FROM compound WHERE iteration=?', (iteration,)).fetchall()
            if any(value is None or not math.isfinite(value) for row in values for value in row):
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
                             (State.GENERATED, iteration, State.DRUGLIKE_REJECTED))
            conn.execute('INSERT INTO iteration_druglike_priority VALUES (?,?)', (iteration, previous))
            sa_ratio = 1.0  # SA contributes to ordering, never a population cutoff.
        chosen = [row for row in selections if row['druglike_selected']]
        chosen.sort(key=lambda row: (row['sa_score'], row['id']))
        sa_ids = {row['id'] for row in chosen[:math.ceil(len(chosen) * sa_ratio)]}
        for row in selections:
            passed = row['druglike_selected'] and row['id'] in sa_ids
            reason = row['druglike_reject_reason'] if not row['druglike_selected'] else (None if passed else 'sa_rank')
            conn.execute('INSERT INTO compound_druglike_selection '
                         '(compound_id,passed,reason,iteration) VALUES (?,?,?,?)',
                         (row['id'], int(passed), reason, iteration))
            if not passed:
                conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=?',
                             (State.DRUGLIKE_REJECTED, row['id']))
        conn.execute('INSERT INTO iteration_druglike_selection VALUES (?,?,?,?)',
                     (iteration, len(rows), len(sa_ids), sa_ratio))
        return len(rows), len(sa_ids), sa_ratio


def combichem_plan(path, iteration, plan=None):
    """Persist immutable pools/parameters separately from the atomic cursor."""
    import json
    with connect(path) as conn:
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


def _combichem_empty_batches(conn, iteration, revision):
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


def combichem_empty_batches(path, iteration, revision=0):
    with connect(path) as conn:
        return _combichem_empty_batches(conn, iteration, revision)


def combichem_plans(path, iteration):
    """Read all tried round plans without changing their scientific provenance."""
    import json
    with connect(path) as conn:
        plans = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_combichem_history'").fetchone():
            plans.extend(json.loads(row[0]) for row in conn.execute(
                'SELECT plan FROM iteration_combichem_history WHERE iteration=? ORDER BY round', (iteration,)))
        plans.extend(json.loads(row[0]) for row in conn.execute(
            'SELECT plan FROM iteration_combichem WHERE iteration=?', (iteration,)))
    return plans


def combichem_compound_scaffold(path, compound_id):
    """Recover an elite's actual generation scaffold, including changed attachments."""
    import json
    with connect(path) as conn:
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


def advance_combichem_plan(path, iteration, previous, plan, target_count, *, change_attachments=False):
    """Archive a completed/stalled round and atomically install the next plan."""
    import json
    with connect(path) as conn:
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
            if _combichem_empty_batches(conn, iteration, revision) < 10:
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


def iteration_compound_count(path, iteration):
    with connect(path) as conn:
        return conn.execute('SELECT COUNT(*) FROM compound WHERE iteration=?', (iteration,)).fetchone()[0]


def elite_mcs_was_used(path, supplied):
    """Check durable generation snapshots, excluding the fixed docking row."""
    import json
    # Ensure the non-destructive scaffold migration exists for older projects.
    iteration_scaffold(path, 0)
    with connect(path) as conn:
        return any(json.loads(snapshot).get('supplied_elite_mcs') == supplied
                   for (snapshot,) in conn.execute(
                       'SELECT snapshot FROM iteration_scaffold WHERE iteration>0'))


def prior_generation_exists(path, iteration):
    """Recognize pre-marker generation history as well as current snapshots."""
    iteration_scaffold(path, 0)
    with connect(path) as conn:
        return conn.execute(
            'SELECT 1 FROM compound WHERE iteration>0 AND iteration<? '
            'UNION ALL SELECT 1 FROM iteration_scaffold WHERE iteration>0 AND iteration<? LIMIT 1',
            (iteration, iteration),
        ).fetchone() is not None


def fixed_generation_scaffold(path, iteration, supplied):
    """Reuse the first pinned scaffold, or the original supplied scaffold."""
    import json
    iteration_scaffold(path, 0)
    with connect(path) as conn:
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


def missing_sa_scores(path: str | Path, iteration: int) -> list[tuple[int, str]]:
    with connect(path) as conn:
        return conn.execute(
            "SELECT id, smiles FROM compound "
            "WHERE iteration=? AND iteration>0 AND COALESCE(rdk_sa_score,sa_score) IS NULL ORDER BY id",
            (iteration,),
        ).fetchall()


def missing_rdkit_descriptors(path, iteration):
    missing = ' OR '.join(f'{name} IS NULL' for name in (*RDK_DESCRIPTOR_TYPES, 'sa_score'))
    with connect(path) as conn:
        return conn.execute(
            'SELECT id,smiles,COALESCE(rdk_sa_score,sa_score) FROM compound '
            f'WHERE iteration=? AND ({missing}) ORDER BY id', (iteration,),
        ).fetchall()


def novel_generated_smiles(path, smiles):
    with connect(path) as conn:
        existing = {_core.canonicalize_smiles(row[0]) for row in conn.execute('SELECT smiles FROM compound')}
    return [value for value in smiles if value not in existing]


def insert_generated_candidates(path, iteration, target_count, candidates, *, combichem_progress=None, raw=False):
    """Recheck duplicates and atomically cap the iteration at its total target."""
    if iteration <= 0:
        raise ValueError('Generated candidates require a positive iteration')
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if raw and conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone():
            if conn.execute('SELECT 1 FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone():
                _validate_druglike_population(conn, iteration)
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
        existing = {_core.canonicalize_smiles(row[0]) for row in conn.execute('SELECT smiles FROM compound')}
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
        columns = tuple(RDK_DESCRIPTOR_TYPES)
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
            if not raw and not all(math.isfinite(value) for value in values):
                raise ValueError('Nonfinite RDKit property in generated candidate')
            marks = ','.join('?' for _ in range(len(columns) + 5))
            cursor = conn.execute(
                f'INSERT INTO compound(name,smiles,iteration,state,sa_score,{",".join(columns)}) '
                f'VALUES ({marks})',
                [name, smiles, iteration, State.GENERATED, None if raw else row['rdk_sa_score'], *values],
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


def store_rdkit_descriptors(path, results):
    """Commit a complete property batch, filling only missing values."""
    columns = tuple(RDK_DESCRIPTOR_TYPES)
    assignments = ','.join(
        'rdk_sa_score=COALESCE(rdk_sa_score,sa_score,?)' if name == 'rdk_sa_score'
        else f'{name}=COALESCE({name},?)' for name in columns)
    missing = ' OR '.join(f'{name} IS NULL' for name in (*columns, 'sa_score'))
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        updated = 0
        for cid, values in results:
            if set(values) != set(columns) or not all(math.isfinite(value) for value in values.values()):
                raise ValueError(f'Incomplete or nonfinite RDKit properties for compound {cid}')
            updated += conn.execute(
                f'UPDATE compound SET {assignments},sa_score=COALESCE(sa_score,rdk_sa_score,?),'
                f'modified_at=CURRENT_TIMESTAMP WHERE id=? AND ({missing})',
                [*(values[name] for name in columns), values['rdk_sa_score'], cid],
            ).rowcount
        return updated


def apply_sa_filter(path, iteration, target_count, ratio):
    """Freeze final SA selection atomically, before any downstream work starts.

    Return a saved selection, or None for underfilled/legacy started iterations.
    Never modify running work, existing scientific results or failure records.
    """
    from graft.config import sa_accepted_ratio
    ratio = sa_accepted_ratio({'sa-accepted-ratio': ratio})
    if iteration <= 0:
        return None
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if _uses_raw_generation(conn, iteration):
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
        if _generation_readiness_reason(conn, iteration, target_count):
            return None
        if any(state != State.GENERATED or any(score is not None for score in results)
               for _, _, state, *results in rows):
            return None
        if any(score is None or not math.isfinite(score) or not 1 <= score <= 10
               for _, score, *_ in rows):
            raise RuntimeError(f'Iteration {iteration}: SA selection requires all valid SA scores')
        accepted = math.ceil(len(rows) * ratio)
        conn.executemany(
            'UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP WHERE id=? AND state=?',
            [(State.SA_REJECTED, cid, State.GENERATED) for cid, *_ in rows[accepted:]],
        )
        conn.execute(
            'INSERT INTO iteration_sa_selection VALUES (?,?,?,?)',
            (iteration, ratio, len(rows), accepted),
        )
        return ratio, len(rows), accepted


def ligprep_pending_rows(path, iteration, synthetic_enabled):
    """Include only the known missing-input Glide failure for preparation retry."""
    with connect(path) as conn:
        return conn.execute(
            "SELECT id,name,smiles FROM compound WHERE iteration=? "
            "AND (state IN (?,?) OR (state=? AND failed_stage='glide' "
            "AND failure_message='No LigPrep structures for reference group' "
            "AND docking_score IS NULL AND prime_gbsa_score IS NULL AND fep_score IS NULL)) "
            f"AND (?=0 OR synthetic_feasibility IS NOT NULL) ORDER BY {_druglike_order(conn, iteration)}",
            (iteration, State.GENERATED, State.LIGPREP_RUNNING, State.FAILED, int(synthetic_enabled)),
        ).fetchall()


def glide_input_rotatable_bonds(path, iteration):
    """Original Glide population, including completed/failed docking on restart.

    Exclude upstream rejects/failures. Each original ID contributes once, regardless
    of its prepared state count or whether its reference group is already complete.
    """
    states = (State.LIGPREPPED, State.GLIDE_RUNNING, State.DOCKED,
              State.AMBER_RUNNING, State.PRIME_GBSA_RUNNING, State.PRIME_GBSA_DONE,
              State.MD_GBSA_RUNNING, State.MD_GBSA_DONE, State.FEP_RUNNING, State.FEP_DONE)
    with connect(path) as conn:
        return conn.execute(
            'SELECT id,smiles,rdk_rotatable_bonds FROM compound WHERE iteration=? '
            f"AND (state IN ({','.join('?' for _ in states)}) OR docking_score IS NOT NULL "
            "OR (state=? AND failed_stage IN ('glide','amber_gbsa','prime_gbsa','md_gbsa','fep'))) "
            'ORDER BY id', (iteration, *states, State.FAILED)).fetchall()


def glide_pending_rows(path, iteration):
    """Priority order also orders reference groups by their best pending molecule."""
    with connect(path) as conn:
        order = _druglike_order(conn, iteration)
        if order == 'id':
            order = 'similar_to,id'
        return conn.execute(
            'SELECT id,name,smiles,similar_to,similarity FROM compound '
            'WHERE iteration=? AND state IN (?,?) AND docking_score IS NULL '
            f'AND similar_to IS NOT NULL ORDER BY {order}',
            (iteration, State.LIGPREPPED, State.GLIDE_RUNNING)).fetchall()


def _ensure_glide_license_retry(conn):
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


def _glide_license_inspection_pending(conn, iteration):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_audit'").fetchone()
                and conn.execute('SELECT 1 FROM glide_license_audit WHERE iteration=? AND completed=0 LIMIT 1',
                                 (iteration,)).fetchone())


def glide_license_inspection_pending(path, iteration):
    with connect(path) as conn:
        return _glide_license_inspection_pending(conn, iteration)


def begin_glide_license_inspection(path, iteration, reference_id, source_job_id):
    """Fence downstream atomic claims before slow native failure/input inspection."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_glide_license_retry(conn)
        row = conn.execute('SELECT completed FROM glide_license_audit WHERE iteration=? AND reference_id=? AND source_job_id=?',
                           (iteration, reference_id, source_job_id)).fetchone()
        if row and row[0]:
            return
        _check_glide_license_admission(conn, iteration)
        conn.execute('INSERT OR IGNORE INTO glide_license_audit(iteration,reference_id,source_job_id) VALUES (?,?,?)',
                     (iteration, reference_id, source_job_id))


def _check_glide_license_admission(conn, iteration):
    _check_glide_timeout_admission(conn, iteration)
    for table in ('iteration_score_selection', 'iteration_md_gbsa_selection'):
        if (conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone()
                and conn.execute(f'SELECT 1 FROM {table} WHERE iteration=? LIMIT 1', (iteration,)).fetchone()):
            raise RuntimeError('Cannot retry Glide licenses after downstream selection was frozen')
    if conn.execute('SELECT 1 FROM compound WHERE iteration>? LIMIT 1', (iteration,)).fetchone():
        raise RuntimeError('Cannot retry Glide licenses after a later iteration started')


def enqueue_glide_license_retries(path, iteration, reference_id, source_job_id, tasks):
    """Freeze proven failed prepared-state ranges without resetting compounds."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_glide_license_retry(conn)
        for name, payload in tasks.items():
            old = conn.execute('SELECT payload FROM glide_license_retry WHERE iteration=? AND reference_id=? '
                               'AND source_job_id=? AND source_job_name=?',
                               (iteration, reference_id, source_job_id, name)).fetchone()
            encoded = json.dumps(payload, sort_keys=True)
            if old:
                if old[0] != encoded:
                    raise RuntimeError('Frozen Glide license retry inputs changed')
                continue
            _check_glide_license_admission(conn, iteration)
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


def glide_license_retries(path, iteration, *, pending_only=True, state=None, task_id=None):
    import json
    with connect(path) as conn:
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


def glide_queue_counts(path, iteration, now):
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_license_retry'").fetchone():
            return dict(pending=0,running=0,done=0,ready=0)
        counts = dict(conn.execute('SELECT state,count(*) FROM glide_license_retry WHERE iteration=? GROUP BY state', (iteration,)))
        counts['ready'] = conn.execute("SELECT count(*) FROM glide_license_retry WHERE iteration=? AND state='pending' AND not_before<=?", (iteration,now)).fetchone()[0]
        return dict(pending=counts.get('pending',0),running=counts.get('running',0),done=counts.get('done',0),ready=counts['ready'])


def glide_shared_references(path, iteration):
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_shared_plan'").fetchone():
            return set()
        return {r[0] for r in conn.execute('SELECT reference_id FROM glide_shared_plan WHERE iteration=?', (iteration,))}


def freeze_glide_shared_plan(path, iteration, reference_id, source, tasks, missing):
    """Enroll new groups only; never convert a saved native parent."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_glide_license_retry(conn)
        old = conn.execute('SELECT source FROM glide_shared_plan WHERE iteration=? AND reference_id=?',
                           (iteration, reference_id)).fetchone()
        if old:
            if old[0] != source:
                raise RuntimeError('Frozen shared Glide plan changed')
            return
        _check_glide_license_admission(conn, iteration)
        allowed = {r[0] for r in conn.execute('SELECT id FROM compound WHERE iteration=? AND similar_to=? '
                    'AND docking_score IS NULL AND state IN (?,?)',
                    (iteration, reference_id, State.LIGPREPPED, State.GLIDE_RUNNING))}
        task_ids = [cid for payload in tasks.values() for cid in payload['ids']]
        if len(task_ids) != len(set(task_ids)) or set(task_ids) & set(missing) or set(task_ids)|set(missing) != allowed:
            raise RuntimeError('Shared Glide plan must partition every original compound and all its states')
        conn.execute('INSERT INTO glide_shared_plan VALUES (?,?,?)', (iteration, reference_id, source))
        for name, payload in tasks.items():
            conn.execute('INSERT INTO glide_license_retry(iteration,reference_id,source_job_id,source_job_name,payload,kind) '
                         "VALUES (?,?,?,?,?,'ordinary')", (iteration, reference_id, source, name, json.dumps(payload, sort_keys=True)))
        conn.executemany('UPDATE compound SET state=?,failed_stage=?,failure_message=? WHERE id=?',
                         [(State.FAILED, 'glide', 'No Glide pose', cid) for cid in missing])


def _glide_shared_publication_pending(conn, iteration):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_shared_publication'").fetchone()
                and conn.execute('SELECT 1 FROM glide_shared_publication WHERE iteration=? AND pending=1', (iteration,)).fetchone())


def glide_shared_publication(path, iteration, pending=None):
    with connect(path) as conn:
        if pending is None:
            return _glide_shared_publication_pending(conn, iteration)
        conn.execute('BEGIN IMMEDIATE')
        _ensure_glide_license_retry(conn)
        conn.execute('INSERT INTO glide_shared_publication VALUES (?,?) ON CONFLICT(iteration) '
                     'DO UPDATE SET pending=excluded.pending', (iteration, int(pending)))


def record_glide_batch_runtime(path, task, iteration, seconds):
    if not math.isfinite(seconds) or seconds <= 0:
        return
    with connect(path) as conn:
        _ensure_glide_license_retry(conn)
        conn.execute('INSERT OR IGNORE INTO glide_batch_runtime VALUES (?,?,?,?,?)',
                     (task['id'], task['attempts'], iteration, seconds, len(task['payload']['indices'])))


def glide_observed_batch_size(path, iteration, default, target_seconds):
    import statistics
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='glide_batch_runtime'").fetchone():
            return default
        rates = [s/n for s,n in conn.execute('SELECT seconds,structures FROM glide_batch_runtime '
                    'WHERE iteration=? AND structures>0 AND seconds>0', (iteration-1,))]
    return min(default, max(1, int(target_seconds/statistics.median(rates)))) if rates else default


def glide_terminal_reservations(path, iteration):
    """Positive native termination evidence, separate from score publication."""
    with connect(path) as conn:
        _ensure_glide_license_retry(conn)
        return dict(conn.execute('SELECT q.id,t.job_id FROM glide_license_retry q '
                    'JOIN glide_native_terminal t ON t.task_id=q.id AND t.attempt=q.attempts '
                    "WHERE q.iteration=? AND q.state='running'", (iteration,)))


def record_glide_native_terminal(path, task, job_id, jobs):
    import json
    import time
    terminal = {'DONE', 'FAILED', 'STOPPED', 'CANCELED'}
    if (not job_id or not jobs or not any(r.get('jobId') == job_id for r in jobs)
            or any(not r.get('jobId') or r.get('status') not in terminal for r in jobs)):
        raise ValueError('A complete terminal native tree is required to release Glide capacity')
    proof = json.dumps([dict(jobId=r['jobId'], status=r['status']) for r in jobs], sort_keys=True)
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_glide_license_retry(conn)
        row = conn.execute('SELECT attempts,state,iteration FROM glide_license_retry WHERE id=?', (task['id'],)).fetchone()
        if row is None or row[:2] != (task['attempts'], 'running'):
            raise RuntimeError('Glide attempt changed while verifying native termination')
        old = conn.execute('SELECT job_id FROM glide_native_terminal WHERE task_id=? AND attempt=?',
                           (task['id'], task['attempts'])).fetchone()
        if old and old[0] != job_id:
            raise RuntimeError('Glide terminal evidence belongs to a different native JobId')
        conn.execute('INSERT OR IGNORE INTO glide_native_terminal VALUES (?,?,?,?,?,?)',
                     (task['id'], task['attempts'], row[2], job_id, time.time(), proof))


def claim_glide_license_retry(path, iteration, now, max_running=1, *, computing_only=False):
    """Atomically claim within the caller's verified shared capacity."""
    if isinstance(max_running, bool) or not isinstance(max_running, int) or max_running < 1:
        raise ValueError('Glide capacity must be a positive integer')
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _ensure_glide_license_retry(conn)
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
        _check_glide_license_admission(conn, iteration)
        conn.execute("UPDATE glide_license_retry SET state='running',attempts=attempts+1 WHERE id=?", row)
        return row[0]


def finish_glide_license_retry(path, task_id, *, license_error=False, now=0):
    """A license error remains queued; scientific failure finishes the attempt."""
    from graft.config import GLIDE_LICENSE_RETRY_DELAY_SECONDS
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT iteration,state FROM glide_license_retry WHERE id=?', (task_id,)).fetchone()
        if row is None or row[1] == 'done':
            return
        if row[1] != 'running':
            raise RuntimeError('Glide license retry is not claimed')
        _check_glide_license_admission(conn, row[0])
        conn.execute('UPDATE glide_license_retry SET state=?,not_before=?,last_error=? WHERE id=?',
                     (GlideRetry.PENDING if license_error else GlideRetry.DONE,
                      now+GLIDE_LICENSE_RETRY_DELAY_SECONDS if license_error else 0,
                      'Native Glide license checkout exhausted' if license_error else None, task_id))
        if license_error:
            conn.execute("UPDATE glide_license_retry SET kind='license' WHERE id=?", (task_id,))
        else:
            _finish_glide_unscored_inputs(conn, task_id)


def regroup_unsubmitted_glide_tasks(path, iteration, root, minimum):
    """Explicit maintenance under driver/stage locks; coalesce untried work only.

    Caller backs up SQLite and checks frozen input files first. Preserve all
    compound rows, existing native attempts and reference source fingerprints.
    """
    import hashlib
    import json
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        raise ValueError('Glide minimum compound count must be a positive integer')
    root = Path(root)
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if iteration < 1 or latest_compound_iteration(conn) != iteration:
            raise RuntimeError('Only the latest Glide iteration can be regrouped')
        _check_glide_license_admission(conn, iteration)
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
                        or (row[1] not in (State.LIGPREPPED,State.GLIDE_RUNNING)
                            and (row[1],row[3]) != (State.FAILED,'glide'))):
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


def requeue_stopped_glide_tasks(path, iteration, evidence):
    """Explicit maintenance only; caller holds driver/stage locks and native evidence.

    Retain old attempts, JobIds and all scientific rows. Never call this as an
    automatic retry policy for arbitrary STOPPED or uncertain native jobs.
    """
    import json
    from graft.glide_recovery import load_record, has_timeouts
    from graft.schrodinger_guard import TERMINAL
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _check_glide_license_admission(conn, iteration)
        seen = set()
        for item in evidence:
            task_id = item['task_id']
            if task_id in seen:
                raise RuntimeError('Duplicate stopped Glide task')
            seen.add(task_id)
            record = load_record(Path(item['directory']))
            jobs = item['native']
            if (not record or not record.get('job_id') or record['job_id'] != item['job_id']
                    or has_timeouts(record) or not jobs
                    or not any(j.get('jobId') == item['job_id'] and j.get('status') == 'STOPPED' for j in jobs)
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
                    or any(r[1] not in (State.LIGPREPPED, State.GLIDE_RUNNING)
                           and (r[1], r[3]) != (State.FAILED, 'glide') for r in members)):
                raise RuntimeError('Stopped Glide task contains scored or incompatible compounds')
            conn.execute("UPDATE glide_license_retry SET state='pending',not_before=0,last_error=? WHERE id=?",
                         ('Explicit restart after verified native STOPPED; previous JobId='+item['job_id'], task_id))
    return len(seen)


def _finish_glide_unscored_inputs(conn, task_id):
    import json
    payload = json.loads(conn.execute('SELECT payload FROM glide_license_retry WHERE id=?', (task_id,)).fetchone()[0])
    conn.executemany('UPDATE compound SET state=?,failed_stage=?,failure_message=?,modified_at=CURRENT_TIMESTAMP '
                     'WHERE id=? AND docking_score IS NULL AND state IN (?,?)',
                     [(State.FAILED, 'glide', 'No Glide pose', cid, State.LIGPREPPED, State.GLIDE_RUNNING)
                      for cid in payload['ids']])


def _validate_glide_license_retry_scores(conn, task_id, scores):
    row = conn.execute('SELECT iteration,reference_id,state FROM glide_license_retry WHERE id=?',
                       (task_id,)).fetchone()
    if row is None:
        raise RuntimeError('Unknown Glide license retry')
    if row[2] == GlideRetry.DONE:
        return False
    if row[2] != GlideRetry.RUNNING:
        raise RuntimeError('Glide license retry is not claimed')
    _check_glide_license_admission(conn, row[0])
    original = conn.execute('SELECT id,docking_score,state,failed_stage FROM compound WHERE iteration=? AND similar_to=?',
                            row[:2]).fetchall()
    ids = {r[0] for r in original}
    scored = {r[0] for r in original if r[1] is not None and math.isfinite(r[1])}
    if not set(scores) <= ids or not scored <= set(scores) or any(not math.isfinite(s) for s in scores.values()):
        raise RuntimeError('Glide license retry would lose or mix existing scientific results')
    if any(cid in scores and state not in (State.DOCKED, State.LIGPREPPED, State.GLIDE_RUNNING)
           and (state, stage) != (State.FAILED, 'glide') for cid, _, state, stage in original):
        raise RuntimeError('Glide license retry belongs to unrelated failed or active work')
    return True


def validate_glide_license_retry_scores(path, task_id, scores):
    with connect(path) as conn:
        _validate_glide_license_retry_scores(conn, task_id, scores)


def store_glide_license_retry_scores(path, task_id, scores):
    """Commit the merged original+retry best poses and finish one claimed task."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not _validate_glide_license_retry_scores(conn, task_id, scores):
            return
        conn.executemany('UPDATE compound SET docking_score=?,state=?,failed_stage=NULL,failure_message=NULL,'
                         'modified_at=CURRENT_TIMESTAMP WHERE id=?',
                         [(score, State.DOCKED, cid) for cid, score in scores.items()])
        conn.execute("UPDATE glide_license_retry SET state='done',not_before=0,last_error=NULL WHERE id=?", (task_id,))
        _finish_glide_unscored_inputs(conn, task_id)


def glide_timeout_rows(path, iteration, reference_id):
    with connect(path) as conn:
        return conn.execute('SELECT id,name,smiles,similarity FROM compound '
                            'WHERE iteration=? AND similar_to=?', (iteration, reference_id)).fetchall()


def _check_glide_timeout_admission(conn, iteration):
    if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND '
                    '(amber_gbsa_score IS NOT NULL OR prime_gbsa_score IS NOT NULL OR '
                    'md_gbsa_score IS NOT NULL OR fep_score IS NOT NULL OR state IN (?,?,?,?) OR '
                    "failed_stage IN ('amber_gbsa','prime_gbsa','md_gbsa','fep')) LIMIT 1",
                    (iteration, State.AMBER_RUNNING, State.PRIME_GBSA_RUNNING,
                     State.MD_GBSA_RUNNING, State.FEP_RUNNING)).fetchone():
        raise RuntimeError('Cannot import Glide timeout results after downstream scoring has started')
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_fep_selection'").fetchone():
        if conn.execute('SELECT 1 FROM iteration_fep_selection WHERE iteration=?', (iteration,)).fetchone():
            raise RuntimeError('Cannot import Glide timeout results after downstream export has started')


def begin_glide_timeout_collection(path, iteration, reference_id, job_id):
    import json
    with connect(path) as conn:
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
        _check_glide_timeout_admission(conn, iteration)
        conn.execute('INSERT OR IGNORE INTO glide_timeout_collection(iteration,reference_id,job_id) '
                     'VALUES (?,?,?)', (iteration, reference_id, job_id))
        return None


def validate_glide_timeout_scores(path, iteration, reference_id, scores):
    with connect(path) as conn:
        _validate_glide_timeout_scores(conn, iteration, reference_id, scores)


def _validate_glide_timeout_scores(conn, iteration, reference_id, scores):
    _check_glide_timeout_admission(conn, iteration)
    rows = {row[0]: row[1:] for row in conn.execute(
        'SELECT id,docking_score,state,failed_stage,failure_message FROM compound '
        'WHERE iteration=? AND similar_to=?', (iteration, reference_id))}
    for cid, score in scores.items():
        if cid not in rows or not math.isfinite(score):
            raise ValueError('Glide timeout score has a foreign identity or nonfinite value')
        old, state, stage, message = rows[cid]
        if old is not None and old != score:
            raise RuntimeError('Glide timeout result conflicts with an existing scientific score')
        if old is None and state not in {State.LIGPREPPED, State.GLIDE_RUNNING} and not (
                state == State.FAILED and stage == 'glide' and (message or '').startswith('Glide job exceeded ')):
            raise RuntimeError('Glide timeout result belongs to unrelated failed or active work')


def store_glide_timeout_scores(path, iteration, reference_id, job_id, scores, timeout_seconds, summary,
                               *, timeout_ids=None):
    """Publish real scores and resolve unscored timeout members atomically."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _validate_glide_timeout_scores(conn, iteration, reference_id, scores)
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
                         (score, State.DOCKED, cid))
        message = f'Glide job exceeded {timeout_seconds}s; no valid score/pose recovered'
        marks = ','.join('?' for _ in timeout_ids) if timeout_ids is not None else ''
        failure = f"CASE WHEN id IN ({marks}) THEN ? ELSE 'No Glide pose' END" if marks else '?'
        failure_values = [*timeout_ids, message] if marks else [message if timeout_ids is None else 'No Glide pose']
        conn.execute(f'UPDATE compound SET state=?,failed_stage=?,failure_message={failure},modified_at=CURRENT_TIMESTAMP '
                     'WHERE iteration=? AND similar_to=? AND docking_score IS NULL AND '
                     '(state IN (?,?) OR (state=? AND failed_stage=? AND failure_message LIKE ?))',
                     (State.FAILED, 'glide', *failure_values,
                      iteration, reference_id, State.LIGPREPPED, State.GLIDE_RUNNING, State.FAILED,
                      'glide', 'Glide job exceeded %'))
        conn.execute('UPDATE glide_timeout_collection SET completed=1,summary=? WHERE iteration=? '
                     'AND reference_id=? AND job_id=?',
                     (json.dumps(summary, sort_keys=True), iteration, reference_id, job_id))


def fresh_glide_references(path, iteration):
    with connect(path) as conn:
        return {row[0] for row in conn.execute(
            'SELECT DISTINCT similar_to FROM compound WHERE iteration=? '
            'AND state=? AND docking_score IS NULL AND similar_to IS NOT NULL',
            (iteration, State.LIGPREPPED),
        )}


def store_sa_scores(path: str | Path, scores: Iterable[tuple[int, float]]) -> int:
    """Persist a score batch atomically, preserving existing results and states."""
    with connect(path) as conn:
        updated = 0
        for compound_id, score in scores:
            updated += conn.execute(
                "UPDATE compound SET rdk_sa_score=COALESCE(rdk_sa_score,sa_score,?), "
                "sa_score=COALESCE(sa_score,rdk_sa_score,?), modified_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND iteration>0 AND (sa_score IS NULL OR rdk_sa_score IS NULL)",
                (score, score, compound_id),
            ).rowcount
        return updated


def import_synthetic_results(path, iteration, results, sa_scores):
    """Import a validated batch atomically without changing scientific states."""
    with connect(path) as conn:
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


def mark_prime_gbsa_atomtyping_failures(path, compound_ids, message):
    """Preserve scores and later states when recording permanent Prime failures."""
    ids = sorted(set(compound_ids))
    if not ids:
        return 0
    marks = ",".join("?" for _ in ids)
    with connect(path) as conn:
        cursor = conn.execute(
            f"UPDATE compound SET state=?, failed_stage='prime_gbsa', failure_message=?, "
            f"modified_at=CURRENT_TIMESTAMP WHERE id IN ({marks}) "
            "AND prime_gbsa_score IS NULL AND state IN (?, ?)",
            [State.FAILED, message, *ids, State.DOCKED, State.PRIME_GBSA_RUNNING],
        )
        return cursor.rowcount


def prime_gbsa_submission_rows(path, compound_ids):
    """Inspect saved submission identity against the current project database."""
    ids = sorted(set(compound_ids))
    rows = {}
    with connect(path) as conn:
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for cid, iteration, state, score in conn.execute(
                f"SELECT id,iteration,state,prime_gbsa_score FROM compound WHERE id IN ({marks})", batch
            ):
                rows[cid] = (iteration, state, score)
    return rows


def has_running_prime_gbsa(path, iteration):
    with connect(path) as conn:
        return conn.execute('SELECT 1 FROM compound WHERE iteration=? AND state=? LIMIT 1',
                            (iteration, State.PRIME_GBSA_RUNNING)).fetchone() is not None


def prime_gbsa_progress_counts(path, iteration):
    """Read iteration-wide running claims and finite persisted GBSA results."""
    with connect(path) as conn:
        rows = conn.execute('SELECT state,prime_gbsa_score FROM compound WHERE iteration=?',
                            (iteration,)).fetchall()
    running = sum(state == State.PRIME_GBSA_RUNNING for state, _ in rows)
    saved = sum(score is not None and math.isfinite(score) for _, score in rows)
    return running, saved


def prime_gbsa_scored_ids(path, iteration):
    """IDs whose finite Prime scores may be paired with native coordinates."""
    with connect(path) as conn:
        rows = conn.execute('SELECT id,prime_gbsa_score FROM compound WHERE iteration=? ORDER BY id',
                            (iteration,)).fetchall()
    return [cid for cid, score in rows if score is not None and math.isfinite(score)]


def stage_completion_reason(path, iteration, stage, target_count, input_count,
                            synthetic_enabled=False, amber_keep_count=None, prime_enabled=True):
    """Driver readiness from persisted state, never worker exit status alone."""
    if stage == 'prime_gbsa' and score_retry_requests(path, iteration, 'prime_gbsa'):
        return 'Prime restart recovery pending'
    if stage == 'md-gbsa':
        if md_gbsa_selection(path, iteration) is None:
            reason = md_gbsa_readiness_reason(path, iteration, target_count=target_count,
                                            prime_count=input_count, amber_keep_count=amber_keep_count,
                                            prime_enabled=prime_enabled)
            if reason:
                return reason
        return md_gbsa_completion_reason(path, iteration)
    if stage == 'prime_gbsa-recovery':
        return 'Existing Prime claims still running' if has_running_prime_gbsa(path, iteration) else None
    if stage == 'amber-gbsa-recovery':
        with connect(path) as conn:
            return ('Existing Amber claims still running' if any(
                state == State.AMBER_RUNNING for _, state, _, _ in _iteration_rows(conn, iteration)) else None)
    if stage == 'amber-gbsa':
        return amber_completion_reason(path, iteration, target_count,
                                       amber_keep_count if amber_keep_count is not None else 500)
    if stage == 'prime_gbsa' and iteration == 0:
        return reference_prime_gbsa_completion_reason(path)
    if stage == 'prime_gbsa':
        # Ending a single iteration does not require enough elites for N+1.
        return iteration_completion_reason(path, iteration, target_count, input_count, 0, amber_keep_count)
    if stage == 'fep':
        # Current FEP stage exports candidates; no automated calculation exists.
        return None
    if stage == 'druglike':
        return druglike_completion_reason(path, iteration)
    if stage in {'synthetic', 'ligprep', 'glide'}:
        reason = druglike_completion_reason(path, iteration)
        if reason:
            return reason
    with connect(path) as conn:
        rows = _iteration_rows(conn, iteration)
        reason = _generation_readiness_reason(conn, iteration, target_count)
        if reason:
            return reason
        if stage == 'generate':
            return None
        if stage == 'synthetic':
            pending = conn.execute(
                'SELECT COUNT(*) FROM compound WHERE iteration=? AND state NOT IN (?,?,?) '
                'AND (synthetic_feasibility IS NULL OR sa_score IS NULL OR state=?)',
                (iteration, State.FAILED, State.SA_REJECTED, State.DRUGLIKE_REJECTED, State.SYNTHETIC_RUNNING),
            ).fetchone()[0]
            return f'{pending} compounds await synthetic assessment' if pending else None
        if stage == 'ligprep':
            blocked = {State.GENERATED, State.SYNTHETIC_RUNNING, State.LIGPREP_RUNNING}
            pending = sum(state in blocked for _, state, _, _ in rows)
            if pending:
                return f'{pending} compounds await LigPrep completion'
            if synthetic_enabled and conn.execute(
                'SELECT 1 FROM compound WHERE iteration=? AND state NOT IN (?,?,?) '
                'AND synthetic_feasibility IS NULL LIMIT 1', (iteration, State.FAILED, State.SA_REJECTED, State.DRUGLIKE_REJECTED)
            ).fetchone():
                return 'synthetic assessment incomplete'
            return None
        if stage == 'glide':
            return _docking_completion_reason(rows, target_count, conn, iteration)
    raise ValueError(f'Unknown stage: {stage}')



def glide_timeout_failed_ids(path, iteration):
    """Original compounds still failed after a recorded Glide runtime timeout."""
    with connect(path) as conn:
        rows = conn.execute(
            'SELECT id,docking_score FROM compound WHERE iteration=? AND state=? '
            "AND failed_stage='glide' AND failure_message LIKE 'Glide job exceeded %s;%'",
            (iteration, State.FAILED),
        ).fetchall()
    return {cid for cid, score in rows if score is None or not math.isfinite(score)}


def stage_summary_results(path, iteration, stage):
    """Read result identities for display only; never claim or change work."""
    with connect(path) as conn:
        rows = conn.execute(
            'SELECT id,state,failed_stage,docking_score,amber_gbsa_score,prime_gbsa_score,md_gbsa_score '
            'FROM compound WHERE iteration=?', (iteration,),
        ).fetchall()
    failure_stage = {'prime_gbsa': 'prime_gbsa', 'amber-gbsa': 'amber_gbsa', 'md-gbsa':'md_gbsa'}.get(stage, stage)
    failures = {cid for cid, state, failed, *_ in rows
                if failed == failure_stage and (state == State.FAILED or stage == 'amber-gbsa')}
    if stage == 'generate':
        successes = {row[0] for row in rows if row[1] not in {State.SA_REJECTED, State.DRUGLIKE_REJECTED}}
        if uses_raw_generation(path, iteration):
            successes = {row[0] for row in rows}
    elif stage == 'ligprep':
        advanced = {State.LIGPREPPED, State.GLIDE_RUNNING, State.DOCKED,
                    State.AMBER_RUNNING, State.PRIME_GBSA_RUNNING, State.PRIME_GBSA_DONE,
                    State.FEP_RUNNING, State.FEP_DONE, State.MD_GBSA_RUNNING, State.MD_GBSA_DONE}
        successes = {cid for cid, state, failed, *_ in rows
                     if state in advanced or
                     (state == State.FAILED and failed in {'glide', 'amber_gbsa', 'prime_gbsa', 'fep'})}
    else:
        column = {'glide': 3, 'amber-gbsa': 4, 'prime_gbsa': 5, 'md-gbsa':6}[stage]
        successes = {row[0] for row in rows
                     if row[column] is not None and math.isfinite(row[column])}
    return successes, failures - successes


def stage_timeout_failed_ids(path, iteration, stage):
    """Count only persisted stage failures with explicit calculation deadlines."""
    import re
    if stage == 'glide':
        return glide_timeout_failed_ids(path, iteration)
    failure_stage = {'amber-gbsa': 'amber_gbsa', 'md-gbsa': 'md_gbsa'}.get(stage, stage)
    with connect(path) as conn:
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


def start_stage_timer(path, iteration, stage):
    """Keep the first supervised stage start across polls and driver restarts."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'CREATE TABLE IF NOT EXISTS stage_timing ('
            'iteration INTEGER NOT NULL, stage TEXT NOT NULL, started_at REAL NOT NULL, '
            'finished_at REAL, PRIMARY KEY (iteration, stage))'
        )
        conn.execute(
            'INSERT INTO stage_timing(iteration,stage,started_at) VALUES (?,?,?) '
            'ON CONFLICT(iteration,stage) DO NOTHING', (iteration, stage, time.time()),
        )


def finish_stage_timer(path, iteration, stage):
    """Record verified full-stage completion once, including wait/restart downtime."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'UPDATE stage_timing SET finished_at=COALESCE(finished_at, ?) '
            'WHERE iteration=? AND stage=?', (time.time(), iteration, stage),
        )
        row = conn.execute(
            'SELECT started_at,finished_at FROM stage_timing WHERE iteration=? AND stage=?',
            (iteration, stage),
        ).fetchone()
        if row is None:
            raise RuntimeError(f'Iteration {iteration} stage {stage} has no start time')
        return max(0, row[1] - row[0])


def stage_elapsed(path, iteration, stage):
    """Read the persisted full-stage clock without resetting it on each poll."""
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='stage_timing'").fetchone():
            return None
        row = conn.execute(
            'SELECT started_at,finished_at FROM stage_timing WHERE iteration=? AND stage=?',
            (iteration, stage),
        ).fetchone()
    if row is None:
        return None
    return max(0., (row[1] if row[1] is not None else time.time()) - row[0])


def start_iteration_timer(path, iteration):
    """Persist the original start across driver restarts; preserve old results."""
    now = time.time()
    with connect(path) as conn:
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


def finish_iteration_timer(path, iteration):
    """Checkpoint verified completion once; include wait/recovery/downtime."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            'UPDATE iteration_timing SET finished_at=COALESCE(finished_at, ?) WHERE iteration=?',
            (time.time(), iteration),
        )
        row = conn.execute(
            'SELECT started_at,finished_at,start_source FROM iteration_timing WHERE iteration=?',
            (iteration,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f'Iteration {iteration} has no start time')
        return max(0, row[1] - row[0]), row[2] == 'compound_created_at'



def reference_prime_gbsa_completion_reason(path):
    """All references need a score or terminal failure, independent of top-N."""
    if score_retry_requests(path, 0, 'prime_gbsa'):
        return 'Prime restart recovery pending'
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compound'").fetchone():
            return None
        rows = _iteration_rows(conn, 0)
        md_done = _completed_md_ids(conn,0)
    pending = sum(cid not in md_done and state != State.FAILED and score is None for cid, state, _, score in rows)
    running = sum(state == State.PRIME_GBSA_RUNNING for _, state, _, _ in rows)
    if running:
        return f'reference prime_gbsa still running for {running} compounds'
    if md_done:
        return None
    return f'{pending} reference compounds await prime_gbsa results' if pending else None


def fep_candidate_iterations(path):
    with connect(path) as conn:
        return [row[0] for row in conn.execute(
            'SELECT DISTINCT iteration FROM compound WHERE iteration>0 AND '
            '(prime_gbsa_score IS NOT NULL OR amber_gbsa_score IS NOT NULL OR docking_score IS NOT NULL) ORDER BY iteration')]


def fep_selection_pending(path, iteration, count):
    import json
    with connect(path) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_fep_selection'").fetchone():
            saved = conn.execute('SELECT candidates FROM iteration_fep_selection WHERE iteration=?', (iteration,)).fetchone()
            if saved:
                ids = {item['id'] for item in json.loads(saved[0])}
                return any(cid in ids and score is None for cid, score in conn.execute(
                    'SELECT id,fep_score FROM compound WHERE iteration=?', (iteration,)))
        for column in ('prime_gbsa_score', 'amber_gbsa_score', 'docking_score'):
            rows = conn.execute(f'SELECT id,{column},fep_score FROM compound WHERE iteration=?', (iteration,)).fetchall()
            ranked = sorted((row for row in rows if row[1] is not None and math.isfinite(row[1])),
                            key=lambda row: (row[1], row[0]))
            ranked = _attraction_order(conn, iteration, 'fep', ranked)
            if ranked:
                return any(row[2] is None for row in _score_diverse_rows(conn, iteration, 'fep', ranked, count))
    return False


def fep_candidates(path, iteration, count, *, target_count=1, prime_count=None,
                   amber_keep_count=None, for_import=False, docking_only=False):
    """Freeze one score source and candidate list; never compare unlike energies."""
    import json
    if iteration <= 0:
        raise ValueError('FEP candidate selection requires iteration > 0')
    md = md_gbsa_selection(path,iteration)
    if md is not None and not for_import:
        reason = md_gbsa_completion_reason(path,iteration)
        if reason:
            raise RuntimeError('FEP waiting: '+reason)
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS iteration_fep_selection ('
                     'iteration INTEGER PRIMARY KEY,ranking_source TEXT NOT NULL,candidates TEXT NOT NULL)')
        saved = conn.execute('SELECT ranking_source,candidates FROM iteration_fep_selection WHERE iteration=?',
                             (iteration,)).fetchone()
        rows = conn.execute('SELECT id,name,smiles,docking_score,amber_gbsa_score,prime_gbsa_score,fep_score,state,md_gbsa_score '
                            'FROM compound WHERE iteration=? ORDER BY id', (iteration,)).fetchall()
        refresh = (_md_retry_policy(conn, iteration) and conn.execute(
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
                         (iteration, time.time_ns(), saved[0], saved[1]))
            saved = None
        if saved:
            source, selected = saved[0], json.loads(saved[1])
            if md is not None and source != 'md' and not for_import and not docking_only:
                raise RuntimeError('Existing frozen FEP selection predates MD; explicit reconciliation required')
        else:
            if for_import and _uses_raw_generation(conn, iteration):
                return []  # Imports cannot implicitly select an unexported raw iteration.
            if not for_import:
                reason = _docking_completion_reason(_iteration_rows(conn, iteration), target_count, conn, iteration)
                if reason:
                    raise RuntimeError(f'FEP waiting: {reason}')
                if _uses_raw_generation(conn, iteration):
                    if (not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_druglike_selection'").fetchone()
                            or not conn.execute('SELECT 1 FROM iteration_druglike_selection WHERE iteration=?', (iteration,)).fetchone()):
                        raise RuntimeError('FEP waiting for drug likeness')
                if any(row[7] in {State.AMBER_RUNNING, State.PRIME_GBSA_RUNNING} for row in rows):
                    raise RuntimeError('FEP waiting for active Amber/Prime claims')
                if amber_keep_count is not None:
                    reason = _amber_completion_reason(conn, iteration, target_count, amber_keep_count)
                    if reason:
                        raise RuntimeError(f'FEP waiting: {reason}')
                if prime_count is not None and _prime_gbsa_candidates(conn, iteration, prime_count,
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
                eligible = [row for row in rows if row[column] is not None and math.isfinite(row[column])
                            and (md is None or docking_only or row[0] in md['ids'])]
                if eligible:
                    eligible.sort(key=lambda row: (row[column], row[0]))
                    eligible = _attraction_order(conn,iteration,'fep',eligible)
                    source = name
                    # Saved selections return above; imports retain legacy score-only behavior.
                    chosen = eligible[:count] if for_import else _score_diverse_rows(conn, iteration, 'fep', eligible, count)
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


def store_fep_scores(path, updates, allowed_ids):
    """Validate and import the entire batch without changing other scientific scores."""
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if set(updates) - set(allowed_ids):
            raise ValueError('FEP scores include IDs outside the selected candidate set')
        for cid, score in updates.items():
            if not math.isfinite(score):
                raise ValueError(f'FEP score for {cid} must be finite')
            row = conn.execute('SELECT fep_score FROM compound WHERE id=? AND iteration>0', (cid,)).fetchone()
            if row is None:
                raise ValueError(f'Unknown FEP candidate {cid}')
            if row[0] is not None and row[0] != score:
                raise ValueError(f'Conflicting existing FEP score for {cid}')
        for cid, score in updates.items():
            conn.execute("UPDATE compound SET fep_score=?,state=?,modified_at=CURRENT_TIMESTAMP "
                         'WHERE id=? AND fep_score IS NULL', (score, State.FEP_DONE, cid))
        return len(updates)


# Optional MD ensemble protocol. All ownership, frozen selections and scores
# live in SQLite; remote helpers never access this database.
def ensure_md_gbsa_schema(conn):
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


def md_gbsa_selection(path, iteration):
    import json
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='iteration_md_gbsa_selection'").fetchone():
            return None
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?', (iteration,)).fetchone()
        return dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None


def _md_gbsa_completed_prime_rows(conn, iteration):
    rows = conn.execute('SELECT id,prime_gbsa_score,state FROM compound WHERE iteration=? '
                        'AND prime_gbsa_score IS NOT NULL ORDER BY prime_gbsa_score,id', (iteration,)).fetchall()
    completed_states = (State.PRIME_GBSA_DONE, State.FEP_DONE, State.MD_GBSA_DONE)
    if iteration == 0:
        completed_states += (State.REFERENCE,)
    return [r for r in rows if math.isfinite(r[1]) and r[2] in completed_states]


def _md_gbsa_ranked_rows(conn, iteration, prime_enabled):
    if prime_enabled:
        rows = _md_gbsa_completed_prime_rows(conn, iteration)
        if rows:
            return 'prime_gbsa', _attraction_order(conn,iteration,'md_gbsa',rows)
    rows = conn.execute('SELECT id,amber_gbsa_score,docking_score,state,failed_stage '
                        'FROM compound WHERE iteration=?', (iteration,)).fetchall()
    completed = {State.DOCKED, State.PRIME_GBSA_DONE, State.FEP_DONE, State.MD_GBSA_DONE}
    if iteration == 0:
        completed.add(State.REFERENCE)
    eligible = [r for r in rows if r[3] in completed or
                (r[3] == State.FAILED and r[4] in {'amber_gbsa', 'prime_gbsa', 'md_gbsa', 'fep'})]
    for source, column in (('amber_gbsa', 1), ('docking', 2)):
        ranked = sorted((r for r in eligible if r[column] is not None and math.isfinite(r[column])),
                        key=lambda r: (r[column], r[0]))
        if ranked:
            return source, _attraction_order(conn,iteration,'md_gbsa',[(r[0], r[column], r[3]) for r in ranked])
    return None, []


def _md_gbsa_upstream_reason(conn, iteration, target_count, prime_count, amber_keep_count, prime_enabled):
    if iteration > 0:
        reason = _docking_completion_reason(_iteration_rows(conn, iteration), target_count, conn, iteration)
        if reason:
            return reason
    if amber_keep_count is not None:
        reason = _amber_completion_reason(conn, iteration, target_count, amber_keep_count)
        if reason:
            return reason
    if conn.execute('SELECT 1 FROM compound WHERE iteration=? AND state IN (?,?,?,?)',
                    (iteration, State.PRIME_GBSA_RUNNING, State.AMBER_RUNNING,
                     State.MD_GBSA_RUNNING, State.FEP_RUNNING)).fetchone():
        return 'active upstream claims'
    if prime_enabled:
        if iteration == 0:
            if any(state != State.FAILED and (score is None or not math.isfinite(score))
                   for _, state, _, score in _iteration_rows(conn, 0)):
                return 'all reference Prime results are required'
        else:
            if _prime_gbsa_candidates(conn, iteration, prime_count, target_count, amber_keep_count):
                return 'final Prime candidates are unfinished'
            ranked = _prime_ranked_rows(conn, iteration, _iteration_rows(conn, iteration), amber_keep_count)
            ranked = _stage_selected_rows(conn, iteration, 'prime_gbsa', ranked, prime_count)
            if any(state != State.FAILED and (score is None or not math.isfinite(score))
                   for _, state, _, score in ranked):
                return 'finite final Prime results are required'
    return None


def md_gbsa_readiness_reason(path, iteration, *, target_count=1, prime_count=1,
                             amber_keep_count=None, prime_enabled=True):
    """Check required work before inspecting source files or contacting hosts."""
    if score_retry_requests(path, iteration, 'prime_gbsa'):
        return 'MD-GBSA waiting: Prime restart recovery pending'
    with connect(path) as conn:
        reason = _md_gbsa_upstream_reason(conn, iteration, target_count, prime_count,
                                          amber_keep_count, prime_enabled)
        if reason:
            return 'MD-GBSA waiting: ' + reason
        if not _md_gbsa_ranked_rows(conn, iteration, prime_enabled)[1]:
            return ('MD-GBSA requires finite completed scoring results; no eligible compounds '
                    '(check drug-likeness rejections and upstream failures)')
    return None


def _md_gbsa_candidate_ids(conn, iteration, rows, count, ratio):
    count = count if count is not None else max(1, math.ceil(len(rows)*ratio))
    return [r[0] for r in _score_diverse_rows(conn, iteration, 'md_gbsa', rows, count)]


def md_gbsa_candidates(path, iteration, *, count=None, ratio=.5, prime_enabled=True):
    """Preview inputs; the freeze transaction rechecks this exact source and order."""
    with connect(path) as conn:
        source, rows = _md_gbsa_ranked_rows(conn, iteration, prime_enabled)
        saved = md_gbsa_selection(path, iteration)
        if saved:
            source = saved['settings'].get('ranking_source', source)
            ids = saved['ids']
        else:
            ids = _md_gbsa_candidate_ids(conn, iteration, rows, count, ratio)
        selected = set(ids)
        names = {name: cid for cid, name in conn.execute(
            'SELECT id,name FROM compound WHERE iteration=?', (iteration,)) if cid in selected}
    return dict(ranking_source=source, ids=ids, reference_ids=names if iteration == 0 else None)


def freeze_md_gbsa_selection(path, iteration, settings, *, count=None, ratio=.5,
                             target_count=1, prime_count=1, amber_keep_count=None, prime_enabled=True):
    """Recheck required stages, rank and claim once in the same transaction."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        ensure_md_gbsa_schema(conn)
        saved = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?', (iteration,)).fetchone()
        if saved:
            return dict(ids=json.loads(saved[0]), settings=json.loads(saved[1]))
        if score_retry_requests(path, iteration, 'prime_gbsa'):
            raise RuntimeError('MD-GBSA waiting for Prime restart recovery')
        reason = _md_gbsa_upstream_reason(conn, iteration, target_count, prime_count,
                                          amber_keep_count, prime_enabled)
        if reason:
            raise RuntimeError('MD-GBSA waiting: '+reason)
        source, rows = _md_gbsa_ranked_rows(conn, iteration, prime_enabled)
        if not rows:
            raise RuntimeError('MD-GBSA requires finite completed scoring results')
        ids = _md_gbsa_candidate_ids(conn, iteration, rows, count, ratio)
        if ('ranking_source' in settings and (settings['ranking_source'] != source
                or settings.get('ranking_ids') != ids)):
            raise RuntimeError('MD-GBSA ranking changed during input preparation; no compounds claimed')
        conn.execute('INSERT INTO iteration_md_gbsa_selection VALUES (?,?,?)',
                     (iteration,json.dumps(ids),json.dumps(settings,sort_keys=True)))
        for cid in ids:
            conn.execute('UPDATE compound SET state=?,modified_at=CURRENT_TIMESTAMP '
                         'WHERE id=? AND md_gbsa_score IS NULL', (State.MD_GBSA_RUNNING,cid))
        return dict(ids=ids,settings=settings)


def extend_reference_md_gbsa_selection(path, expected, settings, ids):
    """Explicit operator extension after completion; never rerank/recompute scores.

    Caller holds generate/MD stage locks, verifies native retirement and backs up
    the database. New inputs use a fresh run; the old selection remains in history.
    This maintenance operation is never invoked by ordinary stage polling.
    """
    import json
    ids = list(ids)
    if not ids or any(type(cid) is not int for cid in ids) or len(set(ids)) != len(ids):
        raise ValueError('Additional reference IDs must be nonempty unique integers')
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        ensure_md_gbsa_schema(conn)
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
            if (value is None or value[1] is None or not math.isfinite(value[1])
                    or value[2] not in (State.MD_GBSA_DONE, State.FEP_DONE)):
                raise RuntimeError('Original reference MD work is incomplete; extension blocked')
        for cid in ids:
            value = rows.get(cid)
            if (cid in saved['ids'] or value is None or value[1] is not None
                    or value[2] not in (State.REFERENCE, State.PRIME_GBSA_DONE)
                    or value[3] is None or not math.isfinite(value[3])):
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
                         ((State.MD_GBSA_RUNNING, cid) for cid in ids))
        return dict(ids=combined, settings=settings)

def md_gbsa_completion_reason(path, iteration, minimum=0):
    if score_retry_requests(path, iteration, 'md_gbsa'):
        return 'MD-GBSA restart recovery pending'
    selection = md_gbsa_selection(path, iteration)
    if selection is None:
        return 'MD-GBSA candidates have not been selected'
    if pending_md_remote_cleanup_ids(path, iteration):
        return 'MD-GBSA remote trajectory cleanup pending'
    cleanup = md_run_cleanup_record(path, iteration)
    if cleanup is not None and not cleanup['completed']:
        return 'MD-GBSA remote run directory cleanup pending'
    with connect(path) as conn:
        rows = {r[0]:r for r in conn.execute('SELECT id,md_gbsa_score,state,failed_stage FROM compound WHERE iteration=?', (iteration,))}
        if selection['settings'].get('local_compute') and conn.execute(
                'SELECT 1 FROM md_gbsa_local_cleanup WHERE iteration=? AND completed=0', (iteration,)).fetchone():
            return 'MD-GBSA Prime result collection/cleanup pending'
        policy = _md_retry_policy(conn, iteration)
        retried = ({r[0] for r in conn.execute("SELECT compound_id FROM score_restart_retry "
                    "WHERE iteration=? AND stage='md_gbsa' AND pending=0", (iteration,))}
                   if policy else set())
    scored = 0
    for cid in selection['ids']:
        row = rows.get(cid)
        if row is None:
            return f'MD-GBSA selected compound {cid} is missing'
        if row[1] is not None and math.isfinite(row[1]):
            scored += 1
        elif row[2:] != (State.FAILED,'md_gbsa'):
            return f'MD-GBSA still pending for compound {cid}'
        elif policy and cid not in retried:
            return f'MD-GBSA in-cycle retry required for compound {cid}'
    return f'MD-GBSA has {scored} finite results; need {minimum}' if scored < minimum else None


def store_md_gbsa_result(path, iteration, cid, result):
    import json
    # Complete ensembles only; preserve every frame and Prime score.
    frames = result['snapshots']
    if (result.get('id') != cid or not frames or not all(math.isfinite(f['score']) for f in frames)
            or not math.isfinite(result['mean']) or not math.isfinite(result['std'])):
        raise ValueError('Invalid or incomplete MD-GBSA result')
    settings = md_gbsa_selection(path, iteration)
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
    if not math.isclose(expected_std,result['std'],abs_tol=1e-10):
        raise ValueError('MD-GBSA standard deviation does not match snapshot energies')
    if not math.isclose(statistics.mean(f['score'] for f in frames),result['mean'],abs_tol=1e-10):
        raise ValueError('MD-GBSA mean does not match snapshot energies')
    with connect(path) as conn:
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
                     (result['mean'],result['std'],len(frames),State.FEP_DONE,State.MD_GBSA_DONE,cid,iteration))


def pending_md_remote_cleanup_ids(path, iteration):
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='md_gbsa_remote_cleanup'").fetchone():
            return set()
        return {r[0] for r in conn.execute(
            'SELECT compound_id FROM md_gbsa_remote_cleanup WHERE iteration=? AND completed=0', (iteration,))}


def md_run_cleanup_record(path, iteration):
    import json
    with connect(path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='md_gbsa_run_cleanup'").fetchone():
            return None
        row = conn.execute('SELECT request,completed FROM md_gbsa_run_cleanup WHERE iteration=?',
                           (iteration,)).fetchone()
        return dict(request=json.loads(row[0]), completed=bool(row[1])) if row else None


def _md_run_cleanup_ready(conn, iteration, selection):
    """Historical scores alone never authorize deleting an old working tree."""
    ids = set(selection['ids'])
    if not ids:
        return False
    rows = {row[0]: row[1:] for row in conn.execute(
        'SELECT c.id,c.md_gbsa_score,r.completed FROM compound c '
        'JOIN md_gbsa_remote_cleanup r ON r.compound_id=c.id '
        'WHERE c.iteration=? AND r.iteration=?', (iteration, iteration))}
    if not all(cid in rows and rows[cid][0] is not None and math.isfinite(rows[cid][0])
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


def md_run_cleanup_ready(path, iteration):
    selection = md_gbsa_selection(path, iteration)
    with connect(path) as conn:
        return selection is not None and _md_run_cleanup_ready(conn, iteration, selection)


def begin_md_run_cleanup(path, iteration, request):
    """Recheck all commits/cleanup acknowledgments and save intent atomically."""
    import json
    with connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        ensure_md_gbsa_schema(conn)
        row = conn.execute('SELECT candidates,settings FROM iteration_md_gbsa_selection WHERE iteration=?',
                           (iteration,)).fetchone()
        selection = dict(ids=json.loads(row[0]), settings=json.loads(row[1])) if row else None
        if selection is None or selection != request['selection'] or not _md_run_cleanup_ready(conn, iteration, selection):
            raise RuntimeError('MD run cleanup requires all selected results committed and collected')
        encoded = json.dumps(request, sort_keys=True)
        old = conn.execute('SELECT request FROM md_gbsa_run_cleanup WHERE iteration=?', (iteration,)).fetchone()
        if old and old[0] != encoded:
            raise RuntimeError('MD run cleanup intent changed')
        conn.execute('INSERT OR IGNORE INTO md_gbsa_run_cleanup(iteration,request) VALUES (?,?)',
                     (iteration, encoded))


def finish_md_run_cleanup(path, iteration, request):
    import json
    with connect(path) as conn:
        updated = conn.execute('UPDATE md_gbsa_run_cleanup SET completed=1 WHERE iteration=? AND request=?',
                               (iteration, json.dumps(request, sort_keys=True))).rowcount
        if not updated:
            raise RuntimeError('MD run cleanup acknowledgment does not match saved intent')


def md_cleanup_result(path, iteration, cid):
    import json
    with connect(path) as conn:
        row = conn.execute('SELECT r.result,c.md_gbsa_score FROM compound_md_gbsa_result r '
                           'JOIN compound c ON c.id=r.compound_id WHERE c.id=? AND c.iteration=?',
                           (cid, iteration)).fetchone()
        if row and row[1] is not None and math.isfinite(row[1]):
            result = json.loads(row[0])
            if result['mean'] == row[1]:
                return result
    return None


def finish_md_remote_cleanup(path, iteration, cid):
    with connect(path) as conn:
        conn.execute('UPDATE md_gbsa_remote_cleanup SET completed=1 WHERE compound_id=? AND iteration=? '
                     'AND EXISTS (SELECT 1 FROM compound WHERE id=? AND md_gbsa_score IS NOT NULL)',
                     (cid, iteration, cid))


def amber_cleanup_scores(path, iteration, ids):
    wanted = set(ids)
    with connect(path) as conn:
        return {cid: score for cid, score in conn.execute(
            'SELECT id,amber_gbsa_score FROM compound WHERE iteration=?', (iteration,))
                if cid in wanted and score is not None and math.isfinite(score)}


def finish_md_local_cleanup(path, iteration, cid):
    """Acknowledge worker-verified collection/deletion after scientific commit."""
    with connect(path) as conn:
        conn.execute('UPDATE md_gbsa_local_cleanup SET completed=1 WHERE compound_id=? AND iteration=? '
                     'AND EXISTS (SELECT 1 FROM compound WHERE id=? AND md_gbsa_score IS NOT NULL)',
                     (cid,iteration,cid))


def pending_md_local_cleanup_ids(path, iteration):
    with connect(path) as conn:
        return {row[0] for row in conn.execute(
            'SELECT compound_id FROM md_gbsa_local_cleanup WHERE iteration=? AND completed=0', (iteration,))}


def md_gbsa_rows(path, iteration):
    with connect(path) as conn:
        return {r[0]:r for r in conn.execute('SELECT id,md_gbsa_score,state,failed_stage FROM compound WHERE iteration=?',(iteration,))}


def iteration_md_gbsa_elites(path, iteration, count):
    reason = md_gbsa_completion_reason(path,iteration,count)
    if reason:
        raise RuntimeError(reason)
    selection = md_gbsa_selection(path,iteration)
    with connect(path) as conn:
        rows=conn.execute('SELECT id,name,smiles,iteration,docking_score,md_gbsa_score FROM compound '
                          'WHERE iteration=? AND md_gbsa_score IS NOT NULL ORDER BY md_gbsa_score,id',(iteration,)).fetchall()
    return [r for r in rows if r[0] in selection['ids'] and math.isfinite(r[5])][:count]


# Dedicated combichem-3d projects use the same compound identity/state model,
# with pose/frontier/task records separate from legacy scientific selections.
def _growth_retry_locked(operation):
    """Retry rolled-back bookkeeping only; never repeat scientific calculation."""
    from functools import wraps
    import logging
    import random

    @wraps(operation)
    def retry(*args, **kwargs):
        for attempt in range(8):
            try:
                return operation(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                code = getattr(exc, 'sqlite_errorcode', 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 7:
                    raise
                delay = random.uniform(.05, min(2., .1 * 2 ** attempt))
                logging.getLogger('graft.combichem3d').warning(
                    'SQLite contention in %s; retry=%s/7 after %.3fs; calculation retained',
                    operation.__name__, attempt + 1, delay)
                time.sleep(delay)
    return retry


@contextmanager
def growth_connection(path):
    """Do not inherit live SQLite connections across local calculator forks."""
    conn = connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def growth_saved_settings(path):
    """Inspect an existing growth DB without initialization or migration."""
    import json
    source=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
    try:
        row=source.execute('SELECT settings FROM combichem3d_run WHERE id=1').fetchone()
        if row is None:
            raise RuntimeError('Cannot reset output with unknown workflow ownership')
        settings=json.loads(row[0])
        if not isinstance(settings,dict):
            raise RuntimeError('Cannot reset output with invalid saved settings')
        return settings
    finally:
        source.close()


def growth_project_references(path):
    """Read an existing project's original molecules without migrations/claims."""
    source=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
    try:
        source.execute('PRAGMA query_only=ON')
        source.execute('PRAGMA busy_timeout=30000')
        source.execute('BEGIN')
        rows=source.execute('SELECT id,smiles FROM compound WHERE iteration=0 ORDER BY id').fetchall()
        if not rows:
            raise ValueError('Existing project DB has no iteration-0 references; provide reference-smiles')
        return rows
    finally:
        source.close()


@_growth_retry_locked
def growth_initialize(path, cfg, fingerprint, parents, *, external_iteration=None, excluded_smiles=()):
    import json
    if external_iteration is not None:
        if (cfg.get('generation-backend') != 'crem' or cfg['max-iteration'] != external_iteration
                or not parents or any(p['history']['iteration'] != external_iteration-1 for p in parents)):
            raise ValueError('Integrated CReM requires preceding-iteration parents and a single expansion')
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'compound' in tables and 'combichem3d_run' not in tables:
            raise RuntimeError('Refusing an existing legacy project DB; use a separate combichem-3d output')
        if 'combichem3d_run' in tables:
            row = conn.execute('SELECT fingerprint,settings FROM combichem3d_run WHERE id=1').fetchone()
            if row and row[0] != fingerprint:
                raise RuntimeError('Frozen pose-growth inputs or scientific settings changed; use a new output directory')
            if row and cfg['max-iteration'] < json.loads(row[1])['max-iteration']:
                raise ValueError('Cannot reduce max-iteration of an existing pose-growth project')
            conn.execute('CREATE TABLE IF NOT EXISTS combichem3d_event (id INTEGER PRIMARY KEY,created REAL NOT NULL,kind TEXT NOT NULL,report TEXT NOT NULL)')
            conn.execute('CREATE INDEX IF NOT EXISTS combichem3d_pose_iteration_id ON combichem3d_pose(iteration,id)')
            conn.execute('CREATE INDEX IF NOT EXISTS combichem3d_batch_parent_state ON combichem3d_batch(parent_pose,state)')
            conn.execute('UPDATE combichem3d_run SET settings=? WHERE id=1', (json.dumps(cfg, sort_keys=True),))
            return False
        _core.create_sqlite_schema(conn)
        conn.execute('CREATE UNIQUE INDEX combichem3d_smiles ON compound(smiles)')
        conn.execute('CREATE TABLE combichem3d_run ('
                     'id INTEGER PRIMARY KEY CHECK(id=1), fingerprint TEXT NOT NULL,settings TEXT NOT NULL,'
                     'started REAL,deadline REAL,elapsed REAL NOT NULL DEFAULT 0,stop_reason TEXT,'
                     'unique_count INTEGER NOT NULL DEFAULT 0,attempted INTEGER NOT NULL DEFAULT 0)')
        conn.execute('CREATE TABLE combichem3d_pose ('
                     'id INTEGER PRIMARY KEY,compound_id INTEGER NOT NULL REFERENCES compound(id),'
                     'parent_pose INTEGER REFERENCES combichem3d_pose(id),iteration INTEGER NOT NULL,'
                     'molblock TEXT NOT NULL,history TEXT NOT NULL,properties TEXT,output_passed INTEGER NOT NULL,'
                     'generated INTEGER NOT NULL,input_state TEXT NOT NULL,plan_state TEXT NOT NULL,'
                     'plan TEXT,total TEXT NOT NULL DEFAULT "0",allocated TEXT NOT NULL DEFAULT "0")')
        conn.execute('CREATE INDEX combichem3d_pose_frontier ON combichem3d_pose(iteration,plan_state)')
        conn.execute('CREATE INDEX combichem3d_pose_iteration_id ON combichem3d_pose(iteration,id)')
        conn.execute('CREATE INDEX combichem3d_pose_compound ON combichem3d_pose(compound_id,output_passed)')
        conn.execute('CREATE TABLE combichem3d_batch ('
                     'id INTEGER PRIMARY KEY,parent_pose INTEGER NOT NULL REFERENCES combichem3d_pose(id),'
                     'iteration INTEGER NOT NULL,start TEXT NOT NULL,stop TEXT NOT NULL,cursor TEXT NOT NULL,'
                     'state TEXT NOT NULL,owner INTEGER)')
        conn.execute('CREATE INDEX combichem3d_batch_pending ON combichem3d_batch(iteration,state)')
        conn.execute('CREATE INDEX combichem3d_batch_parent_state ON combichem3d_batch(parent_pose,state)')
        conn.execute('CREATE TABLE combichem3d_probe ('
                     'parent_pose INTEGER NOT NULL REFERENCES combichem3d_pose(id),site TEXT NOT NULL,'
                     'report TEXT NOT NULL,PRIMARY KEY(parent_pose,site))')
        conn.execute('CREATE TABLE combichem3d_attempt ('
                     'parent_pose INTEGER NOT NULL REFERENCES combichem3d_pose(id),ordinal TEXT NOT NULL,'
                     'iteration INTEGER NOT NULL,status TEXT NOT NULL,report TEXT NOT NULL,'
                     'failed_stage TEXT,failure_message TEXT,pose_id INTEGER REFERENCES combichem3d_pose(id),'
                     'PRIMARY KEY(parent_pose,ordinal))')
        conn.execute('CREATE TABLE combichem3d_unique (compound_id INTEGER PRIMARY KEY REFERENCES compound(id))')
        conn.execute('CREATE TABLE combichem3d_event (id INTEGER PRIMARY KEY,created REAL NOT NULL,kind TEXT NOT NULL,report TEXT NOT NULL)')
        conn.execute('CREATE TABLE combichem3d_cycle (iteration INTEGER PRIMARY KEY,state TEXT NOT NULL,frame_pose INTEGER REFERENCES combichem3d_pose(id),report TEXT NOT NULL,owner INTEGER)')
        conn.execute('INSERT INTO combichem3d_run(id,fingerprint,settings) VALUES (1,?,?)',
                     (fingerprint, json.dumps(cfg, sort_keys=True)))
        if cfg.get('crem-selection'):
            if external_iteration is None or cfg.get('generation-backend') != 'crem':
                raise ValueError('Balanced CReM selection requires a single integrated expansion')
            _growth_crem_selection_schema(conn)
        for parent in parents:
            pose_id=_growth_insert_pose(conn, parent, None, generated=False)
            if external_iteration is None and cfg.get('growth-mode') in ('frame-cycles','fixed-frame'):
                conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,?,?,NULL)',(1,Growth.READY,pose_id,json.dumps(dict(kind='initial_frame'))))
        if external_iteration is not None:
            conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,NULL,?,NULL)',
                         (external_iteration,Growth.READY,json.dumps(dict(kind='pipeline_parents'))))
            # Input baselines precede generation, but must never spawn an internal cycle.
            conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE generated=0', (Growth.DONE,))
            conn.execute('CREATE TABLE combichem3d_excluded (smiles TEXT PRIMARY KEY)')
            conn.executemany('INSERT OR IGNORE INTO combichem3d_excluded VALUES (?)', ((s,) for s in excluded_smiles))
    return True


def growth_excluded_smiles(path):
    with growth_connection(path) as conn:
        return {r[0] for r in conn.execute('SELECT smiles FROM combichem3d_excluded')}


def _growth_insert_pose(conn, payload, parent, generated=True):
    import hashlib
    import json
    smiles = payload['smiles']
    name = 'new_' + hashlib.sha256(smiles.encode()).hexdigest()
    conn.execute('INSERT INTO compound(name,smiles,iteration,state) VALUES (?,?,?,?) '
                 'ON CONFLICT(smiles) DO NOTHING', (name, smiles, payload['history']['iteration'], State.GENERATED))
    cid = conn.execute('SELECT id FROM compound WHERE smiles=?', (smiles,)).fetchone()[0]
    conn.execute('UPDATE compound SET name=? WHERE id=?', (f'CMPID_{cid}', cid))
    history = payload['history']
    core = {r['uid'] for r in history['core']}
    frontier = any(r['uid'] not in core and r['added_iteration'] == history['iteration'] for r in history['atoms'])
    prune = payload.get('pruned', False)
    state = Growth.PENDING if (frontier or history['iteration'] == 0) and not prune else Growth.DONE
    if history.get('growth_mode')=='frame-cycles':
        state=Growth.PENDING if history.get('role')=='frame' else Growth.DONE
    cursor = conn.execute('INSERT INTO combichem3d_pose('
                 'compound_id,parent_pose,iteration,molblock,history,properties,output_passed,generated,input_state,plan_state) '
                 'VALUES (?,?,?,?,?,?,?,?,?,?)',
                 (cid,parent,history['iteration'],payload['molblock'],json.dumps(history,sort_keys=True),
                  json.dumps(payload.get('properties', {})) if generated else None,
                  int(payload.get('output_passed',False)),int(generated),Growth.DONE if generated else Growth.PENDING,state))
    if generated and payload.get('output_passed') and not conn.execute(
            'SELECT 1 FROM combichem3d_pose WHERE compound_id=? AND generated=0 LIMIT 1', (cid,)).fetchone():
        fresh = conn.execute('INSERT OR IGNORE INTO combichem3d_unique VALUES (?)', (cid,)).rowcount
        conn.execute('UPDATE combichem3d_run SET unique_count=unique_count+? WHERE id=1', (fresh,))
    return cursor.lastrowid


@_growth_retry_locked
def growth_start_session(path, cfg):
    """Caller owns the growth stage lock and has joined every previous worker."""
    import json
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        run = conn.execute('SELECT elapsed,started,deadline FROM combichem3d_run WHERE id=1').fetchone()
        now = time.time()
        elapsed = run[0] + (max(0,min(now,run[2])-run[1]) if run[1] is not None else 0)
        # Only abandoned local claims are rearmed, under the exclusive process
        # lock; their per-combination committed cursor is never reset.
        conn.execute('UPDATE combichem3d_batch SET state=?,owner=NULL WHERE state=?', (Growth.PENDING,Growth.RUNNING))
        conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE input_state=?', (Growth.PENDING,Growth.RUNNING))
        conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE plan_state=?', (Growth.PENDING,Growth.RUNNING))
        if 'combichem3d_crem_selection' in {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            # Previous owners are joined under the stage lock. Frozen pool,
            # selected ordinals, reservations and committed results survive.
            conn.execute("UPDATE combichem3d_crem_selection SET state=CASE WHEN state='building' "
                         "THEN 'pending' ELSE 'ready' END,owner=NULL,token=NULL "
                         "WHERE state IN ('building','selecting')")
        if cfg.get('growth-mode')=='frame-cycles':
            conn.execute('UPDATE combichem3d_cycle SET state=?,owner=NULL WHERE state=?',(Growth.PENDING,Growth.RUNNING))
        conn.execute('UPDATE combichem3d_run SET settings=?,started=?,deadline=?,elapsed=?,stop_reason=NULL WHERE id=1',
                     (json.dumps(cfg,sort_keys=True),now,now+max(0,cfg['max-seconds']-elapsed),elapsed))


def _growth_stop(conn):
    import json
    row = conn.execute('SELECT settings,deadline,stop_reason,unique_count FROM combichem3d_run WHERE id=1').fetchone()
    if row[2]:
        return row[2]
    cfg = json.loads(row[0])
    reason = ('time_limit' if time.time() >= row[1] else
              'target_count' if cfg['stop-mode']=='target' and row[3]>=cfg['target-count'] else None)
    if reason:
        conn.execute('UPDATE combichem3d_run SET stop_reason=? WHERE id=1', (reason,))
    return reason


@_growth_retry_locked
def growth_should_stop(path):
    with growth_connection(path) as conn:
        return _growth_stop(conn)


@_growth_retry_locked
def growth_request_stop(path, reason):
    with growth_connection(path) as conn:
        conn.execute('UPDATE combichem3d_run SET stop_reason=COALESCE(stop_reason,?) WHERE id=1', (reason,))


def _growth_crem_selection_schema(conn):
    conn.execute('CREATE TABLE combichem3d_crem_selection ('
                 'id INTEGER PRIMARY KEY CHECK(id=1),state TEXT NOT NULL,owner INTEGER,token TEXT,report TEXT NOT NULL)')
    conn.execute("INSERT INTO combichem3d_crem_selection VALUES (1,'pending',NULL,NULL,'{}')")
    conn.execute('CREATE TABLE combichem3d_crem_parent ('
                 'parent_pose INTEGER PRIMARY KEY REFERENCES combichem3d_pose(id),raw_plan TEXT NOT NULL,'
                 'pool_count INTEGER NOT NULL,remaining INTEGER NOT NULL,accepted INTEGER NOT NULL DEFAULT 0,'
                 'reserved INTEGER NOT NULL DEFAULT 0,quota INTEGER NOT NULL DEFAULT 0)')
    conn.execute('CREATE TABLE combichem3d_crem_candidate ('
                 'id INTEGER PRIMARY KEY,parent_pose INTEGER NOT NULL REFERENCES combichem3d_pose(id),'
                 'operation_index INTEGER NOT NULL,smiles TEXT UNIQUE NOT NULL,fingerprint BLOB NOT NULL,'
                 'ro5 INTEGER NOT NULL,qed REAL NOT NULL,sa REAL NOT NULL,anchor_key TEXT NOT NULL,'
                 "state TEXT NOT NULL DEFAULT 'pending',ordinal INTEGER,accepted INTEGER NOT NULL DEFAULT 0,"
                 'UNIQUE(parent_pose,ordinal))')
    conn.execute('CREATE INDEX crem_candidate_quality ON combichem3d_crem_candidate(parent_pose,state,ro5,qed DESC,sa,smiles)')
    conn.execute('CREATE INDEX crem_candidate_anchors ON combichem3d_crem_candidate(accepted,anchor_key)')
    conn.execute('CREATE INDEX crem_candidate_inflight ON combichem3d_crem_candidate(state,anchor_key)')


def _growth_crem_claim(conn, iteration, batch_size, owner, settings):
    import json
    import uuid
    # Finish every parent's planning before admitting any full product search.
    row = conn.execute('SELECT id FROM combichem3d_pose WHERE generated=0 AND plan_state=? ORDER BY id LIMIT 1',
                       (Growth.PENDING,)).fetchone()
    if row:
        conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?', (Growth.RUNNING, row[0]))
        return dict(kind='plan', parent_pose=row[0])
    if conn.execute('SELECT 1 FROM combichem3d_pose WHERE generated=0 AND plan_state=?', (Growth.RUNNING,)).fetchone():
        return dict(kind='wait')
    state = conn.execute('SELECT state FROM combichem3d_crem_selection WHERE id=1').fetchone()[0]
    if state == 'pending':
        token = uuid.uuid4().hex
        conn.execute("UPDATE combichem3d_crem_selection SET state='building',owner=?,token=? WHERE id=1", (owner, token))
        return dict(kind='crem_pool', token=token)
    # Recovery of partially committed batches precedes new reservations.
    row = conn.execute('SELECT id,parent_pose,cursor,stop FROM combichem3d_batch WHERE iteration=? AND state=? ORDER BY id LIMIT 1',
                       (iteration, Growth.PENDING)).fetchone()
    if row:
        conn.execute('UPDATE combichem3d_batch SET state=?,owner=? WHERE id=?', (Growth.RUNNING, owner, row[0]))
        return dict(kind='batch', id=row[0], parent_pose=row[1], cursor=row[2], stop=row[3])
    if state in ('building', 'selecting'):
        return dict(kind='wait')
    parents = conn.execute('SELECT parent_pose,accepted,reserved,remaining FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()
    from graft.chemistry.combichem3d.crem_selection import balanced_targets
    quotas = balanced_targets([(p, a+r, left) for p, a, r, left in parents], settings['target-count'])
    conn.executemany('UPDATE combichem3d_crem_parent SET quota=? WHERE parent_pose=?', ((q,p) for p,q in quotas.items()))
    eligible = [(a+r,p,min(batch_size,quotas[p]-a-r,left)) for p,a,r,left in parents if left and quotas[p]>a+r]
    if eligible:
        _, parent, count = min(eligible)
        token = uuid.uuid4().hex
        conn.execute("UPDATE combichem3d_crem_selection SET state='selecting',owner=?,token=? WHERE id=1", (owner, token))
        return dict(kind='crem_select', parent_pose=parent, count=count, token=token, iteration=iteration)
    if any(r for p,a,r,left in parents):
        return dict(kind='wait')
    # No outstanding selections/calculations and no usable unselected quota.
    return None


def growth_crem_pool_input(path, token):
    import json
    with growth_connection(path) as conn:
        if conn.execute('SELECT state,token FROM combichem3d_crem_selection WHERE id=1').fetchone() != ('building', token):
            raise RuntimeError('CReM candidate pool claim changed')
        rows = conn.execute('SELECT p.id,c.smiles,p.plan FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
                            'WHERE p.generated=0 ORDER BY p.id').fetchall()
        excluded = {r[0] for r in conn.execute('SELECT smiles FROM combichem3d_excluded')}
    return [dict(id=pid, smiles=s, plan=json.loads(plan)) for pid,s,plan in rows], excluded


@_growth_retry_locked
def growth_crem_publish_pool(path, token, candidates):
    import json
    import hashlib
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT state,token FROM combichem3d_crem_selection WHERE id=1').fetchone() != ('building', token):
            raise RuntimeError('CReM candidate pool publication has no matching claim')
        settings = json.loads(conn.execute('SELECT settings FROM combichem3d_run WHERE id=1').fetchone()[0])
        if len(candidates) > settings['target-count'] * settings['crem-selection']['pool_multiplier']:
            raise ValueError('CReM 2D pool exceeds its frozen limit')
        parents = dict(conn.execute('SELECT id,plan FROM combichem3d_pose WHERE generated=0'))
        raw_plans = {pid:json.loads(raw) for pid,raw in parents.items()}
        plans = {pid:dict(raw, operations=[], order=[]) for pid,raw in raw_plans.items()}
        excluded = {r[0] for r in conn.execute('SELECT smiles FROM combichem3d_excluded')}
        excluded.update(r[0] for r in conn.execute('SELECT c.smiles FROM compound c JOIN combichem3d_pose p '
                                                  'ON p.compound_id=c.id WHERE p.generated=0'))
        records, seen = [], set()
        signature = hashlib.sha256()
        for row in candidates:
            pid, smiles = row['parent_pose'], row['smiles']
            if pid not in plans or smiles in seen or smiles in excluded:
                raise ValueError('Invalid parent or duplicate CReM pool identity')
            if not row['fingerprint'] or not all(math.isfinite(row[key]) for key in ('qed','sa')):
                raise ValueError('Invalid CReM candidate fingerprint/quality')
            seen.add(smiles)
            operation = row['operation']
            original = raw_plans[pid]['operations'][operation['source_ordinal']]
            if {k:v for k,v in operation.items() if k!='source_ordinal'} != original:
                raise ValueError('CReM pool changed a frozen operation')
            index = len(plans[pid]['operations'])
            plans[pid]['operations'].append(operation)
            records.append((pid,index,smiles,row['fingerprint'],row['ro5'],row['qed'],row['sa'],row['anchor_key']))
            signature.update(json.dumps([pid,smiles,operation],sort_keys=True).encode()+b'\n')
        conn.executemany('INSERT INTO combichem3d_crem_candidate '
            '(parent_pose,operation_index,smiles,fingerprint,ro5,qed,sa,anchor_key) VALUES (?,?,?,?,?,?,?,?)', records)
        for pid, plan in plans.items():
            n = len(plan['operations'])
            conn.execute('INSERT INTO combichem3d_crem_parent(parent_pose,raw_plan,pool_count,remaining) VALUES (?,?,?,?)',
                         (pid,parents[pid],n,n))
            conn.execute('UPDATE combichem3d_pose SET plan=?,total=?,allocated=\'0\',plan_state=? WHERE id=?',
                         (json.dumps(plan),str(n),Growth.READY if n else Growth.DONE,pid))
        report = dict(policy=settings['crem-selection'],pool_count=len(records),pool_sha256=signature.hexdigest(),
                      parent_counts={pid:len(plan['operations']) for pid,plan in plans.items()})
        conn.execute("UPDATE combichem3d_crem_selection SET state='ready',owner=NULL,token=NULL,report=? WHERE id=1",
                     (json.dumps(report,sort_keys=True),))
        return report


def growth_crem_selection_input(path, job, anchor_count):
    with growth_connection(path) as conn:
        if conn.execute('SELECT state,token FROM combichem3d_crem_selection WHERE id=1').fetchone() != ('selecting',job['token']):
            raise RuntimeError('CReM diversity selection claim changed')
        rows = conn.execute("SELECT id,fingerprint FROM combichem3d_crem_candidate WHERE parent_pose=? AND state='pending' "
                            'ORDER BY ro5,qed DESC,sa,smiles', (job['parent_pose'],)).fetchall()
        anchors = [r[0] for r in conn.execute('SELECT fingerprint FROM ('
            'SELECT fingerprint,anchor_key FROM combichem3d_crem_candidate WHERE accepted=1 UNION ALL '
            "SELECT fingerprint,anchor_key FROM combichem3d_crem_candidate WHERE state='selected') "
            'ORDER BY anchor_key LIMIT ?', (anchor_count,))]
    return [dict(id=cid,fingerprint=fp) for cid,fp in rows], anchors


@_growth_retry_locked
def growth_crem_publish_selection(path, job, picked):
    import json
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT state,token FROM combichem3d_crem_selection WHERE id=1').fetchone() != ('selecting',job['token']):
            raise RuntimeError('CReM selection publication has no matching claim')
        if len(picked) != job['count'] or len(set(picked)) != len(picked):
            raise ValueError('CReM selection returned an incomplete/duplicate batch')
        parent = job['parent_pose']
        row = conn.execute('SELECT plan,allocated FROM combichem3d_pose WHERE id=?', (parent,)).fetchone()
        plan, start = json.loads(row[0]), int(row[1])
        a,r,q = conn.execute('SELECT accepted,reserved,quota FROM combichem3d_crem_parent WHERE parent_pose=?', (parent,)).fetchone()
        if a+r+len(picked)>q or len(plan['order'])!=start:
            raise RuntimeError('CReM selection exceeds the frozen ordinal range or parent quota')
        for offset, cid in enumerate(picked):
            candidate = conn.execute('SELECT parent_pose,state,operation_index FROM combichem3d_crem_candidate WHERE id=?',(cid,)).fetchone()
            if candidate is None or candidate[:2] != (parent,'pending'):
                raise ValueError('Foreign or previously selected CReM candidate')
            plan['order'].append(candidate[2])
            conn.execute("UPDATE combichem3d_crem_candidate SET state='selected',ordinal=? WHERE id=?",(start+offset,cid))
        end = start+len(picked)
        conn.execute('UPDATE combichem3d_pose SET plan=?,allocated=? WHERE id=?',(json.dumps(plan),str(end),parent))
        conn.execute('UPDATE combichem3d_crem_parent SET reserved=reserved+?,remaining=remaining-? WHERE parent_pose=?',
                     (len(picked),len(picked),parent))
        conn.execute('INSERT INTO combichem3d_batch(parent_pose,iteration,start,stop,cursor,state,owner) VALUES (?,?,?,?,?,?,NULL)',
                     (parent,job['iteration'],str(start),str(end),str(start),Growth.PENDING))
        conn.execute("UPDATE combichem3d_crem_selection SET state='ready',owner=NULL,token=NULL WHERE id=1")


@_growth_retry_locked
def growth_claim(path, iteration, batch_size, owner):
    """Allocate bounded ordinal ranges atomically; never materialize a product."""
    import json
    with growth_connection(path) as conn:
        run = conn.execute('SELECT stop_reason,deadline,settings FROM combichem3d_run WHERE id=1').fetchone()
        selection_settings = json.loads(run[2])
        if selection_settings.get('crem-selection'):
            conn.execute('BEGIN IMMEDIATE')
            if _growth_stop(conn):
                return None
            return _growth_crem_claim(conn, iteration, batch_size, owner, selection_settings)
        if not run[0] and time.time() < run[1]:
            active = conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                                  (iteration,Growth.RUNNING)).fetchone()
            active = active or conn.execute('SELECT 1 FROM combichem3d_cycle WHERE iteration=? AND state=? LIMIT 1',
                                             (iteration,Growth.RUNNING)).fetchone()
            active = active or conn.execute('SELECT 1 FROM combichem3d_pose WHERE '
                '(iteration=? AND input_state=?) OR (iteration=? AND plan_state=?) LIMIT 1',
                (iteration,Growth.RUNNING,iteration-1,Growth.RUNNING)).fetchone()
            if active:
                ready = conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                                     (iteration,Growth.PENDING)).fetchone()
                ready = ready or conn.execute('SELECT 1 FROM combichem3d_pose WHERE '
                    '(iteration=? AND input_state=?) OR (iteration=? AND plan_state=?) OR '
                    '(iteration=? AND plan_state=? AND allocated!=total) LIMIT 1',
                    (iteration,Growth.PENDING,iteration-1,Growth.PENDING,
                     iteration-1,Growth.READY)).fetchone()
                if not ready:
                    # A stale observation only causes one harmless wait. Actual
                    # allocation/completion decisions remain atomic below.
                    return dict(kind='wait')
        conn.execute('BEGIN IMMEDIATE')
        if _growth_stop(conn):
            return None
        settings=json.loads(conn.execute('SELECT settings FROM combichem3d_run WHERE id=1').fetchone()[0])
        if settings.get('generation-backend')=='crem' and iteration>1:
            if not _growth_select_crem_parents(conn,iteration,settings):
                return dict(kind='wait')
            if _growth_stop(conn):
                return None
        if settings.get('growth-mode')=='frame-cycles' and iteration>0:
            cycle=conn.execute('SELECT state FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone()
            if not cycle:
                unfinished=conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state!=? LIMIT 1',
                                        (iteration-1,Growth.DONE)).fetchone()
                prior=conn.execute('SELECT p.plan_state FROM combichem3d_cycle c JOIN combichem3d_pose p '
                                   'ON p.id=c.frame_pose WHERE c.iteration=?',(iteration-1,)).fetchone()
                if unfinished or not prior or prior[0]!=Growth.DONE:
                    return dict(kind='wait')
                conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,NULL,?,NULL)',(iteration,Growth.PENDING,'{}'))
                cycle=(Growth.PENDING,)
            if cycle[0]==Growth.PENDING:
                conn.execute('UPDATE combichem3d_cycle SET state=?,owner=? WHERE iteration=?',(Growth.RUNNING,owner,iteration))
                return dict(kind='frame',iteration=iteration)
            if cycle[0]==Growth.RUNNING:
                return dict(kind='wait')
        row = conn.execute('SELECT id FROM combichem3d_pose WHERE iteration=? AND input_state=? ORDER BY id LIMIT 1',
                           (iteration,Growth.PENDING)).fetchone()
        if row:
            conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE id=?', (Growth.RUNNING,row[0]))
            return dict(kind='input',parent_pose=row[0])
        row = conn.execute('SELECT id,parent_pose,cursor,stop FROM combichem3d_batch WHERE iteration=? AND state=? ORDER BY id LIMIT 1',
                           (iteration,Growth.PENDING)).fetchone()
        if row:
            conn.execute('UPDATE combichem3d_batch SET state=?,owner=? WHERE id=?', (Growth.RUNNING,owner,row[0]))
            return dict(kind='batch',id=row[0],parent_pose=row[1],cursor=row[2],stop=row[3])
        # SQLite text integers avoid 64-bit overflow for large N^m spaces.
        for row in conn.execute('SELECT id,allocated,total FROM combichem3d_pose WHERE iteration=? AND plan_state=? AND allocated!=total ORDER BY id',
                                (iteration-1,Growth.READY)):
            start,total = int(row[1]),int(row[2])
            if start < total:
                end = min(start+batch_size,total)
                conn.execute('UPDATE combichem3d_pose SET allocated=? WHERE id=?', (str(end),row[0]))
                cursor = conn.execute('INSERT INTO combichem3d_batch(parent_pose,iteration,start,stop,cursor,state,owner) VALUES (?,?,?,?,?,?,?)',
                                     (row[0],iteration,str(start),str(end),str(start),Growth.RUNNING,owner))
                return dict(kind='batch',id=cursor.lastrowid,parent_pose=row[0],cursor=str(start),stop=str(end))
        row = conn.execute('SELECT id FROM combichem3d_pose WHERE iteration=? AND plan_state=? ORDER BY id LIMIT 1',
                           (iteration-1,Growth.PENDING)).fetchone()
        if row:
            conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?', (Growth.RUNNING,row[0]))
            return dict(kind='plan',parent_pose=row[0])
        active = conn.execute('SELECT 1 FROM combichem3d_pose WHERE '
                              '(iteration=? AND input_state=?) OR (iteration=? AND plan_state=?) LIMIT 1',
                              (iteration,Growth.RUNNING,iteration-1,Growth.RUNNING)).fetchone()
        active = active or conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                                        (iteration,Growth.RUNNING)).fetchone()
        return dict(kind='wait') if active else None


def _growth_select_crem_parents(conn, iteration, settings):
    """Freeze previous-cycle QED parents atomically, once all upstream work ends."""
    import json
    if conn.execute('SELECT 1 FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone():
        return True
    if conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state!=? LIMIT 1',
                    (iteration-1,Growth.DONE)).fetchone():
        return False
    if conn.execute('SELECT 1 FROM combichem3d_pose WHERE (iteration=? AND plan_state!=?) '
                    'OR (iteration=? AND input_state!=?) LIMIT 1',
                    (iteration-2,Growth.DONE,iteration-1,Growth.DONE)).fetchone():
        return False
    ranked=conn.execute(
        'SELECT p.id,p.compound_id FROM combichem3d_pose p WHERE p.id IN '
        '(SELECT MIN(id) FROM combichem3d_pose WHERE iteration=? AND generated=1 '
        'AND output_passed=1 GROUP BY compound_id) '
        'ORDER BY json_extract(p.properties,?) DESC,p.compound_id,p.id LIMIT ?',
        (iteration-1,'$.'+settings['elite-rank-by'],settings['elite-count'])).fetchall()
    # Keep every structure and score. Only selected parents receive new plans.
    conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE iteration=?',(Growth.DONE,iteration-1))
    conn.executemany('UPDATE combichem3d_pose SET plan_state=? WHERE id=?',[(Growth.PENDING,row[0]) for row in ranked])
    report=dict(kind='fixed_frame_parent_selection',source_iteration=iteration-1,
                rank_by=settings['elite-rank-by'],selected_pose_ids=[row[0] for row in ranked],
                selected_compound_ids=[row[1] for row in ranked])
    conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,NULL,?,NULL)',
                 (iteration,Growth.READY,json.dumps(report)))
    if not ranked:
        conn.execute('UPDATE combichem3d_run SET stop_reason=? WHERE id=1',('crem_search_exhausted',))
    return True


def growth_parent(path, pose_id):
    import json
    with growth_connection(path) as conn:
        row = conn.execute('SELECT molblock,history,plan,compound_id FROM combichem3d_pose WHERE id=?', (pose_id,)).fetchone()
        probes = {uid:json.loads(report) for uid,report in conn.execute(
            'SELECT site,report FROM combichem3d_probe WHERE parent_pose=?', (pose_id,))}
    return dict(id=pose_id,compound_id=row[3],molblock=row[0],history=json.loads(row[1]),plan=json.loads(row[2]) if row[2] else None,probes=probes)


def growth_save_probe(path, pose_id, uid, report):
    growth_save_probes(path, pose_id, [(uid, report)])


@_growth_retry_locked
def growth_save_probes(path, pose_id, reports):
    """Persist a bounded probe journal in one transaction; replay is idempotent."""
    import json
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        if not conn.execute('SELECT 1 FROM combichem3d_pose WHERE id=?', (pose_id,)).fetchone():
            raise ValueError('Probe buffer does not match a saved parent')
        grouped = {}
        for uid, report in reports:
            grouped.setdefault(uid, []).append(report)
        for uid, updates in grouped.items():
            row = conn.execute('SELECT report FROM combichem3d_probe WHERE parent_pose=? AND site=?',
                               (pose_id,uid)).fetchone()
            old = json.loads(row[0]) if row else None
            # A replay after commit must not restore earlier probe decisions or
            # duplicate their history. Each journal transaction commits atomically.
            if old is not None and {k:v for k,v in old.items() if k!='previous_reports'} == {
                    k:v for k,v in updates[-1].items() if k!='previous_reports'}:
                continue
            for report in updates:
                if old is not None and old != report:
                    prior = dict(old)
                    previous = prior.pop('previous_reports', [])
                    report = dict(report, previous_reports=previous+[prior])
                old = report
            conn.execute('INSERT OR REPLACE INTO combichem3d_probe VALUES (?,?,?)',
                         (pose_id,uid,json.dumps(old)))


@_growth_retry_locked
def growth_save_input(path, pose_id, properties, passed, baseline, prune=False, pose_data=None):
    import json
    with growth_connection(path) as conn:
        settings=json.loads(conn.execute('SELECT settings FROM combichem3d_run WHERE id=1').fetchone()[0])
        if settings.get('growth-mode') in ('frame-cycles','fixed-frame'):
            passed=False
            prune=False
        conn.execute('UPDATE combichem3d_pose SET properties=?,output_passed=?,input_state=? WHERE id=?',
                     (json.dumps(properties),int(passed),Growth.DONE,pose_id))
        if prune:
            conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?',(Growth.DONE,pose_id))
        if pose_data:
            conn.execute('UPDATE combichem3d_pose SET molblock=?,history=? WHERE id=?',
                         (pose_data['molblock'],json.dumps(pose_data['history']),pose_id))
        conn.execute('INSERT OR REPLACE INTO combichem3d_probe VALUES (?,?,?)',
                     (pose_id,'__baseline__',json.dumps(baseline)))


@_growth_retry_locked
def growth_save_plan(path, pose_id, plan, probes):
    import json
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        for uid, report in probes:
            conn.execute('INSERT INTO combichem3d_probe VALUES (?,?,?) ON CONFLICT(parent_pose,site) DO NOTHING',
                         (pose_id,uid,json.dumps(report)))
        conn.execute('UPDATE combichem3d_pose SET plan=?,total=?,plan_state=? WHERE id=?',
                     (json.dumps(plan),str(plan['total']),Growth.READY if plan['total'] else Growth.DONE,pose_id))


def growth_save_attempt(path, batch, ordinal, report, payload=None):
    return growth_save_attempts(path, batch, [(ordinal, report, payload)])[0]


@_growth_retry_locked
def growth_save_attempts(path, batch, records, *, finish=False):
    """Commit a worker's bounded result buffer atomically and idempotently."""
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT parent_pose,start,stop FROM combichem3d_batch WHERE id=?',
                           (batch['id'],)).fetchone()
        if row is None or row[0] != batch['parent_pose']:
            raise ValueError('Result buffer does not match its saved batch')
        if any(not int(row[1]) <= ordinal < int(row[2]) for ordinal, _, _ in records):
            raise ValueError('Result buffer ordinal is outside its saved batch')
        result = [_growth_save_attempt(conn, batch, ordinal, report, payload)
                  for ordinal, report, payload in records]
        if finish:
            _growth_finish_batch(conn, batch)
        return result


def _growth_candidate_identity_matches(expected, actual):
    """Allow 3D assignment of unspecified stereo, preserving the frozen graph.

    Known atom/bond stereo must survive. Removing only stereo for the graph
    comparison retains isotopes, charges and bond orders.
    """
    if expected == actual:
        return True
    from rdkit import Chem
    candidate, result = Chem.MolFromSmiles(expected), Chem.MolFromSmiles(actual)
    if candidate is None or result is None:
        return False
    graphs = []
    for mol in (candidate, result):
        graph = Chem.Mol(mol)
        Chem.RemoveStereochemistry(graph)
        graphs.append(Chem.MolToSmiles(graph, canonical=True, isomericSmiles=True))
    return graphs[0] == graphs[1] and result.HasSubstructMatch(candidate, useChirality=True)


def _growth_save_attempt(conn, batch, ordinal, report, payload):
    import json
    if conn.execute('SELECT 1 FROM combichem3d_attempt WHERE parent_pose=? AND ordinal=?',
                    (batch['parent_pose'],str(ordinal))).fetchone():
        return
    selection = conn.execute("SELECT 1 FROM sqlite_master WHERE name='combichem3d_crem_selection'").fetchone()
    before_unique = conn.execute('SELECT unique_count FROM combichem3d_run WHERE id=1').fetchone()[0] if selection else None
    if selection:
        candidate = conn.execute('SELECT smiles,state FROM combichem3d_crem_candidate WHERE parent_pose=? AND ordinal=?',
                                 (batch['parent_pose'], ordinal)).fetchone()
        if candidate is None or candidate[1] != 'selected':
            raise RuntimeError('CReM result has no matching reserved candidate')
        if payload and not _growth_candidate_identity_matches(candidate[0], payload['smiles']):
            raise RuntimeError('CReM result identity differs from the frozen 2D candidate')
        parent = conn.execute('SELECT accepted,reserved,quota FROM combichem3d_crem_parent WHERE parent_pose=?',
                              (batch['parent_pose'],)).fetchone()
        if parent[1] < 1 or parent[0] + parent[1] > parent[2]:
            raise RuntimeError('CReM parent reservation/quota is inconsistent')
    if payload and payload.get('output_passed'):
        settings,count=conn.execute('SELECT settings,unique_count FROM combichem3d_run WHERE id=1').fetchone()
        settings=json.loads(settings)
        known=conn.execute('SELECT 1 FROM compound c WHERE c.smiles=? AND '
                           '(EXISTS (SELECT 1 FROM combichem3d_unique u WHERE u.compound_id=c.id) OR '
                           'EXISTS (SELECT 1 FROM combichem3d_pose p WHERE p.compound_id=c.id AND p.generated=0))',
                           (payload['smiles'],)).fetchone()
        if settings['stop-mode']=='target' and count>=settings['target-count'] and not known:
            # Preserve acquired geometry/history, but do not admit a new
            # output identity beyond the limit when workers finish together.
            payload=dict(payload,output_passed=False)
            report=dict(report,output_passed=False,target_count_limited=True,
                        filter_rejections=list(report.get('filter_rejections',[]))+['target_count_limit'])
    pose_id = _growth_insert_pose(conn,payload,batch['parent_pose']) if payload else None
    failed = report['status'] != 'PASS'
    conn.execute('INSERT INTO combichem3d_attempt VALUES (?,?,?,?,?,?,?,?)',
                 (batch['parent_pose'],str(ordinal),report['iteration'],report['status'],json.dumps(report),
                  report.get('failed_stage','pose_search') if failed else None,
                  report['reason'] if failed else None,pose_id))
    conn.execute('UPDATE combichem3d_batch SET cursor=? WHERE id=?', (str(ordinal+1),batch['id']))
    conn.execute('UPDATE combichem3d_run SET attempted=attempted+1 WHERE id=1')
    if selection:
        accepted = conn.execute('SELECT unique_count FROM combichem3d_run WHERE id=1').fetchone()[0] - before_unique
        conn.execute("UPDATE combichem3d_crem_candidate SET state='done',accepted=? WHERE parent_pose=? AND ordinal=?",
                     (accepted, batch['parent_pose'], ordinal))
        conn.execute('UPDATE combichem3d_crem_parent SET accepted=accepted+?,reserved=reserved-1 WHERE parent_pose=?',
                     (accepted, batch['parent_pose']))
    _growth_stop(conn)
    return report


@_growth_retry_locked
def growth_finish_batch(path, batch):
    with growth_connection(path) as conn:
        _growth_finish_batch(conn, batch)


def _growth_finish_batch(conn, batch):
    conn.execute('UPDATE combichem3d_batch SET state=? WHERE id=? AND cursor=stop', (Growth.DONE,batch['id']))
    row = conn.execute('SELECT allocated,total FROM combichem3d_pose WHERE id=?', (batch['parent_pose'],)).fetchone()
    if int(row[0]) >= int(row[1]) and not conn.execute(
            'SELECT 1 FROM combichem3d_batch WHERE parent_pose=? AND state!=? LIMIT 1',
            (batch['parent_pose'],Growth.DONE)).fetchone():
        conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?', (Growth.DONE,batch['parent_pose']))


def growth_verify_batch_commit(path, batch, next_cursor):
    """Verify a writer acknowledgement lost after commit and journal removal."""
    with growth_connection(path) as conn:
        row = conn.execute('SELECT parent_pose,start,stop,cursor,state FROM combichem3d_batch WHERE id=?',
                           (batch['id'],)).fetchone()
        if (row is None or row[0] != batch['parent_pose'] or row[2] != batch['stop']
                or not int(row[1]) <= next_cursor <= int(row[2]) or int(row[3]) < next_cursor
                or (next_cursor == int(row[2]) and row[4] != Growth.DONE)):
            raise RuntimeError('Batch result acknowledgement has no matching committed cursor/state')


@_growth_retry_locked
def growth_end_session(path, reason):
    with growth_connection(path) as conn:
        conn.execute('UPDATE combichem3d_run SET elapsed=elapsed+MAX(0,?-started),started=NULL,'
                     'stop_reason=COALESCE(stop_reason,?) WHERE id=1 AND started IS NOT NULL', (time.time(),reason))


def growth_rows(path, table, after=0, limit=256):
    """Bounded export cursor; table names are an explicit internal allowlist."""
    if table not in {'combichem3d_pose','combichem3d_probe','combichem3d_attempt','combichem3d_batch','combichem3d_event','combichem3d_cycle','compound'}:
        raise ValueError('Unknown pose-growth export table')
    with growth_connection(path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(f'SELECT rowid AS export_rowid,* FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?',
                                                  (after,limit))]


@_growth_retry_locked
def growth_log_event(path, kind, report):
    import json
    with growth_connection(path) as conn:
        conn.execute('INSERT INTO combichem3d_event(created,kind,report) VALUES (?,?,?)',
                     (time.time(),kind,json.dumps(report)))


def growth_run_info(path):
    import json
    with growth_connection(path) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute('SELECT * FROM combichem3d_run WHERE id=1').fetchone())
        row['settings'] = json.loads(row['settings'])
        row['statuses'] = dict(conn.execute('SELECT status,count(*) FROM combichem3d_attempt GROUP BY status'))
        row['pose_count'] = conn.execute('SELECT count(*) FROM combichem3d_pose').fetchone()[0]
        row['probe_statuses'] = {}
        for (body,) in conn.execute('SELECT report FROM combichem3d_probe WHERE site!="__baseline__"'):
            status = json.loads(body)['status']
            row['probe_statuses'][status] = row['probe_statuses'].get(status,0)+1
        row['planned_combinations'] = str(sum(int(x[0]) for x in conn.execute('SELECT total FROM combichem3d_pose')))
        row['pending_plans'] = conn.execute('SELECT count(*) FROM combichem3d_pose WHERE iteration<? AND '
                                            '(plan_state IN (?,?) OR (plan_state=? AND allocated!=total))',
                                            (row['settings']['max-iteration'],Growth.PENDING,Growth.RUNNING,Growth.READY)).fetchone()[0]
    return row


def growth_output_compounds(path, iteration=None):
    """Stream distinct generated output identities in cycle/compound-ID order."""
    with growth_connection(path) as conn:
        conn.row_factory=sqlite3.Row
        for row in conn.execute(
            'SELECT p.iteration,p.compound_id,c.smiles FROM combichem3d_pose p '
            'JOIN compound c ON c.id=p.compound_id WHERE p.generated=1 AND p.output_passed=1 '
            'AND (? IS NULL OR p.iteration=?) GROUP BY p.iteration,p.compound_id '
            'ORDER BY p.iteration,p.compound_id',(iteration,iteration)):
            yield dict(row)


def growth_compound_rows(path, after=0, limit=256):
    with growth_connection(path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            'SELECT c.id,c.name,c.smiles,MIN(p.iteration) AS first_iteration,'
            'GROUP_CONCAT(DISTINCT p.iteration) AS iterations,COUNT(*) AS pose_count,'
            '(SELECT properties FROM combichem3d_pose q WHERE q.compound_id=c.id AND q.output_passed=1 ORDER BY q.id LIMIT 1) AS properties '
            'FROM compound c JOIN combichem3d_pose p ON p.compound_id=c.id '
            'WHERE c.id>? AND p.output_passed=1 GROUP BY c.id ORDER BY c.id LIMIT ?', (after,limit))]


def growth_structure_rows(path, iteration, after=0, limit=256, results=False, frames_only=False):
    """Bounded structure inventory; results are valid saved generated poses."""
    with growth_connection(path) as conn:
        conn.row_factory=sqlite3.Row
        history='NULL' if results else 'p.history'
        return [dict(r) for r in conn.execute(
            f'SELECT p.id AS pose_id,p.compound_id,p.parent_pose,p.output_passed,p.plan_state,'
            f'{history} AS history,c.smiles FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
            'WHERE p.iteration=? AND p.id>? AND (?=0 OR p.generated=1) AND (?=0 OR p.generated=0) ORDER BY p.id LIMIT ?',
            (iteration,after,int(results),int(frames_only),limit))]


def growth_cycle_output_poses(path, iteration):
    """Stream only generated, output-passing poses from the requested cycle."""
    with growth_connection(path) as conn:
        conn.row_factory = sqlite3.Row
        for row in conn.execute(
            'SELECT * FROM combichem3d_pose WHERE iteration=? AND generated=1 '
            'AND output_passed=1 ORDER BY id', (iteration,)):
            yield dict(row)


def growth_iteration_counts(path, iteration, source_iteration=None, frames_only=False):
    with growth_connection(path) as conn:
        statuses=dict(conn.execute('SELECT status,count(*) FROM combichem3d_attempt WHERE iteration=? GROUP BY status',(iteration,)))
        poses,unique=conn.execute('SELECT count(*),count(DISTINCT compound_id) FROM combichem3d_pose '
                                 'WHERE iteration=? AND generated=1 AND output_passed=1',(iteration,)).fetchone()
        frames=conn.execute('SELECT count(*) FROM combichem3d_pose WHERE iteration=? AND (?=0 OR generated=0)',
                            (iteration-1 if source_iteration is None else source_iteration,int(frames_only))).fetchone()[0]
    return dict(iteration=iteration,frames=frames,attempted=sum(statuses.values()),statuses=statuses,
                passed_poses=poses,passed_unique=unique)


def growth_elite_rows(path, iteration, count, rank_by):
    import json
    if rank_by not in ('qed','similarity'):
        raise ValueError('An explicit supported elite-rank-by is required before selecting elites')
    with growth_connection(path) as conn:
        conn.row_factory=sqlite3.Row
        records=[dict(r) for r in conn.execute(
            'SELECT p.*,c.smiles FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
            'WHERE p.id IN (SELECT MIN(id) FROM combichem3d_pose WHERE iteration=? AND generated=1 '
            'AND output_passed=1 GROUP BY compound_id) '
            'ORDER BY json_extract(p.properties,?) DESC,p.compound_id,p.id LIMIT ?',
            (iteration,'$.'+rank_by,count))]
        for row in records:
            row['history']=json.loads(row['history']);row['properties']=json.loads(row['properties'])
        return records


def growth_cycle_info(path, iteration):
    import json
    with growth_connection(path) as conn:
        row=conn.execute('SELECT report FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone()
        return json.loads(row[0]) if row else {}


@_growth_retry_locked
def growth_cycle_checkpoint(path, iteration, report):
    import json
    with growth_connection(path) as conn:
        conn.execute('UPDATE combichem3d_cycle SET report=? WHERE iteration=?',(json.dumps(report),iteration))


@_growth_retry_locked
def growth_save_cycle_frame(path, iteration, payload, report, probes):
    import json
    with growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT frame_pose FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone()
        if row[0] is not None:return row[0]
        pose=_growth_insert_pose(conn,payload,report['template_pose'],generated=False)
        conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE id=?',(Growth.DONE,pose))
        for uid,value in probes.items():
            conn.execute('INSERT INTO combichem3d_probe VALUES (?,?,?)',(pose,uid,json.dumps(value)))
        conn.execute('UPDATE combichem3d_cycle SET state=?,frame_pose=?,report=?,owner=NULL WHERE iteration=?',
                     (Growth.READY,pose,json.dumps(report),iteration))
        return pose


def growth_previous_frame(path, iteration):
    with growth_connection(path) as conn:
        row=conn.execute('SELECT frame_pose FROM combichem3d_cycle WHERE iteration=?',(iteration-1,)).fetchone()
    if not row or row[0] is None:raise ValueError('Previous cycle frame is not ready')
    return growth_parent(path,row[0])


def growth_analysis_snapshot(path):
    """Read-only consistent snapshot for the final human-readable log appendix."""
    import json
    conn=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
    conn.row_factory=sqlite3.Row
    try:
        conn.execute('BEGIN')
        run=dict(conn.execute('SELECT * FROM combichem3d_run WHERE id=1').fetchone())
        run['settings']=json.loads(run['settings'])
        frames=[dict(r) for r in conn.execute(
            'SELECT p.*,c.smiles FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
            'WHERE p.generated=0 ORDER BY p.id')]
        cycles=[dict(r) for r in conn.execute('SELECT * FROM combichem3d_cycle ORDER BY iteration')]
        probes=[dict(r) for r in conn.execute('SELECT * FROM combichem3d_probe WHERE site!="__baseline__"')]
        counts=[dict(r) for r in conn.execute(
            'SELECT iteration,status,count(*) AS n FROM combichem3d_attempt GROUP BY iteration,status')]
        optimization=[dict(r) for r in conn.execute(
            "SELECT iteration,SUM(CASE WHEN json_type(report,'$.optimization_counts') IS NOT NULL THEN 1 ELSE 0 END) AS recorded,"
            "SUM(COALESCE(json_extract(report,'$.optimization_counts.converged'),0)) AS converged,"
            "SUM(COALESCE(json_extract(report,'$.optimization_counts.iteration_limit'),0)) AS iteration_limit,"
            "SUM(CASE WHEN status='PASS' AND json_extract(report,'$.optimization.converged')=0 THEN 1 ELSE 0 END) AS passed_unconverged "
            'FROM combichem3d_attempt GROUP BY iteration')]
        properties=[dict(r) for r in conn.execute(
            "SELECT iteration,count(*) AS n,count(DISTINCT compound_id) AS unique_count,MIN(json_extract(properties,'$.mw')) AS mw_min,"
            "MAX(json_extract(properties,'$.mw')) AS mw_max,MIN(json_extract(properties,'$.qed')) AS qed_min,"
            "MAX(json_extract(properties,'$.qed')) AS qed_max,MIN(json_extract(properties,'$.clogp')) AS clogp_min,"
            "MAX(json_extract(properties,'$.clogp')) AS clogp_max FROM combichem3d_pose "
            'WHERE generated=1 AND output_passed=1 GROUP BY iteration')]
        errors=[dict(r) for r in conn.execute(
            "SELECT a.iteration,e.value AS error,count(DISTINCT a.rowid) AS n FROM combichem3d_attempt a,"
            "json_each(a.report,'$.errors') e WHERE a.status='UNRESOLVED' GROUP BY a.iteration,e.value")]
        expansion=[dict(r) for r in conn.execute(
            "SELECT iteration,json_extract(report,'$.expanded_site_count') AS expanded_sites,status,count(*) AS n "
            "FROM combichem3d_attempt WHERE json_type(report,'$.expanded_site_count') IS NOT NULL "
            'GROUP BY iteration,expanded_sites,status ORDER BY iteration,expanded_sites,status')]
        for frame in frames:
            frame['history']=json.loads(frame['history'])
        for row in cycles+probes:
            row['report']=json.loads(row['report'])
        frame_iterations = {frame['id']: frame['iteration'] for frame in frames}
        worker_errors = [row for row in probes if row['site'].startswith('__worker_error__:')]
        probes = [row for row in probes if not row['site'].startswith('__worker_error__:')]
        for row in worker_errors:
            reason = row['report'].get('reason', 'worker failure').strip().splitlines()
            errors.append(dict(iteration=frame_iterations.get(row['parent_pose'], 0) + 1,
                               error=row['site'] + ' ' + (reason[-1] if reason else 'worker failure'), n=1))
        return dict(run=run,frames=frames,cycles=cycles,probes=probes,counts=counts,
                    optimization=optimization,properties=properties,errors=errors,expansion=expansion)
    finally:
        conn.close()


def status_rows(conn):
    """Return aggregates using the caller-owned connection and transaction."""
    rows = conn.execute(
        """
        SELECT iteration, state, COUNT(*)
        FROM compound
        GROUP BY iteration, state
        ORDER BY iteration, state
        """
    ).fetchall()
    scores = conn.execute(
        """
        SELECT iteration,
               COUNT(docking_score), COUNT(prime_gbsa_score), COUNT(fep_score), COUNT(amber_gbsa_score),
               COUNT(synthetic_feasibility), SUM(synthetic_feasibility),
               MIN(docking_score), MIN(prime_gbsa_score), MIN(fep_score), MIN(amber_gbsa_score),
               COUNT(md_gbsa_score), MIN(md_gbsa_score)
        FROM compound
        GROUP BY iteration
        ORDER BY iteration
        """
    ).fetchall()
    return rows, scores


def open_sqlite(path):
    """Open SQLite for concurrent stage workers."""
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        # Concurrent first connections can race the rollback-to-WAL change;
        # SQLite may return BUSY here without invoking its busy handler.
        deadline = time.monotonic() + 30
        while True:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                if (getattr(exc, 'sqlite_errorcode', 0) & 255 not in
                        {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
                        or time.monotonic() >= deadline):
                    raise
                time.sleep(0.05)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
    except BaseException:
        conn.close()
        raise



def create_sqlite_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS compound (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            smiles TEXT NOT NULL,
            iteration INTEGER NOT NULL DEFAULT 0,
            dG_exp REAL,
            docking_score REAL,
            prime_gbsa_score REAL,
            amber_gbsa_score REAL,
            fep_score REAL,
            sa_score REAL,
            synthetic_feasibility INTEGER
                CHECK (synthetic_feasibility IN (0, 1)),
            state TEXT NOT NULL DEFAULT 'generated',
            failed_stage TEXT,
            failure_message TEXT,
            similar_to INTEGER REFERENCES compound(id),
            similarity REAL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            modified_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_compound_iteration "
        "ON compound(iteration)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_compound_similar_to "
        "ON compound(similar_to)"
    )
    from graft.database import ensure_rdkit_descriptor_columns, ensure_druglike_selection_ownership
    ensure_rdkit_descriptor_columns(conn)
    ensure_druglike_selection_ownership(conn)
    from graft.database import ensure_md_gbsa_schema
    ensure_md_gbsa_schema(conn)



def ensure_schema_columns(conn: sqlite3.Connection) -> None:
    """Upgrade an existing project DB in place to the single-state model.

    New code uses only ``state`` plus optional ``failed_stage`` / ``failure_message``.
    Legacy per-stage status columns are intentionally left in existing databases but
    are no longer read or written by the modular workers.
    """
    cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(compound)")
    }
    state_added = "state" not in cols

    additions = {
        "amber_gbsa_score": "REAL",
        "prime_gbsa_score": "REAL",
        "fep_score": "REAL",
        "sa_score": "REAL",
        "synthetic_feasibility": "INTEGER CHECK (synthetic_feasibility IN (0, 1))",
        "state": "TEXT NOT NULL DEFAULT 'generated'",
        "failed_stage": "TEXT",
        "failure_message": "TEXT",
    }

    for name, sql_type in additions.items():
        if name not in cols:
            conn.execute(
                f"ALTER TABLE compound ADD COLUMN {name} {sql_type}"
            )

    from graft.database import ensure_rdkit_descriptor_columns, ensure_druglike_selection_ownership
    ensure_rdkit_descriptor_columns(conn)
    ensure_druglike_selection_ownership(conn)
    from graft.database import ensure_md_gbsa_schema
    ensure_md_gbsa_schema(conn)

    # Refresh columns after migration so legacy status columns can be used once
    # to infer the new single state.
    cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(compound)")
    }

    # Infer states only while adding the single-state column. Re-running
    # project setup must not overwrite active or terminal worker states.
    if state_added:
        conn.execute(
            "UPDATE compound SET state='reference' WHERE iteration=0"
        )
        conn.execute(
            "UPDATE compound SET state='fep_done' "
            "WHERE iteration>0 AND fep_score IS NOT NULL"
        )
        conn.execute(
            "UPDATE compound SET state='prime_gbsa_done' "
            "WHERE iteration>0 AND fep_score IS NULL "
            "AND prime_gbsa_score IS NOT NULL"
        )
        conn.execute(
            "UPDATE compound SET state='docked' "
            "WHERE iteration>0 AND prime_gbsa_score IS NULL "
            "AND docking_score IS NOT NULL"
        )

        # One-time best-effort migration from the old multi-status model.
        if "docking_status" in cols:
            conn.execute(
                "UPDATE compound SET state='glide_running' "
                "WHERE iteration>0 AND docking_score IS NULL "
                "AND docking_status='running'"
            )
        if "ligprep_status" in cols:
            conn.execute(
                "UPDATE compound SET state='ligprepped' "
                "WHERE iteration>0 AND docking_score IS NULL "
                "AND ligprep_status='done' "
                "AND state NOT IN ('glide_running','failed')"
            )
            conn.execute(
                "UPDATE compound SET state='ligprep_running' "
                "WHERE iteration>0 AND docking_score IS NULL "
                "AND ligprep_status='running' "
                "AND state NOT IN ('ligprepped','glide_running','failed')"
            )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_compound_state ON compound(state)"
    )
    conn.commit()



def set_compound_state(
    ids: Iterable[int],
    state: str,
    failed_stage: str | None = None,
    failure_message: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Set the single pipeline state for a list of compound IDs."""
    ids = list(ids)
    if not ids:
        return
    if db_path is None:
        raise ValueError("db_path is required to update compound states")
    marks = ",".join("?" for _ in ids)
    with _core.open_sqlite(db_path) as conn:
        conn.execute(
            f"""
            UPDATE compound
            SET state=?, failed_stage=?, failure_message=?,
                modified_at=CURRENT_TIMESTAMP
            WHERE id IN ({marks})
            """,
            [state, failed_stage, failure_message, *ids],
        )
        conn.commit()



def find_iteration_for_state(stage: str, db_path: str | Path) -> int | None:
    conditions = {
        "ligprep": "iteration>0 AND state IN ('generated','ligprep_running')",
        "glide": "iteration>0 AND state IN ('ligprepped','glide_running') AND docking_score IS NULL",
        "prime_gbsa": "iteration>0 AND docking_score IS NOT NULL AND prime_gbsa_score IS NULL AND state IN ('docked','prime_gbsa_running')",
        "fep": "iteration>0 AND prime_gbsa_score IS NOT NULL AND fep_score IS NULL AND state IN ('prime_gbsa_done','fep_running')",
        "synthetic_feasibility": "iteration>0 AND synthetic_feasibility IS NULL AND state IN ('generated','synthetic_running')",
    }
    if stage not in conditions:
        raise ValueError(stage)
    with _core.open_sqlite(db_path) as conn:
        row = conn.execute(
            f"SELECT MIN(iteration) FROM compound WHERE {conditions[stage]}"
        ).fetchone()
        if stage == 'glide':
            iterations = [row[0]] if row and row[0] is not None else []
            for table, predicate in (('glide_license_retry', "state!='done'"),
                                     ('glide_license_audit', 'completed=0'),
                                     ('glide_shared_publication', 'pending=1')):
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    queued = conn.execute(f'SELECT MIN(iteration) FROM {table} WHERE iteration>0 AND {predicate}').fetchone()[0]
                    if queued is not None:
                        iterations.append(queued)
            return min(iterations) if iterations else None
    return row[0] if row and row[0] is not None else None



def get_max_iteration(db_path: str | Path) -> int:
    with _core.db_connect(db_path) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(MAX(iteration), 0) FROM compound"
            )
            return cur.fetchone()[0]



def get_iteration_counts(
    iteration: int, db_path: str | Path
) -> tuple[int, int]:
    with _core.db_connect(db_path) as conn:
        with conn.cursor() as cur:
            cur.execute(
                '''
                SELECT COUNT(*), COUNT(docking_score)
                FROM compound
                WHERE iteration = %s
                ''',
                (iteration,),
            )
            return cur.fetchone()



def get_existing_canonical_smiles(cur):
    cur.execute(
        "SELECT smiles FROM compound"
    )

    existing = set()

    for (smiles,) in cur:
        canonical = _core.canonicalize_smiles(smiles)
        if canonical is not None:
            existing.add(canonical)

    return existing



def get_reference_name(reference_id, db_path):
    with _core.db_connect(db_path) as conn:
        with conn.cursor() as cur:
            cur.execute(
                '''
                SELECT name
                FROM compound
                WHERE id = %s
                  AND iteration = 0
                ''',
                (reference_id,),
            )

            row = cur.fetchone()

    if row is None:
        raise RuntimeError(
            f"Reference id={reference_id} not found."
        )

    return row[0]



def state_counts(iteration, db_path):
    with _core.open_sqlite(db_path) as conn:
        return conn.execute(
            """
            SELECT state, COUNT(*)
            FROM compound
            WHERE iteration=?
            GROUP BY state
            ORDER BY state
            """,
            (iteration,),
        ).fetchall()



def list_iteration_compounds(iteration, db_path, where="1=1"):
    with _core.open_sqlite(db_path) as conn:
        return conn.execute(
            f"SELECT id,name,smiles,similar_to,similarity FROM compound WHERE iteration=? AND {where} ORDER BY id",
            (iteration,),
        ).fetchall()



def latest_compound_iteration(conn) -> int | None:
    """Read the latest compound iteration in the caller's connection context."""
    return conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0]


def generated_iterations(conn) -> list[int]:
    """Read positive compound iterations without changing connection ownership."""
    return [row[0] for row in conn.execute(
        "SELECT DISTINCT iteration FROM compound WHERE iteration>0 ORDER BY iteration"
    )]
