"""Shared files and SSH for existing stage-owned remote protocols."""
from pathlib import Path
import shlex
import subprocess
import uuid


def ssh_command(host, command):
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', host, command]


def shared_directory(settings, stage):
    root = (Path(settings['directory']) / f'graft-{stage}-{uuid.uuid4().hex}').resolve()
    root.mkdir(mode=0o700)
    marker = root/'shared-check'
    token = uuid.uuid4().hex
    marker.write_text(token)
    command = ' && '.join(('cd '+shlex.quote(str(root)), 'pwd -P', 'cat shared-check'))
    reply = subprocess.check_output(ssh_command(settings['host'], command), text=True, timeout=30)
    if reply.splitlines() != [str(root), token]:
        raise RuntimeError(f'Second server cannot verify shared directory {root}')
    return root
