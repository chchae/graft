"""Scientific parity, evidence interpretation and publication failure contracts."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from rdkit import Chem
from graft import _core, amber_gbsa, amber_runner, _job_record
from graft import schrodinger_guard as guard, schrodinger_queries as queries
from graft.chemistry.descriptors import calculate_rdkit_descriptors
from graft.chemistry.combichem3d.evaluation import Evaluator
from graft.chemistry.combichem3d.crem_selection import quality_chunk

FIXTURE = Path(__file__).parent/'data/refactoring/duplicate-properties-current.json'


@pytest.mark.parametrize('row',json.loads(FIXTURE.read_text()),ids=lambda row:row['smiles'])
def test_scientific_properties_match_pre_refactor_values(row,tmp_path):
    path=tmp_path/'references.smi';path.write_text('CCO\nc1ccccc1\n')
    quality=quality_chunk([row['smiles']],19,{'fingerprint_radius':3,'fingerprint_bits':1024},float('inf'))[0]
    quality['fingerprint']=quality['fingerprint'].hex()
    actual=dict(smiles=row['smiles'],descriptors=calculate_rdkit_descriptors(row['smiles']),
                evaluation=Evaluator(path,{}).evaluate(Chem.MolFromSmiles(row['smiles'])),quality=quality)
    assert json.loads(json.dumps(actual))==row
    assert type(actual['descriptors']['rdk_hbd']) is int
    assert type(actual['descriptors']['rdk_mw']) is float


@pytest.mark.parametrize('rows',[
    [],[None],[{}],[{'jobId':'other','status':'DONE'}],
    [{'jobId':'saved'}],[{'jobId':'saved','status':''}],
    [{'jobId':'saved','status':'DONE'},{'jobId':'child','status':'RUNNING'}],
    [{'jobId':'saved','status':'FAILED'}],
])
def test_shared_tree_classification_retains_distinct_caller_policies(rows):
    old_guard=not all(isinstance(row,dict) for row in rows) or not any(row.get('jobId')=='saved' for row in rows)
    old_query=('invalid' if not rows or not all(isinstance(row,dict) and row.get('jobId') and row.get('status') for row in rows)
               else 'parent' if not any(row['jobId']=='saved' for row in rows) else None)
    assert bool(queries.job_tree_problem(rows,'saved'))==old_guard
    assert queries.job_tree_problem(rows,'saved',require_fields=True)==old_query


@pytest.mark.parametrize('rows',[[],[None],[{'jobId':'other','status':'DONE'}]])
def test_guard_preserves_uncertain_status_exception(rows,monkeypatch,tmp_path):
    monkeypatch.setattr(guard.subprocess,'run',lambda *a,**k:SimpleNamespace(stdout='\n'.join(map(json.dumps,rows))))
    with pytest.raises(guard.JobStatusUnavailable,match='returned no valid parent saved'):
        guard.job_details(tmp_path,'saved')


def test_query_source_remains_standalone_without_graft(tmp_path):
    script=tmp_path/'queries.py';script.write_text(Path(queries.__file__).read_text()+
        "\nassert decode_job_rows('\\n{\\\"jobId\\\":\\\"saved\\\",\\\"status\\\":\\\"DONE\\\"}\\n') == [{'jobId':'saved','status':'DONE'}]\n")
    subprocess.run([sys.executable,'-I',str(script)],cwd=tmp_path,check=True,capture_output=True,text=True)


@pytest.mark.parametrize('writer',[amber_gbsa.save,amber_runner.save,_job_record.save_pending_record])
@pytest.mark.parametrize('operation',['write_text','replace'])
def test_pending_publication_failure_preserves_saved_identity(writer,operation,tmp_path,monkeypatch):
    path=tmp_path/'saved.json';path.write_text('original identity');failure=OSError('publication failed')
    def fail(*a,**k):raise failure
    monkeypatch.setattr(Path,operation,fail)
    with pytest.raises(OSError) as caught:writer(path,{'job_id':'new'})
    assert caught.value is failure
    assert path.read_text()=='original identity'
    assert path.with_suffix('.json.pending').exists()==(operation=='replace')


@pytest.mark.parametrize('writer',[amber_gbsa.save,amber_runner.save,_job_record.save_pending_record])
def test_pending_policy_retains_json_bytes_and_no_fsync(writer,tmp_path,monkeypatch):
    import os
    monkeypatch.setattr(os,'fsync',lambda *a:pytest.fail('Pending-only publication never fsynced'))
    path=tmp_path/'saved.json';value={'job_id':'saved','name':'한글','done':False}
    writer(path,value)
    assert path.read_bytes()==(json.dumps(value,indent=2)+'\n').encode()
    assert not path.with_suffix('.json.pending').exists()


def test_legacy_runner_resolves_current_core_callback(monkeypatch,tmp_path):
    args=SimpleNamespace(db_path=tmp_path/'unused')
    monkeypatch.setattr(_core,'assign_reference_compounds',lambda iteration,args:None)
    monkeypatch.setattr(_core,'get_reference_groups',lambda iteration,path:{})
    assert _core.run_reference_guided_docking(1,args,tmp_path)==0


@pytest.mark.parametrize('name,expected',json.loads(
    (FIXTURE.parent/'native-helpers-current.json').read_text()).items())
def test_native_helper_filename_and_bytes_match_previous_runtime(name,expected,tmp_path):
    import ast
    import hashlib
    path=getattr(_core,name)(tmp_path)
    assert path.name==expected['filename']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==expected['sha256']
    ast.parse(path.read_text())


@pytest.mark.parametrize('filename',['fingerprints.py','property_values.py'])
def test_shared_scientific_leaf_changes_are_fenced(filename,tmp_path,monkeypatch):
    from graft.stages import combichem_slurm as slurm
    config=tmp_path/'project.toml';config.write_text('# source fence test\n')
    settings={'config-path':str(config),'out-dir':str(tmp_path/'out')}
    before=slurm.signature(settings,[])
    source=Path(slurm.__file__).resolve().parents[1]/'chemistry'/filename
    read=Path.read_bytes
    def altered(path):
        value=read(path)
        return value+b'\n# transitive source changed\n' if path==source else value
    monkeypatch.setattr(Path,'read_bytes',altered)
    assert slurm.signature(settings,[])!=before
