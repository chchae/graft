"""Active implementation behind the stable core compatibility APIs.

Call-scoped legacy bindings retain override timing, native I/O and transactions.
Importing this module never initializes a project or starts scientific work.
"""
from __future__ import annotations


def import_reference_poses_to_sqlite(db_path, reference_poses, schrodinger, sa_score_cpus=1, *, _legacy):
    """Create the SQLite DB and load iteration=0 from the reference MAEGZ."""
    from graft import database as _database_queries
    structconvert = schrodinger / 'utilities' / 'structconvert'
    if not structconvert.exists():
        raise FileNotFoundError(f'Schrodinger structconvert not found: {structconvert}')
    with _legacy.tempfile.TemporaryDirectory(prefix='novamol_ref_') as tmpdir:
        sdf_file = _legacy.Path(tmpdir) / 'references.sdf'
        _legacy.run_command([structconvert, reference_poses, sdf_file], log_dir=_legacy.Path(db_path).parent)
        supplier = _legacy.Chem.SDMolSupplier(str(sdf_file), removeHs=False)
        references = []
        seen_names = set()
        has_reference_cache = False
        annotated_scores = dict(amber=0, prime=0, md=0)
        for index, mol in enumerate(supplier, start=1):
            if mol is None:
                print(f'WARNING: failed to read reference structure #{index}')
                continue
            if mol.GetNumHeavyAtoms() > 200:
                print(f'Skipping reference structure #{index}: {mol.GetNumHeavyAtoms()} heavy atoms')
                continue
            name = mol.GetProp('_Name').strip() if mol.HasProp('_Name') else ''
            if not name:
                name = f'REF_{index:04d}'
            if name in seen_names:
                raise RuntimeError(f'Duplicate reference title in {reference_poses}: {name}')
            seen_names.add(name)
            has_reference_cache |= mol.HasProp('s_graft_reference_scores')
            for stage in annotated_scores:
                value = _legacy._first_float_property(mol, [f'r_graft_{stage}_gbsa_score'])
                annotated_scores[stage] += value is not None and _legacy.math.isfinite(value)
            smiles = _legacy.Chem.MolToSmiles(_legacy.Chem.RemoveHs(mol), canonical=True, isomericSmiles=True)
            docking_score = _legacy._first_float_property(mol, ['r_i_docking_score', 'docking_score'])
            dg_exp = _legacy._first_float_property(mol, ['r_csv_dG\\_exp', 'r_csv_dG_exp', 'dG_exp', 'r_user_dG_exp', 'r_i_dG_exp'])
            prime_gbsa_score = _legacy._first_float_property(mol, ['r_graft_prime_gbsa_score', 'r_psp_MMGBSA_dG_Bind', 'r_psp_MMGBSA_dG_Bind(NS)', 'prime_gbsa_score'])
            if prime_gbsa_score is not None and (not _legacy.math.isfinite(prime_gbsa_score)):
                prime_gbsa_score = None
            amber_gbsa_score = _legacy._first_float_property(mol, ['r_graft_amber_gbsa_score', 'amber_gbsa_score'])
            md_gbsa_score = _legacy._first_float_property(mol, ['r_graft_md_gbsa_score', 'md_gbsa_score'])
            amber_gbsa_score = amber_gbsa_score if amber_gbsa_score is not None and _legacy.math.isfinite(amber_gbsa_score) else None
            md_gbsa_score = md_gbsa_score if md_gbsa_score is not None and _legacy.math.isfinite(md_gbsa_score) else None
            references.append((name, smiles, 0, dg_exp, docking_score, prime_gbsa_score, amber_gbsa_score, md_gbsa_score))
    if not references:
        raise RuntimeError(f'No ligand references were read from {reference_poses}')
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _legacy.open_sqlite(db_path)
    try:
        _database_queries._legacy_enable_foreign_keys(conn)
        _legacy.create_sqlite_schema(conn)
        _legacy.ensure_schema_columns(conn)
        from graft.database import insert_reference_compounds
        insert_reference_compounds(conn, references)
        if has_reference_cache:
            from graft.database import mark_reference_cache_import
            mark_reference_cache_import(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        raise
    else:
        conn.close()
    from graft.chemistry.descriptors import store_reference_descriptors
    store_reference_descriptors(db_path, sa_score_cpus)
    print()
    print('SQLite project database initialized')
    print('-' * 70)
    print(f'Database            : {db_path}')
    print(f'Reference poses     : {reference_poses}')
    print(f'References inserted : {len(references)}')
    print('Annotated GBSA scores: ' + ', '.join((f'{stage}={count}' for stage, count in annotated_scores.items())))
    print('Reference score cache: ' + ('present; validating provenance and ensembles before reuse' if has_reference_cache else 'absent; scalar scores imported when present; no validated MD ensemble cache'), flush=True)
    return bool(has_reference_cache)


def initialize_project_database(db_path, reference_poses, schrodinger, sa_score_cpus=1, *, _legacy):
    from graft import database as _database_queries
    db_path = _legacy.Path(db_path).resolve()
    if db_path.exists():
        conn = _legacy.open_sqlite(db_path)
        try:
            _database_queries._legacy_enable_foreign_keys(conn)
            table_exists = _database_queries._legacy_has_compound_table(conn).fetchone() is not None
            if table_exists:
                row = _database_queries._legacy_reference_count(conn).fetchone()
                reference_count = row[0] if row is not None else 0
                total_count = _database_queries._legacy_compound_count(conn).fetchone()[0]
            else:
                reference_count = 0
                total_count = 0
        finally:
            conn.close()
        if table_exists and reference_count > 0:
            with _legacy.open_sqlite(db_path) as conn:
                _legacy.ensure_schema_columns(conn)
            from graft.chemistry.descriptors import store_reference_descriptors
            store_reference_descriptors(db_path, sa_score_cpus)
            print()
            print('Using existing SQLite project database')
            print('-' * 70)
            print(f'Database            : {db_path}')
            print(f'Reference compounds : {reference_count}')
            from graft.database import reference_cache_import_pending
            return reference_cache_import_pending(db_path)
        if not table_exists:
            print()
            print('Existing SQLite file has no compound table')
            print('-' * 70)
            print(f'Database            : {db_path}')
            print('Initializing schema and reference compounds...')
        else:
            if total_count:
                raise RuntimeError('Existing SQLite database contains compounds but no iteration=0 references; refusing to discard existing data.')
            print()
            print('Existing SQLite database has no iteration=0 references')
            print('-' * 70)
            print(f'Database            : {db_path}')
            print('Importing reference compounds...')
    return _legacy.import_reference_poses_to_sqlite(db_path, reference_poses, schrodinger, sa_score_cpus=sa_score_cpus)


def get_reference_compounds(db_path, *, _legacy):
    from graft import database as _database_queries
    references = []
    with _legacy.db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_reference_pose_rows(cur)
            rows = cur.fetchall()
    for compound_id, name, smiles, docking_score, dg_exp in rows:
        mol = _legacy.Chem.MolFromSmiles(smiles)
        if mol is None:
            print(f'WARNING: invalid reference SMILES id={compound_id}, name={name}')
            continue
        references.append({'id': compound_id, 'name': name, 'smiles': smiles, 'mol': mol, 'fp': _legacy.FP_GENERATOR.GetFingerprint(mol), 'docking_score': docking_score, 'dG_exp': dg_exp})
    if not references:
        raise RuntimeError('No iteration=0 reference compounds.')
    return references


def select_reference_by_known_mcs(references, mcs_smarts, energy_field, *, _legacy):
    pattern = _legacy.Chem.MolFromSmarts(mcs_smarts)
    if pattern is None:
        raise ValueError(f'Invalid MCS SMARTS: {mcs_smarts}')
    candidates = [ref for ref in references if ref['mol'].HasSubstructMatch(pattern)]
    if not candidates:
        raise RuntimeError('No iteration=0 reference contains the supplied MCS SMARTS.')
    chosen_field = energy_field
    if chosen_field == 'auto':
        if any((ref['docking_score'] is not None for ref in candidates)):
            chosen_field = 'docking_score'
        elif any((ref['dG_exp'] is not None for ref in candidates)):
            chosen_field = 'dG_exp'
        else:
            raise RuntimeError('MCS-matching reference ligands have neither docking_score nor dG_exp.')
    scored = [ref for ref in candidates if ref[chosen_field] is not None]
    if not scored:
        raise RuntimeError(f'No MCS-matching reference has a value for {chosen_field}.')
    best_ref = min(scored, key=lambda ref: ref[chosen_field])
    print()
    print('Known-MCS reference selection')
    print('-' * 70)
    print(f'MCS SMARTS          : {mcs_smarts}')
    from graft.chemistry.scaffold import mcs_readable_smarts
    print(f'MCS SMARTS readable : {mcs_readable_smarts(mcs_smarts)}')
    print(f'Matching references : {len(candidates)}')
    print(f'Energy field        : {chosen_field}')
    print(f"Selected reference  : {best_ref['id']} ({best_ref['name']})")
    print(f'Reference value     : {best_ref[chosen_field]}')
    return (best_ref, pattern, chosen_field)


def assign_reference_compounds(iteration, args, *, _legacy):
    """
    Assign each compound in the current iteration to the most similar
    iteration=0 reference ligand.

    Similarity:
        Morgan fingerprint, radius=2, fpSize=2048 (ECFP4-like)
        Tanimoto coefficient.

    If a core SMARTS is available, iteration=0 references that cannot
    match the core are excluded from the pose-template candidate set.
    The core SMARTS is used only as a compatibility filter here; it is
    NOT used to rank references.

    DB fields:
        similar_to -> selected iteration=0 reference id
        similarity -> Tanimoto similarity to that reference
    """
    from graft import database as _database_queries
    from graft.database import validate_crem_parent_assignments
    if validate_crem_parent_assignments(args.db_path, iteration):
        print(f'Iteration {iteration}: using frozen generation-parent elite docking poses/MCS for Glide.', flush=True)
        return
    references = _legacy.get_reference_compounds(args.db_path)
    candidate_references = references
    if args.mcs_smarts is not None:
        pattern = _legacy.Chem.MolFromSmarts(args.mcs_smarts)
        if pattern is None:
            raise ValueError(f'Invalid MCS SMARTS: {args.mcs_smarts}')
        compatible = [ref for ref in references if ref['mol'].HasSubstructMatch(pattern, useChirality=False)]
        if compatible:
            candidate_references = compatible
            excluded = len(references) - len(compatible)
            print()
            print('Reference-pose candidate set')
            print('-' * 70)
            print(f'iteration=0 references : {len(references)}')
            print(f'MCS-compatible         : {len(compatible)}')
            if excluded:
                print(f'Excluded               : {excluded}')
        else:
            raise RuntimeError('None of the iteration=0 reference ligands match the current MCS/core SMARTS.')
    reference_fps = [ref['fp'] for ref in candidate_references]
    assigned = 0
    invalid = 0
    similarity_values = []
    with _legacy.db_connect(args.db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_unscored_assignment_rows(cur, (iteration,))
            compounds = cur.fetchall()
            for compound_id, smiles in compounds:
                mol = _legacy.Chem.MolFromSmiles(smiles)
                if mol is None:
                    print(f'WARNING: invalid SMILES id={compound_id}')
                    _database_queries._legacy_clear_reference_assignment(cur, (compound_id,))
                    invalid += 1
                    continue
                query_fp = _legacy.FP_GENERATOR.GetFingerprint(mol)
                similarities = _legacy.DataStructs.BulkTanimotoSimilarity(query_fp, reference_fps)
                best_idx = max(range(len(similarities)), key=similarities.__getitem__)
                best_ref = candidate_references[best_idx]
                similarity = float(similarities[best_idx])
                _database_queries._legacy_store_reference_assignment(cur, (best_ref['id'], similarity, compound_id))
                assigned += 1
                similarity_values.append(similarity)
    print()
    print('Nearest-reference assignment')
    print('-' * 70)
    print(f'Compounds assigned     : {assigned}')
    print(f'Invalid/unassigned     : {invalid}')
    if similarity_values:
        print(f'Similarity min         : {min(similarity_values):.3f}')
        print(f'Similarity mean        : {sum(similarity_values) / len(similarity_values):.3f}')
        print(f'Similarity max         : {max(similarity_values):.3f}')
    return assigned


def infer_mcs_smarts_from_iteration0(references, timeout=60, *, _legacy):
    """Infer an MCS shared by all supplied ligands (references or elites)."""
    mols = [_legacy.Chem.RemoveHs(_legacy.Chem.Mol(ref['mol'])) for ref in references]
    if len(mols) < 2:
        raise RuntimeError('At least two input ligands are required for automatic MCS extraction.')
    parameters = _legacy.rdFMCS.MCSParameters()
    parameters.MaximizeBonds = True
    parameters.Threshold = 1.0
    parameters.Timeout = timeout
    parameters.Verbose = False
    parameters.AtomTyper = _legacy.rdFMCS.AtomCompare.CompareElements
    parameters.BondTyper = _legacy.rdFMCS.BondCompare.CompareOrder
    parameters.AtomCompareParameters.MatchValences = False
    parameters.AtomCompareParameters.RingMatchesRingOnly = True
    parameters.BondCompareParameters.RingMatchesRingOnly = True
    parameters.AtomCompareParameters.CompleteRingsOnly = True
    parameters.BondCompareParameters.CompleteRingsOnly = True
    result = _legacy.rdFMCS.FindMCS(mols, parameters)
    if result.canceled:
        raise _legacy.MCSSearchTimeoutError(f'RDKit MCS search timed out after {timeout} seconds for {len(mols)} ligands. Increase mcs-timeout in the project TOML. For an explicit generation core, use elite-mcs / --elite-mcs.')
    if not result.smartsString:
        raise RuntimeError('Unable to determine an MCS from iteration=0 ligands.')
    query = _legacy.Chem.MolFromSmarts(result.smartsString)
    if query is None or query.GetNumHeavyAtoms() == 0:
        raise RuntimeError('RDKit returned an invalid/empty MCS SMARTS.')
    print()
    print('Automatic MCS extraction')
    print('-' * 70)
    print(f'Reference ligands   : {len(mols)}')
    print(f'MCS atoms           : {result.numAtoms}')
    print(f'MCS bonds           : {result.numBonds}')
    print(f'MCS SMARTS          : {result.smartsString}')
    from graft.chemistry.scaffold import mcs_display_summary, mcs_readable_smarts
    print(f'MCS SMARTS readable : {mcs_readable_smarts(result.smartsString)}')
    summary = mcs_display_summary(result.smartsString)
    print(f'MCS SMARTS summary  : {summary}')
    print(f'MCS summary readable: {mcs_readable_smarts(summary)}')
    return result.smartsString
