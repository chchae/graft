"""Regression tests for load_project_toml decomposition and shared config predicates."""
from pathlib import Path
import subprocess
import sys

import pytest

from graft import config


def _write_toml(tmp_path: Path, body: str, name: str = "project.toml") -> Path:
    toml_path = tmp_path / name
    toml_path.write_text(body.strip() + "\n", encoding="utf-8")
    return toml_path


def test_load_project_toml_reinvent4_combichem_and_crem_contracts(tmp_path: Path):
    reinvent_toml = _write_toml(
        tmp_path,
        """
        project = "demo_r4"
        dock-grid = "inputs/grid.zip"
        reference-pose = "inputs/ref.sdf"
        libinvent-prior = "inputs/prior.model"
        out-dir = "runs/out"
        target-count = 40
        max-iteration = 4
        sample-size = 200
        host = "localhost:4"
        aizynth-config = "inputs/az.yml"
        prime-gbsa-receptor = "inputs/rec.mae"
        debug = true
        """,
        name="r4.toml",
    )
    loaded_r4 = config.load_project_toml(reinvent_toml)
    assert loaded_r4["generation_method"] == "reinvent4"
    assert loaded_r4["project"] == "demo_r4"
    assert loaded_r4["grid"] == (tmp_path / "inputs/grid.zip").resolve()
    assert loaded_r4["reference_poses"] == (tmp_path / "inputs/ref.sdf").resolve()
    assert loaded_r4["libinvent_prior"] == (tmp_path / "inputs/prior.model").resolve()
    assert loaded_r4["output"] == (tmp_path / "runs/out").resolve()
    assert loaded_r4["db_path"] == loaded_r4["output"] / "demo_r4.sqlite"
    assert loaded_r4["aizynth_config"] == (tmp_path / "inputs/az.yml").resolve()
    assert loaded_r4["prime_gbsa_receptor"] == (tmp_path / "inputs/rec.mae").resolve()
    assert loaded_r4["debug"] is True
    assert loaded_r4["sample_size"] == 20
    assert loaded_r4["target_count"] == 4
    assert loaded_r4["glide_shared_queue"] is True

    crem_toml = _write_toml(
        tmp_path,
        """
        dock-grid = "inputs/grid.zip"
        reference-pose = "inputs/ref.sdf"
        reference-mcs = "[*:1]c1ccccc1"
        out-dir = "runs/crem"
        generation-method = "crem"
        target-count = 15
        max-iteration = 2
        host = "worker-a"
        synthetic-feasibility-enabled = false
        [combichem-3d]
        generation-backend = "crem"
        crem-db = "inputs/fragments.db"
        """,
        name="crem.toml",
    )
    loaded_crem = config.load_project_toml(crem_toml)
    assert loaded_crem["generation_method"] == "crem"
    assert loaded_crem["project"] == "crem"
    assert loaded_crem["libinvent_prior"] is None
    assert loaded_crem["aizynth_config"] is None
    assert loaded_crem["synthetic_feasibility_enabled"] is False
    assert loaded_crem["glide_shared_queue"] is False
    assert loaded_crem["sample_size"] == 3000


def test_load_project_toml_preserves_remote_paths_and_precedence(tmp_path: Path):
    toml_path = _write_toml(
        tmp_path,
        """
        project = "  "
        dock-grid = "grid.zip"
        reference-pose = "ref.sdf"
        out-dir = "out"
        sidechain-library = "sides.smi"
        target-count = 10
        max-iteration = 1
        host = "localhost"
        """,
        name="empty_project.toml",
    )
    with pytest.raises(RuntimeError, match="TOML 'project' must not be empty\\."):
        config.load_project_toml(toml_path)

    missing_keys = _write_toml(
        tmp_path,
        """
        dock-grid = "grid.zip"
        reference-pose = "ref.sdf"
        out-dir = "out"
        target-count = 10
        max-iteration = 1
        host = "localhost"
        """,
        name="missing_r4.toml",
    )
    with pytest.raises(RuntimeError, match="Missing required TOML key\\(s\\): libinvent-prior, sample-size"):
        config.load_project_toml(missing_keys)

    aizynth_missing = _write_toml(
        tmp_path,
        """
        dock-grid = "grid.zip"
        reference-pose = "ref.sdf"
        out-dir = "out"
        sidechain-library = "sides.smi"
        target-count = 10
        max-iteration = 1
        host = "localhost"
        aizynth-cli = "   "
        """,
        name="aizynth_order.toml",
    )
    with pytest.raises(
        RuntimeError,
        match="'aizynth-config' is required when synthetic-feasibility-enabled is true\\.",
    ):
        config.load_project_toml(aizynth_missing)

    empty_cli = _write_toml(
        tmp_path,
        """
        dock-grid = "grid.zip"
        reference-pose = "ref.sdf"
        out-dir = "out"
        sidechain-library = "sides.smi"
        target-count = 10
        max-iteration = 1
        host = "localhost"
        synthetic-feasibility-enabled = false
        aizynth-cli = "   "
        """,
        name="empty_cli.toml",
    )
    with pytest.raises(RuntimeError, match="'aizynth-cli' must not be empty\\."):
        config.load_project_toml(empty_cli)

    remote_toml = _write_toml(
        tmp_path,
        """
        dock-grid = "grid.zip"
        reference-pose = "ref.sdf"
        libinvent-prior = "/remote/models/prior.model"
        out-dir = "out"
        target-count = 10
        max-iteration = 1
        sample-size = 100
        host = "localhost"
        reinvent-ssh-host = "gpu-cluster"
        reinvent-remote-env = "/opt/envs/reinvent"
        reinvent-remote-work-dir = "/scratch/reinvent"
        aizynth-ssh-host = "az-cluster"
        aizynth-remote-env = "/opt/envs/az"
        aizynth-remote-work-dir = "/scratch/az"
        aizynth-config = "/remote/az/config.yml"
        """,
        name="remote.toml",
    )
    loaded_remote = config.load_project_toml(remote_toml)
    assert loaded_remote["libinvent_prior"] == Path("/remote/models/prior.model")
    assert loaded_remote["aizynth_config"] == Path("/remote/az/config.yml")
    assert loaded_remote["remote_reinvent"]["host"] == "gpu-cluster"
    assert loaded_remote["remote_aizynth"]["host"] == "az-cluster"


@pytest.mark.parametrize(
    ("fn", "cfg", "expected"),
    [
        (config.distribution_settings, {"distribution-report": 1}, "distribution-report must be a boolean"),
        (config.md_gbsa_settings, {"md-gbsa": 1}, "md-gbsa must be a boolean"),
        (config.md_gbsa_settings, {"md-gbsa-local-compute": "no"}, "md-gbsa-local-compute must be a boolean"),
        (config.prime_gbsa_local_settings, {"prime-gbsa-local-compute": 0}, "prime-gbsa-local-compute must be a boolean"),
        (config.amber_settings, {"use-slurm": 1}, "use-slurm must be a boolean"),
        (config.amber_settings, {"amber-gbsa": 1}, "amber-gbsa must be a boolean"),
        (config.debug_settings, {"debug": 1}, "debug must be a boolean"),
        (config.glide_local_settings, {"glide-local": "yes"}, "glide_local must be a boolean"),
        (config.schrodinger_stage_hosts, {"use-slurm": "true", "host": "h"}, "use-slurm must be a boolean"),
        (config.fep_settings, {"fep-enabled": 1}, "fep-enabled must be a boolean"),
        (config.elite_mcs_fixed, {"elite-mcs-fixed": 1}, "elite-mcs-fixed must be a boolean"),
    ],
)
def test_boolean_validation_messages_and_bool_strictness(tmp_path: Path, fn, cfg, expected: str):
    args = (cfg, tmp_path) if fn is config.amber_settings else (cfg, {}) if fn is config.debug_settings else (cfg,)
    with pytest.raises(ValueError, match=expected):
        fn(*args)


@pytest.mark.parametrize(
    ("fn", "cfg", "expected"),
    [
        (config.md_gbsa_settings, {"md-gbsa-input-count": True}, "md-gbsa-input-count must be a positive integer"),
        (config.generation_settings, {"mcs-timeout": False}, "mcs-timeout must be a positive integer in seconds"),
        (config.generation_settings, {"sidechain-library": "s.smi", "sample-size": True}, "sample-size must be a positive integer for combichem"),
        (config.generation_settings, {"sidechain-max-heavy-atoms": 0}, "sidechain-max-heavy-atoms must be a positive integer"),
        (config.generation_settings, {"generation-method": "crem", "reference-mcs": "[*]C", "elite-count": True}, "CReM elite-count must be a positive integer"),
        (config.amber_settings, {"prime-gbsa-input-count": False}, "prime-gbsa-input-count must be a positive integer"),
        (config.amber_settings, {"amber-slurm-time-limit": 0}, "amber-slurm-time-limit must be a positive integer in seconds"),
        (config.amber_settings, {"amber-cpus": True}, "amber-cpus must be a positive integer"),
        (config.amber_settings, {"amber-input-count": 0}, "amber-input-count must be a positive integer"),
        (config.schrodinger_cpu_settings, {"host": "worker", "glide-cpus": True}, "glide-cpus must be a positive integer"),
        (config.aizynth_process_count, {"aizynth-nproc": 0}, "aizynth-nproc must be a positive integer"),
        (config.sa_score_process_count, {"sa-score-cpus": False}, "sa-score-cpus must be a positive integer"),
        (config.fep_settings, {"fep-input-count": 0}, "fep-input-count must be a positive integer"),
    ],
)
def test_positive_int_validation_rejects_booleans_and_non_positive(tmp_path: Path, fn, cfg, expected: str):
    args = (cfg, tmp_path) if fn in (config.generation_settings, config.amber_settings) else (cfg,)
    with pytest.raises(ValueError, match=expected):
        fn(*args)


@pytest.mark.parametrize(
    ("fn", "cfg", "expected"),
    [
        (config.md_gbsa_settings, {"md-gbsa-ssh-host": "host:4"}, "Invalid md-gbsa-ssh-host"),
        (config.md_gbsa_settings, {"md-gbsa-local-host": "-bad"}, "Invalid md-gbsa-local-host"),
        (config.prime_gbsa_local_settings, {"prime-gbsa-local-host": "bad host"}, "Invalid prime-gbsa-local-host"),
        (config.glide_local_settings, {"glide-local-host": "host:8"}, "Invalid glide-local-host"),
        (config.md_gbsa_settings, {"md-gbsa-remote-work-dir": "relative/dir"}, "md-gbsa-remote-work-dir must be an absolute remote path"),
        (config.prime_gbsa_local_settings, {"prime-gbsa-local-work-dir": "/bad\npath"}, "prime-gbsa-local-work-dir must be an absolute path"),
        (config.glide_local_settings, {"glide-local-schrodinger": "/bad\rpath"}, "glide-local-schrodinger must be an absolute remote/shared path"),
    ],
)
def test_ssh_host_and_absolute_path_predicate_contracts(fn, cfg, expected: str):
    with pytest.raises(ValueError, match=expected):
        fn(cfg)


def test_load_project_toml_preserves_late_stage_helper_hooks_and_standalone_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    toml_path = _write_toml(
        tmp_path,
        """
        dock-grid = "grid.zip"
        reference-pose = "ref.sdf"
        out-dir = "out"
        sidechain-library = "sides.smi"
        target-count = 10
        max-iteration = 1
        host = "localhost"
        synthetic-feasibility-enabled = false
        """,
    )
    events: list[str] = []
    original_amber = config.amber_settings
    original_debug = config.debug_settings

    def wrapped_amber(cfg, base):
        events.append("amber")
        return original_amber(cfg, base)

    def wrapped_debug(cfg, settings):
        events.append("debug")
        return original_debug(cfg, settings)

    monkeypatch.setattr(config, "amber_settings", wrapped_amber)
    monkeypatch.setattr(config, "debug_settings", wrapped_debug)

    loaded = config.load_project_toml(toml_path)
    assert events == ["amber", "debug"]
    assert isinstance(loaded, dict)

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, graft.config; "
            "assert 'graft._core' not in sys.modules; "
            "assert 'graft.database' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
