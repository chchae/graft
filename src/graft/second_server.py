"""Shared files and SSH for existing stage-owned remote protocols."""
import json
from pathlib import Path
import shlex
import subprocess
import uuid



def weighted_shards(items, endpoints):
    """Partition ordered work by CPU budget, keeping one item per usable route."""
    endpoints = endpoints[:len(items)]
    total = sum(endpoint['cpus'] for endpoint in endpoints)
    start = weight = 0
    for i, endpoint in enumerate(endpoints):
        weight += endpoint['cpus']
        remaining = len(endpoints) - i - 1
        end = max(start + 1, min(len(items) - remaining, round(len(items) * weight / total)))
        yield endpoint, items[start:end]
        start = end

def ssh_command(host, command):
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', host, command]


def remote_path(path):
    """Map a coordinator NFS path to its exported path on the SSH server."""
    path = Path(path).resolve()
    # The work root can be selected before its run-specific directory exists.
    existing = next(parent for parent in (path, *path.parents) if parent.exists())
    try:
        mount = subprocess.run(['findmnt', '--json', '--target', str(existing),
                                '--output', 'TARGET,SOURCE,FSTYPE'], capture_output=True,
                               text=True, check=False, timeout=10)
    except FileNotFoundError:
        return path
    if mount.returncode == 0:
        for item in json.loads(mount.stdout)['filesystems']:
            if item['fstype'] not in ('nfs', 'nfs4'):
                continue
            export = item['source'].rsplit(':/', 1)
            if len(export) == 2:
                return Path('/'+export[1]) / path.relative_to(item['target'])
    return path


def shared_directory(settings, stage):
    root = (Path(settings['directory']) / f'graft-{stage}-{uuid.uuid4().hex}').resolve()
    root.mkdir(mode=0o700)
    marker = root/'shared-check'
    token = uuid.uuid4().hex
    marker.write_text(token)
    remote = remote_path(root)
    command = ' && '.join(('cd '+shlex.quote(str(remote)), 'cat shared-check'))
    reply = subprocess.check_output(ssh_command(settings['host'], command), text=True, timeout=30)
    if reply.splitlines() != [token]:
        raise RuntimeError(f'Second server cannot verify shared directory {root}')
    return root
