"""Foundation SQLite implementation; facade supplies compatibility hooks.

No workflow import or connection is performed at module import time.
"""
from __future__ import annotations
from graft._persistence.legacy_hooks import legacy_hooks


def ensure_rdkit_descriptor_columns(conn, *, _api):
    """Add nullable properties without replacing rows, results or active claims."""
    columns = {row[1] for row in conn.execute('PRAGMA table_info(compound)')}
    for name, sql_type in _api.RDK_DESCRIPTOR_TYPES.items():
        if name not in columns:
            conn.execute(f'ALTER TABLE compound ADD COLUMN {name} {sql_type}')
    if 'sa_score' in columns:
        conn.execute('UPDATE compound SET rdk_sa_score=sa_score '
                     'WHERE rdk_sa_score IS NULL AND sa_score BETWEEN 1 AND 10')
        conn.execute('UPDATE compound SET sa_score=rdk_sa_score '
                     'WHERE sa_score IS NULL AND rdk_sa_score BETWEEN 1 AND 10')


def ensure_druglike_selection_ownership(conn, *, _api):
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


def migrate_project_database(legacy_path: str | Path, path: str | Path, *, _api) -> bool:
    """Copy a legacy DB to the output directory, including committed WAL data."""
    legacy_path, path = _api.Path(legacy_path), _api.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or not legacy_path.is_file():
        return False
    with _api.lock_path(path, "migration").open("a") as lock:
        _api.fcntl.flock(lock.fileno(), _api.fcntl.LOCK_EX)
        if path.exists():
            return False
        fd, name = _api.tempfile.mkstemp(prefix=f"{path.name}.", suffix=".migration", dir=path.parent)
        _api.os.close(fd)
        temporary = _api.Path(name)
        try:
            source = _api.sqlite3.connect(legacy_path.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                target = _api.sqlite3.connect(temporary)
                try:
                    source.backup(target)
                finally:
                    target.close()
            finally:
                source.close()
            _api.os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Copied existing project database to {path}; original retained at {legacy_path}.")
    return True


def set_state(
    path: str | Path,
    ids: Iterable[int],
    state: str,
    failed_stage: str | None = None,
    failure_message: str | None = None, *, _api) -> None:
    return legacy_hooks(_api).set_compound_state(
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
    claimed_state: str, *, _api) -> list[int]:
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

    conn = legacy_hooks(_api).open_sqlite(_api.Path(path))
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


def find_iteration(stage: str, path: str | Path, *, _api) -> int | None:
    return legacy_hooks(_api).find_iteration_for_state(stage, path)


def open_sqlite(path, *, _api):
    """Open SQLite for concurrent stage workers."""
    conn = _api.sqlite3.connect(path, timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        # Concurrent first connections can race the rollback-to-WAL change;
        # SQLite may return BUSY here without invoking its busy handler.
        deadline = _api.time.monotonic() + 30
        while True:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                break
            except _api.sqlite3.OperationalError as exc:
                if (getattr(exc, 'sqlite_errorcode', 0) & 255 not in
                        {_api.sqlite3.SQLITE_BUSY, _api.sqlite3.SQLITE_LOCKED}
                        or _api.time.monotonic() >= deadline):
                    raise
                _api.time.sleep(0.05)
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
    except BaseException:
        conn.close()
        raise


def create_sqlite_schema(conn: sqlite3.Connection, *, _api) -> None:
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


def ensure_schema_columns(conn: sqlite3.Connection, *, _api) -> None:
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
    db_path: str | Path | None = None, *, _api) -> None:
    """Set the single pipeline state for a list of compound IDs."""
    ids = list(ids)
    if not ids:
        return
    if db_path is None:
        raise ValueError("db_path is required to update compound states")
    marks = ",".join("?" for _ in ids)
    with legacy_hooks(_api).open_sqlite(db_path) as conn:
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


def find_iteration_for_state(stage: str, db_path: str | Path, *, _api) -> int | None:
    conditions = {
        "ligprep": "iteration>0 AND state IN ('generated','ligprep_running')",
        "glide": "iteration>0 AND state IN ('ligprepped','glide_running') AND docking_score IS NULL",
        "prime_gbsa": "iteration>0 AND docking_score IS NOT NULL AND prime_gbsa_score IS NULL AND state IN ('docked','prime_gbsa_running')",
        "fep": "iteration>0 AND prime_gbsa_score IS NOT NULL AND fep_score IS NULL AND state IN ('prime_gbsa_done','fep_running')",
        "synthetic_feasibility": "iteration>0 AND synthetic_feasibility IS NULL AND state IN ('generated','synthetic_running')",
    }
    if stage not in conditions:
        raise ValueError(stage)
    with legacy_hooks(_api).open_sqlite(db_path) as conn:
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


def get_max_iteration(db_path: str | Path, *, _api) -> int:
    with legacy_hooks(_api).db_connect(db_path) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COALESCE(MAX(iteration), 0) FROM compound"
            )
            return cur.fetchone()[0]


def get_iteration_counts(
    iteration: int, db_path: str | Path, *, _api) -> tuple[int, int]:
    with legacy_hooks(_api).db_connect(db_path) as conn:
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


def get_existing_canonical_smiles(cur, *, _api):
    cur.execute(
        "SELECT smiles FROM compound"
    )

    existing = set()

    for (smiles,) in cur:
        canonical = legacy_hooks(_api).canonicalize_smiles(smiles)
        if canonical is not None:
            existing.add(canonical)

    return existing


def get_reference_name(reference_id, db_path, *, _api):
    with legacy_hooks(_api).db_connect(db_path) as conn:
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


def state_counts(iteration, db_path, *, _api):
    with legacy_hooks(_api).open_sqlite(db_path) as conn:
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


def list_iteration_compounds(iteration, db_path, where="1=1", *, _api):
    with legacy_hooks(_api).open_sqlite(db_path) as conn:
        return conn.execute(
            f"SELECT id,name,smiles,similar_to,similarity FROM compound WHERE iteration=? AND {where} ORDER BY id",
            (iteration,),
        ).fetchall()


def latest_compound_iteration(conn, *, _api) -> int | None:
    """Read the latest compound iteration in the caller's connection context."""
    return conn.execute('SELECT MAX(iteration) FROM compound').fetchone()[0]


def generated_iterations(conn, *, _api) -> list[int]:
    """Read positive compound iterations without changing connection ownership."""
    return [row[0] for row in conn.execute(
        "SELECT DISTINCT iteration FROM compound WHERE iteration>0 ORDER BY iteration"
    )]
