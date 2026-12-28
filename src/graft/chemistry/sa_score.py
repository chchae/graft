"""Synthetic accessibility using RDKit's bundled, unmodified SA scorer."""
import math

from rdkit import Chem

from graft.local_processes import calculate_batch


def calculate_sa_score(smiles: str) -> float:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None or mol.GetNumAtoms() == 0:
        raise ValueError(f"Cannot calculate SA score for invalid or empty SMILES: {smiles!r}")
    return calculate_sa_score_for_mol(mol)


def calculate_sa_score_for_mol(mol) -> float:
    from rdkit.Contrib.SA_Score import sascorer

    score = float(sascorer.calculateScore(mol))
    if not math.isfinite(score) or not 1 <= score <= 10:
        raise ValueError(f"RDKit returned an invalid SA score: {score}")
    return score


def calculate_sa_scores(compounds, cpus=1):
    """Score an ID/SMILES batch locally; calculation processes never access SQLite."""
    compounds = list(compounds)
    scores = calculate_batch(calculate_sa_score, [smiles for _, smiles in compounds], cpus)
    return [(cid, score) for (cid, _), score in zip(compounds, scores)]
