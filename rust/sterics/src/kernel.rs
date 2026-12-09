//! Pure sterics calculations. Input shape/range validation belongs to the binding.
use std::collections::{HashMap, VecDeque};
use thiserror::Error;

pub(super) type Point = [f64; 3];
type Cell = [i64; 3];
const CELL_WIDTH: f64 = 4.0;
const EXAMPLE_LIMIT: usize = 8;
const MAX_BOND_DISTANCE: u8 = 3;
const DISTANCE_SMOOTHING: f64 = 1e-12;

#[derive(Debug, Error, PartialEq, Eq)]
pub(super) enum InputError {
    #[error("Expected finite (n, 3) coordinates")]
    Coordinates,
    #[error("Expected one finite positive radius per atom")]
    Radii,
    #[error("Receptor policy retained no atoms")]
    EmptyReceptor,
    #[error("Invalid ligand topology")]
    Topology,
    #[error("Invalid ligand indices or repulsion strength")]
    Repulsion,
}

fn cell(point: Point) -> Cell {
    point.map(|coordinate| (coordinate / CELL_WIDTH).floor() as i64)
}

struct Grid {
    buckets: HashMap<Cell, Vec<usize>>,
}

impl Grid {
    fn new(coordinates: &[Point]) -> Self {
        let mut buckets: HashMap<Cell, Vec<usize>> = HashMap::new();
        for (index, &point) in coordinates.iter().enumerate() {
            buckets.entry(cell(point)).or_default().push(index);
        }
        Self { buckets }
    }

    fn near(&self, point: Point, radius: f64) -> impl Iterator<Item = usize> + '_ {
        let low = cell(point.map(|coordinate| coordinate - radius));
        let high = cell(point.map(|coordinate| coordinate + radius));
        // Preserve Python's x/y/z traversal and per-cell insertion order.
        (low[0]..=high[0]).flat_map(move |x| {
            (low[1]..=high[1]).flat_map(move |y| {
                (low[2]..=high[2])
                    .filter_map(move |z| self.buckets.get(&[x, y, z]))
                    .flatten()
                    .copied()
            })
        })
    }
}

fn squared_norm(vector: Point) -> f64 {
    // Keep the existing floating-point evaluation order.
    vector[0] * vector[0] + vector[1] * vector[1] + vector[2] * vector[2]
}

fn displacement(first: Point, second: Point) -> Point {
    std::array::from_fn(|axis| first[axis] - second[axis])
}

#[derive(Clone, Copy)]
pub(super) enum OneFourPolicy {
    Exclude,
    Include,
    Scaled(f64),
}

impl OneFourPolicy {
    pub(super) fn from_legacy(name: &str, scale: f64) -> Self {
        match name {
            "exclude" => Self::Exclude,
            "scaled" => Self::Scaled(scale),
            // The Python reference treats any other name as inclusion.
            _ => Self::Include,
        }
    }

    fn pair_scale(self, bond_distance: Option<u8>) -> Option<f64> {
        match (bond_distance, self) {
            (Some(0..=2), _) | (Some(3), Self::Exclude) => None,
            (Some(3), Self::Scaled(scale)) => Some(scale),
            _ => Some(1.0),
        }
    }
}

#[derive(Clone, Copy)]
pub(super) struct ClashPolicy {
    pub(super) tolerance: f64,
    pub(super) one_four: OneFourPolicy,
}

pub(super) struct Topology {
    indices: Vec<usize>,
    adjacency: Vec<Vec<usize>>,
}

impl Topology {
    pub(super) fn new(
        indices: Vec<usize>,
        adjacency: Vec<Vec<usize>>,
        atom_count: usize,
    ) -> Result<Self, InputError> {
        if atom_count == 0
            || indices.len() != atom_count
            || indices.iter().any(|&index| index >= adjacency.len())
            || adjacency
                .iter()
                .flatten()
                .any(|&index| index >= adjacency.len())
        {
            return Err(InputError::Topology);
        }
        Ok(Self { indices, adjacency })
    }

    fn search(&self) -> BondSearch<'_> {
        BondSearch {
            topology: self,
            distances: vec![None; self.adjacency.len()],
            queue: VecDeque::with_capacity(self.adjacency.len()),
        }
    }
}

/// Reuse graph-search storage for every retained ligand atom in a check.
struct BondSearch<'a> {
    topology: &'a Topology,
    distances: Vec<Option<u8>>,
    queue: VecDeque<(usize, u8)>,
}

impl BondSearch<'_> {
    fn distances_from(&mut self, root: usize) -> &[Option<u8>] {
        // Include omitted hydrogen vertices, matching the reference BFS.
        self.distances.fill(None);
        self.queue.clear();
        self.distances[root] = Some(0);
        self.queue.push_back((root, 0));
        while let Some((atom, depth)) = self.queue.pop_front() {
            if depth == MAX_BOND_DISTANCE {
                continue;
            }
            for &neighbor in &self.topology.adjacency[atom] {
                if self.distances[neighbor].is_none() {
                    self.distances[neighbor] = Some(depth + 1);
                    self.queue.push_back((neighbor, depth + 1));
                }
            }
        }
        &self.distances
    }
}

pub(super) struct Contact {
    pub(super) first: usize,
    pub(super) second: usize,
    pub(super) overlap: f64,
}

#[derive(Default)]
pub(super) struct Clashes {
    pub(super) count: usize,
    pub(super) maximum_overlap: f64,
    pub(super) examples: Vec<Contact>,
}

impl Clashes {
    fn record(&mut self, first: usize, second: usize, overlap: f64, tolerance: f64) {
        self.maximum_overlap = self.maximum_overlap.max(overlap);
        if overlap > tolerance {
            self.count += 1;
            if self.examples.len() < EXAMPLE_LIMIT {
                self.examples.push(Contact {
                    first,
                    second,
                    overlap,
                });
            }
        }
    }
}

#[derive(Default)]
pub(super) struct Report {
    pub(super) receptor: Clashes,
    pub(super) internal: Clashes,
}

pub(super) struct Receptor {
    coordinates: Vec<Point>,
    radii: Vec<f64>,
    maximum_radius: f64,
    grid: Grid,
}

impl Receptor {
    pub(super) fn new(coordinates: Vec<Point>, radii: Vec<f64>) -> Self {
        let maximum_radius = radii.iter().copied().fold(0.0, f64::max);
        let grid = Grid::new(&coordinates);
        Self {
            coordinates,
            radii,
            maximum_radius,
            grid,
        }
    }

    pub(super) fn check(
        &self,
        coordinates: &[Point],
        radii: &[f64],
        topology: &Topology,
        policy: ClashPolicy,
    ) -> Report {
        let mut report = Report::default();
        for ((&point, &radius), &index) in coordinates.iter().zip(radii).zip(&topology.indices) {
            for neighbor in self.grid.near(point, radius + self.maximum_radius) {
                let distance = squared_norm(displacement(self.coordinates[neighbor], point)).sqrt();
                let overlap = radius + self.radii[neighbor] - distance;
                report
                    .receptor
                    .record(index, neighbor, overlap, policy.tolerance);
            }
        }
        let local = Grid::new(coordinates);
        let maximum_radius = radii.iter().copied().fold(0.0, f64::max);
        let mut search = topology.search();
        for (i, ((&point, &radius), &index)) in coordinates
            .iter()
            .zip(radii)
            .zip(&topology.indices)
            .enumerate()
        {
            let distances = search.distances_from(index);
            for neighbor in local
                .near(point, radius + maximum_radius)
                .filter(|&j| j > i)
            {
                let neighbor_index = topology.indices[neighbor];
                let Some(scale) = policy.one_four.pair_scale(distances[neighbor_index]) else {
                    continue;
                };
                let distance = squared_norm(displacement(point, coordinates[neighbor])).sqrt();
                let overlap = scale * (radius + radii[neighbor]) - distance;
                report
                    .internal
                    .record(index, neighbor_index, overlap, policy.tolerance);
            }
        }
        report
    }

    pub(super) fn energy_gradient(
        &self,
        coordinates: &[Point],
        indices: &[usize],
        radii: &[f64],
        strength: f64,
    ) -> (f64, Vec<Point>) {
        let mut energy = 0.0;
        let mut gradient = vec![[0.0; 3]; coordinates.len()];
        let mut neighbors = Vec::new();
        for (&index, &radius) in indices.iter().zip(radii) {
            let point = coordinates[index];
            let cutoff = radius + self.maximum_radius;
            neighbors.clear();
            neighbors.extend(self.grid.near(point, cutoff));
            // Batched cKDTree queries return sorted indices. Preserve summation order.
            neighbors.sort_unstable();
            let mut atom_energy = 0.0;
            let mut atom_gradient = [0.0; 3];
            for &neighbor in &neighbors {
                let delta = displacement(point, self.coordinates[neighbor]);
                let squared = squared_norm(delta);
                if squared > cutoff * cutoff {
                    continue;
                }
                let distance = (squared + DISTANCE_SMOOTHING).sqrt();
                let overlap = (radius + self.radii[neighbor] - distance).max(0.0);
                atom_energy += overlap * overlap;
                for (component, delta) in atom_gradient.iter_mut().zip(delta) {
                    *component += (overlap / distance) * delta;
                }
            }
            energy += 0.5 * strength * atom_energy;
            for (component, value) in gradient[index].iter_mut().zip(atom_gradient) {
                *component = -strength * value;
            }
        }
        (energy, gradient)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spatial_queries_preserve_cell_and_insertion_order() {
        let grid = Grid::new(&[
            [4.0, 0.0, 0.0],
            [-1.0, 0.0, 0.0],
            [0.0, 0.0, 0.0],
            [5.0, 0.0, 0.0],
            [-0.5, 0.0, 0.0],
        ]);
        assert_eq!(
            grid.near([0.0; 3], 8.0).collect::<Vec<_>>(),
            [1, 4, 2, 0, 3]
        );
        assert_eq!(grid.near([100.0; 3], 1.0).count(), 0);
    }

    #[test]
    fn pair_policies_preserve_exclusions_and_legacy_names() {
        for name in ["exclude", "include", "scaled", "legacy-unknown"] {
            let policy = OneFourPolicy::from_legacy(name, 0.5);
            for depth in 0..=2 {
                assert_eq!(policy.pair_scale(Some(depth)), None);
            }
            let expected = match name {
                "exclude" => None,
                "scaled" => Some(0.5),
                _ => Some(1.0),
            };
            assert_eq!(policy.pair_scale(Some(3)), expected);
            assert_eq!(policy.pair_scale(None), Some(1.0));
        }
    }

    #[test]
    fn topology_validates_indices_and_bounds_its_graph_search() -> Result<(), InputError> {
        let adjacency = vec![vec![1], vec![0, 2], vec![1, 3], vec![2, 4], vec![3]];
        let topology = Topology::new(vec![0, 4], adjacency, 2)?;
        assert_eq!(
            topology.search().distances_from(0),
            &[Some(0), Some(1), Some(2), Some(3), None]
        );
        assert!(Topology::new(vec![5], vec![vec![]], 1).is_err());
        assert!(Topology::new(vec![0], vec![vec![1]], 1).is_err());
        assert!(Topology::new(vec![], vec![], 0).is_err());
        Ok(())
    }

    #[test]
    fn repeated_graph_searches_reset_distances_between_roots() -> Result<(), InputError> {
        let topology = Topology::new(
            vec![0, 3, 4],
            vec![vec![1], vec![0, 2], vec![1, 3], vec![2], vec![]],
            3,
        )?;
        let mut search = topology.search();
        assert_eq!(
            search.distances_from(0),
            &[Some(0), Some(1), Some(2), Some(3), None]
        );
        assert_eq!(
            search.distances_from(3),
            &[Some(3), Some(2), Some(1), Some(0), None]
        );
        assert_eq!(search.distances_from(4), &[None, None, None, None, Some(0)]);
        Ok(())
    }

    #[test]
    fn contacts_keep_strict_threshold_counts_and_first_eight_examples() {
        let mut clashes = Clashes::default();
        clashes.record(0, 0, 0.5, 0.5);
        assert_eq!(clashes.count, 0);
        assert_eq!(clashes.maximum_overlap, 0.5);
        for index in 1..=12 {
            clashes.record(index, index + 1, 1.0, 0.5);
        }
        assert_eq!(clashes.count, 12);
        assert_eq!(clashes.maximum_overlap, 1.0);
        assert_eq!(clashes.examples.len(), 8);
        assert_eq!(
            clashes
                .examples
                .iter()
                .map(|contact| contact.first)
                .collect::<Vec<_>>(),
            (1..=8).collect::<Vec<_>>()
        );
    }

    #[test]
    fn coincident_and_distant_atoms_have_finite_gradients() {
        let receptor = Receptor::new(vec![[0.0; 3]], vec![1.0]);
        let (energy, gradient) =
            receptor.energy_gradient(&[[0.0; 3], [100.0; 3]], &[0, 1], &[1.0, 1.0], 100.0);
        let expected = 50.0 * (2.0 - DISTANCE_SMOOTHING.sqrt()).powi(2);
        assert!((energy - expected).abs() < 1e-12);
        assert!(
            gradient
                .into_iter()
                .flatten()
                .all(|component| component == 0.0)
        );
    }
}
