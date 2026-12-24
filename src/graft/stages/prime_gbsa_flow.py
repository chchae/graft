"""Prime stage flow behind the existing core compatibility entry points.

The explicit legacy namespace preserves late hook lookup and the captured
native callbacks of saved-job recovery. It is supplied by the compatibility
wrappers; importing this module never initializes the workflow. SQL queries
remain in the legacy bridge until the database fingerprint deployment boundary
can be changed separately. Native scientific helpers are not moved here.
"""
from pathlib import Path


def _prepare_prime_gbsa_input_files(
    iteration: int, args, prime_gbsa_dir: Path, best_poses: Path, top_rows, *, _legacy,
) -> None:
    """Build new-batch inputs after the caller verifies retirement of saved work."""
    top_tsv = (
        prime_gbsa_dir
        / "docking_top.tsv"
    )

    with top_tsv.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as f:
        writer = _legacy.csv.writer(
            f,
            delimiter="\t",
        )

        writer.writerow(
            [
                "id",
                "name",
                "docking_score",
            ]
        )

        writer.writerows(
            top_rows
        )

    ids_file = (
        prime_gbsa_dir
        / "ids.txt"
    )

    ids_file.write_text(
        "\n".join(
            str(row[0])
            for row in top_rows
        )
        + "\n",
        encoding="utf-8",
    )

    receptor_file = (
        prime_gbsa_dir
        / "receptor.maegz"
    )

    if args.prime_gbsa_receptor is not None:
        receptor_source = (
            args.prime_gbsa_receptor
        )

        if not receptor_source.exists():
            raise FileNotFoundError(
                f"prime_gbsa receptor not found: {receptor_source}"
            )

        if receptor_source.resolve() != receptor_file.resolve():
            _legacy.shutil.copy2(receptor_source, receptor_file)

    else:
        # This is a new queue, not recovery. Re-extract from the current grid.
        receptor_file.unlink(missing_ok=True)
        extractor = (
            _legacy.create_grid_receptor_extractor(
                prime_gbsa_dir
            )
        )

        _legacy.run_command(
            [
                args.schrodinger / "run",
                extractor,
                args.grid,
                receptor_file,
            ],
            cwd=prime_gbsa_dir,
        )

    pv_builder = (
        _legacy.create_prime_gbsa_pv_builder(
            prime_gbsa_dir
        )
    )

    pv_file = (
        prime_gbsa_dir
        / "prime_gbsa_input.maegz"
    )
    pv_file.unlink(missing_ok=True)

    pv_command = [args.schrodinger / 'run', pv_builder, receptor_file,
                  best_poses, ids_file, pv_file]
    if iteration == 0:
        import json
        reference_map = prime_gbsa_dir / 'reference_ids.json'
        reference_map.write_text(json.dumps({row[1]: row[0] for row in top_rows}))
        pv_command.append(reference_map)
    _legacy.run_command(pv_command, cwd=prime_gbsa_dir)

    for old_file in prime_gbsa_dir.glob(
        "*-out.maegz"
    ):
        old_file.unlink()


def _recover_prime_gbsa_work(
    iteration, args, prime_gbsa_dir, active, *,
    submit_or_poll, job_file, persist_atomtyping_failures, _legacy,
):
    """Recover saved work using dependencies captured before loading its record."""
    from graft.stages import prime_gbsa_shards
    if active is not None and active.get('mode') == prime_gbsa_shards.MODE:
        return prime_gbsa_shards.poll_batch(iteration, args, prime_gbsa_dir, active)
    if active is not None and active.get('mode')=='adam_prime_batch_v1':
        from graft.prime_gbsa_local import poll_batch
        return poll_batch(iteration,args,prime_gbsa_dir,active)
    if active is not None and active.get("mode") == "compound_queue_v1":
        from graft.prime_gbsa_queue import poll_queue
        return poll_queue(iteration, args, prime_gbsa_dir, active)
    if active is not None and active.get("mode") == "native_batch_v1":
        from graft.prime_gbsa_batch import poll_batch
        return poll_batch(iteration, args, prime_gbsa_dir, active)
    if active is not None:
        second_only = bool(getattr(args, 'second_server', None))
        from graft.prime_gbsa_streaming import collect_completed_subjobs
        from graft.schrodinger_guard import submission_guard
        if not submit_or_poll(active["command"], prime_gbsa_dir, active["compound_ids"],
                              wait_seconds=getattr(args, "prime_gbsa_license_retry_seconds", 300),
                              retries=getattr(args, "prime_gbsa_license_retries", 3),
                              on_completed_subjobs=lambda record, jobs: collect_completed_subjobs(
                                  args, iteration, prime_gbsa_dir, record, jobs),
                              submission_fence=lambda: submission_guard(args.schrodinger, "prime_gbsa"),
                              allow_submission=not second_only):
            if second_only:
                from graft.prime_gbsa_async import retire_unsubmitted_for_second_server
                if retire_unsubmitted_for_second_server(prime_gbsa_dir):
                    print('Prime: unsubmitted legacy batch retired for second-server execution.', flush=True)
                    return 0
            return None
        updated = _legacy.finish_iteration_prime_gbsa(iteration, args, prime_gbsa_dir, active["compound_ids"])
        persist_atomtyping_failures(prime_gbsa_dir, args.db_path)
        # A legacy batch already contains all its final native structures.
        output_file = max(prime_gbsa_dir.glob('*-out.maegz'), key=lambda path: path.stat().st_mtime)
        pending_coordinates = prime_gbsa_dir / 'prime_gbsa_final.pending.maegz'
        _legacy.shutil.copy2(output_file, pending_coordinates)
        pending_coordinates.replace(prime_gbsa_dir / 'prime_gbsa_final.maegz')
        job_file(prime_gbsa_dir).unlink()
        return updated


def run_iteration_prime_gbsa(
    iteration, args, iteration_dir, glide_dir, compound_ids=None, *, _legacy,
):
    from graft.prime_gbsa_async import load_job, submit_or_poll, job_file, persist_atomtyping_failures
    prime_gbsa_dir = _legacy.stage_in_iteration(iteration_dir, 'prime_gbsa')
    active = load_job(prime_gbsa_dir)
    if active is not None:
        return _legacy._recover_prime_gbsa_work(
            iteration, args, prime_gbsa_dir, active,
            submit_or_poll=submit_or_poll, job_file=job_file,
            persist_atomtyping_failures=persist_atomtyping_failures,
        )

    from graft.prime_gbsa_batch import other_submission
    if other_submission(args, prime_gbsa_dir) is not None:
        # Do not reserve a second batch: a waiting native manifest would also
        # prevent an older individual queue from refilling its remaining slots.
        print(f'Iteration {iteration}: Prime waiting for another iteration to retire.')
        return None

    if iteration == 0:
        top_rows = _legacy._prime_reference_rows(args)
        from graft import database
        priority_ids = database.attraction_order_ids(args.db_path, 0, 'prime_gbsa', [r[0] for r in top_rows])
        by_id = {r[0]: r for r in top_rows}
        top_rows = [by_id[cid] for cid in priority_ids]
    else:
        from graft import database
        top_rows = database.prime_selection_rows(
            args.db_path, iteration, args.prime_gbsa_input_count, database.amber_keep_count(args),
        )

    if compound_ids is not None:
        claimed_ids = set(compound_ids)
        top_rows = [row for row in top_rows if row[0] in claimed_ids]

    if top_rows:
        top_ids = [row[0] for row in top_rows]
        placeholders = ",".join("?" for _ in top_ids)
        done_ids = _legacy._prime_scored_ids(args, top_ids, placeholders)
        top_rows = [row for row in top_rows if row[0] not in done_ids]

    if not top_rows:
        print()
        print(
            "prime_gbsa skipped: no docked compounds."
        )
        return 0

    best_poses = args.reference_poses if iteration == 0 else glide_dir / 'best_poses.maegz'

    if not best_poses.exists():
        print()
        print(
            "WARNING: prime_gbsa skipped because "
            f"{best_poses} does not exist."
        )
        return 0

    prime_gbsa_dir = _legacy.stage_in_iteration(iteration_dir, 'prime_gbsa')

    prime_gbsa_dir.mkdir(
        parents=True,
        exist_ok=True,
    )
    from graft.prime_gbsa_queue import prepare_new_calculation
    prepare_new_calculation(args, prime_gbsa_dir)

    _legacy._prepare_prime_gbsa_input_files(
        iteration, args, prime_gbsa_dir, best_poses, top_rows,
    )

    print()
    print("PRIME_GBSA (Prime)")
    print("-" * 70)
    print(
        f"Docking top input   : {len(top_rows)}"
    )

    if len(getattr(args, 'prime_gbsa_second_servers', ())) > 1 and len(top_rows) > 1:
        from graft.stages.prime_gbsa_shards import create_batch, poll_batch
    elif getattr(args,'prime_gbsa_local_compute',False):
        from graft.prime_gbsa_local import create_batch, poll_batch
    else:
        from graft.prime_gbsa_batch import create_batch, poll_batch
    record = create_batch(args, prime_gbsa_dir, [row[0] for row in top_rows])
    return poll_batch(iteration, args, prime_gbsa_dir, record)


def finish_iteration_prime_gbsa(
    iteration, args, prime_gbsa_dir, compound_ids, *, _legacy,
):
    from graft.stages._logging import detail
    output_candidates = sorted(
        prime_gbsa_dir.glob(
            "*-out.maegz"
        ),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    if not output_candidates:
        raise RuntimeError(
            "PRIME_GBSA (Prime) completed without an *-out.maegz file."
        )

    output_file = (
        output_candidates[0]
    )

    score_extractor = (
        _legacy.create_prime_gbsa_score_extractor(
            prime_gbsa_dir
        )
    )

    score_file = (
        prime_gbsa_dir
        / "prime_gbsa_scores.tsv"
    )

    _legacy.run_command(
        [
            args.schrodinger / "run",
            score_extractor,
            output_file,
            score_file,
        ],
        cwd=prime_gbsa_dir,
    )

    updated = _legacy.update_prime_gbsa_scores(
        score_file, args.db_path, allowed_ids=compound_ids
    )

    prime_gbsa_elites = _legacy._prime_elite_rows(iteration, args)

    elite_file = (
        prime_gbsa_dir
        / "prime_gbsa_top.tsv"
    )

    with elite_file.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as f:
        writer = _legacy.csv.writer(
            f,
            delimiter="\t",
        )

        writer.writerow(
            [
                "id",
                "name",
                "docking_score",
                "prime_gbsa_score",
            ]
        )

        writer.writerows(
            prime_gbsa_elites
        )

    detail(
        f"prime_gbsa scores DB   : {updated}"
    )
    detail(
        f"GBSA elite count    : {len(prime_gbsa_elites)}"
    )

    if prime_gbsa_elites:
        detail(
            f"Best GBSA score     : {prime_gbsa_elites[0][3]}"
        )

    return updated
