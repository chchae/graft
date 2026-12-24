from types import SimpleNamespace

import pytest

from graft import _core, schrodinger_guard
from graft.ligprep_recovery import load_job
from graft.stages import ligprep_mixed


def test_ligprep_shards_keep_ids_and_collect_on_saved_endpoints(tmp_path, monkeypatch, capsys):
    suite = tmp_path/'primary'
    suite.mkdir()
    secondary = tmp_path/'shared'
    secondary.mkdir()
    directory = tmp_path/'ligprep'
    directory.mkdir()
    args = SimpleNamespace(
        second_server=dict(host='primer', cpus=2, directory=str(tmp_path)), schrodinger=suite,
        glide_local_schrodinger='/primer/suite', host='slurm-cpu', ligprep_cpus=2,
        ligprep_ph=7.4, ligprep_pht=1.0, ligprep_max_states=2, ligprep_max_stereo=1, ligprep_ring_confs=1)
    monkeypatch.setattr(ligprep_mixed, 'shared_directory', lambda *a: secondary)
    monkeypatch.setattr(schrodinger_guard, 'verify_submission_host', lambda *a: None)
    fresh = ligprep_mixed.create(args, directory, [(n, None, 'CC') for n in (3, 4)])
    legacy = directory/'slurm'
    legacy.mkdir()
    (legacy/'input_all.smi').write_text('CC\tCMPID_1\nCC\tCMPID_2\n')
    ligprep_mixed._save(legacy, {'job_id': 'existing-slurm-job'})
    record = dict(fresh, compound_ids=[1, 2, 3, 4],
                  shards=[dict(directory=str(legacy), suite=str(suite), host='slurm-cpu:2', ids=[1, 2]),
                          *fresh['shards']])
    ligprep_mixed._save(directory, record)
    calls = []

    def run(endpoint, input_file, folder, host, *, compound_ids, report_conditions, **settings):
        calls.append((endpoint, host, compound_ids))
        assert input_file.read_text() == ''.join(f'CC\tCMPID_{cid}\n' for cid in compound_ids)
        assert settings['max_states'] == 2
        assert report_conditions is False
        if host.startswith('localhost:') and len(calls) == 2:
            return None
        output = folder/'ligprep.maegz'
        output.write_bytes(b'prepared output')
        return output

    def merge(command, *, cwd):
        assert command[-1].parent == cwd
        command[-2].write_bytes(b'merged output')

    monkeypatch.setattr(_core, 'run_ligprep_once', run)
    monkeypatch.setattr(_core, 'run_command', merge)
    assert ligprep_mixed.poll(args, directory, record) is None
    args.second_server = None
    assert ligprep_mixed.poll(args, directory, load_job(directory)).read_bytes() == b'merged output'
    assert calls == [(suite, 'slurm-cpu:2', [1, 2]),
                     (secondary/'client', 'localhost:2', [3, 4]),
                     (secondary/'client', 'localhost:2', [3, 4])]
    assert capsys.readouterr().out.count('LigPrep settings:') == 1


@pytest.mark.parametrize('compounds', [1, 4])
def test_new_ligprep_uses_only_second_server(tmp_path, monkeypatch, compounds):
    suite = tmp_path/'primary'
    suite.mkdir()
    shared = tmp_path/'shared'
    shared.mkdir()
    directory = tmp_path/'ligprep'
    directory.mkdir()
    args = SimpleNamespace(
        second_server=dict(host='primer', cpus=5, directory=str(shared)),
        schrodinger=suite, glide_local_schrodinger='/primer/suite',
        ligprep_ph=7.4, ligprep_pht=1.0, ligprep_max_states=2, ligprep_max_stereo=1, ligprep_ring_confs=1)
    monkeypatch.setattr(ligprep_mixed, 'shared_directory', lambda *a: shared)
    monkeypatch.setattr(schrodinger_guard, 'verify_submission_host', lambda *a: None)
    ids = list(range(1, compounds+1))
    record = ligprep_mixed.create(args, directory, [(cid, None, 'CC') for cid in ids])
    assert record['shards'] == [dict(directory=str(shared/'primer'), suite=str(shared/'client'),
                                     host='localhost:5', ids=ids)]
    assert (shared/'primer'/'input_all.smi').read_text() == ''.join(f'CC\tCMPID_{cid}\n' for cid in ids)

    # An unsubmitted shard from an older split also moves to the saved SSH client.
    legacy = directory/'slurm'
    legacy.mkdir()
    (legacy/'input_all.smi').write_text('CC\tCMPID_10\n')
    record['compound_ids'] = [10, *ids]
    record['shards'].insert(0, dict(directory=str(legacy), suite=str(suite), host='slurm-cpu:5', ids=[10]))
    ligprep_mixed._save(directory, record)
    calls = []
    def run(endpoint, input_file, folder, host, *, compound_ids, **settings):
        assert endpoint == shared/'client' and host == 'localhost:5'
        assert input_file.read_text() == ''.join(f'CC\tCMPID_{cid}\n' for cid in compound_ids)
        calls.append(compound_ids)
        return None
    monkeypatch.setattr(_core, 'run_ligprep_once', run)
    assert ligprep_mixed.poll(args, directory, record) is None
    assert calls == [[10], ids]
    assert load_job(directory)['shards'][0]['host'] == 'localhost:5'


def test_ligprep_splits_and_recovers_three_saved_endpoints(tmp_path, monkeypatch):
    import json
    suite = tmp_path/'primary'
    suite.mkdir()
    directory = tmp_path/'ligprep'
    directory.mkdir()
    servers = [dict(host=host, cpus=cpus, directory=str(tmp_path/host))
               for host, cpus in [('primer', 4), ('primer1', 2), ('primer2', 2)]]
    args = SimpleNamespace(second_server=servers[0], second_servers=servers, schrodinger=suite,
                           glide_local_schrodinger='/suite', ligprep_ph=7.4, ligprep_pht=1.0,
                           ligprep_max_states=2, ligprep_max_stereo=1, ligprep_ring_confs=1)

    def share(server, stage):
        folder = tmp_path/server['host']
        folder.mkdir()
        return folder

    monkeypatch.setattr(ligprep_mixed, 'shared_directory', share)
    monkeypatch.setattr(schrodinger_guard, 'verify_submission_host', lambda *a: None)
    rows = [(n, None, 'CC') for n in range(1, 9)]
    record = ligprep_mixed.create(args, directory, rows)
    assert [shard['ids'] for shard in record['shards']] == [[1, 2, 3, 4], [5, 6], [7, 8]]
    args.second_servers = []
    args.second_server = None
    contacted = []

    def run(endpoint, input_file, folder, host, *, compound_ids, **settings):
        contacted.append(json.loads((endpoint/'graft-glide-backend.json').read_text())['host'])
        assert input_file.read_text().splitlines() == [f'CC\tCMPID_{cid}' for cid in compound_ids]
        if contacted == ['primer', 'primer1']:
            return None
        output = folder/'ligprep.maegz'
        output.write_bytes(b'prepared')
        return output

    monkeypatch.setattr(_core, 'run_ligprep_once', run)
    monkeypatch.setattr(_core, 'run_command', lambda cmd, cwd: cmd[-2].write_bytes(b'merged'))
    assert ligprep_mixed.poll(args, directory, record) is None
    assert ligprep_mixed.poll(args, directory, load_job(directory)).read_bytes() == b'merged'
    assert contacted == ['primer', 'primer1', 'primer2', 'primer1']
