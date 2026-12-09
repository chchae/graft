"""Native/reference parity on artificial geometries, not affinity validation."""
import importlib
import json
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from graft.chemistry.combichem3d import _sterics
from graft.chemistry.combichem3d.clashes import BumpChecker
from graft.chemistry.combichem3d.repulsion import ReceptorRepulsion


@pytest.fixture
def native():
    return pytest.importorskip('graft.chemistry.combichem3d._sterics_rs')


def mol(smiles, xyz):
    m = Chem.MolFromSmiles(smiles)
    c = Chem.Conformer(m.GetNumAtoms())
    for i, p in enumerate(xyz):
        c.SetAtomPosition(i, p)
    m.AddConformer(c)
    return m


def cfg(**overrides):
    return {'include-hydrogens': False, 'overlap-tolerance': .4,
            'maximum-receptor-clashes': 0, 'maximum-internal-clashes': 0,
            'one-four-policy': 'exclude', 'one-four-scale': .5, **overrides}


def assert_report(actual, expected):
    assert actual.keys() == expected.keys()
    for key in ['passed', 'receptor_clashes', 'internal_clashes']:
        assert actual[key] == expected[key]
    for key in ['receptor_max_overlap', 'internal_max_overlap']:
        assert actual[key] == pytest.approx(expected[key], abs=2e-14)
    for key in ['examples', 'internal_examples']:
        assert len(actual[key]) == len(expected[key])
        for a, e in zip(actual[key], expected[key]):
            assert a.keys() == e.keys()
            for field in a:
                if field == 'overlap':
                    assert a[field] == pytest.approx(e[field], abs=2e-14)
                else:
                    assert a[field] == e[field]


@pytest.mark.parametrize('policy', ['exclude', 'include', 'scaled'])
@pytest.mark.parametrize('hydrogens', [False, True])
@pytest.mark.parametrize('seed', [0, 1, 2, 3])
def test_clash_report_matches_reference(native, policy, hydrogens, seed):
    rng = np.random.default_rng(seed)
    # Ring, disconnected component, heteroatoms and explicit hydrogen topology.
    ligand = Chem.AddHs(Chem.MolFromSmiles('CCN1CCOCC1.CCCCC'))
    c = Chem.Conformer(ligand.GetNumAtoms())
    for i, p in enumerate(rng.normal(size=(ligand.GetNumAtoms(), 3)) * 3):
        c.SetAtomPosition(i, p)
    ligand.AddConformer(c)
    receptor = mol('.'.join(['C', 'N', 'O', '[Ne]'] * 12), rng.normal(size=(48, 3)) * 5)
    checker = BumpChecker(receptor, cfg(**{'one-four-policy': policy, 'include-hydrogens': hydrogens,
                                        'maximum-receptor-clashes': 3, 'maximum-internal-clashes': 2}))
    assert checker._native is not None
    assert_report(checker.check(ligand), checker._check_python(ligand))


@pytest.mark.parametrize('x', [0., -4., 4., 3., np.nextafter(3., 0.), np.nextafter(3., 4.), 50.])
def test_overlap_tolerance_and_grid_boundaries(native, x):
    checker = BumpChecker(mol('C', [(0., 0., 0.)]), cfg())
    ligand = mol('C', [(x, 0., 0.)])
    assert_report(checker.check(ligand), checker._check_python(ligand))


def test_report_has_exact_counts_and_order_beyond_eight_examples(native):
    ligand = mol('.'.join(['C'] * 14), np.zeros((14, 3)))
    receptor = mol('.'.join(['O'] * 20), np.zeros((20, 3)))
    checker = BumpChecker(receptor, cfg())
    report = checker.check(ligand)
    assert report['receptor_clashes'] == 280
    assert report['internal_clashes'] == 91
    assert len(report['examples']) == len(report['internal_examples']) == 8
    assert_report(report, checker._check_python(ligand))


@pytest.mark.parametrize('seed', range(4))
@pytest.mark.parametrize('hydrogens', [False, True])
def test_repulsion_energy_gradient_and_moving_neighbours(native, seed, hydrogens):
    rng = np.random.default_rng(seed)
    ligand = Chem.AddHs(Chem.MolFromSmiles('CCCO'))
    c = Chem.Conformer(ligand.GetNumAtoms())
    for i, p in enumerate(rng.normal(size=(ligand.GetNumAtoms(), 3))):
        c.SetAtomPosition(i, p)
    ligand.AddConformer(c)
    receptor = mol('.'.join(['C', 'O', 'N'] * 30), rng.normal(size=(90, 3)) * 3)
    checker = BumpChecker(receptor, cfg(**{'include-hydrogens': hydrogens}))
    penalty = ReceptorRepulsion(ligand, checker, 100.)
    assert penalty._native is not None
    before = checker.xyz.copy()
    for shift in [0., 15., -2., 0.]:
        xyz = np.array(ligand.GetConformer().GetPositions()) + shift
        e, g = penalty.energy_gradient(xyz)
        reference_e, reference_g = penalty._energy_gradient_python(xyz)
        assert e == pytest.approx(reference_e, rel=5e-14, abs=1e-10)
        np.testing.assert_allclose(g, reference_g, rtol=5e-13, atol=1e-10)
        assert np.isfinite(e) and np.isfinite(g).all()
        assert np.array_equal(checker.xyz, before)
        if not hydrogens:
            assert not g[ligand.GetNumHeavyAtoms():].any()
    for axis in range(3):
        xyz = np.array(ligand.GetConformer().GetPositions())
        plus, minus = xyz.copy(), xyz.copy()
        plus[0, axis] += 1e-5
        minus[0, axis] -= 1e-5
        numeric = (penalty.energy_gradient(plus)[0] - penalty.energy_gradient(minus)[0]) / 2e-5
        assert penalty.energy_gradient(xyz)[1][0, axis] == pytest.approx(numeric, abs=2e-5)


def test_coincident_coordinates_and_cutoff(native):
    checker = BumpChecker(mol('C', [(0., 0., 0.)]), cfg())
    penalty = ReceptorRepulsion(mol('C', [(0., 0., 0.)]), checker, 100.)
    for x in [0., 3.4, np.nextafter(3.4, 0.), np.nextafter(3.4, 4.)]:
        xyz = np.array([[x, 0., 0.]])
        a, g = penalty.energy_gradient(xyz)
        b, h = penalty._energy_gradient_python(xyz)
        assert a == pytest.approx(b, abs=1e-12)
        np.testing.assert_allclose(g, h, atol=1e-12)


def test_unbuilt_source_uses_reference_without_swallowing_broken_library(monkeypatch):
    def missing(name):
        raise ModuleNotFoundError(name=name)
    original = importlib.import_module
    monkeypatch.setattr(importlib, 'import_module', missing)
    try:
        importlib.reload(_sterics)
        assert _sterics.native is None and _sterics.identity() == {'backend': 'python'}
        checker = BumpChecker(mol('C', [(0., 0., 0.)]), cfg())
        assert checker._native is None
        penalty = ReceptorRepulsion(mol('C', [(1., 0., 0.)]), checker, 100.)
        assert penalty._native is None
        xyz = np.array([[1., 0., 0.]])
        actual, grad = penalty.energy_gradient(xyz)
        expected, reference_grad = penalty._energy_gradient_python(xyz)
        assert actual == expected
        np.testing.assert_array_equal(grad, reference_grad)
        assert_report(checker.check(mol('C', [(1., 0., 0.)])),
                      checker._check_python(mol('C', [(1., 0., 0.)])))
        def broken(name):
            raise ImportError('incompatible native ABI')
        monkeypatch.setattr(importlib, 'import_module', broken)
        with pytest.raises(ImportError, match='incompatible native ABI'):
            importlib.reload(_sterics)
    finally:
        monkeypatch.setattr(importlib, 'import_module', original)
        importlib.reload(_sterics)


def test_native_rejects_invalid_inputs_instead_of_panicking(native):
    receptor = native.Receptor(np.zeros((1, 3)), np.ones(1))
    with pytest.raises(ValueError, match=r'^Expected finite \(n, 3\) coordinates$'):
        native.Receptor(np.full((1, 3), np.nan), np.ones(1))
    with pytest.raises(ValueError, match=r'^Expected one finite positive radius per atom$'):
        native.Receptor(np.zeros((1, 3)), np.array([-1.]))
    with pytest.raises(ValueError, match=r'^Invalid ligand indices or repulsion strength$'):
        receptor.energy_gradient(np.zeros((1, 3)), [2], np.ones(1), 100.)
    with pytest.raises(ValueError, match=r'^Invalid ligand topology$'):
        receptor.check(np.zeros((1, 3)), np.ones(1), [0], [[2]], .4, 'exclude', .5, 0, 0)
    with pytest.raises(ValueError, match=r'^Expected finite \(n, 3\) coordinates$'):
        receptor.energy_gradient(np.full((1, 3), np.nan), [0], np.ones(1), 100.)


def test_noncontiguous_arrays_and_thread_safe_calls(native):
    from concurrent.futures import ThreadPoolExecutor
    receptor = native.Receptor(np.zeros((1, 6))[:, ::2], np.ones(2)[::2])
    xyz = np.zeros((2, 6))[:, ::2]
    def evaluate(_):
        return receptor.energy_gradient(xyz, [0, 1], np.ones(4)[::2], 100.)
    expected = evaluate(0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for e, g in pool.map(evaluate, range(32)):
            assert e == expected[0]
            np.testing.assert_array_equal(g, expected[1])


def test_binary_identity_is_frozen_and_remote_mismatch_fails(native, monkeypatch):
    import io
    from graft.chemistry.combichem3d.output import versions
    from graft.stages.combichem_compute import serve
    before = versions()
    assert before['sterics']['backend'] == 'rust'
    original = Path.read_bytes
    def changed(path):
        data = original(path)
        return data + b'changed' if path == Path(native.__file__) else data
    monkeypatch.setattr(Path, 'read_bytes', changed)
    assert versions()['sterics'] != before['sterics']
    with pytest.raises(RuntimeError, match='versions differ'):
        serve(io.StringIO(json.dumps({'runtime-versions': before}) + '\n'), io.StringIO())


@pytest.mark.parametrize('field', ['MMFF', 'UFF'])
def test_real_optimization_matches_reference_preserving_fixed_coordinates(native, field, monkeypatch):
    from graft.chemistry.combichem3d.search import optimize
    ligand = Chem.AddHs(Chem.MolFromSmiles('CCCC'))
    assert AllChem.EmbedMolecule(ligand, randomSeed=37) >= 0
    for atom in ligand.GetAtoms():
        atom.SetProp('_mn_uid', str(atom.GetIdx()))
    fixed = {'0': list(ligand.GetConformer().GetAtomPosition(0))}
    point = np.array(ligand.GetConformer().GetAtomPosition(3)); point[1] += 1.8
    receptor = mol('[Ne]', [point])
    settings = cfg(**{'force-field': field, 'core-constraint': 'fixed', 'restraint-force': 100.,
                      'receptor-repulsion-strength': 100., 'optimization-iterations': 1000})
    fast, reference = Chem.Mol(ligand), Chem.Mol(ligand)
    checker = BumpChecker(receptor, settings)
    fast_kind, fast_energy, fast_report = optimize(fast, fixed, settings, checker=checker)
    monkeypatch.setattr(_sterics, 'native', None)
    reference_checker = BumpChecker(receptor, settings)
    ref_kind, ref_energy, ref_report = optimize(reference, fixed, settings, checker=reference_checker)
    assert fast_kind == ref_kind == field
    assert fast_report['converged'] == ref_report['converged']
    assert fast_energy == pytest.approx(ref_energy, abs=1e-5)
    assert fast_report['receptor_repulsion_energy'] == pytest.approx(ref_report['receptor_repulsion_energy'], abs=1e-5)
    np.testing.assert_allclose(fast.GetConformer().GetPositions(), reference.GetConformer().GetPositions(), atol=2e-5)
    assert list(fast.GetConformer().GetAtomPosition(0)) == fixed['0']
    assert_report(checker.check(fast), reference_checker.check(fast))


def test_rust_binary_change_invalidates_slurm_submission(native, monkeypatch, tmp_path):
    from graft.stages.combichem_slurm import signature
    config = tmp_path/'growth.toml'; config.write_text('# synthetic identity test\n')
    settings = {'config-path': str(config), 'out-dir': str(tmp_path/'output')}
    original = signature(settings, [])
    before = Path.read_bytes
    def changed(path):
        data = before(path)
        return data + b'changed' if path == Path(native.__file__) else data
    monkeypatch.setattr(Path, 'read_bytes', changed)
    assert signature(settings, []) != original


@pytest.mark.parametrize('policy', ['exclude', 'include', 'scaled', 'legacy-unknown'])
def test_native_keyword_api_and_count_limits_survive_refactoring(native, policy):
    xyz = np.zeros((1, 3))
    radii = np.ones(1)
    receptor = native.Receptor(xyz=xyz, rs=radii)
    report = receptor.check(xyz=xyz, rs=radii, indices=[0], adjacency=[[]],
                            tolerance=.4, policy=policy, scale=.5,
                            maximum_receptor=1, maximum_internal=0)
    assert report['passed'] is True
    assert report['receptor_clashes'] == 1
    assert report['internal_clashes'] == 0
    assert report['examples'] == [{'ligand_atom': 0, 'receptor_atom': 0, 'overlap': 2.}]
    energy, gradient = receptor.energy_gradient(xyz=xyz, indices=[0], rs=radii, strength=100.)
    assert energy == pytest.approx(50. * (2. - 1e-6) ** 2)
    np.testing.assert_array_equal(gradient, xyz)


@pytest.mark.parametrize('xyz, radii, message', [
    (np.zeros((1, 2)), np.ones(1), 'Expected finite (n, 3) coordinates'),
    (np.zeros((0, 3)), np.ones(0), 'Receptor policy retained no atoms'),
    (np.zeros((1, 3)), np.ones(0), 'Expected one finite positive radius per atom'),
])
def test_native_constructor_preserves_validation_errors(native, xyz, radii, message):
    with pytest.raises(ValueError) as error:
        native.Receptor(xyz, radii)
    assert str(error.value) == message
