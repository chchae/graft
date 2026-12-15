"""Growth SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations
from graft._persistence.legacy_hooks import legacy_hooks


def growth_saved_settings(path, *, _api):
    """Inspect an existing growth DB without initialization or migration."""
    import json
    source=_api.sqlite3.connect(_api.Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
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


def growth_project_references(path, *, _api):
    """Read an existing project's original molecules without migrations/claims."""
    source=_api.sqlite3.connect(_api.Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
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


def growth_initialize(path, cfg, fingerprint, parents, *, external_iteration=None, excluded_smiles=(), _api):
    import json
    if external_iteration is not None:
        if (cfg.get('generation-backend') != 'crem' or cfg['max-iteration'] != external_iteration
                or not parents or any(p['history']['iteration'] != external_iteration-1 for p in parents)):
            raise ValueError('Integrated CReM requires preceding-iteration parents and a single expansion')
    with _api.growth_connection(path) as conn:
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
            conn.execute('CREATE INDEX IF NOT EXISTS combichem3d_original_parent_state '
                         'ON combichem3d_pose(plan_state,id) WHERE generated=0')
            conn.execute('UPDATE combichem3d_run SET settings=? WHERE id=1', (json.dumps(cfg, sort_keys=True),))
            return False
        legacy_hooks(_api).create_sqlite_schema(conn)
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
        conn.execute('CREATE INDEX combichem3d_original_parent_state '
                     'ON combichem3d_pose(plan_state,id) WHERE generated=0')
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
            _api._growth_crem_selection_schema(conn)
        for parent in parents:
            pose_id=_api._growth_insert_pose(conn, parent, None, generated=False)
            if external_iteration is None and cfg.get('growth-mode') in ('frame-cycles','fixed-frame'):
                conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,?,?,NULL)',(1,_api.Growth.READY,pose_id,json.dumps(dict(kind='initial_frame'))))
        if external_iteration is not None:
            conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,NULL,?,NULL)',
                         (external_iteration,_api.Growth.READY,json.dumps(dict(kind='pipeline_parents'))))
            # Input baselines precede generation, but must never spawn an internal cycle.
            conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE generated=0', (_api.Growth.DONE,))
            conn.execute('CREATE TABLE combichem3d_excluded (smiles TEXT PRIMARY KEY)')
            conn.executemany('INSERT OR IGNORE INTO combichem3d_excluded VALUES (?)', ((s,) for s in excluded_smiles))
    return True


def growth_excluded_smiles(path, *, _api):
    with _api.growth_connection(path) as conn:
        return {r[0] for r in conn.execute('SELECT smiles FROM combichem3d_excluded')}


def _growth_insert_pose(conn, payload, parent, generated=True, *, _api):
    import hashlib
    import json
    smiles = payload['smiles']
    name = 'new_' + hashlib.sha256(smiles.encode()).hexdigest()
    conn.execute('INSERT INTO compound(name,smiles,iteration,state) VALUES (?,?,?,?) '
                 'ON CONFLICT(smiles) DO NOTHING', (name, smiles, payload['history']['iteration'], _api.State.GENERATED))
    cid = conn.execute('SELECT id FROM compound WHERE smiles=?', (smiles,)).fetchone()[0]
    conn.execute('UPDATE compound SET name=? WHERE id=?', (f'CMPID_{cid}', cid))
    history = payload['history']
    core = {r['uid'] for r in history['core']}
    frontier = any(r['uid'] not in core and r['added_iteration'] == history['iteration'] for r in history['atoms'])
    prune = payload.get('pruned', False)
    state = _api.Growth.PENDING if (frontier or history['iteration'] == 0) and not prune else _api.Growth.DONE
    if history.get('growth_mode')=='frame-cycles':
        state=_api.Growth.PENDING if history.get('role')=='frame' else _api.Growth.DONE
    cursor = conn.execute('INSERT INTO combichem3d_pose('
                 'compound_id,parent_pose,iteration,molblock,history,properties,output_passed,generated,input_state,plan_state) '
                 'VALUES (?,?,?,?,?,?,?,?,?,?)',
                 (cid,parent,history['iteration'],payload['molblock'],json.dumps(history,sort_keys=True),
                  json.dumps(payload.get('properties', {})) if generated else None,
                  int(payload.get('output_passed',False)),int(generated),_api.Growth.DONE if generated else _api.Growth.PENDING,state))
    if generated and payload.get('output_passed') and not conn.execute(
            'SELECT 1 FROM combichem3d_pose WHERE compound_id=? AND generated=0 LIMIT 1', (cid,)).fetchone():
        fresh = conn.execute('INSERT OR IGNORE INTO combichem3d_unique VALUES (?)', (cid,)).rowcount
        conn.execute('UPDATE combichem3d_run SET unique_count=unique_count+? WHERE id=1', (fresh,))
    return cursor.lastrowid


def growth_start_session(path, cfg, *, _api):
    """Caller owns the growth stage lock and has joined every previous worker."""
    import json
    with _api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        run = conn.execute('SELECT elapsed,started,deadline FROM combichem3d_run WHERE id=1').fetchone()
        now = _api.time.time()
        elapsed = run[0] + (max(0,min(now,run[2])-run[1]) if run[1] is not None else 0)
        # Only abandoned local claims are rearmed, under the exclusive process
        # lock; their per-combination committed cursor is never reset.
        conn.execute('UPDATE combichem3d_batch SET state=?,owner=NULL WHERE state=?', (_api.Growth.PENDING,_api.Growth.RUNNING))
        conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE input_state=?', (_api.Growth.PENDING,_api.Growth.RUNNING))
        conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE plan_state=?', (_api.Growth.PENDING,_api.Growth.RUNNING))
        if 'combichem3d_crem_selection' in {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            from graft._persistence.growth_planning import ensure_schema
            ensure_schema(conn)
            conn.execute("UPDATE combichem3d_crem_site SET state='pending',owner=NULL WHERE state='running'")
            # Previous owners are joined under the stage lock. Frozen pool,
            # selected ordinals, reservations and committed results survive.
            conn.execute("UPDATE combichem3d_crem_selection SET state=CASE WHEN state='building' "
                         "THEN 'pending' ELSE 'ready' END,owner=NULL,token=NULL "
                         "WHERE state IN ('building','selecting')")
        if cfg.get('growth-mode')=='frame-cycles':
            conn.execute('UPDATE combichem3d_cycle SET state=?,owner=NULL WHERE state=?',(_api.Growth.PENDING,_api.Growth.RUNNING))
        conn.execute('UPDATE combichem3d_run SET settings=?,started=?,deadline=?,elapsed=?,stop_reason=NULL WHERE id=1',
                     (json.dumps(cfg,sort_keys=True),now,now+max(0,cfg['max-seconds']-elapsed),elapsed))


def _growth_stop(conn, *, _api):
    import json
    row = conn.execute('SELECT settings,deadline,stop_reason,unique_count FROM combichem3d_run WHERE id=1').fetchone()
    if row[2]:
        return row[2]
    cfg = json.loads(row[0])
    reason = ('time_limit' if _api.time.time() >= row[1] else
              'target_count' if cfg['stop-mode']=='target' and row[3]>=cfg['target-count'] else None)
    if reason:
        conn.execute('UPDATE combichem3d_run SET stop_reason=? WHERE id=1', (reason,))
    return reason


def growth_should_stop(path, *, _api):
    with _api.growth_connection(path) as conn:
        return _api._growth_stop(conn)


def growth_request_stop(path, reason, *, _api):
    with _api.growth_connection(path) as conn:
        conn.execute('UPDATE combichem3d_run SET stop_reason=COALESCE(stop_reason,?) WHERE id=1', (reason,))


def _growth_crem_selection_schema(conn, *, _api):
    from graft._persistence.growth_planning import ensure_schema
    ensure_schema(conn)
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


def _growth_crem_claim(conn, iteration, batch_size, owner, settings, *, _api):
    import json
    import uuid
    # Finish every parent's planning before admitting any full product search.
    row = conn.execute('SELECT id FROM combichem3d_pose WHERE generated=0 AND plan_state=? ORDER BY id LIMIT 1',
                       (_api.Growth.PENDING,)).fetchone()
    if row:
        conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?', (_api.Growth.RUNNING, row[0]))
        return dict(kind='plan', parent_pose=row[0])
    from graft._persistence.growth_planning import claim
    site=claim(conn,owner)
    if site is not None:return site
    if conn.execute('SELECT 1 FROM combichem3d_pose WHERE generated=0 AND plan_state=?', (_api.Growth.RUNNING,)).fetchone():
        return dict(kind='wait')
    state = conn.execute('SELECT state FROM combichem3d_crem_selection WHERE id=1').fetchone()[0]
    if state == 'pending':
        token = uuid.uuid4().hex
        conn.execute("UPDATE combichem3d_crem_selection SET state='building',owner=?,token=? WHERE id=1", (owner, token))
        return dict(kind='crem_pool', token=token)
    # Recovery of partially committed batches precedes new reservations.
    row = conn.execute('SELECT id,parent_pose,cursor,stop FROM combichem3d_batch WHERE iteration=? AND state=? ORDER BY id LIMIT 1',
                       (iteration, _api.Growth.PENDING)).fetchone()
    if row:
        conn.execute('UPDATE combichem3d_batch SET state=?,owner=? WHERE id=?', (_api.Growth.RUNNING, owner, row[0]))
        return dict(kind='batch', id=row[0], parent_pose=row[1], cursor=row[2], stop=row[3])
    if state in ('building', 'selecting'):
        return dict(kind='wait')
    parents = conn.execute('SELECT parent_pose,accepted,reserved,remaining,quota FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()
    from graft.chemistry.combichem3d.crem_selection import balanced_targets
    quotas = balanced_targets([(p, a+r, left) for p, a, r, left, q in parents], settings['target-count'])
    conn.executemany('UPDATE combichem3d_crem_parent SET quota=? WHERE parent_pose=?',
                     ((quotas[p],p) for p,a,r,left,q in parents if quotas[p]!=q))
    eligible = [(a+r,p,min(batch_size,quotas[p]-a-r,left)) for p,a,r,left,q in parents if left and quotas[p]>a+r]
    if eligible:
        _, parent, count = min(eligible)
        token = uuid.uuid4().hex
        conn.execute("UPDATE combichem3d_crem_selection SET state='selecting',owner=?,token=? WHERE id=1", (owner, token))
        job = dict(kind='crem_select', parent_pose=parent, count=count, token=token, iteration=iteration)
        if count==1:
            # MaxMin pins the first quality-ranked candidate. With one pick,
            # no distance/anchor calculation can change its identity. Keep
            # reservation, frozen ordinal and native batch claim atomic.
            if _api._growth_stop(conn):
                return None
            first = conn.execute("SELECT id FROM combichem3d_crem_candidate WHERE parent_pose=? AND state='pending' "
                                 'ORDER BY ro5,qed DESC,sa,smiles LIMIT 1', (parent,)).fetchone()
            if first is None:
                raise RuntimeError('CReM parent remaining count has no pending candidate')
            batch = _publish_crem_selection(conn, job, [first[0]], _api=_api)
            conn.execute('UPDATE combichem3d_batch SET state=?,owner=? WHERE id=?',
                         (_api.Growth.RUNNING,owner,batch['id']))
            return batch
        return job
    if any(r for p,a,r,left,q in parents):
        return dict(kind='wait')
    # No outstanding selections/calculations and no usable unselected quota.
    return None


def _growth_crem_waiting(conn, iteration, settings, *, _api):
    """A stale read may defer one poll, never authorize a claim or completion."""
    if conn.execute('SELECT 1 FROM combichem3d_pose WHERE generated=0 AND plan_state=? LIMIT 1',
                    (_api.Growth.PENDING,)).fetchone():
        return False
    if conn.execute("SELECT 1 FROM combichem3d_crem_site WHERE state='pending' LIMIT 1").fetchone():
        return False
    if conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                    (iteration, _api.Growth.PENDING)).fetchone():
        return False
    if conn.execute('SELECT 1 FROM combichem3d_pose WHERE generated=0 AND plan_state=? LIMIT 1',
                    (_api.Growth.RUNNING,)).fetchone():
        return True
    state = conn.execute('SELECT state FROM combichem3d_crem_selection WHERE id=1').fetchone()[0]
    if state in ('building', 'selecting'):
        return True
    if state != 'ready':
        return False
    parents = conn.execute('SELECT parent_pose,accepted,reserved,remaining FROM combichem3d_crem_parent ORDER BY parent_pose').fetchall()
    from graft.chemistry.combichem3d.crem_selection import balanced_targets
    quotas = balanced_targets([(p,a+r,left) for p,a,r,left in parents], settings['target-count'])
    return (any(r for p,a,r,left in parents)
            and not any(left and quotas[p]>a+r for p,a,r,left in parents))


def growth_crem_pool_input(path, token, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        if conn.execute('SELECT state,token FROM combichem3d_crem_selection WHERE id=1').fetchone() != ('building', token):
            raise RuntimeError('CReM candidate pool claim changed')
        rows = conn.execute('SELECT p.id,c.smiles,p.plan FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
                            'WHERE p.generated=0 ORDER BY p.id').fetchall()
        excluded = {r[0] for r in conn.execute('SELECT smiles FROM combichem3d_excluded')}
    return [dict(id=pid, smiles=s, plan=json.loads(plan)) for pid,s,plan in rows], excluded


def growth_crem_publish_pool(path, token, candidates, *, _api):
    import json
    import hashlib
    with _api.growth_connection(path) as conn:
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
            if not row['fingerprint'] or not all(_api.math.isfinite(row[key]) for key in ('qed','sa')):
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
                         (json.dumps(plan),str(n),_api.Growth.READY if n else _api.Growth.DONE,pid))
        report = dict(policy=settings['crem-selection'],pool_count=len(records),pool_sha256=signature.hexdigest(),
                      parent_counts={pid:len(plan['operations']) for pid,plan in plans.items()})
        conn.execute("UPDATE combichem3d_crem_selection SET state='ready',owner=NULL,token=NULL,report=? WHERE id=1",
                     (json.dumps(report,sort_keys=True),))
        return report


def growth_crem_selection_input(path, job, anchor_count, *, _api):
    with _api.growth_connection(path) as conn:
        if conn.execute('SELECT state,token FROM combichem3d_crem_selection WHERE id=1').fetchone() != ('selecting',job['token']):
            raise RuntimeError('CReM diversity selection claim changed')
        rows = conn.execute("SELECT id,fingerprint FROM combichem3d_crem_candidate WHERE parent_pose=? AND state='pending' "
                            'ORDER BY ro5,qed DESC,sa,smiles', (job['parent_pose'],)).fetchall()
        anchors = [r[0] for r in conn.execute('SELECT fingerprint FROM ('
            'SELECT fingerprint,anchor_key FROM combichem3d_crem_candidate WHERE accepted=1 UNION ALL '
            "SELECT fingerprint,anchor_key FROM combichem3d_crem_candidate WHERE state='selected') "
            'ORDER BY anchor_key LIMIT ?', (anchor_count,))]
    return [dict(id=cid,fingerprint=fp) for cid,fp in rows], anchors


def growth_crem_publish_selection(path, job, picked, *, _api):
    with _api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        _publish_crem_selection(conn, job, picked, _api=_api)


def _publish_crem_selection(conn, job, picked, *, _api):
    """Caller owns the write transaction; retain normal publication guards."""
    import json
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
    inserted = conn.execute('INSERT INTO combichem3d_batch(parent_pose,iteration,start,stop,cursor,state,owner) VALUES (?,?,?,?,?,?,NULL)',
                           (parent,job['iteration'],str(start),str(end),str(start),_api.Growth.PENDING))
    conn.execute("UPDATE combichem3d_crem_selection SET state='ready',owner=NULL,token=NULL WHERE id=1")
    return dict(kind='batch',id=inserted.lastrowid,parent_pose=parent,cursor=str(start),stop=str(end))


def growth_claim(path, iteration, batch_size, owner, *, _api):
    """Allocate bounded ordinal ranges atomically; never materialize a product."""
    import json
    with _api.growth_connection(path) as conn:
        run = conn.execute('SELECT stop_reason,deadline,settings,unique_count FROM combichem3d_run WHERE id=1').fetchone()
        selection_settings = json.loads(run[2])
        if selection_settings.get('crem-selection'):
            # Polls must not compete with the selector/result writer for a
            # SQLite write reservation when there is nothing to claim. Real
            # claims and stop/completion decisions are rechecked below under
            # BEGIN IMMEDIATE, preserving atomic ownership and recovery.
            if (not run[0] and _api.time.time()<run[1]
                    and not (selection_settings['stop-mode']=='target'
                             and run[3]>=selection_settings['target-count'])
                    and _growth_crem_waiting(conn, iteration, selection_settings, _api=_api)):
                return dict(kind='wait')
            conn.execute('BEGIN IMMEDIATE')
            if _api._growth_stop(conn):
                return None
            return _api._growth_crem_claim(conn, iteration, batch_size, owner, selection_settings)
        if not run[0] and _api.time.time() < run[1]:
            active = conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                                  (iteration,_api.Growth.RUNNING)).fetchone()
            active = active or conn.execute('SELECT 1 FROM combichem3d_cycle WHERE iteration=? AND state=? LIMIT 1',
                                             (iteration,_api.Growth.RUNNING)).fetchone()
            active = active or conn.execute('SELECT 1 FROM combichem3d_pose WHERE '
                '(iteration=? AND input_state=?) OR (iteration=? AND plan_state=?) LIMIT 1',
                (iteration,_api.Growth.RUNNING,iteration-1,_api.Growth.RUNNING)).fetchone()
            if active:
                ready = conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                                     (iteration,_api.Growth.PENDING)).fetchone()
                ready = ready or conn.execute('SELECT 1 FROM combichem3d_pose WHERE '
                    '(iteration=? AND input_state=?) OR (iteration=? AND plan_state=?) OR '
                    '(iteration=? AND plan_state=? AND allocated!=total) LIMIT 1',
                    (iteration,_api.Growth.PENDING,iteration-1,_api.Growth.PENDING,
                     iteration-1,_api.Growth.READY)).fetchone()
                if not ready:
                    # A stale observation only causes one harmless wait. Actual
                    # allocation/completion decisions remain atomic below.
                    return dict(kind='wait')
        conn.execute('BEGIN IMMEDIATE')
        if _api._growth_stop(conn):
            return None
        settings=json.loads(conn.execute('SELECT settings FROM combichem3d_run WHERE id=1').fetchone()[0])
        if settings.get('generation-backend')=='crem' and iteration>1:
            if not _api._growth_select_crem_parents(conn,iteration,settings):
                return dict(kind='wait')
            if _api._growth_stop(conn):
                return None
        if settings.get('growth-mode')=='frame-cycles' and iteration>0:
            cycle=conn.execute('SELECT state FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone()
            if not cycle:
                unfinished=conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state!=? LIMIT 1',
                                        (iteration-1,_api.Growth.DONE)).fetchone()
                prior=conn.execute('SELECT p.plan_state FROM combichem3d_cycle c JOIN combichem3d_pose p '
                                   'ON p.id=c.frame_pose WHERE c.iteration=?',(iteration-1,)).fetchone()
                if unfinished or not prior or prior[0]!=_api.Growth.DONE:
                    return dict(kind='wait')
                conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,NULL,?,NULL)',(iteration,_api.Growth.PENDING,'{}'))
                cycle=(_api.Growth.PENDING,)
            if cycle[0]==_api.Growth.PENDING:
                conn.execute('UPDATE combichem3d_cycle SET state=?,owner=? WHERE iteration=?',(_api.Growth.RUNNING,owner,iteration))
                return dict(kind='frame',iteration=iteration)
            if cycle[0]==_api.Growth.RUNNING:
                return dict(kind='wait')
        row = conn.execute('SELECT id FROM combichem3d_pose WHERE iteration=? AND input_state=? ORDER BY id LIMIT 1',
                           (iteration,_api.Growth.PENDING)).fetchone()
        if row:
            conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE id=?', (_api.Growth.RUNNING,row[0]))
            return dict(kind='input',parent_pose=row[0])
        row = conn.execute('SELECT id,parent_pose,cursor,stop FROM combichem3d_batch WHERE iteration=? AND state=? ORDER BY id LIMIT 1',
                           (iteration,_api.Growth.PENDING)).fetchone()
        if row:
            conn.execute('UPDATE combichem3d_batch SET state=?,owner=? WHERE id=?', (_api.Growth.RUNNING,owner,row[0]))
            return dict(kind='batch',id=row[0],parent_pose=row[1],cursor=row[2],stop=row[3])
        # SQLite text integers avoid 64-bit overflow for large N^m spaces.
        for row in conn.execute('SELECT id,allocated,total FROM combichem3d_pose WHERE iteration=? AND plan_state=? AND allocated!=total ORDER BY id',
                                (iteration-1,_api.Growth.READY)):
            start,total = int(row[1]),int(row[2])
            if start < total:
                end = min(start+batch_size,total)
                conn.execute('UPDATE combichem3d_pose SET allocated=? WHERE id=?', (str(end),row[0]))
                cursor = conn.execute('INSERT INTO combichem3d_batch(parent_pose,iteration,start,stop,cursor,state,owner) VALUES (?,?,?,?,?,?,?)',
                                     (row[0],iteration,str(start),str(end),str(start),_api.Growth.RUNNING,owner))
                return dict(kind='batch',id=cursor.lastrowid,parent_pose=row[0],cursor=str(start),stop=str(end))
        row = conn.execute('SELECT id FROM combichem3d_pose WHERE iteration=? AND plan_state=? ORDER BY id LIMIT 1',
                           (iteration-1,_api.Growth.PENDING)).fetchone()
        if row:
            conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?', (_api.Growth.RUNNING,row[0]))
            return dict(kind='plan',parent_pose=row[0])
        active = conn.execute('SELECT 1 FROM combichem3d_pose WHERE '
                              '(iteration=? AND input_state=?) OR (iteration=? AND plan_state=?) LIMIT 1',
                              (iteration,_api.Growth.RUNNING,iteration-1,_api.Growth.RUNNING)).fetchone()
        active = active or conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state=? LIMIT 1',
                                        (iteration,_api.Growth.RUNNING)).fetchone()
        return dict(kind='wait') if active else None


def _growth_select_crem_parents(conn, iteration, settings, *, _api):
    """Freeze previous-cycle QED parents atomically, once all upstream work ends."""
    import json
    if conn.execute('SELECT 1 FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone():
        return True
    if conn.execute('SELECT 1 FROM combichem3d_batch WHERE iteration=? AND state!=? LIMIT 1',
                    (iteration-1,_api.Growth.DONE)).fetchone():
        return False
    if conn.execute('SELECT 1 FROM combichem3d_pose WHERE (iteration=? AND plan_state!=?) '
                    'OR (iteration=? AND input_state!=?) LIMIT 1',
                    (iteration-2,_api.Growth.DONE,iteration-1,_api.Growth.DONE)).fetchone():
        return False
    ranked=conn.execute(
        'SELECT p.id,p.compound_id FROM combichem3d_pose p WHERE p.id IN '
        '(SELECT MIN(id) FROM combichem3d_pose WHERE iteration=? AND generated=1 '
        'AND output_passed=1 GROUP BY compound_id) '
        'ORDER BY json_extract(p.properties,?) DESC,p.compound_id,p.id LIMIT ?',
        (iteration-1,'$.'+settings['elite-rank-by'],settings['elite-count'])).fetchall()
    # Keep every structure and score. Only selected parents receive new plans.
    conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE iteration=?',(_api.Growth.DONE,iteration-1))
    conn.executemany('UPDATE combichem3d_pose SET plan_state=? WHERE id=?',[(_api.Growth.PENDING,row[0]) for row in ranked])
    report=dict(kind='fixed_frame_parent_selection',source_iteration=iteration-1,
                rank_by=settings['elite-rank-by'],selected_pose_ids=[row[0] for row in ranked],
                selected_compound_ids=[row[1] for row in ranked])
    conn.execute('INSERT INTO combichem3d_cycle VALUES (?,?,NULL,?,NULL)',
                 (iteration,_api.Growth.READY,json.dumps(report)))
    if not ranked:
        conn.execute('UPDATE combichem3d_run SET stop_reason=? WHERE id=1',('crem_search_exhausted',))
    return True


def growth_parent(path, pose_id, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        row = conn.execute('SELECT molblock,history,plan,compound_id FROM combichem3d_pose WHERE id=?', (pose_id,)).fetchone()
        probes = {uid:json.loads(report) for uid,report in conn.execute(
            'SELECT site,report FROM combichem3d_probe WHERE parent_pose=?', (pose_id,))}
    return dict(id=pose_id,compound_id=row[3],molblock=row[0],history=json.loads(row[1]),plan=json.loads(row[2]) if row[2] else None,probes=probes)


def growth_save_probe(path, pose_id, uid, report, *, _api):
    _api.growth_save_probes(path, pose_id, [(uid, report)])


def growth_save_probes(path, pose_id, reports, *, _api):
    """Persist a bounded probe journal in one transaction; replay is idempotent."""
    import json
    with _api.growth_connection(path) as conn:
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


def growth_save_input(path, pose_id, properties, passed, baseline, prune=False, pose_data=None, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        settings=json.loads(conn.execute('SELECT settings FROM combichem3d_run WHERE id=1').fetchone()[0])
        if settings.get('growth-mode') in ('frame-cycles','fixed-frame'):
            passed=False
            prune=False
        conn.execute('UPDATE combichem3d_pose SET properties=?,output_passed=?,input_state=? WHERE id=?',
                     (json.dumps(properties),int(passed),_api.Growth.DONE,pose_id))
        if prune:
            conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?',(_api.Growth.DONE,pose_id))
        if pose_data:
            conn.execute('UPDATE combichem3d_pose SET molblock=?,history=? WHERE id=?',
                         (pose_data['molblock'],json.dumps(pose_data['history']),pose_id))
        conn.execute('INSERT OR REPLACE INTO combichem3d_probe VALUES (?,?,?)',
                     (pose_id,'__baseline__',json.dumps(baseline)))


def growth_save_plan(path, pose_id, plan, probes, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        for uid, report in probes:
            conn.execute('INSERT INTO combichem3d_probe VALUES (?,?,?) ON CONFLICT(parent_pose,site) DO NOTHING',
                         (pose_id,uid,json.dumps(report)))
        conn.execute('UPDATE combichem3d_pose SET plan=?,total=?,plan_state=? WHERE id=?',
                     (json.dumps(plan),str(plan['total']),_api.Growth.READY if plan['total'] else _api.Growth.DONE,pose_id))


def growth_save_attempt(path, batch, ordinal, report, payload=None, *, _api):
    return _api.growth_save_attempts(path, batch, [(ordinal, report, payload)])[0]


def growth_save_attempts(path, batch, records, *, finish=False, _api):
    """Commit a worker's bounded result buffer atomically and idempotently."""
    with _api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT parent_pose,start,stop FROM combichem3d_batch WHERE id=?',
                           (batch['id'],)).fetchone()
        if row is None or row[0] != batch['parent_pose']:
            raise ValueError('Result buffer does not match its saved batch')
        if any(not int(row[1]) <= ordinal < int(row[2]) for ordinal, _, _ in records):
            raise ValueError('Result buffer ordinal is outside its saved batch')
        result = [_api._growth_save_attempt(conn, batch, ordinal, report, payload)
                  for ordinal, report, payload in records]
        if finish:
            _api._growth_finish_batch(conn, batch)
        return result


def _growth_candidate_identity_matches(expected, actual, *, _api):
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


def _growth_save_attempt(conn, batch, ordinal, report, payload, *, _api):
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
        if payload and not _api._growth_candidate_identity_matches(candidate[0], payload['smiles']):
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
    pose_id = _api._growth_insert_pose(conn,payload,batch['parent_pose']) if payload else None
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
    _api._growth_stop(conn)
    return report


def growth_finish_batch(path, batch, *, _api):
    with _api.growth_connection(path) as conn:
        _api._growth_finish_batch(conn, batch)


def _growth_finish_batch(conn, batch, *, _api):
    conn.execute('UPDATE combichem3d_batch SET state=? WHERE id=? AND cursor=stop', (_api.Growth.DONE,batch['id']))
    row = conn.execute('SELECT allocated,total FROM combichem3d_pose WHERE id=?', (batch['parent_pose'],)).fetchone()
    if int(row[0]) >= int(row[1]) and not conn.execute(
            'SELECT 1 FROM combichem3d_batch WHERE parent_pose=? AND state!=? LIMIT 1',
            (batch['parent_pose'],_api.Growth.DONE)).fetchone():
        conn.execute('UPDATE combichem3d_pose SET plan_state=? WHERE id=?', (_api.Growth.DONE,batch['parent_pose']))


def growth_verify_batch_commit(path, batch, next_cursor, *, _api):
    """Verify a writer acknowledgement lost after commit and journal removal."""
    with _api.growth_connection(path) as conn:
        row = conn.execute('SELECT parent_pose,start,stop,cursor,state FROM combichem3d_batch WHERE id=?',
                           (batch['id'],)).fetchone()
        if (row is None or row[0] != batch['parent_pose'] or row[2] != batch['stop']
                or not int(row[1]) <= next_cursor <= int(row[2]) or int(row[3]) < next_cursor
                or (next_cursor == int(row[2]) and row[4] != _api.Growth.DONE)):
            raise RuntimeError('Batch result acknowledgement has no matching committed cursor/state')


def growth_end_session(path, reason, *, _api):
    with _api.growth_connection(path) as conn:
        conn.execute('UPDATE combichem3d_run SET elapsed=elapsed+MAX(0,?-started),started=NULL,'
                     'stop_reason=COALESCE(stop_reason,?) WHERE id=1 AND started IS NOT NULL', (_api.time.time(),reason))


def growth_rows(path, table, after=0, limit=256, *, _api):
    """Bounded export cursor; table names are an explicit internal allowlist."""
    if table not in {'combichem3d_pose','combichem3d_probe','combichem3d_attempt','combichem3d_batch','combichem3d_event','combichem3d_cycle','compound'}:
        raise ValueError('Unknown pose-growth export table')
    with _api.growth_connection(path) as conn:
        conn.row_factory = _api.sqlite3.Row
        return [dict(row) for row in conn.execute(f'SELECT rowid AS export_rowid,* FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?',
                                                  (after,limit))]


def growth_log_event(path, kind, report, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        conn.execute('INSERT INTO combichem3d_event(created,kind,report) VALUES (?,?,?)',
                     (_api.time.time(),kind,json.dumps(report)))


def growth_run_info(path, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        conn.row_factory = _api.sqlite3.Row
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
                                            (row['settings']['max-iteration'],_api.Growth.PENDING,_api.Growth.RUNNING,_api.Growth.READY)).fetchone()[0]
    return row


def growth_compound_rows(path, after=0, limit=256, *, _api):
    with _api.growth_connection(path) as conn:
        conn.row_factory = _api.sqlite3.Row
        return [dict(row) for row in conn.execute(
            'SELECT c.id,c.name,c.smiles,MIN(p.iteration) AS first_iteration,'
            'GROUP_CONCAT(DISTINCT p.iteration) AS iterations,COUNT(*) AS pose_count,'
            '(SELECT properties FROM combichem3d_pose q WHERE q.compound_id=c.id AND q.output_passed=1 ORDER BY q.id LIMIT 1) AS properties '
            'FROM compound c JOIN combichem3d_pose p ON p.compound_id=c.id '
            'WHERE c.id>? AND p.output_passed=1 GROUP BY c.id ORDER BY c.id LIMIT ?', (after,limit))]


def growth_structure_rows(path, iteration, after=0, limit=256, results=False, frames_only=False, *, _api):
    """Bounded structure inventory; results are valid saved generated poses."""
    with _api.growth_connection(path) as conn:
        conn.row_factory=_api.sqlite3.Row
        history='NULL' if results else 'p.history'
        return [dict(r) for r in conn.execute(
            f'SELECT p.id AS pose_id,p.compound_id,p.parent_pose,p.output_passed,p.plan_state,'
            f'{history} AS history,c.smiles FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
            'WHERE p.iteration=? AND p.id>? AND (?=0 OR p.generated=1) AND (?=0 OR p.generated=0) ORDER BY p.id LIMIT ?',
            (iteration,after,int(results),int(frames_only),limit))]


def growth_iteration_counts(path, iteration, source_iteration=None, frames_only=False, *, _api):
    with _api.growth_connection(path) as conn:
        statuses=dict(conn.execute('SELECT status,count(*) FROM combichem3d_attempt WHERE iteration=? GROUP BY status',(iteration,)))
        poses,unique=conn.execute('SELECT count(*),count(DISTINCT compound_id) FROM combichem3d_pose '
                                 'WHERE iteration=? AND generated=1 AND output_passed=1',(iteration,)).fetchone()
        frames=conn.execute('SELECT count(*) FROM combichem3d_pose WHERE iteration=? AND (?=0 OR generated=0)',
                            (iteration-1 if source_iteration is None else source_iteration,int(frames_only))).fetchone()[0]
    return dict(iteration=iteration,frames=frames,attempted=sum(statuses.values()),statuses=statuses,
                passed_poses=poses,passed_unique=unique)


def growth_elite_rows(path, iteration, count, rank_by, *, _api):
    import json
    if rank_by not in ('qed','similarity'):
        raise ValueError('An explicit supported elite-rank-by is required before selecting elites')
    with _api.growth_connection(path) as conn:
        conn.row_factory=_api.sqlite3.Row
        records=[dict(r) for r in conn.execute(
            'SELECT p.*,c.smiles FROM combichem3d_pose p JOIN compound c ON c.id=p.compound_id '
            'WHERE p.id IN (SELECT MIN(id) FROM combichem3d_pose WHERE iteration=? AND generated=1 '
            'AND output_passed=1 GROUP BY compound_id) '
            'ORDER BY json_extract(p.properties,?) DESC,p.compound_id,p.id LIMIT ?',
            (iteration,'$.'+rank_by,count))]
        for row in records:
            row['history']=json.loads(row['history']);row['properties']=json.loads(row['properties'])
        return records


def growth_cycle_info(path, iteration, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        row=conn.execute('SELECT report FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone()
        return json.loads(row[0]) if row else {}


def growth_cycle_checkpoint(path, iteration, report, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        conn.execute('UPDATE combichem3d_cycle SET report=? WHERE iteration=?',(json.dumps(report),iteration))


def growth_save_cycle_frame(path, iteration, payload, report, probes, *, _api):
    import json
    with _api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT frame_pose FROM combichem3d_cycle WHERE iteration=?',(iteration,)).fetchone()
        if row[0] is not None:return row[0]
        pose=_api._growth_insert_pose(conn,payload,report['template_pose'],generated=False)
        conn.execute('UPDATE combichem3d_pose SET input_state=? WHERE id=?',(_api.Growth.DONE,pose))
        for uid,value in probes.items():
            conn.execute('INSERT INTO combichem3d_probe VALUES (?,?,?)',(pose,uid,json.dumps(value)))
        conn.execute('UPDATE combichem3d_cycle SET state=?,frame_pose=?,report=?,owner=NULL WHERE iteration=?',
                     (_api.Growth.READY,pose,json.dumps(report),iteration))
        return pose


def growth_previous_frame(path, iteration, *, _api):
    with _api.growth_connection(path) as conn:
        row=conn.execute('SELECT frame_pose FROM combichem3d_cycle WHERE iteration=?',(iteration-1,)).fetchone()
    if not row or row[0] is None:raise ValueError('Previous cycle frame is not ready')
    return _api.growth_parent(path,row[0])


def growth_analysis_snapshot(path, *, _api):
    """Read-only consistent snapshot for the final human-readable log appendix."""
    import json
    conn=_api.sqlite3.connect(_api.Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=30)
    conn.row_factory=_api.sqlite3.Row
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


def status_rows(conn, *, _api):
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
