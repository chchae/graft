import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import sysconfig
import traceback

root = Path(__file__).resolve().parent
host = socket.gethostname().split('.')[0]
report = dict(host=host, slurm_job_id=os.environ.get('SLURM_JOB_ID'),
              slurm_node=os.environ.get('SLURMD_NODENAME'),
              executable=sys.executable, python=sys.version,
              soabi=sysconfig.get_config_var('SOABI'), machine=platform.machine(),
              libc=platform.libc_ver())
try:
    assert report['slurm_job_id'] and report['slurm_node'], 'Not running on an allocated Slurm node'
    expected = json.loads((root/'expected.json').read_text())
    import numpy as np
    from graft.chemistry.combichem3d._sterics import native, identity
    from graft.chemistry.combichem3d.output import versions
    assert native is not None, 'Rust backend missing; Python fallback is not accepted'
    report.update(binary=native.__file__, identity=identity(), versions=versions())
    assert report['identity']['backend'] == 'rust'
    assert report['executable'] == expected['executable'], 'Python executable differs'
    assert report['soabi'] == expected['soabi'], 'Python ABI differs'
    assert report['binary'] == expected['binary'], 'Shared binary path differs'
    assert report['versions'] == expected['versions'], 'Runtime versions or native SHA256 differ'
    cpuinfo = Path('/proc/cpuinfo').read_text()
    report['cpu_model'] = next((line.split(':', 1)[1].strip() for line in cpuinfo.splitlines() if line.startswith('model name')), 'unknown')
    linked = subprocess.run(['ldd', native.__file__], text=True, capture_output=True, check=True)
    report['ldd'] = linked.stdout
    assert 'not found' not in linked.stdout, 'Unresolved dynamic library'
    receptor = native.Receptor(np.zeros((1, 3)), np.ones(1))
    checks = 0
    for x in [0., 1., 2., 10.]:
        xyz = np.array([[x, 0., 0.]])
        clashes = receptor.check(xyz, np.ones(1), [0], [[]], .4, 'exclude', .5, 0, 0)
        assert clashes['receptor_clashes'] == int(2. - x > .4)
        assert clashes['internal_clashes'] == 0
        energy, gradient = receptor.energy_gradient(xyz, [0], np.ones(1), 100.)
        distance = np.sqrt(x*x + 1e-12)
        overlap = max(2. - distance, 0.)
        assert np.isclose(energy, 50. * overlap * overlap)
        np.testing.assert_allclose(gradient, [[-100. * overlap / distance * x, 0., 0.]], atol=1e-12)
        checks += 1
    report.update(status='passed', native_calculation_cases=checks)
except Exception as exc:
    report.update(status='failed', error=repr(exc), traceback=traceback.format_exc())
    raise
finally:
    (root/(host+'.json')).write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report, sort_keys=True), flush=True)
