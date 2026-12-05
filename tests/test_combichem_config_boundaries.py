"""Boundary, precedence, and dynamic-hook contracts for combichem_3d_settings."""
from pathlib import Path
import pytest

from graft import config
from graft.config import combichem_3d_settings


def _standalone_toml(extra: str = '') -> str:
    return (
        'receptor = "receptor.maegz"\n'
        'parents = "parents.sdf"\n'
        'history = "history.json"\n'
        'sidechain-library = "fragments.smi"\n'
        'reference-smiles = "refs.smi"\n'
        'out-dir = "output"\n'
        + extra
    )


def test_project_mode_inheritance_and_source_resolution_precedence(tmp_path):
    project = tmp_path / 'nested' / 'egfr.toml'
    project.parent.mkdir()
    (tmp_path / 'out').mkdir()
    legacy_db = project.parent / 'egfr.sqlite'
    legacy_db.write_bytes(b'')
    project.write_text(
        'out-dir = "../out"\n'
        'dock-grid = "../grid.zip"\n'
        'reference-pose = "../refs.maegz"\n'
        'sidechain-library = "../lib.smi"\n'
        'target-count = 12\n'
        '[combichem-3d]\n'
        'target-count = 7\n'
        'schrodinger = "../suite"\n'
    )
    cfg = combichem_3d_settings(project)
    assert cfg['target-count'] == 7
    assert cfg['out-dir'] == str((tmp_path / 'out/combichem-3d').resolve())
    assert cfg['reference-source-db'] == str(legacy_db.resolve())
    assert 'reference-source-poses' not in cfg
    assert cfg['schrodinger'] == str((tmp_path / 'suite').resolve())

    # Preferred output DB wins over legacy sibling DB.
    preferred_db = tmp_path / 'out/egfr.sqlite'
    preferred_db.write_bytes(b'')
    assert combichem_3d_settings(project)['reference-source-db'] == str(preferred_db.resolve())

    # Without either DB, project mode falls back to reference-pose.
    preferred_db.unlink()
    legacy_db.unlink()
    fallback = combichem_3d_settings(project)
    assert 'reference-source-db' not in fallback
    assert fallback['reference-source-poses'] == str((tmp_path / 'refs.maegz').resolve())


def test_project_mode_rejects_missing_reference_source_and_non_table_section(tmp_path):
    bad_section = tmp_path / 'bad.toml'
    bad_section.write_text('combichem-3d = "not-a-table"\n')
    with pytest.raises(ValueError, match='combichem-3d must be a TOML table'):
        combichem_3d_settings(bad_section)

    no_ref = tmp_path / 'noref.toml'
    no_ref.write_text(
        'dock-grid = "grid.zip"\n'
        'sidechain-library = "lib.smi"\n'
        '[combichem-3d]\n'
        'parents = "parents.sdf"\n'
    )
    with pytest.raises(ValueError, match='No reference SMILES source'):
        combichem_3d_settings(no_ref)


def test_initial_attachment_max_cycles_parsing_and_validation(tmp_path):
    toml = tmp_path / 'cycles.toml'
    toml.write_text(_standalone_toml('initial-attachment-max-cycles = "00:2, 1:4"\n'))
    cfg = combichem_3d_settings(toml)
    assert cfg['initial-attachment-max-cycles'] == {'0': 2, '1': 4}
    assert cfg['stop-mode'] == 'cycles'

    toml.write_text(_standalone_toml('initial-attachment-max-cycles = "0:2, 00:3"\n'))
    with pytest.raises(ValueError, match='Duplicate initial attachment cycle limit'):
        combichem_3d_settings(toml)

    toml.write_text(_standalone_toml('growth-mode = "frontier"\ninitial-attachment-max-cycles = "0:2"\n'))
    with pytest.raises(ValueError, match='requires growth-mode="frame-cycles"'):
        combichem_3d_settings(toml)


def test_ssh_mode_prunes_slurm_keys_and_slurm_sets_defaults(tmp_path):
    ssh_toml = tmp_path / 'ssh.toml'
    ssh_toml.write_text(_standalone_toml())
    ssh_cfg = combichem_3d_settings(ssh_toml)
    for key in (
        'execution-backend', 'slurm-host', 'slurm-partition', 'slurm-time-limit',
        'slurm-memory-mb', 'slurm-poll-seconds', 'slurm-nodes', 'slurm-cpus-per-node',
        'worker-hosts', 'worker-ssh-known-hosts', 'coordinator-processes',
    ):
        assert key not in ssh_cfg

    slurm_toml = tmp_path / 'slurm.toml'
    slurm_toml.write_text(_standalone_toml(
        'execution-backend = "slurm"\n'
        'remote-env-script = "/opt/env.sh"\n'
        'max-seconds = 100.5\n'
        'worker-ssh-known-hosts = "known_hosts"\n'
    ))
    slurm_cfg = combichem_3d_settings(slurm_toml)
    assert slurm_cfg['slurm-time-limit'] == 3701
    assert slurm_cfg['processes'] == 384
    assert slurm_cfg['worker-ssh-known-hosts'] == str((tmp_path / 'known_hosts').resolve())
    assert slurm_cfg['coordinator-processes'] >= 1


def test_combichem_settings_preserves_dynamic_module_hooks_and_error_order(tmp_path, monkeypatch):
    toml = tmp_path / 'hooks.toml'
    toml.write_text(
        'dock-grid = "grid.zip"\n'
        'reference-pose = "refs.maegz"\n'
        'sidechain-library = "lib.smi"\n'
        '[combichem-3d]\n'
        'seed = 123\n'
    )
    events: list[str] = []
    orig_merge = config._merge_combichem_project_keys
    orig_license = config.validate_license_servers
    orig_values = config._validate_combichem_values

    monkeypatch.setattr(
        config, '_merge_combichem_project_keys',
        lambda raw, section, base_output: events.append('merge') or orig_merge(raw, section, base_output),
    )
    monkeypatch.setattr(
        config, 'validate_license_servers',
        lambda value: events.append('license') or orig_license(value),
    )
    monkeypatch.setattr(
        config, '_validate_combichem_values',
        lambda cfg: events.append('values') or orig_values(cfg),
    )

    combichem_3d_settings(toml)
    assert events == ['merge', 'license', 'values']

    # Value validation precedes execution validation, which precedes final reference-source check.
    ordered = tmp_path / 'ordered.toml'
    ordered.write_text(
        'dock-grid = "grid.zip"\n'
        'sidechain-library = "lib.smi"\n'
        '[combichem-3d]\n'
        'parents = "parents.sdf"\n'
        'max-seconds = 0\n'
        'execution-host = "-bad"\n'
    )
    with pytest.raises(ValueError, match='max-seconds/restraint-force'):
        combichem_3d_settings(ordered)
