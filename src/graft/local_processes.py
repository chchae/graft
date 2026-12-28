"""CPU admission and ordered maps for local, SQLite-free calculators."""
from concurrent.futures import ProcessPoolExecutor
from collections import deque
from itertools import islice
import multiprocessing
import os


def worker_count(limit, tasks):
    try:
        available = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        available = os.cpu_count() or 1
    return min(limit, max(1, available), tasks)


def process_pool(workers, **options):
    """Start fresh interpreters without inheriting the stage's DB handles or locks."""
    methods = multiprocessing.get_all_start_methods()
    context = multiprocessing.get_context('forkserver' if 'forkserver' in methods else 'spawn')
    return ProcessPoolExecutor(max_workers=workers, mp_context=context, **options)


def ordered_map(pool, calculate, inputs, workers, *, chunksize=1):
    """Keep a bounded number of chunks submitted and yield in input order."""
    chunks = iter(lambda: tuple(islice(inputs, chunksize)), ())
    pending = deque(
        pool.submit(_calculate_chunk, calculate, chunk)
        for chunk in islice(chunks, 2 * workers)
    )
    while pending:
        result = pending.popleft().result()
        chunk = next(chunks, ())
        if chunk:
            pending.append(pool.submit(_calculate_chunk, calculate, chunk))
        yield from result


def _calculate_chunk(calculate, chunk):
    return [calculate(task) for task in chunk]


def calculate_batch(calculate, inputs, cpus):
    if isinstance(cpus, bool) or not isinstance(cpus, int) or cpus < 1:
        raise ValueError('sa-score-cpus must be a positive integer')
    workers = worker_count(cpus, len(inputs))
    if workers < 2:
        return list(map(calculate, inputs))
    chunksize = max(1, len(inputs) // (workers * 4))
    with process_pool(workers) as pool:
        return list(ordered_map(pool, calculate, iter(inputs), workers, chunksize=chunksize))
