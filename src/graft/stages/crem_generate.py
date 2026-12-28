"""One CReM expansion per scored iteration, with frozen pose/ancestry constraints."""
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
from types import SimpleNamespace

from rdkit import Chem

from graft import database
from graft.config import combichem_3d_settings
from graft.paths import stage_directory
from graft.states import GrowthTaskState as Growth
from graft.stages._logging import work_started
from graft.stages.generate import prepare_workspace
from graft.chemistry.combichem3d import frames, history as provenance
from graft.chemistry.combichem3d.crem_growth import validate_database
from graft.chemistry.combichem3d.inputs import materialize_native_inputs
from graft.chemistry.combichem3d.logging_utils import configure
from graft.stages import combichem_3d as growth


def settings(args, iteration, folder):
    cfg = combichem_3d_settings(args.toml_file)
    if cfg['generation-backend'] != 'crem':
        raise ValueError('Set [combichem-3d].generation-backend="crem"')
    if cfg.get('execution-host'):
        raise ValueError('Integrated CReM keeps coordination local; use local processes or execution-backend="slurm"')
    # Rebase all generated caches before native extraction. Never touch standalone output.
    cfg.update({'out-dir':str(folder), 'history':str(folder/'input-cache/history.json'),
                'history-source':'pipeline', 'reference-smiles':str(folder/'input-cache/references.smi'),
                'reference-source-db':str(args.db_path), 'schrodinger':str(args.schrodinger),
                'generation-backend':'crem', 'growth-mode':'fixed-frame', 'filters':{},
                'prune-intermediates':False, 'max-iteration':iteration, 'stop-mode':'target',
                'target-count':args.target_count, 'pipeline-generation':True})
    from graft.config import CREM_CANDIDATE_SELECTION
    cfg['crem-selection'] = dict(CREM_CANDIDATE_SELECTION)
    return cfg


# Prior scientific fingerprints used a hash of this coordinator module. The
# previous hash permits recovery after adding the optional calculator route.
_PRE_SECOND_SERVER_SOURCE = 'b058998474bfa4511484cb944a88cf440f8138ebb4fd214f8e78afd6194de00f'


def _fingerprint(cfg, parents, *, previous_source=False):
    from graft._growth_source import compatible_output_digest

    operational = {'config-path','out-dir','history','reference-smiles','reference-source-db',
                   'max-seconds','processes','batch-size','result-buffer-size','result-buffer-seconds',
                   'grace-seconds','log-level','log-interval','log-structures'}
    frozen = {k:v for k,v in cfg.items() if k not in operational}
    frozen['files'] = {key:growth.file_sha256(cfg[key]) for key in ('parents','receptor','crem-db')}
    wal = Path(cfg['crem-db']+'-wal')
    frozen['crem-wal'] = growth.file_sha256(wal) if wal.exists() and wal.stat().st_size else None
    source = Path(growth.__file__).resolve().parents[1]/'chemistry/combichem3d'
    frozen['implementation'] = {p.name:compatible_output_digest(growth.file_sha256(p))
                                for p in sorted(source.glob('*.py'))}
    for name in ('fingerprints.py', 'property_values.py'):
        frozen['implementation']['chemistry/'+name] = growth.file_sha256(source.parent/name)
    for filename in ('crem_generate.py','crem_parent_pose.py','crem_selection.py','combichem_3d.py','combichem_product.py','combichem_buffer.py'):
        frozen['implementation'][filename] = compatible_output_digest(
            growth.file_sha256(Path(__file__).with_name(filename)))
    if cfg.get('execution-backend')=='slurm':
        for filename in ('combichem_slurm.py','combichem_slurm_control.py','combichem_slurm_pool.py',
                         'combichem_slurm_worker.py','combichem_compute.py','combichem_distributed.py'):
            frozen['implementation'][filename] = compatible_output_digest(
                growth.file_sha256(Path(__file__).with_name(filename)))
        frozen['files']['remote-env-script'] = growth.file_sha256(cfg['remote-env-script'])
    if previous_source:
        frozen['implementation']['crem_generate.py'] = _PRE_SECOND_SERVER_SOURCE
    return hashlib.sha256(json.dumps(dict(settings=frozen,parents=parents),sort_keys=True).encode()).hexdigest()


def _ready(args, iteration):
    from graft.completion import reference_work_pending, external_completion_reason
    if reference_work_pending(args):
        return 'iteration 0 calculations are incomplete'
    for previous in range(1, iteration):
        reason = database.generation_completion_reason(args, previous, 0)
        if reason:
            return f'iteration {previous}: {reason}'
        for stage in ('ligprep','glide','amber-gbsa','prime_gbsa'):
            reason = external_completion_reason(args, previous, stage)
            if reason:
                return f'iteration {previous}: {reason}'
        for worker in ('amber_gbsa','prime_gbsa','md_gbsa','fep'):
            if database.stage_is_running(args.db_path, worker):
                return f'{worker} worker is still running'
        if (getattr(args, 'md_gbsa_enabled', False)
                or database.md_gbsa_selection(args.db_path, previous) is not None):
            reason = database.md_gbsa_completion_reason(args.db_path, previous)
            if reason:
                return f'iteration {previous}: {reason}'
    return None


def run_stage(args, requested_iteration):
    if requested_iteration is None:
        from graft.completion import choose_iteration
        iteration = choose_iteration(args)
    else:
        iteration = requested_iteration
    if iteration is None:
        print('All configured iterations are complete.')
        return
    if not 1 <= iteration <= args.max_iteration:
        raise ValueError('CReM generation requires a configured iteration >= 1')
    saved = database.crem_generation(args.db_path, iteration)
    deleted = database.iteration_was_deleted(args.db_path, iteration)
    if saved and saved['state'] == Growth.DONE and not deleted:
        database.validate_generation_population(args.db_path, iteration, args.target_count)
        from graft.stages.crem_elites import export_elites
        export_elites(args.output, iteration, saved['plan'])
        folder = stage_directory(args.output, iteration, 'reinvent')/'crem'
        db = folder/'combichem3d.sqlite'
        cleanup = folder/'combichem3d-cleanup.json'
        if cleanup.is_file():
            with database.stage_lock(db, 'combichem3d'):
                _retire_growth_database(args, iteration, db, cleanup, saved['plan']['fingerprint'])
        print(f'Iteration {iteration}: retaining completed CReM population ({saved["population_count"]} compounds).')
        return
    if saved is None and database.iteration_has_compounds(args.db_path, iteration):
        raise RuntimeError('Cannot convert an existing population to CReM; use a new project output')
    reason = _ready(args, iteration)
    if reason:
        print(f'Iteration {iteration}: CReM generation waiting: {reason}.')
        return
    if not prepare_workspace(args, iteration):
        return
    saved = database.crem_generation(args.db_path, iteration)
    folder = stage_directory(args.output, iteration, 'reinvent')/'crem'
    folder.mkdir(parents=True, exist_ok=True)
    cfg = settings(args, iteration, folder)
    configure(folder, cfg['log-level'])
    materialize_native_inputs(cfg)
    cfg['runtime-versions'] = growth.versions() | {'crem':validate_database(cfg)}
    refs = database.growth_project_references(args.db_path)
    Path(cfg['reference-smiles']).parent.mkdir(parents=True, exist_ok=True)
    Path(cfg['reference-smiles']).write_text(''.join(f'{s}\tCMPID_{cid}\n' for cid,s in refs))
    if saved:
        parents = saved['plan']['parents']
        score_source = saved['plan']['score_source']
    elif iteration == 1:
        mol, history = frames.initial_frame(cfg['parents'], cfg['reference-mcs'], growth_mode='fixed-frame')
        history['lineage_id'] = hashlib.sha256(json.dumps(history,sort_keys=True).encode()).hexdigest()
        parents = [dict(smiles=provenance.canonical_smiles(mol),molblock=Chem.MolToMolBlock(mol),history=history)]
        score_source = 'reference'
    else:
        if database.crem_generation(args.db_path, iteration-1) is None:
            raise RuntimeError('Preceding iteration has no CReM provenance; use a new project output')
        score_source, parents = database.crem_parent_selection(args.db_path, iteration-1, args.elite_count)
        if not parents:
            raise RuntimeError('No finite scored elites with saved CReM provenance; generation stopped')
        parents=[dict(parent,history=frames.with_crem_depth_limits(parent['history'],cfg['reference-mcs']))
                 for parent in parents]
        from graft.stages.crem_parent_pose import bind_parents
        parents = bind_parents(args, iteration, folder, parents)
    fingerprint = _fingerprint(cfg, parents)
    if (saved and saved['plan']['fingerprint'] != fingerprint
            and saved['plan']['fingerprint'] == _fingerprint(cfg, parents, previous_source=True)):
        fingerprint = saved['plan']['fingerprint']
    protocol = (saved['plan']['protocol'] if saved else
                'crem_parent_docking_mcs_v1' if iteration > 1 else 'crem_pipeline_single_expansion_v1')
    plan = dict(protocol=protocol,target_count=args.target_count,
                elite_count=args.elite_count,score_source=score_source,parents=parents,fingerprint=fingerprint)
    plan['candidate_selection'] = cfg['crem-selection']
    from graft.stages import crem_second_server
    second = crem_second_server.configure(args, folder, saved) if cfg.get('execution-backend')=='slurm' else None
    database.freeze_crem_generation(args.db_path, iteration, plan)
    from graft.stages.crem_elites import export_elites
    export_elites(args.output, iteration, plan)
    _save_scaffold(args, iteration, cfg, parents)
    db = folder/'combichem3d.sqlite'
    cleanup = folder/'combichem3d-cleanup.json'
    work_started(f'Iteration {iteration}: CReM single expansion from {len(parents)} parent(s); '
                 f'ranking={score_source}; target={args.target_count} novel compounds before drug likeness.')
    with database.stage_lock(db,'combichem3d'):
        # SQLite coordination and durable journals are reused, but no inner cycle selection occurs.
        excluded = [s for _,s in database.project_smiles(args.db_path)]
        database.growth_initialize(db, cfg, fingerprint, parents,
                                  external_iteration=iteration,excluded_smiles=excluded)
        from graft.stages.combichem_slurm import allocation, atomic_save
        if cfg.get('execution-backend')=='slurm':
            # Read the durable initialization snapshot, not a changing project
            # DB, on every calculator. Nodes never open workflow SQLite files.
            snapshot=folder/'input-cache/excluded-smiles.json'
            atomic_save(snapshot,sorted(database.growth_excluded_smiles(db)))
            cfg.update({'excluded-smiles-path':str(snapshot),
                        'excluded-smiles-sha256':growth.file_sha256(snapshot)})
        flags=SimpleNamespace(export_only=False,debug=False,trace=False)
        with allocation(cfg,flags) as session:
            with crem_second_server.calculators(cfg, second):
                growth.supervise(cfg, db, iteration)
            info = database.growth_run_info(db)
            if info['stop_reason'] not in ('target_count','exhausted'):
                raise RuntimeError(f'CReM generation remains incomplete ({info["stop_reason"]}); saved work retained')
            if info['stop_reason']=='exhausted' and info['pending_plans']:
                raise RuntimeError('CReM has unfinished plans; saved work retained')
            if session is not None:
                session.result=info
        # Native allocation success is required before project population import.
        # Journal the exact source before import so a crash after commit can finish cleanup.
        info_stat = db.stat()
        atomic_save(cleanup, dict(fingerprint=fingerprint, device=info_stat.st_dev, inode=info_stat.st_ino))
        records = database.growth_pipeline_results(db, iteration)
        try:
            count = database.import_crem_results(args.db_path, iteration, records, info['stop_reason'])
        finally:
            records.close()
        _retire_growth_database(args, iteration, db, cleanup, fingerprint)
    print(f'Iteration {iteration}: CReM generation complete, {count}/{args.target_count} novel compounds; '
          f'reason={info["stop_reason"]}. Continuing with drug likeness.', flush=True)


def _retire_growth_database(args, iteration, db, cleanup, fingerprint):
    """Retire only the journaled work DB after project commit, under its stage lock."""
    database.validate_generation_population(args.db_path, iteration, args.target_count)
    sidecars = [db.with_name(db.name + suffix) for suffix in ('-wal', '-shm', '-journal')]
    try:
        expected = args.output.resolve() / db.relative_to(args.output)
        if db.resolve() != expected or cleanup.is_symlink():
            raise ValueError('CReM work directory or cleanup record is redirected')
        recorded = json.loads(cleanup.read_text())
        if db.exists():
            source = db.stat()
            if (not stat.S_ISREG(source.st_mode)
                    or recorded != dict(fingerprint=fingerprint, device=source.st_dev, inode=source.st_ino)):
                raise ValueError('CReM work database identity differs from its cleanup record')
            # Let SQLite recover any old WAL and release its own files on close.
            with database.growth_connection(db):
                pass
        if any(path.exists() or path.is_symlink() for path in sidecars):
            raise ValueError('SQLite still holds CReM work database sidecars')
        db.unlink(missing_ok=True)
        cleanup.unlink()
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f'Iteration {iteration}: CReM work database cleanup deferred: {exc}.', flush=True)
        return
    print(f'Iteration {iteration}: removed completed CReM work database {db}.', flush=True)


def _save_scaffold(args, iteration, cfg, parents):
    from graft.chemistry.scaffold import _publish
    query,_ = frames.frame_query(cfg['reference-mcs'])
    core = Chem.MolToSmarts(query)
    frame,_ = frames.initial_frame(cfg['parents'],cfg['reference-mcs'],growth_mode='fixed-frame')
    snapshot = dict(generation_method='crem',source='fixed_crem_frame',
                    source_ids=[p['compound_id'] for p in parents if 'compound_id' in p],
                    mcs_smarts=core,docking_mcs_smarts=core,
                    scaffold_smiles=provenance.canonical_smiles(frame))
    if all('docking_reference' in p for p in parents):
        snapshot.update(source='generation_parent_docking_mcs',
                        docking_references={str(p['compound_id']):p['docking_reference'] for p in parents})
    initial = database.iteration_scaffold(args.db_path,0,dict(snapshot,source='user_initial_mcs',source_ids=[]))
    saved = database.iteration_scaffold(args.db_path,iteration,snapshot)
    if initial['mcs_smarts'] != core or saved != snapshot:
        raise RuntimeError('Existing docking/scaffold snapshot conflicts with the fixed CReM frame; results retained')
    directory=stage_directory(args.output,iteration,'scaffold')
    _publish(directory/'docking_mcs.smarts',core+'\n')
    _publish(directory/'scaffold_info.json',json.dumps(snapshot,indent=2)+'\n')
