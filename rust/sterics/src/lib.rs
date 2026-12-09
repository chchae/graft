//! Python bindings for fixed-receptor sterics; chemistry and workflow stay in Python.
#![forbid(unsafe_code)]
#![deny(clippy::all, clippy::unwrap_used, clippy::expect_used)]

mod kernel;

use kernel::{ClashPolicy, Clashes, InputError, OneFourPolicy, Point, Report, Topology};
use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type EnergyGradient<'py> = (f64, Bound<'py, PyArray2<f64>>);

impl From<InputError> for PyErr {
    fn from(error: InputError) -> Self {
        PyValueError::new_err(error.to_string())
    }
}

fn copy_points(array: PyReadonlyArray2<'_, f64>) -> PyResult<Vec<Point>> {
    let view = array.as_array();
    if view.ncols() != 3 || !view.iter().all(|value| value.is_finite()) {
        return Err(InputError::Coordinates.into());
    }
    Ok(view
        .rows()
        .into_iter()
        .map(|row| [row[0], row[1], row[2]])
        .collect())
}

fn copy_radii(array: PyReadonlyArray1<'_, f64>, count: usize) -> PyResult<Vec<f64>> {
    let view = array.as_array();
    if view.len() != count || !view.iter().all(|&value| value.is_finite() && value > 0.0) {
        return Err(InputError::Radii.into());
    }
    Ok(view.to_vec())
}

impl Clashes {
    fn examples_to_python<'py>(
        &self,
        py: Python<'py>,
        first_key: &str,
        second_key: &str,
    ) -> PyResult<Vec<Bound<'py, PyDict>>> {
        self.examples
            .iter()
            .map(|contact| {
                let example = PyDict::new(py);
                example.set_item(first_key, contact.first)?;
                example.set_item(second_key, contact.second)?;
                example.set_item("overlap", contact.overlap)?;
                Ok(example)
            })
            .collect()
    }
}

impl Report {
    fn into_python(
        self,
        py: Python<'_>,
        maximum_receptor: usize,
        maximum_internal: usize,
    ) -> PyResult<Py<PyDict>> {
        let result = PyDict::new(py);
        result.set_item(
            "passed",
            self.receptor.count <= maximum_receptor && self.internal.count <= maximum_internal,
        )?;
        result.set_item("receptor_clashes", self.receptor.count)?;
        result.set_item("internal_clashes", self.internal.count)?;
        result.set_item("receptor_max_overlap", self.receptor.maximum_overlap)?;
        result.set_item("internal_max_overlap", self.internal.maximum_overlap)?;
        result.set_item(
            "examples",
            self.receptor
                .examples_to_python(py, "ligand_atom", "receptor_atom")?,
        )?;
        result.set_item(
            "internal_examples",
            self.internal.examples_to_python(py, "atom_i", "atom_j")?,
        )?;
        Ok(result.unbind())
    }
}

#[pyclass(frozen)]
struct Receptor {
    inner: kernel::Receptor,
}

#[pymethods]
impl Receptor {
    #[new]
    fn new(xyz: PyReadonlyArray2<'_, f64>, rs: PyReadonlyArray1<'_, f64>) -> PyResult<Self> {
        let coordinates = copy_points(xyz)?;
        let radii = copy_radii(rs, coordinates.len())?;
        if coordinates.is_empty() {
            return Err(InputError::EmptyReceptor.into());
        }
        Ok(Self {
            inner: kernel::Receptor::new(coordinates, radii),
        })
    }

    // Keep the established Python call signature; group options inside the kernel.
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
        let coordinates = copy_points(xyz)?;
        let radii = copy_radii(rs, coordinates.len())?;
        let topology = Topology::new(indices, adjacency, coordinates.len())?;
        let policy = ClashPolicy {
            tolerance,
            one_four: OneFourPolicy::from_legacy(policy, scale),
        };
        // Own all arrays before releasing the GIL; no mutable NumPy storage escapes.
        py.detach(|| self.inner.check(&coordinates, &radii, &topology, policy))
            .into_python(py, maximum_receptor, maximum_internal)
    }

    fn energy_gradient<'py>(
        &self,
        py: Python<'py>,
        xyz: PyReadonlyArray2<'py, f64>,
        indices: Vec<usize>,
        rs: PyReadonlyArray1<'py, f64>,
        strength: f64,
    ) -> PyResult<EnergyGradient<'py>> {
        let coordinates = copy_points(xyz)?;
        let radii = copy_radii(rs, indices.len())?;
        if indices.iter().any(|&index| index >= coordinates.len())
            || !strength.is_finite()
            || strength < 0.0
        {
            return Err(InputError::Repulsion.into());
        }
        let (energy, gradient) = py.detach(|| {
            self.inner
                .energy_gradient(&coordinates, &indices, &radii, strength)
        });
        let gradient = Array2::from_shape_vec(
            (gradient.len(), 3),
            gradient.into_iter().flatten().collect(),
        )
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
        Ok((energy, gradient.into_pyarray(py)))
    }
}

#[pymodule]
fn _sterics_rs(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Receptor>()?;
    Ok(())
}
