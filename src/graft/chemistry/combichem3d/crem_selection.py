"""Balanced unique 2D pools and bounded, quality-aware diversity picking.

No workflow SQLite access. A claim-owning worker publishes results atomically.
Global diversity uses a deterministic sample of accepted/in-flight candidates,
not a quadratic distance matrix over the complete 500,000-molecule pool.
"""
from graft.chemistry import property_values as properties
from collections import deque
import hashlib
import math
import time

from rdkit import Chem, DataStructs
from rdkit.Chem import Crippen, Descriptors, Lipinski, QED, rdFingerprintGenerator
from rdkit.SimDivFilters import rdSimDivPickers

from graft.chemistry.combichem3d.history import canonical_smiles
from graft.chemistry.sa_score import calculate_sa_score_for_mol


def balanced_targets(parents, target):
    """Water-fill final accepted counts, retaining all existing reservations.

    parents contains (id, accepted+reserved, remaining unselected candidates).
    Exhausted parents keep their actual contributions; unused shares transfer
    to other parents. Integer ties follow the frozen parent order.
    """
    base = {pid: n for pid, n, remaining in parents}
    capacity = {pid: n + remaining for pid, n, remaining in parents}
    target = min(target, sum(capacity.values()))
    if target < sum(base.values()):
        raise ValueError('Accepted/reserved counts exceed the generation target')
    low, high = 0, target
    while low < high:
        middle = (low + high + 1) // 2
        if sum(min(capacity[p], max(base[p], middle)) for p in base) <= target:
            low = middle
        else:
            high = middle - 1
    quotas = {p: min(capacity[p], max(base[p], low)) for p in base}
    spare = target - sum(quotas.values())
    for pid in base:
        if spare and quotas[pid] == low and quotas[pid] < capacity[pid]:
            quotas[pid] += 1
            spare -= 1
    assert not spare
    return quotas


def _check_deadline(deadline):
    if time.time() >= deadline:
        raise TimeoutError('CReM 2D selection time budget reached; frozen inputs retained')


def canonical_chunk(smiles, deadline):
    result=[]
    for index,value in enumerate(smiles):
        if index%64==0:_check_deadline(deadline)
        mol=Chem.MolFromSmiles(value)
        if mol is None:raise ValueError('Invalid SMILES in a frozen CReM operation')
        result.append(canonical_smiles(mol))
    return result


def quality_chunk(smiles, seed, settings, deadline):
    generator=rdFingerprintGenerator.GetMorganGenerator(
        radius=settings['fingerprint_radius'],fpSize=settings['fingerprint_bits'])
    result=[]
    for index,value in enumerate(smiles):
        if index%64==0:_check_deadline(deadline)
        mol=Chem.MolFromSmiles(value)
        mw,logp=Descriptors.MolWt(mol),Crippen.MolLogP(mol)
        row=dict(ro5=properties.ro5_violations(mw,logp,Lipinski.NumHDonors(mol),Lipinski.NumHAcceptors(mol)),
                 qed=properties.qed(mol),sa=float(calculate_sa_score_for_mol(mol)),
                 fingerprint=generator.GetFingerprint(mol).ToBinary(),
                 anchor_key=hashlib.sha256(f'{seed}:anchor:{value}'.encode()).hexdigest())
        if not all(math.isfinite(row[key]) for key in ('qed','sa')):
            raise ValueError('Nonfinite CReM candidate quality descriptors')
        result.append(row)
    return result


def _chunks(rows, size=64):
    chunk=[]
    for row in rows:
        chunk.append(row)
        if len(chunk)==size:
            yield chunk
            chunk=[]
    if chunk:yield chunk


def build_pool(parents, excluded, target, seed, settings, deadline, *, map_chunks=None):
    """Parallel pure chunks, followed by the unchanged ordered unique admission.

    Results are consumed in frozen parent/operation order regardless of native
    completion order. Cross-parent duplicates keep the original first owner.
    """
    def transform(kind,batches):
        if map_chunks is not None:
            yield from map_chunks(kind,batches,seed,settings,deadline)
        else:
            for values in batches:
                yield (canonical_chunk(values,deadline) if kind=='canonical' else
                       quality_chunk(values,seed,settings,deadline))
    seen=set(excluded)
    for parent in parents:
        _check_deadline(deadline)
        seen.add(parent['smiles'])
    # Flatten requests across all parents so even a small number of parents can
    # feed every allocated slot. No full duplicate request list is materialized.
    batches=_chunks(operation['crem_smiles'] for parent in parents for operation in parent['plan']['operations'])
    canonical=(value for values in transform('canonical',batches) for value in values)
    queues=[]
    for parent in parents:
        choices={}
        for ordinal,operation in enumerate(parent['plan']['operations']):
            if ordinal%256==0:_check_deadline(deadline)
            try:smiles=next(canonical)
            except StopIteration as exc:raise ValueError('Missing canonical CReM chunk result') from exc
            if smiles not in seen:
                choices.setdefault(smiles,dict(operation,source_ordinal=ordinal))
        ordered=sorted(choices,key=lambda value:(hashlib.sha256(f'{seed}:{value}'.encode()).digest(),value))
        queues.append((parent['id'],deque((value,choices[value]) for value in ordered)))
    if next(canonical,None) is not None:raise ValueError('Extra canonical CReM chunk result')
    admitted=[]
    active=deque(queues)
    limit=target*settings['pool_multiplier']
    while active and len(admitted)<limit:
        _check_deadline(deadline)
        pid,queue=active.popleft()
        while queue:
            smiles,operation=queue.popleft()
            if smiles not in seen:
                seen.add(smiles)
                admitted.append(dict(parent_pose=pid,smiles=smiles,operation=operation))
                break
        if queue:active.append((pid,queue))
    batches=_chunks(row['smiles'] for row in admitted)
    qualities=(value for values in transform('quality',batches) for value in values)
    for index,row in enumerate(admitted):
        if index%64==0:_check_deadline(deadline)
        try:row.update(next(qualities))
        except StopIteration as exc:raise ValueError('Missing CReM quality chunk result') from exc
    if next(qualities,None) is not None:raise ValueError('Extra CReM quality chunk result')
    return admitted


def pick_candidates(candidates, anchors, count, seed):
    """MaxMin from the better quality half, with global representative seeds.

    candidates are already ordered by RO5, QED, SA and canonical SMILES.
    Lower quality reserves become available as earlier candidates are consumed.
    Only selected IDs are returned; no candidate disappears on a failed pose.
    """
    if not candidates or count < 1:
        return []
    count = min(count, len(candidates))
    pool = candidates[:max(count, (len(candidates) + 1) // 2)]
    if len(pool) == count:
        return [row['id'] for row in pool]
    fingerprints = [DataStructs.ExplicitBitVect(value) for value in anchors]
    offset = len(fingerprints)
    fingerprints.extend(DataStructs.ExplicitBitVect(row['fingerprint']) for row in pool)
    # Keep the best quality candidate, then prefer distance from global seeds
    # and the other newly picked candidates. Fixed ordering/seed is replayable.
    first = list(range(offset)) + [offset]
    picks = rdSimDivPickers.MaxMinPicker().LazyBitVectorPick(
        fingerprints, len(fingerprints), offset + count, firstPicks=first, seed=seed)
    return [pool[index - offset]['id'] for index in picks if index >= offset]
