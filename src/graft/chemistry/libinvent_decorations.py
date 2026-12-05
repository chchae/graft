"""LibInvent-only hydrogen decorations, using the existing bare-star token."""
from rdkit import Chem, rdBase


def assemble_pair(scaffold, decorators):
    """Join sites in SMILES order; a standalone * means ordinary hydrogen."""
    try:
        core = Chem.MolFromSmiles(scaffold)
        if core is None:
            return None
        sites = [a for a in core.GetAtoms() if a.GetAtomicNum() == 0]
        parts = decorators.split('|')
        if len(parts) != len(sites) or not sites:
            return None
        for atom in core.GetAtoms():
            atom.SetAtomMapNum(0)
        for label, atom in enumerate(sites, 1):
            if atom.GetDegree() != 1 or atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
                return None
            atom.SetAtomMapNum(label)
        for label, part in enumerate(parts, 1):
            if not part:
                return None
            with rdBase.BlockLogs():
                fragment = Chem.MolFromSmiles('*[H]' if part == '*' else part)
            if fragment is None or len(Chem.GetMolFrags(fragment)) != 1:
                return None
            dummies = [a for a in fragment.GetAtoms() if a.GetAtomicNum() == 0]
            if len(dummies) != 1 or dummies[0].GetDegree() != 1:
                return None
            if dummies[0].GetBonds()[0].GetBondType() != Chem.BondType.SINGLE:
                return None
            for atom in fragment.GetAtoms():
                atom.SetAtomMapNum(0)
            dummies[0].SetAtomMapNum(label)
            core = Chem.CombineMols(core, fragment)
        with rdBase.BlockLogs():
            product = Chem.molzip(core)
            Chem.SanitizeMol(product)
            product = Chem.RemoveHs(product)
        if any(a.GetAtomicNum() == 0 for a in product.GetAtoms()):
            return None
        return Chem.MolToSmiles(product, isomericSmiles=True)
    except (ValueError, RuntimeError):
        return None


def decompose(smiles, scaffold):
    """Compatibility entry retaining the existing core/assembly override hooks."""
    from graft import _core
    from graft.chemistry.libinvent_decomposition import decompose_with_hydrogen
    return decompose_with_hydrogen(
        smiles, scaffold, _hooks=_core,
        _assemble=lambda *args: assemble_pair(*args),
    )
