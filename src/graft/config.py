"""Project configuration API."""
from pathlib import Path
import math
import re
from types import SimpleNamespace
from typing import Any

from graft.paths import stage_directory
import tomllib


_project_license_servers = None
CREM_CANDIDATE_SELECTION = {
    'policy': 'balanced_2d_diverse_3d_v1',
    'pool_multiplier': 10,
    'fingerprint_radius': 2,
    'fingerprint_bits': 2048,
    'global_anchors': 256,
}
GLIDE_SLURM_MEMORY_MB = 2048
GLIDE_SLURM_MAX_JOBS = 192
GLIDE_LICENSE_RETRY_DELAY_SECONDS = 30
GLIDE_LICENSE_RETRY_CPUS = 1
GLIDE_SHARED_CPU_RESERVATION = 1  # NJOBS=1 is a serial native job (verified with 2026-1).
GLIDE_SHARED_TARGET_SECONDS = 300
GLIDE_SHARED_BATCH_MULTIPLIER = 2
GLIDE_SHARED_MIN_COMPOUNDS = 20
GLIDE_SHARED_QUERY_WORKERS = 4
GLIDE_SHARED_PLAN_WORKERS = 16
GLIDE_SHARED_PREPARE_WORKERS = 4
GLIDE_SHARED_ADMISSION_WAVE = 32
GLIDE_SHARED_POLL_SECONDS = 5


def validate_license_servers(value, source='schrodinger-license-servers'):
    """Preserve server order while rejecting empty entries and invalid values."""
    if value is None:
        return None
    if (not isinstance(value, str) or not value.strip() or any(char in value for char in '\0\r\n')
            or any(not item.strip() or re.search(r'\s', item.strip()) for item in value.split(';'))):
        raise ValueError(f'{source} must be a nonempty semicolon-separated server list')
    return ';'.join(item.strip() for item in value.split(';'))


def set_schrodinger_license_servers(value):
    """Set this worker process's project option, also visible to its I/O threads."""
    global _project_license_servers
    _project_license_servers = validate_license_servers(value)


def schrodinger_license_servers():
    """Resolve the optional Graft override without changing the parent env."""
    import os
    if os.environ.get('SCHRODINGER_LICENSE_SERVERS'):
        return validate_license_servers(os.environ['SCHRODINGER_LICENSE_SERVERS'],
                                        'SCHRODINGER_LICENSE_SERVERS')
    if os.environ.get('SCHROD_LICENSE'):
        return validate_license_servers(os.environ['SCHROD_LICENSE'], 'SCHROD_LICENSE')
    return _project_license_servers


def schrodinger_environment():
    """License settings for Graft children only; never change the caller's env."""
    import os
    env = dict(os.environ)
    servers = schrodinger_license_servers()
    if servers is not None:
        env['SCHRODINGER_LICENSE_SERVERS'] = servers
    return env


def _merge_combichem_project_keys(raw, section, base_output: Path):
    """Apply existing shared-key aliases and section overrides in their order."""
    aliases = {'receptor':('dock-grid','receptor','prime-gbsa-receptor','amber-receptor'),
               'parents':('reference-pose','parents','parent-pose','parent-poses'),
               'reference-smiles':('reference-smiles',), 'history':('history','parent-history')}
    # Section values override shared keys, without invoking legacy project
    # initialization or changing its live database/selections.
    merged = {key:raw[key] for key in ('sidechain-library','max-iteration','target-count','reference-mcs') if key in raw}
    for target,keys in aliases.items():
        for key in keys:
            if key in raw:
                merged[target]=raw[key]
                break
    if 'receptor' not in merged:
        merged['receptor']=str(stage_directory(base_output,0,'prime_gbsa')/'receptor.maegz')
    if 'parents' not in merged:
        parent_root = stage_directory(base_output,1,'glide')
        merged['parents']=str(parent_root/('best_poses.sdf' if (parent_root/'best_poses.sdf').is_file() else 'best_poses.maegz'))
    merged['out-dir']=str(base_output/'combichem-3d')
    merged.update(section)
    return merged


def _validate_combichem_values(cfg) -> None:
    """Validate numeric/filter values at the existing point before backend checks."""
    positive_ints = ('max-iteration', 'sidechains-per-site', 'conformers', 'optimization-iterations',
                     'minimum-valid-poses', 'target-count', 'processes', 'batch-size', 'result-buffer-size', 'embed-timeout', 'inferred-parent-iteration',
                     'sidechain-min-heavy-atoms', 'sidechain-max-heavy-atoms','elite-count','next-attachment-count','mcs-timeout')
    for key in (*positive_ints, 'torsion-trials', 'seed', 'maximum-receptor-clashes', 'maximum-internal-clashes', 'log-structures'):
        value = cfg[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < (1 if key in positive_ints else 0):
            raise ValueError(f'{key} must be an integer >= {1 if key in positive_ints else 0}')
    for key,minimum in (('crem-radius',1),('crem-min-freq',0)):
        value=cfg[key]
        if isinstance(value,bool) or not isinstance(value,int) or value<minimum:
            raise ValueError(f'{key} must be an integer >= {minimum}')
    if (cfg['execution-backend']!='slurm' and cfg['processes'] > 384) or cfg['seed'] > 2147483646:
        raise ValueError('processes must be <=384 and seed <=2147483646')
    for key in ('core-displacement', 'overlap-tolerance', 'one-four-scale', 'restraint-force', 'receptor-repulsion-strength', 'max-seconds', 'grace-seconds', 'log-interval', 'result-buffer-seconds'):
        value = cfg[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'{key} must be a finite nonnegative number')
    if cfg['max-seconds'] <= 0 or cfg['restraint-force'] <= 0 or not 0 < cfg['one-four-scale'] <= 1:
        raise ValueError('max-seconds/restraint-force must be positive and one-four-scale in (0,1]')
    if cfg['result-buffer-size'] > 256 or cfg['result-buffer-seconds'] <= 0:
        raise ValueError('result-buffer-size must be 1..256 and result-buffer-seconds must be positive')
    if cfg['log-interval'] <= 0 or cfg['log-level'] not in ('INFO','DEBUG','TRACE'):
        raise ValueError('log-interval must be positive and log-level must be INFO, DEBUG or TRACE')
    if cfg['log-structures']>20:
        raise ValueError('log-structures must be between 0 and 20')
    if cfg['next-attachment-count']>4:
        raise ValueError('next-attachment-count must be <=4')
    if cfg['elite-rank-by'] not in (None,'qed','similarity'):
        raise ValueError('elite-rank-by must be qed or similarity; external ranking requires an explicit imported-score protocol')
    if cfg['attachment-distance']!='bonds':
        raise ValueError('attachment-distance must be bonds (minimum shortest-path distance to previous attachment atoms)')
    if cfg['sidechain-min-heavy-atoms']>cfg['sidechain-max-heavy-atoms']:
        raise ValueError('sidechain-min-heavy-atoms must not exceed sidechain-max-heavy-atoms')
    for key in ('include-water', 'include-cofactors', 'include-hydrogens', 'prune-intermediates', 'infer-history', 'sidechain-include-h'):
        if not isinstance(cfg[key], bool):
            raise ValueError(f'{key} must be a boolean')
    for key, allowed in {'one-four-policy': ('exclude', 'include', 'scaled'),
                         'growth-mode': ('frame-cycles','frontier','fixed-frame'),
                         'sidechain-selection': ('random','ordered'),
                         'force-field': ('auto', 'MMFF', 'UFF'),
                         'core-constraint': ('fixed', 'restraint'), 'stop-mode': ('target', 'time','cycles')}.items():
        if cfg[key] not in allowed:
            raise ValueError(f'{key} must be one of {allowed}')
    properties = {'mw', 'clogp', 'tpsa', 'qed', 'similarity', 'hbd', 'hba', 'rotatable_bonds', 'heavy_atoms'}
    if not isinstance(cfg['filters'], dict) or set(cfg['filters']) - properties:
        raise ValueError('filters must contain only supported property ranges')
    for key, limits in cfg['filters'].items():
        if (not isinstance(limits, list) or len(limits) != 2
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in limits)
                or limits[0] > limits[1]):
            raise ValueError(f'filters.{key} must be [finite minimum, finite maximum]')
    if not isinstance(cfg['site-candidates'], dict) or any(
            not isinstance(v, list) or not v or any(not isinstance(x, str) for x in v)
            for v in cfg['site-candidates'].values()):
        raise ValueError('site-candidates must map atom UIDs to nonempty fragment SMILES lists')


_COMBICHEM_PATH_KEYS = (
    'receptor', 'parents', 'history', 'sidechain-library', 'reference-smiles', 'out-dir',
)


def _combichem_defaults(project_mode: bool) -> dict[str, Any]:
    """Build default settings for standalone or project-integrated 3D growth."""
    import os
    return {
        'max-iteration': 1, 'sidechains-per-site': 10, 'conformers': 8,
        'sidechain-min-heavy-atoms': 5, 'sidechain-max-heavy-atoms': 10,
        'sidechain-selection': 'random', 'sidechain-include-h': False,
        'torsion-trials': 8, 'optimization-iterations': 250, 'minimum-valid-poses': 1,
        'core-displacement': .05, 'overlap-tolerance': .4,
        'maximum-receptor-clashes': 0, 'maximum-internal-clashes': 0,
        'one-four-policy': 'exclude', 'one-four-scale': .8,
        'include-water': False, 'include-cofactors': True, 'include-hydrogens': False,
        'force-field': 'auto', 'core-constraint': 'fixed', 'restraint-force': 1000.,
        'receptor-repulsion-strength': 0.,
        'max-seconds': 1800., 'stop-mode': 'target', 'target-count': 10,
        'processes': min(16, os.cpu_count() or 1), 'seed': 20261025,
        'batch-size': 16, 'result-buffer-size': 16, 'result-buffer-seconds': 2., 'grace-seconds': 5., 'embed-timeout': 5,
        'prune-intermediates': False, 'filters': {}, 'site-candidates': {}, 'reference-mcs': None,
        'schrodinger': os.environ.get('SCHRODINGER', '/home1/schrodinger/default'),
        'schrodinger-license-servers': None,
        'infer-history': project_mode, 'inferred-parent-iteration': 1,
        'log-level': 'INFO', 'log-interval': 10.,
        'log-structures': 3,
        'growth-mode': 'frame-cycles', 'elite-count': 20, 'elite-rank-by': 'qed',
        'next-attachment-count': 3, 'attachment-distance': 'bonds', 'mcs-timeout': 60,
        'initial-attachment-max-cycles': {},
        'generation-backend': 'fragments', 'crem-db': None, 'crem-radius': 3,
        'crem-min-freq': 0,
        'execution-host': None, 'remote-env-script': None, 'worker-hosts': {}, 'worker-ssh-known-hosts': None,
        'coordinator-processes': None, 'execution-backend': 'ssh', 'slurm-host': 'slurm', 'slurm-partition': 'cpu',
        'slurm-time-limit': None, 'slurm-memory-mb': 0, 'slurm-poll-seconds': 5.,
        'slurm-nodes': 2, 'slurm-cpus-per-node': 192,
    }


def _merge_combichem_settings(
    raw: dict[str, Any], path: Path,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], bool, dict[str, Any], Path | None, str | None]:
    """Detect project mode, merge defaults/aliases, and reject unknown keys."""
    project_mode = 'combichem-3d' in raw or any(
        key in raw for key in ('dock-grid', 'reference-pose', 'amber-receptor', 'prime-gbsa-receptor')
    )
    inherited: dict[str, Any] = {}
    section: dict[str, Any] = {}
    base_output: Path | None = None
    project: str | None = None
    if project_mode:
        section = raw.get('combichem-3d', {})
        if not isinstance(section, dict):
            raise ValueError('combichem-3d must be a TOML table')
        base_output = (path.parent / Path(raw.get('out-dir', 'output')).expanduser()).resolve()
        project = str(raw.get('project', path.stem))
        if not project or Path(project).name != project:
            raise ValueError('Invalid project name')
        inherited = dict(raw)
        raw = _merge_combichem_project_keys(raw, section, base_output)
    defaults = _combichem_defaults(project_mode)
    if project_mode:
        for key in defaults:
            if key in inherited and key not in raw:
                raw[key] = inherited[key]
    unknown = set(raw) - set(defaults) - set(_COMBICHEM_PATH_KEYS)
    if unknown:
        raise ValueError('Unknown combichem-3d settings: ' + ', '.join(sorted(unknown)))
    cfg = defaults | raw
    cfg['schrodinger-license-servers'] = validate_license_servers(cfg['schrodinger-license-servers'])
    return cfg, raw, section, project_mode, inherited, base_output, project


def _parse_initial_attachment_max_cycles(limits: Any) -> dict[str, int]:
    """Normalize table or comma-separated per-label attachment cycle limits."""
    if isinstance(limits, str):
        parsed = {}
        for entry in limits.split(','):
            pair = entry.strip().split(':')
            if len(pair) != 2 or not all(p.strip().isdigit() for p in pair):
                raise ValueError('initial-attachment-max-cycles must be a table or label:count list')
            label, value = (p.strip() for p in pair)
            if str(int(label)) in parsed:
                raise ValueError('Duplicate initial attachment cycle limit')
            parsed[str(int(label))] = int(value)
        limits = parsed
    if not isinstance(limits, dict):
        raise ValueError('initial-attachment-max-cycles must map initial labels to positive integers')
    normalized: dict[str, int] = {}
    for label, value in limits.items():
        if (not isinstance(label, str) or not label.isdigit() or isinstance(value, bool)
                or not isinstance(value, int) or value < 1 or str(int(label)) in normalized):
            raise ValueError('initial-attachment-max-cycles needs distinct nonnegative labels and positive integer limits')
        normalized[str(int(label))] = value
    return normalized


def _configure_combichem_generation(
    cfg: dict[str, Any], raw: dict[str, Any], section: dict[str, Any], project_mode: bool, path: Path,
) -> None:
    """Apply CReM/fragments protocol defaults and validate growth constraints."""
    if cfg['generation-backend'] not in ('fragments', 'crem'):
        raise ValueError('generation-backend must be fragments or crem')
    if cfg['generation-backend'] == 'crem':
        if 'growth-mode' in raw and raw['growth-mode'] != 'fixed-frame':
            raise ValueError('CReM requires growth-mode="fixed-frame"')
        cfg['growth-mode'] = 'fixed-frame'
        explicit = section if project_mode else raw
        for key, value in {'elite-count': 100, 'elite-rank-by': 'qed', 'stop-mode': 'cycles',
                           'conformers': 2, 'torsion-trials': 2, 'optimization-iterations': 100,
                           'sidechain-min-heavy-atoms': 5, 'sidechain-max-heavy-atoms': 10,
                           'batch-size': 64, 'result-buffer-size': 64, 'result-buffer-seconds': 5.}.items():
            # Legacy pipeline limits do not define this new scientific protocol.
            if key not in explicit:
                cfg[key] = value
        value = cfg['crem-db']
        if not isinstance(value, str) or not value.strip() or '://' in value:
            raise ValueError('CReM requires crem-db pointing to a fragment SQLite database')
        cfg['crem-db'] = str((path.parent / Path(value).expanduser()).resolve())
        # Reuse existing input validation and hashing, without requiring a .smi library.
        cfg['sidechain-library'] = cfg['crem-db']
        if cfg['initial-attachment-max-cycles']:
            raise ValueError('CReM uses [*:N] budgets; omit initial-attachment-max-cycles')
        if cfg['core-constraint'] != 'fixed':
            raise ValueError('CReM fixed-frame requires core-constraint="fixed"')
        if cfg['site-candidates'] or cfg['sidechain-include-h']:
            raise ValueError('CReM uses database candidates and one non-H addition per step')
        if cfg.get('worker-hosts') and cfg.get('execution-backend') != 'slurm':
            raise ValueError('CReM worker-hosts requires execution-backend="slurm"')
    elif cfg['growth-mode'] == 'fixed-frame':
        raise ValueError('fixed-frame requires generation-backend="crem"')
    normalized = _parse_initial_attachment_max_cycles(cfg['initial-attachment-max-cycles'])
    cfg['initial-attachment-max-cycles'] = normalized
    if normalized and cfg['growth-mode'] != 'frame-cycles':
        raise ValueError('initial-attachment-max-cycles requires growth-mode="frame-cycles"')
    if cfg['growth-mode'] == 'frame-cycles' and 'stop-mode' not in raw:
        cfg['stop-mode'] = 'cycles'


def _resolve_combichem_input_paths(
    cfg: dict[str, Any], project_mode: bool, inherited: dict[str, Any],
    path: Path, base_output: Path | None, project: str | None,
) -> tuple[Path | None, Path | None]:
    """Infer history/reference-smiles defaults and resolve required local paths."""
    if 'history' not in cfg and (cfg['infer-history'] or cfg['growth-mode'] in ('frame-cycles', 'fixed-frame')):
        output = (path.parent / Path(cfg['out-dir']).expanduser()).resolve()
        cfg['history'] = str(output / 'input-cache/inferred-history.json')
        cfg['history-source'] = 'inferred'
    source_db: Path | None = None
    reference_poses: Path | None = None
    if project_mode and 'reference-smiles' not in cfg:
        assert base_output is not None and project is not None
        source_db = base_output / f'{project}.sqlite'
        legacy = path.parent / f'{project}.sqlite'
        if not source_db.is_file() and legacy.is_file():
            source_db = legacy
        if not source_db.is_file():
            source_db = None
            value = inherited.get('reference-pose')
            if isinstance(value, str):
                reference_poses = (path.parent / Path(value).expanduser()).resolve()
        # Generated only in the dedicated output, after read-only source access.
        output = (path.parent / Path(cfg['out-dir']).expanduser()).resolve()
        cfg['reference-smiles'] = str(output / 'input-cache/references.smi')
    for key in _COMBICHEM_PATH_KEYS:
        value = cfg.get(key)
        if not isinstance(value, str) or not value.strip() or '://' in value:
            extra = '; add [combichem-3d].history with explicit UID/core/fragment provenance' if key == 'history' else ''
            raise ValueError(f'{key} must be a nonempty local path{extra}')
        cfg[key] = str((path.parent / Path(value).expanduser()).resolve())
    return source_db, reference_poses


def _configure_combichem_execution(cfg: dict[str, Any], raw: dict[str, Any], path: Path) -> None:
    """Validate SSH/Slurm worker topology and prune backend-inactive keys."""
    import os
    host = cfg['execution-host']
    script = cfg['remote-env-script']
    if host is not None or cfg['execution-backend'] == 'slurm':
        if host is not None and (not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]*', host)):
            raise ValueError('execution-host must be an SSH hostname or alias')
        if not isinstance(script, str) or not script.startswith('/') or '\n' in script:
            raise ValueError('remote-env-script must be an absolute remote environment script path')
    elif script is not None:
        raise ValueError('remote-env-script requires execution-host')
    hosts = cfg['worker-hosts']
    if not isinstance(hosts, dict):
        raise ValueError('worker-hosts must map SSH hostnames to worker counts')
    if hosts:
        if (not host and cfg['execution-backend'] != 'slurm') or not isinstance(script, str):
            raise ValueError('worker-hosts requires execution-host and remote-env-script')
        for name, slots in hosts.items():
            if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name)
                    or isinstance(slots, bool) or not isinstance(slots, int) or not 1 <= slots <= 192):
                raise ValueError('worker-hosts requires hostnames and 1..192 workers per host')
        if cfg['execution-backend'] != 'slurm' and (len(hosts) > 2 or sum(hosts.values()) > 384):
            raise ValueError('worker-hosts supports at most two hosts and 384 workers total')
        if host not in hosts and cfg['execution-backend'] != 'slurm':
            raise ValueError('execution-host must be present in worker-hosts')
        cfg['processes'] = sum(hosts.values())
    known_hosts = cfg['worker-ssh-known-hosts']
    if known_hosts is not None:
        if not isinstance(known_hosts, str) or not known_hosts.strip():
            raise ValueError('worker-ssh-known-hosts must be a local shared file path')
        cfg['worker-ssh-known-hosts'] = str((path.parent / Path(known_hosts).expanduser()).resolve())
    else:
        cfg.pop('worker-ssh-known-hosts')
    if not hosts:
        cfg.pop('worker-hosts')
    backend = cfg['execution-backend']
    if backend == 'slurm':
        for key in ('slurm-nodes', 'slurm-cpus-per-node'):
            value = cfg[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f'{key} must be a positive integer')
        if cfg['slurm-cpus-per-node'] > 192:
            raise ValueError('slurm-cpus-per-node must be <=192 physical cores')
        if hosts:
            if len(set(hosts.values())) != 1:
                raise ValueError('Slurm needs equally sized worker-hosts')
            for key, value in (('slurm-nodes', len(hosts)), ('slurm-cpus-per-node', next(iter(hosts.values())))):
                if key in raw and cfg[key] != value:
                    raise ValueError(f'{key} conflicts with worker-hosts')
                cfg[key] = value
        cfg['processes'] = cfg['slurm-nodes'] * cfg['slurm-cpus-per-node']
    coordinators = cfg['coordinator-processes']
    if coordinators is not None and (isinstance(coordinators, bool) or not isinstance(coordinators, int)
                                     or not 1 <= coordinators <= cfg['processes']):
        raise ValueError('coordinator-processes must be between 1 and the calculation slot count')
    if backend == 'slurm':
        cfg['coordinator-processes'] = coordinators or min(16, os.cpu_count() or 1, cfg['processes'])
    elif coordinators is not None:
        raise ValueError('coordinator-processes requires execution-backend="slurm"')
    else:
        cfg.pop('coordinator-processes')
    slurm_keys = ('slurm-host', 'slurm-partition', 'slurm-time-limit', 'slurm-memory-mb',
                  'slurm-poll-seconds', 'slurm-nodes', 'slurm-cpus-per-node')
    if backend not in ('ssh', 'slurm'):
        raise ValueError('execution-backend must be ssh or slurm')
    if backend == 'slurm':
        if host is not None:
            raise ValueError('Slurm keeps coordination on the current host; omit execution-host')
        for key in ('slurm-host', 'slurm-partition'):
            if not isinstance(cfg[key], str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]*', cfg[key]):
                raise ValueError(f'{key} must be a hostname/partition name')
        if cfg['slurm-time-limit'] is None:
            cfg['slurm-time-limit'] = math.ceil(cfg['max-seconds']) + 3600
        for key in ('slurm-time-limit', 'slurm-memory-mb'):
            if isinstance(cfg[key], bool) or not isinstance(cfg[key], int) or cfg[key] < (1 if key == 'slurm-time-limit' else 0):
                raise ValueError(f'{key} must be a valid integer in seconds/MiB')
        interval = cfg['slurm-poll-seconds']
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not math.isfinite(interval) or not 0 < interval <= 60:
            raise ValueError('slurm-poll-seconds must be positive and <=60')
    else:
        if any(key in raw for key in slurm_keys):
            raise ValueError('Slurm settings require execution-backend="slurm"')
        for key in (*slurm_keys, 'execution-backend'):
            cfg.pop(key)


def _finalize_combichem_project_paths(
    cfg: dict[str, Any], raw: dict[str, Any], project_mode: bool,
    path: Path, source_db: Path | None, reference_poses: Path | None,
) -> None:
    """Resolve installation path and record read-only project reference sources."""
    cfg['config-path'] = str(path)
    if not isinstance(cfg['schrodinger'], str) or not cfg['schrodinger'].strip():
        raise ValueError('schrodinger must be a local installation path')
    cfg['schrodinger'] = str((path.parent / Path(cfg['schrodinger']).expanduser()).resolve())
    if project_mode:
        cfg['project-input-toml'] = str(path)
        if source_db:
            cfg['reference-source-db'] = str(source_db)
        elif reference_poses:
            cfg['reference-source-poses'] = str(reference_poses)
        elif 'reference-smiles' not in raw:
            raise ValueError('No reference SMILES source: supply reference-smiles or an existing project DB/reference-pose SDF')


def combichem_3d_settings(filename):
    """Dedicated local pose-growth project; never initializes a legacy project."""
    import tomllib
    path = Path(filename).expanduser().resolve()
    with path.open('rb') as stream:
        raw = tomllib.load(stream)
    cfg, raw, section, project_mode, inherited, base_output, project = _merge_combichem_settings(raw, path)
    _configure_combichem_generation(cfg, raw, section, project_mode, path)
    source_db, reference_poses = _resolve_combichem_input_paths(
        cfg, project_mode, inherited, path, base_output, project,
    )
    _validate_combichem_values(cfg)
    _configure_combichem_execution(cfg, raw, path)
    _finalize_combichem_project_paths(cfg, raw, project_mode, path, source_db, reference_poses)
    return cfg


def _require_bool(value: Any, name: str) -> bool:
    """Validate an explicit boolean flag without accepting integers."""
    if not isinstance(value, bool):
        raise ValueError(f'{name} must be a boolean')
    return value


def _require_positive_int(value: Any, name: str, suffix: str = '') -> int:
    """Validate an integer >= 1 while rejecting booleans."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f'{name} must be a positive integer{suffix}')
    return value


def _require_ssh_host_entry(value: Any, name: str) -> str:
    """Validate a single SSH host or alias without slot suffixes or whitespace."""
    if (not isinstance(value, str) or not value or value.startswith('-')
            or any(c.isspace() for c in value) or ':' in value):
        raise ValueError(f'Invalid {name}')
    return value


def _require_absolute_unix_path(value: Any, name: str, description: str) -> str:
    """Validate an absolute Unix path without line breaks."""
    if not isinstance(value, str) or not value.startswith('/') or any(c in value for c in '\n\r'):
        raise ValueError(f'{name} must be {description}')
    return value


def _resolve_local_path(base: Path, value: Any) -> Path:
    """Resolve a TOML path relative to the directory containing the TOML file."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def distribution_settings(config):
    return {'distribution_report_enabled': _require_bool(config.get('distribution-report', True), 'distribution-report')}


def md_gbsa_settings(config: dict[str, Any], base: Path | None = None) -> dict[str, Any]:
    """Validate the optional, separate Desmond/Prime protocol and remote paths."""
    base = Path.cwd() if base is None else base
    output = (base / Path(config.get('out-dir', 'output')).expanduser()).resolve()
    enabled = _require_bool(config.get('md-gbsa', False), 'md-gbsa')
    local = _require_bool(config.get('md-gbsa-local-compute', False), 'md-gbsa-local-compute')
    result = {'md_gbsa_enabled': enabled, 'md_gbsa_local_compute': local}
    for suffix, default, minimum, maximum in [
        ('snapshots', 20, 1, None), ('replicates', 1, 1, 100),
        ('gpus', 20, 1, 20), ('cpus', 384, 1, 384), ('seed', 20261021, 1, 2147483647),
        ('local-cpus', 16, 1, 192),
    ]:
        key = 'md-gbsa-' + suffix
        value = config.get(key, default)
        if (isinstance(value, bool) or not isinstance(value, int) or value < minimum
                or (maximum is not None and value > maximum)):
            requirement = 'a positive integer' if maximum is None else f'an integer between {minimum} and {maximum}'
            raise ValueError(f'{key} must be {requirement}')
        result['md_gbsa_' + suffix.replace('-', '_')] = value
    for suffix, default, upper in [('production-ns', 5.0, None), ('equilibration-ns', 1.0, None),
                                   ('input-ratio', .5, 1.0), ('analysis-start-fraction', .2, 1.0)]:
        key = 'md-gbsa-' + suffix
        value = config.get(key, default)
        if (isinstance(value, bool) or not isinstance(value, (float, int))
                or not math.isfinite(value) or value <= 0 or (upper is not None and value > upper)
                or (suffix == 'analysis-start-fraction' and value == 1)):
            raise ValueError(f'{key} must be a finite positive number' + (' below 1' if suffix == 'analysis-start-fraction' else ''))
        result['md_gbsa_' + suffix.replace('-', '_')] = float(value)
    count = config.get('md-gbsa-input-count')
    if count is not None:
        _require_positive_int(count, 'md-gbsa-input-count')
    result['md_gbsa_input_count'] = count
    for suffix, default in [('ssh-host', 'slurm'), ('gpu-host', 'slurm-gpu'), ('cpu-host', 'slurm-cpu'),
                            ('local-host', 'primer')]:
        key = 'md-gbsa-' + suffix
        result['md_gbsa_' + suffix.replace('-', '_')] = _require_ssh_host_entry(config.get(key, default), key)
    for suffix, default in [('schrodinger', '/share/opt/schrodinger/2026-1'),
                            ('remote-work-dir', str(output / 'graft-md-gbsa-runs')),
                            ('local-work-dir', '/home1/prime_share'),
                            ('local-schrodinger', '/home/schrodinger/2025-3-IL')]:
        key = 'md-gbsa-' + suffix
        result['md_gbsa_' + suffix.replace('-', '_')] = _require_absolute_unix_path(
            config.get(key, default), key, 'an absolute remote path'
        )
    servers = second_server_settings(config).get('second_servers')
    if servers and config.get('md-gbsa-local-compute', True):
        prime = prime_gbsa_local_settings(config)
        cap = config.get('md-gbsa-local-cpus', 192)
        result.update(
            md_gbsa_local_compute=True,
            md_gbsa_second_servers=[dict(server, cpus=min(server['cpus'], cap))
                                    for server in prime['prime_gbsa_second_servers']],
            md_gbsa_snapshot_minimize=local,
        )
        if 'md-gbsa-local-schrodinger' not in config:
            result['md_gbsa_local_schrodinger'] = prime['prime_gbsa_local_schrodinger']
    return result


def distribution_project(path):
    """Resolve report inputs without initializing a project or external programs."""
    import tomllib
    path = Path(path).expanduser().resolve()
    with path.open('rb') as stream:
        config = tomllib.load(stream)
    output = (path.parent / Path(config['out-dir']).expanduser()).resolve()
    project = str(config.get('project', path.stem)).strip()
    if not project or Path(project).name != project:
        raise ValueError('Invalid project name')
    db_path = output / f'{project}.sqlite'
    if not db_path.is_file():
        legacy = path.parent / f'{project}.sqlite'
        if not legacy.is_file():
            raise FileNotFoundError(f'Project database not found: {db_path}')
        db_path = legacy  # Read in place; reporting never migrates a database.
    return SimpleNamespace(output=output, db_path=db_path, project=project,
                           prime_gbsa_elite_count=int(config.get('prime-gbsa-elite-count', 10)))


def prime_gbsa_local_settings(config: dict[str, Any]) -> dict[str, Any]:
    enabled = _require_bool(config.get('prime-gbsa-local-compute', False), 'prime-gbsa-local-compute')
    cpus=config.get('prime-gbsa-local-cpus',16)
    if isinstance(cpus,bool) or not isinstance(cpus,int) or not 1<=cpus<=192:
        raise ValueError('prime-gbsa-local-cpus must be an integer between 1 and 192')
    host = _require_ssh_host_entry(config.get('prime-gbsa-local-host', 'primer'), 'prime-gbsa-local-host')
    result=dict(prime_gbsa_local_compute=enabled,prime_gbsa_local_cpus=cpus,prime_gbsa_local_host=host)
    for suffix,default in [('work-dir','/home1/prime_share'),('schrodinger','/home/schrodinger/2025-3-IL')]:
        key = 'prime-gbsa-local-' + suffix
        result['prime_gbsa_local_'+suffix.replace('-','_')] = _require_absolute_unix_path(
            config.get(key, default), key, 'an absolute path'
        )
    servers = second_server_settings(config).get('second_servers', ())
    if servers:
        second = servers[0]
        result.update(prime_gbsa_local_compute=True, prime_gbsa_local_host=second['host'],
                      prime_gbsa_local_work_dir=second['directory'],
                      prime_gbsa_local_cpus=min(config.get('prime-gbsa-local-cpus', 192), second['cpus']))
        result['prime_gbsa_second_servers'] = [
            dict(server, cpus=min(config.get('prime-gbsa-local-cpus', 192), server['cpus']))
            for server in servers
        ]
        if 'prime-gbsa-local-schrodinger' not in config:
            result['prime_gbsa_local_schrodinger'] = glide_local_settings(config)['glide_local_schrodinger']
    return result


def prime_gbsa_flexdist(config: dict[str, Any]) -> float:
    """Zero preserves the frozen-receptor default; positive values are Angstroms."""
    value = config.get('prime-gbsa-flexdist', 0.0)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        raise ValueError('prime-gbsa-flexdist must be a finite non-negative number in Angstroms')
    return float(value)


def generation_settings(config: dict[str, Any], base: Path) -> dict[str, Any]:
    """Select the generator without requiring a REINVENT runtime for combichem."""
    mcs_timeout = _require_positive_int(config.get('mcs-timeout', 60), 'mcs-timeout', ' in seconds')
    mcs_cpus = _require_positive_int(config.get('mcs-cpus', 32), 'mcs-cpus')
    value = config.get('sidechain-library')
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError('sidechain-library must be a nonempty local path')
    library = (base / Path(value).expanduser()).resolve() if value is not None else None
    batch = config.get('sample-size', 3000)
    if library is not None:
        _require_positive_int(batch, 'sample-size', ' for combichem')
    maximum = config.get('sidechain-max-heavy-atoms')
    if maximum is not None:
        _require_positive_int(maximum, 'sidechain-max-heavy-atoms')
    method = config.get('generation-method', 'combichem' if library is not None else 'reinvent4')
    if method not in ('reinvent4', 'combichem', 'crem'):
        raise ValueError('generation-method must be reinvent4, combichem or crem')
    if method == 'crem':
        if library is not None:
            raise ValueError('CReM generation does not use sidechain-library')
        if not config.get('reference-mcs'):
            raise ValueError('CReM generation requires reference-mcs with attachment points')
        _require_positive_int(config.get('elite-count', 30), 'CReM elite-count')
        section = config.get('combichem-3d', {})
        if not isinstance(section, dict) or section.get('generation-backend', 'crem') != 'crem':
            raise ValueError('CReM pipeline requires a CReM combichem-3d table')
        if section.get('filters') or section.get('prune-intermediates'):
            raise ValueError('CReM pipeline applies drug likeness after generation; omit growth property filters/pruning')
        if config.get('elite-mcs') is not None or config.get('elite-mcs-fixed', False):
            raise ValueError('CReM pipeline uses a fixed reference-mcs; omit elite-mcs overrides')
        if any(key in section for key in ('max-iteration', 'elite-count', 'elite-rank-by', 'stop-mode', 'target-count', 'out-dir')):
            raise ValueError('CReM pipeline uses top-level iteration/elite-count/target-count/out-dir; remove internal cycle settings')
    elif (method == 'combichem') != (library is not None):
        raise ValueError('generation-method and sidechain-library disagree')
    return {'sidechain_library': library,
            'mcs_timeout': mcs_timeout,
            'mcs_cpus': mcs_cpus,
            'sidechain_max_heavy_atoms': maximum,
            'generation_method': method,
            'sample_size': int(batch)}


def log_level(config: dict[str, Any]) -> int:
    """Console verbosity; accept the hyphenated spelling for flat TOML consistency."""
    if ('log_level' in config and 'log-level' in config
            and config['log_level'] != config['log-level']):
        raise ValueError('log_level and log-level must agree')
    for key in ('log_level', 'log-level'):
        value = config.get(key, 1)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f'{key} must be an integer >= 1')
    return config.get('log_level', config.get('log-level', 1))


def amber_settings(config: dict[str, Any], base: Path) -> dict[str, Any]:
    use_slurm = _require_bool(config.get('use-slurm', False), 'use-slurm')
    for key in ('amber_gbsa', 'amber-gbsa', 'amber-gbsa-enabled', 'prime-gbsa'):
        if key in config:
            _require_bool(config[key], key)
    switches = [config[key] for key in ('amber_gbsa', 'amber-gbsa', 'amber-gbsa-enabled') if key in config]
    if switches and any(value != switches[0] for value in switches):
        raise ValueError('amber_gbsa, amber-gbsa and amber-gbsa-enabled must agree')
    enabled = switches[0] if switches else False
    prime_count = _require_positive_int(config.get('prime-gbsa-input-count', 50), 'prime-gbsa-input-count')
    settings = {'amber_gbsa_enabled': enabled, 'prime_gbsa_enabled': config.get('prime-gbsa', False),
                'prime_gbsa_input_count': prime_count,
                'use_slurm': use_slurm}
    time_limit = _require_positive_int(
        config.get('amber-slurm-time-limit', 3600), 'amber-slurm-time-limit', ' in seconds'
    )
    # Preparation and GBSA need time beyond the separate 600s minimization
    # deadline. Older TOMLs often specify 600s for the entire allocation.
    hours, remainder = divmod(max(time_limit, 3600), 3600)
    minutes, seconds = divmod(remainder, 60)
    settings['amber_slurm_time_limit'] = f'{hours:02d}:{minutes:02d}:{seconds:02d}'
    for key, default in [('amber-cpus', 128)]:
        settings[key.replace('-', '_')] = _require_positive_int(config.get(key, default), key)
    for key in ('amber-input-count', 'amber-keep-count'):
        if key in config:
            _require_positive_int(config[key], key)
    if ('amber-input-count' in config and 'amber-keep-count' in config
            and config['amber-input-count'] != config['amber-keep-count']):
        raise ValueError('amber-input-count and legacy amber-keep-count must agree')
    # Retain the internal attribute for existing workers and API callers.
    settings['amber_keep_count'] = config.get('amber-input-count', config.get('amber-keep-count', 500))
    if enabled and settings['prime_gbsa_enabled'] and settings['amber_keep_count'] < prime_count:
        raise ValueError('amber-input-count must be >= prime-gbsa-input-count')
    host = str(config.get('amber-ssh-host', 'tensor'))
    if not host or host.startswith('-') or any(c.isspace() for c in host):
        raise ValueError('Invalid amber-ssh-host')
    settings['amber_remote'] = {'host': host}
    for key, default in [
        ('amber-remote-env', '/home1/amber26/envs/AmberTools26'),
        ('amber-conda-init', '/home1/chchae/anaconda3/etc/profile.d/conda.sh'),
        ('amber-remote-work-dir', '/home1/chchae/graft-amber-runs'),
    ]:
        value = str(config.get(key, default))
        if not value.startswith('/') or '\n' in value:
            raise ValueError(f'{key} must be an absolute remote path')
        settings['amber_remote'][key.removeprefix('amber-').replace('-', '_')] = value
    ssh_config = config.get('amber-ssh-config')
    if ssh_config:
        settings['amber_remote']['ssh_config'] = str((base / Path(ssh_config).expanduser()).resolve())
    if use_slurm:
        output = (base / Path(config['out-dir']).expanduser()).resolve()
        cpus = config.get('amber-slurm-cpus', 384)
        if isinstance(cpus, bool) or not isinstance(cpus, int) or not 1 <= cpus <= 384:
            raise ValueError('amber-slurm-cpus must be an integer between 1 and 384')
        settings['amber_cpus'] = cpus
        share = config.get('amber-slurm-share-cpus')
        if share is not None:
            share = _require_positive_int(share, 'amber-slurm-share-cpus')
            if share > 384:
                raise ValueError('amber-slurm-share-cpus must be between 1 and 384')
            settings['amber_slurm_share_cpus'] = share
        defaults = {
            'host': 'slurm', 'partition': 'cpu',
            'env': '/share/opt/amber26/envs/AmberTools26',
            'work-dir': str(output / 'graft-amber-slurm-runs'),
        }
        # The shared Amber installation has amber.sh but no conda installation.
        settings['amber_remote'].pop('conda_init', None)
        if 'amber-slurm-conda-init' in config:
            defaults['conda-init'] = config['amber-slurm-conda-init']
        keys = {'host': 'host', 'partition': 'partition', 'env': 'remote_env',
                'conda-init': 'conda_init', 'work-dir': 'remote_work_dir'}
        for suffix, default in defaults.items():
            key = f'amber-slurm-{suffix}'
            value = config.get(key, default)
            if not isinstance(value, str) or not value or '\n' in value or '\r' in value:
                raise ValueError(f'Invalid {key}')
            if suffix in ('host', 'partition'):
                if value.startswith('-') or any(c.isspace() for c in value):
                    raise ValueError(f'Invalid {key}')
            elif not value.startswith('/'):
                raise ValueError(f'{key} must be an absolute remote path')
            settings['amber_remote'][keys[suffix]] = value
    if 'amber-receptor' in config:
        receptor = Path(config['amber-receptor']).expanduser()
    else:
        output = (base / Path(config['out-dir']).expanduser()).resolve()
        receptor = stage_directory(output, 0, 'prime_gbsa') / 'receptor.maegz'
    settings['amber_receptor'] = (base / receptor).resolve()
    charge = config.get('amber-charge-method', 'bcc')
    if charge not in ('bcc', 'abcg2'):
        raise ValueError('amber-charge-method must be bcc or abcg2')
    settings['amber_charge_method'] = charge
    settings['amber_second_env'] = _require_absolute_unix_path(
        config.get('amber-second-env', '/home1/amber26/envs/AmberTools26'),
        'amber-second-env', 'an absolute remote path')
    return settings


def debug_settings(config: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Scale population limits once at load time; preserve runtime/scientific knobs."""
    enabled = _require_bool(config.get('debug', False), 'debug')
    settings['debug'] = enabled
    if enabled:
        for key in ('sample_size', 'target_count', 'amber_keep_count',
                    'prime_gbsa_input_count', 'prime_gbsa_elite_count', 'fep_input_count'):
            value = _require_positive_int(settings[key], key.replace('_', '-'))
            settings[key] = max(1, value // 10)
    return settings


def attraction_point_settings(config: dict[str, Any]) -> dict[str, tuple[float, float, float] | None]:
    value = config.get('attraction-point', config.get('attraction_point'))
    if value is None:
        return {'attraction_point': None}
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in value)):
        raise ValueError('attraction-point (attraction_point) must contain three finite coordinates: [x, y, z] in Angstroms')
    return {'attraction_point': tuple(float(x) for x in value)}


def glide_job_timeout(config: dict[str, Any]) -> int:
    value = config.get('glide-job-timeout', 1800)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('glide-job-timeout must be a non-negative integer (seconds)')
    return value


def glide_local_settings(config: dict[str, Any]) -> dict[str, Any]:
    enabled = config.get('glide_local', config.get('glide-local', False))
    if 'glide_local' in config and 'glide-local' in config and config['glide_local'] != config['glide-local']:
        raise ValueError('glide_local and glide-local disagree')
    if any(key in config and not isinstance(config[key], bool) for key in ('glide_local', 'glide-local')):
        raise ValueError('glide_local must be a boolean')
    host = _require_ssh_host_entry(config.get('glide-local-host', 'primer'), 'glide-local-host')
    result = dict(glide_local=enabled, glide_local_host=host)
    for key, default in [('work-dir', '/home1/prime_share'),
                         ('schrodinger', '/home/schrodinger/default')]:
        name = 'glide-local-' + key
        result['glide_local_'+key.replace('-', '_')] = _require_absolute_unix_path(
            config.get(name, default), name, 'an absolute remote/shared path'
        )
    return result


def second_server_settings(config):
    value = config.get('second-server')
    if value is None:
        return {'second_server': None}
    if not isinstance(value, str):
        raise ValueError('second-server must use host:cores:/shared/path entries separated by semicolons')
    servers = []
    hosts = set()
    for entry in value.strip().removesuffix(';').split(';'):
        if entry.count(':') != 2:
            raise ValueError('second-server must use host:cores:/shared/path entries separated by semicolons')
        host, cores, directory = (field.strip() for field in entry.split(':'))
        host = _require_ssh_host_entry(host, 'second-server host')
        if host in hosts:
            raise ValueError(f'Duplicate second-server host: {host}')
        hosts.add(host)
        if not re.fullmatch(r'[1-9][0-9]*', cores):
            raise ValueError('second-server cores must be a positive integer')
        directory = _require_absolute_unix_path(directory, 'second-server path', 'an absolute shared path')
        servers.append(dict(host=host, cpus=int(cores), directory=directory))
    return {'second_server': servers[0], 'second_servers': servers,
            'generate_second_python': _require_absolute_unix_path(
                config.get('generate-second-python', '/home1/conda/envs/graft/bin/python'),
                'generate-second-python', 'an absolute remote path')}


def schrodinger_stage_hosts(config: dict[str, Any]) -> dict[str, str]:
    """Route new preparation/docking jobs; saved native commands stay pinned."""
    slurm = _require_bool(config.get('use-slurm', False), 'use-slurm')
    settings = {}
    for stage in ('ligprep', 'glide'):
        key = stage + '-host'
        host = config.get(key, 'slurm-cpu' if slurm else config['host'])
        if key in config and (not isinstance(host, str) or not host.strip()
                or any(c in host for c in '\n\r\t')
                or any(not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*(?::[1-9][0-9]*)?', entry)
                       for entry in host.split())):
            raise ValueError(f'{key} must contain native host entries with optional positive slot counts')
        settings[stage + '_host'] = host
    return settings


def schrodinger_cpu_settings(config: dict[str, Any]) -> dict[str, int | None]:
    settings = {}
    stage_hosts = schrodinger_stage_hosts(config)
    for stage in ("ligprep", "glide", "prime_gbsa"):
        key = f"{stage.replace('_', '-')}-cpus"
        value = config.get(key)
        if value is not None:
            _require_positive_int(value, key)
            if len(stage_hosts.get(stage + "_host", str(config["host"])).split()) != 1:
                raise ValueError(f"{key} requires a single compute host")
        settings[key.replace("-", "_")] = value
    return settings


def schrodinger_job_options(host: str, cpus: int | None = None,
                            *, split_jobs: bool = False) -> list[str]:
    """Use host slots for concurrency and explicit splitting when requested.

    Glide's JobDJ driver can otherwise combine small reference groups into
    very few jobs despite a large HOST slot count. Explicit NJOBS selects
    that driver's batch splitting (and disables automatic MQ driver selection
    in 2026-3); it does not change the docking backend or scientific input.
    Bare host entries retain the vendor's configured concurrency defaults.
    """
    if cpus is not None:
        if isinstance(cpus, bool) or not isinstance(cpus, int) or cpus < 1:
            raise ValueError("Schrodinger cpus must be a positive integer")
        if len(host.split()) != 1:
            raise ValueError("CPU override requires a single compute host")
        host = f"{host.split(':', 1)[0]}:{cpus}"
    options = ["-HOST", host]
    slots = [entry.rpartition(":")[2] for entry in host.split()]
    if split_jobs and slots and all(s.isdigit() and int(s) > 0 for s in slots):
        options += ["-NJOBS", str(sum(int(s) for s in slots))]
    return options


def _capped_structure_job_options(host: str, count: int, cpus: int | None) -> list[str]:
    options = schrodinger_job_options(host, cpus, split_jobs=True)
    minimum = (count + 99) // 100
    if '-NJOBS' in options:
        index = options.index('-NJOBS') + 1
        options[index] = str(min(count, max(minimum, int(options[index]))))
    else:
        options += ['-NJOBS', str(minimum)]
    return options


def glide_molecules_per_job(mean_rotatable_bonds: float) -> int:
    """Round the iteration's adaptive batch target down, with at least one input."""
    if (isinstance(mean_rotatable_bonds, bool)
            or not isinstance(mean_rotatable_bonds, (int, float))
            or not math.isfinite(mean_rotatable_bonds) or mean_rotatable_bonds < 0):
        raise ValueError('Glide mean_rotatable_bonds must be finite and nonnegative')
    return max(1, math.floor(75 - 2.5 * mean_rotatable_bonds))


def glide_job_options(host: str, ligand_count: int, cpus: int | None = None,
                      *, molecules_per_job: int = 50) -> list[str]:
    """Split prepared structures independently of concurrent HOST slots.

    Counted compatibility callers retain 50; the stage supplies its adaptive target.
    """
    if isinstance(ligand_count, bool) or not isinstance(ligand_count, int) or ligand_count < 1:
        raise ValueError('Glide ligand_count must be a positive integer')
    if isinstance(molecules_per_job, bool) or not isinstance(molecules_per_job, int) or molecules_per_job < 1:
        raise ValueError('Glide molecules_per_job must be a positive integer')
    return [*schrodinger_job_options(host, cpus), '-NJOBS',
            str((ligand_count + molecules_per_job - 1) // molecules_per_job)]


def ligprep_job_options(host: str, compound_count: int, cpus: int | None = None) -> list[str]:
    """Queue four subjobs per explicit host slot, capped by original inputs."""
    if isinstance(compound_count, bool) or not isinstance(compound_count, int) or compound_count < 1:
        raise ValueError('LigPrep compound_count must be a positive integer')
    options = schrodinger_job_options(host, cpus)
    slots = [entry.rpartition(':')[2] for entry in options[1].split()]
    if slots and all(value.isdigit() and int(value) > 0 for value in slots):
        jobs = min(compound_count, 4 * sum(int(value) for value in slots))
        return [*options, '-NJOBS', str(jobs)]
    # A bare host has no explicit CPU budget; retain its vendor concurrency
    # and existing counted-input splitting rather than guessing its resources.
    return _capped_structure_job_options(host, compound_count, cpus)


def prime_gbsa_job_options(host: str, ligand_count: int) -> list[str]:
    """Queue one ligand per subjob; host slots bound concurrent execution."""
    if isinstance(ligand_count, bool) or not isinstance(ligand_count, int) or ligand_count < 1:
        raise ValueError("prime_gbsa ligand_count must be a positive integer")
    names = list(dict.fromkeys(entry.split(':', 1)[0] for entry in host.split()))
    if not names:
        raise ValueError("prime_gbsa requires a configured host")
    # HOST limits are per host, not a shared limit. Divide seven slots across
    # hosts rather than accidentally allowing seven on every host.
    slots = [0] * len(names)
    for index in range(7):
        slots[index % len(names)] += 1
    hosts = " ".join(f"{name}:{count}" for name, count in zip(names, slots) if count)
    return ["-HOST", hosts, "-NJOBS", str(ligand_count)]


def glide_group_resources(host, cpus, counts, reserved=(), *, priority_order=False):
    """Share explicit host slots by prepared-ligand count, reserving live jobs.

    A missing/uncertain saved host request consumes the full budget until
    recovery establishes completion. Bare hosts keep vendor resource defaults.
    Return only groups that can launch; others wait for a later worker pass.
    """
    host = schrodinger_job_options(host, cpus)[1]
    for count in counts.values():
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError('Glide group ligand counts must be positive integers')

    def slots(request):
        result = {}
        for entry in (request or '').split():
            name, colon, value = entry.rpartition(':')
            if not colon or not value.isdigit() or int(value) < 1:
                return None
            result[name] = result.get(name, 0) + int(value)
        return result or None

    available = slots(host)
    if available is None:
        return {ref: host for ref in counts}  # No explicit budget was configured.
    for request in reserved:
        used = slots(request)
        if used is None or any(name not in available for name in used):
            return {}
        for name, value in used.items():
            available[name] -= value
    # Preserve legacy requests even when they exceed a newly reduced budget.
    if any(value < 0 for value in available.values()):
        return {}

    budget = min(sum(available.values()), sum(counts.values()))
    allocation = {ref: 0 for ref in counts}
    # Priority iterations admit groups in caller order when cores are scarce.
    # Preserve the historical largest-group-first policy for saved old work.
    ordered = list(counts) if priority_order else sorted(counts, key=lambda ref: (-counts[ref], ref))
    for ref in ordered[:budget]:
        allocation[ref] = 1
    remaining = budget - sum(allocation.values())
    while remaining:
        active = [ref for ref in counts if allocation[ref] < counts[ref]]
        total = sum(counts[ref] for ref in active)
        shares = {ref: divmod(remaining * counts[ref], total) for ref in active}
        for ref in active:
            addition = min(shares[ref][0], counts[ref] - allocation[ref])
            allocation[ref] += addition
            remaining -= addition
        for ref in sorted(active, key=lambda ref: (-shares[ref][1], ref)):
            if remaining and allocation[ref] < counts[ref]:
                allocation[ref] += 1
                remaining -= 1

    requests = {}
    for ref in sorted(allocation):
        need = allocation[ref]
        entries = []
        for name in available:
            take = min(need, available[name])
            if take:
                entries.append(f'{name}:{take}')
                available[name] -= take
                need -= take
        if entries:
            requests[ref] = ' '.join(entries)
    return requests


def aizynth_process_count(config: dict[str, Any]) -> int:
    return _require_positive_int(config.get("aizynth-nproc", 8), "aizynth-nproc")


def sa_score_process_count(config: dict[str, Any]) -> int:
    return _require_positive_int(config.get('sa-score-cpus', 1), 'sa-score-cpus')


def sa_accepted_ratio(config: dict[str, Any]) -> float:
    value = config.get('sa-accepted-ratio', 1.0)
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not 0 < value <= 1):
        raise ValueError('sa-accepted-ratio must be a number greater than 0 and at most 1')
    return float(value)


def fep_settings(config: dict[str, Any]) -> dict[str, Any]:
    enabled = _require_bool(config.get('fep-enabled', False), 'fep-enabled')
    count = _require_positive_int(config.get('fep-input-count', 20), 'fep-input-count')
    return {'fep_enabled': enabled, 'fep_input_count': count}


def elite_mcs(config: dict[str, Any]) -> str | None:
    value = config.get('elite-mcs')
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError('elite-mcs must be a nonempty SMARTS string')
    return value.strip()


def elite_mcs_fixed(config: dict[str, Any]) -> bool:
    return _require_bool(config.get('elite-mcs-fixed', False), 'elite-mcs-fixed')


def prime_gbsa_license_retry_settings(config: dict[str, Any]) -> dict[str, int]:
    settings = {}
    for key, default, minimum in (("prime-gbsa-license-retry-seconds", 300, 1),
                                  ("prime-gbsa-license-retries", 3, 0)):
        value = config.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
        settings["prime_gbsa_" + key.removeprefix("prime-gbsa-").replace("-", "_")] = value
    return settings


def remote_reinvent_settings(config: dict[str, Any]) -> dict[str, str] | None:
    """Remote paths belong to the SSH host, never to the local TOML directory."""
    host = str(config.get("reinvent-ssh-host", "")).strip()
    if not host:
        return None
    if host.startswith("-") or any(c.isspace() for c in host):
        raise ValueError("reinvent-ssh-host must be an SSH hostname or alias")
    settings = {
        "host": host,
        "env": str(config.get("reinvent-remote-env", "")),
        "work_dir": str(config.get("reinvent-remote-work-dir", "")),
    }
    for key in ("env", "work_dir"):
        if not settings[key].startswith("/"):
            raise ValueError(f"REINVENT remote {key} must be an absolute remote path")
    if not str(config["libinvent-prior"]).startswith("/"):
        raise ValueError("Remote libinvent-prior must be an absolute remote path")
    return settings


def submission_installation(config: dict[str, Any], base: Path) -> Path | None:
    """Pin new Slurm clients; explicit and local installations keep precedence."""
    value = config.get('schrodinger')
    if value is None and 'schrodinger' not in config:
        return Path('/share/opt/schrodinger/2026-1') if config.get('use-slurm', False) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError('schrodinger must be a nonempty local installation path')
    path = Path(value).expanduser()
    return (base / path).resolve()


def _validate_required_project_keys(config: dict[str, Any], method: str) -> None:
    """Validate required top-level TOML keys for the selected generation method."""
    required = [
        "dock-grid",
        "reference-pose",
        "out-dir",
        "target-count",
        "max-iteration",
        "host",
    ]
    if method == 'reinvent4':
        required += ['libinvent-prior', 'sample-size']

    missing = [key for key in required if key not in config]
    if missing:
        raise RuntimeError(
            "Missing required TOML key(s): " + ", ".join(missing)
        )


def _validated_project_name(config: dict[str, Any], filename: Path) -> str:
    """Return the trimmed project name or raise when empty."""
    project = str(config.get("project", filename.stem)).strip()
    if not project:
        raise RuntimeError("TOML 'project' must not be empty.")
    return project


def _resolve_aizynth_inputs(
    config: dict[str, Any],
    base: Path,
    remote_aizynth: dict[str, str] | None,
) -> tuple[bool, Path | None, str]:
    """Validate and resolve synthetic-feasibility configuration inputs."""
    synthetic_enabled = bool(config.get("synthetic-feasibility-enabled", True))
    aizynth_config = (
        (Path(config["aizynth-config"]) if remote_aizynth
         else _resolve_local_path(base, config["aizynth-config"]))
        if config.get("aizynth-config")
        else None
    )
    aizynth_cli = str(config.get("aizynth-cli", "aizynthcli")).strip()
    if synthetic_enabled and aizynth_config is None:
        raise RuntimeError(
            "'aizynth-config' is required when synthetic-feasibility-enabled is true."
        )
    if not aizynth_cli:
        raise RuntimeError("'aizynth-cli' must not be empty.")
    return synthetic_enabled, aizynth_config, aizynth_cli


def _project_run_and_path_fields(
    config: dict[str, Any],
    base: Path,
    output: Path,
    project: str,
    generation: dict[str, Any],
    remote_reinvent: dict[str, Any] | None,
    elite_mcs_fn: Any,
    elite_mcs_fixed_fn: Any,
) -> dict[str, Any]:
    """Build core path, generator, and run-limit fields in evaluation order."""
    return {
        "project": project,
        "db_path": output / f"{project}.sqlite",
        "libinvent_prior": ((Path(config["libinvent-prior"]) if remote_reinvent
                             else _resolve_local_path(base, config["libinvent-prior"]))
                            if generation['generation_method'] == 'reinvent4' else None),
        "remote_reinvent": remote_reinvent,
        "grid": _resolve_local_path(base, config["dock-grid"]),
        "reference_poses": _resolve_local_path(base, config["reference-pose"]),
        "mcs_smarts": config.get("reference-mcs"),
        "elite_mcs_smarts": elite_mcs_fn(config),
        "elite_mcs_fixed": elite_mcs_fixed_fn(config),
        "output": output,
        "sample_size": generation['sample_size'],
        "target_count": int(config["target-count"]),
        "max_iteration": int(config["max-iteration"]),
        "host": str(config["host"]),
        "tail_timeout": int(config.get("tail-timeout", 300)),
    }


def _docking_and_elite_fields(
    config: dict[str, Any],
    glide_job_timeout_fn: Any,
    schrodinger_stage_hosts_fn: Any,
    prime_gbsa_flexdist_fn: Any,
    fep_settings_fn: Any,
) -> dict[str, Any]:
    """Build docking timeout/queue, elite selection, Prime, and FEP fields."""
    return {
        "glide_job_timeout": glide_job_timeout_fn(config),
        "glide_shared_queue": bool(config.get('glide-cpus') or all(
            re.fullmatch(r'[^:]+:[1-9][0-9]*', entry) for entry in
            schrodinger_stage_hosts_fn(config)['glide_host'].split())),
        "elite_count": int(config.get("elite-count", 30)),
        "elite_best_count": int(config.get("elite-best-count", 10)),
        "elite_diverse_count": int(config.get("elite-diverse-count", 20)),
        "elite_candidate_pool": int(config.get("elite-candidate-pool", 200)),
        "elite_tl_epochs": int(config.get("elite-tl-epochs", 3)),
        "prime_gbsa_elite_count": int(config.get("prime-gbsa-elite-count", 10)),
        "prime_gbsa_flexdist": prime_gbsa_flexdist_fn(config),
        **fep_settings_fn(config),
    }


def _chemistry_and_ligprep_fields(
    config: dict[str, Any],
    base: Path,
    synthetic_enabled: bool,
    aizynth_config: Path | None,
    aizynth_cli: str,
    remote_aizynth: dict[str, str] | None,
    aizynth_process_count_fn: Any,
    sa_score_process_count_fn: Any,
    sa_accepted_ratio_fn: Any,
) -> dict[str, Any]:
    """Build synthetic-feasibility, receptor, and LigPrep parameter fields."""
    return {
        "synthetic_feasibility_enabled": synthetic_enabled,
        "aizynth_config": aizynth_config,
        "aizynth_cli": aizynth_cli,
        "aizynth_nproc": aizynth_process_count_fn(config),
        "sa_score_cpus": sa_score_process_count_fn(config),
        "sa_accepted_ratio": sa_accepted_ratio_fn(config),
        "remote_aizynth": remote_aizynth,
        "prime_gbsa_receptor": (
            _resolve_local_path(base, config["prime-gbsa-receptor"])
            if config.get("prime-gbsa-receptor")
            else None
        ),
        "ligprep_ph": float(config.get("ligprep-ph", 7.4)),
        "ligprep_pht": float(config.get("ligprep-pht", 1.0)),
        "ligprep_max_states": int(config.get("ligprep-max-states", 2)),
        "ligprep_max_stereo": int(config.get("ligprep-max-stereo", 1)),
        "ligprep_ring_confs": int(config.get("ligprep-ring-confs", 1)),
    }


def load_project_toml(path: str | Path) -> dict[str, Any]:
    filename = Path(path).expanduser().resolve()

    with filename.open("rb") as f:
        config = tomllib.load(f)

    from graft.config import generation_settings
    generation = generation_settings(config, filename.parent)
    _validate_required_project_keys(config, generation['generation_method'])

    base = filename.parent
    from graft.config import remote_reinvent_settings, remote_aizynth_settings, aizynth_process_count, sa_score_process_count, sa_accepted_ratio, elite_mcs, elite_mcs_fixed
    remote_reinvent = (remote_reinvent_settings(config)
                       if generation['generation_method'] == 'reinvent4' else None)
    remote_aizynth = remote_aizynth_settings(config)

    project = _validated_project_name(config, filename)
    synthetic_enabled, aizynth_config, aizynth_cli = _resolve_aizynth_inputs(
        config, base, remote_aizynth
    )

    output = _resolve_local_path(base, config["out-dir"])
    from graft.config import prime_gbsa_license_retry_settings, schrodinger_cpu_settings, schrodinger_stage_hosts, glide_job_timeout, amber_settings, log_level, prime_gbsa_flexdist, fep_settings, debug_settings, distribution_settings, md_gbsa_settings
    from graft.config import prime_gbsa_local_settings, submission_installation, attraction_point_settings
    settings = {
        **attraction_point_settings(config),
        **glide_local_settings(config),
        **second_server_settings(config),
        **prime_gbsa_local_settings(config),
        **distribution_settings(config),
        **md_gbsa_settings(config, base),
        **generation,
        **amber_settings(config, base),
        **prime_gbsa_license_retry_settings(config),
        **schrodinger_cpu_settings(config),
        **schrodinger_stage_hosts(config),
        "toml_file": filename,
        "schrodinger_license_servers": validate_license_servers(config.get('schrodinger-license-servers')),
        "submission_schrodinger": submission_installation(config, base),
        "log_level": log_level(config),
    }
    settings.update(_project_run_and_path_fields(
        config, base, output, project, generation, remote_reinvent, elite_mcs, elite_mcs_fixed,
    ))
    settings.update(_docking_and_elite_fields(
        config, glide_job_timeout, schrodinger_stage_hosts, prime_gbsa_flexdist, fep_settings,
    ))
    settings.update(_chemistry_and_ligprep_fields(
        config, base, synthetic_enabled, aizynth_config, aizynth_cli, remote_aizynth,
        aizynth_process_count, sa_score_process_count, sa_accepted_ratio,
    ))
    return debug_settings(config, settings)



def remote_aizynth_settings(config: dict[str, Any]) -> dict[str, str] | None:
    """AiZynthFinder environment, configuration and work paths belong to SSH host."""
    host = str(config.get("aizynth-ssh-host", "")).strip()
    if not host:
        return None
    if host.startswith("-") or any(c.isspace() for c in host):
        raise ValueError("aizynth-ssh-host must be an SSH hostname or alias")
    settings = {
        "host": host,
        "env": str(config.get("aizynth-remote-env", "")),
        "work_dir": str(config.get("aizynth-remote-work-dir", "")),
        "config": str(config.get("aizynth-config", "")),
    }
    for key in ("env", "work_dir", "config"):
        if not settings[key].startswith("/"):
            raise ValueError(f"AiZynthFinder remote {key} must be an absolute remote path")
    return settings


def configure_project(
    path: str | Path, schrodinger: str | Path | None = None
) -> SimpleNamespace:
    from graft import _core
    return _core.configure_project(path, Path(schrodinger) if schrodinger else None)
