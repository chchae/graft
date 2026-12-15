"""Real bounded-queue backpressure with synthetic native products/DB callbacks."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
import threading
import time

import pytest

from graft import database
from graft.stages import combichem_slurm_worker as worker


@pytest.mark.parametrize('terminal', ['done', 'error'])
def test_full_result_queue_is_serviced_before_another_claim(monkeypatch, terminal):
    full=threading.Event()
    first_buffered=threading.Event()
    recorded=[]
    finished=[]
    stopped=[]
    claims=[]
    clients=[]

    class ObservedQueue(Queue):
        def put(self,value,*args,**kwargs):
            super().put(value,*args,**kwargs)
            if self.full():full.set()

    class Executor(ThreadPoolExecutor):
        def submit(self,*args,**kwargs):
            future=super().submit(*args,**kwargs)
            # Force a full queue before the owner can attempt its next claim,
            # reproducing the blocked readers observed in production.
            if len(claims)==1:assert full.wait(3)
            return future

    class Client:
        probe=select_mcs=None
        def __init__(self,*args):self.closed=False;clients.append(self)
        def exchange(self,request,*,product):
            for ordinal in range(request['cursor'],request['stop']):
                product(dict(_product=ordinal,report={},payload=None))
            return {'batch_done':True} if terminal=='done' else {}
        def close(self):self.closed=True

    class Buffer:
        def __init__(self,db,job,cfg):self.job=job
        def __enter__(self):return self
        def append(self,ordinal,*args):
            recorded.append((self.job['id'],ordinal));first_buffered.set()
        def flush(self,*,finish=False):
            if finish:finished.append(self.job['id'])
        def __exit__(self,*args):pass

    def claim(*args):
        if claims:
            assert first_buffered.is_set(), 'Owner claimed new work while its result queue was full'
        claims.append(1)
        if len(claims)>1:return None
        return dict(kind='batch',id=1,parent_pose=1,cursor='0',stop='8')

    monkeypatch.setattr(worker,'Queue',ObservedQueue)
    monkeypatch.setattr(worker,'ThreadPoolExecutor',Executor)
    monkeypatch.setattr(worker,'SlurmSearch',Client)
    monkeypatch.setattr(worker,'ResultBuffer',Buffer)
    monkeypatch.setattr(database,'growth_run_info',lambda *a:dict(deadline=time.time()+60))
    monkeypatch.setattr(database,'growth_should_stop',lambda *a:bool(stopped))
    monkeypatch.setattr(database,'growth_claim',claim)
    monkeypatch.setattr(database,'growth_parent',lambda *a:dict(molblock='',history={},plan={}))
    monkeypatch.setattr(database,'growth_request_stop',lambda *a:stopped.append(a[-1]))
    monkeypatch.setattr(database,'growth_log_event',lambda *a:None)
    cfg={'worker-hosts':{'node':2},'coordinator-processes':1,'slurm-worker-index':0,'batch-size':8}
    if terminal=='error':
        with pytest.raises(worker.RemoteCalculationError,match='Missing native batch completion'):
            worker.worker_loop('db',cfg,1)
        assert not finished and 'worker_error' in stopped
    else:
        worker.worker_loop('db',cfg,1)
        assert finished==[1] and not stopped
    assert recorded==[(1,i) for i in range(8)]
    assert all(c.closed for c in clients)


def test_pending_results_interrupt_repeated_diversity_admission(monkeypatch):
    """A synchronous selection must yield to results that arrived during it."""
    queued=threading.Event()
    persisted=[]
    claims=[]
    from graft.stages import crem_selection

    class Client:
        probe=select_mcs=None
        def __init__(self,*a):pass
        def exchange(self,request,*,product):
            assert queued.wait(3)
            product(dict(_product=0,report={},payload=None))
            return {'batch_done':True}
        def close(self):pass

    class Buffer:
        def __init__(self,*a):pass
        def __enter__(self):return self
        def append(self,ordinal,*a):persisted.append(ordinal)
        def flush(self,*,finish=False):pass
        def __exit__(self,*a):pass

    def claim(*a):
        claims.append(1)
        if len(claims)==1:return dict(kind='batch',id=1,parent_pose=1,cursor='0',stop='1')
        if len(claims)==2:return dict(kind='crem_select',parent_pose=2)
        assert persisted==[0], 'Selection claimed again before consuming a ready result'
        return None

    original_queue=Queue
    queues=[]
    def queue(*a,**k):
        value=original_queue(*a,**k);queues.append(value);return value
    def select(*a,**k):
        queued.set()
        # Ensure the result is queued before this selection returns. Avoid a
        # timing assumption about network-reader scheduling.
        until=time.monotonic()+3
        while queues[0].empty():
            assert time.monotonic()<until
            time.sleep(.001)

    monkeypatch.setattr(worker,'Queue',queue)
    monkeypatch.setattr(worker,'SlurmSearch',Client)
    monkeypatch.setattr(worker,'ResultBuffer',Buffer)
    monkeypatch.setattr(crem_selection,'run_job',select)
    monkeypatch.setattr(database,'growth_run_info',lambda *a:dict(deadline=time.time()+60))
    monkeypatch.setattr(database,'growth_should_stop',lambda *a:False)
    monkeypatch.setattr(database,'growth_claim',claim)
    monkeypatch.setattr(database,'growth_parent',lambda *a:dict(molblock='',history={},plan={}))
    cfg={'worker-hosts':{'node':2},'coordinator-processes':1,'slurm-worker-index':0,'batch-size':1}
    worker.worker_loop('db',cfg,1)
    assert persisted==[0]
