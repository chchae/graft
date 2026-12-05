"""SQL implementation domains retain caller-owned transactions and API hooks."""
from contextlib import closing
from types import SimpleNamespace
import sqlite3

import pytest

from graft import database


def test_nested_rank_expressions_use_current_facade_bindings(tmp_path,monkeypatch):
    path=tmp_path/'ranking.sqlite'
    with closing(database.open_sqlite(path)) as conn,conn:
        database.create_sqlite_schema(conn)
        conn.executemany('INSERT INTO compound(id,name,smiles,iteration,state,docking_score,prime_gbsa_score) '
                         'VALUES (?,?,?,1,?,?,?)',[
            (1,'one','CC','custom-running',-5.,-5.),
            (2,'two','CCC','docked',-6.,-6.),
        ])
    observed=[]
    def finite(score):observed.append(score);return score!=-6.
    monkeypatch.setattr(database,'State',SimpleNamespace(PRIME_GBSA_RUNNING='custom-running'))
    monkeypatch.setattr(database,'math',SimpleNamespace(isfinite=finite))
    assert database.prime_gbsa_progress_counts(path,1)==(1,1)
    assert sorted(observed)==[-6.,-5.]
    observed.clear()
    with pytest.raises(RuntimeError,match='finite preceding-iteration docking score'):
        database.crem_parent_docking_scores(path,1,[1,2])
    assert sorted(observed)==[-6.,-5.]


def test_legacy_query_uses_the_supplied_cursor_without_committing(tmp_path):
    path=tmp_path/'caller.sqlite'
    with closing(sqlite3.connect(path)) as conn:
        conn.execute('CREATE TABLE compound(iteration INTEGER)')
        conn.commit()
        conn.execute('INSERT INTO compound VALUES (7)')
        cursor=conn.cursor()
        assert database._legacy_latest_iteration(cursor) is cursor
        assert cursor.fetchone()==(7,)
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute('SELECT count(*) FROM compound').fetchone()==(0,)
        # Native context manager behavior is unchanged: the query does not close it.
        assert cursor.execute('SELECT 1').fetchone()==(1,)
