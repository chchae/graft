"""Split one validated receptor/ligand PV for independent native Prime batches."""
from contextlib import ExitStack
import json
from pathlib import Path
import re
import sys


def split(source, request):
    from schrodinger import structure

    parts = json.loads(Path(request).read_text())
    routes = {cid: i for i, part in enumerate(parts) for cid in part['ids']}
    reader = iter(structure.StructureReader(source))
    receptor = next(reader)
    seen = set()
    with ExitStack() as stack:
        writers = [stack.enter_context(structure.StructureWriter(part['output'])) for part in parts]
        for writer in writers:
            writer.append(receptor)
        for ligand in reader:
            match = re.fullmatch(r'CMPID_(\d+)', ligand.title or '')
            cid = int(match[1]) if match else ligand.property.get('i_user_compound_id')
            if cid not in routes or cid in seen:
                raise ValueError(f'Unexpected or duplicated Prime input {cid}')
            writers[routes[cid]].append(ligand)
            seen.add(cid)
        if seen != routes.keys():
            raise ValueError(f'Missing Prime inputs: {sorted(routes.keys() - seen)}')


if __name__ == '__main__':
    split(*sys.argv[1:])
