"""Native sterics selection and identity for frozen/local/remote calculations."""
import hashlib
from importlib import import_module
from pathlib import Path

try:
    native = import_module(__package__ + '._sterics_rs')
except ImportError as exc:
    # Only an unbuilt source tree may use the reference implementation. Broken
    # native libraries must fail visibly rather than silently changing backend.
    if isinstance(exc, ModuleNotFoundError) and exc.name == __package__ + '._sterics_rs':
        native = None
    else:
        raise


def identity():
    if native is None:
        return {'backend': 'python'}
    return {'backend': 'rust',
            'sha256': hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest()}
