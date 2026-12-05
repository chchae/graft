"""New pure chemistry entry points preserve original chemistry without core I/O."""
import subprocess
import sys

import pytest
from rdkit import Chem

from graft.chemistry import libinvent_decomposition as pure
from graft.chemistry.libinvent_decorations import assemble_pair,decompose


@pytest.mark.parametrize('smiles,scaffold',[
    ('Cc1ccccc1','[*:0]c1ccc([*:1])cc1'),
    ('c1ccccc1','[*:0]c1ccc([*:1])cc1'),
    ('C[C@H](O)CC','[*:0]C[C@H](O)CC[*:1]'),
    ('[13CH3]c1ccccc1','[*:0]c1ccc([*:1])cc1'),
    ('Cc1cc(N)ccc1','[*:0]c1ccc([*:1])cc1'),
    ('C1CCCCC1','[*:0]CC[*:1]'),
])
def test_pure_and_legacy_hydrogen_paths_preserve_full_identity(smiles,scaffold):
    result=pure.decompose_with_hydrogen(smiles,scaffold)
    assert result==decompose(smiles,scaffold)
    if result:
        assert assemble_pair(*result)==Chem.MolToSmiles(Chem.MolFromSmiles(smiles),isomericSmiles=True)


def test_pure_decomposition_and_refinement_import_never_load_workflow():
    code='''
import sqlite3,subprocess,sys
def forbidden(*a,**kw):raise AssertionError('Pure chemistry performed workflow I/O')
sqlite3.connect=forbidden
subprocess.run=forbidden
subprocess.Popen=forbidden
from graft.chemistry.libinvent_decomposition import decompose_with_hydrogen
from graft.chemistry.libinvent_decorations import assemble_pair
from graft.chemistry import libinvent_scaffold
pair=decompose_with_hydrogen('Cc1ccccc1','[*:0]c1ccc([*:1])cc1')
assert pair and assemble_pair(*pair)=='Cc1ccccc1'
assert not {'graft._core','graft.database','graft.config'} & sys.modules.keys()
'''
    subprocess.run([sys.executable,'-c',code],check=True,capture_output=True,text=True)
