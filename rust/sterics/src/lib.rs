//! Fixed-receptor sterics only. RDKit, optimization and workflow stay in Python.
use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::{HashMap, VecDeque};

type Point = [f64; 3];
type Cell = (i64, i64, i64);
const CELL: f64 = 4.;

fn points(a: PyReadonlyArray2<'_, f64>) -> PyResult<Vec<Point>> {
    let a = a.as_array();
    if a.ncols() != 3 || !a.iter().all(|v| v.is_finite()) {
        return Err(PyValueError::new_err("Expected finite (n, 3) coordinates"));
    }
    Ok(a.rows().into_iter().map(|r| [r[0], r[1], r[2]]).collect())
}
fn radii(a: PyReadonlyArray1<'_, f64>, n: usize) -> PyResult<Vec<f64>> {
    let a = a.as_array();
    if a.len() != n || !a.iter().all(|v| v.is_finite() && *v > 0.) {
        return Err(PyValueError::new_err(
            "Expected one finite positive radius per atom",
        ));
    }
    Ok(a.to_vec())
}
fn cell(p: Point) -> Cell {
    (
        (p[0] / CELL).floor() as i64,
        (p[1] / CELL).floor() as i64,
        (p[2] / CELL).floor() as i64,
    )
}
struct Grid {
    buckets: HashMap<Cell, Vec<usize>>,
}
impl Grid {
    fn new(xyz: &[Point]) -> Self {
        let mut buckets: HashMap<Cell, Vec<usize>> = HashMap::new();
        for (i, p) in xyz.iter().enumerate() {
            buckets.entry(cell(*p)).or_default().push(i);
        }
        Self { buckets }
    }
    fn near(&self, p: Point, radius: f64) -> Vec<usize> {
        let lo = cell([p[0] - radius, p[1] - radius, p[2] - radius]);
        let hi = cell([p[0] + radius, p[1] + radius, p[2] + radius]);
        let mut result = Vec::new();
        // Same x/y/z cell traversal and insertion order as SpatialIndex.near.
        for x in lo.0..=hi.0 {
            for y in lo.1..=hi.1 {
                for z in lo.2..=hi.2 {
                    if let Some(rows) = self.buckets.get(&(x, y, z)) {
                        result.extend_from_slice(rows);
                    }
                }
            }
        }
        result
    }
}
fn norm(delta: Point) -> f64 {
    (delta[0] * delta[0] + delta[1] * delta[1] + delta[2] * delta[2]).sqrt()
}
fn delta(a: Point, b: Point) -> Point {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

#[pyclass(frozen)]
struct Receptor {
    xyz: Vec<Point>,
    radii: Vec<f64>,
    max_radius: f64,
    grid: Grid,
}
struct Report {
    receptor_count: usize,
    internal_count: usize,
    receptor_max: f64,
    internal_max: f64,
    examples: Vec<(usize, usize, f64)>,
    internal_examples: Vec<(usize, usize, f64)>,
}
impl Receptor {
    fn bump(
        &self,
        xyz: &[Point],
        radii: &[f64],
        indices: &[usize],
        adjacency: &[Vec<usize>],
        tolerance: f64,
        policy: &str,
        scale: f64,
    ) -> Report {
        let mut r = Report {
            receptor_count: 0,
            internal_count: 0,
            receptor_max: 0.,
            internal_max: 0.,
            examples: Vec::new(),
            internal_examples: Vec::new(),
        };
        for (i, p) in xyz.iter().enumerate() {
            for j in self.grid.near(*p, radii[i] + self.max_radius) {
                let overlap = radii[i] + self.radii[j] - norm(delta(self.xyz[j], *p));
                r.receptor_max = r.receptor_max.max(overlap);
                if overlap > tolerance {
                    r.receptor_count += 1;
                    if r.examples.len() < 8 {
                        r.examples.push((indices[i], j, overlap));
                    }
                }
            }
        }
        let local = Grid::new(xyz);
        let max_radius = radii.iter().copied().fold(0., f64::max);
        for (i, p) in xyz.iter().enumerate() {
            // Bounded BFS includes omitted hydrogen vertices, as in Python.
            let mut depths = vec![usize::MAX; adjacency.len()];
            depths[indices[i]] = 0;
            let mut queue = VecDeque::from([indices[i]]);
            while let Some(a) = queue.pop_front() {
                if depths[a] == 3 {
                    continue;
                }
                for b in &adjacency[a] {
                    if depths[*b] == usize::MAX {
                        depths[*b] = depths[a] + 1;
                        queue.push_back(*b);
                    }
                }
            }
            for j in local.near(*p, radii[i] + max_radius) {
                if j <= i {
                    continue;
                }
                let depth = depths[indices[j]];
                if depth <= 2 || (depth == 3 && policy == "exclude") {
                    continue;
                }
                let factor = if depth == 3 && policy == "scaled" {
                    scale
                } else {
                    1.
                };
                let overlap = factor * (radii[i] + radii[j]) - norm(delta(*p, xyz[j]));
                r.internal_max = r.internal_max.max(overlap);
                if overlap > tolerance {
                    r.internal_count += 1;
                    if r.internal_examples.len() < 8 {
                        r.internal_examples.push((indices[i], indices[j], overlap));
                    }
                }
            }
        }
        r
    }
    fn penalty(
        &self,
        coordinates: &[Point],
        indices: &[usize],
        radii: &[f64],
        strength: f64,
    ) -> (f64, Vec<Point>) {
        let mut energy = 0.;
        let mut gradient = vec![[0.; 3]; coordinates.len()];
        for (i, index) in indices.iter().enumerate() {
            let p = coordinates[*index];
            let cutoff = radii[i] + self.max_radius;
            let mut near = self.grid.near(p, cutoff);
            // Batched cKDTree.query_ball_point returns sorted indices.
            near.sort_unstable();
            let mut atom_energy = 0.;
            let mut atom_gradient = [0.; 3];
            for j in near {
                let d = delta(p, self.xyz[j]);
                let squared = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
                if squared > cutoff * cutoff {
                    continue;
                }
                let distance = (squared + 1e-12).sqrt();
                let overlap = (radii[i] + self.radii[j] - distance).max(0.);
                atom_energy += overlap * overlap;
                for axis in 0..3 {
                    atom_gradient[axis] += (overlap / distance) * d[axis];
                }
            }
            energy += 0.5 * strength * atom_energy;
            for axis in 0..3 {
                gradient[*index][axis] = -strength * atom_gradient[axis];
            }
        }
        (energy, gradient)
    }
}
#[pymethods]
impl Receptor {
    #[new]
    fn new(xyz: PyReadonlyArray2<'_, f64>, rs: PyReadonlyArray1<'_, f64>) -> PyResult<Self> {
        let xyz = points(xyz)?;
        let radii = radii(rs, xyz.len())?;
        if xyz.is_empty() {
            return Err(PyValueError::new_err("Receptor policy retained no atoms"));
        }
        let max_radius = radii.iter().copied().fold(0., f64::max);
        let grid = Grid::new(&xyz);
        Ok(Self {
            xyz,
            radii,
            max_radius,
            grid,
        })
    }
    #[allow(clippy::too_many_arguments)]
    fn check(
        &self,
        py: Python<'_>,
        xyz: PyReadonlyArray2<'_, f64>,
        rs: PyReadonlyArray1<'_, f64>,
        indices: Vec<usize>,
        adjacency: Vec<Vec<usize>>,
        tolerance: f64,
        policy: &str,
        scale: f64,
        maximum_receptor: usize,
        maximum_internal: usize,
    ) -> PyResult<Py<PyDict>> {
        let xyz = points(xyz)?;
        let radii = radii(rs, xyz.len())?;
        if xyz.is_empty()
            || indices.len() != xyz.len()
            || indices.iter().any(|i| *i >= adjacency.len())
            || adjacency.iter().flatten().any(|i| *i >= adjacency.len())
        {
            return Err(PyValueError::new_err("Invalid ligand topology"));
        }
        let r =
            py.detach(|| self.bump(&xyz, &radii, &indices, &adjacency, tolerance, policy, scale));
        let result = PyDict::new(py);
        result.set_item(
            "passed",
            r.receptor_count <= maximum_receptor && r.internal_count <= maximum_internal,
        )?;
        result.set_item("receptor_clashes", r.receptor_count)?;
        result.set_item("internal_clashes", r.internal_count)?;
        result.set_item("receptor_max_overlap", r.receptor_max)?;
        result.set_item("internal_max_overlap", r.internal_max)?;
        let mut examples = Vec::new();
        let mut internal = Vec::new();
        for (a, b, v) in r.examples {
            let d = PyDict::new(py);
            d.set_item("ligand_atom", a)?;
            d.set_item("receptor_atom", b)?;
            d.set_item("overlap", v)?;
            examples.push(d);
        }
        for (a, b, v) in r.internal_examples {
            let d = PyDict::new(py);
            d.set_item("atom_i", a)?;
            d.set_item("atom_j", b)?;
            d.set_item("overlap", v)?;
            internal.push(d);
        }
        result.set_item("examples", examples)?;
        result.set_item("internal_examples", internal)?;
        Ok(result.unbind())
    }
    fn energy_gradient<'py>(
        &self,
        py: Python<'py>,
        xyz: PyReadonlyArray2<'py, f64>,
        indices: Vec<usize>,
        rs: PyReadonlyArray1<'py, f64>,
        strength: f64,
    ) -> PyResult<(f64, Bound<'py, numpy::PyArray2<f64>>)> {
        let xyz = points(xyz)?;
        let radii = radii(rs, indices.len())?;
        if indices.iter().any(|i| *i >= xyz.len()) || !strength.is_finite() || strength < 0. {
            return Err(PyValueError::new_err(
                "Invalid ligand indices or repulsion strength",
            ));
        }
        let (energy, gradient) = py.detach(|| self.penalty(&xyz, &indices, &radii, strength));
        let gradient = Array2::from_shape_vec(
            (gradient.len(), 3),
            gradient.into_iter().flatten().collect(),
        )
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
        Ok((energy, gradient.into_pyarray(py)))
    }
}
#[pymodule]
fn _sterics_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Receptor>()?;
    Ok(())
}
