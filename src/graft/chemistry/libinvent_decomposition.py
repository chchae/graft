"""Pure attachment-aware LibInvent decomposition, independent of workflow I/O.

Default calls use only RDKit/stdlib. Legacy core wrappers supply explicit hooks
for the existing dynamic binding contracts without importing core here.
"""
import re
import sys
from rdkit import Chem, rdBase


def _plain_libinvent_scaffold(scaffold_smiles, *, _hooks=None):
    """Convert mapped LibInvent dummies to the vocabulary-supported [*] token."""
    _hooks = sys.modules[__name__] if _hooks is None else _hooks
    return _hooks.re.sub(r"\[\*:\d+\]", "[*]", scaffold_smiles)


def _normalize_libinvent_decorator_dummy(smiles, *, _hooks=None):
    """Normalize decorator dummy atoms to LibInvent's bare '*' token.

    LibInvent uses different vocabularies for the two TL columns:
      scaffold   -> '[*]'
      decoration -> '*'
    """
    _hooks = sys.modules[__name__] if _hooks is None else _hooks
    if smiles is None:
        return None

    # RDKit may serialize an unmapped dummy atom as either '*' or '[*]'.
    # The LibInvent decoration vocabulary supports bare '*' only.
    return smiles.replace("[*]", "*")


def _scaffold_attachment_layout(scaffold_smiles, *, _hooks=None):
    """
    Parse the mapped LibInvent scaffold as a SMARTS-like query.

    The mapped dummy atoms [*:0], [*:1], ... are retained in the query and
    therefore match the first atom of each decorator directly.  This avoids
    introducing artificial implicit-H/valence constraints by deleting the
    dummies before matching.
    """
    _hooks = sys.modules[__name__] if _hooks is None else _hooks
    query = _hooks.Chem.MolFromSmarts(scaffold_smiles)
    if query is None:
        raise ValueError(
            f"Invalid LibInvent scaffold query: {scaffold_smiles}"
        )

    dummy_info = []
    for atom in query.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        neighbors = list(atom.GetNeighbors())
        if len(neighbors) != 1:
            raise RuntimeError(
                "Every LibInvent dummy atom must have exactly one scaffold neighbor."
            )
        dummy_info.append(
            (
                atom.GetIdx(),
                atom.GetAtomMapNum(),
                neighbors[0].GetIdx(),
            )
        )

    if not dummy_info:
        raise RuntimeError(
            "LibInvent scaffold has no attachment dummy atoms."
        )

    label_order = [
        int(x)
        for x in _hooks.re.findall(r"\[\*:(\d+)\]", scaffold_smiles)
    ]
    if len(label_order) != len(dummy_info):
        label_order = [
            map_num
            for _, map_num, _ in sorted(
                dummy_info,
                key=lambda item: (item[1], item[0]),
            )
        ]

    by_label = {
        map_num: {
            "dummy_qidx": dummy_qidx,
            "core_qidx": core_qidx,
        }
        for dummy_qidx, map_num, core_qidx in dummy_info
    }

    dummy_query_indices = {
        dummy_qidx
        for dummy_qidx, _, _ in dummy_info
    }

    return (
        query,
        by_label,
        label_order,
        dummy_query_indices,
        _hooks._plain_libinvent_scaffold(scaffold_smiles),
    )


def _extract_decorator_fragment(
    mol,
    component_atoms,
    root_atom_idx,
    core_atom_idx, *, _hooks=None):
    _hooks = sys.modules[__name__] if _hooks is None else _hooks
    component_atoms = sorted(component_atoms)
    component_set = set(component_atoms)
    old_to_new = {}
    rw = _hooks.Chem.RWMol()

    for old_idx in component_atoms:
        atom = _hooks.Chem.Atom(mol.GetAtomWithIdx(old_idx))
        atom.SetAtomMapNum(0)
        old_to_new[old_idx] = rw.AddAtom(atom)

    for bond in mol.GetBonds():
        a = bond.GetBeginAtomIdx()
        b = bond.GetEndAtomIdx()
        if a in component_set and b in component_set:
            rw.AddBond(
                old_to_new[a],
                old_to_new[b],
                bond.GetBondType(),
            )

    connecting_bond = mol.GetBondBetweenAtoms(
        core_atom_idx,
        root_atom_idx,
    )
    if connecting_bond is None:
        return None

    dummy = _hooks.Chem.Atom(0)
    dummy.SetAtomMapNum(0)
    dummy_idx = rw.AddAtom(dummy)
    rw.AddBond(
        dummy_idx,
        old_to_new[root_atom_idx],
        connecting_bond.GetBondType(),
    )

    frag = rw.GetMol()
    try:
        _hooks.Chem.SanitizeMol(frag)
    except Exception:
        return None

    decorator_smiles = _hooks.Chem.MolToSmiles(
        frag,
        canonical=True,
        isomericSmiles=True,
    )

    return _hooks._normalize_libinvent_decorator_dummy(
        decorator_smiles
    )


def decompose_elite_for_libinvent(smiles, scaffold_smiles, *, _hooks=None):
    """Return (scaffold, pipe-separated decorators) for LibInvent TL."""
    _hooks = sys.modules[__name__] if _hooks is None else _hooks
    mol = _hooks.Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    result = _hooks._match_elite_to_scaffold(mol, scaffold_smiles)
    return result[0] if result is not None else None


def _match_elite_to_scaffold(mol, scaffold_smiles, *, _hooks=None):
    """Return a valid decomposition and its exact attachment-aware atom match."""
    _hooks = sys.modules[__name__] if _hooks is None else _hooks

    (
        scaffold_query,
        attachment_by_label,
        label_order,
        dummy_query_indices,
        tl_scaffold,
    ) = _hooks._scaffold_attachment_layout(scaffold_smiles)

    # Symmetric cores can put a wildcard on a retained branch in the first
    # embedding. Preserve the first valid match, including label permutations.
    for match in mol.GetSubstructMatches(scaffold_query, useChirality=False, uniquify=False):
        decorators = _hooks._decompose_elite_match(
            mol, match, attachment_by_label, label_order, dummy_query_indices,
        )
        if decorators is not None:
            return (tl_scaffold, "|".join(decorators)), match
    return None


def _decompose_elite_match(mol, match, attachment_by_label, label_order, dummy_query_indices, *, _hooks=None):
    """Validate and extract decorators for one fixed scaffold embedding."""
    _hooks = sys.modules[__name__] if _hooks is None else _hooks

    core_atoms = {
        match[qidx]
        for qidx in range(len(match))
        if qidx not in dummy_query_indices
    }

    # Any heavy-atom branch leaving the core must correspond to one of the
    # scaffold's declared attachment points.
    allowed_core_mol_atoms = {
        match[info["core_qidx"]]
        for info in attachment_by_label.values()
    }

    for mol_idx in core_atoms:
        has_external = any(
            nbr.GetIdx() not in core_atoms
            and nbr.GetAtomicNum() > 1
            for nbr in mol.GetAtomWithIdx(mol_idx).GetNeighbors()
        )
        if has_external and mol_idx not in allowed_core_mol_atoms:
            return None

    decorators = []
    seen_components = []

    for label in label_order:
        info = attachment_by_label.get(label)
        if info is None:
            return None

        core_mol_idx = match[info["core_qidx"]]
        root = match[info["dummy_qidx"]]

        if root in core_atoms:
            return None

        # Traverse the complete decorator starting from the atom matched by
        # the wildcard dummy while never entering the fixed core.
        component = set()
        stack = [root]
        while stack:
            idx = stack.pop()
            if idx in component or idx in core_atoms:
                continue
            component.add(idx)
            for nbr in mol.GetAtomWithIdx(idx).GetNeighbors():
                nidx = nbr.GetIdx()
                if nidx not in component and nidx not in core_atoms:
                    stack.append(nidx)

        if any(component & previous for previous in seen_components):
            return None
        seen_components.append(component)

        core_contacts = set()
        for idx in component:
            for nbr in mol.GetAtomWithIdx(idx).GetNeighbors():
                if nbr.GetIdx() in core_atoms:
                    core_contacts.add(nbr.GetIdx())

        if core_contacts != {core_mol_idx}:
            return None

        decorator = _hooks._extract_decorator_fragment(
            mol,
            component,
            root,
            core_mol_idx,
        )
        if decorator is None:
            return None

        decorators.append(decorator)

    if not decorators:
        return None

    return decorators



def retained_core_query(scaffold):
    # SMARTS serialization may reorder atoms: remove dummies using parsed indices.
    core = Chem.RWMol(Chem.MolFromSmarts(Chem.MolToSmarts(scaffold)))
    for index in sorted((atom.GetIdx() for atom in core.GetAtoms() if atom.GetAtomicNum() == 0), reverse=True):
        core.RemoveAtom(index)
    return core.GetMol()


def decompose_with_hydrogen(smiles, scaffold, *, _hooks=None, _assemble=None):
    """Preserve heavy-only matching; accept H fallbacks only after exact assembly."""
    _hooks = sys.modules[__name__] if _hooks is None else _hooks
    pair = _hooks.decompose_elite_for_libinvent(smiles, scaffold)
    if pair is not None:
        return pair
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    expanded = Chem.AddHs(mol)
    query, sites, labels, dummies, plain = _hooks._scaffold_attachment_layout(scaffold)
    for match in expanded.GetSubstructMatches(query, useChirality=False, uniquify=False):
        core = {match[i] for i in range(len(match)) if i not in dummies}
        roots = [match[sites[label]['dummy_qidx']] for label in labels]
        if not any(expanded.GetAtomWithIdx(i).GetAtomicNum() == 1 for i in roots):
            continue
        if any(expanded.GetAtomWithIdx(i).GetAtomicNum() == 1 for i in core):
            continue
        # Retain all existing undeclared-branch, overlap and core-contact checks.
        parts = _hooks._decompose_elite_match(expanded, match, sites, labels, dummies)
        if parts is None:
            continue
        normalized = []
        for part, root in zip(parts, roots):
            atom = expanded.GetAtomWithIdx(root)
            if atom.GetAtomicNum() == 1 and atom.GetIsotope() == 0:
                normalized.append('*')
            else:
                with rdBase.BlockLogs():
                    fragment = Chem.RemoveHs(Chem.MolFromSmiles(part))
                normalized.append(_hooks._normalize_libinvent_decorator_dummy(
                    Chem.MolToSmiles(fragment, isomericSmiles=True)))
        decorators = '|'.join(normalized)
        if _assemble is None:
            from graft.chemistry import libinvent_decorations
            assembled = libinvent_decorations.assemble_pair(plain, decorators)
        else:
            assembled = _assemble(plain, decorators)
        if assembled == Chem.MolToSmiles(mol, isomericSmiles=True):
            return plain, decorators
    return None
