from types import SimpleNamespace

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
    record = ligprep_mixed.create(args, directory, [(n, None, 'CC') for n in range(1, 5)])
    assert [part['ids'] for part in record['shards']] == [[1, 2], [3, 4]]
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
