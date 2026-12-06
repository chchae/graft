"""Explicit targets/callbacks preserve process and journal contracts."""
from types import SimpleNamespace
import multiprocessing
import threading

import pytest
from graft.stages import combichem_3d as stage, combichem_distributed as distributed
from graft.stages import combichem_slurm_worker as slurm_worker, md_gbsa_pipeline as md_pipeline


def test_selection_never_installs_stage_globals(monkeypatch):
    before=stage.worker_loop,stage.search,stage.methyl_probe
    local=lambda *a:None
    monkeypatch.setattr(distributed,'_ORIGINAL_WORKER',None)
    assert distributed.select_worker({},local) is local
    assert distributed.select_worker({'execution-backend':'slurm'},local) is slurm_worker.worker_loop
    selected=distributed.select_worker({'worker-hosts':{'other':1}},local)
    assert selected.func is distributed.run_explicit_worker
    assert before==(stage.worker_loop,stage.search,stage.methyl_probe)
    assert distributed._ORIGINAL_WORKER is None


@pytest.mark.parametrize('failed',[False,True])
def test_explicit_remote_hook_is_scoped_and_closed(monkeypatch,failed):
    before=stage.search
    events=[];failure=RuntimeError('calculation failed')
    remote=SimpleNamespace(close=lambda:events.append('close'))
    monkeypatch.setattr(distributed,'RemoteSearch',lambda *a:remote)
    monkeypatch.setattr(distributed.socket,'gethostname',lambda:'local')
    monkeypatch.setattr(distributed.multiprocessing,'current_process',lambda:SimpleNamespace(_identity=(1,)))
    def local(db,cfg,iteration,*,search_fn):
        assert search_fn is remote
        assert stage.search is before
        events.append('worker')
        if failed:raise failure
    target=distributed.select_worker({'worker-hosts':{'remote':1}},local)
    if failed:
        with pytest.raises(RuntimeError) as caught:target('db',{'worker-hosts':{'remote':1}},2)
        assert caught.value is failure
    else:target('db',{'worker-hosts':{'remote':1}},2)
    assert events==['worker','close'] and stage.search is before


def test_explicit_local_writer_and_host_slot_policy(monkeypatch):
    calls=[];result=object();writer=object()
    def local(*a,**kw):calls.append((a,kw));return result
    assert distributed.run_explicit_worker('db',{},1,writer,local_worker=local) is result
    assert calls[-1][1]=={'result_writer':writer}
    monkeypatch.setattr(distributed.socket,'gethostname',lambda:'local.domain')
    monkeypatch.setattr(distributed.multiprocessing,'current_process',lambda:SimpleNamespace(_identity=(2,)))
    assert distributed.run_explicit_worker('db',{'worker-hosts':{'local':2,'other':1}},1,writer,local_worker=local) is None
    assert calls[-1][1]=={}  # Existing named-host path omits the local writer.


def test_explicit_target_is_inherited_by_fork_without_global_search_mutation(monkeypatch):
    context=multiprocessing.get_context('fork');events=context.Queue();before=stage.search
    remote=SimpleNamespace(close=lambda:events.put('closed'))
    monkeypatch.setattr(distributed,'RemoteSearch',lambda *a:remote)
    monkeypatch.setattr(distributed.socket,'gethostname',lambda:'local')
    def local(db,cfg,iteration,*,search_fn):
        events.put((search_fn is remote,stage.search is before,iteration))
    target=distributed.select_worker({'worker-hosts':{'other':1}},local)
    process=context.Process(target=target,args=('db',{'worker-hosts':{'other':1}},3))
    try:
        process.start();process.join(10)
        assert process.exitcode==0
        assert events.get(timeout=2)==(True,True,3)
        assert events.get(timeout=2)=='closed'
        assert stage.search is before
    finally:
        if process.is_alive():process.terminate();process.join(5)
        events.close();events.join_thread()


@pytest.mark.parametrize('since,now,preparing,expected',[
    ({},100,False,False),({1:0},14.9,False,False),({1:0},15,False,True),
    ({1:0,2:59},60,True,True),({1:0,2:59},59.9,True,False),
    ({1:0},15,True,False),
])
def test_pure_md_coalescing_keeps_quiet_and_absolute_deadlines(since,now,preparing,expected):
    assert md_pipeline.coalescing_due(since,now,preparing) is expected
