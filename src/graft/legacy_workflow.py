"""Preserved legacy entry-point implementations behind the core compatibility API.

The independent stage path remains authoritative. Legacy callers retain their
original scientific sequence and resolve core overrides on every use.
"""

def run_reference_guided_docking(iteration, args, glide_root, *, _legacy):
    print()
    print('=' * 70)
    print('REFERENCE-GUIDED MCS CORE DOCKING')
    print('=' * 70)
    _legacy.assign_reference_compounds(iteration, args)
    groups = _legacy.get_reference_groups(iteration, args.db_path)
    print()
    print(f'Reference groups : {len(groups)}')
    if not groups:
        return 0
    all_compounds = []
    for reference_id, compounds in sorted(groups.items()):
        for compound_id, name, smiles, similarity in compounds:
            all_compounds.append((compound_id, name, smiles, reference_id, similarity))
    print(f'Undocked compounds: {len(all_compounds)}')
    print()
    print('Running one LigPrep job for all undocked compounds')
    print('-' * 70)
    all_input = _legacy.write_all_ligprep_input(all_compounds, glide_root)
    ligprep = _legacy.run_ligprep_once(schrodinger=args.schrodinger, input_file=all_input, glide_root=glide_root, host=getattr(args, 'ligprep_host', args.host), ph=args.ligprep_ph, pht=args.ligprep_pht, max_states=args.ligprep_max_states, max_stereo=args.ligprep_max_stereo, ring_confs=args.ligprep_ring_confs, cpus=getattr(args, 'ligprep_cpus', None))
    print()
    print('Splitting prepared ligands by reference')
    print('-' * 70)
    group_ligand_files = _legacy.split_ligprep_by_reference(schrodinger=args.schrodinger, ligprep_file=ligprep, groups=groups, glide_root=glide_root)
    reference_extractor = _legacy.create_reference_extractor(glide_root)
    from graft.database import freeze_glide_pose_policy
    from graft.glide_pose_selection import CONTACT_POSES_PER_LIG
    pose_point = freeze_glide_pose_policy(args.db_path, iteration, getattr(args, 'attraction_point', None))
    score_extractor = _legacy.create_score_extractor(glide_root, attraction_point=pose_point)
    best_pose_merger = _legacy.create_best_pose_merger(glide_root)
    core_atom_matcher = _legacy.create_core_atom_matcher(glide_root)
    jobs = []
    print()
    print('Submitting all reference-group Glide jobs')
    print('-' * 70)
    for reference_id, compounds in sorted(groups.items()):
        ligand_file = group_ligand_files.get(reference_id)
        if ligand_file is None:
            print(f'Skipping reference {reference_id}: no prepared ligands.')
            continue
        reference_name = _legacy.get_reference_name(reference_id, args.db_path)
        group_dir = glide_root / f'ref_{reference_id}'
        group_dir.mkdir(parents=True, exist_ok=True)
        reference_file = group_dir / '_reference.maegz'
        similarities = [x[3] for x in compounds if x[3] is not None]
        print()
        print(f'Reference {reference_id} ({reference_name}) : {len(compounds)} compounds')
        if similarities:
            print(f'  similarity range: {min(similarities):.3f} - {max(similarities):.3f}')
        _legacy.extract_reference_pose(schrodinger=args.schrodinger, extractor=reference_extractor, reference_sdf=args.reference_poses, reference_name=reference_name, output_file=reference_file, cwd=group_dir)
        core_smarts = None
        core_atoms = None
        if args.mcs_smarts is not None:
            core_smarts = args.mcs_smarts
            core_atoms = _legacy.get_core_atoms_from_reference(schrodinger=args.schrodinger, matcher_script=core_atom_matcher, reference_file=reference_file, mcs_smarts=args.mcs_smarts, cwd=group_dir)
            print(f'  known MCS core atoms: {core_atoms}')
        glide_input = _legacy.write_constrained_glide_input(group_dir=group_dir, grid_file=args.grid, ligand_file=ligand_file, reference_file=reference_file, core_smarts=core_smarts, core_atoms=core_atoms, poses_per_lig=CONTACT_POSES_PER_LIG if pose_point is not None else 1)
        job = _legacy.submit_glide(schrodinger=args.schrodinger, glide_input=glide_input, group_dir=group_dir, host=getattr(args, 'glide_host', args.host), cpus=getattr(args, 'glide_cpus', None))
        job.update({'reference_id': reference_id, 'reference_name': reference_name, 'reference_file': reference_file, 'input_count': len(compounds)})
        jobs.append(job)
    if not jobs:
        print('No Glide jobs were submitted.')
        return 0
    print()
    print(f'Submitted Glide jobs: {len(jobs)}')
    completed_jobs, failed_jobs, timed_out_jobs = _legacy.wait_for_glide_jobs(jobs=jobs, poll_interval=args.poll_interval, completion_fraction=args.completion_fraction, tail_timeout=args.tail_timeout, timeout_seconds=args.glide_timeout)
    if timed_out_jobs:
        timeout_report = glide_root / 'timed_out_groups.tsv'
        _legacy.write_timed_out_report(timed_out_jobs, timeout_report)
        print()
        print(f'Timed-out groups report: {timeout_report}')
    total_updated = 0
    group_best_pose_files = []
    print()
    print('Collecting docking scores and best poses')
    print('-' * 70)
    for job in completed_jobs:
        try:
            score_file, group_best_pose_file = _legacy.extract_scores_and_best_poses(schrodinger=args.schrodinger, extractor=score_extractor, pose_file=job['output_file'], group_dir=job['group_dir'])
            group_best_pose_files.append(group_best_pose_file)
            updated = _legacy.update_scores(score_file, args.db_path)
            total_updated += updated
            print(f"Reference {job['reference_id']} : input={job['input_count']}, updated={updated}, failed/no-pose={job['input_count'] - updated}")
        finally:
            ref_file = job['reference_file']
            if ref_file.exists():
                ref_file.unlink()
    for job in failed_jobs:
        ref_file = job['reference_file']
        if ref_file.exists():
            ref_file.unlink()
    merged_best_poses = None
    if group_best_pose_files:
        merged_best_poses = _legacy.merge_best_pose_files(schrodinger=args.schrodinger, merger_script=best_pose_merger, input_files=group_best_pose_files, output_file=glide_root / 'best_poses.maegz', cwd=glide_root)
        if merged_best_poses is not None:
            print()
            print(f'Best poses          : {merged_best_poses}')
    print()
    print(f'Completed Glide jobs : {len(completed_jobs)}')
    print(f'Failed Glide jobs    : {len(failed_jobs)}')
    print(f'Timed-out jobs       : {len(timed_out_jobs)}')
    print(f'Total scores updated : {total_updated}')
    return total_updated


def run_iteration(iteration, args, *, _legacy):
    print()
    print('=' * 70)
    print(f'ITERATION {iteration}')
    print('=' * 70)
    iteration_dir = _legacy.iteration_directory(args.output, iteration)
    reinvent_dir = _legacy.stage_in_iteration(iteration_dir, 'reinvent')
    glide_dir = _legacy.stage_in_iteration(iteration_dir, 'glide')
    reinvent_dir.mkdir(parents=True, exist_ok=True)
    glide_dir.mkdir(parents=True, exist_ok=True)
    total, docked = _legacy.get_iteration_counts(iteration, args.db_path)
    if total == 0:
        print()
        print('Running REINVENT4 LibInvent scaffold decoration')
        print('-' * 70)
        print(f'Original prior      : {args.libinvent_prior}')
        print(f'LibInvent scaffold  : {args.libinvent_scaffold_file}')
        print(f'Sample size         : {args.sample_size}')
        model_for_sampling = args.libinvent_prior
        if iteration >= 2:
            elites = _legacy.select_global_elites(target_iteration=iteration, best_count=args.prime_gbsa_elite_count, db_path=args.db_path)
            print()
            print('Global prime_gbsa elite selection')
            print('-' * 70)
            print(f'Requested           : {args.prime_gbsa_elite_count}')
            print(f'Selected total      : {len(elites)}')
            if elites:
                prime_gbsa_scores = [row[5] for row in elites if row[5] is not None]
                if prime_gbsa_scores:
                    print(f'Best GBSA score     : {min(prime_gbsa_scores)}')
                    print(f'Worst selected GBSA : {max(prime_gbsa_scores)}')
            elite_metadata, elite_train, elite_valid, usable_elites = _legacy.write_elite_libinvent_training_files(elites=elites, scaffold_smiles=args.libinvent_scaffold_smiles, run_dir=reinvent_dir, prior_file=args.libinvent_prior)
            if usable_elites >= 2:
                print()
                print('Fine-tuning ORIGINAL LibInvent prior on global elites')
                print('-' * 70)
                print(f'TL epochs           : {args.elite_tl_epochs}')
                model_for_sampling = _legacy.run_libinvent_elite_transfer_learning(run_dir=reinvent_dir, prior_file=args.libinvent_prior, train_file=elite_train, valid_file=elite_valid, epochs=args.elite_tl_epochs)
            else:
                print('WARNING: fewer than two usable elite LibInvent pairs; sampling from the original prior for this iteration.')
        print()
        print(f'Sampling model      : {model_for_sampling}')
        generated_file = _legacy.run_libinvent_sampling(run_dir=reinvent_dir, libinvent_prior=model_for_sampling, scaffold_file=args.libinvent_scaffold_file, sample_size=args.sample_size)
        inserted = _legacy.insert_generated(csv_file=generated_file, iteration=iteration, target_count=args.target_count, db_path=args.db_path)
        if inserted == 0:
            raise RuntimeError('No novel LibInvent molecules were inserted.')
    else:
        print(f'iteration {iteration} already contains {total} compounds.')
        print(f'Docked: {docked}/{total}')
    updated = _legacy.run_reference_guided_docking(iteration=iteration, args=args, glide_root=glide_dir)
    print()
    print(f'Docking scores updated : {updated}')
    prime_gbsa_updated = _legacy.run_iteration_prime_gbsa(iteration=iteration, args=args, iteration_dir=iteration_dir, glide_dir=glide_dir)
    print()
    print(f'prime_gbsa scores updated : {prime_gbsa_updated}')
    _legacy.print_iteration_statistics(iteration, args.db_path)
