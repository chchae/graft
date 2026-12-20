"""Combine verified shards without dropping or renumbering prepared states."""
import json
from pathlib import Path
import re
import sys


def merge(output, manifest):
    from schrodinger import structure
    with structure.StructureWriter(output) as writer:
        for shard in json.loads(Path(manifest).read_text())['shards']:
            path = Path(shard['directory'])/'ligprep.maegz'
            allowed = set(shard['ids'])
            for mol in structure.StructureReader(str(path)):
                match = re.search(r'CMPID_(\d+)', mol.title or '')
                if match is None or int(match[1]) not in allowed:
                    raise ValueError(f'Unexpected LigPrep compound title {mol.title!r} in {path}')
                writer.append(mol)


if __name__ == '__main__':
    merge(sys.argv[1], sys.argv[2])
