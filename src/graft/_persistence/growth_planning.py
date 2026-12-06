"""Atomic CReM site claims; calculations stay in native node workers."""
import json
from graft._persistence.contracts import CremSiteClaim


def ensure_schema(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS combichem3d_crem_site ('
                 'parent_pose INTEGER NOT NULL REFERENCES combichem3d_pose(id),'
                 'site TEXT NOT NULL,ordinal INTEGER NOT NULL,state TEXT NOT NULL,owner INTEGER,'
                 'PRIMARY KEY(parent_pose,site),UNIQUE(parent_pose,ordinal))')
    conn.execute('CREATE INDEX IF NOT EXISTS crem_site_pending ON combichem3d_crem_site(state,parent_pose,ordinal)')


def claim(conn, owner: int) -> CremSiteClaim | None:
    row=conn.execute("SELECT parent_pose,site FROM combichem3d_crem_site WHERE state='pending' "
                     'ORDER BY parent_pose,ordinal LIMIT 1').fetchone()
    if row is None:return None
    conn.execute("UPDATE combichem3d_crem_site SET state='running',owner=? WHERE parent_pose=? AND site=?",
                 (owner,*row))
    return dict(kind='crem_site',parent_pose=row[0],site=row[1],owner=owner)


def _publish_if_complete(conn, parent):
    rows=conn.execute('SELECT s.site,s.state,p.report FROM combichem3d_crem_site s '
                      'LEFT JOIN combichem3d_probe p ON p.parent_pose=s.parent_pose AND p.site=s.site '
                      'WHERE s.parent_pose=? ORDER BY s.ordinal',(parent,)).fetchall()
    if any(state!='done' or report is None for uid,state,report in rows):return
    reports=[(uid,json.loads(report)) for uid,state,report in rows]
    operations=[operation for uid,report in reports if report['status']=='PASS'
                for operation in report.get('crem_candidates',[])]
    plan=dict(kind='crem_single_addition',operations=operations,total=len(operations),
              sites=[uid for uid,state,report in rows],pools=[],
              reason='One fragment per child at a methyl-PASS site; fixed original frame')
    # A late/replayed site completion cannot overwrite a frozen/reordered pool plan.
    conn.execute('UPDATE combichem3d_pose SET plan=?,total=?,plan_state=? '
                 "WHERE id=? AND plan IS NULL AND plan_state='running'",
                 (json.dumps(plan),str(plan['total']),'ready' if operations else 'done',parent))


def prepare(path, parent, sites, *, api):
    if len(set(sites))!=len(sites):raise ValueError('Duplicate CReM planning site')
    with api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT plan,plan_state FROM combichem3d_pose WHERE id=?',(parent,)).fetchone()
        if row is None or row[1]!='running' or row[0] is not None:
            raise RuntimeError('CReM site preparation requires a claimed parent')
        existing=conn.execute('SELECT site FROM combichem3d_crem_site WHERE parent_pose=? ORDER BY ordinal',(parent,)).fetchall()
        if existing and [r[0] for r in existing]!=sites:
            raise RuntimeError('Saved CReM planning sites changed')
        conn.executemany("INSERT OR IGNORE INTO combichem3d_crem_site VALUES (?,?,?,'pending',NULL)",
                         ((parent,uid,index) for index,uid in enumerate(sites)))
        _publish_if_complete(conn,parent)


def finish(path, job, *, api):
    with api.growth_connection(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT s.state,s.owner,p.report FROM combichem3d_crem_site s '
                         'LEFT JOIN combichem3d_probe p ON p.parent_pose=s.parent_pose AND p.site=s.site '
                         'WHERE s.parent_pose=? AND s.site=?',(job['parent_pose'],job['site'])).fetchone()
        if row is None or row[0]!='running' or row[1]!=job['owner']:
            raise RuntimeError('CReM site completion has no matching claim')
        report=json.loads(row[2]) if row[2] is not None else None
        if report is None or report.get('budget_interrupted'):
            raise RuntimeError('CReM site has no completed durable report')
        if report['status']=='PASS' and 'crem_candidates' not in report:
            raise RuntimeError('CReM site candidates are not durable')
        conn.execute("UPDATE combichem3d_crem_site SET state='done',owner=NULL WHERE parent_pose=? AND site=?",
                     (job['parent_pose'],job['site']))
        _publish_if_complete(conn,job['parent_pose'])
