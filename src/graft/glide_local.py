"""Prime Glide transport; SQLite and scientific result handling stay in the worker.

A shared stage directory preserves native launch paths across SSH and restarts.
The pinned client routes only Glide and JobServer commands to Prime; preparation
and pose validation continue through the existing local installation.
"""
import json
import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import uuid

from graft.paths import stage_directory
from graft.md_gbsa_native import save


def backend_settings(suite):
    marker = Path(suite) / 'graft-glide-backend.json'
    return json.loads(marker.read_text()) if marker.is_file() else None


def remote_command(settings, program, arguments, cwd):
    from graft.config import schrodinger_license_servers
    arguments = [str(x) for x in arguments]
    if program == 'glide':
        arguments[0] = str(Path(arguments[0]).resolve())
    if program == 'jsc' and (not arguments or arguments[0] != 'download'):
        cwd = '/'
    servers = schrodinger_license_servers() if settings.get('forward_project_licenses', True) else None
    license_export = ' SCHRODINGER_LICENSE_SERVERS='+shlex.quote(servers) if servers is not None else ''
    command = ('export SCHRODINGER='+shlex.quote(settings['remote_suite'])+license_export+
               '; cd '+shlex.quote(str(Path(cwd).resolve()))+' && exec '+
               shlex.join([settings['remote_suite']+'/'+program, *arguments]))
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', settings['host'], command]


def register(suite, *, replace=None):
    import fcntl
    import tempfile
    from graft.schrodinger_guard import local_glide_registry
    lockfile = Path(tempfile.gettempdir()) / f'graft-schrodinger-submit-{os.getuid()}.lock'
    with lockfile.open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        path = local_glide_registry()
        original = json.loads(path.read_text()) if path.exists() else []
        saved = list(original)
        if replace is not None:
            saved = [item for item in saved if item != str(Path(replace).resolve())]
        value = str(Path(suite).resolve())
        if value not in saved:
            saved.append(value)
        if saved != original:
            path.parent.mkdir(parents=True, exist_ok=True)
            save(path, saved)


def register_monitor(settings, *, replace=None):
    """Keep the native endpoint monitor outside movable project output trees."""
    from graft.schrodinger_guard import local_glide_registry
    identity = hashlib.sha256(json.dumps(settings,sort_keys=True).encode()).hexdigest()
    root = local_glide_registry().parent/'glide-monitors'/identity
    root.mkdir(parents=True,exist_ok=True)
    suite = root/'client'
    existing = backend_settings(suite)
    if existing is not None and existing != settings:
        raise RuntimeError('Saved Prime Glide monitor settings changed; submissions withheld')
    if existing is None or not all((suite/name).is_file() for name in ('jsc','glide','run')):
        suite = _client(root,settings)
    register(suite,replace=replace)
    return suite


def _client(root, settings, *, programs=('glide',)):
    suite = root / 'client'
    suite.mkdir(exist_ok=True)
    save(suite / 'graft-glide-backend.json', settings)
    local = Path(settings['local_suite'])
    for item in local.iterdir():
        target = suite / item.name
        if item.name not in {*programs, 'jsc', 'run'} and not target.exists() and not target.is_symlink():
            target.symlink_to(item)
    # Standalone scripts retain the backend even when glide_local is disabled.
    source = Path(__file__).resolve()
    for program in (*programs, 'jsc'):
        path = suite / program
        path.write_text('#!'+sys.executable+'\nimport os, runpy, sys\n'+
            'scope = runpy.run_path('+repr(str(source))+')\n'+
            'settings = scope["backend_settings"]('+repr(str(suite))+')\n'+
            'cmd = scope["remote_command"](settings, '+repr(program)+', sys.argv[1:], os.getcwd())\n'+
            'os.execvp(cmd[0], cmd)\n')
        path.chmod(0o700)
    run = suite / 'run'
    run.write_text('#!/bin/sh\nexec '+shlex.quote(str(local/'run'))+' "$@"\n')
    run.chmod(0o700)
    return suite


def configure_backend(args, iteration):
    """Select once per iteration; never migrate a saved native submission."""
    directory = stage_directory(args.output, iteration, 'glide')
    marker = directory / 'prime-backend.json'
    if directory.is_symlink() and 'graft-glide-' in str(directory.readlink()) and not marker.is_file():
        raise RuntimeError('Saved shared Prime Glide directory missing; no recreation/resubmission')
    if marker.is_file():
        settings = json.loads(marker.read_text())
        suite = Path(settings['client'])
        if backend_settings(suite) != settings['transport']:
            raise RuntimeError('Saved Prime Glide client missing or changed; retain native jobs')
    elif not getattr(args, 'glide_local', False):
        return
    elif directory.exists() and any(directory.iterdir()):
        # Even without a parent record, a frozen queue or uncertain launch must
        # keep its original execution location. Finish this iteration there.
        print('Glide: retaining existing iteration backend; glide_local applies to a fresh iteration.', flush=True)
        return
    else:
        root = Path(args.glide_local_work_dir) / ('graft-glide-'+uuid.uuid4().hex)
        root.mkdir(parents=True)
        token = uuid.uuid4().hex
        check = root/'shared-check'
        check.write_text(token)
        from graft.md_gbsa import ssh
        if ssh(args.glide_local_host, 'cat '+shlex.quote(str(check))).strip() != token:
            raise RuntimeError('Prime cannot see the same shared Glide directory')
        transport = dict(host=args.glide_local_host, remote_suite=args.glide_local_schrodinger,
                         local_suite=str(args.schrodinger), shared_root=str(root.resolve()),
                         remote_root=ssh(args.glide_local_host, 'cd '+shlex.quote(str(root))+' && pwd -P').strip())
        suite = _client(root, transport)
        # Query only; incompatible or absent native localhost cannot create an intent.
        from graft.schrodinger_guard import verify_submission_host
        verify_submission_host(suite, 'localhost')
        grid = root/'grid.zip'
        shutil.copy2(args.grid, grid)
        shared = root/'06-glide'
        shared.mkdir()
        settings = dict(client=str(suite), transport=transport, grid=str(grid),
                        host='localhost', cpus=getattr(args, 'glide_cpus', None) or 1)
        save(shared/'prime-backend.json', settings)
        directory.parent.mkdir(parents=True, exist_ok=True)
        if directory.exists():
            directory.rmdir()  # Only an empty directory can be replaced.
        directory.symlink_to(shared, target_is_directory=True)
    register(suite)
    args.glide_local_iteration = iteration
    args.schrodinger = suite
    args.grid = Path(settings['grid'])
    args.glide_host = settings['host']
    args.glide_cpus = settings['cpus']
    args.glide_shared_queue = True
    # This is the Glide worker's own namespace, not the supervisor's settings.
    args.use_slurm = False
    print(f'Glide: Prime {settings["transport"]["host"]}, '
          f'HOST=localhost:{args.glide_cpus}, suite={settings["transport"]["remote_suite"]}.', flush=True)


def _glide_builds(transport):
    from graft.md_gbsa import ssh
    local = subprocess.check_output([str(Path(transport['local_suite'])/'glide'), '-version'],
                                    text=True, timeout=30).strip()
    remote = ssh(transport['host'], shlex.join([transport['remote_suite']+'/glide', '-version']),
                 timeout=30).strip()
    pattern = r'Script version [0-9]+, Schrodinger python version [0-9]+'
    if any(re.fullmatch(pattern, value) is None for value in (local, remote)):
        raise RuntimeError('Cannot verify the Glide build on both servers')
    return local, remote


def configure_mixed_backend(args, iteration):
    """Pin both native backends before a fresh shared-queue iteration."""
    directory = stage_directory(args.output, iteration, 'glide')
    marker = directory/'mixed-glide-backend.json'
    requested = getattr(args, 'second_server', None)
    if marker.is_file():
        settings = json.loads(marker.read_text())
        transport = settings['transport']
        if (backend_settings(settings['suite']) != transport
                or str(Path(args.schrodinger).resolve()) != transport['local_suite']
                or not Path(transport['shared_root']).is_dir()):
            raise RuntimeError('Saved mixed Glide backend missing or changed; submissions retained')
        try:
            saved_builds = settings.get('builds') or [settings['build']] * 2
            args.glide_mixed_admission_blocked = _glide_builds(transport) != tuple(saved_builds)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            args.glide_mixed_admission_blocked = True
    elif requested is None:
        return
    else:
        from graft import database
        if ((directory.exists() and any(directory.iterdir()))
                or database.glide_shared_references(args.db_path, iteration)
                or database.glide_license_retries(args.db_path, iteration, pending_only=False)):
            print('Glide: retaining the existing iteration backend; second-server applies to a fresh iteration.',
                  flush=True)
            return
        if not args.use_slurm or args.glide_local or not args.glide_shared_queue:
            raise ValueError('Glide second-server requires the shared Slurm queue with glide-local disabled')
        from graft.config import schrodinger_job_options
        host = getattr(args, 'glide_host', args.host)
        if any(entry.split(':', 1)[0] == 'localhost' for entry in host.split()):
            raise ValueError('Glide second-server reserves localhost for the SSH backend')
        # Freeze the effective native options rather than recomputing them after a restart.
        primary = schrodinger_job_options(host, getattr(args, 'glide_cpus', None))[1]
        transport = dict(host=requested['host'], remote_suite=args.glide_local_schrodinger,
                         local_suite=str(Path(args.schrodinger).resolve()), forward_project_licenses=False)
        local, remote = _glide_builds(transport)
        root = Path(requested['directory']) / ('graft-glide-mixed-'+uuid.uuid4().hex)
        root.mkdir(mode=0o700)
        check = root/'shared-check'
        token = uuid.uuid4().hex
        check.write_text(token)
        from graft.md_gbsa import ssh
        if ssh(transport['host'], 'cat '+shlex.quote(str(check)), timeout=30).strip() != token:
            raise RuntimeError('Glide second-server cannot read the same shared directory')
        canonical = ssh(transport['host'], 'cd '+shlex.quote(str(root))+' && pwd -P', timeout=30).strip()
        if canonical != str(root.resolve()):
            raise RuntimeError('Glide second-server requires the same canonical shared path on both servers')
        transport.update(shared_root=str(root.resolve()), remote_root=canonical)
        suite = _client(root, transport)
        from graft.schrodinger_guard import verify_submission_host
        verify_submission_host(suite, 'localhost')
        settings = dict(suite=str(suite), transport=transport, cpus=requested['cpus'],
                        primary=primary, builds=[local, remote])
        directory.mkdir(parents=True, exist_ok=True)
        save(marker, settings)
        print(f'Glide mixed builds: Slurm={local}; {requested["host"]}={remote}.', flush=True)
    register(settings['suite'])
    args.glide_mixed_backend = settings
    args.use_slurm = True
    args.glide_shared_queue = True
    if getattr(args, 'glide_mixed_admission_blocked', False):
        print('Glide: saved mixed builds could not be verified; collecting saved jobs only.', flush=True)
