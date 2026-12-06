"""Active implementation behind the stable core compatibility APIs.

Call-scoped legacy bindings retain override timing, native I/O and transactions.
Importing this module never initializes a project or starts scientific work.
"""
from __future__ import annotations


def determine_libinvent_attachment_sites(references, mcs_smarts, override=None, *, all_sites=False, reject_excess=False, _legacy):
    """
    Identify the two MCS atoms most frequently connected to substituents
    outside the common core across the iteration=0 reference set.
    """
    query = _legacy.Chem.MolFromSmarts(mcs_smarts)
    if query is None:
        raise ValueError(f'Invalid MCS SMARTS: {mcs_smarts}')
    n_query = query.GetNumAtoms()
    if override is not None:
        if len(override) != 2:
            raise ValueError('--attachment-query-indices must contain exactly two comma-separated indices.')
        sites = tuple((int(x) for x in override))
        if sites[0] == sites[1] or any((x < 0 or x >= n_query for x in sites)):
            raise ValueError('Invalid --attachment-query-indices for this MCS.')
        return sites
    counts = {qidx: [0, 0] for qidx in range(n_query)}
    max_external = {qidx: 0 for qidx in range(n_query)}
    matched = 0
    for ref in references:
        mol, match = _legacy.get_first_core_match(ref['mol'], query)
        if match is None:
            continue
        matched += 1
        core_atoms = set(match)
        for qidx, mol_idx in enumerate(match):
            atom = mol.GetAtomWithIdx(mol_idx)
            external = [nbr for nbr in atom.GetNeighbors() if nbr.GetIdx() not in core_atoms and nbr.GetAtomicNum() > 1]
            if external:
                counts[qidx][0] += 1
                counts[qidx][1] += len(external)
                max_external[qidx] = max(max_external[qidx], len(external))
    if matched != len(references):
        raise RuntimeError(f'The MCS matched only {matched}/{len(references)} iteration=0 reference ligands.')
    candidates = [(refs_count, bond_count, qidx) for qidx, (refs_count, bond_count) in counts.items() if refs_count > 0]
    candidates.sort(key=lambda x: (-x[0], -x[1], x[2]))
    boundary_count = sum((max_external[qidx] for _, _, qidx in candidates))
    if reject_excess and boundary_count > 2:
        raise _legacy.ExcessAttachmentSitesError(mcs_smarts, boundary_count)
    if all_sites and (not candidates):
        raise _legacy.InsufficientAttachmentSitesError('No attachment positions were found around the automatic generation core.', mcs_smarts)
    if not all_sites and len(candidates) < 2:
        raise _legacy.InsufficientAttachmentSitesError(f'Fewer than two variable positions were found around the MCS ({len(candidates)} found across {matched} input ligands). LibInvent requires two attachment points. For a new generation snapshot, set elite-mcs in the project TOML to a smaller compatible core or a complete scaffold containing [*:0] and [*:1]. It must retain the fixed docking core and support elite decomposition. An unchanged elite-mcs already used in an earlier snapshot is not reapplied in adaptive mode. No scaffold was created; retrying unchanged inputs will not resolve this.', mcs_smarts)
    sites = tuple((row[2] for row in candidates for _ in range(max_external[row[2]]))) if all_sites else (candidates[0][2], candidates[1][2])
    print()
    print('Combichem attachment-site analysis' if all_sites else 'LibInvent attachment-site analysis')
    print('-' * 70)
    for refs_count, bond_count, qidx in candidates:
        print(f'MCS atom {qidx:3d}: variable in {refs_count:3d}/{len(references)} references; external bonds={bond_count}')
    if len(candidates) > 2 and (not all_sites):
        print(f'WARNING: more than two variable boundary positions were found; using MCS atoms {sites[0]} and {sites[1]}.')
    return sites


def build_libinvent_scaffold(references, mcs_smarts, attachment_sites, *, require_two=True, _legacy):
    """
    Build a concrete LibInvent scaffold with [*:0] and [*:1].
    Atom/bond types are taken from an iteration=0 reference pose.
    """
    query = _legacy.Chem.MolFromSmarts(mcs_smarts)
    if query is None:
        raise ValueError(f'Invalid MCS SMARTS: {mcs_smarts}')
    template_mol = None
    template_match = None
    template_ref = None
    for ref in references:
        mol, match = _legacy.get_first_core_match(ref['mol'], query)
        if match is not None:
            template_mol = mol
            template_match = match
            template_ref = ref
            break
    if template_mol is None:
        raise RuntimeError('No reference molecule can provide a concrete MCS template.')
    rw = _legacy.Chem.RWMol()
    mol_to_query = {}
    query_to_new = {}
    for qidx, mol_idx in enumerate(template_match):
        atom = _legacy.Chem.Atom(template_mol.GetAtomWithIdx(mol_idx))
        atom.SetAtomMapNum(0)
        new_idx = rw.AddAtom(atom)
        query_to_new[qidx] = new_idx
        mol_to_query[mol_idx] = qidx
    for bond in template_mol.GetBonds():
        a = bond.GetBeginAtomIdx()
        b = bond.GetEndAtomIdx()
        if a in mol_to_query and b in mol_to_query:
            qa = mol_to_query[a]
            qb = mol_to_query[b]
            rw.AddBond(query_to_new[qa], query_to_new[qb], bond.GetBondType())
    for map_num, qidx in enumerate(attachment_sites):
        dummy = _legacy.Chem.Atom(0)
        dummy.SetAtomMapNum(map_num)
        dummy_idx = rw.AddAtom(dummy)
        rw.AddBond(query_to_new[qidx], dummy_idx, _legacy.Chem.BondType.SINGLE)
    scaffold = rw.GetMol()
    try:
        _legacy.Chem.SanitizeMol(scaffold)
    except Exception as exc:
        raise RuntimeError(f'Unable to sanitize LibInvent scaffold: {exc}') from exc
    scaffold_smiles = _legacy.Chem.MolToSmiles(scaffold, canonical=True, isomericSmiles=True)
    scaffold_smiles = _legacy.re.sub('(?<!\\[)\\*', '[*:0]', scaffold_smiles)
    if require_two and ('[*:0]' not in scaffold_smiles or '[*:1]' not in scaffold_smiles):
        raise RuntimeError(f'Generated scaffold does not contain both LibInvent attachment points: {scaffold_smiles}')
    print()
    print('LibInvent scaffold' if require_two else 'Combichem scaffold')
    print('-' * 70)
    print(f"Template reference : {template_ref['id']} ({template_ref['name']})")
    print(f'Attachment atoms   : ' + ', '.join((str(index) for index in attachment_sites)))
    print(f'Scaffold SMILES    : {scaffold_smiles}')
    return scaffold_smiles


def prepare_libinvent_scaffold(references, user_mcs_smarts, output_root, mcs_timeout=60, attachment_override=None, *, reject_excess_attachments=False, _legacy):
    """
    Resolve the common core and prepare the LibInvent scaffold.

    Three cases are supported:

    1. No user MCS:
       infer an MCS from iteration=0 references, then infer two
       LibInvent attachment positions automatically.

    2. User MCS without [*:0]/[*:1]:
       use the supplied MCS and infer two attachment positions.

    3. User MCS already containing [*:0] and [*:1]:
       treat it as a complete LibInvent scaffold and use it unchanged.

    A user-supplied SMARTS is allowed to match a subset of the reference
    ligands.  Only matching references are used for automatic attachment
    analysis and scaffold templating.
    """
    if user_mcs_smarts is None:
        mcs_smarts = _legacy.infer_mcs_smarts_from_iteration0(references, timeout=mcs_timeout)
        source = 'auto_from_iteration0'
        matched_references = references
    else:
        query = _legacy.Chem.MolFromSmarts(user_mcs_smarts)
        if query is None:
            raise ValueError(f'Invalid --mcs-smarts: {user_mcs_smarts}')
        matched_references = []
        missing = []
        for ref in references:
            mol = _legacy.Chem.RemoveHs(_legacy.Chem.Mol(ref['mol']))
            if mol.HasSubstructMatch(query, useChirality=False):
                matched_references.append(ref)
            else:
                missing.append(ref['name'])
        if not matched_references:
            raise RuntimeError('The supplied MCS SMARTS does not match any iteration=0 reference ligand.')
        mcs_smarts = user_mcs_smarts
        source = 'user'
        print()
        print(f'MCS matched references : {len(matched_references)}/{len(references)}')
        if missing:
            print('WARNING: MCS not matched in: ' + ', '.join(missing))
        print()
        print('Using user-supplied MCS')
        print('-' * 70)
        print(f'MCS SMARTS          : {mcs_smarts}')
        from graft.chemistry.scaffold import mcs_readable_smarts
        print(f'MCS SMARTS readable : {mcs_readable_smarts(mcs_smarts)}')
    has_attachment_0 = '[*:0]' in mcs_smarts
    has_attachment_1 = '[*:1]' in mcs_smarts
    if has_attachment_0 != has_attachment_1:
        raise RuntimeError('The supplied reference-mcs contains only one LibInvent attachment point. Provide both [*:0] and [*:1], or neither.')
    if has_attachment_0 and has_attachment_1:
        attachment_sites = None
        scaffold_smiles = mcs_smarts
        print()
        print('Using MCS directly as LibInvent scaffold')
        print('-' * 70)
        print(f'Scaffold SMILES    : {scaffold_smiles}')
    else:
        attachment_sites = _legacy.determine_libinvent_attachment_sites(matched_references, mcs_smarts, override=attachment_override, reject_excess=reject_excess_attachments)
        scaffold_smiles = _legacy.build_libinvent_scaffold(matched_references, mcs_smarts, attachment_sites)
    output_root.mkdir(parents=True, exist_ok=True)
    scaffold_file = output_root / 'libinvent_scaffold.smi'
    scaffold_file.write_text(scaffold_smiles + '\n', encoding='utf-8')
    mcs_file = output_root / 'mcs.smarts'
    mcs_file.write_text(mcs_smarts + '\n', encoding='utf-8')
    info_file = output_root / 'libinvent_scaffold_info.tsv'
    if attachment_sites is None:
        attachment_0 = 'predefined'
        attachment_1 = 'predefined'
    else:
        attachment_0 = attachment_sites[0]
        attachment_1 = attachment_sites[1]
    with info_file.open('w', encoding='utf-8', newline='') as f:
        writer = _legacy.csv.writer(f, delimiter='\t')
        writer.writerow(['mcs_source', 'mcs_smarts', 'attachment_0_query_atom', 'attachment_1_query_atom', 'scaffold_smiles'])
        writer.writerow([source, mcs_smarts, attachment_0, attachment_1, scaffold_smiles])
    return {'mcs_smarts': mcs_smarts, 'mcs_source': source, 'attachment_sites': attachment_sites, 'scaffold_smiles': scaffold_smiles, 'scaffold_file': scaffold_file}


def _elite_training_rows(elites, scaffold_smiles, vocabulary, score_source, *, decompose, unsupported_pair_tokens, _legacy):
    """Prepare selected/skipped rows with the existing decomposition/token policy."""
    usable = []
    skipped = []
    for row in elites:
        if len(row) == 6:
            compound_id, name, smiles, iteration, docking_score, prime_gbsa_score = row
        else:
            compound_id, name, smiles, iteration, docking_score = row
            prime_gbsa_score = None
        pair = decompose(smiles, scaffold_smiles)
        if pair is None:
            print(f'WARNING: elite cannot be decomposed for LibInvent TL: id={compound_id}, name={name}, docking={docking_score}, {score_source}={prime_gbsa_score}')
            skipped.append((compound_id, name, '[]', _legacy._plain_libinvent_scaffold(scaffold_smiles), '', 'cannot_decompose'))
            continue
        scaffold, decorators = pair
        if vocabulary is not None:
            invalid_tokens = unsupported_pair_tokens(scaffold, decorators, vocabulary)
            if invalid_tokens:
                tokens = sorted(invalid_tokens)
                print(f'Skipping TL elite: id={compound_id}, unsupported tokens={tokens}')
                skipped.append((compound_id, name, _legacy.json.dumps(tokens), scaffold, decorators, 'unsupported_tokens'))
                continue
        mol = _legacy.Chem.MolFromSmiles(smiles)
        heavy_atoms = mol.GetNumHeavyAtoms() if mol is not None else None
        ligand_efficiency = docking_score / heavy_atoms if heavy_atoms and docking_score is not None else None
        usable.append((compound_id, name, smiles, iteration, docking_score, prime_gbsa_score, heavy_atoms, ligand_efficiency, scaffold, decorators))
    return (usable, skipped)


def write_elite_libinvent_training_files(elites, scaffold_smiles, run_dir, *, prior_file=None, remote=None, score_source='prime_gbsa', _legacy):
    from graft.chemistry.libinvent_decorations import decompose
    from graft.libinvent_vocabulary import load_prior_vocabulary, unsupported_pair_tokens
    vocabulary = load_prior_vocabulary(prior_file, remote) if prior_file is not None else None
    if vocabulary is not None:
        (run_dir / 'elite_vocabulary.json').write_text(_legacy.json.dumps(vocabulary, indent=2) + '\n', encoding='utf-8')
    usable, skipped = _legacy._elite_training_rows(elites, scaffold_smiles, vocabulary, score_source, decompose=decompose, unsupported_pair_tokens=unsupported_pair_tokens)
    metadata = run_dir / 'elite_selected.tsv'
    train_file = run_dir / 'elite_train.smi'
    valid_file = run_dir / 'elite_valid.smi'
    with (run_dir / 'elite_skipped.tsv').open('w', encoding='utf-8', newline='') as f:
        writer = _legacy.csv.writer(f, delimiter='\t')
        writer.writerow(['id', 'name', 'unsupported_tokens', 'scaffold', 'R-groups', 'reason'])
        writer.writerows(skipped)
    with metadata.open('w', encoding='utf-8', newline='') as f:
        writer = _legacy.csv.writer(f, delimiter='\t')
        writer.writerow(['id', 'name', 'smiles', 'iteration', 'docking_score', score_source + '_score', 'heavy_atoms', 'ligand_efficiency', 'scaffold', 'R-groups'])
        writer.writerows(usable)
    if len(usable) < 2:
        return (metadata, None, None, len(usable))
    rows = [(row[8], row[9]) for row in usable]
    _legacy.random.Random(12345).shuffle(rows)
    n_valid = max(1, round(len(rows) * 0.2))
    if n_valid >= len(rows):
        n_valid = 1
    valid_rows = rows[:n_valid]
    train_rows = rows[n_valid:]
    _legacy._write_libinvent_training_pairs(train_file, train_rows)
    _legacy._write_libinvent_training_pairs(valid_file, valid_rows)
    print()
    print('Elite-guided LibInvent TL dataset')
    print('-' * 70)
    print(f'Requested elites    : {len(elites)}')
    print(f'Usable elites       : {len(usable)}')
    print(f'Training pairs      : {len(train_rows)}')
    print(f'Validation pairs    : {len(valid_rows)}')
    example_rows = train_rows or valid_rows
    if example_rows:
        print(f'Example scaffold    : {example_rows[0][0]}')
        print(f'Example R-groups    : {example_rows[0][1]}')
    return (metadata, train_file, valid_file, len(usable))
