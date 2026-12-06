"""Bounded, ordered pure 2D chunk requests across the existing Slurm allocation."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import Queue

from graft.chemistry.combichem3d.logging_utils import logger
from graft.stages.combichem_slurm import SlurmSearch


@contextmanager
def pool_chunks(cfg):
    allocation=cfg.get('slurm-allocated-hosts',cfg.get('worker-hosts',{}))
    hosts=[host for host,count in allocation.items() for _ in range(count)]
    if not hosts:raise ValueError('CReM pool requires allocated calculator slots')
    clients=[SlurmSearch(host,cfg) for host in hosts]
    available=Queue()
    for client in clients:available.put(client)

    def compute(phase,values,seed,settings,deadline):
        client=available.get()
        try:return client.crem_pool_chunk(phase,values,seed,settings,deadline)
        finally:available.put(client)

    with ThreadPoolExecutor(max_workers=len(clients)) as executor:
        def ordered(phase,batches,seed,settings,deadline):
            # Bound submitted work/results; consume exactly frozen input order.
            pending=deque()
            iterator=iter(batches)
            try:
                for _ in clients:
                    values=next(iterator,None)
                    if values is None:break
                    pending.append(executor.submit(compute,phase,values,seed,settings,deadline))
                while pending:
                    yield pending.popleft().result()
                    values=next(iterator,None)
                    if values is not None:
                        pending.append(executor.submit(compute,phase,values,seed,settings,deadline))
            finally:
                for future in pending:future.cancel()
        logger.info('CReM 2D pool: native calculation slots=%s; ordered admission on coordinator',len(clients))
        try:yield ordered
        finally:
            # Wait for submitted readers before closing their live streams.
            executor.shutdown(wait=True,cancel_futures=True)
            for client in clients:client.close()
