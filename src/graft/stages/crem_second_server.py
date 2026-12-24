"""Stage-owned, pure CReM calculator pool on the configured second server."""
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import select
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from graft.second_server import remote_path, shared_directory, ssh_command

DEFAULT_PYTHON = '/home1/conda/envs/graft/bin/python'


def configure(args, folder, saved):
    from graft.stages.combichem_slurm import atomic_save
    marker = folder/'second-server-generate.json'
    if marker.is_file():
        return json.loads(marker.read_text())
    second = getattr(args, 'second_server', None)
    if not saved and second:
        servers = getattr(args, 'second_servers', None) or [second]
        settings = [dict(server, python=getattr(args, 'generate_second_python', DEFAULT_PYTHON))
                    for server in servers]
        if len(settings) == 1:
            settings = settings[0]
        atomic_save(marker, settings)
        return settings
    return None


def stage_inputs(cfg, root, remote):
    from graft.stages.combichem_3d import file_sha256
    paths = {}
    for key in ('receptor', 'reference-smiles', 'excluded-smiles-path'):
        source = Path(cfg[key])
        destination = root/(key+source.suffix)
        shutil.copyfile(source, destination)
        if file_sha256(source) != file_sha256(destination):
            raise RuntimeError(f'CReM input changed while staging {source}')
        paths[key] = str(remote/destination.name)
    library = Path(cfg['crem-db'])
    wal = library.with_name(library.name+'-wal')
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError('Mixed CReM requires an unchanged fragment library without a pending WAL')
    return dict(paths=paths, library=str(library), library_sha256=file_sha256(library))


@contextmanager
def calculators(cfg, second):
    servers = [second] if isinstance(second, dict) else second or []
    with ExitStack() as stack:
        for index, server in enumerate(servers, start=1):
            host = '127.0.0.1' if index == 1 else f'graft-ssh-pool-{index}'
            stack.enter_context(_calculator_pool(cfg, server, host))
        yield


@contextmanager
def _calculator_pool(cfg, second, host):
    from graft.stages.combichem_slurm import atomic_save
    root = shared_directory(second, 'generate')
    remote = remote_path(root)
    src = Path(__file__).resolve().parents[2]
    shutil.copytree(src/'graft', root/'graft',
                    ignore=shutil.ignore_patterns('__pycache__', '.DS_Store', '*.pyc'))
    allocation = cfg['slurm-allocated-hosts']
    if host in allocation:
        raise RuntimeError('Slurm node name conflicts with the CReM second-server pool')
    slot = root/host
    slot.mkdir(mode=0o700)
    (slot/'token').write_text(os.urandom(32).hex())
    request = dict(stage_inputs(cfg, root, remote), host=host, slots=second['cpus'],
                   job_id=cfg['slurm-job-id'], versions=cfg['runtime-versions'])
    atomic_save(root/'request.json', request)
    command = ('cd '+shlex.quote(str(remote))+' && export PYTHONPATH='+shlex.quote(str(remote))+
               ' OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 && exec '+
               shlex.join([second['python'], '-u', '-m', 'graft.stages.crem_second_server', str(remote)]))
    with tempfile.TemporaryDirectory(prefix='graft-ssh-', dir='/tmp') as control_dir, (root/'launcher.log').open('w') as log:
        control = str(Path(control_dir)/'socket')
        ssh = ssh_command(second['host'], command)
        process = subprocess.Popen([*ssh[:-2], '-M', '-S', control, '-o', 'ControlPersist=no', *ssh[-2:]],
                                   stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=log)
        link = Path(cfg['slurm-runtime-dir'])/'pools'/host
        try:
            ready, _, _ = select.select([process.stdout], [], [], 180)
            if not ready or process.stdout.readline().strip() != b'ready':
                raise RuntimeError(f'CReM second-server pool failed to start; see {root}/launcher.log')
            endpoint = json.loads((slot/'endpoint.json').read_text())
            if (endpoint['host'] != host or endpoint['job_id'] != request['job_id']
                    or endpoint['slots'] != second['cpus']):
                raise RuntimeError('Second-server calculator endpoint identity mismatch')
            # The compute port on primer is private. All local workers use a
            # loopback port on the coordinator carried by this SSH connection.
            with socket.socket() as reserved:
                reserved.bind(('127.0.0.1', 0))
                port = reserved.getsockname()[1]
            forward = f'127.0.0.1:{port}:127.0.0.1:{endpoint["port"]}'
            subprocess.run([*ssh[:-2], '-S', control, '-O', 'forward', '-L', forward, second['host']],
                           check=True, timeout=20, stderr=log)
            with socket.create_connection(('127.0.0.1', port), timeout=15):
                pass
            atomic_save(slot/'endpoint.json', dict(endpoint, address='127.0.0.1', port=port))
            if link.is_symlink():
                # Its remote pool cannot still own the launch lock after this
                # process reported readiness. Preserve the old path for audit.
                link.rename(link.with_name(host+'-'+link.readlink().parent.name))
            link.symlink_to(slot, target_is_directory=True)
            cfg['slurm-allocated-hosts'] = dict(allocation, **{host: second['cpus']})
            print(f'CReM calculators on {second["host"]}: slots={second["cpus"]}.', flush=True)
            yield
        finally:
            cfg['slurm-allocated-hosts'] = allocation
            process.stdin.close()  # EOF also shuts down the pool if the coordinator dies.
            try:
                code = process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=15)
                raise RuntimeError(f'CReM second-server pool failed to stop; see {root}/launcher.log')
            finally:
                process.stdout.close()
            if code != 0 and sys.exc_info()[0] is None:
                raise RuntimeError(f'CReM second-server pool failed; see {root}/launcher.log')


class CalculatorInput:
    """Remap the first protocol record to the verified staged input files."""
    def __init__(self, stream, paths):
        cfg = json.loads(stream.readline())
        self.initial = io.StringIO(json.dumps(dict(cfg, **paths))+'\n')
        self.stream = stream

    def readline(self):
        return self.initial.readline()

    def __iter__(self):
        return iter(self.stream)


def serve_connections(listener, directory, request):
    import hmac
    from graft.stages.combichem_compute import serve
    token = (directory/'token').read_text().strip()
    paths = dict(request['paths'], **{'crem-db': request['library']})
    while not (directory/'stop').exists():
        try:
            conn, _ = listener.accept()
        except TimeoutError:
            continue
        with conn:
            conn.settimeout(30)
            try:
                with conn.makefile('rw', encoding='utf-8') as stream:
                    if hmac.compare_digest(stream.readline(4096).strip(), token):
                        incoming = CalculatorInput(stream, paths)
                        conn.settimeout(None)
                        serve(incoming, stream)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass


def launch(root):
    from graft.chemistry.combichem3d.output import versions
    from graft.stages.combichem_3d import file_sha256
    from graft.stages.combichem_slurm import atomic_save
    from importlib.metadata import version
    request = json.loads((root/'request.json').read_text())
    slots = request['slots']
    directory = root/request['host']
    library = Path(request['library'])
    with (root.parent/'.graft-generate-pool.lock').open('a') as lock, socket.socket() as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        wal = library.with_name(library.name+'-wal')
        if ((wal.exists() and wal.stat().st_size) or file_sha256(library) != request['library_sha256']
                or versions() | {'crem': version('crem')} != request['versions']):
            raise RuntimeError('Second-server CReM library or calculator versions differ')
        if slots > len(os.sched_getaffinity(0)):
            raise ValueError('Second-server CReM CPU limit exceeds available cores')
        address = '127.0.0.1'
        listener.bind((address, 0))
        listener.listen(slots)
        listener.settimeout(1)
        workers = [multiprocessing.get_context('fork').Process(target=serve_connections,
                   args=(listener, directory, request)) for _ in range(slots)]
        started = []
        try:
            for worker in workers:
                worker.start()
                started.append(worker)
            atomic_save(directory/'endpoint.json', {
                'host': request['host'], 'address': address, 'port': listener.getsockname()[1],
                'job_id': request['job_id'], 'slots': slots})
            print('ready', flush=True)
            while not select.select([sys.stdin], [], [], .25)[0]:
                if any(worker.exitcode is not None for worker in started):
                    raise RuntimeError('Second-server CReM calculator exited early')
        finally:
            (directory/'stop').touch()
            deadline = time.monotonic()+10
            for worker in started:
                worker.join(max(0, deadline-time.monotonic()))
            for worker in started:
                if worker.is_alive():
                    worker.terminate()
                worker.join()
            if any(worker.exitcode != 0 for worker in started):
                raise RuntimeError('Second-server CReM calculator did not exit cleanly')


if __name__ == '__main__':
    launch(Path(sys.argv[1]))
