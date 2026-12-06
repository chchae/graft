"""Active implementation behind the stable core compatibility APIs.

Call-scoped legacy bindings retain override timing, native I/O and transactions.
Importing this module never initializes a project or starts scientific work.
"""
from __future__ import annotations


def write_constrained_glide_input(group_dir, grid_file, ligand_file, reference_file, core_smarts=None, core_atoms=None, *, poses_per_lig=1, _legacy):
    if type(poses_per_lig) is not int or poses_per_lig < 1:
        raise ValueError('poses_per_lig must be a positive integer')
    reference = _legacy.re.fullmatch('ref_(\\d+)', group_dir.name)
    basename = f'glide_{int(reference[1]):02d}' if reference else 'glide'
    glide_input = group_dir / f'{basename}.in'
    if core_smarts:
        if not core_atoms:
            raise ValueError('core_atoms is required when core_smarts is supplied.')
        core_block = f'CORE_DEFINITION smarts\nCORE_SMARTS "{core_smarts}"\nCORE_ATOMS {core_atoms}\nCORE_RESTRAIN True\nCORE_FILTER True\nCORECONS_FALLBACK False'
    else:
        core_block = 'CORE_DEFINITION mcssmarts\nCORE_RESTRAIN True\nCORE_FILTER True\nCORECONS_FALLBACK False'
    text = f'GRIDFILE {grid_file}\nLIGANDFILE {ligand_file}\n\nPRECISION SP\nMAX_ITERATIONS 50\n\nPOSE_OUTTYPE ligandlib\nPOSES_PER_LIG {poses_per_lig}\n\nUSE_REF_LIGAND True\nREF_LIGAND_FILE {reference_file}\n\n{core_block}\nCORE_POS_MAX_RMSD 1.0\n'
    glide_input.write_text(text, encoding='utf-8')
    return glide_input


def submit_glide(schrodinger, glide_input, group_dir, host, cpus=None, *, ligand_count=None, molecules_per_job=50, memory_mb=None, submitter=None, _legacy):
    """Submit a Glide job and return immediately; intentionally no -WAIT."""
    from graft.config import glide_job_options, schrodinger_job_options
    options = glide_job_options(host, ligand_count, cpus, molecules_per_job=molecules_per_job) if ligand_count is not None else schrodinger_job_options(host, cpus, split_jobs=True)
    if memory_mb is not None:
        if isinstance(memory_mb, bool) or not isinstance(memory_mb, int) or memory_mb <= 0:
            raise ValueError('Glide memory_mb must be a positive integer')
        options += ['-QARGS', f'--mem={memory_mb}M']
    cmd = [schrodinger / 'glide', glide_input, *options, '-OVERWRITE']
    from graft.stages._logging import command_display
    print('$', command_display(cmd))
    from graft.glide_recovery import submit
    job_id = (submitter or submit)(schrodinger, cmd, group_dir)
    return {'job_id': job_id, 'group_dir': group_dir, 'glide_input': glide_input, 'output_file': group_dir / f'{glide_input.stem}_lib.maegz', 'log_file': group_dir / f'{glide_input.stem}.log'}


def extract_scores_and_best_poses(schrodinger, extractor, pose_file, group_dir, *, _legacy):
    score_file = group_dir / 'docking_scores.tsv'
    best_pose_file = group_dir / 'best_poses.maegz'
    _legacy.run_command([schrodinger / 'run', extractor, pose_file, score_file, best_pose_file], cwd=group_dir)
    if not score_file.exists():
        raise RuntimeError('Docking score output was not created.')
    if not best_pose_file.exists():
        with score_file.open(newline='') as stream:
            reader = _legacy.csv.DictReader(stream, delimiter='\t')
            if reader.fieldnames != ['id', 'docking_score'] or next(reader, None) is not None:
                raise RuntimeError('Best-pose output was not created.')
    return (score_file, best_pose_file)


def merge_best_pose_files(schrodinger, merger_script, input_files, output_file, cwd, *, _legacy):
    input_files = [_legacy.Path(path) for path in input_files if _legacy.Path(path).exists()]
    if not input_files:
        return None
    if output_file.exists():
        output_file.unlink()
    _legacy.run_command([schrodinger / 'run', merger_script, output_file, *input_files], cwd=cwd, log_message=f'Merge best poses: {len(input_files)} files -> {output_file.name}')
    if not output_file.exists():
        raise RuntimeError('Merged best_poses.maegz was not created.')
    return output_file


def update_scores(score_file, db_path, *, _legacy):
    from graft import database as _database_queries
    scores = []
    with score_file.open('r', encoding='utf-8', newline='') as f:
        reader = _legacy.csv.DictReader(f, delimiter='\t')
        for row in reader:
            scores.append((float(row['docking_score']), int(row['id'])))
    updated = 0
    with _legacy.db_connect(db_path) as conn:
        with conn.cursor() as cur:
            for score, compound_id in scores:
                _database_queries._legacy_store_docking_scores(cur, (score, compound_id))
                if cur.fetchone() is not None:
                    updated += 1
    return updated
