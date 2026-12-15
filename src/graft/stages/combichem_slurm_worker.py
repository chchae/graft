"""Bounded local claim owners multiplex pure Slurm batches; only owners write DB."""
from concurrent.futures import ThreadPoolExecutor
import os
from queue import Empty, Queue
import signal
import time
import traceback

from rdkit import Chem

from graft import database
from graft.chemistry.combichem3d.logging_utils import logger
from graft.stages.combichem_buffer import ResultBuffer, ProbeBuffer
from graft.stages.combichem_slurm import SlurmSearch, RemoteCalculationError


def assigned_hosts(cfg, index):
    allocation = cfg.get('slurm-allocated-hosts',cfg.get('worker-hosts',{}))
    hosts = [host for host,count in allocation.items() for _ in range(count)]
    return hosts[index::cfg['coordinator-processes']]


class NodeEvaluation:
    """Small planning/input requests share an idle calculator, never local RDKit work."""
    def __init__(self, remote):
        self.remote = remote

    def request(self, kind, mol):
        return self.remote.exchange(dict(kind=kind,molblock=Chem.MolToMolBlock(mol),
            coordinates=mol.GetConformer().GetPositions().tolist()))['value']

    def check(self, mol):
        return self.request('baseline',mol)

    def evaluate(self, mol):
        return self.request('properties',mol)


def calculate(client, slot, job, row, deadline, events):
    try:
        if job['kind']=='crem_site':
            last=[None]
            def checkpoint(value):
                last[0]=value
                events.put(('probe',slot,value))
            report=client.crem_site(row,job['site'],deadline,checkpoint)
            if report!=last[0]:checkpoint(report)
            events.put(('site_result',slot,report))
            return
        from graft.stages.combichem_product import batch_plan
        request = dict(kind='batch',molblock=row['molblock'],history=row['history'],
                       plan=batch_plan(row['plan'],int(job['cursor']),int(job['stop'])),
                       cursor=int(job['cursor']),stop=int(job['stop']),deadline=deadline)
        next_ordinal = request['cursor']
        def receive(value):
            nonlocal next_ordinal
            if value['_product'] != next_ordinal or next_ordinal >= request['stop']:
                raise RemoteCalculationError('Native batch ordinal mismatch; claim retained')
            next_ordinal += 1
            events.put(('product',slot,value))
        result = client.exchange(request,product=receive)
        complete = result == {'batch_done':True} and next_ordinal == request['stop']
        timed_out = (result == {'batch_interrupted':next_ordinal}
                     and next_ordinal < request['stop'] and time.time() >= deadline)
        if not complete and not timed_out:
            raise RemoteCalculationError('Missing native batch completion; claim retained')
    except BaseException as exc:
        events.put(('error',slot,exc))
    else:
        events.put(('done',slot,None))



def persist_streamed(kind, job, buffer, value):
    if kind=='product':
        buffer.append(value['_product'],value['report'],value['payload'])
    elif kind=='probe':
        buffer.save(job['site'],value)
    else:
        return False
    return True


def finish_received(db, kind, job, buffer, value):
    if kind=='done':
        # Native completion is verified before coalescing the final buffered
        # products and batch finalization into one owner transaction.
        buffer.flush(finish=True)
        return
    buffer.__exit__(None,None,None)
    if kind=='site_result':
        if value.get('budget_interrupted'):
            database.growth_request_stop(db,'time_limit')
        else:database.growth_finish_crem_site(db,job)

def worker_loop(db, cfg, iteration):
    from graft.stages import combichem_3d as stage
    from graft.chemistry.combichem3d import cycles
    signal.signal(signal.SIGINT,signal.SIG_IGN)
    signal.signal(signal.SIGTERM,signal.SIG_DFL)
    hosts = assigned_hosts(cfg,cfg['slurm-worker-index'])
    clients = [SlurmSearch(host,cfg) for host in hosts]
    context = NodeEvaluation(clients[0])
    frame_probe,frame_mcs=clients[0].probe,clients[0].select_mcs
    events = Queue(maxsize=max(2,2*len(clients)))
    active, buffers = {}, {}
    available = list(range(len(clients)))
    deferred = None
    failure = None
    library = None
    deadline = database.growth_run_info(db)['deadline']

    def bookkeeping(job):
        nonlocal library
        if job['kind']=='input':
            row = database.growth_parent(db,job['parent_pose'])
            parent = stage.restore_parent(row)
            properties,passed,rejected = context.evaluate(parent)
            baseline_pose = Chem.AddHs(parent,addCoords=True)
            baseline = context.check(baseline_pose)
            baseline.update(kind='baseline',reason='Input pose before growth; reported separately, not silently subtracted',
                            filter_rejections=rejected,generated_hydrogens=baseline_pose.GetNumAtoms()-parent.GetNumAtoms())
            database.growth_save_input(db,job['parent_pose'],properties,passed and baseline['passed'],baseline,
                prune=cfg['prune-intermediates'] and not passed,
                pose_data=dict(molblock=Chem.MolToMolBlock(baseline_pose),
                               history=stage.provenance.snapshot(baseline_pose,row['history'])))
        elif job['kind']=='frame':
            cycles.prepare_next_frame(db,iteration,cfg,context,deadline,probe_fn=frame_probe,mcs_fn=frame_mcs)
        elif job['kind'] in ('crem_pool','crem_select'):
            from graft.stages.crem_selection import run_job
            if job['kind']=='crem_pool':
                # Every other owner releases idle native sessions while waiting
                # at this DB barrier, so this phase can use the whole allocation.
                for client in clients:client.close()
                from graft.stages.combichem_slurm_planning import pool_chunks
                with pool_chunks(cfg) as mapper:
                    run_job(db,cfg,job,deadline,map_chunks=mapper)
            else:
                run_job(db,cfg,job,deadline)
        elif job['kind']=='plan':
            if cfg.get('generation-backend')=='crem':
                from graft.chemistry.combichem3d.crem_growth import plan_parent, candidate_sites
                if cfg.get('crem-selection'):
                    row=database.growth_parent(db,job['parent_pose'])
                    parent=stage.restore_parent(row)
                    database.growth_prepare_crem_sites(db,job['parent_pose'],candidate_sites(parent,row['history']))
                    return
                # Planning runs only after active batches drain. Spread its
                # expensive CReM requests across the owner's assigned nodes.
                client=clients[job['parent_pose'] % len(clients)]
                plan_parent(db,job,cfg,context,deadline,probe_fn=client.probe,
                            candidates_fn=client.crem_candidates)
            else:
                if library is None:library,_ = stage.load_library(cfg['sidechain-library'],cfg)
                stage.plan_parent(db,job,cfg,library,context,deadline,probe_fn=frame_probe)
        else:
            raise ValueError(f'Unexpected planning job: {job["kind"]}')

    def receive(event):
        nonlocal failure
        kind,slot,value = event
        if not persist_streamed(kind,active[slot],buffers[slot],value):
            # Remove a consumed terminal message before persistence: if that
            # write fails, recovery retains its journal/claim, and the error
            # drain must not wait for a second terminal message for this slot.
            buffer,job = buffers.pop(slot),active.pop(slot)
            finish_received(db,kind,job,buffer,value)
            if kind not in ('done','site_result'):
                failure = failure or value
                database.growth_request_stop(db,'worker_error')
            available.append(slot)

    logger.info('Slurm local claim owner=%s calculator_slots=%s hosts=%s',os.getpid(),len(clients),hosts)
    try:
        with ThreadPoolExecutor(max_workers=len(clients)) as executor:
            try:
                while True:
                    # Bound each pass by the queue capacity so stop checks are
                    # serviced even while readers continuously publish results.
                    # Process received work before contending for a new claim.
                    for _ in range(events.maxsize):
                        try:
                            event = events.get_nowait()
                        except Empty:
                            break
                        receive(event)
                    stopping = failure is not None or database.growth_should_stop(db)
                    if deferred is not None and not active and not stopping:
                        bookkeeping(deferred)
                        deferred = None
                    exhausted = False
                    while available and deferred is None and not stopping:
                        # Results may arrive during a claim or synchronous
                        # selection. Yield between admissions, not only after
                        # all available calculator slots have been filled.
                        if not events.empty():
                            break
                        job = database.growth_claim(db,iteration,cfg['batch-size'],os.getpid())
                        if job is None:
                            exhausted = True
                            break
                        if job['kind']=='wait':
                            # Persistent idle connections otherwise occupy pure
                            # node processes and starve global 2D pool requests.
                            for slot in available:clients[slot].close()
                            break
                        if job['kind']=='crem_select':
                            # Selection owns no calculator connection. Publish
                            # the next reserved batch while existing searches
                            # run, otherwise every owner drains after one batch
                            # and its remaining node slots stay idle.
                            bookkeeping(job)
                            stopping = database.growth_should_stop(db)
                            continue
                        if job['kind'] in ('input','frame','plan','crem_pool'):
                            deferred = job
                            break
                        slot = available.pop()
                        row = database.growth_parent(db,job['parent_pose'])
                        buffer = (ProbeBuffer(db,job['parent_pose'],cfg,site=job['site'])
                                  if job['kind']=='crem_site' else ResultBuffer(db,job,cfg))
                        buffer.__enter__()
                        executor.submit(calculate,clients[slot],slot,job,row,deadline,events)
                        active[slot] = job
                        buffers[slot] = buffer
                    if not active:
                        if stopping or exhausted:break
                        if deferred is None:time.sleep(.05)
                        continue
                    receive(events.get())
            except BaseException:
                # Drain network readers before executor shutdown. A full event
                # queue must never deadlock shutdown or discard received poses.
                try:
                    database.growth_request_stop(db,'worker_error')
                except Exception:
                    logger.exception('Cannot persist stop request; draining received results')
                while active:
                    kind,slot,value = events.get()
                    try:
                        if not persist_streamed(kind,active[slot],buffers[slot],value):
                            buffers[slot].__exit__(None,None,None)
                            if kind=='done':database.growth_finish_batch(db,active[slot])
                            elif kind=='site_result' and not value.get('budget_interrupted'):
                                database.growth_finish_crem_site(db,active[slot])
                    except Exception:
                        logger.exception('Result persistence failed while draining; durable journal retained')
                    finally:
                        if kind not in ('product','probe'):del buffers[slot],active[slot]
                raise
        if failure is not None:raise failure
    except BaseException:
        logger.exception('Slurm local claim owner failed; claims/results retained')
        try:
            database.growth_log_event(db,'worker_error',dict(reason=traceback.format_exc(),owner=os.getpid()))
            database.growth_request_stop(db,'worker_error')
        except Exception:
            logger.exception('Cannot persist worker diagnostic; claims/journals retained')
        raise
    finally:
        for client in clients:client.close()
