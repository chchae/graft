"""SQLite workflow-state API."""
import sqlite3
import math
import time
from contextlib import contextmanager
from collections.abc import Iterable, Iterator
import fcntl
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from graft import _core
from graft.states import CompoundState as State
from graft.states import GrowthTaskState as Growth
from graft.states import GlideRetryState as GlideRetry

import sys

# Explicit call-scoped hooks keep existing monkeypatch/recovery bindings intact.
_compatibility_api = sys.modules[__name__]
from graft._persistence.legacy_hooks import LegacyDatabaseHooks
_legacy_hooks = LegacyDatabaseHooks(lambda: _compatibility_api._core)
_standard_canonicalize_smiles = _core.canonicalize_smiles


RDK_DESCRIPTOR_TYPES = {
    'rdk_sa_score': 'REAL', 'rdk_qed': 'REAL', 'rdk_mw': 'REAL',
    'rdk_clogp': 'REAL', 'rdk_tpsa': 'REAL', 'rdk_hbd': 'INTEGER',
    'rdk_hba': 'INTEGER', 'rdk_rotatable_bonds': 'INTEGER',
    'rdk_formal_charge': 'INTEGER', 'rdk_heavy_atoms': 'INTEGER',
    'rdk_aromatic_rings': 'INTEGER', 'rdk_fraction_csp3': 'REAL',
    'rdk_ro5_violations': 'INTEGER', 'rdk_veber_pass': 'INTEGER',
    'rdk_pains_alerts': 'INTEGER', 'rdk_brenk_alerts': 'INTEGER',
}


def score_retry_requests(path, iteration, stage):
    from graft._persistence import md
    return md.score_retry_requests(path, iteration, stage, _api=_compatibility_api)


def _ensure_score_retry_schema(conn):
    from graft._persistence import md
    return md._ensure_score_retry_schema(conn, _api=_compatibility_api)


def _md_retry_policy(conn, iteration):
    from graft._persistence import md
    return md._md_retry_policy(conn, iteration, _api=_compatibility_api)


def _request_md_retries(conn, iteration):
    'One durable retry per selected compound, independent of driver restarts.'
    from graft._persistence import md
    return md._request_md_retries(conn, iteration, _api=_compatibility_api)


def enable_md_cycle_retries(path, iteration):
    'Adopt one in-cycle retry without changing frozen science or native jobs.'
    from graft._persistence import md
    return md.enable_md_cycle_retries(path, iteration, _api=_compatibility_api)


def request_md_cycle_retries(path, iteration):
    from graft._persistence import md
    return md.request_md_cycle_retries(path, iteration, _api=_compatibility_api)


def request_authorized_md_retries(path, iteration, compound_ids):
    'Queue explicit operator retries; workers still prove native termination.'
    from graft._persistence import md
    return md.request_authorized_md_retries(path, iteration, compound_ids, _api=_compatibility_api)


def restart_unstarted_md_selection(path, iteration, expected, settings, evidence, backup):
    'Explicit operator recovery of an all-failed supervisor-startup selection.\n\nCaller holds driver/all-stage locks, verifies remote journals and archives\nlocal progress before starting the fresh run. Never an automatic retry.'
    from graft._persistence import md
    return md.restart_unstarted_md_selection(path, iteration, expected, settings, evidence, backup, _api=_compatibility_api)


def _completed_md_ids(conn, iteration):
    from graft._persistence import md
    return md._completed_md_ids(conn, iteration, _api=_compatibility_api)


def completed_md_ids(path, iteration):
    from graft._persistence import md
    return md.completed_md_ids(path, iteration, _api=_compatibility_api)


def insert_reference_compounds(conn, references):
    'Import supplied finite reference energies independently of execution settings.'
    from graft._persistence import reporting
    return reporting.insert_reference_compounds(conn, references, _api=_compatibility_api)


def reference_score_records(path):
    'Original reference identities and committed ensembles for file export.'
    from graft._persistence import reporting
    return reporting.reference_score_records(path, _api=_compatibility_api)


def mark_reference_cache_import(conn):
    'A failed initialization must retry cache restoration before any claims.'
    from graft._persistence import reporting
    return reporting.mark_reference_cache_import(conn, _api=_compatibility_api)


def reference_cache_import_pending(path):
    from graft._persistence import reporting
    return reporting.reference_cache_import_pending(path, _api=_compatibility_api)


def _finish_reference_cache_import(conn):
    from graft._persistence import reporting
    return reporting._finish_reference_cache_import(conn, _api=_compatibility_api)


def finish_reference_cache_import(path):
    from graft._persistence import reporting
    return reporting.finish_reference_cache_import(path, _api=_compatibility_api)


def restore_reference_score_records(path, updates, md):
    'Atomically seed only fresh reference rows; never alter live scientific work.'
    from graft._persistence import reporting
    return reporting.restore_reference_score_records(path, updates, md, _api=_compatibility_api)


def reset_latest_glide_after_native_retirement(path, iteration, backup):
    'Explicit maintenance only; caller holds stage locks and verifies native retirement.\n\nArchive the owned Glide directory separately. Never invoke automatically.\nKeep upstream science and every earlier iteration; refuse downstream science.'
    from graft._persistence import glide
    return glide.reset_latest_glide_after_native_retirement(path, iteration, backup, _api=_compatibility_api)


def restart_calculation_stage(path, iteration):
    'The latest cycle resumes at its last entered GBSA stage, never by folder alone.'
    from graft._persistence import generation
    return generation.restart_calculation_stage(path, iteration, _api=_compatibility_api)


def running_calculation_stages(path, iteration):
    from graft._persistence import generation
    return generation.running_calculation_stages(path, iteration, _api=_compatibility_api)


def request_latest_score_retries(args, requested=None):
    'Prime retries on restart; MD has one retry for the entire cycle.'
    from graft._persistence import generation
    return generation.request_latest_score_retries(args, requested, _api=_compatibility_api)


def finish_score_retry(path, iteration, stage, cid, token, *, rearm=True):
    'Rearm only the requested missing score; leave successful results intact.'
    from graft._persistence import generation
    return generation.finish_score_retry(path, iteration, stage, cid, token, rearm=rearm, _api=_compatibility_api)


def ensure_rdkit_descriptor_columns(conn):
    'Add nullable properties without replacing rows, results or active claims.'
    from graft._persistence import foundation
    return foundation.ensure_rdkit_descriptor_columns(conn, _api=_compatibility_api)


def ensure_druglike_selection_ownership(conn):
    'Retain iteration ownership after manual deletion of compound rows.\n\nBackfill only from surviving compounds during the non-destructive schema\nmigration. Already orphaned legacy rows remain unattributed, never guessed.'
    from graft._persistence import foundation
    return foundation.ensure_druglike_selection_ownership(conn, _api=_compatibility_api)


def connect(path: str | Path) -> sqlite3.Connection:
    return _core.open_sqlite(Path(path))


def distribution_snapshot(path, iteration=None):
    'Read one consistent diagnostic snapshot, without migrations or claims.'
    from graft._persistence import reporting
    return reporting.distribution_snapshot(path, iteration, _api=_compatibility_api)


def lock_path(path: str | Path, suffix: str) -> Path:
    """Keep workflow locks beside the project SQLite file in its output folder."""
    db_path = Path(path).expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path.with_name(f"{db_path.name}.{suffix}.lock")


def migrate_project_database(legacy_path: str | Path, path: str | Path) -> bool:
    'Copy a legacy DB to the output directory, including committed WAL data.'
    from graft._persistence import foundation
    return foundation.migrate_project_database(legacy_path, path, _api=_compatibility_api)


def initialize(
    project_toml: str | Path, schrodinger: str | Path | None = None
) -> SimpleNamespace:
    return _core.configure_project(project_toml, Path(schrodinger) if schrodinger else None)


@contextmanager
def stage_lock(path: str | Path, stage: str) -> Iterator[None]:
    """Prevent overlapping local invocations of one project stage."""
    lock_file = lock_path(path, f"{stage}.driver").open("a")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock_file.close()
        raise RuntimeError(f"Stage {stage} is already running for {path}") from exc
    try:
        yield
    finally:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        lock_file.close()


def set_state(
    path: str | Path,
    ids: Iterable[int],
    state: str,
    failed_stage: str | None = None,
    failure_message: str | None = None,
) -> None:
    from graft._persistence import foundation
    return foundation.set_state(path, ids, state, failed_stage, failure_message, _api=_compatibility_api)


def claim_compounds(
    path: str | Path,
    ids: Iterable[int],
    expected_state: str | tuple[str, ...],
    claimed_state: str,
) -> list[int]:
    'Atomically transition eligible compounds and return claimed IDs.'
    from graft._persistence import foundation
    return foundation.claim_compounds(path, ids, expected_state, claimed_state, _api=_compatibility_api)


def find_iteration(stage: str, path: str | Path) -> int | None:
    from graft._persistence import foundation
    return foundation.find_iteration(stage, path, _api=_compatibility_api)


_PRE_DOCKING_STATES = {
    State.GENERATED, State.SYNTHETIC_RUNNING, State.LIGPREP_RUNNING,
    State.LIGPREPPED, State.GLIDE_RUNNING,
}


def _iteration_rows(conn, iteration):
    from graft._persistence import generation
    return generation._iteration_rows(conn, iteration, _api=_compatibility_api)


def _crem_record(conn, iteration):
    from graft._persistence import generation
    return generation._crem_record(conn, iteration, _api=_compatibility_api)


def crem_generation(path, iteration):
    from graft._persistence import generation
    return generation.crem_generation(path, iteration, _api=_compatibility_api)


def crem_iterations(path):
    from graft._persistence import generation
    return generation.crem_iterations(path, _api=_compatibility_api)


def crem_pending_iteration(path):
    from graft._persistence import generation
    return generation.crem_pending_iteration(path, _api=_compatibility_api)


def _generation_readiness_reason(conn, iteration, target_count):
    from graft._persistence import generation
    return generation._generation_readiness_reason(conn, iteration, target_count, _api=_compatibility_api)


def generation_readiness_reason(path, iteration, target_count):
    from graft._persistence import generation
    return generation.generation_readiness_reason(path, iteration, target_count, _api=_compatibility_api)


def freeze_crem_generation(path, iteration, plan):
    'Pin inputs and parents before calculator claims; never convert live work.'
    from graft._persistence import generation
    return generation.freeze_crem_generation(path, iteration, plan, _api=_compatibility_api)


def crem_parent_poses(path, iteration, count):
    'Return the preceding elites with their original fixed-frame provenance.'
    from graft._persistence import generation
    return generation.crem_parent_poses(path, iteration, count, _api=_compatibility_api)


def crem_parent_selection(path, iteration, count):
    'Choose one finite score source in priority order, never mix energies.'
    from graft._persistence import generation
    return generation.crem_parent_selection(path, iteration, count, _api=_compatibility_api)


def project_smiles(path):
    from graft._persistence import generation
    return generation.project_smiles(
        path, _api=_compatibility_api,
        parallel=_core.canonicalize_smiles is _standard_canonicalize_smiles,
    )


def crem_parent_docking_scores(path, iteration, ids):
    'Require exact preceding-iteration parent identities and finite Glide scores.'
    from graft._persistence import generation
    return generation.crem_parent_docking_scores(path, iteration, ids, _api=_compatibility_api)


def crem_parent_mapping_cache(path, iteration):
    from graft._persistence import generation
    return generation.crem_parent_mapping_cache(path, iteration, _api=_compatibility_api)


def save_crem_parent_mapping(path, iteration, fingerprint, compound_id, result):
    from graft._persistence import generation
    return generation.save_crem_parent_mapping(path, iteration, fingerprint, compound_id, result, _api=_compatibility_api)


def crem_glide_references(path, iteration):
    'Read only the immutable parent-specific protocol; legacy plans keep their inputs.'
    from graft._persistence import generation
    return generation.crem_glide_references(path, iteration, _api=_compatibility_api)


def validate_crem_parent_assignments(path, iteration):
    from graft._persistence import generation
    return generation.validate_crem_parent_assignments(path, iteration, _api=_compatibility_api)


def growth_pipeline_results(path, iteration):
    """Stream a deterministic representative of each passing generated identity."""
    import json
    with growth_connection(path) as conn:
        for smiles,block,history,props in conn.execute(
                'SELECT c.smiles,p.molblock,p.history,p.properties FROM combichem3d_pose p '
                'JOIN compound c ON c.id=p.compound_id WHERE p.id IN '
                '(SELECT MIN(id) FROM combichem3d_pose WHERE generated=1 AND output_passed=1 '
                'AND iteration=? GROUP BY compound_id) ORDER BY p.id', (iteration,)):
            yield dict(smiles=smiles,molblock=block,history=json.loads(history),properties=json.loads(props))


def import_crem_results(path, iteration, records, stop_reason):
    'Atomically publish raw novel identities, provenance and completion, even below target.'
    from graft._persistence import generation
    return generation.import_crem_results(
        path, iteration, records, stop_reason, _api=_compatibility_api,
        parallel=_core.canonicalize_smiles is _standard_canonicalize_smiles,
    )


def _docking_completion_reason(rows, target_count, conn=None, iteration=None):
    from graft._persistence import scoring
    return scoring._docking_completion_reason(rows, target_count, conn, iteration, _api=_compatibility_api)


def docking_completion_reason(path, iteration, target_count):
    'Wait for the entire iteration, including retryable upstream work.'
    from graft._persistence import scoring
    return scoring.docking_completion_reason(path, iteration, target_count, _api=_compatibility_api)


def stage_is_running(path, stage):
    from graft._persistence import scoring
    return scoring.stage_is_running(path, stage, _api=_compatibility_api)


def upstream_completion_reason(path, iteration, target_count, stage,
                               synthetic_enabled=False):
    'Require a full iteration and finished upstream workers before starting.'
    from graft._persistence import scoring
    return scoring.upstream_completion_reason(path, iteration, target_count, stage, synthetic_enabled, _api=_compatibility_api)


def reset_unsubmitted_prime_gbsa(path, iteration, protected_ids=()):
    'Recover claims without a durable submission; caller holds prime_gbsa lock.'
    from graft._persistence import scoring
    return scoring.reset_unsubmitted_prime_gbsa(path, iteration, protected_ids, _api=_compatibility_api)


def _attraction_policy(conn, iteration, stage):
    from graft._persistence import scoring
    return scoring._attraction_policy(conn, iteration, stage, _api=_compatibility_api)


def attraction_policy(path, iteration, stage):
    from graft._persistence import scoring
    return scoring.attraction_policy(path, iteration, stage, _api=_compatibility_api)


def freeze_glide_pose_policy(path, iteration, point):
    'Freeze pose selection once; already scored iterations retain legacy reduction.'
    from graft._persistence import scoring
    return scoring.freeze_glide_pose_policy(path, iteration, point, _api=_compatibility_api)


def _attraction_input_rows(conn, iteration):
    from graft._persistence import scoring
    return scoring._attraction_input_rows(conn, iteration, _api=_compatibility_api)


def attraction_input_rows(path, iteration):
    from graft._persistence import scoring
    return scoring.attraction_input_rows(path, iteration, _api=_compatibility_api)


def _attraction_stage_started(conn, iteration, stage):
    from graft._persistence import scoring
    return scoring._attraction_stage_started(conn, iteration, stage, _api=_compatibility_api)


def attraction_stage_started(path, iteration, stage):
    from graft._persistence import scoring
    return scoring.attraction_stage_started(path, iteration, stage, _api=_compatibility_api)


def freeze_attraction_policy(path, iteration, stage, point, distances, source=None, source_sha256=None,
                             expected_rows=None):
    "Freeze a stage's pose preference before atomic candidate ranking/claims."
    from graft._persistence import scoring
    return scoring.freeze_attraction_policy(path, iteration, stage, point, distances, source, source_sha256, expected_rows, _api=_compatibility_api)


def _attraction_order(conn, iteration, stage, rows):
    "Stable two-tier preference; retain the caller's scientific score order."
    from graft._persistence import scoring
    return scoring._attraction_order(conn, iteration, stage, rows, _api=_compatibility_api)


def attraction_order_ids(path, iteration, stage, ids):
    from graft._persistence import scoring
    return scoring.attraction_order_ids(path, iteration, stage, ids, _api=_compatibility_api)


def _score_diverse_rows(conn, iteration, stage, ranked, count):
    'Preserve contact tiers and score-source order while diversifying each tier.'
    from graft._persistence import scoring
    return scoring._score_diverse_rows(conn, iteration, stage, ranked, count, _api=_compatibility_api)


def _stage_selected_rows(conn, iteration, stage, ranked, count, *, freeze=False):
    'Amber/Prime shortlist ownership, independent of claims and partial results.'
    from graft._persistence import scoring
    return scoring._stage_selected_rows(conn, iteration, stage, ranked, count, freeze=freeze, _api=_compatibility_api)


def amber_keep_count(args):
    from graft._persistence import scoring
    return scoring.amber_keep_count(args, _api=_compatibility_api)


def generation_completion_reason(args, iteration, elite_count):
    from graft._persistence import scoring
    return scoring.generation_completion_reason(args, iteration, elite_count, _api=_compatibility_api)


def _amber_rows(conn, iteration, keep_count=None, *, freeze=False):
    from graft._persistence import scoring
    return scoring._amber_rows(conn, iteration, keep_count, freeze=freeze, _api=_compatibility_api)


def _remember_amber_failure(conn, cid, message):
    from graft._persistence import scoring
    return scoring._remember_amber_failure(conn, cid, message, _api=_compatibility_api)


def _amber_failure_ids(conn, iteration):
    from graft._persistence import scoring
    return scoring._amber_failure_ids(conn, iteration, _api=_compatibility_api)


def _amber_completion_reason(conn, iteration, target_count, keep_count=500):
    from graft._persistence import scoring
    return scoring._amber_completion_reason(conn, iteration, target_count, keep_count, _api=_compatibility_api)


def amber_completion_reason(path, iteration, target_count, keep_count=500):
    from graft._persistence import scoring
    return scoring.amber_completion_reason(path, iteration, target_count, keep_count, _api=_compatibility_api)


def _prime_ranked_rows(conn, iteration, rows, amber_keep_count):
    from graft._persistence import scoring
    return scoring._prime_ranked_rows(conn, iteration, rows, amber_keep_count, _api=_compatibility_api)


def prime_selection_rows(path, iteration, count, amber_keep_count=None):
    from graft._persistence import scoring
    return scoring.prime_selection_rows(path, iteration, count, amber_keep_count, _api=_compatibility_api)


def claim_amber_candidates(path, iteration, target_count, keep_count=500):
    'Atomically rank the final Glide top-N, then claim its unscored members.'
    from graft._persistence import scoring
    return scoring.claim_amber_candidates(path, iteration, target_count, keep_count, _api=_compatibility_api)


def reset_unsubmitted_amber(path, iteration):
    'Only call with the Amber stage lock and no durable local submission.'
    from graft._persistence import scoring
    return scoring.reset_unsubmitted_amber(path, iteration, _api=_compatibility_api)


def amber_rankings(path, iteration, keep_count=None):
    from graft._persistence import scoring
    return scoring.amber_rankings(path, iteration, keep_count, _api=_compatibility_api)


def amber_identity_rows(path, iteration, ids):
    from graft._persistence import scoring
    return scoring.amber_identity_rows(path, iteration, ids, _api=_compatibility_api)


def failed_amber_retry_ids(path, iteration, allowed_ids):
    'Select only unscored, terminal Amber failures from an owned finished run.'
    from graft._persistence import scoring
    return scoring.failed_amber_retry_ids(path, iteration, allowed_ids, _api=_compatibility_api)


def store_amber_results(path, iteration, results, allowed_ids, *, retry_run_id=None):
    'Validate the whole batch before committing; never overwrite Prime/FEP scores.'
    from graft._persistence import scoring
    return scoring.store_amber_results(path, iteration, results, allowed_ids, retry_run_id=retry_run_id, _api=_compatibility_api)


def _prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count=None, *, freeze=False):
    from graft._persistence import scoring
    return scoring._prime_gbsa_candidates(conn, iteration, count, target_count, amber_keep_count, freeze=freeze, _api=_compatibility_api)


def prime_gbsa_candidates(path: str | Path, iteration: int, count: int,
                      target_count: int = 1, amber_keep_count=None) -> list[int]:
    'Select unscored final top-N only after all upstream work has finished.'
    from graft._persistence import scoring
    return scoring.prime_gbsa_candidates(path, iteration, count, target_count, amber_keep_count, _api=_compatibility_api)


def claim_prime_gbsa_candidates(path, iteration, count, target_count, amber_keep_count=None):
    'Check completion, rank and claim in one SQLite write transaction.'
    from graft._persistence import scoring
    return scoring.claim_prime_gbsa_candidates(path, iteration, count, target_count, amber_keep_count, _api=_compatibility_api)


def iteration_completion_reason(path, iteration, target_count, input_count, elite_count, amber_keep_count=None,
                                *, prime_enabled=True):
    'Return a blocking reason until docking and all selected GBSA work finish.\n\nTerminal failures count as processed, but cannot supply an elite. Docked\ncompounds outside the final top-N need no GBSA result. A single SQLite read\nkeeps the readiness decision consistent with the persisted workflow state.'
    from graft._persistence import scoring
    return scoring.iteration_completion_reason(path, iteration, target_count, input_count, elite_count, amber_keep_count, prime_enabled=prime_enabled, _api=_compatibility_api)


def iteration_prime_gbsa_elites(path, iteration, count):
    'Select lowest finite GBSA scores from exactly the completed iteration.'
    from graft._persistence import scoring
    return scoring.iteration_prime_gbsa_elites(path, iteration, count, _api=_compatibility_api)


def iteration_docking_elites(path, iteration, count):
    'Final finite Glide scores only; preserve the six-field elite interface.'
    from graft._persistence import generation
    return generation.iteration_docking_elites(path, iteration, count, _api=_compatibility_api)


def iteration_scaffold(path, iteration, snapshot=None):
    'Load or atomically initialize an immutable automatic iteration core.'
    from graft._persistence import generation
    return generation.iteration_scaffold(path, iteration, snapshot, _api=_compatibility_api)


def iteration_has_compounds(path, iteration):
    from graft._persistence import generation
    return generation.iteration_has_compounds(path, iteration, _api=_compatibility_api)


def iteration_has_saved_work(path, iteration):
    'Durable work/preparation pins iteration files; timing alone does not.'
    from graft._persistence import generation
    return generation.iteration_has_saved_work(path, iteration, _api=_compatibility_api)


def _deleted_iteration(conn, iteration):
    from graft._persistence import generation
    return generation._deleted_iteration(conn, iteration, _api=_compatibility_api)


def iteration_was_deleted(path, iteration):
    'Zero rows plus evidence of prior compounds; a new zero-row plan is a resume.'
    from graft._persistence import generation
    return generation.iteration_was_deleted(path, iteration, _api=_compatibility_api)


def deleted_crem_recovery_context(path, iteration):
    'Read surviving ownership and timers after manual population deletion.'
    from graft._persistence import generation
    return generation.deleted_crem_recovery_context(path, iteration, _api=_compatibility_api)


def reset_deleted_iteration(path, iteration, backup, report_ids=(), *, allow_deleted_crem=False,
                            delete_existing_crem=False, reconciled_md=None):
    'Under all stage locks, back up SQLite/WAL and reset an owned iteration.\n\nThe caller verifies native jobs and archives working files. Membership IDs\nmust come from saved selection ownership, combichem origins or the original\ndruglike report, never guessed ID ranges. Existing compounds are removed only\nwith delete_existing_crem, for an explicitly requested latest-iteration reset.\nallow_deleted_crem requires verified terminal native/remote jobs and archived\nevidence, either for explicit reconciliation or for the user-directed deletion\nof all rows and the iteration folder. Incomplete or inconsistent runs stop.'
    from graft._persistence import generation
    return generation.reset_deleted_iteration(path, iteration, backup, report_ids, allow_deleted_crem=allow_deleted_crem, delete_existing_crem=delete_existing_crem, reconciled_md=reconciled_md, _api=_compatibility_api)


def reset_deleted_crem_iterations(path, iterations, backup):
    'Explicit recovery when the user deleted *all* generated compound rows.\n\nThe caller must hold the driver/stage locks, verify terminal native/remote\njobs, and archive remaining files. Never called by automatic recovery.\nCompleted MD results are preserved in the required full database backup;\nmissing/uncertain MD results block this operation. Reference rows stay intact.'
    from graft._persistence import generation
    return generation.reset_deleted_crem_iterations(path, iterations, backup, _api=_compatibility_api)


def mark_iteration_workspace_prepared(path, iteration):
    'Checkpoint cleanup before generation so zero-row retries keep their files.'
    from graft._persistence import generation
    return generation.mark_iteration_workspace_prepared(path, iteration, _api=_compatibility_api)


def _mark_iteration_workspace_prepared(conn, iteration):
    from graft._persistence import generation
    return generation._mark_iteration_workspace_prepared(conn, iteration, _api=_compatibility_api)

def _uses_raw_generation(conn, iteration):
    from graft._persistence import generation
    return generation._uses_raw_generation(conn, iteration, _api=_compatibility_api)


def uses_raw_generation(path, iteration):
    from graft._persistence import generation
    return generation.uses_raw_generation(path, iteration, _api=_compatibility_api)


def _validate_druglike_population(conn, iteration):
    'Never reinterpret deleted/replaced rows as an unfinished generation.'
    from graft._persistence import generation
    return generation._validate_druglike_population(conn, iteration, _api=_compatibility_api)


def validate_generation_population(path, iteration, target_count=None):
    'Fail before expensive sampling when a frozen population cannot be resumed.'
    from graft._persistence import generation
    return generation.validate_generation_population(path, iteration, target_count, _api=_compatibility_api)


def druglike_completion_reason(path, iteration):
    from graft._persistence import generation
    return generation.druglike_completion_reason(path, iteration, _api=_compatibility_api)


def _uses_druglike_priority(conn, iteration):
    from graft._persistence import generation
    return generation._uses_druglike_priority(conn, iteration, _api=_compatibility_api)


def uses_druglike_priority(path, iteration):
    from graft._persistence import generation
    return generation.uses_druglike_priority(path, iteration, _api=_compatibility_api)


def _druglike_order(conn, iteration):
    from graft._persistence import generation
    return generation._druglike_order(conn, iteration, _api=_compatibility_api)


def _validate_unstarted_druglike_conversion(conn, iteration):
    from graft._persistence import generation
    return generation._validate_unstarted_druglike_conversion(conn, iteration, _api=_compatibility_api)


def druglike_population(path, iteration):
    from graft._persistence import generation
    return generation.druglike_population(path, iteration, _api=_compatibility_api)


def druglike_report(path, iteration):
    from graft._persistence import generation
    return generation.druglike_report(path, iteration, _api=_compatibility_api)


def apply_druglike_selection(path, iteration, target_count, selections, sa_ratio=1.0,
                             *, priority_only=False, replace_unstarted=False):
    'Freeze assessment atomically; priority mode admits the complete population.\n\nSaved decisions remain unchanged unless explicitly replacing an entirely\nunstarted latest iteration. Caller must hold driver/all-stage locks and back\nup SQLite before that explicit conversion; saved jobs must be absent.'
    from graft._persistence import generation
    return generation.apply_druglike_selection(path, iteration, target_count, selections, sa_ratio, priority_only=priority_only, replace_unstarted=replace_unstarted, _api=_compatibility_api)


def combichem_plan(path, iteration, plan=None):
    'Persist immutable pools/parameters separately from the atomic cursor.'
    from graft._persistence import generation
    return generation.combichem_plan(path, iteration, plan, _api=_compatibility_api)


def _combichem_empty_batches(conn, iteration, revision):
    from graft._persistence import generation
    return generation._combichem_empty_batches(conn, iteration, revision, _api=_compatibility_api)


def combichem_empty_batches(path, iteration, revision=0):
    from graft._persistence import generation
    return generation.combichem_empty_batches(path, iteration, revision, _api=_compatibility_api)


def combichem_plans(path, iteration):
    'Read all tried round plans without changing their scientific provenance.'
    from graft._persistence import generation
    return generation.combichem_plans(path, iteration, _api=_compatibility_api)


def combichem_compound_scaffold(path, compound_id):
    "Recover an elite's actual generation scaffold, including changed attachments."
    from graft._persistence import generation
    return generation.combichem_compound_scaffold(path, compound_id, _api=_compatibility_api)


def advance_combichem_plan(path, iteration, previous, plan, target_count, *, change_attachments=False):
    'Archive a completed/stalled round and atomically install the next plan.'
    from graft._persistence import generation
    return generation.advance_combichem_plan(path, iteration, previous, plan, target_count, change_attachments=change_attachments, _api=_compatibility_api)


def iteration_compound_count(path, iteration):
    from graft._persistence import generation
    return generation.iteration_compound_count(path, iteration, _api=_compatibility_api)


def elite_mcs_was_used(path, supplied):
    'Check durable generation snapshots, excluding the fixed docking row.'
    from graft._persistence import generation
    return generation.elite_mcs_was_used(path, supplied, _api=_compatibility_api)


def prior_generation_exists(path, iteration):
    'Recognize pre-marker generation history as well as current snapshots.'
    from graft._persistence import generation
    return generation.prior_generation_exists(path, iteration, _api=_compatibility_api)


def fixed_generation_scaffold(path, iteration, supplied):
    'Reuse the first pinned scaffold, or the original supplied scaffold.'
    from graft._persistence import generation
    return generation.fixed_generation_scaffold(path, iteration, supplied, _api=_compatibility_api)


def missing_sa_scores(path: str | Path, iteration: int) -> list[tuple[int, str]]:
    from graft._persistence import generation
    return generation.missing_sa_scores(path, iteration, _api=_compatibility_api)


def missing_rdkit_descriptors(path, iteration):
    from graft._persistence import generation
    return generation.missing_rdkit_descriptors(path, iteration, _api=_compatibility_api)


def novel_generated_smiles(path, smiles):
    from graft._persistence import generation
    return generation.novel_generated_smiles(path, smiles, _api=_compatibility_api)


def insert_generated_candidates(path, iteration, target_count, candidates, *, combichem_progress=None, raw=False):
    'Recheck duplicates and atomically cap the iteration at its total target.'
    from graft._persistence import generation
    return generation.insert_generated_candidates(path, iteration, target_count, candidates, combichem_progress=combichem_progress, raw=raw, _api=_compatibility_api)


def store_rdkit_descriptors(path, results):
    'Commit a complete property batch, filling only missing values.'
    from graft._persistence import generation
    return generation.store_rdkit_descriptors(path, results, _api=_compatibility_api)


def apply_sa_filter(path, iteration, target_count, ratio):
    'Freeze final SA selection atomically, before any downstream work starts.\n\nReturn a saved selection, or None for underfilled/legacy started iterations.\nNever modify running work, existing scientific results or failure records.'
    from graft._persistence import generation
    return generation.apply_sa_filter(path, iteration, target_count, ratio, _api=_compatibility_api)


def ligprep_pending_rows(path, iteration, synthetic_enabled):
    'Include only the known missing-input Glide failure for preparation retry.'
    from graft._persistence import generation
    return generation.ligprep_pending_rows(path, iteration, synthetic_enabled, _api=_compatibility_api)


def glide_input_rotatable_bonds(path, iteration):
    'Original Glide population, including completed/failed docking on restart.\n\nExclude upstream rejects/failures. Each original ID contributes once, regardless\nof its prepared state count or whether its reference group is already complete.'
    from graft._persistence import glide
    return glide.glide_input_rotatable_bonds(path, iteration, _api=_compatibility_api)


def glide_pending_rows(path, iteration):
    'Priority order also orders reference groups by their best pending molecule.'
    from graft._persistence import glide
    return glide.glide_pending_rows(path, iteration, _api=_compatibility_api)


def _ensure_glide_license_retry(conn):
    from graft._persistence import glide
    return glide._ensure_glide_license_retry(conn, _api=_compatibility_api)


def _glide_license_inspection_pending(conn, iteration):
    from graft._persistence import glide
    return glide._glide_license_inspection_pending(conn, iteration, _api=_compatibility_api)


def glide_license_inspection_pending(path, iteration):
    from graft._persistence import glide
    return glide.glide_license_inspection_pending(path, iteration, _api=_compatibility_api)


def begin_glide_license_inspection(path, iteration, reference_id, source_job_id):
    'Fence downstream atomic claims before slow native failure/input inspection.'
    from graft._persistence import glide
    return glide.begin_glide_license_inspection(path, iteration, reference_id, source_job_id, _api=_compatibility_api)


def _check_glide_license_admission(conn, iteration):
    from graft._persistence import glide
    return glide._check_glide_license_admission(conn, iteration, _api=_compatibility_api)


def enqueue_glide_license_retries(path, iteration, reference_id, source_job_id, tasks):
    'Freeze proven failed prepared-state ranges without resetting compounds.'
    from graft._persistence import glide
    return glide.enqueue_glide_license_retries(path, iteration, reference_id, source_job_id, tasks, _api=_compatibility_api)


def glide_license_retries(path, iteration, *, pending_only=True, state=None, task_id=None):
    from graft._persistence import glide
    return glide.glide_license_retries(path, iteration, pending_only=pending_only, state=state, task_id=task_id, _api=_compatibility_api)


def glide_queue_counts(path, iteration, now):
    from graft._persistence import glide
    return glide.glide_queue_counts(path, iteration, now, _api=_compatibility_api)


def glide_shared_references(path, iteration):
    from graft._persistence import glide
    return glide.glide_shared_references(path, iteration, _api=_compatibility_api)


def freeze_glide_shared_plan(path, iteration, reference_id, source, tasks, missing):
    'Enroll new groups only; never convert a saved native parent.'
    from graft._persistence import glide
    return glide.freeze_glide_shared_plan(path, iteration, reference_id, source, tasks, missing, _api=_compatibility_api)


def _glide_shared_publication_pending(conn, iteration):
    from graft._persistence import glide
    return glide._glide_shared_publication_pending(conn, iteration, _api=_compatibility_api)


def glide_shared_publication(path, iteration, pending=None):
    from graft._persistence import glide
    return glide.glide_shared_publication(path, iteration, pending, _api=_compatibility_api)


def record_glide_batch_runtime(path, task, iteration, seconds):
    from graft._persistence import glide
    return glide.record_glide_batch_runtime(path, task, iteration, seconds, _api=_compatibility_api)


def glide_observed_batch_size(path, iteration, default, target_seconds):
    from graft._persistence import glide
    return glide.glide_observed_batch_size(path, iteration, default, target_seconds, _api=_compatibility_api)


def glide_terminal_reservations(path, iteration):
    'Positive native termination evidence, separate from score publication.'
    from graft._persistence import glide
    return glide.glide_terminal_reservations(path, iteration, _api=_compatibility_api)


def record_glide_native_terminal(path, task, job_id, jobs):
    from graft._persistence import glide
    return glide.record_glide_native_terminal(path, task, job_id, jobs, _api=_compatibility_api)


def claim_glide_license_retry(path, iteration, now, max_running=1, *, computing_only=False):
    "Atomically claim within the caller's verified shared capacity."
    from graft._persistence import glide
    return glide.claim_glide_license_retry(path, iteration, now, max_running, computing_only=computing_only, _api=_compatibility_api)


def finish_glide_license_retry(path, task_id, *, license_error=False, now=0):
    'A license error remains queued; scientific failure finishes the attempt.'
    from graft._persistence import glide
    return glide.finish_glide_license_retry(path, task_id, license_error=license_error, now=now, _api=_compatibility_api)


def regroup_unsubmitted_glide_tasks(path, iteration, root, minimum):
    'Explicit maintenance under driver/stage locks; coalesce untried work only.\n\nCaller backs up SQLite and checks frozen input files first. Preserve all\ncompound rows, existing native attempts and reference source fingerprints.'
    from graft._persistence import glide
    return glide.regroup_unsubmitted_glide_tasks(path, iteration, root, minimum, _api=_compatibility_api)


def requeue_stopped_glide_tasks(path, iteration, evidence, *, scheduler_cancelled=False):
    """Explicit maintenance under driver/stage locks, retaining attempts/results.

    scheduler_cancelled opts into authorized FAILED-parent recovery with matching
    Slurm cancellation evidence; never use this as an automatic retry policy.
    """
    from graft._persistence import glide
    return glide.requeue_stopped_glide_tasks(path, iteration, evidence,
        scheduler_cancelled=scheduler_cancelled, _api=_compatibility_api)


def _finish_glide_unscored_inputs(conn, task_id):
    from graft._persistence import glide
    return glide._finish_glide_unscored_inputs(conn, task_id, _api=_compatibility_api)


def _validate_glide_license_retry_scores(conn, task_id, scores):
    from graft._persistence import glide
    return glide._validate_glide_license_retry_scores(conn, task_id, scores, _api=_compatibility_api)


def validate_glide_license_retry_scores(path, task_id, scores):
    from graft._persistence import glide
    return glide.validate_glide_license_retry_scores(path, task_id, scores, _api=_compatibility_api)


def store_glide_license_retry_scores(path, task_id, scores):
    'Commit the merged original+retry best poses and finish one claimed task.'
    from graft._persistence import glide
    return glide.store_glide_license_retry_scores(path, task_id, scores, _api=_compatibility_api)


def glide_timeout_rows(path, iteration, reference_id):
    from graft._persistence import glide
    return glide.glide_timeout_rows(path, iteration, reference_id, _api=_compatibility_api)


def _check_glide_timeout_admission(conn, iteration):
    from graft._persistence import glide
    return glide._check_glide_timeout_admission(conn, iteration, _api=_compatibility_api)


def begin_glide_timeout_collection(path, iteration, reference_id, job_id):
    from graft._persistence import glide
    return glide.begin_glide_timeout_collection(path, iteration, reference_id, job_id, _api=_compatibility_api)


def validate_glide_timeout_scores(path, iteration, reference_id, scores):
    from graft._persistence import glide
    return glide.validate_glide_timeout_scores(path, iteration, reference_id, scores, _api=_compatibility_api)


def _validate_glide_timeout_scores(conn, iteration, reference_id, scores):
    from graft._persistence import glide
    return glide._validate_glide_timeout_scores(conn, iteration, reference_id, scores, _api=_compatibility_api)


def store_glide_timeout_scores(path, iteration, reference_id, job_id, scores, timeout_seconds, summary,
                               *, timeout_ids=None):
    'Publish real scores and resolve unscored timeout members atomically.'
    from graft._persistence import glide
    return glide.store_glide_timeout_scores(path, iteration, reference_id, job_id, scores, timeout_seconds, summary, timeout_ids=timeout_ids, _api=_compatibility_api)


def fresh_glide_references(path, iteration):
    from graft._persistence import generation
    return generation.fresh_glide_references(path, iteration, _api=_compatibility_api)


def store_sa_scores(path: str | Path, scores: Iterable[tuple[int, float]]) -> int:
    'Persist a score batch atomically, preserving existing results and states.'
    from graft._persistence import generation
    return generation.store_sa_scores(path, scores, _api=_compatibility_api)


def import_synthetic_results(path, iteration, results, sa_scores):
    'Import a validated batch atomically without changing scientific states.'
    from graft._persistence import generation
    return generation.import_synthetic_results(path, iteration, results, sa_scores, _api=_compatibility_api)


def mark_prime_gbsa_atomtyping_failures(path, compound_ids, message):
    'Preserve scores and later states when recording permanent Prime failures.'
    from graft._persistence import scoring
    return scoring.mark_prime_gbsa_atomtyping_failures(path, compound_ids, message, _api=_compatibility_api)


def prime_gbsa_submission_rows(path, compound_ids):
    'Inspect saved submission identity against the current project database.'
    from graft._persistence import scoring
    return scoring.prime_gbsa_submission_rows(path, compound_ids, _api=_compatibility_api)


def has_running_prime_gbsa(path, iteration):
    from graft._persistence import scoring
    return scoring.has_running_prime_gbsa(path, iteration, _api=_compatibility_api)


def prime_gbsa_progress_counts(path, iteration):
    'Read iteration-wide running claims and finite persisted GBSA results.'
    from graft._persistence import scoring
    return scoring.prime_gbsa_progress_counts(path, iteration, _api=_compatibility_api)


def prime_gbsa_scored_ids(path, iteration):
    'IDs whose finite Prime scores may be paired with native coordinates.'
    from graft._persistence import scoring
    return scoring.prime_gbsa_scored_ids(path, iteration, _api=_compatibility_api)


def stage_completion_reason(path, iteration, stage, target_count, input_count,
                            synthetic_enabled=False, amber_keep_count=None, prime_enabled=True):
    'Driver readiness from persisted state, never worker exit status alone.'
    from graft._persistence import scoring
    return scoring.stage_completion_reason(path, iteration, stage, target_count, input_count, synthetic_enabled, amber_keep_count, prime_enabled, _api=_compatibility_api)



def glide_timeout_failed_ids(path, iteration):
    'Original compounds still failed after a recorded Glide runtime timeout.'
    from graft._persistence import scoring
    return scoring.glide_timeout_failed_ids(path, iteration, _api=_compatibility_api)


def stage_summary_results(path, iteration, stage):
    'Read result identities for display only; never claim or change work.'
    from graft._persistence import reporting
    return reporting.stage_summary_results(path, iteration, stage, _api=_compatibility_api)


def stage_timeout_failed_ids(path, iteration, stage):
    'Count only persisted stage failures with explicit calculation deadlines.'
    from graft._persistence import reporting
    return reporting.stage_timeout_failed_ids(path, iteration, stage, _api=_compatibility_api)


def start_stage_timer(path, iteration, stage):
    'Keep the first supervised stage start across polls and driver restarts.'
    from graft._persistence import reporting
    return reporting.start_stage_timer(path, iteration, stage, _api=_compatibility_api)


def finish_stage_timer(path, iteration, stage):
    'Record verified full-stage completion once, including wait/restart downtime.'
    from graft._persistence import reporting
    return reporting.finish_stage_timer(path, iteration, stage, _api=_compatibility_api)


def stage_elapsed(path, iteration, stage):
    'Read the persisted full-stage clock without resetting it on each poll.'
    from graft._persistence import reporting
    return reporting.stage_elapsed(path, iteration, stage, _api=_compatibility_api)


def start_iteration_timer(path, iteration):
    'Persist the original start across driver restarts; preserve old results.'
    from graft._persistence import reporting
    return reporting.start_iteration_timer(path, iteration, _api=_compatibility_api)


def finish_iteration_timer(path, iteration):
    'Checkpoint verified completion once; include wait/recovery/downtime.'
    from graft._persistence import reporting
    return reporting.finish_iteration_timer(path, iteration, _api=_compatibility_api)



def reference_prime_gbsa_completion_reason(path):
    'All references need a score or terminal failure, independent of top-N.'
    from graft._persistence import reporting
    return reporting.reference_prime_gbsa_completion_reason(path, _api=_compatibility_api)


def fep_candidate_iterations(path):
    from graft._persistence import reporting
    return reporting.fep_candidate_iterations(path, _api=_compatibility_api)


def fep_selection_pending(path, iteration, count):
    from graft._persistence import reporting
    return reporting.fep_selection_pending(path, iteration, count, _api=_compatibility_api)


def fep_candidates(path, iteration, count, *, target_count=1, prime_count=None,
                   amber_keep_count=None, for_import=False, docking_only=False):
    'Freeze one score source and candidate list; never compare unlike energies.'
    from graft._persistence import reporting
    return reporting.fep_candidates(path, iteration, count, target_count=target_count, prime_count=prime_count, amber_keep_count=amber_keep_count, for_import=for_import, docking_only=docking_only, _api=_compatibility_api)


def store_fep_scores(path, updates, allowed_ids):
    'Validate and import the entire batch without changing other scientific scores.'
    from graft._persistence import reporting
    return reporting.store_fep_scores(path, updates, allowed_ids, _api=_compatibility_api)


# Optional MD ensemble protocol. All ownership, frozen selections and scores
# live in SQLite; remote helpers never access this database.
def ensure_md_gbsa_schema(conn):
    from graft._persistence import md
    return md.ensure_md_gbsa_schema(conn, _api=_compatibility_api)


def md_gbsa_selection(path, iteration):
    from graft._persistence import md
    return md.md_gbsa_selection(path, iteration, _api=_compatibility_api)


def _md_gbsa_completed_prime_rows(conn, iteration):
    from graft._persistence import md
    return md._md_gbsa_completed_prime_rows(conn, iteration, _api=_compatibility_api)


def _md_gbsa_ranked_rows(conn, iteration, prime_enabled):
    from graft._persistence import md
    return md._md_gbsa_ranked_rows(conn, iteration, prime_enabled, _api=_compatibility_api)


def _md_gbsa_upstream_reason(conn, iteration, target_count, prime_count, amber_keep_count, prime_enabled):
    from graft._persistence import md
    return md._md_gbsa_upstream_reason(conn, iteration, target_count, prime_count, amber_keep_count, prime_enabled, _api=_compatibility_api)


def md_gbsa_readiness_reason(path, iteration, *, target_count=1, prime_count=1,
                             amber_keep_count=None, prime_enabled=True):
    'Check required work before inspecting source files or contacting hosts.'
    from graft._persistence import md
    return md.md_gbsa_readiness_reason(path, iteration, target_count=target_count, prime_count=prime_count, amber_keep_count=amber_keep_count, prime_enabled=prime_enabled, _api=_compatibility_api)


def _md_gbsa_candidate_ids(conn, iteration, rows, count, ratio):
    from graft._persistence import md
    return md._md_gbsa_candidate_ids(conn, iteration, rows, count, ratio, _api=_compatibility_api)


def md_gbsa_candidates(path, iteration, *, count=None, ratio=.5, prime_enabled=True):
    'Preview inputs; the freeze transaction rechecks this exact source and order.'
    from graft._persistence import md
    return md.md_gbsa_candidates(path, iteration, count=count, ratio=ratio, prime_enabled=prime_enabled, _api=_compatibility_api)


def freeze_md_gbsa_selection(path, iteration, settings, *, count=None, ratio=.5,
                             target_count=1, prime_count=1, amber_keep_count=None, prime_enabled=True):
    'Recheck required stages, rank and claim once in the same transaction.'
    from graft._persistence import md
    return md.freeze_md_gbsa_selection(path, iteration, settings, count=count, ratio=ratio, target_count=target_count, prime_count=prime_count, amber_keep_count=amber_keep_count, prime_enabled=prime_enabled, _api=_compatibility_api)


def extend_reference_md_gbsa_selection(path, expected, settings, ids):
    'Explicit operator extension after completion; never rerank/recompute scores.\n\nCaller holds generate/MD stage locks, verifies native retirement and backs up\nthe database. New inputs use a fresh run; the old selection remains in history.\nThis maintenance operation is never invoked by ordinary stage polling.'
    from graft._persistence import md
    return md.extend_reference_md_gbsa_selection(path, expected, settings, ids, _api=_compatibility_api)

def md_gbsa_completion_reason(path, iteration, minimum=0):
    from graft._persistence import md
    return md.md_gbsa_completion_reason(path, iteration, minimum, _api=_compatibility_api)


def store_md_gbsa_result(path, iteration, cid, result):
    from graft._persistence import md
    return md.store_md_gbsa_result(path, iteration, cid, result, _api=_compatibility_api)


def pending_md_remote_cleanup_ids(path, iteration):
    from graft._persistence import md
    return md.pending_md_remote_cleanup_ids(path, iteration, _api=_compatibility_api)


def md_run_cleanup_record(path, iteration):
    from graft._persistence import md
    return md.md_run_cleanup_record(path, iteration, _api=_compatibility_api)


def _md_run_cleanup_ready(conn, iteration, selection):
    'Historical scores alone never authorize deleting an old working tree.'
    from graft._persistence import md
    return md._md_run_cleanup_ready(conn, iteration, selection, _api=_compatibility_api)


def md_run_cleanup_ready(path, iteration):
    from graft._persistence import md
    return md.md_run_cleanup_ready(path, iteration, _api=_compatibility_api)


def begin_md_run_cleanup(path, iteration, request):
    'Recheck all commits/cleanup acknowledgments and save intent atomically.'
    from graft._persistence import md
    return md.begin_md_run_cleanup(path, iteration, request, _api=_compatibility_api)


def finish_md_run_cleanup(path, iteration, request):
    from graft._persistence import md
    return md.finish_md_run_cleanup(path, iteration, request, _api=_compatibility_api)


def md_cleanup_result(path, iteration, cid):
    from graft._persistence import md
    return md.md_cleanup_result(path, iteration, cid, _api=_compatibility_api)


def finish_md_remote_cleanup(path, iteration, cid):
    from graft._persistence import md
    return md.finish_md_remote_cleanup(path, iteration, cid, _api=_compatibility_api)


def amber_cleanup_scores(path, iteration, ids):
    from graft._persistence import md
    return md.amber_cleanup_scores(path, iteration, ids, _api=_compatibility_api)


def finish_md_local_cleanup(path, iteration, cid):
    'Acknowledge worker-verified collection/deletion after scientific commit.'
    from graft._persistence import md
    return md.finish_md_local_cleanup(path, iteration, cid, _api=_compatibility_api)


def pending_md_local_cleanup_ids(path, iteration):
    from graft._persistence import md
    return md.pending_md_local_cleanup_ids(path, iteration, _api=_compatibility_api)


def md_gbsa_rows(path, iteration):
    from graft._persistence import md
    return md.md_gbsa_rows(path, iteration, _api=_compatibility_api)


def iteration_md_gbsa_elites(path, iteration, count):
    from graft._persistence import md
    return md.iteration_md_gbsa_elites(path, iteration, count, _api=_compatibility_api)


# Dedicated combichem-3d projects use the same compound identity/state model,
# with pose/frontier/task records separate from legacy scientific selections.
def _growth_retry_locked(operation):
    """Retry rolled-back bookkeeping only; never repeat scientific calculation."""
    from functools import wraps
    import logging
    import random

    @wraps(operation)
    def retry(*args, **kwargs):
        for attempt in range(8):
            try:
                return operation(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                code = getattr(exc, 'sqlite_errorcode', 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 7:
                    raise
                delay = random.uniform(.05, min(2., .1 * 2 ** attempt))
                logging.getLogger('graft.combichem3d').warning(
                    'SQLite contention in %s; retry=%s/7 after %.3fs; calculation retained',
                    operation.__name__, attempt + 1, delay)
                time.sleep(delay)
    return retry


@contextmanager
def growth_connection(path):
    """Do not inherit live SQLite connections across local calculator forks."""
    conn = connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def growth_saved_settings(path):
    'Inspect an existing growth DB without initialization or migration.'
    from graft._persistence import growth
    return growth.growth_saved_settings(path, _api=_compatibility_api)


def growth_project_references(path):
    "Read an existing project's original molecules without migrations/claims."
    from graft._persistence import growth
    return growth.growth_project_references(path, _api=_compatibility_api)


@_growth_retry_locked
def growth_initialize(path, cfg, fingerprint, parents, *, external_iteration=None, excluded_smiles=()):
    from graft._persistence import growth
    return growth.growth_initialize(path, cfg, fingerprint, parents, external_iteration=external_iteration, excluded_smiles=excluded_smiles, _api=_compatibility_api)


def growth_excluded_smiles(path):
    from graft._persistence import growth
    return growth.growth_excluded_smiles(path, _api=_compatibility_api)


def _growth_insert_pose(conn, payload, parent, generated=True):
    from graft._persistence import growth
    return growth._growth_insert_pose(conn, payload, parent, generated, _api=_compatibility_api)


@_growth_retry_locked
def growth_start_session(path, cfg):
    'Caller owns the growth stage lock and has joined every previous worker.'
    from graft._persistence import growth
    return growth.growth_start_session(path, cfg, _api=_compatibility_api)


def _growth_stop(conn):
    from graft._persistence import growth
    return growth._growth_stop(conn, _api=_compatibility_api)


@_growth_retry_locked
def growth_should_stop(path):
    from graft._persistence import growth
    return growth.growth_should_stop(path, _api=_compatibility_api)


@_growth_retry_locked
def growth_request_stop(path, reason):
    from graft._persistence import growth
    return growth.growth_request_stop(path, reason, _api=_compatibility_api)


def _growth_crem_selection_schema(conn):
    from graft._persistence import growth
    return growth._growth_crem_selection_schema(conn, _api=_compatibility_api)


def _growth_crem_claim(conn, iteration, batch_size, owner, settings):
    from graft._persistence import growth
    return growth._growth_crem_claim(conn, iteration, batch_size, owner, settings, _api=_compatibility_api)


def growth_crem_pool_input(path, token):
    from graft._persistence import growth
    return growth.growth_crem_pool_input(path, token, _api=_compatibility_api)


@_growth_retry_locked
def growth_crem_publish_pool(path, token, candidates):
    from graft._persistence import growth
    return growth.growth_crem_publish_pool(path, token, candidates, _api=_compatibility_api)


def growth_crem_selection_input(path, job, anchor_count):
    from graft._persistence import growth
    return growth.growth_crem_selection_input(path, job, anchor_count, _api=_compatibility_api)


@_growth_retry_locked
def growth_crem_publish_selection(path, job, picked):
    from graft._persistence import growth
    return growth.growth_crem_publish_selection(path, job, picked, _api=_compatibility_api)


@_growth_retry_locked
def growth_claim(path, iteration, batch_size, owner):
    'Allocate bounded ordinal ranges atomically; never materialize a product.'
    from graft._persistence import growth
    return growth.growth_claim(path, iteration, batch_size, owner, _api=_compatibility_api)


def _growth_select_crem_parents(conn, iteration, settings):
    'Freeze previous-cycle QED parents atomically, once all upstream work ends.'
    from graft._persistence import growth
    return growth._growth_select_crem_parents(conn, iteration, settings, _api=_compatibility_api)


def growth_parent(path, pose_id):
    from graft._persistence import growth
    return growth.growth_parent(path, pose_id, _api=_compatibility_api)


def growth_save_probe(path, pose_id, uid, report):
    from graft._persistence import growth
    return growth.growth_save_probe(path, pose_id, uid, report, _api=_compatibility_api)


@_growth_retry_locked
def growth_save_probes(path, pose_id, reports):
    'Persist a bounded probe journal in one transaction; replay is idempotent.'
    from graft._persistence import growth
    return growth.growth_save_probes(path, pose_id, reports, _api=_compatibility_api)


@_growth_retry_locked
def growth_save_input(path, pose_id, properties, passed, baseline, prune=False, pose_data=None):
    from graft._persistence import growth
    return growth.growth_save_input(path, pose_id, properties, passed, baseline, prune, pose_data, _api=_compatibility_api)


@_growth_retry_locked
def growth_save_plan(path, pose_id, plan, probes):
    from graft._persistence import growth
    return growth.growth_save_plan(path, pose_id, plan, probes, _api=_compatibility_api)


def growth_save_attempt(path, batch, ordinal, report, payload=None):
    from graft._persistence import growth
    return growth.growth_save_attempt(path, batch, ordinal, report, payload, _api=_compatibility_api)


@_growth_retry_locked
def growth_save_attempts(path, batch, records, *, finish=False):
    "Commit a worker's bounded result buffer atomically and idempotently."
    from graft._persistence import growth
    return growth.growth_save_attempts(path, batch, records, finish=finish, _api=_compatibility_api)


def _growth_candidate_identity_matches(expected, actual):
    'Allow 3D assignment of unspecified stereo, preserving the frozen graph.\n\nKnown atom/bond stereo must survive. Removing only stereo for the graph\ncomparison retains isotopes, charges and bond orders.'
    from graft._persistence import growth
    return growth._growth_candidate_identity_matches(expected, actual, _api=_compatibility_api)


def _growth_save_attempt(conn, batch, ordinal, report, payload):
    from graft._persistence import growth
    return growth._growth_save_attempt(conn, batch, ordinal, report, payload, _api=_compatibility_api)


@_growth_retry_locked
def growth_finish_batch(path, batch):
    from graft._persistence import growth
    return growth.growth_finish_batch(path, batch, _api=_compatibility_api)


def _growth_finish_batch(conn, batch):
    from graft._persistence import growth
    return growth._growth_finish_batch(conn, batch, _api=_compatibility_api)


def growth_verify_batch_commit(path, batch, next_cursor):
    'Verify a writer acknowledgement lost after commit and journal removal.'
    from graft._persistence import growth
    return growth.growth_verify_batch_commit(path, batch, next_cursor, _api=_compatibility_api)


@_growth_retry_locked
def growth_end_session(path, reason):
    from graft._persistence import growth
    return growth.growth_end_session(path, reason, _api=_compatibility_api)


def growth_rows(path, table, after=0, limit=256):
    'Bounded export cursor; table names are an explicit internal allowlist.'
    from graft._persistence import growth
    return growth.growth_rows(path, table, after, limit, _api=_compatibility_api)


@_growth_retry_locked
def growth_log_event(path, kind, report):
    from graft._persistence import growth
    return growth.growth_log_event(path, kind, report, _api=_compatibility_api)


def growth_run_info(path):
    from graft._persistence import growth
    return growth.growth_run_info(path, _api=_compatibility_api)


def growth_output_compounds(path, iteration=None):
    """Stream distinct generated output identities in cycle/compound-ID order."""
    with growth_connection(path) as conn:
        conn.row_factory=sqlite3.Row
        for row in conn.execute(
            'SELECT p.iteration,p.compound_id,c.smiles FROM combichem3d_pose p '
            'JOIN compound c ON c.id=p.compound_id WHERE p.generated=1 AND p.output_passed=1 '
            'AND (? IS NULL OR p.iteration=?) GROUP BY p.iteration,p.compound_id '
            'ORDER BY p.iteration,p.compound_id',(iteration,iteration)):
            yield dict(row)


def growth_compound_rows(path, after=0, limit=256):
    from graft._persistence import growth
    return growth.growth_compound_rows(path, after, limit, _api=_compatibility_api)


def growth_structure_rows(path, iteration, after=0, limit=256, results=False, frames_only=False):
    'Bounded structure inventory; results are valid saved generated poses.'
    from graft._persistence import growth
    return growth.growth_structure_rows(path, iteration, after, limit, results, frames_only, _api=_compatibility_api)


def growth_cycle_output_poses(path, iteration):
    """Stream only generated, output-passing poses from the requested cycle."""
    with growth_connection(path) as conn:
        conn.row_factory = sqlite3.Row
        for row in conn.execute(
            'SELECT * FROM combichem3d_pose WHERE iteration=? AND generated=1 '
            'AND output_passed=1 ORDER BY id', (iteration,)):
            yield dict(row)


def growth_iteration_counts(path, iteration, source_iteration=None, frames_only=False):
    from graft._persistence import growth
    return growth.growth_iteration_counts(path, iteration, source_iteration, frames_only, _api=_compatibility_api)


def growth_elite_rows(path, iteration, count, rank_by):
    from graft._persistence import growth
    return growth.growth_elite_rows(path, iteration, count, rank_by, _api=_compatibility_api)


def growth_cycle_info(path, iteration):
    from graft._persistence import growth
    return growth.growth_cycle_info(path, iteration, _api=_compatibility_api)


@_growth_retry_locked
def growth_cycle_checkpoint(path, iteration, report):
    from graft._persistence import growth
    return growth.growth_cycle_checkpoint(path, iteration, report, _api=_compatibility_api)


@_growth_retry_locked
def growth_save_cycle_frame(path, iteration, payload, report, probes):
    from graft._persistence import growth
    return growth.growth_save_cycle_frame(path, iteration, payload, report, probes, _api=_compatibility_api)


def growth_previous_frame(path, iteration):
    from graft._persistence import growth
    return growth.growth_previous_frame(path, iteration, _api=_compatibility_api)


def growth_analysis_snapshot(path):
    'Read-only consistent snapshot for the final human-readable log appendix.'
    from graft._persistence import growth
    return growth.growth_analysis_snapshot(path, _api=_compatibility_api)


def status_rows(conn):
    'Return aggregates using the caller-owned connection and transaction.'
    from graft._persistence import growth
    return growth.status_rows(conn, _api=_compatibility_api)


def open_sqlite(path):
    'Open SQLite for concurrent stage workers.'
    from graft._persistence import foundation
    return foundation.open_sqlite(path, _api=_compatibility_api)



def create_sqlite_schema(conn: sqlite3.Connection) -> None:
    from graft._persistence import foundation
    return foundation.create_sqlite_schema(conn, _api=_compatibility_api)



def ensure_schema_columns(conn: sqlite3.Connection) -> None:
    'Upgrade an existing project DB in place to the single-state model.\n\nNew code uses only ``state`` plus optional ``failed_stage`` / ``failure_message``.\nLegacy per-stage status columns are intentionally left in existing databases but\nare no longer read or written by the modular workers.'
    from graft._persistence import foundation
    return foundation.ensure_schema_columns(conn, _api=_compatibility_api)



def set_compound_state(
    ids: Iterable[int],
    state: str,
    failed_stage: str | None = None,
    failure_message: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    'Set the single pipeline state for a list of compound IDs.'
    from graft._persistence import foundation
    return foundation.set_compound_state(ids, state, failed_stage, failure_message, db_path, _api=_compatibility_api)



def find_iteration_for_state(stage: str, db_path: str | Path) -> int | None:
    from graft._persistence import foundation
    return foundation.find_iteration_for_state(stage, db_path, _api=_compatibility_api)



def get_max_iteration(db_path: str | Path) -> int:
    from graft._persistence import foundation
    return foundation.get_max_iteration(db_path, _api=_compatibility_api)



def get_iteration_counts(
    iteration: int, db_path: str | Path
) -> tuple[int, int]:
    from graft._persistence import foundation
    return foundation.get_iteration_counts(iteration, db_path, _api=_compatibility_api)



def get_existing_canonical_smiles(cur):
    from graft._persistence import foundation
    return foundation.get_existing_canonical_smiles(cur, _api=_compatibility_api)



def get_reference_name(reference_id, db_path):
    from graft._persistence import foundation
    return foundation.get_reference_name(reference_id, db_path, _api=_compatibility_api)



def state_counts(iteration, db_path):
    from graft._persistence import foundation
    return foundation.state_counts(iteration, db_path, _api=_compatibility_api)



def list_iteration_compounds(iteration, db_path, where="1=1"):
    from graft._persistence import foundation
    return foundation.list_iteration_compounds(iteration, db_path, where, _api=_compatibility_api)



def latest_compound_iteration(conn) -> int | None:
    "Read the latest compound iteration in the caller's connection context."
    from graft._persistence import foundation
    return foundation.latest_compound_iteration(conn, _api=_compatibility_api)


def generated_iterations(conn) -> list[int]:
    'Read positive compound iterations without changing connection ownership.'
    from graft._persistence import foundation
    return foundation.generated_iterations(conn, _api=_compatibility_api)


def _legacy_enable_foreign_keys(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_enable_foreign_keys(cursor)




def _legacy_has_compound_table(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_has_compound_table(cursor)


def _legacy_reference_count(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_reference_count(cursor)


def _legacy_compound_count(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_compound_count(cursor)


def _legacy_reference_pose_rows(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_reference_pose_rows(cursor)


def _legacy_unscored_assignment_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_unscored_assignment_rows(cursor, params)


def _legacy_clear_reference_assignment(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_clear_reference_assignment(cursor, params)


def _legacy_store_reference_assignment(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_store_reference_assignment(cursor, params)


def _legacy_global_elite_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_global_elite_rows(cursor, params)


def _legacy_reference_training_rows(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_reference_training_rows(cursor)


def _legacy_docked_training_count(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_docked_training_count(cursor, params)


def _legacy_docked_training_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_docked_training_rows(cursor, params)


def _legacy_reference_group_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_reference_group_rows(cursor, params)


def _legacy_store_docking_scores(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_store_docking_scores(cursor, params)


def _legacy_docking_top_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_docking_top_rows(cursor, params)


def _legacy_store_prime_scores(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_store_prime_scores(cursor, params)


def _legacy_prime_reference_rows(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_prime_reference_rows(cursor)


def _legacy_existing_prime_ids(cursor, params, *, placeholders):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_existing_prime_ids(cursor, params, placeholders=placeholders)


def _legacy_prime_elite_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_prime_elite_rows(cursor, params)


def _legacy_iteration_statistics(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_iteration_statistics(cursor, params)


def _legacy_latest_iteration(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_latest_iteration(cursor)


def _legacy_iteration_population_count(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_iteration_population_count(cursor, params)




def _legacy_prime_eligible_iterations(cursor):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_prime_eligible_iterations(cursor)




def _legacy_prime_retryable_claim_ids(cursor, params, *, pending):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_prime_retryable_claim_ids(cursor, params, pending=pending)


def _legacy_ligprep_state_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_ligprep_state_rows(cursor, params)


def _legacy_docked_ids(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_docked_ids(cursor, params)


def _legacy_synthetic_pending_iteration(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_synthetic_pending_iteration(cursor, params)


def _legacy_synthetic_candidate_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_synthetic_candidate_rows(cursor, params)


def _legacy_store_synthetic_result(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_store_synthetic_result(cursor, params)


def _legacy_iteration_molecule_rows(cursor, params):
    from graft._persistence import legacy_queries
    return legacy_queries._legacy_iteration_molecule_rows(cursor, params)


@_growth_retry_locked
def growth_prepare_crem_sites(path, parent_pose, sites):
    from graft._persistence import growth_planning
    return growth_planning.prepare(path,parent_pose,sites,api=_compatibility_api)


@_growth_retry_locked
def growth_finish_crem_site(path, job):
    from graft._persistence import growth_planning
    return growth_planning.finish(path,job,api=_compatibility_api)
