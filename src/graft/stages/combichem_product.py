"""One pure product calculation, shared by local workers and Slurm nodes."""
from rdkit import Chem
from graft.states import PoseVerdict
from graft.chemistry.combichem3d import history as provenance
from graft.chemistry.combichem3d.assembly import assemble
from graft.chemistry.combichem3d.library import combination_at
from graft.chemistry.combichem3d.search import search


def batch_plan(plan, cursor, stop):
    """Send selected CReM operations with the original native ordinal indexing.

    Null prefix entries preserve existing readers and original seed/branch IDs;
    they are never evaluated. No frozen plan or full-precision history changes.
    """
    if plan.get('kind')!='crem_single_addition':
        return plan
    operations = plan['operations']
    order = plan.get('order', range(len(operations)))
    if cursor<0 or stop<cursor or stop>len(order):
        raise ValueError('CReM batch range is outside its frozen plan')
    selected = order[cursor:stop]
    if any(type(i) is not int or i<0 or i>=len(operations) for i in selected):
        raise ValueError('CReM batch references an invalid frozen operation')
    return dict(plan, operations=[operations[i] for i in selected],
                order=[None]*cursor+list(range(stop-cursor)))


def evaluate_product(parent, history, plan, ordinal, cfg, checker, evaluator,
                     deadline, references=None, *, search_fn=search):
    from graft.stages.combichem_3d import stable_seed, serial_report
    if plan.get('kind')=='crem_single_addition':
        operation=plan['operations'][plan['order'][ordinal] if 'order' in plan else ordinal]
        sites,choices=[operation['site']],[operation['fragment']]
    else:
        sites,choices=plan['sites'],combination_at(plan['pools'], ordinal)
    payload = None
    calculation_ordinal = operation.get('source_ordinal', ordinal) if plan.get('kind')=='crem_single_addition' else ordinal
    try:
        product,birth = assemble(parent,history,sites,choices,f'c{calculation_ordinal}')
        if plan.get('kind')=='crem_single_addition':
            if provenance.canonical_smiles(product)!=operation['crem_smiles']:
                raise ValueError('Saved CReM plan does not reconstruct its recorded product')
        if references is not None:
            birth=references.constrain(product,birth)
        result = search_fn(product,birth,checker,cfg,stable_seed(cfg['seed'],history['lineage_id'],calculation_ordinal),deadline=deadline)
        report = serial_report(result)
        if result['status'] == PoseVerdict.PASS:
            pose = result['pose']
            pruned = False
            try:
                properties,passed,rejected = evaluator.evaluate(pose)
                pruned = cfg['prune-intermediates'] and not passed
            except (ValueError,RuntimeError) as exc:
                # Preserve an acquired valid 3D pose even if its output
                # descriptors cannot be evaluated. Unknown is not pruning.
                properties,passed,rejected = {},False,['evaluation_unresolved']
                report.update(status=PoseVerdict.UNRESOLVED,geometry_status=PoseVerdict.PASS,
                              reason=str(exc),failed_stage='property_evaluation')
            report.update(output_passed=passed,filter_rejections=rejected,properties=properties,
                          intermediate_pruned=pruned)
            payload = dict(smiles=provenance.canonical_smiles(pose),molblock=Chem.MolToMolBlock(pose),
                           history=provenance.snapshot(pose,birth),properties=properties,output_passed=passed,
                           pruned=pruned)
    except (ValueError,RuntimeError) as exc:
        report = dict(status=PoseVerdict.UNRESOLVED,reason=str(exc),failed_stage='assembly_or_evaluation')
    report.update(iteration=history['iteration']+1,choices=dict(zip(sites,choices)),
                  expanded_sites=[uid for uid,choice in zip(sites,choices) if choice!='-H'],
                  expanded_site_count=sum(choice!='-H' for choice in choices))
    return report, payload
