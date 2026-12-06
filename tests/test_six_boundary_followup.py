"""Ownership boundaries retain native evidence order and compatibility callbacks."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from graft import completion,database,driver,schrodinger_guard
from graft import amber_gbsa,ligprep_recovery,prime_gbsa_async


@pytest.mark.parametrize('stage,owner,expected',[
    ('amber-gbsa',amber_gbsa,'Amber remote submission still requires recovery'),
    ('ligprep',ligprep_recovery,'LigPrep submission still requires recovery'),
    ('prime_gbsa',prime_gbsa_async,'prime_gbsa queue still requires recovery'),
])
def test_saved_submission_short_circuits_native_suite_lookup(tmp_path,monkeypatch,stage,owner,expected):
    for module in (amber_gbsa,ligprep_recovery,prime_gbsa_async):
        monkeypatch.setattr(module,'load_job',lambda *a:None)
    monkeypatch.setattr(owner,'load_job',lambda *a:{})
    query=Mock(side_effect=AssertionError('No native query after saved submission'))
    monkeypatch.setattr(schrodinger_guard,'active_jobs',query)
    assert completion.external_completion_reason(SimpleNamespace(output=tmp_path),3,stage)==expected
    query.assert_not_called()


def test_driver_compatibility_entries_use_current_shared_owner(monkeypatch):
    marker=object();args=object();calls=[]
    monkeypatch.setattr(completion,'external_completion_reason',lambda *a:calls.append(a) or marker)
    assert driver.external_completion_reason(args,4,'glide') is marker
    assert calls==[(args,4,'glide')]
    monkeypatch.setattr(completion,'reference_work_pending',lambda a:marker)
    assert driver.reference_work_pending(args) is marker


def test_driver_iteration_selection_retains_overridden_gate_callbacks(monkeypatch):
    args=SimpleNamespace(max_iteration=10)
    monkeypatch.setattr(driver,'reference_work_pending',lambda a:True)
    assert driver.choose_iteration(args)==0  # No DB access before reference recovery.
    assert driver.choose_iteration(args,5)==5


def test_stage_modules_do_not_import_the_supervisor():
    root=Path(__file__).parents[1]/'src/graft'
    names=['stages/generate.py','stages/crem_generate.py','stages/fep.py','md_gbsa.py']
    for name in names:
        for node in ast.walk(ast.parse((root/name).read_text())):
            assert not isinstance(node,ast.ImportFrom) or node.module!='graft.driver',name


def test_database_hooks_resolve_replaced_legacy_module_per_call(monkeypatch):
    events=[]
    first=SimpleNamespace(canonicalize_smiles=lambda value:events.append(('first',value)) or 'one')
    second=SimpleNamespace(canonicalize_smiles=lambda value:events.append(('second',value)) or 'two')
    monkeypatch.setattr(database,'_core',first)
    assert database._legacy_hooks.canonicalize_smiles('C')=='one'
    monkeypatch.setattr(database,'_core',second)
    assert database._legacy_hooks.canonicalize_smiles('N')=='two'
    assert events==[('first','C'),('second','N')]


def test_private_domains_use_the_narrow_legacy_binding_boundary():
    root=Path(__file__).parents[1]/'src/graft/_persistence'
    for name in ['foundation.py','generation.py','growth.py']:
        assert '_api._core.' not in (root/name).read_text()


def test_new_domains_accept_a_facade_already_loaded_before_refactoring():
    from graft._persistence.legacy_hooks import legacy_hooks
    calls=[]
    api=SimpleNamespace(_core=SimpleNamespace(open_sqlite=lambda path:calls.append(path) or 'first'))
    assert legacy_hooks(api).open_sqlite('old.sqlite')=='first'
    api._core=SimpleNamespace(open_sqlite=lambda path:'second')
    assert legacy_hooks(api).open_sqlite('new.sqlite')=='second'
    assert not hasattr(api,'_legacy_hooks')  # No global retrofit of a running process.
    assert calls==['old.sqlite']


def test_driver_iteration_callbacks_are_resolved_at_each_use(monkeypatch):
    args=object()
    monkeypatch.setattr(driver,'external_completion_reason',lambda *a:'first')
    def implementation(value,requested,*,reference_pending,external):
        assert external(value,1,'glide')=='first'
        monkeypatch.setattr(driver,'external_completion_reason',lambda *a:'second')
        assert external(value,2,'glide')=='second'
        return 7
    monkeypatch.setattr(completion,'choose_iteration',implementation)
    assert driver.choose_iteration(args)==7
