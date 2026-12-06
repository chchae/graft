"""Read-only workflow/native completion policy shared by stage owners.

No stage launches, claims or result writes occur in these predicates.
The driver keeps compatibility entry points and supplies its current callbacks.
"""
from pathlib import Path
from graft import database
from graft.paths import iteration_directory, stage_directory, stage_in_iteration



def reference_work_pending(args):
    if getattr(args, 'prime_gbsa_enabled', True) and database.reference_prime_gbsa_completion_reason(args.db_path) is not None or (not getattr(args, 'prime_gbsa_enabled', True) and database.has_running_prime_gbsa(args.db_path, 0)) or (stage_directory(args.output, 0, 'prime_gbsa') / 'prime_gbsa_job.json').exists():
        return True
    saved_md = database.md_gbsa_selection(args.db_path, 0)
    if saved_md is not None or (getattr(args, 'md_gbsa_enabled', False) and database.md_gbsa_rows(args.db_path, 0)):
        if database.md_gbsa_completion_reason(args.db_path, 0, minimum=1 if getattr(args, 'md_gbsa_enabled', False) else 0) is not None:
            return True
    from graft.amber_gbsa import load_job
    if load_job(stage_directory(args.output, 0, 'amber_gbsa')) is not None:
        return True
    if getattr(args, 'amber_gbsa_enabled', False):
        return database.amber_completion_reason(args.db_path, 0, args.target_count) is not None or load_job(stage_directory(args.output, 0, 'amber_gbsa')) is not None
    return False


def external_completion_reason(args, iteration, stage):
    """Do not advance past live or uncertain native work, even with stale scores."""
    recovering_prime = stage == 'prime_gbsa-recovery'
    if stage == 'prime_gbsa-recovery':
        stage = 'prime_gbsa'
    if stage == 'amber-gbsa-recovery':
        stage = 'amber-gbsa'
    if stage == 'amber-gbsa':
        from graft.amber_gbsa import load_job
        if load_job(stage_directory(args.output, iteration, 'amber_gbsa')) is not None:
            return 'Amber remote submission still requires recovery'
        return None
    if stage not in {'ligprep', 'glide', 'prime_gbsa'}:
        return None
    from graft import schrodinger_guard as guard
    from graft.ligprep_recovery import load_job as load_ligprep
    from graft.prime_gbsa_async import load_job as load_prime
    from graft.amber_gbsa import load_job as load_amber
    directory = iteration_directory(args.output, iteration)
    try:
        if stage == 'prime_gbsa' and (not recovering_prime) and (load_amber(stage_in_iteration(directory, 'amber_gbsa')) is not None):
            return 'Amber remote submission still requires recovery'
        if stage == 'ligprep' and load_ligprep(stage_in_iteration(directory, 'ligprep')) is not None:
            return 'LigPrep submission still requires recovery'
        if stage == 'prime_gbsa' and load_prime(stage_in_iteration(directory, 'prime_gbsa')) is not None:
            return 'prime_gbsa queue still requires recovery'
        if stage == 'glide':
            from graft.glide_recovery import supervisor_completion_reason
            return supervisor_completion_reason(stage_in_iteration(directory, 'glide'), args, queries=guard)
        jobs = guard.active_jobs(args.schrodinger)
    except Exception as exc:
        return f'cannot verify JobServer completion: {exc}'
    directory = stage_in_iteration(directory, stage).resolve()
    for job in jobs:
        launch = job.get('spec', {}).get('launchParams', {}).get('launchDirectory')
        belongs = launch and Path(launch).resolve().is_relative_to(directory) or str(directory) + '/' in job.get('commandLine', '')
        if belongs:
            return f"external job still active: {job['jobId']}"
    return None


def choose_iteration(args, requested=None, *, reference_pending=None, external=None):
    """Select once; every worker receives the same explicit iteration."""
    reference_pending = (lambda *a: reference_work_pending(*a)) if reference_pending is None else reference_pending
    external = (lambda *a: external_completion_reason(*a)) if external is None else external
    if requested is not None:
        if not 0 <= requested <= args.max_iteration:
            raise ValueError(f'Iteration must be between 0 and {args.max_iteration}.')
        return requested
    if reference_pending(args):
        return 0
    pending_crem = database.crem_pending_iteration(args.db_path)
    if pending_crem is not None:
        return pending_crem
    with database.connect(args.db_path) as conn:
        latest_retry = database.latest_compound_iteration(conn)
    retry_stages = ('prime_gbsa', 'md_gbsa') if getattr(args, 'prime_gbsa_enabled', True) else ('md_gbsa',)
    if latest_retry is not None and any((database.score_retry_requests(args.db_path, latest_retry, stage) for stage in retry_stages)):
        return latest_retry
    with database.connect(args.db_path) as conn:
        iterations = database.generated_iterations(conn)
    iterations = sorted(set(iterations) | set(database.crem_iterations(args.db_path)))
    for iteration in iterations:
        if database.md_gbsa_selection(args.db_path, iteration) is not None and database.md_gbsa_completion_reason(args.db_path, iteration, minimum=1 if getattr(args, 'md_gbsa_enabled', False) and getattr(args, 'generation_method', None) != 'crem' else 0):
            return iteration
        from graft.glide_local_cleanup import pending_cleanup
        if pending_cleanup(stage_directory(args.output, iteration, 'glide')):
            return iteration
        from graft.amber_gbsa import load_job
        if load_job(stage_directory(args.output, iteration, 'amber_gbsa')) is not None:
            return iteration
        from graft.prime_gbsa_async import load_job as load_prime
        if not getattr(args, 'prime_gbsa_enabled', True) and load_prime(stage_directory(args.output, iteration, 'prime_gbsa')) is not None:
            return iteration
        if database.generation_completion_reason(args, iteration, 0) is not None:
            return iteration
        if not getattr(args, 'prime_gbsa_enabled', True) and getattr(args, 'schrodinger', None) is not None and (external(args, iteration, 'glide') is not None):
            return iteration
    latest = max(iterations, default=0)
    crem = database.crem_generation(args.db_path, latest)
    if crem and crem['population_count'] == 0:
        return None
    if latest and getattr(args, 'md_gbsa_enabled', False) and (database.md_gbsa_selection(args.db_path, latest) is None):
        return latest
    following = latest + 1
    return following if following <= args.max_iteration else None
