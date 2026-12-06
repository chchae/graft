"""Shared scalar RDKit calculations; callers retain preparation and policies."""
from rdkit.Chem import Crippen, Descriptors, Lipinski, QED, rdMolDescriptors


def molecular_weight(mol):
    return float(Descriptors.MolWt(mol))


def clogp(mol):
    return float(Crippen.MolLogP(mol))


def tpsa(mol):
    return float(rdMolDescriptors.CalcTPSA(mol))


def qed(mol):
    return float(QED.qed(mol))


def hydrogen_donors(mol):
    return int(Lipinski.NumHDonors(mol))


def hydrogen_acceptors(mol):
    return int(Lipinski.NumHAcceptors(mol))


def ro5_violations(mw, logp, hbd, hba):
    return sum((mw > 500, logp > 5, hbd > 5, hba > 10))
