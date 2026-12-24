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
    def remote(path):
        local = Path(path).resolve()
        shared = settings.get('shared_root')
        if shared and local.is_relative_to(shared):
            return str(Path(settings.get('remote_root', shared)) / local.relative_to(shared))
        return str(local)

    if program == 'glide':
        arguments[0] = remote(arguments[0])
    elif program == 'ligprep':
        for option in ('-ismi', '-omae'):
            if option in arguments:
                index = arguments.index(option) + 1
                arguments[index] = remote(arguments[index])
    if program == 'jsc' and (not arguments or arguments[0] != 'download'):
        cwd = '/'
    servers = schrodinger_license_servers() if settings.get('forward_project_licenses', True) else None
    license_export = ' SCHRODINGER_LICENSE_SERVERS='+shlex.quote(servers) if servers is not None else ''
    command = ('export SCHRODINGER='+shlex.quote(settings['remote_suite'])+license_export+
               '; cd '+shlex.quote(remote(cwd))+' && exec '+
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
    local = subprocess.check_output([str(Path(transport['local_suite'])/'glide'), '-version'],
                                    text=True, timeout=30).strip()
    if re.fullmatch(r'Script version [0-9]+, Schrodinger python version [0-9]+', local) is None:
        raise RuntimeError('Cannot verify the Glide build on both servers')
    return local, _remote_glide_build(transport)


def _remote_glide_build(transport):
    from graft.md_gbsa import ssh
    remote = ssh(transport['host'], shlex.join([transport['remote_suite']+'/glide', '-version']),
                 timeout=30).strip()
    if re.fullmatch(r'Script version [0-9]+, Schrodinger python version [0-9]+', remote) is None:
        raise RuntimeError('Cannot verify the second-server Glide build')
    return remote


def _new_mixed_backend(args, server):
    from graft.second_server import remote_path, shared_directory
    from graft.schrodinger_guard import verify_submission_host

    transport = dict(host=server['host'], remote_suite=args.glide_local_schrodinger,
                     local_suite=str(Path(args.schrodinger).resolve()), forward_project_licenses=False)
    build = _remote_glide_build(transport)
    root = shared_directory(server, 'glide-mixed')
    transport.update(shared_root=str(root), remote_root=str(remote_path(root)))
    suite = _client(root, transport)
    verify_submission_host(suite, 'localhost')
    print(f'Glide second-server build: {server["host"]}={build}.', flush=True)
    return dict(suite=str(suite), transport=transport, cpus=server['cpus'], primary='', builds=[build])


def configure_mixed_backend(args, iteration):
    """Pin each SSH endpoint and keep routing older attempts by their saved links."""
    directory = stage_directory(args.output, iteration, 'glide')
    marker = directory/'mixed-glide-backend.json'
    first = getattr(args, 'second_server', None)
    requested = getattr(args, 'second_servers', None) or ([first] if first else [])
    if (directory/'prime-backend.json').is_file():
        return  # Recover the existing dedicated SSH Glide backend.
    blocked = False
    if marker.is_file():
        settings = json.loads(marker.read_text())
        endpoints = [settings, *settings.get('additional', [])]
        for endpoint in endpoints:
            transport = endpoint['transport']
            if (backend_settings(endpoint['suite']) != transport
                    or str(Path(args.schrodinger).resolve()) != transport['local_suite']
                    or not Path(transport['shared_root']).is_dir()):
                raise RuntimeError('Saved mixed Glide backend missing or changed; submissions retained')
            try:
                builds = endpoint.get('builds') or [endpoint['build']] * 2
                actual = ([_remote_glide_build(transport)] if requested or not endpoint['primary']
                          else list(_glide_builds(transport)))
                if actual != builds[-len(actual):]:
                    blocked = True
            except (OSError, RuntimeError, subprocess.SubprocessError):
                blocked = True
        saved_hosts = {endpoint['transport']['host'] for endpoint in endpoints}
        pending = [server for server in requested if server['host'] not in saved_hosts]
    elif requested:
        if directory.is_symlink():
            raise RuntimeError('Saved shared Glide directory missing its backend marker')
        settings = _new_mixed_backend(args, requested[0])
        directory.mkdir(parents=True, exist_ok=True)
        save(marker, settings)
        pending = requested[1:]
    else:
        return

    if not blocked and pending:
        try:
            for server in pending:
                endpoint = _new_mixed_backend(args, server)
                settings.setdefault('additional', []).append(endpoint)
                save(marker, settings)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            blocked = True
            print(f'Glide: new SSH endpoint preflight pending: {exc}', flush=True)
    for endpoint in [settings, *settings.get('additional', [])]:
        register(endpoint['suite'])
    args.glide_mixed_backend = settings
    args.glide_second_only = bool(requested) or not settings['primary']
    args.glide_shared_queue = True
    if not args.glide_second_only:
        args.use_slurm = True  # Preserve command options for historical mixed queues.
    args.glide_mixed_admission_blocked = blocked
    if blocked:
        print('Glide: mixed endpoints could not be verified; collecting saved jobs only.', flush=True)
