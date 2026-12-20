#!/usr/bin/env python3
import argparse
from pathlib import Path
from graft.paths import stage_directory
from graft.ligprep_recovery import load_job, job_file, prepare_new_calculation, LigPrepReconciliationPending
from graft.states import CompoundState as State
from graft import _core as c
from graft import database
from graft.stages._logging import work_started, timed_stage
from graft.stages import ligprep_mixed


@timed_stage("LigPrep stage worker")
def _run_stage(args, requested_iteration):
    from graft import database as _database_queries
    iteration = requested_iteration or c.find_iteration_for_state(
        "ligprep", args.db_path
    )
    if iteration is None:
        print("No iteration requires LigPrep.")
        return

    reason = database.upstream_completion_reason(
        args.db_path, iteration, getattr(args, "target_count", 1), "ligprep",
        getattr(args, "synthetic_feasibility_enabled", False),
    )
    if reason:
        print(f"Iteration {iteration}: LigPrep waiting: {reason}.")
        return

    if hasattr(args, 'sa_accepted_ratio'):
        database.apply_sa_filter(args.db_path, iteration, args.target_count, args.sa_accepted_ratio)

    rows = database.ligprep_pending_rows(args.db_path, iteration, args.synthetic_feasibility_enabled)
    outdir = stage_directory(args.output, iteration, 'ligprep')
    active = load_job(outdir)
    if (active is not None and active.get('mode') == ligprep_mixed.MODE
            and not set(active['compound_ids']) & {row[0] for row in rows}):
        with c.open_sqlite(args.db_path) as conn:
            completed = {cid for cid, state in _database_queries._legacy_ligprep_state_rows(conn, (iteration,))
                         if state not in {State.GENERATED, State.SYNTHETIC_RUNNING, State.LIGPREP_RUNNING}}
        if set(active['compound_ids']) <= completed and (outdir/'ligprep.maegz').is_file():
            job_file(outdir).unlink()
            active = None
        else:
            raise RuntimeError('Saved mixed LigPrep claims or published output are missing')
    if not rows:
        # A crash may follow the state commit but precede record removal.
        # Retire only a known terminal job whose original claims all survived.
        if active is not None and active.get("job_id"):
            with c.open_sqlite(args.db_path) as conn:
                completed = {cid for cid, state in _database_queries._legacy_ligprep_state_rows(conn, (iteration,)) if state not in {State.GENERATED, State.SYNTHETIC_RUNNING, State.LIGPREP_RUNNING}}
            if active.get("compound_ids") and set(active["compound_ids"]) <= completed:
                from graft.schrodinger_guard import job_details, TERMINAL
                jobs = job_details(args.schrodinger, active["job_id"], outdir)
                if all(job.get("status") in TERMINAL for job in jobs):
                    job_file(outdir).unlink(missing_ok=True)
        print(f"Iteration {iteration}: no LigPrep-pending compounds.")
        return

    outdir.mkdir(parents=True, exist_ok=True)
    if active is None or not set(active['compound_ids']) & {row[0] for row in rows}:
        try:
            active = prepare_new_calculation(args.schrodinger, outdir, [row[0] for row in rows])
        except LigPrepReconciliationPending as exc:
            print(f'Iteration {iteration}: LigPrep waiting: {exc}', flush=True)
            return
    if active is not None:
        rows = [row for row in rows if row[0] in active["compound_ids"]]

    if active is None and getattr(args, 'use_slurm', False):
        from graft.schrodinger_guard import verify_submission_host, SubmissionBlocked
        try:
            verify_submission_host(args.schrodinger, getattr(args, 'ligprep_host', args.host))
        except SubmissionBlocked as exc:
            print(f'Iteration {iteration}: LigPrep waiting: {exc}', flush=True)
            return

    claimed_ids = set(
        database.claim_compounds(
            args.db_path,
            [row[0] for row in rows],
            expected_state=(State.GENERATED, State.LIGPREP_RUNNING, State.FAILED),
            claimed_state=State.LIGPREP_RUNNING,
        )
    )
    rows = [row for row in rows if row[0] in claimed_ids]
    if not rows:
        print(f"Iteration {iteration}: compounds were claimed by another worker.")
        return

    if active is None:
        work_started(f"Iteration {iteration}: starting LigPrep for {len(rows):,} compounds.")
    else:
        work_started(f"Iteration {iteration}: polling saved LigPrep work.", level=2)
    ids = [r[0] for r in rows]
    if (active and active.get('mode') == ligprep_mixed.MODE
            or active is None and len(rows) > 1 and getattr(args, 'use_slurm', False)
            and getattr(args, 'second_server', None)):
        active = active or ligprep_mixed.create(args, outdir, rows)
        if set(ids) != set(active['compound_ids']):
            raise RuntimeError('Saved mixed LigPrep claims differ from the stage claims')
        output_file = ligprep_mixed.poll(args, outdir, active)
        if output_file is None:
            return
        c.set_compound_state(ids, State.LIGPREPPED, db_path=args.db_path)
        job_file(outdir).unlink()
        print(f"Iteration {iteration}: LigPrep done for {len(ids)} compounds.")
        print(f"Output: {output_file}")
        return
    outdir.mkdir(parents=True, exist_ok=True)
    input_file = outdir / "input_all.smi"
    if active is None:
        with input_file.open("w") as f:
            for cid, name, smiles in rows:
                f.write(f"{smiles}\tCMPID_{cid}\n")

    try:
        output_file = c.run_ligprep_once(
            schrodinger=args.schrodinger,
            input_file=input_file,
            glide_root=outdir,
            host=getattr(args, "ligprep_host", args.host),
            ph=args.ligprep_ph,
            pht=args.ligprep_pht,
            max_states=args.ligprep_max_states,
            max_stereo=args.ligprep_max_stereo,
            ring_confs=args.ligprep_ring_confs,
            cpus=getattr(args, "ligprep_cpus", None),
            compound_ids=ids,
        )
    except LigPrepReconciliationPending as exc:
        print(f'Iteration {iteration}: LigPrep waiting: {exc}', flush=True)
        return
    except Exception:
        if load_job(outdir) is not None:
            raise
        c.set_compound_state(
            ids,
            State.GENERATED,
            failed_stage="ligprep",
            failure_message="LigPrep command failed; retryable",
            db_path=args.db_path,
        )
        raise

    if output_file is None:
        return
    c.set_compound_state(ids, State.LIGPREPPED, db_path=args.db_path)
    job_file(outdir).unlink(missing_ok=True)
    print(f"Iteration {iteration}: LigPrep done for {len(ids)} compounds.")
    print(f"Output: {output_file}")


def main(argv=None):
    p = argparse.ArgumentParser(description="Independent LigPrep stage")
    p.add_argument("project_toml", type=Path)
    p.add_argument("--iteration", type=int)
    p.add_argument("--schrodinger", type=Path)
    ns = p.parse_args(argv)
    args = c.configure_project(ns.project_toml, ns.schrodinger)
    with database.stage_lock(args.db_path, "ligprep"):
        _run_stage(args, ns.iteration)


if __name__ == "__main__":
    main()
