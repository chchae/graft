#!/usr/bin/env python3
# LibInvent elite-guided iterative design with async Glide and SQLite.

from graft.paths import iteration_directory, stage_in_iteration
import sqlite3
import tomllib
import tempfile
import csv
import json
import math
import os
import random
import re
import shutil
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path
from types import SimpleNamespace
import sys

_compatibility_core = sys.modules[__name__]

from rdkit import Chem, DataStructs
from rdkit.Chem import rdFingerprintGenerator, rdFMCS


def open_sqlite(path):
    """Open SQLite for concurrent stage workers."""
    from graft.database import open_sqlite as _implementation
    return _implementation(path)


class SQLiteCursor:
    """Small compatibility wrapper so the existing DB code changes minimally."""

    def __init__(self, cursor):
        self._cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self._cursor.close()
        return False

    def execute(self, sql, params=()):
        # Existing code used psycopg placeholders and SQLite now().
        sql = sql.replace("%s", "?").replace("now()", "CURRENT_TIMESTAMP")
        self._cursor.execute(sql, params)
        return self

    def executemany(self, sql, seq):
        sql = sql.replace("%s", "?").replace("now()", "CURRENT_TIMESTAMP")
        self._cursor.executemany(sql, seq)
        return self

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def __iter__(self):
        return iter(self._cursor)


class SQLiteConnection:
    def __init__(self, path):
        self._conn = open_sqlite(path)
        self._conn.execute("PRAGMA foreign_keys = ON")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()
        return False

    def cursor(self):
        return SQLiteCursor(self._conn.cursor())


def db_connect(path):
    if path is None:
        raise ValueError("A SQLite database path is required.")
    return SQLiteConnection(path)


def load_project_toml(filename):
    from graft.config import load_project_toml as _implementation
    return _implementation(filename)


def create_sqlite_schema(conn: sqlite3.Connection) -> None:
    from graft.database import create_sqlite_schema as _implementation
    return _implementation(conn)



def ensure_schema_columns(conn: sqlite3.Connection) -> None:
    """Upgrade an existing project DB in place to the single-state model.

    New code uses only ``state`` plus optional ``failed_stage`` / ``failure_message``.
    Legacy per-stage status columns are intentionally left in existing databases but
    are no longer read or written by the modular workers.
    """
    from graft.database import ensure_schema_columns as _implementation
    return _implementation(conn)


def set_compound_state(
    ids: Iterable[int],
    state: str,
    failed_stage: str | None = None,
    failure_message: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Set the single pipeline state for a list of compound IDs."""
    from graft.database import set_compound_state as _implementation
    return _implementation(ids, state, failed_stage, failure_message, db_path)


def find_iteration_for_state(stage: str, db_path: str | Path) -> int | None:
    from graft.database import find_iteration_for_state as _implementation
    return _implementation(stage, db_path)


def _first_float_property(mol, names):
    for name in names:
        if mol.HasProp(name):
            try:
                return float(mol.GetProp(name))
            except (TypeError, ValueError):
                pass
    return None


def import_reference_poses_to_sqlite(db_path, reference_poses, schrodinger, sa_score_cpus=1):
    """Create the SQLite DB and load iteration=0 from the reference MAEGZ."""
    from graft.reference_flow import import_reference_poses_to_sqlite as implementation
    return implementation(db_path, reference_poses, schrodinger, sa_score_cpus, _legacy=_compatibility_core)


def initialize_project_database(db_path, reference_poses, schrodinger, sa_score_cpus=1):
    from graft.reference_flow import initialize_project_database as implementation
    return implementation(db_path, reference_poses, schrodinger, sa_score_cpus, _legacy=_compatibility_core)

from graft.chemistry.fingerprints import create_morgan_generator as _create_morgan_generator

# Keep the legacy binding and its initialization/reload timing here.
FP_GENERATOR = _create_morgan_generator()


def run_command(
    cmd: Iterable[object], cwd: str | Path | None = None,
    *, log_message: str | None = None, log_dir: str | Path | None = None,
) -> None:
    cmd = [str(x) for x in cmd]
    from graft.config import schrodinger_environment
    env = schrodinger_environment()
    from graft.stages._logging import command_display, detail, enabled
    if log_message is None:
        detail("$", command_display(cmd))
    else:
        detail(log_message)
    # Keep output on disk even when console verbosity is low. Native logs
    # remain untouched, and failed commands replay their diagnostics.
    if enabled(3):
        subprocess.run(cmd, cwd=cwd, check=True, env=env)
        return
    log_path = Path(log_dir or cwd or '.') / 'graft_commands.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open('a+') as log:
        log.write('$ ' + ' '.join(cmd) + '\n')
        log.flush()
        offset = log.tell()
        try:
            subprocess.run(cmd, cwd=cwd, check=True, stdout=log, stderr=subprocess.STDOUT, env=env)
        except subprocess.CalledProcessError:
            log.seek(offset)
            print(log.read(), end='', flush=True)
            raise


def canonicalize_smiles(smiles: str) -> str | None:
    from graft.chemistry.smiles import canonicalize_smiles as _canonicalize
    return _canonicalize(smiles)


def get_max_iteration(db_path: str | Path) -> int:
    from graft.database import get_max_iteration as _implementation
    return _implementation(db_path)


def get_iteration_counts(
    iteration: int, db_path: str | Path
) -> tuple[int, int]:
    from graft.database import get_iteration_counts as _implementation
    return _implementation(iteration, db_path)


def determine_start_iteration(db_path: str | Path) -> int:
    max_iter = get_max_iteration(db_path)

    if max_iter == 0:
        return 1

    total, docked = get_iteration_counts(max_iter, db_path)

    if total > 0 and docked < total:
        return max_iter

    return max_iter + 1


def get_reference_compounds(db_path):
    from graft.reference_flow import get_reference_compounds as implementation
    return implementation(db_path, _legacy=_compatibility_core)


# Legacy helper retained for compatibility with older runs.
# Current docking reference assignment does NOT use energy-ranked single
# reference selection; each generated compound is assigned its nearest
# iteration=0 reference by Morgan/Tanimoto similarity.
def select_reference_by_known_mcs(references, mcs_smarts, energy_field):
    from graft.reference_flow import select_reference_by_known_mcs as implementation
    return implementation(references, mcs_smarts, energy_field, _legacy=_compatibility_core)


def assign_reference_compounds(iteration, args):
    """
    Assign each compound in the current iteration to the most similar
    iteration=0 reference ligand.

    Similarity:
        Morgan fingerprint, radius=2, fpSize=2048 (ECFP4-like)
        Tanimoto coefficient.

    If a core SMARTS is available, iteration=0 references that cannot
    match the core are excluded from the pose-template candidate set.
    The core SMARTS is used only as a compatibility filter here; it is
    NOT used to rank references.

    DB fields:
        similar_to -> selected iteration=0 reference id
        similarity -> Tanimoto similarity to that reference
    """
    from graft.reference_flow import assign_reference_compounds as implementation
    return implementation(iteration, args, _legacy=_compatibility_core)



class MCSSearchTimeoutError(RuntimeError):
    """RDKit canceled the search; its partial MCS must not be used."""


def infer_mcs_smarts_from_iteration0(references, timeout=60):
    """Infer an MCS shared by all supplied ligands (references or elites)."""
    from graft.reference_flow import infer_mcs_smarts_from_iteration0 as implementation
    return implementation(references, timeout, _legacy=_compatibility_core)


def get_first_core_match(mol, query):
    clean = Chem.RemoveHs(Chem.Mol(mol))
    match = clean.GetSubstructMatch(query, useChirality=False)
    return clean, tuple(match) if match else None


class InsufficientAttachmentSitesError(RuntimeError):
    """A valid core has fewer than two external attachment boundaries."""

    def __init__(self, message, mcs_smarts):
        super().__init__(message)
        self.mcs_smarts = mcs_smarts


class ExcessAttachmentSitesError(RuntimeError):
    """An automatic LibInvent core needs more than two external bonds."""

    def __init__(self, mcs_smarts, count):
        super().__init__(f'Automatic MCS needs {count} attachment boundaries; LibInvent supports two.')
        self.mcs_smarts = mcs_smarts
        self.count = count


def determine_libinvent_attachment_sites(references, mcs_smarts, override=None, *, all_sites=False, reject_excess=False):
    """
    Identify the two MCS atoms most frequently connected to substituents
    outside the common core across the iteration=0 reference set.
    """
    from graft.chemistry.libinvent_training import determine_libinvent_attachment_sites as implementation
    return implementation(references, mcs_smarts, override, all_sites=all_sites, reject_excess=reject_excess, _legacy=_compatibility_core)


def build_libinvent_scaffold(references, mcs_smarts, attachment_sites, *, require_two=True):
    """
    Build a concrete LibInvent scaffold with [*:0] and [*:1].
    Atom/bond types are taken from an iteration=0 reference pose.
    """
    from graft.chemistry.libinvent_training import build_libinvent_scaffold as implementation
    return implementation(references, mcs_smarts, attachment_sites, require_two=require_two, _legacy=_compatibility_core)


def prepare_libinvent_scaffold(references, user_mcs_smarts, output_root, mcs_timeout=60, attachment_override=None, *, reject_excess_attachments=False):
    """
    Resolve the common core and prepare the LibInvent scaffold.

    Three cases are supported:

    1. No user MCS:
       infer an MCS from iteration=0 references, then infer two
       LibInvent attachment positions automatically.

    2. User MCS without [*:0]/[*:1]:
       use the supplied MCS and infer two attachment positions.

    3. User MCS already containing [*:0] and [*:1]:
       treat it as a complete LibInvent scaffold and use it unchanged.

    A user-supplied SMARTS is allowed to match a subset of the reference
    ligands.  Only matching references are used for automatic attachment
    analysis and scaffold templating.
    """
    from graft.chemistry.libinvent_training import prepare_libinvent_scaffold as implementation
    return implementation(references, user_mcs_smarts, output_root, mcs_timeout, attachment_override, reject_excess_attachments=reject_excess_attachments, _legacy=_compatibility_core)

def write_libinvent_sampling_toml(
    run_dir,
    libinvent_prior,
    scaffold_file,
    sample_size,
):
    config_file = run_dir / "sampling.toml"
    output_file = run_dir / "generated.csv"

    config = f"""
run_type = "sampling"

device = "cuda:0"

json_out_config = "{run_dir / '_sampling.json'}"

[parameters]

model_file = "{libinvent_prior}"

smiles_file = "{scaffold_file}"

output_file = "{output_file}"

num_smiles = {sample_size}

unique_molecules = true

randomize_smiles = true
"""

    config_file.write_text(
        config.strip() + "\n",
        encoding="utf-8",
    )

    return config_file, output_file


def run_libinvent_sampling(
    run_dir,
    libinvent_prior,
    scaffold_file,
    sample_size,
    remote=None,
    remote_model=False,
):
    config_file, output_file = write_libinvent_sampling_toml(
        run_dir,
        libinvent_prior,
        scaffold_file,
        sample_size,
    )

    if remote:
        from graft.reinvent_remote import run_remote
        return run_remote(config_file, output_file, remote, remote_model=remote_model)

    reinvent = shutil.which("reinvent")

    if reinvent is None:
        raise RuntimeError(
            "reinvent executable not found."
        )

    run_command(
        [
            Path(reinvent).resolve().with_name("python"),
            Path(__file__).with_name("reinvent_launcher.py"),
            "-l",
            run_dir / "sampling.log",
            config_file,
        ],
        log_dir=run_dir,
    )

    if not output_file.exists():
        raise RuntimeError(
            "LibInvent sampling output was not generated."
        )

    return output_file



# ============================================================
# Elite-guided LibInvent transfer learning
# ============================================================

def select_global_elites(
    target_iteration,
    best_count,
    db_path,
    diverse_count=0,
    candidate_pool=0,
):
    """
    Select global elites from all PREVIOUS generated iterations by prime_gbsa.

    prime_gbsa is the final ranking stage. Docking score is retained only as
    metadata and as the first-stage filter that decides which compounds are
    evaluated by prime_gbsa.

    Return rows:
        id, name, smiles, iteration, docking_score, prime_gbsa_score
    """
    from graft import database as _database_queries

    with db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_global_elite_rows(cur, (target_iteration, best_count))

            return cur.fetchall()




def _plain_libinvent_scaffold(scaffold_smiles):
    'Convert mapped LibInvent dummies to the vocabulary-supported [*] token.'
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition._plain_libinvent_scaffold(scaffold_smiles, _hooks=sys.modules[__name__])


def _normalize_libinvent_decorator_dummy(smiles):
    "Normalize decorator dummy atoms to LibInvent's bare '*' token.\n\nLibInvent uses different vocabularies for the two TL columns:\n  scaffold   -> '[*]'\n  decoration -> '*'"
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition._normalize_libinvent_decorator_dummy(smiles, _hooks=sys.modules[__name__])


def _scaffold_attachment_layout(scaffold_smiles):
    'Parse the mapped LibInvent scaffold as a SMARTS-like query.\n\nThe mapped dummy atoms [*:0], [*:1], ... are retained in the query and\ntherefore match the first atom of each decorator directly.  This avoids\nintroducing artificial implicit-H/valence constraints by deleting the\ndummies before matching.'
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition._scaffold_attachment_layout(scaffold_smiles, _hooks=sys.modules[__name__])

def _extract_decorator_fragment(
    mol,
    component_atoms,
    root_atom_idx,
    core_atom_idx,
):
    'Compatibility API for pure LibInvent decomposition.'
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition._extract_decorator_fragment(mol, component_atoms, root_atom_idx, core_atom_idx, _hooks=sys.modules[__name__])


def decompose_elite_for_libinvent(smiles, scaffold_smiles):
    'Return (scaffold, pipe-separated decorators) for LibInvent TL.'
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition.decompose_elite_for_libinvent(smiles, scaffold_smiles, _hooks=sys.modules[__name__])


def _match_elite_to_scaffold(mol, scaffold_smiles):
    'Return a valid decomposition and its exact attachment-aware atom match.'
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition._match_elite_to_scaffold(mol, scaffold_smiles, _hooks=sys.modules[__name__])


def _decompose_elite_match(mol, match, attachment_by_label, label_order, dummy_query_indices):
    'Validate and extract decorators for one fixed scaffold embedding.'
    import sys
    from graft.chemistry import libinvent_decomposition
    return libinvent_decomposition._decompose_elite_match(mol, match, attachment_by_label, label_order, dummy_query_indices, _hooks=sys.modules[__name__])


def _write_libinvent_training_pairs(path: Path, pairs) -> None:
    """Write pairs in order, preserving token errors and partial-file behavior."""
    with path.open(
        "w",
        encoding="utf-8",
    ) as f:
        for scaffold, decorators in pairs:
            if "*" in scaffold.replace("[*]", ""):
                raise RuntimeError(
                    "Unsupported bare '*' token in LibInvent TL scaffold: "
                    f"{scaffold}"
                )

            if "[*]" in decorators:
                raise RuntimeError(
                    "Unsupported '[*]' token in LibInvent TL decorators: "
                    f"{decorators}"
                )

            f.write(
                f"{scaffold}\t{decorators}\n"
            )


def _elite_training_rows(elites, scaffold_smiles, vocabulary, score_source, *, decompose, unsupported_pair_tokens):
    """Prepare selected/skipped rows with the existing decomposition/token policy."""
    from graft.chemistry.libinvent_training import _elite_training_rows as implementation
    return implementation(elites, scaffold_smiles, vocabulary, score_source, decompose=decompose, unsupported_pair_tokens=unsupported_pair_tokens, _legacy=_compatibility_core)


def write_elite_libinvent_training_files(elites, scaffold_smiles, run_dir, *, prior_file=None, remote=None, score_source='prime_gbsa'):
    from graft.chemistry.libinvent_training import write_elite_libinvent_training_files as implementation
    return implementation(elites, scaffold_smiles, run_dir, prior_file=prior_file, remote=remote, score_source=score_source, _legacy=_compatibility_core)




def write_libinvent_elite_tl_toml(
    run_dir,
    prior_file,
    train_file,
    valid_file,
    epochs,
):
    config_file = run_dir / "elite_transfer_learning.toml"
    model_file = run_dir / "TL_libinvent.model"

    config = f"""
run_type = "transfer_learning"

device = "cuda:0"

tb_logdir = "{run_dir / 'tb_elite_TL'}"

json_out_config = "{run_dir / '_elite_transfer_learning.json'}"

[parameters]

input_model_file = "{prior_file}"

smiles_file = "{train_file}"

validation_smiles_file = "{valid_file}"

output_model_file = "{model_file}"

num_epochs = {epochs}

save_every_n_epochs = {epochs}

batch_size = 16

num_refs = 0

sample_batch_size = 100

standardize_smiles = true

randomize_smiles = true

randomize_all_smiles = false

internal_diversity = true
"""

    config_file.write_text(
        config.strip() + "\n",
        encoding="utf-8",
    )

    return config_file, model_file


def run_libinvent_elite_transfer_learning(
    run_dir,
    prior_file,
    train_file,
    valid_file,
    epochs,
    remote=None,
):
    config_file, model_file = write_libinvent_elite_tl_toml(
        run_dir,
        prior_file,
        train_file,
        valid_file,
        epochs,
    )

    if remote:
        from graft.reinvent_remote import run_remote
        return run_remote(config_file, model_file, remote, remote_model=True)

    reinvent = shutil.which("reinvent")
    if reinvent is None:
        raise RuntimeError("reinvent executable not found.")

    run_command(
        [
            Path(reinvent).resolve().with_name("python"),
            Path(__file__).with_name("reinvent_launcher.py"),
            "-l",
            run_dir / "elite_transfer_learning.log",
            config_file,
        ],
        log_dir=run_dir,
    )

    if not model_file.exists():
        raise RuntimeError(
            "Elite LibInvent transfer-learning model was not generated."
        )

    return model_file

def select_training_compounds(
    target_iteration,
    top_fraction,
    db_path,
):
    from graft import database as _database_queries
    selected = []

    with db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_reference_training_rows(cur)

            refs = cur.fetchall()
            selected.extend(refs)

            print(
                f"iteration 0 : "
                f"{len(refs)} / {len(refs)} selected"
            )

            for iteration in range(
                1,
                target_iteration,
            ):
                _database_queries._legacy_docked_training_count(cur, (iteration,))

                n = cur.fetchone()[0]

                if n == 0:
                    print(
                        f"iteration {iteration} : "
                        "no docked compounds"
                    )
                    continue

                n_select = max(
                    1,
                    math.ceil(n * top_fraction),
                )

                _database_queries._legacy_docked_training_rows(cur, (
                        iteration,
                        n_select,
                    ))

                rows = cur.fetchall()
                selected.extend(rows)

                print(
                    f"iteration {iteration} : "
                    f"{len(rows)} / {n} selected"
                )

    return selected


def write_training_files(rows, output_dir):
    metadata_file = output_dir / "selected.tsv"
    train_file = output_dir / "train.smi"
    valid_file = output_dir / "valid.smi"

    with metadata_file.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow([
            "id",
            "name",
            "smiles",
            "iteration",
            "docking_score",
        ])
        writer.writerows(rows)

    unique_smiles = set()

    for _, _, smiles, _, _ in rows:
        canonical = canonicalize_smiles(smiles)
        if canonical is not None:
            unique_smiles.add(canonical)

    smiles_list = list(unique_smiles)

    if len(smiles_list) < 2:
        raise RuntimeError(
            "Not enough training molecules."
        )

    random.Random(12345).shuffle(smiles_list)

    n_valid = max(
        1,
        round(len(smiles_list) * 0.20),
    )

    valid_smiles = smiles_list[:n_valid]
    train_smiles = smiles_list[n_valid:]

    train_file.write_text(
        "\n".join(train_smiles) + "\n",
        encoding="utf-8",
    )

    valid_file.write_text(
        "\n".join(valid_smiles) + "\n",
        encoding="utf-8",
    )

    print(f"Unique selected    : {len(smiles_list)}")
    print(f"Training SMILES    : {len(train_smiles)}")
    print(f"Validation SMILES  : {len(valid_smiles)}")

    return metadata_file, train_file, valid_file


def write_tl_toml(
    run_dir,
    prior_file,
    train_file,
    valid_file,
    epochs,
):
    model_file = run_dir / "TL_reinvent.model"
    config_file = run_dir / "transfer_learning.toml"

    config = f'''
run_type = "transfer_learning"

device = "cuda:0"

tb_logdir = "{run_dir / 'tb_TL'}"

json_out_config = "{run_dir / '_transfer_learning.json'}"


[parameters]

input_model_file = "{prior_file}"

smiles_file = "{train_file}"

validation_smiles_file = "{valid_file}"

output_model_file = "{model_file}"

num_epochs = {epochs}

save_every_n_epochs = 1

batch_size = 16

num_refs = 0

sample_batch_size = 100

standardize_smiles = true

randomize_smiles = true

randomize_all_smiles = false

internal_diversity = true
'''

    config_file.write_text(
        config.strip() + "\n",
        encoding="utf-8",
    )

    return config_file, model_file


def run_transfer_learning(
    run_dir,
    prior_file,
    train_file,
    valid_file,
    epochs,
):
    config_file, model_file = write_tl_toml(
        run_dir,
        prior_file,
        train_file,
        valid_file,
        epochs,
    )

    reinvent = shutil.which("reinvent")

    if reinvent is None:
        raise RuntimeError(
            "reinvent executable not found."
        )

    run_command(
        [
            reinvent,
            "-l",
            run_dir / "transfer_learning.log",
            config_file,
        ],
        log_dir=run_dir,
    )

    if not model_file.exists():
        raise RuntimeError(
            "Transfer learning model was not generated."
        )

    return model_file


def write_sampling_toml(
    run_dir,
    model_file,
    sample_size,
):
    config_file = run_dir / "sampling.toml"
    output_file = run_dir / "generated.csv"

    config = f'''
run_type = "sampling"

device = "cuda:0"

json_out_config = "{run_dir / '_sampling.json'}"


[parameters]

model_file = "{model_file}"

output_file = "{output_file}"

num_smiles = {sample_size}

unique_molecules = true

randomize_smiles = true
'''

    config_file.write_text(
        config.strip() + "\n",
        encoding="utf-8",
    )

    return config_file, output_file


def run_sampling(
    run_dir,
    model_file,
    sample_size,
):
    config_file, output_file = write_sampling_toml(
        run_dir,
        model_file,
        sample_size,
    )

    reinvent = shutil.which("reinvent")

    if reinvent is None:
        raise RuntimeError(
            "reinvent executable not found."
        )

    run_command(
        [
            reinvent,
            "-l",
            run_dir / "sampling.log",
            config_file,
        ],
        log_dir=run_dir,
    )

    if not output_file.exists():
        raise RuntimeError(
            "Sampling output was not generated."
        )

    return output_file


def find_smiles_column(fieldnames):
    if fieldnames is None:
        raise RuntimeError(
            "Generated CSV has no header."
        )

    for column in [
        "SMILES",
        "smiles",
        "Smiles",
    ]:
        if column in fieldnames:
            return column

    raise RuntimeError(
        f"No SMILES column: {fieldnames}"
    )


# Project ligand policy for the GAFF2 / AM1-BCC workflow. This is deliberately
# narrower than the complete set of elements supported by standalone AM1.
GENERATED_ALLOWED_ATOMIC_NUMBERS = frozenset({1, 6, 7, 8, 9, 15, 16, 17, 35, 53})


def read_generated_smiles(csv_file):
    molecules = []
    seen = set()

    total_rows = 0
    invalid = 0
    duplicates = 0
    element_rejected = 0
    rejected_elements = {}

    with csv_file.open(
        "r",
        encoding="utf-8",
        newline="",
    ) as f:
        reader = csv.DictReader(f)

        smiles_column = find_smiles_column(
            reader.fieldnames
        )

        for row in reader:
            total_rows += 1

            smiles = row[smiles_column]
            mol = Chem.MolFromSmiles(smiles) if isinstance(smiles, str) and smiles.strip() else None
            if mol is None or mol.GetNumAtoms() == 0:
                invalid += 1
                continue

            unsupported = {atom.GetSymbol() for atom in mol.GetAtoms()
                           if atom.GetAtomicNum() not in GENERATED_ALLOWED_ATOMIC_NUMBERS}
            if unsupported:
                element_rejected += 1
                for symbol in unsupported:
                    rejected_elements[symbol] = rejected_elements.get(symbol, 0) + 1
                continue

            canonical = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
            if canonical in seen:
                duplicates += 1
                continue

            seen.add(canonical)
            molecules.append(canonical)

    print(f"Generated rows      : {total_rows}")
    print(f"Invalid structures  : {invalid}")
    print(f"Element rejected    : {element_rejected}")
    if rejected_elements:
        print("Excluded elements   : " + ", ".join(
            f"{symbol}={count}" for symbol, count in sorted(rejected_elements.items())))
    print(f"Internal duplicates : {duplicates}")
    print(f"Unique valid        : {len(molecules)}")

    return molecules


def get_existing_canonical_smiles(cur):
    from graft.database import get_existing_canonical_smiles as _implementation
    return _implementation(cur)


def insert_generated(csv_file, iteration, target_count, db_path, cpus=1):
    """Compatibility entry point for filtered generation batch persistence."""
    from graft.stages.generate import insert_druglike_batch
    return insert_druglike_batch(csv_file, iteration, target_count, db_path, cpus)


def get_reference_groups(iteration, db_path):
    from graft import database as _database_queries
    groups = {}

    with db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_reference_group_rows(cur, (iteration,))

            for (
                compound_id,
                name,
                smiles,
                reference_id,
                similarity,
            ) in cur.fetchall():

                groups.setdefault(
                    reference_id,
                    [],
                ).append(
                    (
                        compound_id,
                        name,
                        smiles,
                        similarity,
                    )
                )

    return groups


def get_reference_name(reference_id, db_path):
    from graft.database import get_reference_name as _implementation
    return _implementation(reference_id, db_path)


def create_reference_extractor(root_dir):
    script_file = (
        root_dir
        / "_extract_reference_pose.py"
    )

    script = r'''
import sys
from schrodinger import structure

if len(sys.argv) != 4:
    print(
        "Usage: extract_reference_pose.py "
        "<reference.sdf> "
        "<reference_name> "
        "<output.maegz>"
    )
    sys.exit(1)

input_file = sys.argv[1]
reference_name = sys.argv[2]
output_file = sys.argv[3]

found = False

with structure.StructureWriter(
    output_file
) as writer:
    for st in structure.StructureReader(
        input_file
    ):
        title = (
            st.title.strip()
            if st.title
            else ""
        )

        if title == reference_name:
            writer.append(st)
            found = True
            break

if not found:
    raise RuntimeError(
        f"Reference pose not found: "
        f"{reference_name}"
    )

print(
    f"Reference pose extracted: "
    f"{reference_name}"
)
'''

    script_file.write_text(
        script.strip() + "\n",
        encoding="utf-8",
    )

    return script_file


def extract_reference_pose(
    schrodinger,
    extractor,
    reference_sdf,
    reference_name,
    output_file,
    cwd,
):
    if output_file.exists():
        output_file.unlink()

    run_command(
        [
            schrodinger / "run",
            extractor,
            reference_sdf,
            reference_name,
            output_file,
        ],
        cwd=cwd,
    )

    if not output_file.exists():
        raise RuntimeError(
            "Temporary reference pose was not created."
        )


def write_all_ligprep_input(compounds, glide_root):
    """Write one LigPrep input containing every undocked ligand."""
    input_file = glide_root / "input_all.smi"

    with input_file.open("w", encoding="utf-8") as f:
        for compound_id, name, smiles, reference_id, similarity in compounds:
            f.write(f"{smiles}\tCMPID_{compound_id}\n")

    return input_file


def run_ligprep_once(schrodinger, input_file, glide_root, host, ph=7.4, pht=1.0, max_states=2, max_stereo=1, ring_confs=1, cpus=None, compound_ids=None):
    """Run LigPrep once while limiting state expansion for docking."""
    from graft.stages.ligprep_flow import run_ligprep_once as implementation
    return implementation(schrodinger, input_file, glide_root, host, ph, pht, max_states, max_stereo, ring_confs, cpus, compound_ids, _legacy=_compatibility_core)


def write_reference_map(groups, glide_root):
    map_file = glide_root / "reference_map.tsv"

    with map_file.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(["id", "reference_id"])

        for reference_id, compounds in sorted(groups.items()):
            for compound_id, name, smiles, similarity in compounds:
                writer.writerow([compound_id, reference_id])

    return map_file


def create_ligprep_splitter(glide_root):
    """Create Schrodinger helper to split one LigPrep MAEGZ by reference id."""
    script_file = glide_root / "_split_ligprep_by_reference.py"

    script = r"""
import csv
import json
import re
import sys
from pathlib import Path
from schrodinger import structure

if len(sys.argv) != 4:
    print(
        "Usage: split_ligprep.py "
        "<ligprep.maegz> <reference_map.tsv> <output_root>"
    )
    sys.exit(1)

ligprep_file = sys.argv[1]
map_file = sys.argv[2]
output_root = Path(sys.argv[3])
pattern = re.compile(r"CMPID_(\d+)")

compound_to_ref = {}
with open(map_file, encoding="utf-8", newline="") as f:
    reader = csv.DictReader(f, delimiter="\t")
    for row in reader:
        compound_to_ref[int(row["id"])] = int(row["reference_id"])

writers = {}
counts = {}

try:
    for st in structure.StructureReader(ligprep_file):
        title = st.title or ""
        match = pattern.search(title)
        if match is None:
            continue

        compound_id = int(match.group(1))
        reference_id = compound_to_ref.get(compound_id)
        if reference_id is None:
            continue

        if reference_id not in writers:
            group_dir = output_root / f"ref_{reference_id}"
            group_dir.mkdir(parents=True, exist_ok=True)
            outfile = group_dir / "ligprep_group.maegz"
            writers[reference_id] = structure.StructureWriter(str(outfile))
            counts[reference_id] = 0

        writers[reference_id].append(st)
        counts[reference_id] += 1
finally:
    for writer in writers.values():
        writer.close()

for reference_id in sorted(counts):
    print(reference_id, counts[reference_id])
pending = output_root / 'ligprep_counts.json.tmp'
pending.write_text(json.dumps(counts))
pending.replace(output_root / 'ligprep_counts.json')
"""

    script_file.write_text(script.strip() + "\n", encoding="utf-8")
    return script_file


def split_ligprep_by_reference(schrodinger, ligprep_file, groups, glide_root):
    from graft.stages.ligprep_flow import split_ligprep_by_reference as implementation
    return implementation(schrodinger, ligprep_file, groups, glide_root, _legacy=_compatibility_core)


def create_core_atom_matcher(root_dir):
    script_file = root_dir / "_match_core_atoms.py"

    script = r'''
import sys
from schrodinger import adapter, structure

if len(sys.argv) != 3:
    raise SystemExit(
        "Usage: _match_core_atoms.py <reference.maegz> <SMARTS>"
    )

reference_file = sys.argv[1]
smarts = sys.argv[2]

st = structure.StructureReader.read(reference_file)
matches = adapter.evaluate_smarts(st, smarts, True)

if not matches:
    raise RuntimeError(
        f"SMARTS does not match reference ligand: {smarts}"
    )

print(",".join(str(i) for i in matches[0]))
'''

    script_file.write_text(
        script.strip() + "\n",
        encoding="utf-8",
    )

    return script_file


def get_core_atoms_from_reference(
    schrodinger,
    matcher_script,
    reference_file,
    mcs_smarts,
    cwd,
):
    from graft.config import schrodinger_environment
    result = subprocess.run(
        [
            str(schrodinger / "run"),
            str(matcher_script),
            str(reference_file),
            mcs_smarts,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=schrodinger_environment(),
    )

    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(
            "Could not obtain CORE_ATOMS from the reference pose."
        )

    return lines[-1]


def write_constrained_glide_input(group_dir, grid_file, ligand_file, reference_file, core_smarts=None, core_atoms=None, *, poses_per_lig=1):
    from graft.stages.glide_io import write_constrained_glide_input as implementation
    return implementation(group_dir, grid_file, ligand_file, reference_file, core_smarts, core_atoms, poses_per_lig=poses_per_lig, _legacy=_compatibility_core)


def submit_glide(schrodinger, glide_input, group_dir, host, cpus=None, *, ligand_count=None, molecules_per_job=50, memory_mb=None, submitter=None):
    """Submit a Glide job and return immediately; intentionally no -WAIT."""
    from graft.stages.glide_io import submit_glide as implementation
    return implementation(schrodinger, glide_input, group_dir, host, cpus, ligand_count=ligand_count, molecules_per_job=molecules_per_job, memory_mb=memory_mb, submitter=submitter, _legacy=_compatibility_core)


def glide_log_failed(log_file):
    if not log_file.exists():
        return False

    try:
        text = log_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False

    return any(
        marker in text
        for marker in (
            "ExitStatus: failed",
            "ExitStatus: died",
            "Job failed",
        )
    )


def glide_log_no_poses(log_file):
    """Recognize a finished Glide job that intentionally wrote no pose file."""
    if not log_file.exists():
        return False
    try:
        text = log_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return (
        "Docking job produced no poses; not writing" in text
        and "Finished at:" in text
    )


def wait_for_glide_jobs(
    jobs,
    poll_interval,
    completion_fraction,
    tail_timeout,
    timeout_seconds,
):
    """Wait after all Glide jobs have been submitted.

    The normal phase continues until ``completion_fraction`` of jobs have
    reached a terminal state (completed or failed).  At that point a tail
    timer starts.  Remaining straggler jobs are no longer waited for after
    ``tail_timeout`` seconds.  They are *not* cancelled here; JobServer/SLURM
    may continue running them.

    ``timeout_seconds`` is an optional hard timeout for the whole wait phase.
    A value of 0 disables the hard timeout.
    """
    total = len(jobs)
    pending = list(jobs)
    completed = []
    failed = []
    timed_out = []

    start_time = time.monotonic()
    tail_started_at = None

    while pending:
        remaining = []

        for job in pending:
            output_file = job["output_file"]

            if output_file.exists() and output_file.stat().st_size > 0:
                print(
                    f"Completed reference {job['reference_id']} : "
                    f"{output_file.name}"
                )
                completed.append(job)
                continue

            if glide_log_failed(job["log_file"]):
                print(
                    f"FAILED reference {job['reference_id']} : "
                    f"{job['log_file']}"
                )
                failed.append(job)
                continue

            remaining.append(job)

        pending = remaining

        if not pending:
            break

        now = time.monotonic()
        elapsed = now - start_time
        terminal = len(completed) + len(failed)
        fraction = terminal / total if total else 1.0

        # Optional hard timeout for the entire batch.
        if timeout_seconds > 0 and elapsed >= timeout_seconds:
            print()
            print(
                f"Hard Glide timeout reached after {elapsed:.0f} s; "
                f"not waiting for {len(pending)} remaining jobs."
            )
            timed_out.extend(pending)
            pending = []
            break

        # Start the straggler/tail timer once enough jobs are terminal.
        if (
            tail_started_at is None
            and fraction >= completion_fraction
        ):
            tail_started_at = now
            print()
            print("Tail phase started")
            print(
                f"  terminal  : {terminal}/{total} "
                f"({fraction:.1%})"
            )
            print(f"  completed : {len(completed)}")
            print(f"  failed    : {len(failed)}")
            print(f"  remaining : {len(pending)}")
            print(f"  timeout   : {tail_timeout} s")

        if tail_started_at is not None:
            tail_elapsed = now - tail_started_at

            if tail_timeout >= 0 and tail_elapsed >= tail_timeout:
                print()
                print(
                    f"Tail timeout reached after {tail_elapsed:.0f} s; "
                    f"continuing without {len(pending)} straggler jobs."
                )

                for job in pending:
                    print(
                        f"  timed out reference {job['reference_id']} "
                        f"({job['input_count']} compounds)"
                    )

                timed_out.extend(pending)
                pending = []
                break

            remaining_tail = max(0.0, tail_timeout - tail_elapsed)
            print(
                f"Waiting for {len(pending)} Glide jobs "
                f"({len(completed)} completed, {len(failed)} failed, "
                f"tail {remaining_tail:.0f}s remaining)..."
            )
        else:
            print(
                f"Waiting for {len(pending)} Glide jobs "
                f"({len(completed)} completed, {len(failed)} failed)..."
            )

        time.sleep(poll_interval)

    return completed, failed, timed_out


def write_timed_out_report(timed_out_jobs, output_file):
    """Record straggler jobs that the driver stopped waiting for."""
    with output_file.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow([
            "reference_id",
            "reference_name",
            "input_count",
            "group_dir",
            "expected_output",
            "log_file",
        ])

        for job in timed_out_jobs:
            writer.writerow([
                job["reference_id"],
                job.get("reference_name", ""),
                job.get("input_count", ""),
                job["group_dir"],
                job["output_file"],
                job["log_file"],
            ])


def create_score_extractor(root_dir, attraction_point=None, *, core_validation=False):
    from graft.glide_pose_selection import validate_point
    point = validate_point(attraction_point)
    script_file = root_dir / "_extract_glide_scores.py"
    source = Path(__file__).with_name('glide_pose_selection.py').read_text()
    script_file.write_text('ATTRACTION_POINT = '+repr(point)+'\nREQUIRE_CORE_VALIDATION = '+repr(core_validation)+'\n'+source, encoding='utf-8')
    return script_file


def create_best_pose_merger(root_dir):
    script_file = (
        root_dir
        / "_merge_best_poses.py"
    )

    script = r'''
import sys
from schrodinger import structure

if len(sys.argv) < 3:
    raise SystemExit(
        "Usage: _merge_best_poses.py "
        "<output.maegz> <input1.maegz> [input2.maegz ...]"
    )

output_file = sys.argv[1]
input_files = sys.argv[2:]
count = 0

with structure.StructureWriter(output_file) as writer:
    for input_file in input_files:
        for st in structure.StructureReader(input_file):
            writer.append(st)
            count += 1

print(f"Merged best poses: {count}")
'''

    script_file.write_text(
        script.strip() + "\n",
        encoding="utf-8",
    )

    return script_file


def extract_scores_and_best_poses(schrodinger, extractor, pose_file, group_dir):
    from graft.stages.glide_io import extract_scores_and_best_poses as implementation
    return implementation(schrodinger, extractor, pose_file, group_dir, _legacy=_compatibility_core)


def merge_best_pose_files(schrodinger, merger_script, input_files, output_file, cwd):
    from graft.stages.glide_io import merge_best_pose_files as implementation
    return implementation(schrodinger, merger_script, input_files, output_file, cwd, _legacy=_compatibility_core)


def update_scores(score_file, db_path):
    from graft.stages.glide_io import update_scores as implementation
    return implementation(score_file, db_path, _legacy=_compatibility_core)


def run_reference_guided_docking(iteration, args, glide_root):
    print()
    print("=" * 70)
    print("REFERENCE-GUIDED MCS CORE DOCKING")
    print("=" * 70)

    # 1. Assign nearest iteration=0 reference to every undocked compound.
    assign_reference_compounds(iteration, args)

    groups = get_reference_groups(iteration, args.db_path)

    print()
    print(f"Reference groups : {len(groups)}")

    if not groups:
        return 0

    # 2. Run LigPrep exactly once for all undocked compounds.
    all_compounds = []
    for reference_id, compounds in sorted(groups.items()):
        for compound_id, name, smiles, similarity in compounds:
            all_compounds.append(
                (compound_id, name, smiles, reference_id, similarity)
            )

    print(f"Undocked compounds: {len(all_compounds)}")
    print()
    print("Running one LigPrep job for all undocked compounds")
    print("-" * 70)

    all_input = write_all_ligprep_input(
        all_compounds,
        glide_root,
    )

    ligprep = run_ligprep_once(
        schrodinger=args.schrodinger,
        input_file=all_input,
        glide_root=glide_root,
        host=getattr(args, "ligprep_host", args.host),
        ph=args.ligprep_ph,
        pht=args.ligprep_pht,
        max_states=args.ligprep_max_states,
        max_stereo=args.ligprep_max_stereo,
        ring_confs=args.ligprep_ring_confs,
        cpus=getattr(args, "ligprep_cpus", None),
    )

    # 3. Split prepared states by their pre-assigned reference id.
    print()
    print("Splitting prepared ligands by reference")
    print("-" * 70)

    group_ligand_files = split_ligprep_by_reference(
        schrodinger=args.schrodinger,
        ligprep_file=ligprep,
        groups=groups,
        glide_root=glide_root,
    )

    reference_extractor = create_reference_extractor(glide_root)
    from graft.database import freeze_glide_pose_policy
    from graft.glide_pose_selection import CONTACT_POSES_PER_LIG
    pose_point = freeze_glide_pose_policy(args.db_path, iteration, getattr(args, 'attraction_point', None))
    score_extractor = create_score_extractor(glide_root, attraction_point=pose_point)
    best_pose_merger = create_best_pose_merger(glide_root)
    core_atom_matcher = create_core_atom_matcher(glide_root)

    # 4. Prepare and submit ALL reference-group Glide jobs first.
    jobs = []

    print()
    print("Submitting all reference-group Glide jobs")
    print("-" * 70)

    for reference_id, compounds in sorted(groups.items()):
        ligand_file = group_ligand_files.get(reference_id)

        if ligand_file is None:
            print(f"Skipping reference {reference_id}: no prepared ligands.")
            continue

        reference_name = get_reference_name(reference_id, args.db_path)
        group_dir = glide_root / f"ref_{reference_id}"
        group_dir.mkdir(parents=True, exist_ok=True)

        reference_file = group_dir / "_reference.maegz"

        similarities = [
            x[3]
            for x in compounds
            if x[3] is not None
        ]

        print()
        print(
            f"Reference {reference_id} ({reference_name}) : "
            f"{len(compounds)} compounds"
        )

        if similarities:
            print(
                f"  similarity range: "
                f"{min(similarities):.3f} - {max(similarities):.3f}"
            )

        # The temporary reference must remain until this async job is finished.
        extract_reference_pose(
            schrodinger=args.schrodinger,
            extractor=reference_extractor,
            reference_sdf=args.reference_poses,
            reference_name=reference_name,
            output_file=reference_file,
            cwd=group_dir,
        )

        core_smarts = None
        core_atoms = None

        if args.mcs_smarts is not None:
            core_smarts = args.mcs_smarts
            core_atoms = get_core_atoms_from_reference(
                schrodinger=args.schrodinger,
                matcher_script=core_atom_matcher,
                reference_file=reference_file,
                mcs_smarts=args.mcs_smarts,
                cwd=group_dir,
            )
            print(f"  known MCS core atoms: {core_atoms}")

        glide_input = write_constrained_glide_input(
            group_dir=group_dir,
            grid_file=args.grid,
            ligand_file=ligand_file,
            reference_file=reference_file,
            core_smarts=core_smarts,
            core_atoms=core_atoms,
            poses_per_lig=CONTACT_POSES_PER_LIG if pose_point is not None else 1,
        )

        job = submit_glide(
            schrodinger=args.schrodinger,
            glide_input=glide_input,
            group_dir=group_dir,
            host=getattr(args, "glide_host", args.host),
            cpus=getattr(args, "glide_cpus", None),
        )

        job.update(
            {
                "reference_id": reference_id,
                "reference_name": reference_name,
                "reference_file": reference_file,
                "input_count": len(compounds),
            }
        )

        jobs.append(job)

    if not jobs:
        print("No Glide jobs were submitted.")
        return 0

    print()
    print(f"Submitted Glide jobs: {len(jobs)}")

    # 5. Wait only now, after every group has been submitted to JobServer/SLURM.
    completed_jobs, failed_jobs, timed_out_jobs = wait_for_glide_jobs(
        jobs=jobs,
        poll_interval=args.poll_interval,
        completion_fraction=args.completion_fraction,
        tail_timeout=args.tail_timeout,
        timeout_seconds=args.glide_timeout,
    )

    if timed_out_jobs:
        timeout_report = glide_root / "timed_out_groups.tsv"
        write_timed_out_report(
            timed_out_jobs,
            timeout_report,
        )
        print()
        print(f"Timed-out groups report: {timeout_report}")

    # 6. Extract all scores and update SQLite.
    total_updated = 0
    group_best_pose_files = []

    print()
    print("Collecting docking scores and best poses")
    print("-" * 70)

    for job in completed_jobs:
        try:
            score_file, group_best_pose_file = extract_scores_and_best_poses(
                schrodinger=args.schrodinger,
                extractor=score_extractor,
                pose_file=job["output_file"],
                group_dir=job["group_dir"],
            )

            group_best_pose_files.append(
                group_best_pose_file
            )

            updated = update_scores(score_file, args.db_path)
            total_updated += updated

            print(
                f"Reference {job['reference_id']} : "
                f"input={job['input_count']}, updated={updated}, "
                f"failed/no-pose={job['input_count'] - updated}"
            )
        finally:
            ref_file = job["reference_file"]
            if ref_file.exists():
                ref_file.unlink()

    # Failed jobs are terminal, so their temporary reference files can be
    # removed.  Timed-out jobs may still be running under JobServer/SLURM;
    # deliberately keep their reference files in place.
    for job in failed_jobs:
        ref_file = job["reference_file"]
        if ref_file.exists():
            ref_file.unlink()

    # Merge one minimum-score pose per compound from all completed
    # reference groups into a single iteration-level Maestro file.
    merged_best_poses = None

    if group_best_pose_files:
        merged_best_poses = merge_best_pose_files(
            schrodinger=args.schrodinger,
            merger_script=best_pose_merger,
            input_files=group_best_pose_files,
            output_file=glide_root / "best_poses.maegz",
            cwd=glide_root,
        )

        if merged_best_poses is not None:
            print()
            print(
                f"Best poses          : {merged_best_poses}"
            )

    print()
    print(f"Completed Glide jobs : {len(completed_jobs)}")
    print(f"Failed Glide jobs    : {len(failed_jobs)}")
    print(f"Timed-out jobs       : {len(timed_out_jobs)}")
    print(f"Total scores updated : {total_updated}")

    return total_updated



# ============================================================
# PRIME_GBSA (Prime) rescoring
# ============================================================

def select_iteration_docking_top(
    iteration,
    limit_count,
    db_path,
):
    from graft import database as _database_queries
    with db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_docking_top_rows(cur, (
                    iteration,
                    limit_count,
                ))

            return cur.fetchall()


def create_grid_receptor_extractor(root_dir):
    script_file = (
        root_dir
        / "_extract_receptor_from_grid.py"
    )

    script = r"""
import sys
import tempfile
import zipfile
from pathlib import Path
from schrodinger import structure

if len(sys.argv) != 3:
    raise SystemExit(
        "Usage: _extract_receptor_from_grid.py <grid.zip> <receptor.maegz>"
    )

grid_file = Path(sys.argv[1]).resolve()
output_file = Path(sys.argv[2]).resolve()

best = None
best_atoms = -1

with tempfile.TemporaryDirectory(
    prefix="prime_gbsa_grid_"
) as tmp:
    tmpdir = Path(tmp)

    with zipfile.ZipFile(
        grid_file,
        "r",
    ) as zf:
        zf.extractall(
            tmpdir
        )

    candidates = []

    for path in tmpdir.rglob("*"):
        name = path.name.lower()

        if (
            name.endswith(".mae")
            or name.endswith(".maegz")
            or name.endswith(".mae.gz")
        ):
            candidates.append(
                path
            )

    for path in candidates:
        try:
            for st in structure.StructureReader(
                str(path)
            ):
                natoms = st.atom_total

                if natoms > best_atoms:
                    best = st.copy()
                    best_atoms = natoms
        except Exception:
            continue

if best is None:
    raise SystemExit(
        "Unable to find a readable receptor Maestro structure "
        "inside the Glide grid archive."
    )

writer = structure.StructureWriter(
    str(output_file)
)

writer.append(
    best
)

writer.close()

print(
    f"Extracted receptor with {best_atoms} atoms: {output_file}"
)
"""

    script_file.write_text(
        script.strip() + "\n",
        encoding="utf-8",
    )

    return script_file


def create_prime_gbsa_pv_builder(root_dir):
    script_file = (
        root_dir
        / "_build_prime_gbsa_pv.py"
    )

    script = r"""
import re
import json
import sys
from pathlib import Path
from schrodinger import structure

if len(sys.argv) not in (5, 6):
    raise SystemExit(
        "Usage: _build_prime_gbsa_pv.py "
        "<receptor.maegz> <best_poses.maegz> "
        "<ids.txt> <output.maegz>"
    )

receptor_file = Path(sys.argv[1])
poses_file = Path(sys.argv[2])
ids_file = Path(sys.argv[3])
output_file = Path(sys.argv[4])
reference_ids = json.loads(Path(sys.argv[5]).read_text()) if len(sys.argv) == 6 else None

wanted = {
    int(line.strip())
    for line in ids_file.read_text(
        encoding="utf-8"
    ).splitlines()
    if line.strip()
}

pattern = re.compile(
    r"CMPID_(\d+)"
)

receptor = next(
    iter(
        structure.StructureReader(
            str(receptor_file)
        )
    )
)

writer = structure.StructureWriter(
    str(output_file)
)

writer.append(
    receptor
)

written = 0

for index, st in enumerate(structure.StructureReader(str(poses_file)), start=1):
    match = pattern.search(
        st.title or ""
    )

    if reference_ids is not None:
        # Match original reference titles; only the calculation input is renamed.
        name = (st.title or '').strip() or f'REF_{index:04d}'
        compound_id = reference_ids.get(name)
    else:
        compound_id = int(match.group(1)) if match else None

    if compound_id not in wanted:
        continue

    if reference_ids is not None:
        st.title = f'CMPID_{compound_id}'
    st.property[
        "i_user_compound_id"
    ] = compound_id

    writer.append(
        st
    )

    written += 1

writer.close()

if written == 0:
    raise SystemExit(
        "No requested ligand poses were found in best_poses.maegz"
    )

print(
    f"MMGBSA PV ligands written: {written}"
)
"""

    script_file.write_text(
        script.strip() + "\n",
        encoding="utf-8",
    )

    return script_file


def create_prime_gbsa_score_extractor(root_dir):
    script_file = (
        root_dir
        / "_extract_prime_gbsa_scores.py"
    )

    script = r"""
import csv
import re
import sys
from pathlib import Path
from schrodinger import structure

if len(sys.argv) != 3:
    raise SystemExit(
        "Usage: _extract_prime_gbsa_scores.py "
        "<prime_gbsa-out.maegz> <scores.tsv>"
    )

input_file = Path(sys.argv[1])
output_file = Path(sys.argv[2])

pattern = re.compile(
    r"CMPID_(\d+)"
)

scores = {}

for st in structure.StructureReader(
    str(input_file)
):
    match = pattern.search(
        st.title or ""
    )

    if not match:
        continue

    compound_id = int(
        match.group(1)
    )

    score = None

    preferred = [
        "r_psp_MMGBSA_dG_Bind",
        "r_psp_MMGBSA_dG_Bind(NS)",
    ]

    for key in preferred:
        if key in st.property:
            try:
                score = float(
                    st.property[key]
                )
                break
            except Exception:
                pass

    if score is None:
        for key, value in st.property.items():
            normalized = key.lower().replace(
                " ",
                "_",
            )

            if (
                "mmgbsa" in normalized
                and "dg_bind" in normalized
                and "(ns)" not in normalized
            ):
                try:
                    score = float(
                        value
                    )
                    break
                except Exception:
                    pass

    if score is None:
        continue

    previous = scores.get(
        compound_id
    )

    if (
        previous is None
        or score < previous
    ):
        scores[compound_id] = score

with output_file.open(
    "w",
    encoding="utf-8",
    newline="",
) as f:
    writer = csv.writer(
        f,
        delimiter="\t",
    )

    writer.writerow(
        [
            "id",
            "prime_gbsa_score",
        ]
    )

    for compound_id in sorted(
        scores
    ):
        writer.writerow(
            [
                compound_id,
                scores[compound_id],
            ]
        )

print(
    f"MMGBSA scores extracted: {len(scores)}"
)
"""

    script_file.write_text(
        script.strip() + "\n",
        encoding="utf-8",
    )

    return script_file


def update_prime_gbsa_scores(
    score_file,
    db_path,
    allowed_ids=None,
):
    from graft import database as _database_queries
    rows = []

    with score_file.open(
        "r",
        encoding="utf-8",
        newline="",
    ) as f:
        reader = csv.DictReader(
            f,
            delimiter="\t",
        )

        for row in reader:
            rows.append(
                (
                    float(
                        row["prime_gbsa_score"]
                    ),
                    int(
                        row["id"]
                    ),
                )
            )

    if not rows:
        return 0

    if allowed_ids is not None:
        unexpected = {compound_id for _, compound_id in rows} - set(allowed_ids)
        if unexpected:
            raise ValueError(f"prime_gbsa returned unsubmitted compound IDs: {sorted(unexpected)}")
    if any(not math.isfinite(score) for score, _ in rows):
        raise ValueError("prime_gbsa returned a non-finite score")

    with db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_store_prime_scores(cur, rows)
            updated = cur.rowcount

    return updated


def _prime_reference_rows(args):
    from graft import database as _database_queries
    with open_sqlite(args.db_path) as conn:
        top_rows = _database_queries._legacy_prime_reference_rows(conn).fetchall()
    return top_rows


def _prime_scored_ids(args, top_ids, placeholders):
    from graft import database as _database_queries
    with open_sqlite(args.db_path) as _conn:
        done_ids = {
            row[0]
            for row in _database_queries._legacy_existing_prime_ids(_conn, top_ids, placeholders=placeholders)
        }
    return done_ids


def _prime_elite_rows(iteration, args):
    from graft import database as _database_queries
    with db_connect(args.db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_prime_elite_rows(cur, (
                    iteration,
                    args.prime_gbsa_elite_count,
                ))

            prime_gbsa_elites = cur.fetchall()
    return prime_gbsa_elites


def _prepare_prime_gbsa_input_files(
    iteration: int, args, prime_gbsa_dir: Path, best_poses: Path, top_rows,
) -> None:
    """Build new-batch inputs after the caller verifies retirement of saved work."""
    import sys
    from graft.stages import prime_gbsa_flow
    return prime_gbsa_flow._prepare_prime_gbsa_input_files(
        iteration, args, prime_gbsa_dir, best_poses, top_rows, _legacy=sys.modules[__name__],
    )


def _recover_prime_gbsa_work(
    iteration, args, prime_gbsa_dir, active, *,
    submit_or_poll, job_file, persist_atomtyping_failures,
):
    """Recover saved work using dependencies captured before loading its record."""
    import sys
    from graft.stages import prime_gbsa_flow
    return prime_gbsa_flow._recover_prime_gbsa_work(
        iteration, args, prime_gbsa_dir, active,
        submit_or_poll=submit_or_poll, job_file=job_file,
        persist_atomtyping_failures=persist_atomtyping_failures, _legacy=sys.modules[__name__],
    )


def run_iteration_prime_gbsa(
    iteration,
    args,
    iteration_dir,
    glide_dir,
    compound_ids=None,
):
    """Compatibility entry point for the Prime stage implementation."""
    import sys
    from graft.stages import prime_gbsa_flow
    return prime_gbsa_flow.run_iteration_prime_gbsa(
        iteration, args, iteration_dir, glide_dir, compound_ids, _legacy=sys.modules[__name__],
    )


def finish_iteration_prime_gbsa(iteration, args, prime_gbsa_dir, compound_ids):
    """Compatibility entry point for the Prime stage implementation."""
    import sys
    from graft.stages import prime_gbsa_flow
    return prime_gbsa_flow.finish_iteration_prime_gbsa(
        iteration, args, prime_gbsa_dir, compound_ids, _legacy=sys.modules[__name__],
    )


def print_iteration_statistics(
    iteration,
    db_path,
):
    from graft import database as _database_queries
    with db_connect(db_path) as conn:
        with conn.cursor() as cur:
            _database_queries._legacy_iteration_statistics(cur, (iteration,))

            (
                total,
                docked,
                prime_gbsa_count,
                dock_min,
                dock_mean,
                dock_max,
                prime_gbsa_min,
                prime_gbsa_mean,
                prime_gbsa_max,
                sim_min,
                sim_mean,
                sim_max,
            ) = cur.fetchone()

    print()
    print(
        f"Iteration {iteration} statistics"
    )
    print("-" * 40)
    print(
        f"Compounds           : {total}"
    )
    print(
        f"Docked              : {docked}"
    )
    print(
        f"prime_gbsa evaluated   : {prime_gbsa_count}"
    )
    print(
        f"Best docking score  : {dock_min}"
    )
    print(
        f"Mean docking score  : {dock_mean}"
    )
    print(
        f"Worst docking score : {dock_max}"
    )
    print(
        f"Best GBSA score     : {prime_gbsa_min}"
    )
    print(
        f"Mean GBSA score     : {prime_gbsa_mean}"
    )
    print(
        f"Worst GBSA score    : {prime_gbsa_max}"
    )
    print(
        f"Similarity min      : {sim_min}"
    )
    print(
        f"Similarity mean     : {sim_mean}"
    )
    print(
        f"Similarity max      : {sim_max}"
    )




def run_iteration(
    iteration,
    args,
):
    print()
    print("=" * 70)
    print(
        f"ITERATION {iteration}"
    )
    print("=" * 70)

    iteration_dir = iteration_directory(args.output, iteration)
    reinvent_dir = stage_in_iteration(iteration_dir, 'reinvent')
    glide_dir = stage_in_iteration(iteration_dir, 'glide')

    reinvent_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    glide_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    total, docked = get_iteration_counts(iteration, args.db_path)

    if total == 0:
        print()
        print("Running REINVENT4 LibInvent scaffold decoration")
        print("-" * 70)
        print(f"Original prior      : {args.libinvent_prior}")
        print(f"LibInvent scaffold  : {args.libinvent_scaffold_file}")
        print(f"Sample size         : {args.sample_size}")

        model_for_sampling = args.libinvent_prior

        if iteration >= 2:
            elites = select_global_elites(
                target_iteration=iteration,
                best_count=args.prime_gbsa_elite_count,
                db_path=args.db_path,
            )

            print()
            print("Global prime_gbsa elite selection")
            print("-" * 70)
            print(f"Requested           : {args.prime_gbsa_elite_count}")
            print(f"Selected total      : {len(elites)}")

            if elites:
                prime_gbsa_scores = [
                    row[5]
                    for row in elites
                    if row[5] is not None
                ]

                if prime_gbsa_scores:
                    print(
                        f"Best GBSA score     : {min(prime_gbsa_scores)}"
                    )
                    print(
                        f"Worst selected GBSA : {max(prime_gbsa_scores)}"
                    )

            (
                elite_metadata,
                elite_train,
                elite_valid,
                usable_elites,
            ) = write_elite_libinvent_training_files(
                elites=elites,
                scaffold_smiles=args.libinvent_scaffold_smiles,
                run_dir=reinvent_dir,
                prior_file=args.libinvent_prior,
            )

            if usable_elites >= 2:
                print()
                print("Fine-tuning ORIGINAL LibInvent prior on global elites")
                print("-" * 70)
                print(f"TL epochs           : {args.elite_tl_epochs}")

                model_for_sampling = run_libinvent_elite_transfer_learning(
                    run_dir=reinvent_dir,
                    prior_file=args.libinvent_prior,
                    train_file=elite_train,
                    valid_file=elite_valid,
                    epochs=args.elite_tl_epochs,
                )
            else:
                print(
                    "WARNING: fewer than two usable elite LibInvent pairs; "
                    "sampling from the original prior for this iteration."
                )

        print()
        print(f"Sampling model      : {model_for_sampling}")

        generated_file = run_libinvent_sampling(
            run_dir=reinvent_dir,
            libinvent_prior=model_for_sampling,
            scaffold_file=args.libinvent_scaffold_file,
            sample_size=args.sample_size,
        )

        inserted = insert_generated(
            csv_file=generated_file,
            iteration=iteration,
            target_count=args.target_count,
            db_path=args.db_path,
        )

        if inserted == 0:
            raise RuntimeError(
                "No novel LibInvent molecules were inserted."
            )

    else:
        print(
            f"iteration {iteration} already "
            f"contains {total} compounds."
        )
        print(
            f"Docked: {docked}/{total}"
        )

    updated = run_reference_guided_docking(
        iteration=iteration,
        args=args,
        glide_root=glide_dir,
    )

    print()
    print(
        f"Docking scores updated : "
        f"{updated}"
    )

    prime_gbsa_updated = run_iteration_prime_gbsa(
        iteration=iteration,
        args=args,
        iteration_dir=iteration_dir,
        glide_dir=glide_dir,
    )

    print()
    print(
        f"prime_gbsa scores updated : "
        f"{prime_gbsa_updated}"
    )

    print_iteration_statistics(iteration, args.db_path)



# ============================================================
# Modular-stage runtime helpers
# ============================================================

def configure_project(project_toml, schrodinger=None, *, elite_mcs=None):
    """Load TOML, initialize/migrate SQLite, and prepare common scaffold."""
    cfg = load_project_toml(project_toml)
    if elite_mcs is not None:
        from graft.config import elite_mcs as validate_elite_mcs
        cfg['elite_mcs_smarts'] = validate_elite_mcs({'elite-mcs': elite_mcs})
    from graft.stages._logging import set_log_level
    set_log_level(cfg['log_level'])
    sch = Path(
        schrodinger
        or cfg.get("submission_schrodinger")
        or os.environ.get("SCHRODINGER", "/home1/schrodinger/default")
    ).expanduser().resolve()

    args = SimpleNamespace(**cfg)
    args.schrodinger = sch
    args.grid = cfg["grid"]
    args.reference_poses = cfg["reference_poses"]
    args.mcs_smarts = cfg["mcs_smarts"]
    args.initial_mcs_smarts = args.mcs_smarts
    args.iteration_mcs = True
    args.automatic_mcs = args.mcs_smarts is None
    args.output = cfg["output"]
    if getattr(args, 'generation_method', None) == 'crem' and getattr(args, 'elite_mcs_smarts', None) is not None:
        raise ValueError('CReM pipeline uses a fixed reference-mcs; omit --elite-mcs')
    if getattr(args, 'generation_method', None) == 'crem' and (args.output / 'combichem3d.sqlite').exists():
        raise RuntimeError('Use a separate pipeline out-dir; existing standalone CReM results are retained')
    args.libinvent_prior = cfg["libinvent_prior"]
    args.poll_interval = int(cfg.get("poll_interval", 30)) if isinstance(cfg, dict) else 30
    args.completion_fraction = float(cfg.get("completion_fraction", 0.95)) if isinstance(cfg, dict) else 0.95
    args.tail_timeout = int(cfg.get("tail_timeout", 300))
    args.glide_timeout = 0
    args.mcs_timeout = cfg.get('mcs_timeout', 60)
    args.attachment_query_indices = None
    args.mcs_energy_field = "auto"
    args.top_fraction = 0.10

    from graft.config import set_schrodinger_license_servers
    set_schrodinger_license_servers(cfg.get('schrodinger_license_servers'))
    from graft.project import initialize_project
    initialize_project(args)

    # Initial docking core and iteration-specific generation scaffolds are
    # prepared in stage workers, not by the supervisor or status commands.
    return args


def state_counts(iteration, db_path):
    from graft.database import state_counts as _implementation
    return _implementation(iteration, db_path)



def list_iteration_compounds(iteration, db_path, where="1=1"):
    from graft.database import list_iteration_compounds as _implementation
    return _implementation(iteration, db_path, where)
