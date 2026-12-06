"""Output-only property filters, separate from optional intermediate pruning."""
from graft.chemistry import property_values as properties
from graft.chemistry.fingerprints import create_morgan_generator
import math
from rdkit import Chem, DataStructs
from rdkit.Chem import Crippen, Descriptors, Lipinski, QED, rdFingerprintGenerator, rdMolDescriptors


class Evaluator:
    def __init__(self, reference_path, filters, *, excluded_smiles=()):
        self.generator = create_morgan_generator()
        self.references = []
        self.filters = filters
        self.excluded_smiles = set(excluded_smiles)
        with open(reference_path) as stream:
            for index, line in enumerate(stream, 1):
                if not line.strip() or line.lstrip().startswith('#'):
                    continue
                mol = Chem.MolFromSmiles(line.split()[0])
                if mol is None:
                    raise ValueError(f'Invalid reference SMILES at line {index}')
                self.references.append(self.generator.GetFingerprint(mol))
        if not self.references:
            raise ValueError('At least one valid property/similarity reference SMILES is required')

    def evaluate(self, mol):
        mol = Chem.RemoveHs(Chem.Mol(mol))
        fp = self.generator.GetFingerprint(mol)
        values = dict(mw=properties.molecular_weight(mol), clogp=properties.clogp(mol),
                      tpsa=properties.tpsa(mol), qed=properties.qed(mol),
                      hbd=properties.hydrogen_donors(mol), hba=properties.hydrogen_acceptors(mol),
                      rotatable_bonds=int(Lipinski.NumRotatableBonds(mol)), heavy_atoms=mol.GetNumHeavyAtoms(),
                      similarity=float(max(DataStructs.BulkTanimotoSimilarity(fp, self.references))))
        if not all(math.isfinite(x) for x in values.values()):
            raise ValueError('Nonfinite molecular descriptor')
        rejected = [key for key, (low, high) in self.filters.items() if not low <= values[key] <= high]
        if self.excluded_smiles:
            from graft.chemistry.combichem3d.history import canonical_smiles
            if canonical_smiles(mol) in self.excluded_smiles:
                rejected.append('already_in_project')
        return values, not rejected, rejected
