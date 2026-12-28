"""RDKit properties of original reference and generated SMILES."""
from graft.chemistry import property_values as properties
from functools import lru_cache
import math

from rdkit import Chem
from rdkit.Chem import Crippen, Descriptors, FilterCatalog, Lipinski, QED, rdMolDescriptors

from graft.chemistry.sa_score import calculate_sa_score_for_mol
from graft.local_processes import calculate_batch


@lru_cache(maxsize=2)
def _catalog(name):
    params = FilterCatalog.FilterCatalogParams()
    params.AddCatalog(getattr(FilterCatalog.FilterCatalogParams.FilterCatalogs, name))
    return FilterCatalog.FilterCatalog(params)


def calculate_rdkit_descriptors(smiles, sa_score=None):
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or mol.GetNumAtoms() == 0:
        raise ValueError(f'Cannot calculate RDKit properties for invalid or empty SMILES: {smiles!r}')
    sa = calculate_sa_score_for_mol(mol) if sa_score is None else float(sa_score)
    if not math.isfinite(sa) or not 1 <= sa <= 10:
        raise ValueError(f'Invalid existing SA score: {sa}')
    mw = properties.molecular_weight(mol)
    clogp = properties.clogp(mol)
    tpsa = properties.tpsa(mol)
    hbd = properties.hydrogen_donors(mol)
    hba = properties.hydrogen_acceptors(mol)
    rotatable = int(rdMolDescriptors.CalcNumRotatableBonds(
        mol, rdMolDescriptors.NumRotatableBondsOptions.Strict))
    values = {
        'rdk_sa_score': sa,
        'rdk_qed': properties.qed(mol),
        'rdk_mw': mw,
        'rdk_clogp': clogp,
        'rdk_tpsa': tpsa,
        'rdk_hbd': hbd,
        'rdk_hba': hba,
        'rdk_rotatable_bonds': rotatable,
        'rdk_formal_charge': int(Chem.GetFormalCharge(mol)),
        'rdk_heavy_atoms': int(mol.GetNumHeavyAtoms()),
        'rdk_aromatic_rings': int(rdMolDescriptors.CalcNumAromaticRings(mol)),
        'rdk_fraction_csp3': float(rdMolDescriptors.CalcFractionCSP3(mol)),
        'rdk_ro5_violations': properties.ro5_violations(mw, clogp, hbd, hba),
        'rdk_veber_pass': int(rotatable <= 10 and tpsa <= 140),
        # Counts of matching catalog entries, not occurrences/atoms or booleans.
        'rdk_pains_alerts': len(_catalog('PAINS').GetMatches(mol)),
        'rdk_brenk_alerts': len(_catalog('BRENK').GetMatches(mol)),
    }
    if not all(math.isfinite(value) for value in values.values()):
        raise ValueError(f'RDKit returned nonfinite properties for {smiles!r}')
    return values


def _calculate_input(values):
    return calculate_rdkit_descriptors(*values)


def calculate_rdkit_descriptors_batch(compounds, cpus=1):
    """Calculate ID/SMILES/existing-SA rows locally without subprocess DB access."""
    compounds = list(compounds)
    values = calculate_batch(_calculate_input, [(row[1], row[2]) for row in compounds], cpus)
    return [(row[0], value) for row, value in zip(compounds, values)]


def store_reference_descriptors(db_path, cpus=1):
    """Fill missing reference metadata without filtering or changing workflow state."""
    from graft import database

    compounds = database.missing_rdkit_descriptors(db_path, 0)
    if not compounds:
        return 0
    print(f'Iteration 0: calculating local RDKit properties for {len(compounds)} '
          f'reference compounds (CPU limit={cpus}).', flush=True)
    results = calculate_rdkit_descriptors_batch(compounds, cpus)
    updated = database.store_rdkit_descriptors(db_path, results)
    print(f'Iteration 0: reference RDKit properties stored for {updated} compounds.', flush=True)
    return updated
