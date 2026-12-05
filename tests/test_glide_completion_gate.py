"""Recovery-owned supervisor evidence, with no submissions or collection."""
import json
from types import SimpleNamespace

import pytest

from graft import glide_local_cleanup, glide_recovery


@pytest.fixture
def gate(tmp_path):
    directory=tmp_path/'glide';directory.mkdir()
    events=[]
    def details(suite,job_id):events.append(('details',job_id));return [{'status':'DONE'}]
    def active(suite):events.append('active');return []
    queries=SimpleNamespace(TERMINAL={'DONE','FAILED','STOPPED'},job_details=details,active_jobs=active)
    return directory,queries,events


def save(directory,record):
    group=directory/'ref_1';group.mkdir(exist_ok=True)
    (group/'glide_job.json').write_text(json.dumps(record))


def test_cleanup_receipt_bypasses_native_queries_and_stale_group_records(gate,monkeypatch):
    directory,queries,events=gate
    save(directory,{'job_id':None})
    monkeypatch.setattr(glide_local_cleanup,'pending_cleanup',lambda p:False)
    monkeypatch.setattr(glide_local_cleanup,'cleanup_completed',lambda p:True)
    assert glide_recovery.supervisor_completion_reason(directory,SimpleNamespace(),queries=queries) is None
    assert events==[]


def test_pending_cleanup_blocks_before_native_queries(gate,monkeypatch):
    directory,queries,events=gate
    monkeypatch.setattr(glide_local_cleanup,'pending_cleanup',lambda p:True)
    assert 'cleanup still require recovery' in glide_recovery.supervisor_completion_reason(directory,SimpleNamespace(),queries=queries)
    assert events==[]


@pytest.mark.parametrize('record,reason',[
    ({'job_id':None},'Glide launch identity remains uncertain'),
    ({'job_id':'saved','timed_out_subjobs':['child']},'Glide timeout results require recovery: saved'),
])
def test_uncollected_records_block_without_querying_native_jobs(gate,record,reason,monkeypatch):
    directory,queries,events=gate
    save(directory,record)
    # Timeout evidence shape is owned by has_timeouts; exercise gate precedence.
    monkeypatch.setattr(glide_recovery,'has_timeouts',lambda value:bool(value.get('timed_out_subjobs')))
    assert glide_recovery.supervisor_completion_reason(directory,SimpleNamespace(),queries=queries)==reason
    assert events==[]


def test_downloaded_record_skips_details_but_checks_live_jobs_in_this_stage(gate):
    directory,queries,events=gate
    save(directory,{'job_id':'saved','downloaded':True})
    queries.active_jobs=lambda suite:[{'jobId':'live','spec':{'launchParams':{
        'launchDirectory':str(directory/'ref_2')}}}]
    assert glide_recovery.supervisor_completion_reason(directory,SimpleNamespace(schrodinger='suite'),queries=queries)=='external job still active: live'
    assert events==[]


def test_native_lookup_failure_propagates_without_retiring_record(gate):
    directory,queries,events=gate
    record={'job_id':'saved'};save(directory,record)
    def fail(suite,job_id):raise OSError('JobServer unreachable')
    queries.job_details=fail
    with pytest.raises(OSError,match='JobServer unreachable'):
        glide_recovery.supervisor_completion_reason(directory,SimpleNamespace(schrodinger='suite'),queries=queries)
    assert json.loads((directory/'ref_1/glide_job.json').read_text())==record
    assert events==[]


def test_gate_keeps_one_level_record_scope_and_captured_loader(gate,monkeypatch):
    directory,queries,events=gate
    save(directory,{'job_id':'saved','downloaded':True})
    group=directory/'ref_2';group.mkdir()
    (group/'glide_job.json').write_text(json.dumps({'job_id':'other','downloaded':True}))
    nested=directory/'task_1/attempt_1';nested.mkdir(parents=True)
    (nested/'glide_job.json').write_text(json.dumps({'job_id':None}))
    original=glide_recovery.load_record;loaded=[]
    def forbidden(*args):pytest.fail('Loader binding changed during iteration')
    def loading(folder):
        loaded.append(folder.name)
        monkeypatch.setattr(glide_recovery,'load_record',forbidden)
        return original(folder)
    monkeypatch.setattr(glide_recovery,'load_record',loading)
    assert glide_recovery.supervisor_completion_reason(directory,SimpleNamespace(schrodinger='suite'),queries=queries) is None
    assert set(loaded)=={'ref_1','ref_2'} and events==['active']
