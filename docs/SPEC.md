# Graft specification

## Second-server execution for MD snapshot Prime

**Confirmed requirement:** run post-MD snapshot Prime on the configured
`second-server` endpoints and use their CPUs in parallel. Desmond still runs
on its configured GPU host. Apply the routing to new MD selections.

**Implementation:** freeze the assignment of original compounds, including
all replicas, by the effective CPU budget of each endpoint. Use the standalone
Prime installation for snapshot Prime unless `md-gbsa-local-schrodinger` is
set. Each endpoint uses its `second-server` CPU budget up to 192, subject to
smaller explicit `prime-gbsa-local-cpus` and `md-gbsa-local-cpus` limits.
Map coordinator mounts to their remote export paths and verify ownership
through SSH before claiming the selection. Keep one native localhost parent
per endpoint with one subjob per verified snapshot in the batch. Parents on
independent endpoints can run concurrently. Preserve the Glide/Prime fences,
saved endpoints and JobIds, and verified ensemble publication.

Routing alone preserves the default snapshot `ENERGY -frozen` calculation.
An explicit `md-gbsa-local-compute = true` retains its existing flexible
`REAL_MIN` protocol. Explicit false keeps snapshot Prime on the MD host.
Without `second-server`, use the existing snapshot Prime settings.
RORC uses two endpoints with up to 192 CPU slots each. Throughput on
production ensembles remains unmeasured.

## Skip the redundant integrated CReM cycle SDF

Integrated CReM publishes the cycle SMILES list and imports the representative
passing poses and their provenance directly from its work database into the
project SQLite database. Skip the separate `cycleNN.sdf` export in this route.
Keep the native input cache and frozen parent docking SDF used by Glide.
Standalone Combichem keeps its cycle SDF export. The exact output-only change
is compatible with saved scientific fingerprints, parent-mapping keys and
Slurm launch signatures. The change applies when writing new cycle reports.

## Retire the integrated CReM work database after import

After integrated CReM calculators finish and native completion is verified,
record the work database identity under its stage lock. Import the selected
population and its pose provenance into the project SQLite database and commit
the generation completion state. Retire only the iteration's
`combichem3d.sqlite` after that commit. Let SQLite close and release its WAL
sidecars before unlinking the database. An open SQLite reader or a mismatched
file identity defers cleanup.

A completed Generate retry can use its cleanup record to finish an interrupted
retirement without opening a new growth run. An interrupted or failed import
retains the work database for recovery. Keep the project database, Glide pose
library, native journals and other iteration outputs. The work database's
candidate pool, probe data and rejected attempts are discarded after import.
This applies to integrated CReM and does not sweep previously completed runs
without a cleanup record. Standalone Combichem retains its work database.
The cleanup change accepts the previous frozen scientific fingerprint.

## Local CPU calculation and mixed Amber admission

**Implementation:** use ordered, bounded local process batches for RDKit properties
and SA scores, including missing-SA backfills in the synthetic feasibility stage.
The configured `sa-score-cpus` also caps local 2D Combichem assembly. Small
assembly batches stay serial to amortize process startup. Preserve combination
order, sidechain provenance, and the transactional population/cursor update.
Calculators consume only detached inputs. The stage owns SQLite transactions and
keeps whole-batch descriptor and SA result publication.

Build the CReM exclusion snapshot from IDs and SMILES, closing the SQLite
connection before parallel canonicalization. Large snapshots use up to 16
processes within CPU affinity. Preserve ordered IDs, duplicate identities and
legacy invalid-SMILES behavior. Keep the final CReM import duplicate check inside
its transaction and leave frozen generation and mapping fingerprints compatible.
The existing Slurm launch signature also covers configuration and persistence
sources. Reattaching to a live allocation submitted by an earlier runtime still
requires that runtime when its launch signature differs.

An optional `amber-slurm-share-cpus` (integer 1–384) caps Slurm's CPU weight for
compound assignment in a new mixed Slurm/SSH Amber batch. Omitting it uses the
usable Slurm CPU budget as the weight. For example, a weight cap of 144 with a
usable Slurm budget of 192 and two 192-slot SSH endpoints assigns
273, 363 and 364 of 1,000 compounds, respectively. The Slurm array's concurrency
is still capped by usable CPUs, `amber-slurm-cpus`, and its own task count.
Recover each saved subset and JobId as submitted. Whole-stage supervision
remains sequential. Production end-to-end throughput is unmeasured.

## Multiple second-server endpoints

**Confirmed requirement:** accept a semicolon-separated list of SSH endpoints
in the existing `second-server` option. For example,
`second-server = "primer:192:/home1/prime_share;primer1:192:/home1/prime1_share;"`.
The trailing semicolon is optional. Each hostname must be distinct and each
entry supplies its own CPU budget and absolute shared path on the coordinator.
For an NFS mount, use its export path on the SSH endpoint. Shared-file
preflight verifies the same data even when the mount and export paths differ
as on `primer1`.

**Implementation:** fresh integrated CReM iterations use a separate
SSH calculator pool and loopback tunnel for each configured endpoint. Fresh
Slurm Amber work splits the frozen candidate selection across Slurm and the SSH
workers. For each new mixed Amber batch, query the configured Slurm partition
and cap its share and array concurrency by usable responding-node CPUs and
`amber-slurm-cpus`. Use total usable capacity even while eligible nodes are
busy. If the partition reports no usable CPUs, assign the batch to the SSH
workers. If the query fails, report the failure and use the configured cap.
Freeze this split before submission and recover it without querying again.
LigPrep splits original compounds by SSH CPU budget and merges only
verified outputs. Glide admits constrained SP groups against independent SSH
CPU budgets and publishes results as groups finish. It can add an endpoint to
the saved shared queue while keeping existing attempt links and JobIds pinned.
LigPrep and Glide submit new work to the configured SSH JobServers. Prime
partitions its frozen selection by the effective SSH CPU budgets and processes
one native batch at a time under the existing project and cross-project
submission fences. The 192-slot ceiling and explicit smaller Prime CPU cap
apply on each endpoint. The existing stage-specific executable and environment
settings apply to every listed server. Saved native manifests retain their
endpoints and scientific settings. REINVENT and Desmond retain their own
execution settings. Post-MD snapshot Prime follows the second-server
routing described above.

## Second-server routing for LigPrep, Glide and Prime GBSA (2026-12-23)

**Confirmed requirement:** when `second-server` is configured, submit new
LigPrep, Glide and Prime GBSA calculations to that SSH server's native
`localhost` JobServer. This replaces the earlier mixed Slurm admission policy
for LigPrep and Glide. Integrated CReM and Amber retain their existing routing.
Prime stage enablement remains controlled by `prime-gbsa`.

Use the host, shared path and CPU budget from `second-server`. LigPrep and
Glide use `glide-local-schrodinger`. Prime uses that suite by default and
accepts an explicit `prime-gbsa-local-schrodinger` override. Its existing
192-slot ceiling and any smaller `prime-gbsa-local-cpus` limit still apply.
Keep Glide's shared queue, local planning, frozen inputs and immediate result
publication. Reuse the shared-folder native Prime batch protocol.

Recover active and uncertain launches through their saved endpoints and
retain committed scores and coordinates. Unsubmitted Glide and LigPrep work
uses the SSH endpoint. Drain saved Prime jobs, archive unsubmitted legacy
requests, and let the existing ranking and claim transaction select remaining
unscored work for the SSH batch. Keep the cross-project submission fence.

## Retain LigPrep JobId while completed output is unavailable (2026-12-21)

**Observed evidence:** EGFR iteration 1's primer LigPrep shard reported native
completion, but the first collection found no usable local output. The next
poll recovered the same JobId from the native log. The merged output contained
all 367 original compound IDs, and Glide completed for all 367. The reason
the output was unavailable on the first poll remains unconfirmed.

**Implementation repair:** when the verified native parent is DONE and the
download returns but the output is missing or empty, retain the saved JobId
and report pending. Poll and download from the saved endpoint again on the next
worker invocation. Publish a mixed LigPrep result only after both shards
are verified and their outputs are available.

## Parallel Glide reference planning on the coordinator

**Observed evidence:** during EGFR iteration 3, the Glide worker waited on one
local native planning helper at a time for 561 reference groups. A read-only
SQLite snapshot showed 490 planned references and 572 pending tasks before
native submission. An isolated replay of 20 reference inputs on t41 produced
identical plans in 9.74 seconds with one worker, 2.43 seconds with four workers
and 1.48 seconds with eight workers. This measures planning on the sampled
inputs; end-to-end docking throughput was not measured.

**Implementation:** run up to 16 independent local reference planning
helpers, within the coordinator's CPU affinity. Freeze plans in the existing
reference order from the stage worker, so native submission priority, task
identities, packing rules and restart recovery are preserved. Report the
planning worker count and elapsed time. Native docking remains on the
configured endpoints under the existing admission limits.

## Extend optional second-server execution to LigPrep, CReM and Amber (2026-12-20)

**Confirmed scope:** `second-server = "primer:192:/home1/prime_share"` adds
capacity alongside Slurm for LigPrep, integrated CReM Generate and Amber GBSA
as well as Glide. The coordinator and all database writes stay on the project
host. The option applies to new work; saved native identities retain their
original endpoints. REINVENT's existing training and sampling route is
unchanged. Slurm Glide retains its independent 192-job shared-queue ceiling.

**Implementation:** LigPrep partitions original compounds in proportion to the
explicit host slots, or equally when Slurm uses native default slots. Each
partition has its own native JobId, with the second server using its local
JobServer and license settings. Publish the merged Maestro file only after
both native jobs have been verified; preserve each original CMPID and all
prepared states. Use the configured `glide-local-schrodinger` suite on the
second server. Single-compound LigPrep requests stay on Slurm.

Integrated CReM uses the existing Slurm calculator protocol over one SSH
tunnel for the extra pool. Stage a copy of the Graft sources and iteration
inputs under the shared directory; keep the configured CReM library read-only
and verify its checksum and calculator versions on the second server. This
route requires the fragment library at the configured absolute path on both
servers. The coordinator hands out the same frozen site, planning and pose
validation work. Set `generate-second-python` for a different absolute
interpreter path; the default is `/home1/conda/envs/graft/bin/python`.

Amber freezes the original candidate ranking and claims before splitting
compounds by the CPU budgets. Slurm uses the existing one-compound array.
The second server uses the existing locked SSH worker with its configured
CPU count and the same GBSA calculation parameters. Both parts publish
results independently and ranking waits for both. Set `amber-second-env`
for a different AmberTools installation; the default is
`/home1/amber26/envs/AmberTools26`. Single-compound requests stay on Slurm.

**Verification:** an isolated LigPrep job on primer reached native DONE and
its result was merged locally. An isolated one-slot primer CReM pool passed
the version and library checks and returned a receptor clash result via the
SSH tunnel. A separate primer AmberTools run minimized a toy complex,
returned a finite GBSA score and committed it to its isolated database.
Simultaneous production-sized Slurm and primer throughput was not tested.
Production settings and jobs were left intact.

## Compact LigPrep progress and subjob sizing

Report the common pH, Epik and stereoisomer settings once when starting
LigPrep, including a split across two servers. Report original input compounds,
requested native subjobs and the estimated average compounds per subjob for
each submission. Recover that summary from the original saved command when
polling, including older jobs. The estimate divides original input count by
requested NJOBS; the actual native split can vary. Leave the estimate out
when the saved command has no explicit NJOBS. Print a short JobId and status
on each poll, suppress repeated unchanged LigPrep driver summaries and
retain the native submission client output in `ligprep-client.out`.

## Optional second server for the shared Glide queue (2026-12-20)

**Initial scope:** implement Glide first for an optional
`second-server = "primer:192:/home1/prime_share"`.

**Confirmed operation:** cap concurrent Slurm Glide jobs in the shared queue at
192 per project iteration. Smaller CPU budgets or Slurm license availability
can reduce admissions. Primer has independent licensing and uses its configured
CPU budget. The user accepts treating scores from the two current builds as
comparable until both installations are aligned on Schrödinger 2026-4. Score
equivalence has not been measured.

**Implementation:** configure the mixed queue only for fresh Glide iterations.
Pin the primary suite and CPU options, SSH suite, shared directory, both builds
and secondary CPU cap. Use `glide-local-schrodinger` for the secondary executable.
Verify each Glide build, the common canonical shared path, and the remote
localhost entry. A saved mixed run collects on its recorded endpoint even if the
option is removed. Unavailable or changed builds withhold new mixed submissions.

Keep one SQLite queue and the existing submission fence. Reserve live legacy
Slurm groups against the 192-job cap. Apply the Slurm license inventory only to
Slurm admissions. Submit secondary attempts via SSH on localhost with the
server's own license settings and no Slurm queue arguments. Pin the native
directory before submission and retain the link, native JobId and input
checksums on restart. Stage exact grid and reference bytes by content hash on
the share. Preserve terminal verification, timeout handling, constrained SP,
result publication and score/pose selection. Retain shared attempt files for
recovery and audit.

**Observed evidence:** the EGFR Slurm launcher reported Glide script build
110136 and primer reported 113132. The configured Slurm license servers
reported 214 simultaneous SP jobs at the time of inspection. No production
configuration was changed and no mixed native docking job was submitted.

## Certified full-parent pose assignment beyond the match cap (2026-12-19)

**Observed evidence:** iteration 12 stopped before Slurm on CMPID_471986.
The full 93-heavy-atom graph matches the saved Glide pose, but both match
lists reach the existing 4,097 sentinel. The 17-atom reference core is present.

**Implementation repair:** only for an over-cap full-parent match with identical
canonical isomeric chemistry, minimize receptor-frame squared displacement
independently within canonical atom symmetry classes. This gives a lower bound
for a complete exact graph correspondence. Accept it only if the assignment
is unique within the numerical tie tolerance and the original full query
validates the proposed complete bijection with chirality enforced. Otherwise
fail with the existing guard. Retain individual enumeration limits, the
partial/tautomer paths and the existing ordering for matches below the cap.
Do not rewrite frozen plans or cached results. The source change gives
recalculated parent mappings new cache keys.

## Glide shared timeout log task ID and compound count (2026-12-17)

For a serial Glide shared batch, show the SQLite task number used in the
submission log and the number of distinct original compound IDs from the frozen
task payload in the timeout stop log. Count each compound once across its
LigPrep states. Keep the native JobId for stop and recovery operations.

## Parallel parent pose mapping and completed-result reuse (2026-12-16)

**Confirmed user request:** parallelize independent parent pose mappings, reuse
completed calculations after interruption, and report progress/timing.
**Observed evidence:** iteration 11 selected 825 parents; the generate process
used about one CPU in RDKit FMCS before Slurm allocation, with no growth DB yet.

Use top-level `mcs-cpus` (positive integer, default 32), bounded by local CPU
affinity and missing parents. Spawn pure calculator subprocesses with native
BLAS/OpenMP thread limits of one. The generation stage alone reads/writes SQLite;
calculators never open workflow databases or submit native jobs. Admit at most
one task per calculator, persist successful results in completion order, and
return parents in the original elite order. On a calculation error, stop new
admission, collect/persist already dispatched successes, then fail the stage.

Store completed mappings in an additive project SQLite table with compound
foreign keys and payload checksums. Reuse only identical parent structure/history,
full-precision docking pose, Glide source hash/score, timeout, RDKit version and
mapping/chemistry source hashes. Ignore only SDF informational/comment headers.
CPU count is operational. Keep corrupted/conflicting results and fail closed;
never overwrite a completed mapping or cache a failed calculation. Revalidate
native export identities/scores and refresh export-path/checksum provenance on
reuse. Cache availability does not establish completion of the generation stage.

Preserve mapping algorithms, chirality, core constraints, tie order and existing
MCS timeout/fallback policy. Serialize coordinates as doubles. Wall-clock MCS
cutoffs remain scheduling-sensitive; identical timeout outcomes or production
speedup are not established. Log dispatch/completion/CMPID, per-parent elapsed
time and policy, progress, cache hits and ten-second waiting snapshots.
Include parent-mapping orchestration in new generation fingerprints; do not
rewrite saved fingerprints, live jobs, claims or scientific results. Existing
processes retain their loaded code. Original source/tests are archived under
`tmp/crem-parent-parallel-20261216/original`.

## CReM indexed admission and compact batch transport (2026-12-15)

**Confirmed user request:** implement the three reviewed improvements: indexed
parent-state queries, single-pick atomic admission, and smaller batch payloads.

**Observed evidence:** iteration-9 parent-state queries scanned all generated
poses as well as original parents; late samples took about 80–110ms per query.
Small batches repeatedly paid separate selection/publication/claim costs and
sent roughly 180–190KB parent plans containing hundreds of unused operations.

**Implementation repair:** add a partial `(plan_state,id) WHERE generated=0`
index on new growth DBs and during compatible non-destructive initialization.
Keep source/fingerprint validation before migration; never reset claims/results.
For one-candidate selections only, the existing MaxMin picker pins the same first
quality-ranked candidate. Select that ID, validate/freeze its original operation
and ordinal, reserve quota and claim its batch in one write transaction. Existing
pending batches retain FIFO priority; an active global selector is never bypassed.
Multi-pick diversity/anchor handling, exact quotas, target/deadline checks and
restart semantics remain unchanged. Publication validation has a shared internal
transaction helper; the public publication API retains its existing behavior.

Compact only outgoing CReM batch plans. Retain the selected operation objects,
including source_ordinal, with a small null-padded order list preserving original
ordinal indexing for existing native readers. Keep full-precision molblock/history,
seeds, branch identity, reports and result ordinals unchanged. Never overwrite
frozen SQLite plans. Local parent plan loading still reads the saved full plan;
this change reduces transport/receiver decoding, not all local read costs.
Legacy combination plans and native scientific evaluation remain unchanged.

Original source/tests are preserved at `tmp/crem-admission-20261215/original`.
Existing native jobs, saved hashes, uncertain launches and live claims are not
rewritten/reset to deploy this source. Changes apply to compatible new starts;
production throughput/CPU utilization after this repair remains unmeasured.

## Slurm result priority and atomic final batch flush (2026-12-15)

**Confirmed user request:** service received results before new work admission,
apply related safe improvements, then commit and push the implementation.

**Observed runtime evidence:** iteration 8 used about 13 of 384 allocated CPU
cores. Non-blocking stack dumps found 35 reader threads across four claim owners
blocked publishing to full result queues while main threads contended for SQLite
claims/writes. The preceding idle-read repair was already loaded. Small quota
batches still generated repeated claim, save and finalization transactions.

**Implementation repair:** each Slurm owner drains up to one queue capacity of
already-received events before admission, checking for newly arrived events
between claims/selections. Preserve stop checks, FIFO/per-slot ordinal order,
planning barriers, bounded queues and the existing blocking wait when no event
is ready. Only the owner persists results and releases slots after verified
native completion. Error/shutdown paths retain their durable drain/recovery.

After a verified native done/interrupted marker, buffered results and conditional
batch finalization share the existing atomic DB operation. Already-flushed batches
retain their ordinary finalization transaction. Partial native batches remain
claimed at the committed cursor; storage failures retain journals, and replay is
idempotent. The separate legacy result writer keeps its existing lifecycle.

Keep all scientific calculations, seeds, quotas, target limits, global diversity
selection rules and frozen candidate ordinals unchanged. Admission timing changes;
previously uncommitted results may become visible to future selections earlier.
Identical newly selected sets under different concurrent completion orders are
not claimed. Production CPU occupancy/throughput improvement is unmeasured.

Preserve existing jobs, fingerprints, claims and scientific results; no live
worker is restarted or reset to adopt this source. Original source/tests are
retained under `tmp/crem-result-drain-20261215/original` for frozen-run recovery.

## CReM idle-claim writer contention (2026-12-14)

**Observed runtime evidence:** minute sampling in EGFR iteration 5 found five
CPU-active native threads at 21:02 with 49,128 accepted molecules, while later
read-only snapshots still had about 398,000 unselected candidates and hundreds
of eligible parents. Tail batches shrank to 1–2 candidates under balanced quotas.
Repeated stack samples found 9–10 of 16 coordinators at BEGIN IMMEDIATE, sharing
the writer gate between idle claim polling, selection publication and results.

**Implementation repair:** CReM claim polling uses a read-only wait hint when
planning/selection is outstanding or all quota capacity is already reserved.
Pending parent/site/batch work bypasses the hint. Stale hints may defer one poll;
claims, stop/deadline/target transitions and exhaustion remain transactionally
rechecked. Update parent quotas only when their values change. Preserve quota
arithmetic, single-owner diversity selection, anchor ordering, batch bounds,
scientific calculations, atomic claims and durable result/restart behavior.
This reduces write admission overhead for the existing parallel node pools;
it does not introduce speculative reservations or parallel diversity decisions.

Existing running workers retain their loaded runtime. Preserve frozen hashes,
Slurm/native identities and claims; never reset live work to adopt this change.
The preceding source/tests are retained at
`tmp/crem-idle-claims-20261214/original`. Actual production CPU occupancy and
scientific speedup after this repair have not been measured.

## Explicit cancelled Glide recovery (2026-12-13)

**Confirmed user authorization:** retry only EGFR iteration-8 tasks 9127 and
9159 (40 unscored original compounds), preserving their original JobIds and files.
Read-only JobServer trees report FAILED / DISAPPEARED_FROM_HPC_QUEUE; matching
Slurm batches 613167 and 613168 report CANCELLED / 0:9. Cancellation cause and
actor remain unknown; this is not evidence of license exhaustion.

The explicit stopped-task maintenance API accepts an opt-in scheduler-cancelled
mode only with matching native batch identity, the above native failure reason,
Slurm CANCELLED evidence and an entirely terminal native tree. Existing claim,
score, downstream-selection and timeout guards remain. Hold driver/Glide locks,
back up SQLite, then requeue only those two tasks; the normal worker claims the
next attempt and uses ordinary submission fences. Preserve compound rows, scores,
payloads, kind, attempt history and frozen identities. This is authorized manual
maintenance, not an automatic retry policy. The preceding runtime is preserved
under `tmp/glide-cancelled-recovery-20261213/original/src`.

## LigPrep submission without a persistent WAIT client (2026-12-11)

**Confirmed user request:** submit new supervised LigPrep jobs without `-WAIT`,
then query their saved JobId and download verified completed results. This avoids
the long-lived native Python waiting client implicated by repeated gRPC TLS
`RSA invalid padding` messages; the precise TLS cause remains unconfirmed.

Persist launch intent before submission and JobId as soon as returned. Every new
submission returns pending, even on zero client exit or existing local output.
Later independently supervised LigPrep workers use the original installation's
`jsc info --tree --json`, require the named parent and well-formed job/status rows,
and wait for every returned job to be terminal before download. Only parent DONE
plus nonempty downloaded output permits the existing SQLite state commit. Keep
uncertain launches and failed queries for reconciliation; never resubmit them.
Saved commands/JobIds, including old WAIT launches, remain authoritative. The
standalone compatibility API without compound IDs retains synchronous WAIT.
Routine LigPrep submission and polling messages display the first eight
characters of UUID JobIds. The saved record and native queries use the full ID.
Scientific parameters, compound identity, CPU/NJOBS policy, driver scheduling and
other stage behavior stay unchanged. Existing running clients are not interrupted.
This changes the waiting path, not certificates or TLS verification, and does not
prove elimination of all handshake errors.

## Idiomatic Rust sterics refactoring (2026-12-09)

**Confirmed user request:** refactor Rust against the six supplied idiom/error/
ownership/concurrency/type/modularity criteria, without `unwrap` or `unsafe`,
using the latest stable Rust release available in 2026.

**Implementation choice:** keep the established Python signatures and errors;
separate PyO3/NumPy conversion from the pure Rust kernel. Use a typed 1-4 policy,
`Option` for bounded graph distances, iterator-based grid traversal and shared
clash accumulation. Reuse graph-search and repulsion-neighbor buffers within
each calculation. Use `thiserror` input errors and preserve their existing
Python `ValueError` messages. Forbid unsafe code and deny Clippy all/unwrap/expect
usage in the crate. This synchronous kernel adds no async runtime or threads.

Pin Rust 1.100.1 (2026-11-27) with Clippy/rustfmt in `rust-toolchain.toml`, set
Edition 2024 and declare the same minimum compiler in Cargo.toml. Include the
toolchain file in source distributions. The system compiler is not upgraded;
verification uses the isolated toolchain under the refactoring tooling folder.
The official release notes are https://doc.rust-lang.org/releases.html.

Preserve arithmetic/reduction and example order, topology validation,
GIL ownership and all scientific/workflow settings. Unknown policy strings retain
the existing inclusion behavior. Preserve the preceding runtime under
`tmp/rust-sterics-refactor-20261209/original` for original-version recovery;
never rewrite saved identities or reset/resubmit live or uncertain work.

The existing numerical and production-validation limits below still apply.

## Rust sterics kernels (2026-12-09)

**Confirmed user request:** implement a Rust extension only for the final
receptor/intraligand clash checker and fixed-receptor repulsion energy/gradient;
keep the rest of Generate in Python/RDKit.

**Implementation choice:** PyO3/NumPy `_sterics_rs` owns a fixed-receptor spatial
grid, per-pose topology-distance exclusions, overlap counts/examples, and the
existing smoothed quadratic repulsion formula. Preserve strict `overlap >
tolerance`, atom policies, 1-2/1-3 exclusions, all 1-4 policies, maximum-overlap
and first-eight-example ordering. Repulsion neighbours are recomputed at every
evaluation and accumulated in receptor-index order. Keep RDKit force fields,
constrained embedding, SciPy L-BFGS-B, gradients for fixed/movable atoms, seeds,
convergence evidence, pose acceptance, SQLite and stage supervision unchanged.
Native calls copy their coordinate inputs before releasing the GIL and create
no additional worker threads.

Source installations build the extension using Cargo/Rust and setuptools-rust;
wheels contain the compiled library. An unbuilt source tree retains the original
Python reference implementations. An incompatible/broken native library raises
its import error. Record the selected backend and compiled-library SHA256 in
runtime versions, frozen generation identity, Slurm submission identity and
calculator version handshakes. Mixed or changed backends fail existing recovery
checks; never overwrite fingerprints or reset/resubmit live or uncertain work.
Preserve the preceding runtime under `tmp/rust-sterics-20261209/original` for
original-version recovery. Existing live workers retain their loaded runtime;
this change does not upgrade existing jobs in place.

**Evidence limits:** floating-point reductions need numerical tolerances; bitwise
identity of optimized trajectories and production Generate speedup are not
established. Artificial-coordinate parity, finite-difference gradients and real
RDKit MMFF/UFF optimization tests verify the unchanged formulas and gates. This
remains a steric model, not an affinity calculation.

## GBSA submission commands in normal logs (2026-12-07)

**Confirmed user request:** display Amber, Prime and MD-GBSA calculation
submission commands in normal console output, like LigPrep and Glide.
New Amber Slurm submission journals retain the exact sbatch argv and the owning
stage displays it once when acquiring the JobId; direct SSH Amber launches show
their launcher command. Native Prime and MD operational adapters announce the
actual argv only at a new launch, and the SSH caller renders it as `$ ...` using
the same compact path/quoting formatter as LigPrep/Glide. Ordinary and legacy
Prime launch/retry paths also display commands at normal verbosity. Status polls
do not repeat launch lines. Machine-readable native responses remain separate.

This is logging only: preserve native argv, scientific settings, journal ordering,
JobIds, recovery, claims and completion evidence. Frozen helpers already saved in
existing runs remain authoritative; old helpers/journals without command output
remain recoverable and are not overwritten or resubmitted to add logs. Existing
running workers retain loaded code; no restart is required for this change.

## Duplicate-reduction follow-up (2026-12-06)

**Confirmed user request:** implement the six additional reviewed refactoring
steps. This changes ownership and phase boundaries, not the approved scientific
or scheduling protocol. Historical scheduling uncertainty remains unresolved.

1. Fixed radius-2/2048 Morgan generators use `chemistry.fingerprints`; the
   configurable CReM 2D fingerprint remains driven by its frozen settings.
2. Package Amber pending publication delegates through `_job_record` to the
   existing standalone Amber writer. Its bytes, suffix, exceptions and no-fsync
   behavior remain distinct from the JobId `.tmp` writer and durable fsynced
   native journals. Uploaded helpers acquire no new package dependency.
3. Standalone `schrodinger_queries` owns JSON-line decoding and modern tree
   evidence classification. The package guard and registered-remote queries
   share it while explicitly retaining their different required-field policies,
   messages, native options, environments, exceptions and cache lifetimes.
   Frozen native MD/legacy helpers remain independent deployment boundaries.
4. `chemistry.property_values` owns repeated scalar descriptor calculations and
   Ro5 arithmetic. Molecule/H/map preparation, call order, field names/types,
   rotatable-bond definitions, invalid-value handling and selection stay with
   their original owners. CReM source fences include both new shared leaves.
5. Glide submission/tail collection, MD Prime admission and Prime claim finishing
   have explicit synchronous phase helpers. Parallel Glide result persistence,
   frame/collection futures, failure drains, worker-owned SQLite and native
   submission guards retain their original ordering and lifecycle.
6. Seven inline native scientific scripts move to packaged byte-preserved
   `_native_templates/*.py.txt` resources; output filenames/bytes stay exact.
   The two long legacy workflow implementations move to `legacy_workflow` with
   call-scoped core bindings; the core keeps the same public signatures and
   callbacks. Supported legacy entry points are retained, not deleted.

Keep claim-time transactional checks and result/identity verification at each
trust boundary. Never infer external completion from process exit or cached
output. Never rewrite frozen source hashes or reset live/uncertain work to adopt
this source version. The immediately preceding source is retained under
`tmp/refactor-duplicates-20261206/original` for original-version recovery.

## Six reviewed refactoring boundaries (2026-12-06)

**Confirmed user request:** implement all six reviewed refactoring steps. The
implementation preserves existing scientific, scheduling, transaction and
restart policies; these changes assign implementation ownership rather than
introducing a new workflow or scientific protocol.

1. Shared `completion` owns existing reference/native completion predicates and
   iteration selection. Driver APIs delegate with current callback bindings;
   stages call the shared owner directly. Amber's existing Glide-manifest gate
   is owned by Glide recovery, retaining its original short circuits and order.
2. Eighteen active core implementations move to reference, LibInvent training,
   LigPrep flow and Glide I/O modules. Existing core signatures and dynamic
   compatibility callbacks remain. Generated vendor helper files retain their
   exact bytes/names and existing legacy runners remain supported.
3. Pure log formatters own the existing compact Amber and Glide messages.
   Work-start signals, verbosity, deduplication and timer protocols stay intact.
4. Active backend selection passes explicit process targets/search/probe/MCS
   callbacks instead of installing module-global scientific bindings. Legacy
   install/uninstall APIs retain their characterized compatibility behavior.
   Calculator receive/persist/finish and MD binding/coalescing decisions have
   focused helpers; native readers, claims, durable drains and writer lifetimes
   retain their previous order and behavior.
5. Project TOML loading composes small path/assembly helpers and identical pure
   validation predicates. Dict mutability, key/evaluation order, defaults,
   aliases, exact errors and live MD re-reading are preserved.
6. Persistence uses a narrow six-method late-bound legacy adapter; static
   TypedDict/Protocol contracts document existing records without runtime
   coercion or schema changes. Streaming generator/connection boundaries remain
   in the facade. Tests target the implementation owner while retaining legacy
   API and fork/recovery compatibility tests.

The source guards remain enabled; implementation changes require preservation
of the prior runtime for original-version recovery. New source locations are
included in existing glob fences where applicable. Do not overwrite saved
fingerprints, native job identities, claims or scientific results to adopt this
refactor. Historical scheduling ambiguity and other uncertainty labels remain.

## LigPrep full CPU budget and four subjobs per core (2026-12-06)

**Confirmed user request:** use all 384 CPU-partition cores for this EGFR
project's new LigPrep jobs and queue four subjobs per core. Its `ligprep-cpus`
is 384, producing `-HOST slurm-cpu:384 -NJOBS 1536` for 50,000 input compounds.
The shared LigPrep option builder uses `min(compound_count, 4 * explicit_slots)`;
explicit CPU overrides remain authoritative and multi-host explicit slots are
summed. Small inputs never request more subjobs than original compounds. Bare
hosts with no CPU/slot budget retain their prior vendor concurrency and counted
splitting rather than guessing capacity. This supersedes the previous maximum
100-inputs-per-subjob policy when an explicit slot budget is known.

Concurrency and splitting change only. Keep pH 7.4, tolerance 1.0, Epik states 2,
stereoisomers 1, CMPID identity and the prohibition on `-r 1`. Saved LigPrep jobs
recover using their original commands and JobIds; do not cancel or resubmit
live/uncertain jobs to adopt the new budget. No additional sbatch wrapper or
Glide resource-policy change is introduced.

## Parallel CReM planning and 2D pool computation (2026-12-06)

**Confirmed user request:** distribute per-parent site planning and 2D candidate
validation/descriptors across the existing Slurm calculator slots. Parent setup
creates ordered site tasks; SQLite atomically claims each site independently.
Native calculators run the unchanged methyl probe and radius-decrease policy,
with the same seeds, `grow_mol(..., ncores=1)`, chemistry checks and deadlines.
Only claim owners persist fsynced site-specific probe journals and finish claims.
A parent's plan is published only when every site is durably finished, in its
original site order. All parents still finish before the global 2D pool begins.

Pure canonicalization and quality/fingerprint calculations run in bounded
64-molecule native chunks. The owner consumes replies in frozen input order,
retaining original canonical identity, first operation/duplicate owner, balanced
round-robin admission, quality values, Morgan settings, anchors and diversity
policy. Idle owners release native sessions at the pool barrier so the pool
owner can use the whole existing allocation, without additional Slurm jobs.
Native calculators never open workflow SQLite databases. Retry/transport errors
retain claims and durable results rather than becoming scientific failures.

Additive site-task schema migration and abandoned-claim rearming occur under the
existing exclusive stage-lock lifecycle; completed probes/plans/pools/results
survive. Existing local/SSH planning keeps its sequential compatibility path.
Source fingerprints change: preserve the original runtime for old-run recovery,
never rewrite saved hashes or reset live/uncertain native jobs to adopt this
implementation. Speedup and full 384-core occupancy during every planning phase
are not established by local tests; workload size, ordering and tail work matter.

## Glide docking minimization iteration cap (2026-12-05)

**Confirmed user request:** include `MAX_ITERATIONS 50` in newly generated Glide
inputs. The shared constrained SP input writer emits it for both explicit SMARTS
and MCSSMARTS paths. The installed Schrödinger 2026-1 `glide -k` lists this integer
keyword as the maximum iterations during docking minimization (native default
100); the user revised the requested explicit cap from 25 to 50. Keep pose count, strict core constraints,
RMSD tolerance, CPU/memory allocation and the separate 1,800-second job timeout
unchanged. Existing saved inputs, queued/running jobs and retry recovery retain
their original input identity; do not rewrite their files or checksums.

## Complete reviewed ownership refactoring (2026-12-05)

**Confirmed user request:** continue the remaining reviewed refactoring through
implementation and verification. `database.py` remains the workflow SQL entry
point; internal `_persistence` modules own implementation by domain. Existing
signatures, decorators, caller-owned transactions and legacy dynamic hooks are
preserved through explicit call-scoped API bindings. Legacy workflow SQL callers
delegate their existing cursor operations to the DB layer without new commits.

LibInvent decomposition/refinement has workflow-independent implementation paths
with compatibility wrappers for old core/decoration hooks. Combichem settings
are assembled through small validation/path/backend helpers, preserving mutable
dict/namespace behavior, validation order, defaults and local/remote path rules.
These changes do not alter scientific algorithms or scheduling policies.

Slurm's source fence includes the extracted `_persistence` implementation files
as well as the database facade. Source hashes change for this release; saved
hashes and uncertain/live work must never be rewritten or reset to deploy it.
Preserve the complete pre-refactoring runtime for original-version recovery.

## Earlier incremental Prime/Glide delivery (2026-12-05)

The scope below records the earlier delivery; the completed ownership refactoring
above supersedes its pending DB/config boundary.

**Confirmed user request:** proceed with the reviewed incremental refactoring.
The first applied boundaries move Prime preparation/recovery/run/publication
orchestration to `stages/prime_gbsa_flow.py` behind unchanged `_core` signatures,
and move the supervisor's Glide evidence inspection to `glide_recovery`.
Preserve legacy hook lookup/capture timing, SQL text/transactions, native
commands, local-evidence short circuits and exception reporting. This is an
implementation ownership change, not a new scientific or scheduling policy.

The three Prime SQL reads and compatibility hooks remain in `_core` pending a
separate database deployment boundary. No database/config/native helper source
or saved fingerprint is changed by this delivery. Broader DB/config separation,
legacy hook retirement and CReM performance-policy changes are not applied here.

## Supply CReM selections without draining active Slurm batches (2026-12-04)

**Observed bug / implementation correction:** iter02 job 517724 allocated two
192-core nodes, but a DB snapshot contained only 12 running product batches.
Both calculator pools existed with 192-core process affinities. A short process
CPU sample showed cpu1 nearly idle and cpu2 using about nine cores. Claim owners
deferred `crem_select` until all their active batches completed, serializing
replenishment and leaving most calculator slots unused.

Run the worker-owned, SQLite-claimed `crem_select` immediately while previous
native batches continue; it uses no calculator connection. Keep input/frame/plan
and pool bookkeeping behind the existing drain barrier. Preserve selection tokens,
balanced accepted+reserved quotas, global anchors, scientific calculations,
ordinal order within batches, bounded result journals and error draining. This
removes a supply barrier; it does not guarantee full occupancy during planning,
pool construction, serialized selection, insufficient work or final drainage.
Existing running workers retain loaded code. Preserve frozen source checks and
live jobs/results; do not rehash an incomplete generation to apply this fix.

## CReM result identity and unspecified stereochemistry (2026-12-04)

**Observed bug / implementation correction:** a frozen 2D candidate can have an
unspecified stereocenter that the existing 3D calculation assigns. Literal SMILES
equality rejected valid results and retained their recovery journals. Persistence
now allows this refinement, requiring identical molecular graphs including
isotopes, formal charges and bond orders, plus chirality-aware matching of all
stereo specified in the candidate. Reject loss/inversion of specified atom or
bond stereo. Keep the frozen candidate unchanged and retain the actual 3D result
identity. This corrects result validation without changing pose-search protocols,
seeds, frozen plans, quotas or native job recovery rules.

## Balanced 2D oversampling before CReM 3D validation (2026-12-04)

**Confirmed user request:** implement the second proposed method: collect an
approximately tenfold 2D candidate pool with equal opportunity for each selected
parent elite, then prioritize chemically diverse candidates for 3D validation
until the final novel-valid target is reached. For 100 parents and target 50,000,
the pool cap is 500,000, initially about 5,000 candidates and 500 accepted children
per sufficiently productive parent. Counts are upper bounds, not fabricated quotas.

**Implementation choices:** new integrated CReM generations freeze
`balanced_2d_diverse_3d_v1`. Finish every parent's existing methyl-probe/CReM site
plan before any full child pose searches. Retain the original raw plans. A claim
owner constructs a globally unique pool excluding project/input identities;
deterministic hash ordering across sites and parent round-robin admission avoid
first-parent/site monopolization. Empty/exhausted parents' shares redistribute.
The ordinary standalone CReM path retains its existing scheduling.

Store pool identities, operations, Morgan radius-2/2048-bit fingerprints, RO5/QED/SA
quality values, selection claims, selected ordinals and parent quotas in SQLite.
Only independent claim owners publish this state. Pool construction/diversity
run in a claim-owning worker, outside the driver; existing Slurm pools still own
CReM enumeration, methyl probes and full 3D calculations and never open workflow
SQLite. Select bounded parent batches from the better remaining quality half
(RO5 violations ascending, QED descending, SA ascending, canonical SMILES ties),
seeding MaxMin with its best candidate and up to 256 deterministic global
accepted/in-flight representatives. This is bounded approximate global diversity,
not exact MaxMin against all 50,000 selected molecules, and builds no global
quadratic distance matrix. Unselected quality reserves remain available for
backfill. Do not introduce new hard drug-likeness filters or bypass later stages.

Atomic water-filled quotas include accepted children plus in-flight reservations.
Failed results release reservations; exhausted pools transfer their deficits.
Exactly-once result persistence prevents duplicate counting; accepted counts and
the final global target cannot be exceeded. Interrupted selection claims may be
recomputed; the committed pool, operation order, batch cursors, reservations and
results survive restart. Retain original operation ordinals for assembly UIDs and
search seeds, fixed cores, one-fragment growth, scientific 3D protocols, project
deduplication and native retirement/publication barriers. A smaller exhausted pool
can finish below target; time limits/errors do not certify completed generation.

Existing completed generations remain unchanged. Changed incomplete scientific
fingerprints still fail closed; never migrate/relabel an existing plan, reset a
live pool or overwrite scientific helpers/results to apply this new protocol.
The new module/settings are fingerprinted. No production run was reset or native
calculation submitted manually for implementation verification. Large-pool native
throughput and improved affinity/diversity are not established by mock tests.

## Double newly planned shared Glide batches (2026-12-04)

**Confirmed user request:** approximately double original compounds per Glide
subjob. For newly enrolled ordinary shared plans, calculate the existing
RotB/runtime-derived prepared-state baseline first, then multiply it by two.
The minimum original-compound count increases from 10 to 20, superseding the
2026-11-20 minimum for new plans. For example, a 27-state baseline now targets
54 states. Packing still keeps every LigPrep state of a molecule together,
never mixes references, and merges undersized tails within their reference.
Whole reference groups smaller than 20 remain together.

Keep the base RotB formula, preceding-iteration runtime estimation, scientific
inputs, docking constraints, scores, native timeout, CPU/memory/license budgets
and recovery unchanged. Scaling is applied after runtime estimation and its
base cap. Existing frozen pending/running/uncertain plans are not repacked or
reset; the new policy takes effect when a worker enrolls a new reference plan.
Larger jobs may run longer; packing tests do not certify native throughput.

## Prepare CReM candidates on Slurm calculation nodes (2026-12-03)

**Confirmed user request:** move CReM candidate preparation onto calculation
nodes after observing allocated but idle cpu2 cores. This supersedes the earlier
Slurm description that fragment enumeration/reassembly runs on the coordinator.

**Implementation:** the local claim owner sends each methyl-PASS site's parent
MolBlock, full-precision UID/coordinate history, site and effective radius through
the existing authenticated calculator connection. Select a planning client by
parent pose ID across the owner's assigned slots, rather than concentrating every
owner's CReM work on its first node. Planning still waits for that owner's active
batches to drain before reusing a client. The node calls the unchanged
`site_candidates`: CReM enumeration, protected atoms, deterministic seed,
`ncores=1`, fragment extraction, exact isomeric reassembly, deduplication and
ordering remain identical. Nodes may read the CReM fragment library; they never
open workflow/project SQLite or claim/persist work. SQLite state, journal writes,
per-site radius reduction/deadline checks and final plan publication remain local.

Keep saved pools/legacy plans unchanged. Scientific/library errors are returned
as the existing UNRESOLVED crem_generation result with radius attempt history;
transport/malformed replies stop the owner with its claim and probe journal
retained, without publishing an empty/sparse fallback pool. A lost reply can
repeat only the unfinished deterministic preparation, not committed pools.
Local and non-Slurm generation retain their prior path. Existing allocation and
integrated source fingerprints still fail closed on changed incomplete runs;
do not rehash saved plans, overwrite frozen settings, restart live jobs or reset
results to apply this change. Running workers retain their loaded implementation.

**Evidence limits:** isolated node subprocess tests use real RDKit/CReM and TCP,
compare exact local/node candidate lists (including empty sites), forbid local
candidate work and node access to workflow SQLite, and verify journal recovery
after response loss, library errors and corrupt replies. Existing integrated
two-iteration and failed-allocation recovery coverage remains applicable.
No production allocation was submitted/restarted for this change; native Slurm
throughput, full 192-core utilization and affinity are not established by these
tests. Candidate preparation remains per-site within each claim owner's planning
pass; this change does not promise simultaneous use of every reserved core.

**Verification:** 189 affected tests passed, one native opt-in test skipped.
After spreading planning requests across assigned slots, the 26 affected Slurm
integration tests passed again (one native opt-in skip). Full suite: 3,271 passed,
eight skipped. Editable install, compileall, package/CLI imports and whitespace
checks passed. Existing multiprocessing/fork warnings remain. No production DB,
allocation, submitted job or frozen generation fingerprint was changed manually.

## Collect MD runs with recovered native child attempts (2026-12-03)

**Observed runtime evidence:** iteration 1 committed MD-GBSA scores but the next
worker stopped at remote cleanup. A read-only JobServer tree query for CMPID_104
showed parent `ec2fc38b-eeaf-11f1-b9b1-3cecef0ebb4e` DONE after node requeue,
an older md_7 child CANCELED / KILLED_BY_PARENT, and a replacement md_7 DONE.
Scientific collection already accepts a DONE parent with all children terminal;
cleanup incorrectly required every historical child attempt to be DONE.

**Implementation correction:** compound and final-run cleanup query the complete
native tree with `jsc info --json --tree`. Require the saved parent DONE and every
returned child terminal (DONE, FAILED, STOPPED or CANCELED), matching existing
scientific collection. This supersedes the historical all-children-DONE cleanup
wording for successful, verified, committed ensembles; it does not make failed
parents or failed compounds eligible. Missing parents, live/unknown children,
query errors, mismatched journals, uncollected evidence, locks and checksum errors
still prevent deletion. Recheck at archive and delete, preserve durable receipts
and recovery, and never reset jobs, scores, frozen helpers or selections.

Regression coverage includes recovered terminal attempts, failed/missing parents,
live/unknown children and a child becoming active between run archive and delete.
**Verification:** 258 affected cleanup/MD tests passed; compileall, package/CLI
imports and scoped whitespace checks passed. The corrected predicate also passed
a real read-only query of CMPID_104's native tree. No manual production DB edits,
job submissions, cancellations or cleanup requests were performed. At inspection,
37 ensembles were committed, 12 remote cleanup acknowledgments remained pending,
and no matching local driver/MD worker process was found. Recovery therefore
requires the project controller to run again. These status/transport checks do
not validate scientific calculations.

## Import supplied reference energies independently of calculation settings (2026-11-30)

**Confirmed user requirement:** when reference poses contain Amber, Prime or
MD-GBSA scores, store those scores in SQLite regardless of
`md-gbsa-local-compute`. Fresh reference import reads finite
`r_graft_{amber,prime,md}_gbsa_score` properties (with plain score-name aliases
and existing Prime aliases) without requiring cache metadata, stage enablement,
current backend or matching current calculation settings. Nonfinite values
remain unscored. This supersedes the earlier current-context restrictions for
importing supplied reference energies; it does not change new calculations.

Complete cached MD ensembles are validated under their saved protocol/context
and selection, including when MD is enabled with different TOML settings.
Preserve original provenance rather than certifying current settings. Retain
cache identity, pose/source signatures, target compatibility, finite statistics,
complete unique frames and atomic fresh/unclaimed DB safeguards. A scalar alone
does not create an ensemble, selection or MD-complete state. Existing live DBs,
scores, frozen jobs and native identities are not overwritten or backfilled.

**Verification:** 213 affected regressions passed; full suite: 3,252 passed,
eight skipped. Syntax/import and scoped whitespace checks passed. Separate fresh
DBs using the actual EGFR input restored all 72 exact energies and 24 complete
ensembles with local-compute false and true. No production DB or job changes;
these are storage/recovery checks, not scientific calculation validation.

## EGFR CReM annotated MD import configuration (2026-11-30)

**Observed cause:** the selected reference input contains all 24 annotated
Amber/Prime/MD scores, but `md-gbsa-local-compute = true` was commented out in
the current EGFR CReM TOML. Its actual default is false. The saved ensembles use
post-MD local Prime REAL_MIN, flexdist 6.0 and residue flexibility, so current
MD context validation correctly rejected them. Amber imported; Prime was also
ineligible for cache reuse with MD enabled and was recalculated.

**Configuration repair:** explicitly enable the matching post-MD local Prime
path and select the existing project-owned annotated input. Preserve all cache
validation and the false package default. An isolated fresh DB restored all
72 exact energies and 24 complete ensembles with no pending reference Prime/MD
work; 46 reference-cache/Prime tests passed. Existing live reference rows/jobs
were not changed: an already claimed DB cannot be backfilled by this correction.
This verifies storage/reuse, not scientific accuracy. No requirement changes.

## Short Glide batch input name (2026-11-29)

**Confirmed user request:** shorten `glide_license_retry.in`. Its historical
name described license-failure recovery, but the shared queue now also uses the
same preparer for ordinary first attempts. The filename alone does not indicate
an actual license failure. New preparations use `glide.in`, with native outputs
following that basename. Existing submissions retain their saved commands,
JobIds, old input/output filenames and exact recovery behavior; do not rename
live files, queue tables or run directories. Scientific input content and
scheduling are unchanged.

**Verification:** 105 affected Glide tests passed, including both old/new
basename recovery, successful collection and license-failure requeueing.
Compileall, package/CLI imports and scoped diff checks passed. No live files
or native jobs were renamed or restarted.

## Configurable Schrödinger license servers (2026-11-29)

**Confirmed user request:** remove license-server addresses from package source;
allow environment variables and TOML. The user explicitly selected precedence:
nonempty `SCHRODINGER_LICENSE_SERVERS` first, then nonempty `SCHROD_LICENSE`,
then `schrodinger-license-servers` in TOML. Values are ordered semicolon-separated
server lists; reject invalid TOML types, empty entries, whitespace inside server
entries and embedded NUL/newline characters. An omitted TOML option is unset.
This supersedes the earlier mandatory hardcoded virusgpu1/atlas preference.

**Implementation:** configuration remains in config.py. Pure TOML loaders expose
and validate the option; process startup applies it before reference/native I/O.
The process-local project option is also visible to I/O threads, without changing
os.environ. Child environments and SSH sessions receive the selected native
SCHRODINGER_LICENSE_SERVERS value, including generated Glide query clients and
frozen MD/Prime helpers. Glide's capacity query uses the same ordered list,
deduplicates servers and keeps per-server token flooring. No configured address
means native default discovery is unchanged; capacity checks require an explicit
list and fail closed rather than guessing a server or capacity. Installed 2026-1
lictool status --help confirmed --licsrv-hostport and its discovery behavior.

The current EGFR CReM project's former server order is explicit in its TOML,
with both environment variables taking precedence. Standalone combichem accepts
the same option and excludes it from scientific restart signatures. Native
commands, protocols, frozen scientific helpers, JobIds, results and submitted
jobs are preserved. Already-running controllers retain their loaded settings;
restart them to use edited TOML or environment values. No global shell, server,
license file or native job was changed by this development work.

**Verification:** full suite 3,245 passed, eight skipped; compileall, package/CLI
imports and scoped diff checks passed. Regressions cover all source precedence
combinations, TOML application before native initialization, thread/subprocess
and remote-shell propagation, parent-environment isolation, invalid lists,
per-server capacity flooring and unchanged scientific recovery. No actual
license checkout or scientific calculation was submitted; existing fork-related
deprecation warnings remain.

## Query a single retired Prime run without its helper (2026-11-29)

**Observed bug:** a single Prime-local registration used `remote_call('jobs')`,
which imported the saved `prime_gbsa_local_native` module. After its run/helper
was removed this raised `ModuleNotFoundError` and blocked unrelated LigPrep
completion. Multiple registrations already used the independent grouped query.

**Repair:** route that single Prime-local jobs action through the same read-only
query with one settings entry, preserving its response format, supplied root,
global modern/legacy listings, saved journals and uncertain reservations.
Scientific poll/verify/retry/check actions still use frozen helpers. No registry,
DB, native job or scientific result is removed or reset. Missing native records
and query failures retain their existing uncertainty/failure safeguards.

**Verification:** 119 affected query/guard/driver/Prime-local tests passed,
including subprocess execution without any frozen helper modules, full nested
trees, uncertain pool intents and unchanged frozen scientific actions.
Compileall, package/CLI imports and scoped diff checks passed. These checks
validate status/recovery plumbing, not scientific calculations. A real read-only
singleton query for the registered `primer` root
`graft-prime-5bc475a028e946ea9851286cb3dcfddd` succeeded and returned an empty
active/reservation list without importing the missing module.

## Prime GBSA disabled by default (2026-11-29)

**Confirmed user request:** omitting `prime-gbsa` must disable new Prime GBSA
calculations. The TOML loader now defaults to false; explicit true enables them
and explicit false disables them. This supersedes the previous true default.
Saved submissions/running claims retain their existing recovery safeguards;
no submitted job is cancelled, reset or deleted by this default change.
Annotated reference score imports and post-MD Prime settings are unchanged.

## Missing historical Prime records during LigPrep completion (2026-11-28)

**Observed cause:** two registered historical Prime roots still contain saved
JobIds, but their legacy JobControl DB files are absent on `prime` (currently
reporting `primer.local`). A read-only legacy active listing reported no active
jobs; this alone does not certify the saved jobs as complete. The grouped query
previously raised from the saved-root lookup, blocking unrelated LigPrep stage
completion before it could filter jobs by launch directory.

**Repair:** after successfully verifying the global active listings, represent
an explicitly missing saved legacy parent/child record as an `UNCERTAIN` Prime
reservation, retaining the saved parent JobId, launch directory, journal path
and missing identity. Unrelated stage completion can inspect that scope; new
Glide/Prime submissions remain fenced. Missing records from the global active
listing, other lookup errors and corrupt journals still fail closed. No saved
record is removed, no native completion is inferred, and no science changes.

**Verification:** 117 affected query/guard/driver/legacy-JobControl/Prime-local
tests passed, including missing parents/children, unrelated LigPrep completion,
retained submission fences and other query errors. Compileall, package/CLI
imports and scoped diff checks passed. A real read-only grouped query returned
the saved `prime-0-6b002d69` and `prime-0-6b00478b` as scoped `UNCERTAIN`
reservations without a traceback. Historical uncertainty still requires
reconciliation; this repair does not retire jobs.

## EGFR CReM reference input diagnosis (2026-11-28)

**Observed cause:** the current `examples/egfr-crem/egfr.toml` selected
`../egfr-input/egfr-ligands-docked.maegz`, an unannotated input containing Glide
scores only. The 24 annotated references remained in `egfr-crem-00/input`.
Copy that annotated MAEGZ into the current project's own `input` directory and
select it explicitly in TOML. Initialization now reports the selected path,
finite annotated score counts and cache availability. Compatibility and
ensemble validation are unchanged; no scientific requirement is relaxed.

**Verification:** a separate fresh SQLite DB imported all 24 Glide scores,
72 exact Amber/Prime/MD energies and 24 complete MD ensembles, with no reference
work pending. Unknown Amber context remained unknown. The 58 focused reference
and project-boundary tests, compileall and package/CLI imports passed. Existing
running-state DB rows and jobs were not replaced or reset. These checks validate
storage/reuse, not scientific energy accuracy. Existing DBs do not automatically
backfill after changing the reference path; the corrected input applies to fresh
initialization.

## Prime server SSH alias primer (2026-11-24)

**Confirmed user request:** rename the program's Prime host to `primer` in source
and TOML. New Glide-local, Prime-local and post-MD Prime-local settings default
to `primer`; this replaces the previous `prime` Glide default and legacy `adam`
Prime/MD defaults. Current project TOMLs and local-compute example TOMLs use
`primer`. Explicit custom host overrides remain supported. Shared directory
paths, native localhost compute hosts, stage names, executable names and scores
are unchanged. Saved selections, submitted-job journals and retired-server
registrations retain their frozen endpoints for recovery; historical output
and backup TOMLs are not rewritten. No existing job or database is migrated.

**Verification:** 276 affected configuration/transport/recovery tests passed;
the full suite passed 3,208 with eight skipped. All current project/example
TOMLs parse with the expected host values; compileall, package/CLI imports and
diff checks passed. Existing multiprocessing warnings remain. Tests use mocked
transport and do not verify SSH connectivity to `primer`.

## Bound post-MD Prime batching latency (2026-11-24)

**Confirmed user request:** start post-MD GBSA for ready compounds while other
selected compounds are still in MD, after comparing an Antigravity review with
an independent implementation assessment. Iter10 evidence shows 24 compounds
with five snapshots each (120 total), below the 192-slot full-wave threshold:
first MD finished at 14:36:49 KST, last MD at 14:47:29, and Prime started at
14:48:05. These native journal timestamps establish scheduling delay, not a
scientific accuracy or controlled performance benchmark.

**Implementation choice:** the independent MD worker tracks each prepared,
unbound task with a monotonic timestamp. Request a new native batch after
fifteen seconds without another newly prepared unbound input and no active
frame preparation, or after sixty seconds from the oldest unbound input even
when frame preparation is still running. Full CPU waves and final smaller waves
remain immediately eligible. Later arrivals and fenced submission
attempts retain the oldest waiting task's absolute deadline. Successful pool
binding removes that task's timer; restart starts a new bounded coalescing period.
This supersedes the mandatory full-wave wait in the 2026-11-21 implementation;
192 remains a concurrency cap, not a minimum input count. The sixty seconds bound
only intentional batching delay after frame preparation, not native admission,
other active/uncertain work, transport, verification or controller polling.

Keep native pooling and actual-frame NJOBS, frozen scientific helpers/settings,
replica separation, durable native identities and uncertain-intent reservations,
cross-project Glide/Prime exclusion, native parent/child verification, archived
coordinates and single-owner SQLite publication. No driver scheduling or
scientific protocol change; never reset results or cancel/relaunch existing work.

**Design review:** Antigravity recommended a quiet period plus an absolute
ceiling to avoid fragmenting near-simultaneous MD completions into tiny serialized
Prime parents. Adopt fifteen seconds quiet / sixty seconds maximum as operational
choices, not measured optima. Its example gated both paths on no active frame
preparation; reject that gate for the absolute ceiling because a slow transfer
would otherwise recreate an indefinite barrier. Keep per-task timestamps so
later arrivals and fenced retries cannot extend an older input's ceiling. CPU
utilization and predicted speedups in that review were not independently
measured and are not certified here.

**Verification:** four new regressions cover quiet-period coalescing of later
frames while another MD runs, a partial batch while the last MD
is still running, a deadline surviving later arrivals and a fenced submission,
and a partial batch publishing before unrelated slow frame preparation fails.
Existing full/final wave tests use a stopped clock to verify immediate eligibility;
existing recovery, native-pool, replica and owner-only persistence tests remain.
The focused MD suite passed 228 tests; the full suite passed 3,208 with eight
skipped. Compileall, package/CLI imports and scoped diff checks passed. Existing
multiprocessing/fork deprecation warnings remain. Mock tests validate scheduling
and recovery, not native scientific calculations or production speedup. No
production job was stopped/submitted and no production DB/result was changed.

## Continuous Glide admission and shared native status queries (2026-11-22)

**Confirmed user request:** reduce repeated status queries to the same server
and keep available Glide slots replenished, preserving scientific behavior and
all existing work. Read-only observation found approximately five-minute gaps
between serial submission waves, about 100 active jobs despite a 214-job SLM
ceiling and idle Slurm CPU capacity.

**Implementation:** group supported remote registrations by submission host and
compatible Python runtime. Stream a read-only query session without modifying
frozen helpers. Modern trees are memoized by user, verified JobServer scope and
JobId for that invocation; canonical-client fallback avoids unverified aliases.
All registered roots still inspect native journals and unsubmitted pool intents.
Distinct legacy installations and ownership qualifier flags remain separate.
Modern queries use up to four independent CLI processes; legacy database API
reads remain serialized. Every new guard obtains fresh status, and lookup errors
withhold submissions. No registry entry is discarded for being old or missing.

The shared Glide service keeps its single result collector alive while the
submitter admits finite waves of at most 32 jobs. Up to four input preparations
overlap; native submission, durable intent and returned JobId remain sequential
under the existing cross-project fence. The collector queries up to four native
trees concurrently and remains the sole scientific score/pose publisher.
A non-destructive glide_native_terminal table stores complete terminal-tree
proof by task, attempt and native JobId. Verified ended calculations release
compute reservations before download/import/merge, but their queue stays pending
scientific publication. Atomic shared claims count only unreleased reservations;
legacy serial claims retain their old conservative default. New retry attempts
cannot reuse earlier terminal proof. Unknown intents, live children and changed
identities never release a slot. GBSA readiness and publication barriers remain.
A completion event wakes admission with a five-second fallback poll. CPU/SLM
budgets, complete compound-state grouping, cached queues, SP constraints, scores,
poses and existing JobIds are preserved. No live/uncertain native jobs are reset.

**Verification:** full suite 3,204 passed, eight skipped; 1,090 affected tests
passed before the final focused ownership-qualifier regression. Focused tests
cover same-server reuse, distinct servers, fresh guard cycles, every uncertain
root, live children, malformed queries, no ownership promotion, early slot
release with slow collection, atomic capacity, retry generations and concurrent
preparation with sequential launch. Syntax/import and diff checks pass. A real
read-only grouped global query completed in 20.54 seconds. The historical
297-second submission gaps include other phases and are not a controlled
before/after benchmark; sustained throughput improvement requires observation.

**Operational application:** interrupted only the iter6 Glide controller at a
verified read-only/idle boundary. The existing Slurm jobs continued; its driver
started the replacement controller. Frozen reference plans, earlier docking
scores and saved native identities were verified preserved. Initial post-rollout
observations: submission median 1.33 seconds versus the earlier 2.24 seconds,
and an observed between-wave gap of 28.59 seconds versus earlier roughly
297-second gaps. Live admission logs reported 25.52-26.63-second guard checks.
These are observations from a changing live queue, not a controlled scientific
benchmark or a guarantee of sustained 214-slot occupancy.
At 12:37:43 KST, Slurm reported 200 running Glide jobs and both CPU nodes
in use; this confirms improved live concurrency relative to the earlier roughly
100-job observations. Frozen plans, prior scores and saved JobIds were checked
again and preserved. No native job was cancelled or scientific result reset.

## Fill the 192-core post-MD Prime queue across compounds (2026-11-21)

**Confirmed user request:** post-MD Prime calculations must be able to use all
192 configured CPU slots. Iter1 native evidence showed 250 one-compound batches,
each with five snapshots, and a maximum of only five simultaneous CPU tasks.

**Implementation:** the independent MD worker prepares frames in up to four I/O
threads and collects/validates outputs in up to four separate I/O threads.
Only the owning thread admits native Prime work and updates SQLite. A new native
batch accumulates at least a full configured CPU wave across distinct compound
IDs (39 compounds / 195 snapshots for five snapshots and 192 slots); the final
smaller wave is flushed once no further MD/frame inputs are coming. The existing
pool combines actual ready snapshots into one MAEGZ, sets NJOBS to the actual
frame count, and retains HOST localhost:192 as the concurrency cap. Snapshot
protocol, energies, REAL_MIN options, molecular/frame identities and replica
separation do not change. No new native options or scientific helper versions
are introduced.

GPU admission continues independently while frames accumulate and CPU work
runs. Existing pool bindings, individual native journals and uncertain intents
recover exactly; cross-project Glide/Prime exclusion and native parent/child
completion checks remain mandatory. Cached outputs only nominate collection;
each complete ensemble is reverified and archived before immediate owner-thread
persistence. Every replica must be verified in this invocation before a compound
can commit. An I/O error stops new preparation/submission, drains already ready
verified outputs for persistence, and preserves uncommitted work for restart.
Native queues, results and frozen settings must never be reset to apply this.

Identified native parents use an operational poll-existing action, avoiding
unrelated global admission queries while recovering/publishing results. The
remote adapter requires a nonempty saved JobId before entering the poll and
again at the actual native call; missing/uncertain/changed journals refuse new
submission. New batches and uncertain recovery retain the full submission
guard and cross-project exclusion. Regression cases cover a journal disappearing
between checks and the worker choosing this non-submitting path.

**Verification:** full suite 3,189 passed, eight skipped; affected MD,
recovery, cleanup, reference-cache and guard cases passed. Regressions cover
40 compounds / 200 actual snapshots with HOST localhost:192, a small final
wave, full-wave launch before an unrelated slow/failed preparation, owner-only
SQLite persistence, cached-result rejection during preparation, and draining
verified results after peer I/O failure. Existing multi-replica revalidation,
legacy/uncertain pool recovery, checksum, native parent/children and cleanup
gates pass. Compile/import and diff checks pass. Mock energy tests do not
establish scientific accuracy or guarantee live CPU utilization.

**Operational application:** replaced only the iter2 local controller, preserving
its frozen 250-compound selection/settings, existing native jobs and committed
scores. Recovered and committed the 25 earlier one-compound Prime results. The
new native parent prime-0-6b00e3a1 was submitted at approximately 09:20 KST with
43 compounds, 215 snapshots, HOST localhost:192 and NJOBS 215. Its JobControl
record and batch request match; native child registration was observed in
progress. This verifies live batching/admission, not sustained 100% CPU usage.
Additional focused coverage totals 388 passing cases after the identified-parent
poll integration test. Existing multiprocessing deprecation warnings remain.

## Refill MD GPU slots as native status replies arrive (2026-11-20)

**Confirmed user request:** avoid a trough in GPU utilization while completed
MDs wait for a complete sequential status sweep before replacement submission.
The observed 250-compound run had a 20-GPU cap; 18 of its initial 20 native
Slurm jobs had completed while only three replacements had been submitted.

**Implementation:** reconcile missing/queued progress with native journals before
new admission. Query existing owners using at most four concurrent read-only
MD status calls; serialize checkpoint updates, uncertain-intent recovery and
new submissions in the admission owner. Refill immediately after each verified
completion/failure reply rather than waiting for unrelated status queries.
The background admission monitor continues independently of frame transfer and
Prime work. Adapter upload is locked once per endpoint/run/hash to prevent
concurrent queries racing on its upload file.

Preserve the frozen GPU cap, native parent/children completion checks, intent
before launch, unknown ownership reservations, shutdown/join/error propagation,
SQLite ownership and score/ensemble validation. No scientific helper, protocol,
existing JobId or result is rewritten; the driver still supervises stages
sequentially. Scheduling changes load at the next MD worker invocation.

**Verification:** 380 MD, recovery, cleanup, reference-cache and submission-guard
tests passed. A blocked peer-status regression verifies that a replacement is
launched before that peer replies, with durable launch intent and the GPU cap
preserved. Concurrent adapter setup is uploaded exactly once. Existing lost
reply, missing progress, parent/child completion, CPU overlap and shutdown tests
pass; compile/import and diff checks pass. Mock tests do not establish production
throughput or scientific accuracy. Applied to the existing iter1 run by sending
SIGINT only to its local MD controller; the supervisor started a new controller.
The frozen selection/settings were unchanged and existing Slurm jobs continued;
no native job was cancelled or scientific result reset.

## Reuse annotated reference scores with unknown Amber context (2026-11-20)

**Confirmed user request:** after clearing execution data, a fresh run must reuse
Amber, Prime and MD-GBSA scores already saved in the reference-pose file. The
24 EGFR annotations contain finite scores and full MD ensembles, but their
saved Amber context is null; target, Prime and MD contexts match current inputs.

**Implementation:** accept an unknown (null) Amber context for these validated
reference annotations, print the uncertainty on import, and retain the original
null context in imported MD provenance rather than certifying current Amber
settings. Explicit incompatible Amber contexts remain ineligible. Preserve
identity, pose/source signatures, target, Prime settings, MD protocol/selection,
finite scores and complete-ensemble/statistics checks. Restore only a fresh,
unclaimed reference DB; never alter running/existing scientific work. This
supersedes the earlier rule that null Amber context prevents annotation reuse;
it does not relax publication's provenance checks or certify Amber settings.

**Verification:** 37 reference-cache/project-boundary tests passed, including
unknown-context reuse, known incompatibility rejection and incomplete-ensemble
rejection. A separate temporary project initialized from the actual 24-ligand
MAEGZ imported all 72 Amber/Prime/MD energies exactly, retained null Amber
provenance and required no reference calculations. Compile/import and diff
checks passed. No production reset or new scientific calculation was performed.

## Optional Prime-server local Glide (2026-11-18)

**Monitor persistence repair (2026-11-20):** moving EGFR output to
output-09-iter09 left two registered output-relative Prime monitors missing and
blocked the new iteration-0 Prime worker before submission. Keep retired-server
monitors under the registry's user-cache glide-monitors directory, keyed by the
complete saved transport settings, independently of project output paths. Reuse
matching monitors, rebuild missing wrappers from saved settings, and retain the
cross-project native-job exclusion. A missing/unrecoverable registration still
fails closed and now reports its exact path; never silently drop it.

Recovered both current legacy registrations from their actual moved backend
markers, backed up registry/evidence under glide-monitor-repair-20261120-202156,
and replaced them with stable monitors for the same Prime endpoint. Read-only
endpoint and full JobServer checks passed; the existing driver then entered
Prime GBSA running for all 24 references. No scientific DB reset or job stop was
performed. Regression coverage includes output moves, cleanup retirement/replay,
live-job exclusion and missing registrations: 120 affected tests passed. These
checks do not establish new Prime scientific results.

**Confirmed user request:** `glide_local = true` executes Glide on the Prime
server, whose installation is `/home/schrodinger/default` and local JobServer
reports localhost:40813. The user confirms `/home1/prime_share` is shared
with Prime. Omission/false preserves existing execution.

**Implementation choices:** the independent SQLite-owning Glide worker retains
input preparation, scientific validation, shared batch admission, immediate
publication and durable JobId recovery. Only native Glide/jsc commands use SSH
to `prime`; compute HOST is localhost and no Slurm QARGS are added. Optional
`glide-local-host`, `glide-local-schrodinger`, `glide-local-work-dir` configure
transport; the shared work directory defaults to `/home1/prime_share` and is
verified before use. `glide-cpus` supplies concurrency (one CPU if omitted).
An iteration symlink exposes its shared Glide results at the normal stage path.
The saved backend pins transport, CPU budget and a copied grid. Nonempty legacy
iterations keep their original backend; never move live/uncertain submissions.
Saved Prime iterations recover there even if the flag is later disabled.
Persistent remote-client registration includes Prime Glide in cross-project
Glide/Prime admission checks, including shared-mount canonical-path aliases.

**Confirmed follow-up:** delete shared data after calculations finish and results
are collected. Verify SQLite docking/queue/publication barriers, every saved
native tree and orphaned active jobs before collection. Copy the complete stage
to local output, verify checksums and sync files, then publish it in place of the
stage symlink before deleting only that owned shared run. A durable local receipt
replays interrupted publication/retirement/deletion without new scientific jobs.
A local server monitor preserves cross-project exclusion after deleting the
shared client. Supervisor/standalone discovery revisits pending cleanup even
after compound scores are committed, including a publication gap without the
stage directory. Pending, active, unknown or uncommitted work stays in the share;
other projects and local results/DB are preserved.

**Verification scope:** configuration/transport/restart/fence regression tests
plus read-only native preflight on Prime verify localhost registration, running
JobServer, shared-file visibility and local preparation-client execution. An
isolated dummy-file run verified actual shared-folder publication/deletion and
post-cleanup monitoring. Regression tests cover SQLite/publication barriers,
live/unknown/orphaned jobs, corrupted copies, neighbor preservation and restart
after publication/retirement interruptions. No scientific job is submitted by
these checks; they do not establish docking accuracy, runtime behavior under
load, or scientific equivalence across versions.

**Verification:** full suite: 3,081 passed, eight skipped. Focused transport,
cleanup, restart and supervision regressions pass after the final registration
replay correction. Editable installation, compileall, package/CLI imports and
diff whitespace checks pass; existing multiprocessing warnings remain.


## Explicit full iter8 Glide reset for Slurm (2026-11-19, latest request)

**Confirmed user request:** fully initialize iteration 8 Glide, superseding the
earlier request to preserve its completed docking results. Retire only verified
terminal native work under driver/Glide locks. Archive the complete owned Prime
run and back up SQLite before clearing the latest iteration's Glide scores,
failures, queue/plans/audits, publication/runtime records and Glide timing. Restore
the original 50,000 compound rows to ligprepped; retain identities, reference
assignments, generation/LigPrep data and every earlier iteration. Refuse live or
uncertain jobs, incomplete upstream work, later iterations or downstream science.

Replace the Prime stage symlink with an empty local stage after archiving; retire
the old shared client through a working read-only server monitor before removing
the owned shared run. Keep native identities/results in the archive. With
glide-local=false, use-slurm=true and glide-cpus=324, verify that the fresh stage
retains the local 2026-1 submission suite and slurm-cpu host. Do not launch new
calculations as part of this preparation. Never apply this reset automatically.

**Operational verification:** all 2,283 saved native trees were terminal
(1,941 DONE, 342 STOPPED), with no orphaned active Prime jobs. The full Prime run
was copied and checksummed under backups/iter08-full-glide-slurm-reset-20261119-124214
beside the full SQLite backup and retirement/reset receipts. All 50,000 iter8
rows are ligprepped with no Glide scores or queue/publication/runtime records;
earlier rows and upstream columns match their pre-reset fingerprints. The local
stage is empty, its Prime symlink/shared run is retired, the replacement server
monitor works, and slurm-cpu's CPU partition/API preflight passes. Existing reset
regressions: five passed. No new calculation was submitted.


## Preserve iter9 results and regroup unsubmitted work (2026-11-20)

**Confirmed user request:** prepare restart at Glide while reusing calculated
results, following the minimum-ten same-reference batching choice.
**Implementation choice:** explicit maintenance under driver/Glide locks, after
a full SQLite backup and frozen-input verification, may coalesce only pending,
ordinary tasks with zero attempts and no native artifacts/runtime. Keep whole
old state sets, group by reference and identical scientific input metadata,
merge undersized tails, and retain original reference-source fingerprints.
Allocate replacement task IDs before retiring the archived unsubmitted rows;
save the old task IDs/minimum in each replacement payload and hash its source.
Never change compound rows/scores, submitted/done/uncertain tasks, native IDs,
publication barriers or scientific settings. Refuse overlapping states/members,
scored members, downstream science/selections, later iterations or conflicting
native artifacts. This is a one-off maintenance exception for unsubmitted queue
entries; normal worker restart never silently rewrites frozen plans.

**Operational evidence:** backup iter09-preserve-regroup10-20261120-121954;
all compound-row fingerprints and 93 finite scores preserved, along with 13,926
submitted/done task rows and runtime/publication/reference/audit records. All 92
saved submitted jobs were native DONE and remain for normal collection; one
claim without native intent remains for first-launch recovery. Coalesced 22,883
unsubmitted tasks into 2,284 batches of 10–19 compounds after verifying 190 frozen
input files. No program was started. Maintenance/packing/recovery regressions:
94 passed; graph/queue tests do not establish native batched throughput.


## Preserve completed iter8 Glide work during explicit restart (2026-11-19)

**Confirmed user request:** prepare EGFR iteration 8 for restart, preserving
completed compounds and running only unfinished work. This is explicit
maintenance, not a new automatic stopped-job retry policy. Hold driver/Glide
locks, make a full SQLite backup and verify frozen source checksums. Preserve
completed queue rows, every compound row/score, native JobIds and old attempts.
For each selected STOPPED task, recheck its native parent and entire terminal
tree and download available old outputs/logs before changing its queue state.
Reject live/unknown identities, timeout recovery, changed claims, scored task
members, downstream selections/scores or later iterations. Atomically requeue
only verified unscored stopped tasks, retaining payload, kind and attempt
number so the next claim creates a new attempt directory. Leave DONE native
jobs for normal result collection and a claim without native intent for its
existing first-launch recovery. Never reset all glide_running compounds or
erase shared files/publication barriers. Keep durable evidence with the backup.


## Explicit latest Glide restart maintenance (2026-11-18)

**Confirmed user request:** stop the current EGFR Glide work and prepare its
output/database so restarting the program begins again at Glide. This is an
explicit maintenance exception to normal result-preserving restart behavior;
never run this reset automatically. The operator holds driver/stage locks,
verifies every native parent and child is terminal, archives the Glide directory,
and uses SQLite backup before resetting only the latest non-reference iteration.
Refuse incomplete upstream processing, downstream scores or frozen selections,
and later iterations. Keep original identities, reference assignments, upstream
science and all earlier iterations. Clear that iteration's Glide score/failure,
queue/audit/timeout/publication/runtime records and Glide timing; restore its
compounds to ligprepped. Tests cover backup preservation, queue cleanup and guard
failures; focused database/queue/maintenance suite: 59 passed.

**Operational evidence:** EGFR iteration 7 had 65 terminal parents (63 DONE,
two STOPPED) and no live descendants. Its 50,000 compounds were explicitly reset
after a full database backup and archive of 06-glide. The separately running
orca PGDH15 glide-kcb-b job was identified through license Host/JobId/Pid and
its native launch directory; it does not belong to this EGFR project and was
left running. Its checkouts must not be mistaken for stale EGFR licenses.


## Shared Glide batch queue (2026-11-18)

**Confirmed follow-up (2026-11-20, latest choice):** new ordinary shared batches
should contain at least 10 original compounds when they use the same reference,
superseding the earlier minimum of 20. This minimum
takes priority over the RotB/runtime prepared-state target, which can still
produce larger batches. Preserve every prepared state of each compound in its
batch and never mix references. Merge a final remainder smaller than 10 into
the preceding batch; only an entire reference group smaller than 10 remains
undersized. Include the minimum in the new plan fingerprint and log the policy.
Legacy helper requests without the minimum keep their old packing/fingerprint;
the stage supplies 10 for every newly enrolled reference. Existing frozen plans,
submitted/uncertain jobs and scientific results remain unchanged. No automatic
consolidation of current queues or timeout/CPU/license/scientific setting change
is authorized by this follow-up. Larger batches can run longer; mock packing
tests do not establish native throughput or completion within the job timeout.

**Confirmed follow-up (2026-11-19):** shorten the minimum delay after a verified
native Glide license failure from 60 to 30 seconds. Recheck CPU/license capacity
before resubmission; zero free licenses leave work queued and the normal worker
poll defaults to 30 seconds. Log license waits and retry eligibility explicitly.
Preserve existing saved deadlines, live/uncertain jobs and successful results.

**Confirmed logging follow-up:** each shared-pool submission line includes the
number of distinct original compounds in that task, counting LigPrep states of
the same compound once.

**Confirmed user request:** replace static per-reference execution limits with a
shared queue that refills available slots across all references, respects CPU and
observed license capacity, and uses measured runtimes to improve batch sizing.
This supersedes the one-active-license-retry implementation choice below when
an explicit Glide CPU budget is available. Sequential iteration supervision and
scientific stage barriers remain unchanged.

**Implementation choices:** independent Glide stage workers freeze new reference
inputs into SQLite batches and atomically claim work. Round-robin batch ordinals
across references share one pool; ordinary untried work precedes license retries.
All prepared states of an original compound stay in the same new batch. Use the
existing RotB-derived state count as the upper bound; the preceding iteration's
median successful native batch seconds/state can reduce it toward 300 seconds.
Existing frozen plans and native parent jobs are never resized or resubmitted.

An explicit glide-cpus or HOST slot budget activates this queue. Reserve one
budget unit per new native HOST:1/NJOBS=1 serial batch; isolated native 2026-1
runs verified one native job without a separate child, tpp=1 and ntasks=1.
Retain the full saved HOST reservation of unresolved legacy parents. Read installed lictool status for each configured
server. Normal SP capacity is min(GLIDE_MAIN, floor(GLIDE_SP_DOCKING/4)) per
server, summed across servers. Admission uses both total and available snapshots;
these are observations, not atomic license reservations. External checkout races
still return exact failed input states to the durable license queue after at least
30 seconds. Unverifiable capacity blocks new launches while collection continues.
Bare hosts without explicit CPU budgets retain the previous conservative path.

Hold the existing cross-project Glide/Prime submission fence across each finite
admission wave, persisting every native intent/JobId before the next launch.
Never duplicate an uncertain launch. A single collector verifies terminal native
parent/child status and publishes matching best poses and scores while the worker
submits other batches. Keep a durable publication barrier until the root merged
pose library catches up; recover that barrier even when all queue rows are done.
Preserve constrained SP inputs, CMPID identities, existing best-state pose
selection, downstream ranking barriers, and all successful scientific results.
The worker polls and replenishes its pool without repeated stage initialization.
Existing stopped or uncertain production jobs are not automatically reset.

**Verification scope:** regression tests exercise CPU/license caps, concurrent
atomic claims, free-slot refill while other work remains active, license cooldown,
expired capacity snapshots, input/state preservation, uncertain native intent,
frozen plans, runtime feedback, fresh partial pose recovery after a serial timeout,
and crash recovery of pose publication. Queue/audit/publication barriers also
participate in automatic iteration discovery without relying on compound states. Mock
results verify scheduling and recovery, not scientific docking or affinity.
An isolated temporary native smoke test ran CMPID_124 and CMPID_387 from two
different references: both native trees finished DONE, both scores and matching
poses were imported, and both queue rows finished. This validates the small
execution/recovery path, not affinity or production-scale speedup. Production
databases and existing native identities were unchanged by that smoke test.

**Verification:** full suite: 3,046 passed, eight skipped. Focused shared-queue
and license-recovery tests: 39 passed; compileall, package/CLI imports, editable
installation and diff whitespace checks pass. Existing suite warnings remain.


## Backfill native Glide license failures into free slots (2026-11-18)

**Confirmed user request, latest correction:** calculations that fail because
Glide licenses are exhausted must retry when configured Glide slots become free,
even while other original Glide groups still run. This supersedes the earlier
wait-for-all-originals policy. Do not retry scientific docking/core failures,
cancel native jobs or reset successful results. The original one-active-retry
implementation is superseded by the shared queue above for explicit budgets.

**Implementation:** inspect verified terminal parent/child trees and downloaded
native parent logs/subjob archives. Require native retry-exhaustion evidence and
a final subjob log reporting all-server checkout exhaustion plus an unavailable
GLIDE feature. Temporary server warnings followed by successful checkout do not
qualify. A verified FAILED serial parent without children can enroll its complete
saved input. A successful native child takes precedence over older failure logs.
Use archived LIGAND_START/END/OFFSET to select exact prepared-state indices from
the checksummed original group input; never infer slices from NJOBS or select
all states merely because they share a CMPID.

SQLite glide_license_audit fences downstream atomic claims before slow failure
inspection; glide_license_retry stores immutable evidence/ranges/compound IDs,
claims and attempt counters. Queue/audit readiness joins the docking barrier, so
Amber/Prime/MD ranking and iteration advancement cannot finish early. Claims
are atomic; the historical fallback allows one active retry per iteration. After each ordinary polling
collection, the same collector thread can recover/submit the retry into free
budget. Reserve each unresolved original parent's full saved HOST request,
including slots its queued children may later use. A verified all-terminal tree
releases its reservation even if scientific result import is pending. Unknown
identities/status cannot release budget; unsubmitted original groups have priority. Choose the
host with actual free budget. Bare hosts without measurable slot counts retain
the conservative terminal-only fallback. Never alter live parents' HOST requests.
New recovery parents use one HOST slot and NJOBS=1, preserving strict saved
core/scientific settings, license environment, per-job Slurm memory and
Glide/Prime submission exclusion. Recover an already-running retry even when
no new slot is available; recheck capacity before any new native launch.

Keep each attempt in its own directory with the existing durable intent/JobId
recovery. Missing identities, unavailable status or changed inputs stay pending;
cached files and zero worker exit do not establish completion. Another license
failure returns to the back of untried work, with at least 30 seconds before its
next attempt. It is not exhausted by a fixed retry count. Non-license terminal
failures finish normally; retained artifacts remain available for diagnosis.

Validate retry pose CMPID and i_i_glide_lignum against its actual submitted
prepared subset. Select across the prior best poses and new outputs with the
existing fixed-frame core, contact/score/tie policy. Publish matching poses before
an atomic score/queue commit, preserving previously scored compounds and
unrelated failures. Recollection after a crash is idempotent. No direct DB reset,
old input rewrite, unconstrained fallback, or duplicate uncertain launch.

Downloaded groups from an in-progress iteration can enroll historical license
failures, even if they were already marked No Glide pose. Refuse adoption after
downstream scoring/selection or a later population has started. Do not reopen
completed downstream science silently. An already-running supervisor/worker must
reload the updated implementation before it can use the new queue.

**Verification scope:** regression tests cover exact state slices, science/input
immutability, queue ordering/cooldown, concurrent claims, pending audit barriers,
serial-parent failures, transient warning rejection, missing/ambiguous evidence,
source changes, uncertain launch recovery, preserved best poses, foreign pose
rejection and crash-after-publication recovery. A separate temporary native
Schrodinger helper replay identified 11 license-only subjobs in an actual saved
group and prepared exactly 24 states for one of them, without submitting a
scientific job. Mock tests and input preparation do not validate fresh native
docking, affinity, or license availability.

**Verification:** 269 focused tests and the full suite (3,033 passed, eight
skipped) pass, including 26 license-queue regressions. New coverage verifies
backfill while originals run, full/queued parent reservations, unknown native
identities/status, original-group priority, host-specific vacancies and bare-host
fallback. Editable installation, compileall, package/CLI imports and diff
whitespace checks pass. The initial rollout reloaded the project supervisor;
the vacancy-policy update reloads only its Glide worker. All 65 original iter7
native parent JobIds are retained unchanged. This operational reload does not
establish completion of pending native work or of future retry calculations.
Read-only replay against the retained production records selected slurm-cpu:1
as available capacity. A typed pending-merge condition allows other queued work
to continue without treating a stopped/unmerged parent as scientifically complete;
scientific validation exceptions still propagate. At the final inspection the
remaining original parent trees were STOPPED and no supervisor was running; no
stopped native job or supervisor was automatically restarted.




## Full-parent symmetry mapping repair (2026-11-19)

**Observed incident:** iter9 parent CMPID_332726 matches its full 78-atom
parent query but has 384 self-matches and 384 docking matches. Their redundant
147,456 Cartesian combinations exceeded the 65,536 pair guard and blocked
generation. For the full-parent path only, fix the lexicographically first
original embedding and enumerate all docking embeddings: original full-graph
automorphisms merely permute the same physical bijections. Retain receptor-frame
minimum displacement, deterministic ties, all core UIDs and native indices.
Do not raise individual match limits or weaken partial/MCS pair limits. Saved
generation plans, molecular chemistry, poses and scientific scores are unchanged.

**Verification:** the retained real pair matches the independent exhaustive
Cartesian minimum within numerical precision; a 1,296-fold symmetric synthetic
parent keeps coordinate identity with reordered atoms and explicit H. Read-only
replay maps all 154 selected iter9 parents in about 0.9 seconds. These checks
validate graph/coordinate correspondence, not new scientific calculations.


## Partial elite parent-pose matching (2026-11-19)

**Confirmed user request:** when the full original molecule cannot match its
saved docking pose, allow a matching part or MCS instead. This supersedes the
full-equivalence rejection below for new parent bindings: a failed local
keto/enol proof may proceed to partial matching without asserting equivalence
of the omitted chemistry. Keep original molecules, poses, scores and ancestry.

**Implementation choice:** retain the full-parent and proven local-state fast
paths. Otherwise validate the original declared reference-core fragment in both
structures, then seed a bounded, exact-bond/ring/stereo MCS search with that core.
Convert accepted MCS atom sets into connected original-fragment SMARTS and
verify matched atom elements, isotopes, H counts, charges, aromaticity, radicals
and query stereochemistry. Every accepted original mapping must include every
declared core UID. If MCS is empty, cancelled or unusable, use the independently
validated exact declared-core fragment; never label a cancelled search as a
maximum. Missing/changed/disconnected cores and mapping/symmetry limits still
fail. Retain the equal-heavy-atom identity guard, receptor-frame displacement
selection, native reference indices and constrained SP docking without fallback.

Save partial_mapping with policy reference_core_seeded_mcs_v1 or
declared_reference_core_partial_v1, matched/original counts, omitted original
indices and any rejected full-state proof. Log the partial counts and retained
core. Saved generation plans keep their frozen references and fingerprints.

**Verification:** read-only replay of all 500 selected iter8 parents accepts
494 full matches, two proven alpha-amine local pairs and four seeded partial
MCS mappings. CMPID_256496 maps 27/72 atoms, retaining its 17-atom declared core.
The existing supervisor subsequently entered iter8 CReM generation from all 500
parents. No manual DB reset, elite replacement or native job restart was used.
This is graph/workflow evidence, not scientific accuracy or completed generation.


## Local keto/enol parent-pose mapping (2026-11-18)

**Confirmed follow-up (2026-11-19):** allow the observed local zwitterion pair
in CMPID_258505 and CMPID_267607. An acyclic aliphatic secondary amine directly
bonded to the proven alpha carbon may change from neutral NH to NH2-plus only
on the enolate side with O-minus. Verify one added N hydrogen and one positive
charge; allow at most one such amine per local site, in either mapping direction.
Exclude amides, aromatic/conjugated nitrogens and all unrelated ionizations.
Remove that nitrogen as well as the three keto/enol atoms from the unchanged
connected query, retaining every declared reference-core atom. Persist
local_keto_enol_alpha_amine_shared_core_v1 and the changed parent N indices;
log the paired protonation explicitly. This narrowly extends the rule below;
all other chemistry/stereo, original structures, poses, scores and saved plans
remain protected. Regression fixtures retain both actual molecular pairs.

**Follow-up verification:** both retained pairs pass forward/reverse mappings
with explicit H and reordered atoms. A read-only replay of all 500 selected
iter8 parents accepts 499, including both new local pairs; CMPID_256496 still
fails the separate legacy MCS reference-core retention check, also observed in
the production worker. It has a ring tautomer and an independent amine charge
change outside this extension. No elite was excluded and no saved molecule,
pose, score, plan or job was reset. Graph checks do not validate scientific
energies or new native calculation results.

**Confirmed user request:** handle keto/enol and the associated limited
protonation difference during elite pose binding, preserving original structures,
poses, scores, unaffected stereochemistry and the declared reference core.

**Observed incident:** iter7 parent CMPID_218153 has 63 heavy atoms in both
saved generation and best Glide structures, but neutral keto versus anionic
enolate chemistry prevented the exact-parent shortcut. The existing 300-second
MCS limit did not yield an accepted mapping. A separate five-second replay
returned a cancelled, partial 52-atom MCS; that partial result was not accepted.

**Implementation:** after strict matching fails, propose bounded full heavy-atom
connectivity bijections, then prove only disjoint acyclic O=C-C <-> O-C=C local
changes. Allow enol O-H or enolate O-minus, requiring the corresponding alpha-H
accounting. Preserve elements, isotopes, radicals, unrelated H counts/charges,
connectivity and stereo in both directions. No general neutralization, tautomer
canonicalization or arbitrary bond-order relaxation is accepted as proof.
Changed tetrahedral/E-Z stereo is relaxed only on the proven reaction site in
comparison copies. Ring/conjugated-overlap transformations and unrelated bond
changes remain outside this new shortcut and retain the legacy MCS path.
Recognized local changes with invalid unrelated chemistry/stereo fail closed.

Derive an exact connected shared query excluding the three atoms at each proven
reaction site. It must retain every declared reference-core atom; a changed or
disconnected reference core is rejected. Retain existing growth-H relaxation,
receptor-frame symmetry selection and explicit native reference atom indices.
Persist the full bijection, local sites, original/pose charges and versioned
local_keto_enol_shared_core_v1 evidence in the frozen parent reference; log the
full and constrained atom counts. Production parent chemistry, native poses and
scientific scores are not rewritten. Saved generation plans are not rebound;
existing source/fingerprint guards remain in force. No automatic elite exclusion,
replacement, uncertain-job reset or unconstrained docking fallback is introduced.

**Verification scope:** the retained actual 63-atom pair maps with a 52-atom
exact shared core in a local read-only replay. Tests cover neutral/anionic forms,
reverse mappings, explicit H and atom reordering, two disjoint sites, immutable
inputs, coordinate/index correspondence, unrelated stereo inversion/loss,
isotope/charge changes, reference-core overlap and match/time limits. This
validates graph/coordinate mapping, not fresh native docking, generation
throughput, scientific energy accuracy or affinity.

**Verification:** full suite 3,007 passed, eight skipped; editable installation,
compileall, package/CLI imports and diff whitespace checks passed. Read-only
replay of all 500 exported iter7 parents yielded 499 strict matches and one
local keto/enol match, with no failures (about 4.3 seconds). A separate temporary
Schrodinger 2026-1 adapter check on the actual H-explicit exported pose confirmed
the exact native 52-atom SMARTS mapping (two symmetry matches, selected mapping
present). No native scientific job was submitted and production DB/results were
not modified. This does not establish new docking or generation completion.




## Per-job memory for new Slurm Glide submissions (2026-11-17)

**Confirmed user request:** reserve/limit each newly submitted Slurm Glide job
to 2 GiB. Pass native JobControl `-QARGS --mem=2048M` from the Glide stage,
with the resource constant centralized in config.py. Use per-job memory rather
than per-CPU memory, so SMT allocation does not double the request on cpu2.
The installed Maestro command builder documents/emits the same -QARGS mechanism.
Keep non-Slurm Glide, LigPrep, Prime, global Slurm defaults and host settings
unchanged. Preserve exact commands and identities of already submitted parents
and children, including pending work; apply this only to new parent submissions.
Do not cancel/resubmit saved jobs or infer native completion from cached files.
An allocation limit can cause a future job exceeding 2 GiB to fail; current
sampled usage does not guarantee a maximum for all molecules.

**Verification:** 124 focused tests and the full suite (2,992 passed, eight
skipped) pass. Compileall, package/CLI imports and diff whitespace checks pass.
Native isolated two-structure Glide parent 320549 allocated 2G; its separate
child 320556 requested 2G, and both child native launch records inherited
--mem=2048M. At inspection the parent was running and child queued; scientific
completion is not established. See docs/diagnostics/glide-memory/verification.json.


## Keep Slurm calculators alive when a disconnected socket flushes on close (2026-11-17)

**Observed incident:** iter3 reached 50,000 unique molecules and stopped local
claim owners at the target-count grace boundary. Node traces then showed
BrokenPipeError inside `socket.py:write` while exiting the buffered stream
context, outside the existing catch around `serve()`. Calculator processes exited
nonzero, the pool failed, and native allocation 318012 ended FAILED/1:0. The
stage correctly withheld project import rather than treating saved output as
native completion. This was a transport cleanup failure, not evidence that all
50,000 saved molecules had failed scientific calculations.

**Repair:** close the stream explicitly in a finally block, handling only
BrokenPipeError/ConnectionResetError separately from the serve/read path. This
covers buffered close retrying a failed send and lets the calculator accept a
new owner. A protocol/scientific exception remains in flight even if close also
raises a disconnect error. Other errors, unexpected worker exits, native failure,
shutdown limits, scientific calculations and frozen-input/source guards remain
unchanged; never accept a FAILED allocation as completed.

**Recovery evidence:** before editing fingerprinted sources, the existing driver
reconciled the terminal failed allocation and started 318013, recovered durable
result journals, verified native COMPLETED/0:0 and imported the original 50,000
molecules. Iter3 advanced to LigPrep. No manual DB edits, regeneration, native
cancellation or source-guard bypass occurred. Only future/new-source execution
uses this repair; old native logs/JobIds and selection records remain retained.

**Timing evidence:** project stage_timing records measure complete generate-stage
wall time including preparation/persistence and retry/recovery: iter1 9.761064 s
(367 molecules), iter2 954.189114 s (50,000), iter3 730.993933 s (50,000, including
the failed first attempt and automatic recovery). The first iter3 worker reported
528.7 s before failure. Growth DB calculation/session timers are narrower and
must not be relabeled as complete stage durations or equal-work speedups.

**Verification:** nine regression cases include buffered write+close disconnects,
a new owner on the same calculator, preserved protocol exceptions when close
also fails, and a real TCP reset during buffered close. Five pre-repair cases
reproduced the incident's uncaught close error. 67 focused tests passed with one
native opt-in skip. A separate native two-core/4-GiB synthetic CReM smoke, JobId
318118 on cpu1, completed and reused its population without another allocation.
That smoke verifies native startup/shutdown, while the real-socket regression
exercises the specific disconnect; neither validates affinity or large-pool
throughput. See `docs/diagnostics/slurm-pool-close/verification.json`.

**Full verification:** 2,985 passed, eight skipped; compileall, package/CLI
imports and diff whitespace checks passed.

## Prefer virusgpu1 licensing inside Graft calculations only (2026-11-17)

**Confirmed user request:** Graft-owned internal calculations prefer
`virusgpu1:53000` before `atlas:53000`; do not change system/global Schrödinger
configuration or unrelated programs. Installed Schrödinger 2026-1 SLM code
recognizes `SCHRODINGER_LICENSE_SERVERS` as a semicolon-separated ordered list
and places these entries before discovered server-identifier files. A read-only
Slurm query originally found atlas before virusgpu1.

**Implementation:** centralize the ordered value and child-environment builder
in config.py. Copy the inherited environment, overriding this variable only for
Graft supervised workers, common command/reference-matcher/native-export helpers,
new Glide/LigPrep launches and Prime launch/retry clients. Export the same quoted
value only within each MD/Prime SSH session, including frozen native helpers and
streamed read-only helpers. Preserve SSH stdin, other environment variables,
command argv, durable launch records, JobIds, recovery and scientific parameters.
No import-time/global os.environ mutation, shell startup edits, host-file/license
file changes, service restart or native cancellation/resubmission. Already-running
processes/jobs retain their original environment; newly started Graft workers and
launch clients use the new policy. This adjusts licensing preference, not the
scientific protocol or completion requirements.

**Evidence:** native JobServer probe
`35c37bd7-e274-11f1-a22e-ece7a713a41c` ran on cpu2 and ended DONE. Its registered
native runtime environment and actual backend both contained
`virusgpu1:53000;atlas:53000`, with server discovery in that order and no source
errors. The isolated probe requested no license features and did not validate
checkout capacity, exhaustion fallback or scientific calculations. The Graft SSH
wrapper likewise reported virusgpu1 first; a subsequent independent SSH query
still reported atlas first. Production jobs/results were retained.

Nine new subprocess/shell regressions verify conflicting-parent-env isolation,
both log modes, supervised workers, exact Glide/LigPrep command journals and
saved-job recovery, Prime JobId checkpoints, SSH quoting and streamed stdin.
106 focused launch/recovery/logging tests pass. See
`docs/diagnostics/license-priority/verification.json` for native probe evidence.

**Full verification:** 2,976 tests passed, eight skipped; compileall, package/CLI
imports and diff whitespace checks passed.

## Prime diversity selection starts at one times the requested count (2026-11-17)

**Confirmed user correction:** Prime's diversity-selection threshold is N rather
than 2N. **Confirmed clarification:** when choosing N from M candidates with
N <= M < 2N, use the entire score-ranked population for diversity; do not take
a half-pool too small to supply N or silently reduce the requested count. At
M >= 2N retain the original score-ranked ceil(M/2) pool. At M <= N all available
members are retained; exactly 2N still reduces to the best N with no additional
diversity freedom. This narrowly supersedes the Prime branch of the 2026-11-13
shared policy; Amber, MD-GBSA, FEP and CReM parent selection retain v1.

Apply the new rule within each existing attraction-point priority tier using its
remaining quota. Preserve score-source precedence, the tier's best molecule,
Morgan radius 2/2048-bit MaxMin/Tanimoto selection, random seed 0 and returned
score order. New Prime shortlist records use
`prime_score_half_or_full_morgan2_2048_maxmin_v2`. Existing frozen shortlist IDs
and policy labels, scores, failures, submitted jobs and legacy-started selection
remain unchanged. Readiness/preview and atomic claims use the same rule. A failed
member does not authorize replacement. Iteration-0 reference processing retains
its original all-reference behavior. Invalid chemistry in a newly considered
MaxMin pool fails closed rather than silently dropping a candidate.

**Verification:** 31 focused selection regressions pass, covering N-1/N/N+1/2N,
odd half-pool rounding, deterministic best-score retention, new-pool validation,
contact/noncontact quotas, simultaneous claims, no refill, unchanged Amber and
saved v1 Prime ownership. These are molecular-selection/storage checks, not
scientific energy or affinity validation. No production selections were rewritten.

**Full verification:** 2,967 tests passed, eight skipped; compileall, package/CLI
imports and diff whitespace checks passed.

## Integrated CReM generation on Slurm pools (2026-11-17)

**Confirmed user request:** connect the scored CReM generation stage to existing
Slurm calculator pools and validate a small actual allocation. Keep coordination,
SQLite claims, candidate planning, result journals and project import on t41;
compute nodes perform pure probe/product calculations. This supersedes CReM's
previous local/SSH-only execution restriction for Slurm, not the workflow's
single-iteration sequential supervision or scientific generation protocol.

**Implementation:** reuse the saved-JobId allocation/controller and bounded local
claim owners. The integrated stage initializes its frozen generation DB, publishes
a checksummed snapshot of that DB's excluded project SMILES, acquires/reconciles
an allocation, supervises the selected iteration, and requires successful native
shutdown before importing the population into the project DB. Completed iterations
return before new allocation/fingerprint checks. Never reset old populations,
rewrite saved plans, bypass source guards or convert live local work to Slurm.
CReM Slurm plans skip ordinary SMI-library loading, enumerate their fragment DB
locally, and inject the remote methyl-probe callable. Product assembly/search uses
the existing CReM ordinal plan, seeds and full-precision history. Nodes read the
checksummed exclusion snapshot rather than workflow SQLite; both parent and product
evaluations retain the local already-in-project policy. Require exact native
runtime versions including CReM before calculator readiness. Allocation endpoint
identity/version checks and legacy non-CReM behavior remain intact.

Freeze the Slurm adapter/helper sources and environment script in new integrated
CReM fingerprints. Existing incomplete runs with changed source/settings fail
closed and retain results. Missing completion replies, transport/persistence errors
and failed native termination cannot import a population; durable results/claims
remain available for the existing exclusive-lock recovery. No new scientific
protocol, schema, driver calculations or per-molecule scheduler jobs.

Use the same versioned Python environment on coordinator and nodes. See
`examples/combichem-3d/graft-generate-env.example.sh` and
`examples/combichem-3d/crem-slurm-settings.example.toml`; merge execution keys into
the project's existing section. Do not replace scientific settings. Operational
resource changes on incomplete integrated plans still encounter its frozen-plan
checks. Production TOMLs were not switched by this implementation.

**Evidence:** isolated real-RDKit subprocess tests compare full local/node CReM
reports, coordinates and histories, including excluded products. Two integrated
iterations retain preceding ranked parents and fixed docking constraints; nodes
are forbidden from opening SQLite. Injected missing-completion and native-shutdown
failures preserve results, block import and resume without duplicate identities.
Version/exclusion mismatch fails before readiness; completed reruns submit nothing.
An opt-in real Slurm smoke used a separate synthetic project on cpu1: allocation
317758, two cores, 4 GiB, native parent/batch/step COMPLETED with exit 0:0. Two
candidates produced two unique molecules, were imported only after termination,
and a completed rerun allocated nothing. This validates execution and coordination,
not target affinity or large-pool throughput. No production DB, selection or native
job was reset, cancelled or manually imported.

**Verification:** 170 focused tests passed (one native opt-in skip); full suite:
2,957 passed, eight skipped. The native opt-in smoke passed separately. Compileall,
package/CLI imports, environment-script syntax and diff whitespace checks passed.
See `docs/diagnostics/crem-slurm/verification.json` for native accounting/evidence.

## Request complete JobServer trees during Prime admission checks (2026-11-17)

**Observed bug:** on the Prime host, the pinned 2025-3 client returned 189
LigPrep child records for `jsc info --json <listed-parent>` but omitted the
parent itself. The strict parent check repeatedly blocked the global admission
snapshot and consequently delayed collection of the existing legacy Prime batch.
A read-only repeat with the documented `--tree` flag returned 190 records,
including that parent with status RUNNING. The server-side reason for the
non-tree response is not established.

**Implementation repair:** request `jsc info --json --tree` for native MD/Prime
status queries and the local cross-project submission guard. Still require the
exact requested parent; missing parents and unavailable queries remain errors,
not completion or evidence of an empty queue. Include the requested identity
in the standalone helper's missing-parent diagnostic.

For existing frozen standalone Prime batches, stream the current native module
into a separate non-main namespace for the read-only `jobs` action and install
only its tree-query function in the original helper. Keep the original global
listing, legacy JobControl adapter and journal/uncertain-reservation inspection.
Poll, verify, check and retry continue through their exact saved entrypoint.
Do not overwrite frozen sources, hashes, owner records, commands, inputs or
journals, or remove registrations to bypass the fence. New batches freeze the
updated query normally. No database/schema or scientific protocol changes.

**Evidence:** isolated subprocess regression replays the children-only response,
including a running grandchild and uncertain pool reservation, while preserving
all frozen helper/journal bytes. Tests retain missing-parent rejection and exact
scientific-action routing. A production read-only jobs call succeeded and hash
checks confirmed unchanged helper, owner and journal files. The existing
supervisor subsequently resumed per-child Prime score persistence without a
manual restart, database edit, cancellation or resubmission. These checks verify
coordination and recovery, not scientific energy accuracy.

**Verification:** 189 focused tests passed; full suite: 2,950 passed, seven
skipped. Compileall, package/CLI imports and diff whitespace checks passed.

## Import reference scores when calculation stages are disabled (2026-11-17)

**Reported bug:** iteration-0 reference MAEGZ contains Prime and MD scores,
but a new project with Prime/MD disabled imported only Amber. Prime context
equality included the execution toggle, and MD import was gated on enablement.

**Repair:** Prime's enabled flag does not identify a scientific protocol.
For fresh initialization, import verified complete MD caches even when MD is
disabled, preserving the cache's original protocol, selection, frames and source
context. In this historical import mode, inactive TOML snapshot/count settings
do not relabel or invalidate the original ensemble. When MD is enabled, retain
the requested protocol, implementation, selection and upstream compatibility
checks. Retain target/pose/signature, frame/statistics and identity validation,
atomic fresh-only import, and no native submission/cleanup ownership.

Existing projects and live jobs are not backfilled, reset or overwritten.
Scalar MD properties alone still cannot establish completion. These changes
verify storage/reuse and do not validate scientific energies.

**Verification:** 2,941 tests passed, seven skipped; compileall, package/CLI
imports and whitespace checks passed. An isolated fresh DB using the actual
EGFR MAEGZ and disabled-stage TOML imported all 24 references' 72 energies
exactly, preserving the original ten-frame ensembles despite the inactive
five-snapshot setting. No production DB or native job was changed.


## Fail closed on unmatched or displaced Glide cores (2026-11-17)

**Confirmed user request:** prevent LigPrep states without the selected reference
core, and final poses outside the 1 Å fixed-frame core RMSD, from being admitted
as valid constrained docking results. Preserve existing job identities/results.

**Observed incident:** iteration-8 CMPID_304082 originally matched its group's
72-atom parent SMARTS, but neither prepared LigPrep state matched it. Native logs
explicitly state docking proceeded without comparing to the core position.
CORECONS_FALLBACK False did not prevent this separate nonmatching-core path;
CORE_FILTER defaulted to False. The best-pose reducer checked contact and score
but not core geometry. Its common 17-atom scaffold was 10.05 Å from its actual
parent reference, without alignment. Native, group-best and merged coordinates
were identical. All 19 candidate poses lacked the configured 72-atom core match.

**Repair:** for new submissions, inspect actual LigPrep states against the frozen
reference SMARTS and explicit reference atom order. Record per-state nonmatches
in core_preflight.json; retain original input order/indices so native timeout
subjob ranges remain correct. Write CORE_FILTER True in native inputs so those
states are skipped before docking. Do not alter saved inputs of existing jobs.

Before contact/score reduction, validate every candidate using all native SMARTS
match permutations against the exact frozen reference atom mapping. Calculate
RMSD directly in the receptor coordinate frame, with no alignment or recentering.
Reject missing matches and RMSD above the frozen tolerance (maximum 1 Å). Among
passing poses preserve the existing contact/score/tie policy. Store the measured
r_graft_core_rmsd and core_validation.json rejection diagnostics. Apply the same
validation during normal collection, changed-input recovery and timeout output
collection. Timeout CLI requests must identify the original native core input.

Unknown/ambiguous inputs, missing/invalid reference mappings, malformed geometry
or matcher errors fail closed. Strict collection requires an explicit SMARTS
core and reference atom list; implicit native MCS inputs without that evidence
are held rather than silently assigning a smaller/different core. Standalone
reference-export APIs and explicitly unguarded generic extraction remain
compatible; production stage extractors always require the guard. The CLI also
requires it for old generated headers that lack an explicit policy setting.

Zero accepted poses publish an exact header-only score table and finish ordinary
failure handling, rather than looping on a missing MAEGZ. Retain an earlier group
pose as best_poses.rejected-<identity>.maegz audit, outside merger paths. Extraction
errors preserve earlier published poses. Nonempty scores still require a pose
file. Keep native completion verification, CMPID/state identity, database score
ownership, source fingerprints, saved commands and recovery intact.

**Verification:** full baseline 2,916 passed / 7 skipped; final candidate 2,938
passed / 7 skipped. All existing node outcomes match; 22 new regressions pass.
Installed Schrödinger 2026-1 preflight found 169 nonmatching states among 3,102
inputs for ref_255869. Replay rejected all 19 CMPID_304082 poses through normal
and timeout collection. CMPID_321545 remained accepted at 0.538 Å with unchanged
score; translating that pose 3 Å produced 3.088 Å and was rejected. No new native
calculation was submitted for testing. Tests cover symmetry, threshold boundary,
fixed frame, contact/score precedence, invalid/missing data, archive preservation,
empty-result DB retirement and old generated-header enforcement.

**Existing data is not retroactively certified:** a hash-stable read-only audit of
iteration-8 merged best poses found 554 passing and 127 nonmatching-core poses.
Two rejected IDs, 304745 and 335071, are in the saved MD selection; they had no
persisted MD score when inspected. Keep all old DB/native/manifest/selection data
and jobs unchanged. Their quarantine/recalculation and any affected downstream
ancestry require a separate reviewed recovery operation. The code repair guards
subsequent collection; it does not rewrite previously committed scientific data.


## Allow zero-pose Glide timeout collection with the native lazy writer (2026-11-16)

**Observed bug:** iteration-7 ref_215952 had an empty pose-input list, with
native subjob boundaries still required for timeout classification. Schrödinger
2026-1 StructureWriter did not create a MAEGZ file when no structures were
appended. The collector unconditionally renamed that absent file and repeatedly
crashed before writing empty scores/report. The synthetic writer incorrectly
created a file even for zero appends, concealing this failure.

**Implementation repair:** create and publish a pose file only when poses were
selected. A valid zero-pose collection still writes the header-only score TSV
and complete report, including excluded native boundaries, source checksums and
read diagnostics. Keep any earlier published poses intact; do not fabricate an
empty MAEGZ file. Existing caller code publishes poses only for nonempty scores
and applies the same timeout/no-pose classifications through its existing DB
transaction. A missing writer output for a nonempty selection still fails closed.

No change to docking, pose scoring/selection, native status/download verification,
JobIds, timeout limits, retry policy, source fingerprint enforcement or manifest
formats. The helper is read by each collection subprocess, so the next automatic
worker retry uses the repair without native cancellation or resubmission.

**Evidence:** the exact production request was replayed with an isolated output
directory and the installed Schrödinger suite. Before: the reported missing-file
traceback. After: zero exit, zero scores, valid report with 15 excluded compound
IDs over 29 native prepared structures; production inputs were read only.
The fake writer now models lazy file creation. Tests cover no inputs, empty
readers, invalid scores, foreign IDs, unreadable streams, existing-pose retention,
missing nonempty writer output, and zero-pose DB timeout classification.
These checks verify file publication and recovery, not scientific affinity.


## Keep MD GPU admission running during CPU postprocessing (2026-11-15)

**Confirmed user request:** a 20-slot MD run must not wait for all members of a
wave or for ready peers' Prime processing. Each completed native MD becomes
eligible for frame extraction/Prime independently; admit the next frozen queued
MD into its vacant GPU slot while CPU postprocessing continues.

**Observed implementation gap:** admission ran once at worker entry. Serial
frame extraction, checksummed transfers and native Prime polling could then
occupy the worker without another MD-status/admission pass. Existing first-ready
Prime submission did not remove this GPU refill delay.

**Implementation:** keep the full startup native reconciliation before CPU work.
During CPU processing a worker-local monitor repeats MD-only reconciliation and
GPU admission, waiting five seconds between passes. Within this worker, already
verified unstarted tasks need not be queried again before each capacity check;
a new worker still reconciles every unresolved task. Running and uncertain MD
jobs reserve slots, and submission intents remain durably saved before SSH.
The main thread dynamically selects remaining ready replicas, so an MD completing
after its original list position is processed in the same CPU pass. Process each
replica at most once per pass; retain normal driver polling when only GPU work
remains. There is no all-MD/all-frame preparation barrier.

Only the main thread accesses SQLite, Prime guards, result validation/commit and
cleanup. Serialize shared progress checkpoints with a short lock, held across
neither SSH nor CPU work. Stop and join the monitor on normal/early/error exit;
stop further admissions on controller shutdown. A lost or invalid admission
response retains the durable reservation and propagates as a worker error.
Native calls already in flight finish reconciliation before worker exit.

Preserve configured GPU/CPU budgets, frozen selection, scientific protocol,
JobIds, native completion verification, Prime batching/host reservations and
cross-project exclusion. Change only the Python controller; native helpers,
dispatch adapter, saved source hashes, manifests and DB schema stay unchanged.
The current subprocess keeps its loaded code; subsequent driver-launched MD
workers use the update without canceling native jobs. Frame extraction, SSH,
resource availability and polling still impose latency; five seconds is the
monitor interval, not a guaranteed job start delay.

**Evidence limits:** deterministic mocked tests reproduce GPU starvation with a
blocked CPU operation for both local and remote Prime paths. They verify refill
before CPU returns, newly-ready earlier tasks, durable launch intent, preserved
progress from both writers, uncertain ownership, error propagation and monitor
shutdown. They do not measure real throughput or validate scientific results.


## Verify saved Glide inputs when the upstream LigPrep file changes (2026-11-15)

**Observed incident:** a completed older LigPrep job's output/log occupied the
reused iteration-6 launch directory after current Glide inputs were split and
submitted. The source file then contained only foreign-iteration CMPIDs. Its SHA256
differed from the frozen Glide marker, blocking recovery after the worker's tail
exit. The local background downloader was running, but the exact process that
performed the overwrite was not established. Source SHA256 mismatch was real,
not a compression-header or refactoring-fingerprint discrepancy.

**Implementation repair:** changed-source handling may recover only saved Glide
JobIds whose cached .in, ligand group, reference pose and current grid match the
base64 SHA256 values in that exact native parent's registered input metadata.
Require the same native launch directory and unambiguous complete input names;
missing hashes, changed inputs or mapping inconsistencies fail closed. Limit
membership to the frozen reference map and existing running claims or pending
legacy timeout collection. Enroll timeout work before slow native checks.
Query uncertainty retains that group while verified peers can recover. Recheck
input hashes after terminal status/download and before consuming results.

This is a recovery-only path: never assign new references, claim new work, split
LigPrep, regenerate docking inputs, submit/resubmit jobs or rewrite the old global
input checksum. Keep the changed source file and original marker as evidence.
The existing global change/cleanup guard remains unchanged for new preparation.
Reuse authoritative parent/child completion, timeout recovery, pose-before-score
publication and failure rules. Cached output or a zero worker exit is insufficient.
No implementation-fingerprint guard, allowlist or saved protocol is altered.
Older native records without adequate input hashes remain blocked in this mode.

**Evidence limits:** all four original native input hashes matched for each of
four affected jobs; all 80 cached ligand groups contained current-iteration IDs
and recorded structure counts. Synthetic tests cover changed/missing/ambiguous
metadata, command/launch ownership, query uncertainty, original membership,
legacy timeout enrollment, publication-before-commit and concurrent input change.
These prove coordination/integrity, not affinity or a new scientific protocol.
The full suite passes 2,904 tests with seven existing optional-environment skips.


## Isolate unavailable Glide JobServer status queries (2026-11-13)

**Observed bug:** a nonzero `jsc info --json <JobId>` response during runtime
reconciliation aborted the complete Glide worker and delayed collection of
other completed reference groups. The traceback omitted captured stderr.
A read-only repeat query for the reported JobId succeeded and showed its parent
and live children still running; the historical stderr is unavailable, so the
specific transient cause is not established.

**Implementation repair:** failed/timeout/I/O/malformed or parentless native info
queries raise a distinct `JobStatusUnavailable` with bounded native diagnostics.
Glide status/recovery treats this and operational stop/download errors as UNKNOWN,
prints a warning and retains the original JobId, claims, timeout intents and
cached output without using that output as completion evidence. Subsequent polls
retry the same identity; one uncertain group does not prevent verified peer
pose/score publication. The same pending behavior covers native queries/downloads
during timeout-result recovery, including startup reconciliation; its scientific
pose/range/checksum validation errors still propagate. Reuse one successful authoritative parent/child query
within a group's status pass instead of issuing duplicate info calls for timeout
and terminal-state checks. Keep legacy whole-tree and newer child-only timeouts,
actual running-time gates and exact saved submission commands unchanged.

During collection only, an unavailable global active-job snapshot falls back to
individual saved-JobId queries. This does not authorize input cleanup or new
submission: the existing global submission guard still requires a fresh verified
snapshot and fails closed on uncertainty. Corrupt scientific results, persistence
failures and unrelated validation errors still propagate; no native job is reset
or resubmitted, and no query error becomes a scientific compound failure.

**Evidence limits:** synthetic regressions cover nonzero exit/stderr, query timeout,
I/O, invalid JSON, missing parents, unchanged durable records, same-JobId recovery,
peer pose/SQLite score publication, global-query fallback and closed submission
fences. These verify coordination/recovery rather than native docking accuracy.
Only read-only JobServer diagnostics were performed on the reported production
job; no scientific calculation, native stop or manual result import was run.

**Verification:** 124 focused Glide/guard/recovery tests passed. Final full suite:
2,644 passed, seven skipped and the same three documented baseline failures
(fragment self-clash and two MD pending-log expectations). Compileall, package/CLI
imports and whitespace checks passed. Existing jobs/results were not reset.

## Reference MAEGZ score writeback and reuse (2026-11-13)

**Confirmed user requirement:** after reference MD-GBSA finishes, record Amber,
Prime and MD-GBSA values in the configured `reference-pose` file, then reuse
compatible values in subsequent runs instead of recalculating the references.
This authorizes score-property additions to the original input file; preserve
its original structure count/order, titles, atoms, bonds, coordinates, experimental
values and every unrelated property. Generated compounds are not appended.

**Implementation choices:** the independent iteration-0 MD worker publishes
`r_graft_amber_gbsa_score`, `r_graft_prime_gbsa_score`, `r_graft_md_gbsa_score`,
MD standard deviation/snapshot count and versioned `s_graft_reference_scores`
JSON. Publish only after the selected reference ensembles have finite committed
scores, complete frame records and resolved native/collection gates. Failed or
missing MD ensembles never replace a successful file cache. Existing imported
cache selections do not republish or claim native work.

Use installed Schrödinger structure I/O, a per-file lock and a temporary file.
Verify all non-cache structure/property signatures after writing, fsync and
atomically replace; retain a checksum-named `.graft-backup-<SHA>.maegz` original.
Check source checksums before/after inspection and before publication. Preserve
existing Amber, attraction-point and extracted-parent cache guards: allow only
score annotations with a checksum-verified original backup and identical
non-cache content. Grid, helper, suite, structure or unrelated-property changes
still stop reuse. Retain independent implementation fingerprint guards.

Only fresh reference initialization imports file caches. Validate canonical
isomeric SMILES/title mapping, exact pose/reference-set signatures, target grid
and custom receptor checksums, charge method/environment/helper, Prime suite/
flexibility and MD suite/helper/protocol/replicates/selection settings. Certify
upstream score settings from completed submission records rather than attaching
new TOML settings to old scores. New native Prime queues pin their installation;
legacy queues without that field retain their existing recovery behavior.

Atomically remap cached selected identities to the new DB IDs and import full
MD frames/mean/std into the usual result schema. Cache selections carry source
checksums/context, without native JobIds or remote cleanup ownership. The worker
recognizes this explicit completed-cache mode and performs no native preparation,
submission or polling. Plain scalar MD properties alone never imply completion.
Restore Amber independently; with MD enabled, reuse Prime only with a complete
compatible MD selection, since scalar Prime values contain no optimized complexes
for a different MD run. Invalid/incompatible caches cannot establish completion.
A durable initialization marker retries interrupted cache reads/imports before
claims. Do not change existing DB results, failure records, selections or jobs.
If cached reference stages were skipped, lazily extract the default Amber receptor
from the grid when generated compounds first need it, without reference rescoring.

**Evidence limits:** native 2026-1 property-only MAEGZ roundtrips preserved all
24 actual reference structures/properties. An isolated copy/new SQLite project
reused all 24 actual complete reference ensembles with exact Amber/Prime/MD
values and no pending reference calculations. Synthetic tests cover missing/
duplicate/nonfinite frames, changed targets/protocols, ID remapping, atomic import,
restart markers, frozen-source annotation checks and no native work on cache reuse.
These checks validate storage/reuse, not the scientific accuracy of the energies.

**Verification:** final full suite: 2,629 passed, seven skipped and the same
three documented baseline failures (one fragment self-clash expectation and two
MD pending-log expectations). All 20 dedicated reference-cache tests passed,
including native structure I/O and fresh-DB roundtrip. Compileall, imports and
whitespace checks passed. Existing successful iteration-0 results from the verified
`egfr-crem-2/output-06-iter08` project were written to the configured reference
MAEGZ for all 24 original references; its original byte checksum backup was retained.
No scientific calculation was submitted and no existing project DB was modified
by that writeback.

## Score-gated chemical diversity for new pipeline selections (2026-11-13)

**Confirmed user requirement:** when selecting N compounds and at least 2N
candidates are available, retain the score-ranked best half and choose a chemically
diverse N from that pool. **Confirmed follow-up:** retain the attraction-point
contact preference and apply score/diversity inside each priority tier.

**Implementation choices:** for new Amber, Prime, MD-GBSA and FEP candidate
selections in generated iterations, fill the contact (<=2 A) tier before the
noncontact tier. Within each tier, let R be the remaining quota. If its population
M is >=2R, retain ceil(M/2) in the existing ascending scientific score and tie-break
order, then use deterministic MaxMin with Morgan radius 2, 2048-bit fingerprints
and Tanimoto distance. Seed MaxMin with the tier's best-scoring molecule and
fixed random seed 0. Return picks in the original tier/score order. If M<2R,
retain the existing best-R rule. Exactly 2R candidates reduce to R score winners;
there is then no additional freedom for diversity. Invalid SMILES in a diversity
pool stop selection without silently dropping/replacing compounds. Preserve the
existing score-source precedence; never mix Amber/Prime/MD/FEP/Glide energies.

Use the same score/diversity rule for new scored-pipeline CReM elite-parent
choices; preserve their existing score sources, pose ancestry and immutable
following-iteration generation plan. Initial reference calculations, all-compound
LigPrep/Glide processing, standalone growth protocols and legacy LibInvent elite
reader APIs remain under their existing rules. This changes which compounds are
selected for downstream work, not scientific calculation settings or pose choice.

Before new Amber/Prime claims, freeze the complete ordered shortlist and policy
in `iteration_score_selection` in the same BEGIN IMMEDIATE transaction. Readiness,
previews, result ranking and claims use the same saved membership; scored, failed
and claimed members retain positions and never trigger lower-ranked refill.
Existing Amber/Prime work without this table retains its legacy score-based
selection when a stage has already started. Keep existing saved MD/FEP selections,
submitted manifests and CReM plans unchanged on restart. Preview/readiness queries
do not create selection records or claim work. Include the new table in existing
saved-work guards, backed-up explicit reset paths and downstream ownership checks.
The driver performs no chemistry, selection or native submission calculations.

Regression checks cover 2N/odd/below-threshold pools, structural diversity, best
score retention, deterministic ties, invalid chemistry, independent contact tiers,
atomic claims, frozen membership, source isolation, readiness and saved MD/FEP
recovery. Synthetic tests do not establish affinity improvement or native runtime.
No production selections, scores, jobs or elite files are reset by validation.

**Verification:** 395 affected tests passed. Full suite: 2,609 passed, seven
skipped, with the same three documented baseline failures (one real-fragment
self-clash expectation and two MD pending-log expectations). Compileall, package/
CLI/selection imports and diff whitespace checks passed. No native scientific
program or production submission was run for this selection change.

## Glide core RMSD tolerance of one Angstrom (2026-11-13)

**Confirmed user requirement:** relax the Glide docking core constraint to 1 A.
New constrained SP inputs explicitly set `CORE_POS_MAX_RMSD 1.0`, defining the
maximum RMSD of core atom positions rather than a per-atom displacement cap.
Apply this shared writer setting to explicit SMARTS and legacy mcssmarts inputs.
Keep reference identity, core mapping, `CORE_RESTRAIN True`,
`CORECONS_FALLBACK False`, pose selection, scoring and generation constraints.
Use Glide's automatic core algorithm choice (installed 2026-1 selects
`CORE_SNAP False` at RMSD 1.0). Do not rewrite submitted/recovering inputs,
reset results or redock completed compounds; only newly prepared inputs change.

**Verification and evidence limits:** 86 relevant docking, pipeline, job-name,
pose-selection and recovery tests passed. Installed 2026-1 Dock keyword validation
accepted both core definitions with RMSD 1.0; explicit SMARTS also passed native
conflict checks. The legacy mcssmarts conflict checker still reports its existing
MAXATOMS/default incompatibility, outside this change. No native docking job was
submitted; input acceptance does not validate affinity or docking success.

## Warn when calculation deadlines lose at least half a stage (2026-11-13)

**Confirmed user requirement:** display a warning when calculation time limits
cause at least half of the compounds in Glide, Amber, Prime, MD or another
calculation stage to be lost.

**Implementation choices:** after SQLite and external completion checks resolve
a supervised LigPrep/Glide/Amber/Prime/MD stage, print a visible `[WARNING]` with
iteration, stage, timeout-failed original-compound count, resolved stage count
and percentage when the fraction is >=50%, including exactly half and 100%.
The denominator is that stage's successful plus failed compounds, not the whole
generated or upstream population. Count only current unscored stage failures
with explicit runtime/deadline diagnostics; preserve Glide's existing recorded
runtime-timeout attribution. Exclude other failure types, transport/poll/wait
timeouts and successful checkpoint/recovered scores. Count a compound once even
when multiple replicas fail. Unknown failure causes remain unclassified; do not
infer runtime failure from a missing score, zero exit or wall-clock duration.
Warn before the existing zero-score MD progression block too. Pending or uncertain
native work does not trigger the completion warning. This read-only reporting
change never changes deadlines, claims, scientific results or retry/completion
policies, and never submits or cancels a calculation.

## Amber charge generation default of 1800 seconds (2026-11-13)

**Confirmed user requirement:** raise the default charge-generation deadline
from 600 to 1800 seconds. New direct-SSH and Slurm Amber records pin
`charge_timeout_s=1800`. This supersedes the 600-second default documented below.
Keep the minimization deadline at 600 seconds and preserve Slurm allocation
limits. Saved records, uploaded workers and existing jobs retain their recorded
protocol, including a 600-second charge deadline or the legacy absence of one.
Do not reset failures or automatically rerun historical calculations. Timeout
process-group cleanup and rejection of incomplete charges remain unchanged.
Regression checks cover both new-record paths and persisted legacy deadlines;
no native Amber calculation or throughput improvement is claimed.

## Export frozen CReM elites per selected cycle (2026-11-13)

**Confirmed user requirement:** automatically save the selected elites as separate
SMILES and SDF files for each CReM cycle.

**Implementation choices:** after the N+1 generation plan is frozen, publish
`iterNN/19-elite/elites.smi` and `elites.sdf` for selected cycle N.
The selected-cycle `19-elite` directory separates post-selection exports from
generation inputs/products. Remove identical legacy exports under
`02-generate/crem` only after publishing both new files; retain differing files.
Use the saved parent order, compound IDs, SMILES, selection scores and score source;
never rerank from mutable current scores. SDF coordinates come from the saved
parent molblock (generation geometry, not an MD-final or independently exported
Glide pose). Include rank, selected cycle, destination generation iteration and
coordinate source in SDF properties. SMILES columns are SMILES, CMPID, rank,
score source and selection score, without a header. The iteration-1 initial
frame is not an elite selection. No selection is inferred for the last cycle
until a following generation plan exists.

Build complete files before atomic replacement of each file. Completed-generation
retries restore missing exports from the frozen plan without new calculations.
Exports do not change selections, scientific results or completion gates; retain
existing frozen-source fingerprint guards on incomplete generation. Historical
exports can be reconstructed from saved plans without database writes. Regression
checks validate IDs/order, coordinates/stereo, score metadata, invalid-structure
publication failure and missing-file recovery; they do not validate affinity.

## Preserve ring stereochemistry in parent docking queries (2026-11-12)

**Bug fix within confirmed parent-pose requirements:** remove chiral H-count
restrictions by editing the RDKit atom query while preserving its graph chiral
tag, then serialize the resulting SMARTS. Removing H tokens from the whole
SMARTS text before parsing can invert ring-closure stereo interpretation and
send identical parent/pose graphs into an unnecessary, timed-out MCS search.
Keep elements, charge/isotope constraints, full-parent matching, finite geometry,
core retention, symmetry limits and the existing strict MCS fallback gates.
Never ignore chirality, skip selected elites or fall back to iteration-0 poses.
Binding errors now include the failing CMPID. Frozen plans/results are unchanged.

**Evidence limits:** the reported iter-4 failure was reproduced for CMPID_28696.
Using saved iter-3 parent records and exported docking poses, all 100 selected
parents mapped with the correction in 0.54 seconds without production writes.
Synthetic regression checks cover reordered atoms, ring stereo, opposite stereo
rejection and growth replacing a chiral H, including serialized query matching.
Parent/pipeline tests passed (82 before the additional identity-message test);
the final focused parent tests passed (12). Full suite: 2522 passed, 7 skipped,
with the same three known baseline failures (one combichem self-clash expectation
and two MD progress-log expectations). Compileall and imports passed. These
checks validate mapping behavior, not scientific energies or native docking.


## Prefer attraction-point contact when selecting one Glide pose (2026-11-12)

**Confirmed user requirement:** among a compound's returned Glide poses and
LigPrep states, first prefer poses with a ligand non-H atom within 2 Angstroms
of attraction-point, then choose the lowest Glide score within that tier.
When no pose contacts the point, retain the lowest finite score across all poses.
Persist that exact pose and its own score together for downstream calculations.
This supersedes global lowest-score pose reduction when the preference is enabled.

**Implementation choices:** use one shared reducer for ordinary output and
verified timeout/subjob recovery. Keep the first pose on score ties within the
same contact tier; do not rank contact poses by closeness. Ignore H/receptor
records and invalid scores. Unknown/nonfinite ligand heavy-atom geometry blocks
contact selection rather than silently falling back. Exclude timed-out native
input ranges before pose reduction. Publish matching selected structures before
SQLite scores and retain source checksums, JobIds and completion gates.

For new point-enabled inputs, retain up to 10 poses per prepared ligand/state
(POSES_PER_LIG 10), an implementation choice that makes alternate returned poses
available for selection. Native output filtering/deduplication can supply fewer.
Point-disabled inputs retain POSES_PER_LIG 1 and ordinary score reduction.
SP, core restraints and CORECONS_FALLBACK False remain unchanged. Do not rewrite
submitted native inputs or rerun jobs to obtain discarded poses; recovered jobs
select from their available returned structures.

Freeze the selection point before collection in iteration_attraction_point under
stage=glide_pose. Restarts/configuration edits keep the frozen value, including
disabled policies. If an iteration already contains docking scores without this
snapshot, retain score-only reduction for that iteration to avoid mixing protocols.
Do not reselect already committed results. Existing downstream point-based
compound prioritization continues to use the published selected pose.

**Evidence limits:** installed 2026-1 native structure I/O verified contact-first
selection with exact score/pose identity and no-contact fallback in temporary
files. Its non-submitting Dock input validator accepted POSES_PER_LIG 10.
No production job/result was manually reset or submitted for validation; these
checks do not establish affinity or guarantee a contacting pose will be sampled.

**Verification:** full suite: 2519 passed, 7 skipped, with the same three known
baseline failures (one combichem self-clash expectation and two MD progress-log
expectations). Focused pose/pipeline tests passed, including score/pose publication,
LigPrep states, timeout exclusions, boundary contact and restart-policy recovery.
Editable installation, compileall and package/CLI imports passed.

## Lower CReM radius for sparse sidechain candidate pools (2026-11-12)

**Confirmed user requirement:** when a sidechain site has 100 or fewer
candidates, reduce its CReM radius by one and try again. The reduction applies
only to that attachment point; every other point starts at the originally
configured radius, including points on other parents.

**Implementation choices:** for each methyl-PASS site without a saved candidate
pool, start at the configured crem-radius and reduce one step at a time until
the validated unique candidate count exceeds 100 or radius 1 is reached.
The threshold includes exactly 100 and zero candidates. Keep the existing
per-site cap, fragment-size/frequency limits, seed, UID protection and exact
isomeric reassembly. Use the final radius's pool rather than concatenate pools.
Do not change the configured radius globally or relax pose/clash constraints.

Persist selected crem_radius, crem_radius_attempts (radius and candidate_count)
and the policy identifier in the existing probe journal/DB record before
publishing the parent plan. Log each radius reduction. Reuse any previously saved
candidate pool unchanged, including a sparse legacy pool with no radius metadata.
Check stop/deadline before each attempt; interrupted searches do not freeze an
incomplete candidate pool or publish a ready plan. Enumeration/library errors
remain explicitly UNRESOLVED rather than silently accepting the preceding
sparse pool. Existing results, frozen plans and live jobs are not reset.

**Evidence limits:** an isolated temporary task DB, using the current EGFR frame
and its already validated probe, reproduced radius 3 -> 2 with 67 -> 367 unique
candidates and persisted radius 2. No production DB, TOML or native calculation
was modified/submitted for that verification. Candidate enumeration is not
validation of clash admission, docking accuracy or affinity.

**Verification:** 187 focused CReM, pipeline, buffering/writer and attraction-point
tests passed. The full suite passed 2,505 tests with seven skips and the same
three documented baseline failures (real-fragment clash and two MD pending-log
expectations). Tests cover exactly-100/zero thresholds, radius-1 floor, independent
attachment-point radii, frozen-pool reuse, errors and deadline interruption.
Editable install, compileall, package/CLI imports and diff whitespace checks passed.

## Read the hyphenated attraction-point setting (2026-11-12)

**Confirmed user requirement:** read `attraction-point` from the project TOML.

**Implementation choices:** use the hyphenated key as primary and retain
`attraction_point` as a backward-compatible alias. If both are supplied, the
hyphenated value takes precedence and must pass the existing three-finite-
coordinates validation; an invalid primary value does not fall back to the alias.
Keep the internal attribute named `attraction_point`. The existing optional
2-Angstrom downstream selection preference is unchanged; this is not a new
generation filter or mandatory Glide contact constraint. Preserve frozen
selections, scientific results and submitted jobs.

**Verification:** 194 attraction-point and project-configuration tests passed,
covering both spellings, invalid coordinates, precedence and TOML loading.
Read-only loading of the current EGFR TOML now yields its configured coordinates.
No production selection or scientific result was reset for verification.

## Resolve generating-elite Glide reference names (2026-11-11)

**Observed bug:** the new parent-pose protocol correctly assigned iteration-1
elite 798, but Glide still resolved its name through a helper restricted to
iteration 0. This raised Reference id=798 not found before submission although
the parent and frozen docking pose existed.

**Implementation repair:** parent-pose groups use the exact CMPID_<parent id>
title required by their frozen SDF export. Keep the original iteration-0 lookup
for legacy groups. Do not reassign parents, alter constraints or reset LigPrep,
scores, saved commands or native jobs.

**Verification:** 86 relevant docking/reference/resource tests passed, including
both legacy and real-DB nonzero-iteration parent name resolution through group
submission/result persistence. Read-only native preparation validated every one
of the actual iteration-2 population's 70 frozen parent reference groups in a
temporary directory without manual job submission. The existing driver retried
and submitted reference 798, then proceeded to 802. Compileall, package/CLI
imports and diff whitespace checks passed. This verifies input routing/recovery,
not docking affinity or completion of the newly submitted calculations.

## Single writer for completed local generation batches (2026-11-11)

**Confirmed user requirement:** calculators retain a batch's results in memory
and hand them to one result writer after the batch finishes, with durable
journals until SQLite commit. Keep SQLite task claims and restart recovery.

**Implementation choices:** the local Generate/combichem supervisor starts one
persistence process in addition to the configured calculation slots. Calculators
still atomically claim SQLite work, prepare input/probe/plans and inspect stop
conditions. Product-result inserts and batch completion go exclusively through
the writer. Do not change scientific search, parent docking-MCS constraints,
candidate order within a batch, validity/novelty admission or target limits.

Each calculator keeps at most its claimed batch in memory, fsyncs every acquired
result to its existing per-batch journal and publishes a checksummed ready marker
only after completion or an interrupted prefix. The writer atomically commits
results, cursor and eligible batch/parent completion, then removes the journal
and marker to acknowledge. The calculator waits for this acknowledgement before
claiming another batch. Local product persistence now follows batch-size rather
than the old result-buffer count/time flush; probe buffering and existing
SSH/Slurm persistence retain their existing settings and behavior.

Recover published batches before rearming claims. After all calculators exit,
drain published batches and recover acquired prefixes left by killed calculators.
A missing journal is acknowledged only with matching durable SQLite cursor/state;
a stale/corrupt marker, checksum mismatch or writer failure retains evidence and
withholds generation completion, even if target-count was already reached.
Monitor killed writers, wake blocked calculators and preserve inherited stage
locks. An orphaned writer must not read journals still owned by live calculators.
The driver remains a supervisor; it performs no scientific calculation.

**Evidence limits:** this changes local persistence and backpressure, not the
scientific protocol. Already running workers retain their loaded implementation;
do not reset or restart live production work to apply the change. Synthetic
concurrency/recovery tests do not measure production speedup or scientific
accuracy.

**Verification:** all 16 dedicated writer tests passed, including concurrent
producers, memory-until-batch-end, atomic completion, storage/worker/supervisor
failure, lost acknowledgements, target admission and legacy adapter forwarding.
The final full suite passed 2,485 tests with seven skips and the same three
documented baseline failures (real-fragment clash and two MD pending-log
expectations). The failed/disconnected Slurm recovery cases also passed on focused
rerun and in the final full suite. Editable install, compileall, package/CLI
imports and diff whitespace checks passed. No live production job or scientific
database was reset or submitted for validation.

## CReM constraints from each generating elite's best docking pose (2026-11-11)

**Confirmed user requirement:** for clash testing and Glide constrained
optimization, use the MCS with the docking pose of the elite that actually
generated each compound instead of an iteration-0 ligand.

**Implementation choices:** new CReM plans after iteration 1 use
`crem_parent_docking_mcs_v1`. Keep the existing score-source ranking and growth
site/depth policy. Export exactly the selected N-1 parents from their published
best Glide poses, verifying CMPIDs, unique coverage and finite scores matching
SQLite. Freeze the exported SDF checksum, original Glide source checksum, each
parent's MCS, explicit query/UID/native atom mapping and coordinates in the plan.
An exact full-parent match is already a maximum common graph; otherwise use
bounded element/exact-bond, chiral, complete-ring MCS search. Require the original
declared core to remain covered. Resolve symmetry by minimum displacement in the
shared receptor coordinate frame, with deterministic atom-index ties and bounded
match enumeration. This symmetry rule is an implementation choice.

Preserve branch/fragment UIDs, original core identities and depth limits separately
from the optimization MCS. New methyl probes and product clash searches constrain
the mapped parent MCS coordinates; each child inherits its actual parent ID.
Persist that ID as its Glide reference assignment. New Glide groups use the
frozen parent pose, per-parent MCS and explicit native core atom order. Preserve
SP docking, no unconstrained fallback, LigPrep settings, lowest-score state/pose
selection, parallel groups and immediate group-result persistence.

Iteration 1 retains its extracted initial frame because it has no generated
elite parent. Completed populations, legacy frozen plans and submitted/recovering
jobs retain their original protocol; do not reset or redock them to apply this
change. Missing/mismatched poses, scores, ancestry, checksums or MCS mappings stop
rather than selecting a different elite or falling back to iteration 0.

**Evidence limits:** synthetic chemistry and restart tests validate mapping and
ownership, not affinity. A read-only native probe on three actual iteration-6
elites mapped all 57, 57 and 52 parent heavy atoms and prepared matching constrained
Glide reference inputs in a temporary directory. No calculation was submitted
and no production scientific row, plan, job or result was reset by validation.

**Verification:** full suite: 2,467 passed, seven skipped and the same three
documented baseline failures (real-fragment clash and two MD pending-log
expectations). After the final chiral-H and import-validation changes, 86 focused
tests plus a transactional unknown-parent rollback test passed. A separate native
probe also verified the frozen atom order of a chiral parent MCS. Editable install,
compileall, package/CLI imports and diff whitespace checks passed. These checks
validate references, ancestry and recovery rather than scientific affinity.

## Adaptive Glide batch size from iteration RotB (2026-11-11)

**Confirmed user requirement:** for each iteration, derive molecules per CPU from
`75 - 2.5 * average_number_of_rotatable_bonds` for the compound population.
This supersedes the fixed 50-structure subdivision for new stage submissions.

**Implementation choices:** interpret molecules per CPU as prepared structures
per single-CPU native Glide subjob; HOST remains the concurrency budget. Average
stored RDKit Strict RotB once per original Glide input compound across the whole
iteration, including already docked and Glide-failed compounds on restart. Exclude
upstream failures/rejects and other iterations. LigPrep states do not weight the
mean. Missing legacy descriptors are calculated from original SMILES with the
same Strict definition without editing scientific rows; invalid data blocks a new
submission rather than silently changing the population. Compute
`batch_size = max(1, floor(75 - 2.5 * mean_RotB))`, then for each reference group
`NJOBS = ceil(actual_prepared_structure_count / batch_size)`. Thus native balanced
splitting never exceeds that target; small groups/remainders can be smaller.
Rounding down and clamping to one are implementation choices, not separately
confirmed requirements. Log mean RotB, original population count, target and the
actual NJOBS/HOST. Preserve weighted parallel reference-group CPU allocation,
CPU overrides, constraints, selected poses and immediate result persistence.

Compute the target only when submitting new groups. Saved commands/JobIds and
active/uncertain/terminal recovery retain their original subdivision. Do not reset
or resubmit existing jobs/results to apply this change. Counted compatibility
callers which do not supply a batch target retain 50; uncounted legacy calls and
LigPrep's independent 100-input policy remain unchanged.

**Verification:** 300 focused adaptive sizing, resource allocation, native command,
recovery, timeout, submission-guard and stage-barrier tests passed. The updated
non-default-target integration and adaptive sizing tests also passed (52 tests).
Full suite: 2,458 passed, seven skipped and the same three previously documented
baseline failures (real-fragment clash and two MD pending-log expectations).
Compileall, package/CLI imports and diff whitespace checks passed. A read-only
project query gives iteration-6 mean RotB 17.0965 and a prospective batch target
of 32. These checks validate subdivision/recovery, not scientific docking
accuracy or cluster throughput; no production job or database was reset or
manually submitted for validation.

## Restart deleted CReM work after JobServer reinstallation (2026-11-10)

**Confirmed user requirements:** after deleting iteration-5 compound rows and its
output folder, restarting must clear the deleted iteration's old working data
and regenerate instead of waiting indefinitely for missing native history.
The JobServer was reinstalled as 2026-1; use that release for the current project
and new Slurm submission/remote-MD defaults. This supersedes the previous 2026-4
pin for defaults/new work. Explicit alternative installations, local/non-Slurm
fallbacks, separate Prime installations and frozen native selections remain intact.

**Implementation:** retain complete frozen CReM ownership, a fully deleted
population, stage locks, dependency checks and transactional backup/reset gates.
For the deleted iteration, archive any remaining working tree and clear its old
generation/scaffold/selection/timing metadata before generating a fresh population.
An existing cache directory no longer requires manual removal first. Resume
nondeleted/saved populations unchanged; keep earlier iterations needed for parents.
Clear active working paths by moving artifacts to output/.previous, preserving
SQLite/WAL and retirement evidence rather than destroying scientific backups.

Query every registered certificate server explicitly for full active jobs and
recent history (including deleted native records); aggregated native list queries
can return an empty result while another server is inaccessible. Authentication,
transport, partial responses and ambiguous native identities remain pending with
the actual diagnostic. Include old/orphaned active children irrespective of the
history date filter and recognize project ownership through native input URIs.
Missing history alone no longer blocks an explicitly deleted population after a
complete successful active snapshot. For Slurm history loss, also query the user's
scheduler queue: any surviving native task or task under the iteration's working
path blocks recovery, since a reinstalled native DB may have lost those records.
Retain independent Amber task/lock, MD selection/ownership and FEP protections;
uncertain local launch journals and later dependent work still block cleanup.
Archive queried server coverage, snapshot time, history-loss status and scheduler
evidence. Never infer an inaccessible service is an empty queue or cancel jobs.

**Operational verification:** reauthenticated the existing launch account with
the reinstalled Slurm server using the installed 2026-1 native certificate tool.
Client/server both report API 1.19.4 and slurm-cpu preflight passes. The current
project TOML explicitly selects /share/opt/schrodinger/2026-1 for new preparation/
docking and MD work. Verified no active native/registered-remote work or Slurm
user tasks, then used the same locked recovery path for deleted iteration 5.
Archived proof and SQLite/WAL at
examples/egfr-crem-2/output/.previous/iter05-1794296100197327561/.
All iteration-0..4 compound rows matched a before/after SHA-256 digest, foreign-key
and SQLite quick checks passed, the iteration-5 workspace is empty and the driver
selects iteration 5 again. No scientific calculation was submitted or existing
native command/result rewritten for verification. These checks validate recovery
and compatibility, not scientific accuracy or native throughput.

**Verification:** 439 focused deletion/workspace/CReM, MD/configuration,
preflight and stage-barrier tests passed. Full suite: 2,437 passed, seven skipped
and the same three documented baseline failures (real-fragment clash and two MD
pending-log expectations). Compileall, package/CLI imports and diff checks passed.

## Current wall-clock time beside elapsed reports (2026-11-10)

**Confirmed user requirement:** include the current time alongside elapsed times
for each calculation, including the driver's per-iteration stage summaries.

**Implementation:** append `current_time=YYYY-MM-DD HH:MM:SS TZ` using the emitting
process's local wall clock/timezone. Apply this to calculation-stage completion,
other stage completion (including druglike/FEP), timed pending messages, iteration
completion, common worker duration reports and native LigPrep/Glide/Prime duration
reports (including Prime batches, queues and streaming subjobs). The timestamp is
message emission time, not a reconstructed native completion time. Preserve
elapsed measurements, timing persistence, verbosity/polling and scientific state.

**Verification:** 381 relevant timing, supervisor, Glide/recovery and Prime tests
passed; the documented MD pending-log expectation still fails because that routine
message is suppressed at normal verbosity. Compileall, package/CLI imports and
diff whitespace checks passed. No scientific calculation was submitted or DB/job
reset for this logging change.

## Exclude only overrun Glide subjobs (2026-11-10)

**Confirmed user requirement:** stop only time-expired Glide subjobs and retain
results from completed peers, rather than stopping their entire reference group.
This supersedes the parent-group runtime limit for groups without a previously
recorded whole-tree stop intent.

**Implementation:** `glide-job-timeout` remains 1,800 seconds by default (zero disables new limits),
but uses each native computing child's actual RUNNING/timeStarted timestamp.
Queued, unknown, missing/invalid-start and intermediate driver jobs do not time
out from the parent's age. Preserve the native parent so it can incorporate
finished peers and publish its ordinary merged outputs and subjob archives.
Persist each child's JobId/name/start/limit/stop intent before sending stop;
retry uncertain stop responses without duplicate submission. Already requested
stops remain reconciled after configuration disables new limits. Native retries
keep distinct identities/start times. Serial calculations retain their own actual
runtime limit. Historical persisted parent-stop intents retain their original
whole-tree termination/partial-result recovery path.

Inspect installed native JobDJ semantics: a stopped child is marked done rather
than automatically retried; the ordinary Glide parent can merge available poses.
Do not accept partial poses from intentionally excluded children. After the parent
is DONE, every child is terminal and its outputs have been downloaded, read the
excluded children's exact LIGAND_START/END/OFFSET from the native subjob input
archive. Match final pose i_i_glide_lignum and CMPID to the prepared group input,
exclude those input ranges, and select the lowest finite remaining state/pose per
original compound. A child which races to native DONE is retained. Missing or
ambiguous native boundaries/input identity block collection instead of guessing.
Keep source checksums, native timeout identities and excluded ranges in the
existing SQLite timeout-collection summary. Publish matching best poses before
an atomic score/failure/collection transaction; preserve existing scientific
scores and downstream gates. Only unscored compounds covered by excluded inputs
receive the timeout label; unrelated no-pose compounds retain their ordinary
failure reason. Existing legacy timeout results keep their historical labels.

Do not reset production rows/jobs, reconstruct poses from logged scores, or
resubmit deleted results to validate this change. Native read-only validation on
a saved iteration-4 group excluded the specified child's 50 poses and retained
2,791 compounds with matching poses in a temporary directory; this validates
identity/filtering, not docking accuracy or future cluster throughput.

**Verification:** 355 focused naming, subjob/runtime, native recovery, exclusion,
partial-result persistence, guard, resource and stage-barrier/timing regressions
passed. A full suite run passed 2,420 tests with seven skips and the same three
documented baseline failures (real-fragment clash and two MD pending-log
expectations); five further collection/transaction regressions added afterward
also passed in the focused run. Installed 2026-4 JobDJ's actual stopped-job
transition was verified as DONE rather than FAILED_RETRYABLE without launching
a job. Compileall, package/CLI imports and diff whitespace checks passed.

## Short Glide job names (2026-11-10, latest naming correction)

**Confirmed user requirement:** use `glide_03` instead of `glide_ref_03` for new
Glide jobs, retaining minimum two-digit reference formatting. This supersedes
the prior naming choice below, without changing reference IDs/group directories.
New inputs are `glide_NN.in`; use the native input basename for parent/child names
and output prefixes. Saved commands and recovered native identities continue to
select their original paths. Preserve both `glide_ref_NN` and legacy `glide`
recovery, including JobId-bearing logs after a lost launch record. Do not rename,
cancel or resubmit existing jobs; scientific options and scheduling are unchanged.

**Verification:** 333 focused naming/input/resource/recovery/timeout,
submission-guard, parallel-command and stage-barrier/timing regressions passed.
Installed 2026-4 non-submitting launch specifications confirmed `glide_03`,
`glide_08` and `glide_100` names and log prefixes. Compileall, package/CLI imports
and diff whitespace checks passed; no scientific job was submitted for validation.

## Reference-numbered Glide job names (2026-11-10)

**Confirmed user requirement:** name new Glide jobs `glide_ref_08` rather than
`glide`; use a minimum two-digit reference number (`01`, `08`, `23`, `100`).

**Implementation:** write new reference-group inputs as `glide_ref_NN.in`.
The native launcher derives its parent job name and output prefix from the input
basename; child names inherit that prefix. Keep group directories and SQLite
reference IDs unchanged. Resolve logs/pose outputs from the durable original
input command, recovered native job name or JobId-bearing log. Refresh those
paths after native recovery/download. Archive prior artifacts without moving the
current named input. Preserve legacy `glide.in`/`glide.log`/`glide_lib.maegz`
recovery, parent/child termination checks, timeout-result imports and incremental
pose-before-score persistence. Do not rename or resubmit existing native jobs.
Scientific inputs/options, resource limits and scheduling remain unchanged.

**Native evidence:** inspected installed 2026-4 help and launcher source; used the
vendor's non-submitting launch-specification adapter to verify parent names,
log names and SCHRODINGER_JOBNAME for references 01, 08, 23 and 100. Only temporary
inputs/specifications were created; no scientific job was submitted for validation.

**Verification:** 330 focused naming, input/resource/recovery/timeout,
submission-guard, parallel-command and stage-barrier/timing regressions passed.
Full suite: 2,400 passed, seven skipped and the same three documented baseline
failures (real-fragment clash and two MD pending-log expectations). Compileall,
package/CLI imports and diff whitespace checks passed. These checks validate
naming and recovery rather than docking accuracy or production throughput.

## Overlap Glide submission and result collection (2026-11-10)

**Confirmed user requirement:** reduce gaps between reference-group submissions
when CPUs are available; add phase timings, batch reference/core preparation and
keep immediate per-group result persistence without blocking later submissions.

**Implementation:** prepare only new, resource-admitted groups in one installed
Schrodinger Python invocation. Read references once, preserve the first matching
pose and native evaluate_smarts(..., True) first-match atom order, validate all
requested references/cores before publishing inputs, and retain constrained SP,
original CMPIDs, lowest-score state/pose reduction and the 50-structure NJOBS policy.
Never rewrite saved/uncertain native inputs, commands or JobIds to apply the change.

Within the independent Glide stage, one submitter queues groups only after native
identity persistence; one concurrent collector exclusively owns download, pose
publication and per-group SQLite import. It checks during slow input preparation
and submissions (up to five seconds between checks, plus native/processing time),
without waiting for the entire submission loop. A collector failure stops subsequent
submissions at the next boundary; an already in-flight launch remains recoverable.
On submission exit/failure, join the collector before returning or resuming the
existing tail-polling policy, preserving pending and terminal counts. There is no
scientific calculation or new scheduling logic in the sequential driver.

Retain the Glide/Prime cross-project submission mutex and a fresh fail-closed
native/remote safety query for every launch. Reuse that query only inside the same
locked submission instead of issuing a duplicate scan; never cache it for a later
launch. Keep native parent/child, timeout, download and restart verification.
Persist preparation, safety/recovery, native launch, collection query,
status/download, extraction, pose publication and DB durations to
`glide_timing.jsonl` in the Glide root or reference directory, with normal console
summaries and detailed query timings at verbose level. Timings overlap and must
not be summed as stage wall time.

This supersedes the synchronous collect-after-each-submission implementation;
immediate verified result persistence remains required. Mock regressions validate
overlap, pose-before-score publication, later submission failure/restart, collector
error propagation and current-lock safety snapshots. A read-only installed 2026-4
probe prepared all 19 iteration-1 references in approximately 0.45 seconds and
matched existing core atom lists exactly; a further native check matched atom
order, coordinates, elements, charges, bonds and titles for all 19. Outputs were
in temporary directories only. These checks do not measure production throughput
or establish scientific accuracy. The already running iteration-2 Glide worker
started before these edits; no production process/job/database was reset or
manually submitted to apply or test the change.

**Verification:** 393 focused input/resource/recovery/timeout, submission-guard,
parallel-command, stage-barrier/timing and scaffold regressions passed. Final full
suite: 2,392 passed, seven skipped and the same three documented baseline failures
(real-fragment clash and two MD pending-log expectations). Editable installation,
compileall, package/CLI imports and diff whitespace checks passed. Production
speedup remains to be measured on the next worker execution.

## Optional attraction_point selection preference (2026-11-10)

**Confirmed user requirement:** use the option name `attraction_point` and
prioritize inputs to Amber, Prime, MD/GBSA and FEP when a non-H ligand atom in
the saved Glide pose is within 2 Angstroms of the specified point. TOML syntax:
`attraction_point = [-52.102367, 2.138612, -28.106731]`.

**Implementation choice:** make this an optional soft two-tier preference, with
existing energy/ID ranking within each tier and noncontacting compounds filling
remaining positions. Preserve the chosen lowest-score Glide state and its pose,
upstream eligible pools, score-source precedence, counts and original energies.
Do not add a docking restraint, change elite/generation ranking, or use receptor
or H coordinates. For iteration zero, use the original reference ligand poses.
A worker reads published structures through the installed Schrodinger Python,
checks exact compound coverage, finite heavy-atom coordinates and matching Glide
scores, then atomically freezes per-stage point/distances/source checksum in
SQLite before candidate claims. Driver readiness/ranking uses only SQLite.

Keep frozen selections immutable across restart and configuration edits. If a
stage already has claims/results or a saved MD/FEP selection, preserve that
stage's existing ranking; later unstarted stages may adopt the option. Preserve
existing scores in their ranked positions without refilling failures. Unset
options retain existing behavior without geometry processing. Missing/mismatched
poses or changed source data block a new preference instead of silently ranking
incomplete geometry. No production configuration, DB or submitted job is reset.

**Verification:** 32 focused configuration, synthetic-pose, exact-2-A-boundary,
score-source, atomic selection, restart and FEP-export regressions passed; 244
existing selection/configuration/recovery regressions passed. Full suite: 2,384
passed, seven skipped and the same three previously reproduced baseline failures
(real-fragment clash and two MD pending-log expectations). Compileall, package/CLI
imports and diff checks passed. A read-only check with installed Schrodinger
2026-4 parsed all 1,145 saved iteration-1 best poses, matched their DB identities
and scores, and found 19 within 2 A of the requested point; only temporary JSON
files were written. These checks do not validate GBSA/MD/FEP accuracy or affinity.


## Persist Amber, Prime and MD results as completed units arrive (2026-11-10)

**Confirmed user requirement:** review Amber/Prime/MD result processing and
commit each completed group without waiting for every unrelated group to finish.

**Observed implementation:** Amber already imported the completed subset of
remote results during an active array/batch, and native/shared Prime and legacy
individual queues already committed each completed child/compound before its
checkpoint/refill. MD instead polled/extracted all selected molecules before its
separate ensemble-commit loop; a later slow/failed transfer could postpone or
prevent committing an earlier completed molecule.

**Implementation:** retain Amber's full snapshot identity/finite-score/conflict
validation and atomic partial-result transaction. For an existing acknowledged
Slurm job, collect/commit its atomic completed result files before querying
scheduler status, so an unavailable status service does not lose verified results.
New/unacknowledged arrays still submit/recover their durable native identity first.
Show a normal-verbosity DB update message only for newly committed finite scores.
Final array/task/lock/cleanup checks remain required for retirement and progression.

Preserve Prime's per-child streaming and legacy per-compound persistence. When a
native parent says DONE but another child is still live, stream verified DONE
children instead of postponing their import; the parent-only status is insufficient
for final completion. Once the complete tree is terminal and the parent is DONE,
retain the authoritative final-output path. Keep per-child checksums/identity,
DB-before-import-checkpoint order, exact native commands, seven-job limits,
cross-project submission exclusion and final coordinate/cleanup requirements.

For MD, preserve GPU admission/reconciliation first. Then prioritize previously
completed snapshots for native/transport revalidation, and commit a molecule as
soon as every requested replica has been rechecked and its complete GBSA ensemble
is available, before inspecting unrelated peers. Never commit from a cached
progress snapshot alone. Retain frozen ID/protocol/seed checks, full unique frame
counts, finite scores, mean/std calculations, QC and collected coordinates. Archive
the full result before its SQLite transaction and print the committed CMPID.
Resolve permanent failures only after all that molecule's replicas have retired;
retain retries, manifests and verified postcommit cleanup. MD-only completion or
partial frames/replicas never become a final ensemble score. A later peer failure
cannot roll back an earlier committed molecule; restart skips its scored tasks.

No frozen scientific helpers/protocols or live jobs are rewritten, canceled,
reset or resubmitted to apply these worker-owned collection changes. Stage/global
completion gates, scientific ranking and the sequential supervisor remain intact.
Polling/admission/query and file-transfer time still prevent zero-latency updates.

**Verification:** 515 focused Amber direct/Slurm/array, Prime native/shared/
legacy-queue and MD transport/pooling/replica/retry tests passed. Regressions observe
an earlier result through a separate SQLite connection before a later group's
status query or failed transfer; restart preserves that committed result and its
native identity without duplicate import. Coverage includes cached MD revalidation,
one/two replicas, local/remote GBSA, live-child Prime parents, unavailable Slurm
status, checksum failures, GPU admission priority and postcommit cleanup gates.
Full suite: 2,352 passed, seven skipped and the same three known failures
(real-fragment clash and two MD pending-log expectations), previously reproduced
against unmodified HEAD. Compileall, package/CLI imports and diff checks passed.
These mocked/synthetic checks validate processing and recovery, not scientific
MD/GBSA accuracy or production throughput. No production database/job was reset
or scientific calculation submitted for verification.

## Collect completed Glide groups between submissions (2026-11-10)

**Confirmed user requirement:** persist a finished Glide reference group's
results immediately instead of waiting for every group/subjob to finish.

**Observed implementation:** the existing collector already committed each
verified terminal group, but the initial submission loop did not collect newly
completed groups until all new groups were submitted. Its per-group DB commit
message was detail-only, hiding incremental saves at normal verbosity.

**Implementation:** collect finished groups after each new group submission as
well as during normal polling. During these interleaved checks, cheaply skip
known active native trees from a fresh active-job snapshot; absence from the
snapshot never proves completion. Retain full JobId/parent/child reconciliation,
verified download and timeout-result recovery before extraction/import. Normal
polling still enforces runtime limits. Preserve the preexisting total/terminal
counts across interleaved collection so the tail-completion policy is unchanged.
A long preparation/submission or polling interval can still delay detection;
this is not a claim of zero-latency native completion notification.

Publish each group's matching best poses before committing its original-compound
scores, retaining constrained SP/state reduction and immediate per-group SQLite
transactions. Show the committed group ID, updated compounds and no-pose count
at normal verbosity. Already committed groups remain excluded on restart; saved
native jobs, commands and uncertain claims are never reset or resubmitted. Keep
parallel reference groups and sequential driver/stage supervision unchanged.

## Count runtime-timeout failures in the Glide completion summary (2026-11-10)

**Confirmed user requirement:** show the number of compounds excluded by the
30-minute Glide runtime limit in the summary.

**Implementation:** append `timeout_failed=N` to the Glide completion summary,
including zero. This is a subset of `failed`, counted per original SQLite compound
ID from current failed-stage=glide rows with the durable `Glide job exceeded ...s;`
failure label. Support the historical terminated-tree and current no-recovered-pose
messages. Exclude finite recovered docking scores, other failure stages/iterations,
normal no-pose/native errors, live work and recoverable tail-polling timeouts.
Use the actual recorded runtime limit (default 1,800 seconds); do not falsely label
an explicitly overridden limit as 30 minutes. This read-only diagnostic does not
change scientific results, states, timeout enforcement or collection gates.

**Verification:** 263 focused Glide resource/recovery, timeout collection,
completion-summary, stage-timing, parallel-command and stage-barrier tests passed.
A regression observes the first group's committed score from a separate SQLite
connection before submitting the next group, while peers remain running; restart
neither resubmits native jobs nor imports the committed group again. Tests retain
pose-before-score publication, active-tree skipping, normal timeout checks,
finite timeout-score exclusions and stable repeated summary counts. Full suite:
2,337 passed, seven skipped and the same three known failures (real-fragment clash
and two MD pending-log expectations), previously reproduced against unmodified
HEAD. Compileall, package/CLI imports and diff checks passed. These synthetic
checks do not validate docking accuracy or native throughput. No production
scientific job/database was reset or a new calculation submitted for validation.

## Glide subjobs target 50 prepared structures (2026-11-10)

**Confirmed user requirement:** after observing only two to four prepared
structures in each Glide subjob, target approximately 50 structures per subjob.
This supersedes the previous max(host_slots, ceil(count/100)) subdivision policy
for new counted Glide submissions; LigPrep retains its independent 100-input cap.

**Implementation:** for each reference group set NJOBS=ceil(prepared_count/50),
independently of its HOST slot allocation. Keep HOST/CPU overrides, weighted
parallel reference-group allocation and saved-job reservations unchanged. There
can be fewer runnable jobs than allocated CPU slots. Count actual LigPrep output
structures, including states, before selecting the final minimum-score pose for
each original CMPID. Ordinary native balanced splitting produces at most 50
structures per subjob, with smaller groups/remainders as needed. For example,
293 -> 6 jobs, 387 -> 8 jobs, 254 -> 6 jobs and 17 -> 1 job. Stage logs describe
the new target. Preserve constrained SP inputs and immediate group persistence.

Apply this to new submissions only. Existing native job commands, JobIds,
scientific inputs/results and recovery remain frozen; do not cancel or resubmit
a current job to apply the new subdivision. The uncounted compatibility API
retains its previous behavior; the independent Glide stage always passes the
actual prepared count.

**Verification:** 209 focused parallel-resource, Glide resource/recovery and
timeout-result tests passed, covering 49/50/51 boundaries, small groups with large
HOST allocations, bare/multiple hosts, CPU overrides, actual submission commands,
legacy recovery and the retained LigPrep 100-compound cap. Read-only extraction
of the installed 2026-3/2026-4 native computeLigsPerJob function passed 24 checks
of total counts and maximum subjob size. Compileall, package/CLI imports and
diff checks passed. The full suite was not rerun for this narrow Glide change.
These checks validate subdivision/recovery, not docking accuracy or throughput.
No scientific calculation was submitted or production job/database reset.

## LigPrep subjobs contain at most 100 original compounds (2026-11-10)

**Confirmed user requirement:** cap each new LigPrep subjob at 100 input
compounds. Count original molecule rows before LigPrep state expansion; generated
Epik/stereochemical states do not redefine this input cap.

**Implementation:** new submissions use NJOBS >= ceil(input_count/100) and at
least the configured HOST slot count, capped by the number of inputs. Retain
HOST/CPU concurrency budgets, including bare and multiple hosts; total queued
subjobs may exceed concurrent slots. The independent stage uses its original
compound IDs for the count; the legacy standalone path counts nonempty generated
SMILES rows. Share the existing tested bounded splitting calculation with Glide
without changing Glide behavior. Preserve LigPrep pH 7.4, tolerance 1.0, Epik
states 2, stereoisomers 1, CMPIDs and the prohibition on `-r 1`.

**Observed vendor evidence:** inspected the installed LigPrep 2026-4 and 2026-3
`ligprep3/driver.py` partition calculation. With NJOBS, the maximum native chunk
size is ceil(input_count/NJOBS), so the new calculation bounds it by 100. The
native parser prohibits combining NJOBS and NSTRUCTS; no unsupported combination
is emitted. Extracted only the pure partition function for 45 boundary/resource
checks per installed version; no native calculation was launched.

Saved LigPrep JobIds, input identity and native commands retain their original
recovery path, including live children and missing local inputs. Never cancel,
reset or resubmit a saved job to apply the cap. The change applies to new native
submissions and leaves scientific preparation/driver scheduling unchanged.

**Evidence limits:** synthetic command/recovery tests and native partition
function checks validate splitting, not real LigPrep chemistry or throughput.
Production databases, project settings and submitted jobs are not modified.

**Verification:** 220 focused parallel-resource, LigPrep fresh-submission/
recovery, host-preflight, stage-barrier and Glide-resource tests passed. Installed
2026-3 and 2026-4 pure native partition functions passed 90 additional checks.
Full suite: 2,321 passed, seven skipped, and the same three known failures
(real-fragment clash and two MD pending-log expectations), previously reproduced
against unmodified HEAD. Compileall, package/CLI imports and diff checks passed.
No scientific job was submitted, canceled or reset for verification.

## MD selection without the standalone Prime stage (2026-11-10)

**Confirmed user requirement:** permit MD target selection by Amber GBSA,
otherwise docking score, so the standalone Prime GBSA stage can be disabled.
This supersedes the mandatory `md-gbsa=true requires prime-gbsa=true` rule.

**Implementation choices:** with Prime enabled, retain its completed finite
ranking first; after required Prime work finishes with no usable results, permit
Amber/docking fallback. With `prime-gbsa=false`, ignore retained Prime scores
for new MD selection and use the first nonempty finite Amber or docking source.
Use one score source, ascending score and compound ID, with the existing
`md-gbsa-input-count` or ratio; never combine different energies. Required
upstream processing, enabled Amber/Prime work, retry requests, active claims,
workers and saved/uncertain native submissions must retire before new selection.
Disabled Prime no longer constrains the Amber screening count.

The MD worker previews the selected IDs, prepares inputs, then atomically
rechecks readiness, source and ordered IDs while claiming in SQLite. A ranking
change during preparation refuses claims. New worker settings freeze ranking
source/IDs alongside checksummed input, helper and native settings. Existing
selections return unchanged, even after switches/scores change; retain legacy
native recovery and per-cycle retry handling. No live job is reset or resubmitted.

For Amber/docking ranking, pair existing final Glide poses (iteration 0: supplied
reference poses mapped through their original names) with the configured receptor,
or extract the receptor from the docking grid using the existing helper when
only the absent default receptor was specified. Explicit missing receptor/pose
files stop. Use a new MD-owned input directory; preserve coordinates and CMPIDs.
Validate every selected receptor/ligand pair and reject missing/duplicate IDs
locally before remote work or SQLite claims. This does not reconstruct Amber
minimized coordinates. References still need a finite eligible score; no score
or reference pose is invented. Prime-ranked input continues using the exact
published optimized Prime complexes and does not fall back when that file is
missing. Scientific preparation, MD, frame sampling and ensemble GBSA protocols
are unchanged. MD frame GBSA still uses Prime software.

FEP exports after completed MD now retain MD ranking even when the separate
Prime stage is disabled. CReM's FEP -> MD -> Prime -> Amber -> docking parent
priority is unchanged. Other generation backends keep their existing elite
selection policy.

**Evidence limits:** synthetic/mocked selection, structure-pairing and recovery
tests do not validate native MD/GBSA calculations or scientific affinity.
No production settings, databases or submitted jobs are modified for validation.

**Verification:** 300 focused selection, input-pairing, CReM, MD, retry and
recovery regressions passed, including Prime-disabled worker startup/restart,
reference name mapping, exact preserved coordinates, missing/duplicate poses,
ranking drift before claims and concurrent fallback claims. Full suite: 2,262
passed, seven skipped, and the same three existing failures previously reproduced
against unmodified HEAD (real-fragment clash and two MD pending-log expectations).
The three subsequently added startup/restart and concurrency cases are included
in the 300 focused passes. Editable installation, compileall, package/CLI imports
and diff checks passed. Scientific/native calculation accuracy is unvalidated.

## Optional CReM scoring and parent priority (2026-11-10)

**Confirmed user requirement:** select CReM parents from the immediately preceding
iteration using FEP, otherwise MD-GBSA, otherwise Prime GBSA, otherwise Amber GBSA,
otherwise docking scores. This supersedes the November 5 mandatory
Amber/Prime/MD configuration and MD-only parent ranking for the integrated backend.

**Implementation choices:** allow the existing independent Amber/Prime/MD switches
in CReM projects. Retain the existing MD requirement for Prime to be enabled for
new MD submissions; its native input/selection protocol is unchanged. After all
required preceding work and saved/uncertain jobs retire, choose the first source
with finite persisted results, including retained scores from disabled stages.
Use one source per new iteration, ascending score and compound ID, with up to
`elite-count` parents; fewer scored parents are allowed and zero across all
sources stops. Never mix unlike scores or refill from a lower source when a
selected parent's CReM pose/history is missing. MD ranking stays restricted to
its durable selection. Preserve the original fixed-frame coordinates and UID
history. No scores are copied between scientific columns.

Freeze the chosen source and parents in the CReM plan. Restarts keep that plan
even if later FEP results arrive or switches change. Existing implementation
fingerprint checks still reject incompatible unfinished generation; no automatic
reset or migration of a frozen scientific run is authorized. The initial
reference frame and reference calculation policy remain unchanged. Terminal,
fully reconciled generated-iteration MD failures with zero finite MD results
allow a lower-score source; pending jobs, retry requests and cleanup still block.
Other generation backends retain their existing MD score gate.

FEP remains optional and export/import only: an export or enabled flag alone is
not a FEP score and does not delay generation waiting for an unspecified FEP
protocol. Existing imported finite FEP scores take priority for a new plan.
Sequential independent workers, constrained docking, native recovery and
scientific calculation protocols remain unchanged.

**Evidence limits:** synthetic CReM integration and database/recovery tests
validate selection and workflow behavior, not scientific affinity or real native
calculations. Production databases, jobs and project settings are not modified
for verification.

**Verification:** 232 focused CReM, optional-scoring, MD, retry and deletion/
recovery regressions passed. The full suite reported 2,241 passed, seven skipped
and three failures: the existing real-fragment clash assertion and two MD
pending-log expectations. All three failures were reproduced against unmodified
HEAD in an isolated temporary source tree. The subsequently added export-only
FEP regression is included in the 232 focused passes. Editable installation,
compileall, package/CLI imports and diff checks passed. No native calculation
was submitted or production database/job reset for validation.

## Submit ready MD frames without an all-frame preparation barrier (2026-11-09)

**Confirmed user request:** reduce the gap between a molecule's completed MD
and starting its ensemble GBSA; start postprocessing as soon as it is ready.

**Observed evidence:** sampled iteration-2 archived journals show about 1m42s
through 4m43s between MD `finished_at` (successful output collection, not the
simulation's physical end time) and Prime `started_at` (launch intent, not the
native computation's exact start). These include extraction/transfer and host
reservation waits; the samples do not establish one cause for the entire gap.
The worker prepared every ready molecule's frames serially before attempting
the first Prime submission, creating an avoidable preparation barrier.

**Implementation:** retain GPU admission/reconciliation first, then prepare and
attempt Prime submission for each eligible molecule in the same pass. Do not
wait to extract/transfer every peer before trying the first launch. Native pools
still combine other already prepared inputs; an active/uncertain parent retains
its host reservation. The initial pool may contain fewer molecules. Preserve
cross-project exclusions, configured slot budgets, frozen native commands,
scientific helpers, MD completion verification, checksummed transport, result
identity and commit/cleanup rules. Existing jobs are recovered; no job is canceled
or restarted. This controller change is used by subsequent stage subprocesses;
polling, frame extraction and resource waits still prevent zero-latency starts.

**Verification:** 213 MD admission, pooling, local transport, native recovery,
remote-job and retry regressions passed. Tests verify first-ready submission
before peer preparation, preserved GPU admission priority, single-parent host
reservation and saved-job recovery. Compileall, package/CLI imports and diff
checks passed. These are synthetic/mocked tests; no production job was submitted
or restarted for validation, and the actual reduction in wall time is unmeasured.


## CReM limits measure fragment connection depth (2026-11-09)

**Confirmed user requirement:** interpret CReM `reference-mcs` dummy `[*:N]`
as maximum fragment connection depth N, superseding the earlier cumulative
fragment-addition budget. Core depth is zero; one attached fragment adds one
step regardless of atom count. Freeze all growth sites in fragments at depth N.
Allow H-bearing atoms in shallower fragments to add siblings repeatedly:
core-A-B-C -> core-A-B(-C)-D -> core-A-B(-C)(-D)-E for N=3.
C, D and E each remain frozen at depth three. Bare `[*]` remains unlimited;
`[*:999]` is literal depth 999. Other generation backends retain cycle budgets.

**Implementation:** derive depths from exact saved atom UIDs, fragment identities
and molecular bonds, requiring a connected fragment tree. Enforce the same site
policy before methyl probes/CReM enumeration and in assembly. Preserve cumulative
`growth_counts` as informational addition counters and birth-cycle tags as birth
cycles. New histories identify `crem_fragment_depth_limits`; retain the historical
`initial_attachment_max_cycles` storage key for compatibility. For a new pipeline
plan, clone elite histories and apply current TOML limits only with identical
core and attachment identities. Never rewrite previous pose histories or frozen
plans. If limits decrease, retain existing deeper fragments and freeze their
sites; do not delete atoms or scientific results. Existing implementation/settings
fingerprints continue to block incompatible unfinished-generation recovery.
The EGFR pipeline input now uses N-side depth 3 and phenyl-side depth 1.

**Evidence limits:** synthetic graph, CReM and workflow regression tests validate
branch selection and persistence; they do not establish binding accuracy.

**Verification:** full suite: 2,222 passed, 7 skipped, 3 failed. All three
failures also reproduce against unchanged HEAD: the known real-fragment clash
assertion and two MD pending-log expectations. Coverage includes depth-three
sibling growth past three cumulative additions, frozen-tip assembly rejection,
multi-atom fragments counting as one step, unlimited/literal-999 limits, UID
reordering, lowered-limit structure retention and new-plan elite-history
immutability. Compileall, package/CLI imports and diff checks passed. Production
calculations and scientific results were not modified for verification.


## MD recovery polling messages only in verbose mode (2026-11-09)

**Confirmed user request:** show recurring MD-GBSA recovery/start banners and
`MD-GBSA still pending for compound ...` messages only in verbose mode.

**Implementation:** use the existing numeric verbosity policy (default 1,
verbose >=2). The worker recovery banner uses work_started(level=2), retaining
its supervision marker and timing signal even when text is hidden. Routine
per-replica progress and compound-pending output use verbose progress logging;
failed replica statuses and operational blockers remain visible. The supervisor
also gates successful ordinary MD compound-pending polls at level 2, while
nonzero worker exits remain visible at every level. Retain completion summaries,
tracebacks, native recovery, claims, persistence and polling intervals.

**Verification:** 168 driver-logging, MD and stage-timing tests passed, including
quiet/verbose worker output, supervised markers, retained errors and supervisor
pending behavior. Compileall, package/CLI imports and diff checks passed. No
scientific calculation behavior or current native job was changed.

## Cap new Glide subjobs at 100 prepared structures (2026-11-09)

**Confirmed user request and scope (revised from 50 to 100):** limit each Slurm Glide calculation batch
to at most 100 structures. Reference-pose grouping remains the scientific grouping;
the cap applies to native subjobs within each reference group. Count actual
LigPrep structures so multiple states of one original compound consume separate
batch entries.

**Implementation:** keep the existing group-weighted HOST CPU-slot allocation.
For each new reference submission, set NJOBS to at least ceil(prepared_count/100)
and at least its allocated slots, capped by its structure count. This separates
the total queued batch count from maximum simultaneous execution. Forward the
prepared count into the actual submit_glide command, including bare-host cases.
The installed 2026-4 Glide driver balances explicit NJOBS by floor/remainder
structure counts. Retain asynchronous submission, constrained docking inputs,
CMPID identity/state reduction and group-result persistence. Saved native jobs
are recovered with their original commands; the parent-group timeout policy is
unchanged. No existing job is canceled or resubmitted to apply this cap.

**Verification:** 148 parallel-allocation, Glide-resource/recovery/timeout tests
passed, covering 99/100/101 boundaries, multiple/bare hosts, >CPU-slot queue counts,
prepared-state rather than original-molecule counts, the actual submission
command and frozen-command recovery. Compileall, package/CLI imports and diff
checks passed. Mock tests do not validate scientific docking accuracy.

## Explain active remote work during deletion recovery (2026-11-09)

**Observed issue:** iteration 5's rows/output were deleted while its Amber
array 211070 still had running tasks. Recovery correctly withheld regeneration,
but formatting CalledProcessError echoed the entire inline SSH program and hid
the remote cause.

**Implementation:** workspace reconciliation reports the final nonempty remote
stderr/stdout diagnostic, decoding byte output and bounding its length. Missing
diagnostics and timeouts have short conservative pending messages without the
inline command. Apply the same formatting to existing-folder reconciliation.
Check Amber retirement before expensive historical native queries, so an active
owned array is reported promptly. Preserve all retirement, ownership, backup and
transaction gates; never cancel active jobs or reset their population automatically.

**Verification:** 72 deletion/workspace/MD recovery tests passed, including text/
byte stderr, missing diagnostics, timeout formatting, no inline-program leakage,
retained metadata and Amber-before-history ordering. Compileall, package/CLI
imports and diff checks passed. Native inspection confirmed all 500 entries of
array 211070 belong to the deleted iteration-5 population; existing execution
continues while Generate waits for retirement. No scientific job was canceled.

## Pin Slurm Schrödinger installations to 2026-4 (2026-11-09)

**Confirmed user request:** use Schrödinger 2026-4 for Slurm work instead of
the mutable default installation alias. Pin the EGFR CReM project's preparation/
docking client and remote MD installation to `/share/opt/schrodinger/2026-4`.
The shared MD default and unspecified Slurm submission-client default use that
same explicit version. Explicit installation overrides remain supported; local
non-Slurm defaults and the separate Prime-host installation remain independent.
Saved native commands and frozen MD selections are never rewritten on restart.

**Operational compatibility:** the installed 2026-4 client uses API v1.21.3,
while the Slurm JobServer was still 2026-1/v1.19.4. Verified no nonterminal jobs
across all users, stopped the service, rechecked that gate, and backed up native
SQLite/WAL, configuration and binaries under
`/opt/schrodinger/jobserver-backup-2026-4-1794193725262660318/`. Upgraded using the
vendor's 2026-4 admin tool, restored existing root/group/setuid permissions for
Slurm helpers, and started the service. Client/server versions now both report
2026-4 API v1.21.3; CPU/GPU submission compatibility checks passed. All 14,587
pre-upgrade native job identities and statuses were preserved. Independent
running Amber jobs were retained; no production calculation was resubmitted.

**Verification:** 266 configuration/MD/native-guard tests and 106 additional
host-preflight/parallel/CReM/deleted-MD regressions passed. Compileall, package/CLI
imports and diff checks passed. Tests and read-only native checks do not validate
real scientific calculations under the new installation.

## Recover deleted populations with durable MD selections (2026-11-09)

**Observed issue and user intent:** the user again deleted iteration-4 compound
rows and its local output after MD work began. The automatic recovery introduced
on November 8 retained the MD selection and waited indefinitely. Extend that
same authorized deletion/restart workflow to verified retired MD work.

**Implementation:** require the saved MD selection to belong entirely to the
old CReM provenance. Verify the Slurm ready marker, frozen helper hashes, local
Prime owner marker, compound/replica ownership, native parents and children,
and controller locks on both hosts. Archive surviving JSON metadata/results and
native retirement evidence, retaining scientific scratch trees. Failed launch
clients with missing acknowledged JobIds require authoritative JobServer history
for the exact launch directory; every discovered tree must be terminal. Never
resubmit or rewrite scientific journals during recovery. Unknown identities,
live children, missing roots and changed ownership remain pending.

Pass the exact reconciled selection to the reset transaction, recheck it before
backup/mutation, then remove only its iteration-owned orphan scores, selection,
cleanup and retry metadata. Keep earlier populations and IDs intact. Completed
Amber cleanup receipts can supply ownership/result evidence after scratch
removal, together with a fresh native Slurm status check. FEP and uncertain
remote work still require explicit reconciliation.

**Operational finding:** the server GPU QueueArgs had
`--cpus-per-task%NPROC%`, producing the rejected option `--cpus-per-task1`.
Backed up `/opt/schrodinger/jobserver/config/hosts.yml` on slurm and corrected
only the missing `=`. Native configuration validation and reload-hosts succeeded;
no server restart or scientific protocol change was made. Preserve the old MD
run `66370c9de98549ea882824c84a7079b6` and its Prime counterpart for evidence.

**Verification:** 126 focused deletion/MD/workspace/CReM/timeout-result tests
passed. The full suite reported 2,150 passed, seven skipped and the known
real-fragment collision test failure. Compileall, package/CLI imports and diff
checks passed. These synthetic tests validate recovery/state handling, not
scientific calculations. Production-native inspection also verified both saved
MD roots and 44 terminal native status rows without running calculations.

**Operational recovery:** archived native evidence and SQLite/WAL under
`output/.previous/iter04-1794176509867487944/`, verified earlier compound rows
against the backup, and passed integrity/foreign-key checks. Resumed the existing
sequential execution loop. Iteration 4 restarted Generate from iteration-3's
24 parents with 116 workers; later scientific completion is not claimed here.

## Restart after deleting CReM rows and the iteration folder (2026-11-08)

**Confirmed user request:** after interrupted work, deleting all compound rows
for an iteration and its output directory must allow regeneration on restart
without the frozen-population startup traceback. This supersedes the earlier
manual-only rule for an entirely deleted completed CReM population; partial
population changes remain errors. It does not authorize resetting live jobs.

**Implementation:** a completed positive frozen population with zero remaining
rows is incomplete/deleted for scheduling, never scientific completion. Return
to Generate, require the iteration directory to be absent, retain full original
pose ownership and acquire every stage lock. Discover native JobServer history
by launch directory (including terminal parents' children), check active jobs,
and reconcile surviving owned Slurm Amber manifests, array states and task
locks. Preserve remote scratch/results. Under those checks, archive retirement
evidence, back up SQLite/WAL and atomically reset only the deleted iteration's
owned metadata using the existing explicit reset helper. Re-read the cleared
plan before fresh generation so the preceding iteration supplies the parents.
Earlier populations and the monotonic compound ID sequence remain intact.

**Limits:** retain and report pending recovery when jobs are active/unknown,
history or ownership is missing, later work exists, files remain, or deleted
MD/FEP journals require explicit reconciliation. MD selections and non-Slurm
Amber work retain their existing protection. No automatic cancellation or
scientific protocol change is introduced. Tests use synthetic scientific data;
production jobs and databases are not reset during development verification.

**Verification:** 115 focused deletion/workspace/CReM/timeout-result tests
passed. The full suite reported 2,139 passed, seven skipped and the previously
known `test_real_probes_pass_but_actual_fragment_combination_collides_with_itself`
failure. Compileall, package/CLI imports and diff checks passed. Synthetic
recovery tests do not validate external scientific calculations.

## Explicit reset and regeneration of the latest CReM iteration (2026-11-08)

**Confirmed user request:** delete the iteration-10 database records and
`output/iter10`, then start that iteration again. This authorizes this explicit
reset; it does not change automatic recovery or permit resetting active jobs.

**Implementation:** the existing `reset_deleted_iteration` helper accepts the
additional explicit `delete_existing_crem=True` option only together with
`allow_deleted_crem=True`. Require a complete, nonempty frozen CReM population
whose saved pose ownership exactly matches current compound IDs. Reject later
compound/workspace/selection/collection records, durable MD selection,
inconsistent ownership and retained compounds referring to removed IDs. Under
caller-held driver/all-stage locks, verified terminal native work and archived
working directories, back up SQLite including committed WAL before atomically
removing only the owned population and its iteration metadata. Preserve earlier
iterations and the compound ID sequence. Normal workers never request this option.

**Operational result:** canceled only Amber array `202430`, verified its 32 tasks
and remote locks retired, and checked 192 recorded LigPrep/Glide native identities
were terminal. Verified the reset first on a database copy. Archived the old
3,958-compound iteration, canceled Amber scratch tree, native retirement evidence
and the pre-reset SQLite database under
`output/.previous/iter10-reset-1794112277164857869/`. Earlier compound rows matched
their pre-reset SHA-256; database integrity and foreign keys passed. Restarted a
single iteration-10 supervisor from Generate; its log is `restart.log` in that
archive. Completion of new scientific calculations is not established here.

**Verification:** 100 focused CReM/workspace/timeout-result tests passed, including
backup preservation, earlier-iteration and ID-sequence preservation, rejected
unsafe resets and rollback after an injected deletion failure. Mock tests do not
validate scientific calculations.

## Retain real Glide scores from timed-out native jobs (2026-11-08)

**Confirmed user request:** save the Glide energies available when a job fails
at the 30-minute timeout. This supersedes the prior discard-all-timeout-output
policy. It does not authorize invented energies, unconstrained redocking or
resetting submitted jobs.

**Implementation:** persist timeout intent, request native `jsc stop` with
output preservation (without immediate --force), and wait for the parent and
every child to become terminal. Download the known tree into JobId-scoped
`timeout-results` directories, retaining identities and source checksums. Never
use stale group caches as recovery inputs. Extract only fully decoded poses
with finite native `r_i_docking_score` and allowed original compound IDs. Select
the lowest score and its corresponding pose across LigPrep states/child files.
Unreadable compressed tails may retain previously decoded complete structures;
record read errors explicitly. The standalone extractor performs no docking.

The independent Glide worker enrolls pending timeout trees in SQLite before
slow recovery I/O, including legacy rows already marked failed. Publish valid
poses before atomically committing scores and completing the collection gate.
Unscored members remain failed with failed_stage=glide and a timeout message.
Persist native timeout provenance in job records and the new non-destructive
`glide_timeout_collection` ledger. Restore lost job-file acknowledgments from
committed ledger summaries without resubmission. Driver completion and final
GBSA candidate claims wait for pending collection; refuse conflicting existing
scores or imports after downstream scoring/export has started. Existing stage
ordering, constraints, reference selection and scientific results stay intact.

**Verification:** 156 focused extraction/recovery/claim/restart regressions
passed after final changes. A broader run reported 2,112 passed, seven skipped
and the documented unrelated real-fragment collision test failure. Compileall,
editable installation, package/CLI imports and diff checks passed. A separate
temporary native-MAE parsing probe matched all 18 existing scores from one
completed group exactly; no scientific calculation was performed by that probe.
Mock native outputs do not validate docking accuracy.

**Operational result:** paused only the old local loop/supervisor while retaining
submitted jobs, and backed up SQLite plus native records under
`output/.previous/iter10-timeout-recovery-1794111219524642092/`. Recovered the
five already force-stopped iter10 groups without resubmission: JobServer had
no downloadable pose outputs, so no timeout energies could be recovered and
none were fabricated. Their collection attempts were acknowledged. Retained
all 14 previously stored scores; a remaining normally completed group supplied
18 more, leaving 32 scored compounds. Resumed a single iter10 supervisor with
its log in that archive directory; it advanced to Amber for those 32 compounds.
Existing native JobIds and all prior scientific scores were preserved.


## Collect native Python cache during final MD cleanup (2026-11-08)

**Observed bug:** after iter09 committed all 24 ensembles, final run cleanup
rejected a normal `__pycache__/native.cpython-311.pyc` created when the MD
admission adapter imported the frozen helper. The whole-run allowlist omitted
this interpreter-generated directory, so the cleanup completion gate remained
pending despite all scores being durable.

**Repair:** accept a run-owned `__pycache__` directory containing only regular
`native.cpython-<version>[.opt-1|.opt-2].pyc` files. Include these in the existing
checksum-verified run archive before removal. Continue rejecting unknown cache
names, nested directories, cache-as-file and symlinks; retain all selection,
receipt, native-terminal, archive-change and NFS lock-order checks. No jobs,
scientific settings or score records are reset or recomputed.

**Verification/outcome:** 207 cleanup/MD/retry/reference tests passed, including
normal/optimized bytecode collection and rejection of foreign or symlinked
cache entries. Compileall, package/CLI imports and diff checks passed. The
existing supervisor recovered automatically: iter09 run cleanup was acknowledged
in SQLite, remote run and tombstone are absent, and native bytecode is retained
in `09-md_gbsa/remote-cleanup/run-evidence.tar`. All 24 scores/stds/snapshot
counts match the pre-fix snapshot exactly; MD completion now returns clear.
No new scientific calculation or accuracy validation was performed.


## Release NFS controller files before recursive cleanup (2026-11-08)

**Observed bug:** iter09 MD result collection stopped at remote cleanup with
`OSError: [Errno 39] Directory not empty: replica01`. The adapter removed a
compound tree while its own controller.lock descriptor was still open. On NFS
the unlink created a temporary .nfs file, preventing directory removal until
the adapter exited. The complete-run cleanup held cleanup-run.lock similarly.

**Repair:** split retirement from recursive deletion. Persist the exact cleanup
receipt and atomically rename the owned tree to its tombstone while holding
controller locks; close every lock through ExitStack, then recursively remove
the retired tree. Apply this ordering to both compound and complete MD runs.
Replay still drains an existing tombstone from its durable receipt. Preserve
all score/archive/native identity checks, symlink isolation and cleanup gates;
do not suppress ENOTEMPTY or discard a pending cleanup acknowledgment. No
scientific helper, protocol, JobId, score or active MD job is reset.

**Verification/outcome:** 201 cleanup/MD/retry/reference regressions passed.
New tests prove locks are held during retirement and released during removal.
A tiny disposable folder on the actual Slurm NFS share reproduced errno 39
and an open-file .nfs entry; the corrected rename/close/delete sequence and
its replay succeeded there. These probes contained only dummy lock files and
were removed. Compileall, package/CLI imports and diff checks passed.
The existing supervisor recovered automatically: iter09 remote cleanup pending
count and remaining compound tombstones both reached zero. Its 12 already
committed scores/stds/snapshot counts remained exact. Other MD work continued;
no new scientific calculation or binding-accuracy validation was performed.


## Put new Slurm GBSA work under project output (2026-11-08)

**Confirmed user request:** stop creating Amber Slurm and MD-GBSA work roots
directly under the Slurm user's home; create them below the project's `output`
and delete collected GBSA working trees after calculations finish.

**Implementation:** new default Amber Slurm work is
`<out-dir>/graft-amber-slurm-runs/run-<uuid>` and new MD work is
`<out-dir>/graft-md-gbsa-runs/<uuid>`. Resolve the project's local `out-dir`
relative to its TOML, independent of invocation directory, then use its absolute
shared-filesystem path on Slurm. Pass the TOML base into MD settings validation.
Explicit absolute remote-work-dir overrides remain remote, with no client-side
normalization. Prime shared-compute paths and scientific settings remain exact.

Saved MD selections retain their frozen roots. Saved Amber SSH, single/array
and legacy shard work continues using its saved directory when only the new
work-directory setting changes; all other saved host/environment/protocol/CPU
checks remain enforced. Never move a live run, edit its JobId or resubmit work
to apply a new default. The existing post-commit cleanup removes successful
owned run trees in the new output location, retaining the project DB, final
results, logs/archives and small restart receipts. Active/failed/uncertain work
is retained. Shared parent containers remain under output. No historical home
folder sweep or live job relocation is authorized by a default-path change.


**Verification:** 515 affected configuration, Amber recovery, MD selection
and post-commit cleanup regressions passed. Full suite: 2,097 passed, seven
skipped and the previously documented unrelated real-fragment collision test
failure in `tests/test_combichem_3d.py`. Tests cover TOML-relative/absolute output,
invocation-directory independence, target isolation, explicit remote overrides,
saved SSH/Slurm single/array/shard paths and frozen MD roots. Temporary output
trees verify successful run deletion while preserving final scores and neighbors.
Editable installation, compileall, package/CLI imports and diff checks passed.

The current EGFR TOML resolves both defaults under
`examples/egfr-crem-pipeline/output`; read-only SSH confirmed that Slurm sees the
same writable output path. No production database, saved JobId, active run path
or historical home directory was moved/deleted, and no scientific job was
submitted. Native calculation accuracy/destructive remote cleanup was not
validated by these checks.


## Remove fully collected calculation run directories (2026-11-08)

**Confirmed user request:** automatically remove intermediate calculation
folders such as `graft-amber-slurm-runs` and `graft-md-gbsa-runs` after extracting
the results. Apply deletion to owned per-run trees after durable result
collection; preserve shared parent containers, project results and recovery
receipts. Failed, active or uncertain calculations retain their working files.

**Implementation:** retain the existing Amber Slurm/SSH post-commit full-run
cleanup and successful-compound pruning for partial runs, plus native Prime
shared-tree collection/cleanup. Extend MD cleanup from compound trajectories to
the entire UUID run, including helpers, inputs and control files, once every
selected score is finite and every individual remote/local collection is
acknowledged. This supersedes the earlier policy of retaining a successful MD
run's helper/input directory. Historical scores without individual cleanup
acknowledgments do not enroll old runs for automatic deletion.

Before deleting an MD run, archive its remaining files under the iteration's
`09-md_gbsa/remote-cleanup/run-evidence.tar`; verify transport checksum and that
the working files still match the archive. Require exact frozen selection,
compound cleanup receipts, terminal DONE native parents/children, no leftover
compound/foreign work and no symlinks. Save the run cleanup intent in SQLite
using an atomic recheck of all score/collection commits. Stage completion and
advancement wait for acknowledgment of an enrolled intent. A durable remote
receipt and tombstone rename recover interrupted removal or lost SSH replies
without resubmission. Existing scientific helpers/protocols remain immutable;
cleanup is an independent operational adapter. Unregister resolved remote
owners and finish the existing local Prime run cleanup afterward.


**Verification:** 455 affected Amber/MD/Prime/native-query regressions passed;
190 focused cleanup/MD/reference-extension tests passed after the final cleanup
acknowledgment ordering change. A broader suite run reported 2,084 passed, seven
skipped and the previously documented unrelated real-fragment collision test
failure in `tests/test_combichem_3d.py`. Tests use real temporary files/SQLite
and mocked native status/transport, covering uncommitted/partial results, live
children, neighbor/symlink isolation, changed archives, interrupted tombstones
and lost deletion replies. Editable installation, compileall, package/CLI
imports and diff checks passed. No production sweep, submitted-job cancellation
or remote destructive smoke test was performed. Existing on-disk scientific
helpers and live/uncertain work were preserved.


## Resume native recovery after removal of historical MD roots (2026-11-08)

**Observed failure:** iter09 supervision stopped at an already completed LigPrep
stage because the global native query invoked a removed historical MD
`native.py`. Both registered Slurm MD roots were absent; registrations and
remote suites remained valid. SQLite already had 13 Glide scores and 1,111
glide_running compounds. No LigPrep resubmission or compound reset was needed.

**Implementation repair:** for remote MD `jobs` inspection only, stream the
current standalone native query through the registered Suite's `run python3 -`
instead of loading a run-owned script. This reads native parents/children and
any surviving uncertain Prime journals; it creates no run directory, launches no
scientific job and does not edit frozen helpers or the remote registry. Native
lookup/SSH failures still block submission. Local Prime retains its existing
legacy JobControl adapter and journal checks. Scientific actions still invoke
their original frozen helper. Also scope a stage's live-job completion check to
its own stage directory: a live Glide job must not prevent a restarted supervisor
from passing completed LigPrep and reaching the Glide recovery worker. Saved
launch intents/queues remain checked; cross-project submission exclusion remains.

**Verification/outcome:** 255 remote-query, submission-fence, MD, legacy Prime,
sequential-supervision, output-path and Glide-recovery regressions passed. Tests
cover missing roots, live children, surviving uncertain journals, fail-closed
queries and completed-LigPrep/live-Glide restart. Compileall, imports and diff
checks passed. Real read-only queries through the registered suites succeeded;
Glide remained visible and LigPrep completion returned clear. Gracefully
interrupted only the local supervisor; the user's existing retry loop started
a new supervisor and iter09 Glide worker. Existing native jobs, DB states, scores,
registrations and files were retained. Native scoring completion is not claimed.


## Explicit deleted iter09 regeneration (2026-11-08)

**Observed evidence and confirmed user request:** current EGFR `output` lost all
1,127 iter09 compound rows and its directory while frozen CReM/priority/pose
metadata remained. The population guard correctly blocked restart. The user
requested regeneration and explicitly authorized stopping remaining iter09 Glide
jobs. Native inspection found two live parents and their remaining children.

**Operational recovery:** verified native `jsc stop` options, stopped only the
two iter09 parents, confirmed both parents and all 100 children terminal, and
downloaded available outputs into
`output/.previous/iter09-user-deleted-1794099988880631867/`. Under driver/all-stage
locks, backed up SQLite/WAL, tested the existing explicit deleted-CReM reset on
an isolated copy, then removed only orphan iter09 metadata, including its priority
marker. The full population guard remains unchanged. Iter0–8 compound checksum
was unchanged before/after reset and regeneration; integrity/FK checks passed.

Ran the independent generation worker from the same eight iter8 MD-ranked
parents: 1,925 attempts, 1,127 unique accepted structures, stop=exhausted, saved
CReM state=done. This exhausted the available search below target-count=10,000;
no target was changed or population completion fabricated. Independent druglike
assessment admitted all 1,127 with processing priorities. Driver selection now
returns 9 and LigPrep readiness is clear. No new LigPrep/Glide job was submitted.

**Verification:** 93 CReM/workspace/priority regressions passed, including backup
preservation and removal of the priority marker during explicit deleted-iteration
reset. Compileall, imports and diff checks passed. Real generation completed;
this is not validation of binding affinity or subsequent docking/GBSA results.


## Drug likeness as processing priority (2026-11-08, latest requirement)

**Confirmed user request:** use drug likeness to judge priority instead of
filtering compounds. This supersedes the RO5<=1 gate, half-population QED cutoff
and optional SA fraction for newly assessed raw-generation iterations.

**Implementation choice:** assess the full frozen population; admit every
molecule and order preparation by RO5 violation count ascending, QED descending,
SA ascending and compound ID ascending. Glide reference groups enter the existing
parallel scheduler in the order of their best pending molecule, retaining group
membership, native batching/recovery and immediate result persistence. This is
submission/input ordering, not a guarantee of native completion order.
Drug likeness does not replace Glide/GBSA top-N ranking or MD-ranked parents.
`sa-accepted-ratio` remains a legacy compatibility option, ignored by priority
assessment. Descriptor calculation failures still block admission.

Persist an iteration priority marker alongside the existing complete population
assessment; all members have passed=1 and no rejection reason. Reports append a
priority column. Saved historical filters and legacy workspaces remain frozen.
Explicit conversion of an entirely unstarted latest raw iteration requires caller-
held driver/all-stage locks, a SQLite backup and no saved external jobs. In one
transaction archive the previous selection, restore only druglike_rejected rows
to generated, and admit the full population. Refuse failures, results, downstream
selections and later saved work; never reset scientific work or mutate older
iterations. Normal restart does not automatically reopen historical rejections.


**Verification:** 183 affected priority, concurrency, restart, workspace, CReM,
SA and Glide regressions passed after the final changes. A broader suite run
reported 2,066 passed, seven skipped and the previously documented unrelated
`test_combichem_3d.py::test_real_probes_pass_but_actual_fragment_combination_collides_with_itself`
failure. Editable installation, compileall, package/CLI imports and diff checks
passed. These tests do not validate native scientific calculations.

**Operational application:** the current EGFR pipeline TOML points to `output`,
whose latest iter09 has 1,127 compounds; the earlier inspected `output-00` has
140 and remains untouched. Held driver/all-stage locks, verified no downstream
files, backed up SQLite/WAL and the old report under
`output/.previous/iter09-druglike-priority-1794098463403319068/`, and first tested
the conversion on an isolated DB copy. Converted only current iter09's 1,127
rejections to generated, archived old decisions/timing in SQLite and regenerated
the report with priority. Earlier compound rows matched their pre-conversion
checksum; integrity/foreign-key checks passed and LigPrep readiness is clear.
No external calculation was launched.


## Automatic cleanup after committed Amber / MD-GBSA results (2026-11-07)

**Confirmed user request:** automatically remove used Amber work and MD
trajectories after GBSA scoring finishes. This supersedes the earlier retention
policy for successfully scored work only; failed/active/uncertain work remains.

**Implementation:** independent workers collect results before deletion. Amber
requires committed matching finite scores, archived calculation logs, immutable
input identity, terminal Slurm parent/tasks where applicable, and released
inherited task locks. Fully successful runs are removed; partial runs remove only
successful task scratch/ligand trees while retaining failure inputs and completion
markers required by explicit retry. Keep the active local manifest until cleanup
is acknowledged. Durable per-run intents/receipts and tombstone renames recover
lost SSH replies or interrupted removal without relaunching scientific jobs.

MD records pending remote cleanup in SQLite in the score transaction when native
MD evidence is available. Completion/next-iteration gates wait for acknowledgment.
After local Prime collection/cleanup, archive MD inputs, frame metadata, logs,
native journals and final system coordinates under `09-md_gbsa/remote-cleanup/`;
verify the archive checksum before removing the owned remote compound tree,
including its trajectories/checkpoints. Verify the original native parent and
children are DONE and controller locks are released. Keep run-level MD selection,
helpers and small cleanup receipts; failed compound trajectories are retained.
Existing historical scores are not retroactively enrolled or recomputed. No
protocol, frame selection, score, JobId or scientific retry policy is changed.

**Verification:** 721 relevant workflow/DB/cleanup regressions passed (temporary
SQLite/files with mocked native status/transport), including active/unknown job
refusal, partial failure preservation, neighbor/symlink isolation, archive checksum
checks, commit-before-delete ordering, interrupted deletion and lost-reply
recovery. Compileall, package/CLI imports and diff checks passed. No real scientific
accuracy or remote destructive smoke test is claimed.

## Project-specific submission client override (2026-11-06)

**Confirmed user request:** explicitly use a compatible 2026-1 submission client
for the EGFR CReM pipeline after LigPrep was blocked by Slurm JobServer API
1.19.4 versus the local default client's 1.21.2.

**Implementation:** optional top-level `schrodinger` selects the project's local
submission installation; relative values resolve against the TOML directory.
Explicit caller/CLI override takes precedence, followed by TOML, then the existing
SCHRODINGER environment/default fallback. Reject empty/non-string values. Set
examples/egfr-crem-pipeline/egfr.toml to `/share/opt/schrodinger/2026-1`, which is
also accessible locally. This project-specific request supersedes the default
alias preference only for its submission client. Keep remote MD and local Prime
installations, frozen settings, scientific parameters and saved jobs unchanged.

**Verification:** 265 configuration, scaffold, driver and submission-guard tests
passed; compileall, package/CLI imports and diff checks passed. Read-only native
preflights passed for LigPrep and Glide with matching API 1.19.4. The existing
supervisor independently read the updated TOML and submitted iteration 1's 573
LigPrep compounds with JobId faa5b904-d9d4-11f1-8da5-ece7a713a41c. Submission is
not evidence of scientific completion; no server upgrade or database reset was
performed.

## Use default aliases for 2026-1/2026-3 execution paths (2026-11-06)

**Confirmed user request:** replace Schrödinger 2026-1 and 2026-3 execution paths
in source and TOML files with `default`. This supersedes the earlier 2026-3 pin
for configuration of new work; it does not reinterpret historical run evidence.

**Implementation:** use `/home1/schrodinger/default` for the shared local stage
and 3D input-extraction defaults, and `/share/opt/schrodinger/default` for remote
MD. Update the EGFR CReM pipeline and both version-pinned EGFR combichem TOMLs,
plus the 3D settings example's local override comment. Retain CLI/environment
precedence, explicit alternative overrides, local path normalization and remote
path preservation. Tests use named synthetic saved installations to continue
checking frozen-selection preservation and explicit changed-installation recovery.
Preserve unrelated installation versions, scientific options and the 2026-3
LigPrep option warning; no external options are changed.

**Verification:** 430 configuration, MD, 3D and integrated CReM regressions passed,
with the previously documented real-fragment collision assertion explicitly
excluded. All 15 tracked TOMLs parse; no requested version-pinned executable
paths remain in production source or tracked TOMLs. Compileall, package/CLI
imports and diff checks passed. No production DB, saved JobId, frozen remote
settings/helper or machine-level default symlink was changed, and no native job
was launched. These alias edits do not establish that the supervisor startup
failure is fixed; saved runs still require their explicit recovery procedure.

## Block iteration advancement when required MD has no finite scores (2026-11-06)

**Observed user report:** iteration 1 began while SQLite had no reference
MD-GBSA values. Read-only inspection found 24 reference MD failures, all
JOB_SUPERVISOR_NOT_STARTED, with exhausted automatic retries and zero finite
scores. No calculated ensemble awaited DB import. All failed native attempts
were correctly considered resolved, but that status incorrectly admitted growth.
The user clarified that the score gate must follow the TOML MD enable option;
a saved historical selection alone does not make finite scores mandatory.

**Implementation repair / minimum eligibility choice:** preserve the existing
MD completion API's distinction between pending work and resolved terminal
failures. Separately require at least one finite MD score before reference or
later-iteration advancement only when TOML `md-gbsa=true`.
This minimum prevents empty-score advancement; it does not require every selected
MD to succeed or change elite-count/ranking/training gates. Pending replicas and
cleanup still block even when one score exists. With `md-gbsa=false`, missing
scores add no advancement gate, even for resolved historical selections. Saved
pending jobs, retries and cleanup still require recovery regardless of the toggle.

The driver selects the blocked preceding iteration rather than a new one. After
an enabled MD worker resolves all failures without a usable score, pause supervision once
with an explicit advancement blocker, without exporting FEP, publishing stage
completion or granting new retries. The independent CReM worker applies the same
option-controlled score gate before native input preparation. CReM's separate
MD-ranked parent/provenance rule remains unchanged, with no score fallback.
Keep completed/frozen generated populations and all scores/JobIds unchanged;
never fabricate scores, substitute Prime/Glide parents or reset failed jobs.

**Verification:** 230 MD/CReM/retry/driver/logging/progress regressions passed.
New tests cover zero-score failures at iterations 0/1, partial success, one-call
supervisor pause, enabled/disabled MD with resolved saved selections, disabled
MD with pending saved work and early standalone CReM admission checks.
Compileall, package/CLI imports and diff checks passed. The user's retry loop and
local supervisor were stopped gracefully. Read-only inspection of the actual DB
now selects iteration 0 and blocks bootstrap generation, retaining the already
created iteration-1 population. Native infrastructure failure remains unresolved;
no scientific calculation, score import, DB reset or new submission was performed.
A subsequent read-only disabled-option probe encountered an independent frozen
iter1 population mismatch (expected 1146, actual 0). That corruption guard remains
intact; no deletion reconciliation was performed as part of the option correction.

## Explicit restart of unstarted MDs under a pinned installation (2026-11-06)

**Observed continuation and authorized intent:** after requesting an explicit
2026-3 MD path, the user still encountered iter3's missing-parent failure because
iter2's 24 terminal startup failures retained the old frozen environment and had
consumed their automatic retries. Recover only that failed upstream MD work;
preserve iteration 0/1, all prior scores, compound identities and parent rules.

**Implementation:** add a caller-locked, explicit `restart_unstarted_md_selection`
DB operation. Require the exact saved selection, latest iteration with no later
frozen CReM generation, all selected compounds failed/unscored with no result,
and one verified FAILED/JOB_SUPERVISOR_NOT_STARTED native parent per replica,
without a timeStarted or children. Block pending retries, active/uncertain jobs,
started MDs and changed science. Only the execution suite and fresh remote/local
run/helper paths may change; source/hash, protocol, seeds, native helper hashes,
resource limits, local Prime installation and selected order remain fixed.

Back up committed SQLite/WAL, preserve the old selection and native evidence in
md_startup_restart_history, archive local progress, and retain old remote journals
and jobs. Claim the same IDs as MD-running using the fresh frozen settings.
Keep consumed automatic retry tokens unchanged: this is one explicit new attempt,
not a replenished automatic budget. Reopen completion timing and mark FEP for
refresh after the real MD stage completes. Normal polling never retargets a saved
run or invokes this operation. Do not bypass the finite-MD parent gate.

**Verification:** 324 configuration, MD, retry, admission, local Prime and pool
regressions passed. Tests cover backup/selection/ranking preservation, retained
retry tokens and refusal of live/started/unproven work, changed protocols, scored
compounds and pending retries. An isolated production-DB copy passed the recovery
checks before the actual operation. Compileall, imports and diff checks passed.
These checks do not validate native MD completion or binding accuracy.

**Operational outcome:** verified all 24 old native parents against their remote
journals, checked the 2026-3 environment, held driver/all-stage locks, archived
SQLite and local MD state under output/.previous/iter02-md-startup-restart-1793943423275847029/,
and retargeted exactly those 24 IDs to a fresh 2026-3 run. Other compound rows
were unchanged. A single iteration-2 driver was started, then stopped gracefully
when fresh native queries showed the same startup failure. Fourteen new parents
were FAILED/JOB_SUPERVISOR_NOT_STARTED with actual jobSchrodinger=2026-3; ten
were not submitted. No native jobs were canceled or scientific failures hidden.
The initial md-running reports were submission-time snapshots, not proof of MD
startup or completion. Official `jsc admin test-queue slurm-gpu` without --submit
also failed to resolve runtime installation for the server's default launch
path. Source/TOML pinning is in place, but supervisor/queue environment diagnosis
remains unresolved; no further production retry was performed. Preserve all
journals and resume only after addressing the native startup problem.

## Pin new MD execution to Schrödinger 2026-3 (2026-11-06)

**Confirmed user request:** use an explicit 2026-3 execution installation in the
source/TOML instead of the mutable `/share/opt/schrodinger/default` path.

**Implementation:** change the optional `md-gbsa-schrodinger` default in config.py
to `/share/opt/schrodinger/2026-3`, and set the same explicit key in the EGFR CReM
pipeline TOML. This supersedes the earlier default-symlink choice for new runs.
Preserve explicit alternative TOML values as remote paths; do not resolve them on
the client. Leave local Prime installation settings and scientific parameters
unchanged. Existing SQLite-frozen MD selections, helpers, JobIds and retry budgets
retain their saved environment. Configuration changes alone do not retarget or
restart an already failed/uncertain MD run; that requires explicit reconciliation.

**Evidence limits:** the observed iter2 failures were all
JOB_SUPERVISOR_NOT_STARTED. JobServer was 2026-3 and the default path selected
2026-1; this difference alone does not prove the cause. A newer JobServer can
support an older Suite. Pinning removes ambiguity from future execution paths,
without establishing that native MD startup or calculations will succeed.

**Verification:** 225 configuration/MD regressions passed, including explicit
remote overrides and retention of frozen old settings. Compileall, package/CLI
imports and diff checks passed. Read-only checks found executable 2026-3 run,
multisim and supervisor tools on slurm/gpu56, with API v1.21.2; no job was submitted
or retried. Production SQLite and existing remote scientific helpers were untouched.

## Explicit recovery after deletion of all generated iterations (2026-11-06)

**Observed report and user confirmation:** after the prior iter04-only repair,
the user deleted all generated compound rows and iter01–iter04 directories.
Reference iteration 0 retained 24 fully scored compounds, but frozen populations,
selection records and 72 completed generated-compound MD results remained orphaned.
A local 100-run loop repeatedly retried generation. Its loop/supervisor were
stopped gracefully without canceling native jobs. Remaining iter04 Glide parents
and children became terminal during inspection; local and registered remote
native-job queries then reported no active work.

**Explicit recovery implementation:** `reset_deleted_crem_iterations` handles only
user-directed recovery of an entirely deleted generated population, under caller-
held driver/all-stage locks and verified terminal native/remote work. Require
retained references, no generated compounds, an exact explicitly named set of
completed positive CReM plans, full pose membership and consistent druglike
ownership. Any selected MD identity must have a finite saved matching result;
missing/uncertain ensembles block recovery. Unnamed later metadata, references to
deleted IDs and unidentified orphan records block or roll back the transaction.
Back up SQLite including committed WAL, then remove only generated-iteration
metadata and owned orphan records. Preserve every reference record and the ID
sequence. The automatic deletion guards and single-iteration reset remain intact.

**Operational verification:** first verified on an isolated copy, then backed up
and reconciled the project under all locks. The backup retains populations of
1090/1783/83/3150 and all 72 generated MD results. Reference compound rows,
iteration-0 metadata, its 24 MD results and scientific files were unchanged.
Archived native status, configuration, log and stale distribution reports under
output/.previous/iterations01-04-user-deleted-1793933228058394462/.
Foreign-key/integrity checks passed and read-only driver selection returned 1.
No new calculation was started and no TOML setting was changed by the repair.

**Verification:** 182 CReM, MD and workspace regressions passed, including backup
preservation of completed MD, multiple deleted iterations, unresolved MD refusal,
ownership mismatch and rollback for unknown orphans. Compileall, package/CLI
imports and diff checks passed; the full suite was not rerun. These tests establish
recovery/state behavior, not scientific accuracy.

## Explicit reconciliation of a user-deleted CReM iteration (2026-11-06)

**Observed report and user confirmation:** the user deleted the iter04 folder and
compound rows. SQLite retained a completed 36-member CReM population and orphaned
pose/druglike records. The normal frozen-population guard correctly stopped.
Remote Amber array 188500 still owned the deleted identities; no reset was
permitted while it was active. Read-only status and task-lock checks subsequently
confirmed all 18 tasks terminal, with 18 saved results.

**Implementation repair:** retain automatic CReM deletion guards. Extend the
existing DB reset helper with explicit `allow_deleted_crem=True`, solely for
user-directed reconciliation after stage/driver locks, native job checks and
archives. Require zero remaining compounds, a completed positive frozen count,
exact retained provenance membership, consistent selection ownership, no later
saved generation/ranking work and no durable MD selection. Back up committed
SQLite/WAL before removing orphaned CReM pose/plan and existing reset-scope
selection/scaffold/workspace records. Preserve previous compounds and native
results in backups; never cancel jobs, silently reset frozen work, or recover
from ID-range guesses. Normal execution never enables the explicit option.
Include iteration and expected/actual counts in mismatch diagnostics.

**Verification and operational result:** 174 CReM/MD/workspace regressions passed,
including explicit-reset backup, prior-result preservation and rejection of
nonempty, incomplete-provenance, MD-owned and later-plan cases. Compileall,
package/CLI imports and diff checks passed. After array 188500 was terminal,
reconciliation held the driver and all stage locks, archived the full remote
Amber run, 18 results and SQLite backups under output/.previous/, and removed
only orphaned iter04 metadata. All 2,980 remaining compound rows were unchanged;
foreign-key/integrity checks passed and read-only driver selection returned 4.
No calculation was started or canceled, and the project TOML was not changed.

## Optional fixed-receptor repulsion during 3D optimization (2026-11-06)

**Confirmed user request:** account for the receptor during energy optimization
so that generated poses can avoid steric collisions.

**Implementation choice:** add opt-in `[combichem-3d].receptor-repulsion-strength`
(default 0.0; finite nonnegative). Positive values minimize ligand MMFF/UFF plus
`k/2 * sum(max(0, R_lig + R_rec - distance)^2)` with SciPy L-BFGS-B and analytic
gradients. The receptor is fixed and uses the final bump checker's atom policy;
all vdW overlap contributes, while the independent final overlap tolerance and
all existing geometry/stereo/internal-clash gates remain unchanged. Neighbours
are recalculated every evaluation. Hard-fixed core atoms are excluded from
optimization variables; restrained cores retain their force-field constraints.
Apply to methyl probes and products. Preserve ligand-only energy reporting and
record the total objective, penalty, strength and convergence separately. Keep
iteration-limit evidence and unresolved numerical failures. Freeze the strength,
implementation and SciPy version under existing restart checks. Never reset,
extend or relabel completed/frozen populations to apply the new protocol.

**Evidence limits:** this is a steric rescue term, without receptor relaxation,
electrostatics, attraction, solvent or directional H-bond/metal terms. It is not
an affinity calculation. A trial strength of 100.0 and 250 iterations are
implementation experiment values, not calibrated or user-required defaults.
Real RDKit synthetic tests check gradients, clash rescue, fixed coordinates,
MMFF/UFF support and final rejection of immovable clashes. A read-only sample
of 12 evenly spaced iter3 rejected attempts, retaining each seed and candidate,
passed 0/12 at original ligand-only 50 iterations, 3/12 at ligand-only 250 and
12/12 at receptor-aware 250 (strength 100). This small selected sample does not
establish whole-population rescue, binding accuracy or production throughput.
No external programs, production DB writes or job submissions were used.

**Verification:** 397 related configuration, 3D, CReM and pipeline regressions
passed; the previously documented real-fragment collision assertion was explicitly
excluded. Editable installation, compileall, package/CLI imports and diff checks
passed. The full suite was not rerun. The EGFR TOML was not changed by this work.

## Reject standalone growth for scored CReM pipeline TOMLs (2026-11-05)

**Observed user report:** after reference scoring, logs showed repeated CReM
cycles without docking/GBSA. Read-only inspection found only 24 scored iteration-0
references in the main project DB; generated molecules were in a separate
standalone `output/combichem-3d` DB with no scoring results. The traceback and log
paths identified the standalone `graft combichem-3d` entrypoint, not the pipeline
Generate worker under `iterNN/02-generate/crem/`.

**Implementation repair:** refuse a non-export standalone invocation when the
TOML has top-level `generation-method="crem"`. Explain that standalone growth
has no scoring stages and print the corresponding `graft run` command. Check
before configuration/preflight, SSH dispatch, locking, output reset or calculation.
Keep `--export-only` available to recover saved standalone results and leave
legacy standalone TOMLs and the normal integrated pipeline unchanged. Preserve
both DBs, reference scores, jobs and all existing growth outputs. Do not relabel
standalone internal cycles as scored GRAFT iterations or import them implicitly.
Resume via the normal driver, which retains reference recovery/readiness checks.

**Verification:** 53 integrated/standalone CReM regressions passed, including
rejection through both CLI entrypoints at normal/debug/trace verbosity before
configuration or mutation, export-only preservation, and the existing integrated
scoring/generation tests. Compileall, package/CLI imports and diff checks pass.
Live project inspection was read-only; no production results were reset, imported,
recomputed or submitted during this repair.

## CReM generation in the scored GRAFT pipeline (2026-11-05)

**Confirmed user request and interview decisions:** replace REINVENT generation
with CReM as an opt-in pipeline backend. Keep iteration 0 exactly as before.
Start iteration 1 from the extracted reference-mcs frame, use grow-only fragment
addition, retain methyl-probe and fixed-frame 3D clash gates, and remove separate
CReM cycle progression. Each GRAFT iteration performs one expansion before the
existing Drug likeness -> LigPrep -> constrained Glide -> Amber -> Prime ->
MD-GBSA stages. Keep position-wise candidate caps and fragment sizes. Measure
the generation target after validity/novelty/3D admission but before drug
likeness; if the available candidate pools exhaust below target, continue with
the actual population. Use `elite-count` for subsequent parent selection and
retain the configured downstream filtering/calculation policies.

**Implementation choices:** top-level `generation-method="crem"`; the existing
`[combichem-3d]` table supplies the library/probe/search settings, but must omit
internal iteration, elite, output and stopping settings. Keep the initial frame
and docking core fixed. Select up to top-level `elite-count` finite, completed
MD-GBSA-ranked parents from exactly N-1; no QED/Prime/Glide fallback or TL. If
fewer finite parents are available, use those; zero finite parents stop explicitly.
Growth uses the saved fixed-frame CReM pose/UID/branch history of the selected
identity, not a guessed atom mapping from a subsequently protonated/docked/MD
structure. Existing scored stages still retain the lowest Glide score and its
corresponding pose under their original CMPID and recovery policies.

The Generate worker owns a durable local task DB inside its iteration's
`02-generate/crem/` folder. It seeds only N-1 parents and runs exactly one expansion
numbered N; this is calculation task coordination, not an additional scientific
cycle or a second ranked-parent loop. The driver continues supervising one GRAFT
iteration with independent sequential stage subprocesses. The main project DB
freezes settings/parents and atomically imports novel generated identities,
fixed-frame pose/provenance and an explicit actual-population completion marker.
Only that marker admits a below-target population to existing downstream gates.
Incomplete generation, failed workers, pending journals and time limits do not
establish completion. Known project identities are excluded from the generator's
target count. A zero-candidate exhausted iteration terminates the search without
launching empty scientific stages. Frozen populations may not be deleted/reset
or extended on resume. Missing selected-parent provenance stops, without refill.

This backend does not call the standalone CReM CLI or its output-reset function.
Use a new project output; do not convert/reset existing standalone runs, production
DBs or submitted jobs. Keep standalone CReM and legacy REINVENT/combichem behavior.
The separate EGFR pipeline example retains Glide top 500 for Amber, Amber top
100 for Prime, Prime top 24 for 5-ns MD with 20 snapshots, and explicit existing
optional FEP export settings. Actual selection/routing and reference policies
remain in the existing stage implementations; no external commands are invented.

**Verification:** editable installation with the CReM extra succeeded. The final
full-suite regression run passed 1,973 tests with seven skips and the previously
documented real-fragment collision assertion explicitly deselected. An earlier
unfiltered run reproduced that known assertion; new configuration compatibility
failures found during development were fixed and retested. Eighteen dedicated
pipeline tests cover one-step growth, raw-target capping, exhaustion, frozen MD
parent order, coordinates/provenance, drug-likeness/score gates, import rollback,
worker failures, cached-work recovery, changed-settings rejection, zero-candidate
termination and unchanged reference stages. Compileall, imports, CLI help and diff
checks pass. Production TOMLs, databases and submitted jobs were not modified.

**Evidence limits:** synthetic RDKit/CReM integration and mocked scoring tests
validate graph preservation, stage gates, ranking, target exhaustion, restart and
transaction behavior. They do not validate EGFR affinity, native docking/GBSA/MD
calculations or production throughput. Verification uses isolated temporary projects.

## Progress polling messages only in verbose logging (2026-11-05)

**Confirmed user request:** log periodic `progress iteration=... attempted=...`
messages at DEBUG, visible with `--debug`, `--trace` or the corresponding
configured log level. Keep polling, SQLite state and iteration summaries unchanged.

## Batched CReM probe and result persistence (2026-11-05)

**Confirmed user request:** keep worker results in memory temporarily and write
results/probe records to SQLite in groups, retaining short DB claim/completion
operations and restart recovery.

**Implementation choice:** CReM defaults are `batch-size=64`,
`result-buffer-size=64` and `result-buffer-seconds=5.0`; explicit TOML values
remain authoritative and legacy fragment defaults are unchanged. Probe updates
use the same bounded count/time policy, flushing on parent-plan completion or
exit. The interval is checked between completed updates, never by interrupting
a scientific calculation. Journal every completed probe decision before CReM
generation and every completed result before buffering; keep per-record fsync.
Bulk probe commits retain decision history and idempotently replay after a
crash between commit and journal deletion. A separate recovery worker imports
both probe and result journals under the stage lock before claims resume.
Only a fully persisted parent plan becomes ready for allocation. Keep SQLite
WAL/busy timeout/foreign keys, atomic claims, cycle barriers, scientific gates,
selection and existing saved results intact. Do not reset or restart live runs.
Progress reflects committed work and may lag buffered calculations. These
changes reduce transaction frequency; production throughput is not benchmarked.

**Verification:** 544 related combichem/configuration regressions passed, with
the previously documented real-fragment collision assertion explicitly
excluded. Added coverage checks grouped probe commits, decision-history replay,
worker termination, failed commits/transaction rollback, partial/corrupt journals,
recovery before claims, count/time/exit flushing, CReM pool reuse and explicit
configuration overrides. Compileall, package/CLI imports and diff checks passed.
These tests do not validate production receptor accuracy or performance. Existing
scientific projects and running jobs were not changed or restarted.

## CReM parent diagnostics only in verbose logging (2026-11-05)

**Confirmed user request:** suppress the repetitive `CReM parent_pose=...`
planning messages at normal verbosity. Log these messages at DEBUG, visible
with `--debug`, `--trace` or the corresponding configured log level. Keep
scientific processing, persistence and other log messages unchanged.

## Per-cycle CReM SMILES and SDF exports (2026-11-05)

**Confirmed user request:** save passing compounds separately for each cycle,
in both SMI and SDF format.

**Implementation choice:** publish `cycle01.smi`, `cycle01.sdf`, etc. in the
configured output directory after each cycle's workers finish and during final,
partial and export-only exports. SMI contains one `SMILES<TAB>cycle_name` row per
passing generated identity within that cycle. SDF preserves all passing generated
poses, their coordinates, cycle names, CMPID, lineage and atom-cycle metadata.
Exclude input frames and output-filter failures; keep repeated identities in
separate cycles. Empty exported cycles have empty files. Replace each file
atomically after staging; retain existing aggregate exports. Exporting never
resets calculations or modifies saved scientific results. Regression tests check
export grouping and metadata, not scientific accuracy.

**Verification:** 243 related regressions passed, with the previously documented
real-fragment collision assertion deselected. Compileall, package/CLI imports
and diff checks passed. Export tests cover cycle grouping, repeated identities,
multiple poses, 3D and atom metadata, filtered/input exclusion, empty replacement,
repeatable exports and unchanged saved compound/pose records. Existing active
supervisors retain their loaded code; do not restart/reset them to load this change.


## Cycle names and final SMILES export for CReM (2026-11-05)

**Confirmed user request:** display passing compounds by cycle as `01_0001`,
`01_0002`, `02_0001`, etc., and save their SMILES to a file at the end.

**Implementation choice:** assign export/display labels to distinct generated,
output-passing identities within each cycle, in ascending SQLite compound ID
order. Start numbering at one per cycle; multiple poses share a cycle name.
A repeated identity in another cycle gets a name for that cycle. Keep internal
CMPID names/IDs, parent links, claims, provenance and scientific results intact.
CReM RESULT/parent previews and iteration inventories expose the display name.
At final/partial/export-only export, atomically publish `compounds.smi` as
`SMILES<TAB>cycle_name`, one row per passing cycle/identity. CSV remains globally
deduplicated: `name` is the first passing cycle label and `cmpid` retains CMPID.
Passing SDF titles use cycle names with `cmpid`/`display_name` properties; preserve
all poses. Histories include the display name. Legacy fragment exports retain
their CMPID naming. Export-only must not delete or recalculate existing results.


**Verification:** 237 related regressions passed, with the previously documented
real-fragment collision assertion explicitly deselected. New coverage checks
multiple poses sharing a name, repeated identities across cycles, CSV/SDF/SMILES
mapping, excluded inputs/filter failures, empty output, repeatable exports and
unchanged scientific DB identities/history. Compileall, imports and diff checks
passed. Export-only updated the existing EGFR result artifacts without resetting
or recalculating compounds: 46 SMILES entries, distributed 13/22/10/1 across
cycles 1–4, now carry the requested cycle labels.


## CReM CLI starts fresh in existing output (2026-11-05)

**Confirmed user requirement:** if the existing CReM output folder exists, delete
its contents and run anew instead of failing on changed initial-frame settings.
This supersedes ordinary CReM CLI resume behavior in the earlier CReM section;
internal claim/journal recovery and legacy fragment-backend CLI behavior remain.

**Implementation:** after whole-run SSH dispatch, acquire the existing growth
stage lock before any deletion. Remove only the configured dedicated CReM output
contents, retaining the held lock inode to exclude concurrent old/new supervisors
and orphaned local fork workers. Clear DB/WAL, frame/native caches, journals,
logs and exports; no archive is created. `--export-only` never clears output.
Reject output containing configured input paths or unknown/unreadable saved DBs,
and retain saved remote-pool/Slurm evidence instead of resetting uncertain work.
Do not change receptor preparation, geometry, CReM chemistry, rankings, CPU
allocation or unrelated project output. Regression tests use isolated temporary
projects; no existing scientific project is deleted for verification.


**Verification:** 235 related regressions passed; the previously documented
real-fragment collision assertion was explicitly deselected. Coverage includes
changed-budget CLI relaunch, export-only retention, live-lock exclusion, stable
lock inode, input containment, symlink-target retention and saved remote-job
protection. Compileall, imports and diff checks passed. Cleanup tests only removed
isolated synthetic outputs; existing EGFR results were not removed during testing.


## Optional fixed-frame CReM growth (2026-11-05)

**Confirmed user requirements:** reimplement 3D growth using CReM with the supplied
`/home1/crem/database/chembl22_sa2_hac12.db`, existing project TOML inputs, local
multiprocessing and direct SSH execution. The input `reference-mcs` is the fixed
starting frame. **Historical requirement (superseded for CReM on 2026-11-09):**
`[*:N]` originally capped cumulative fragment additions. Current CReM limits
measure fragment connection depth as specified above; bare `[*]` is unlimited.
Preserve the rest of the frame against
substitution via CReM `protected_ids`. Before generation, methyl-probe all
H-bearing sites across the entire active branch and block sites without a passing
pose. A child adds exactly one fragment and consumes one count on only that root.
Keep the original frame coordinates fixed, relax sidechains, and check both
receptor and internal clashes. No elite-MCS update or new docking stage.
User accepted up to ten candidates per site, 5–10-heavy-atom fragments and up to
100 QED-ranked distinct previous-cycle parents as the starting policy.

**Implementation choices:** opt-in `[combichem-3d].generation-backend="crem"`,
`crem-db`, context radius 3 and minimum frequency 0. This selects `fixed-frame`;
legacy fragment/frontier/frame-cycle behavior remains separate. Extract the core
from the first compatible reference pose, removing its external decorations.
All passing single-branch intermediates are output candidates and eligible
parents. `[*:999]` is literal 999 for CReM; absent numbers use null/unlimited.
Every H-bearing heavy atom is one logical site with independent H-direction
starts; any passing direction admits it. CReM uses a selected `replace_ids` site,
all other heavy atoms protected and symmetry fixes enabled. Reconstruct each
CReM candidate with persistent UIDs and require identical isomeric SMILES before
joint constrained 3D search. Never retain methyl probes or bypass context matching.
Default finite search uses two starts, two torsion trials and 100 minimizer
iterations; iteration-limited poses still need all existing geometry/stereo gates.
CReM calls use one core, while SQLite-claim workers provide multiprocessing.
Freeze ranked parents transactionally only after all prior-cycle work finishes;
preserve saved selections, pools, cursors, journals and results on restart.
Fingerprint the immutable library main file and nonempty WAL, CReM version,
settings and implementation. Stream file hashes to bound RAM. Use fresh output
for the new protocol; never convert existing runs or reset their calculations.
Support whole-supervisor `execution-host` SSH forwarding on shared paths; reject
Slurm/distributed worker-host combinations for this backend. Retain legacy native
input extraction and independent existing Glide/GBSA workflows.

**Evidence limits:** regression and small synthetic RDKit/CReM runs verify graph,
provenance, state, coordinate and workflow behavior. They do not establish real
receptor accuracy, affinity or production-scale throughput. QED is not affinity;
the fixed-receptor radius-overlap filter is separate from ligand-only optimization.
See `docs/COMBICHEM_3D.md` and the CReM settings example for inputs and limitations.


**Verification:** 17 dedicated CReM tests pass, including real CReM-generated
synthetic DB chemistry, explicit protection, capped/unlimited branches, probe
rejections/unresolved evidence, atomic concurrent parent claims, fixed coordinates,
restart and library-change guards. The full suite (before two final test-only
additions) passed 1,935 tests with seven skips and the previously documented
real-fragment collision assertion failure in `tests/test_combichem_3d.py`.
Editable installation with the CReM extra, compileall, imports and diff checks pass.
A separate synthetic project using the supplied ChEMBL DB and requested frame
ran two CPU workers, resumed from two to six configured cycles and ended naturally
with 44 attempts / 43 unique passing molecules. Its distant single-Ne receptor
provides no EGFR validation or production throughput evidence. Production TOMLs,
databases, native jobs and scientific results were not edited or submitted.


## Amber progress messages only on change (2026-11-04)

**Confirmed user request:** suppress repeated Amber polling messages while the
compound count remains unchanged.

During supervision at normal log verbosity, show the initial Amber status and
print another pending line only when the remaining count or waiting reason
changes. Elapsed time alone does not trigger output. **Confirmed user update
(2026-12-05):** routine running-count lines use
`[driver  ] iteration N: amber-gbsa: K compounds running; YYYY-MM-DD HH:MM:SS KST.`
without `pending`, `still`, `elapsed=` or `current_time=`. Result commits use
`Amber <run_id>: DB updated=K;` without the redundant commit sentence. Persisted
timers, completion summaries, waiting/error diagnostics and polling remain intact.
Worker recovery banners are verbose-only for
saved supervised runs; the redundant remote-work-pending sentence is omitted
under supervision, while standalone worker diagnostics remain available. Keep
work-start signals, every scientific/status/collection poll, result persistence,
completion lines and nonzero worker failures unchanged. Pending comparison state
is scoped to one supervised stage/iteration; a restarted driver reports its
initial status again. No database/job/resource settings are changed.


## Slurm JobServer upgrade and optional MD installation override (2026-11-04)

**Confirmed user report/request:** the Slurm JobServer is upgraded to 2026-3;
remove the EGFR `md-gbsa-schrodinger` entry when unnecessary.

The override remains optional, and the EGFR TOML omits the key. A subsequent
**confirmed user request** changes the MD-GBSA remote installation default to
`/share/opt/schrodinger/default`. Keep that path remote; do not resolve it on the
local launch host. Explicit overrides retain their configured values.
Do not replace pinned old MD scientific commands/helpers merely because a server
was upgraded; old selections retain their recorded installation and protocol.

Runtime checks verified server and current client API v1.21.2. The Slurm user's
previous TLS certificate was stale after upgrade; reauthentication restored job
queries with both the current and older clients. Do not treat inaccessible-server
errors as an empty queue or remove protected remote registrations to bypass them.
LigPrep preparation now reports native/remote discovery failures as pending,
retaining files and claims rather than printing repeated tracebacks. It never
submits while prior-work status is uncertain. The already running supervisor
subsequently completed LigPrep and submitted native Glide groups to `slurm-cpu`.
This is routing/recovery evidence, not scientific accuracy validation.


## Automatic retirement of old iteration workspaces (2026-11-04)

**Confirmed user request:** stop repeated Generate tracebacks from stale remote
sampling markers and start with a clean calculation folder when prior data exists.

**Implementation choice:** retain scientific data by archiving the entire old
iteration under `output/.previous/`, then use the existing transactional deleted-
population reset and SQLite/WAL backup. Do not delete iteration 0, saved nonempty
populations, resumable zero-row plans, live jobs or uncertain submissions.

A REINVENT marker alone no longer blocks cleanup. Verify its exact saved remote
configuration and inspect remote same-user processes, including children retaining
the remote working directory. New SSH invocations save an atomic host/run/config
exit receipt; SSH transport exit 255 is uncertain. A receipt alone never retires
live work. For legacy runs without a receipt, require the native final log line,
matching config, nonempty output, matching local output when present and absence
of related remote processes. The installed REINVENT terminal line follows its
runner/controlled shutdown; this verifies retirement, not scientific validity.
Only known non-dumpable credential/session daemons are excluded from cwd checks;
an inaccessible unknown/scientific process remains uncertain.

For supported saved Slurm Amber arrays/single jobs, require complete native
terminal evidence and released remote worker locks before archiving. Preserve the
remote trees and write reconciliation evidence inside the local archive. Unknown
remote types, incomplete evidence and transport failures retain all work. Expected
workspace reconciliation/lock waits print a concise pending reason and return
without sampling, rather than producing a traceback on every supervisor poll.
All native LigPrep/Glide/Prime retirement checks and ownership/reset constraints
remain in force. Cached output or a zero local worker exit alone is insufficient.

New Slurm LigPrep/Glide submissions also perform a read-only native host/server
API check before launching; LigPrep checks before claiming new compounds or
writing a launch record. An older JobServer API produces a pending message,
never an automatic client downgrade, server restart or duplicate submission.
Existing LigPrep launches lacking a recoverable JobId remain pending without
repeated tracebacks. The observed Slurm server API 1.19.4 is older than the
2026-3 launch client's API 1.21.2 and must be upgraded separately before new
Slurm scientific submissions can succeed. A verified API-rejected LigPrep intent
was archived only after successful native history queries found no matching
command; all older jobs at the reused directory were terminal. No live job or
compound score was reset.

**Verification:** 234 affected tests passed. The full suite passed 1,841 tests
with seven skips and the same previously observed 3D combichem collision-test
failure. Editable installation, compileall, imports and diff checks passed.
The current deleted iteration was automatically archived and regenerated to
10,000 compounds; all 24 reference rows matched the pre-reset SQLite backup.
Remote verification was read-only; scientific validity/throughput is not inferred
from these workflow and mocked-program tests.


## LigPrep and Glide through Slurm CPU hosts (2026-11-04)

**Confirmed user request:** submit LigPrep and Glide to `slurm-cpu`, alongside
Amber's existing Slurm execution.

**Implementation choice:** `use-slurm=true` now selects native host entry
`slurm-cpu` for new LigPrep and Glide jobs, including the legacy combined docking
entry point. False/omission keeps `host`. Optional `ligprep-host` and `glide-host`
override these per-stage destinations. `host` continues to control the ordinary
Prime fallback; local Prime and MD backend settings retain their separate roles.
Keep `ligprep-cpus` and `glide-cpus`: EGFR uses 124 for LigPrep and a shared total
124 budget across parallel Glide reference groups. Native JobDJ `-HOST`/`-NJOBS`
perform submission through the registered Slurm JobServer; do not wrap these jobs
in new unmanaged sbatch processes. Amber retains its existing Slurm arrays.

Preserve LigPrep protonation/stereochemistry, constrained SP docking, CMPID title
mapping, lowest-score pose selection, and immediate per-group persistence. Saved
LigPrep/Glide native JobIds, commands and hosts remain authoritative after flags
change. Live/uncertain old-host Glide reservations defer new-host submissions
until those reservations retire. Do not cancel, relocate or reset existing work.

The launch user's JobServer certificate collection must include the Slurm server
and expose `slurm-cpu` for the matching installed release. Read-only installed
2026-3 help verifies `-HOST`, `-NJOBS` and JobServer discovery; the current launch
account was authenticated with the already running Slurm JobServer, which lists
`slurm-cpu` and `/share/opt/schrodinger/2026-3`. No service startup is performed.
Regression tests mock scientific calculations; no LigPrep/Glide accuracy or
Slurm throughput validation is claimed by this routing change.

**Verification:** 292 affected regressions passed, with 231 configuration/command
and resource-allocation tests rerun after final compatibility refinement.
Editable installation, compileall, package/CLI imports and diff whitespace checks
passed. The full suite passed 1,814 tests with seven skips and one previously
observed failure in `test_combichem_3d.py`'s real-fragment collision assertion;
that implementation/test was not changed here. No new scientific jobs were
submitted for this routing verification.


## Explicit reference MD completion (2026-11-04)

**Confirmed user request:** begin with MD-GBSA for iteration 0's four references
omitted by the original Prime top-20 selection, retaining the twenty completed
scores. Separately, stop and preserve iteration 1's old calculations and start
that deleted population afresh after reference work is complete.

**Scoped maintenance implementation:** after native retirement, collection and
cleanup are verified, extend the completed reference selection explicitly with
unscored eligible reference IDs. Require unchanged source fingerprint, protocol
and replicate count, compare the old selection in the claiming transaction, and
use fresh remote/shared run directories. Preserve old selection/settings in
`md_gbsa_selection_history`; append IDs and claim only the added compounds.
Original scores and per-compound provenance remain unchanged. Ordinary polling
does not expand frozen selections or retry resolved work. Stage locks and SQLite
backups protect the operator action. Iteration 1 reset continues to require
verified terminal native jobs, released remote locks, a complete archive and the
existing non-destructive deleted-population reset; reference compounds are kept.


## Prime display names (2026-11-04)

**Confirmed user request:** replace the obsolete Adam name in runtime messages
with Prime. This changes log, pending/error and completion wording only. Keep
legacy mode/backend values, host defaults, artifact names and saved/frozen helper
files intact for recovery compatibility. Scientific commands and scores do not
change; historical logs and already submitted helpers are not rewritten.


## Configurable 192-core local Prime host (2026-11-04)

**Confirmed user request:** the `prime` host has 192 CPU cores; support that
capacity and derive `-NJOBS` from the actual input MAEGZ frame count rather than
assuming twenty frames per molecule.

**Implementation choice:** local ordinary Prime and MD-GBSA accept integer slot
budgets 1..192, retaining the default 16 and default `adam` host. This supersedes
the 1..16 validation limit below for new requests. Single-host parent exclusion,
cross-project submission guards and durable recovery remain unchanged. The EGFR
TOML initially selected 180 slots for operational headroom. A subsequent confirmed
user request to use all 192 cores raises both local slot settings to 192 for new
work; MD snapshot selection remains twenty. This is a concurrency ceiling, not
measured throughput or a license/memory guarantee. Folder count is not subjob
count. More subjobs than frames/compounds cannot create useful parallel work.
Report other active Prime jobs and remote pending reasons explicitly instead
of silently returning a generic submitted/running message. Preserve external
manually submitted jobs and frozen existing commands; do not stop or repartition
them without explicit authorization.
Ordinary Prime still has one subjob per original compound, whereas MD-GBSA pools
ready frames from multiple original compounds into one native queue.

Count the actual per-molecule MAEGZ entries before admitting new MD Prime work;
reject empty inputs and disagreement with the pinned scientific snapshot count.
Set pooled `-NJOBS` from these counts and verify it against every frame written
to the combined MAEGZ before publication/submission. Keep `-HOST localhost:<slots>`
independent of the number of frames. Recover saved native commands and frozen
helpers without rewriting host, resources, protocol or JobId. A saved `adam`
submission cannot be migrated merely because the current TOML selects `prime`;
an unreachable saved host remains pending and must be reconciled separately.
No production jobs, claims or scientific results are reset by this change.
Regression tests use mocked structures/native jobs, not scientific calculations
or a 192-core throughput benchmark.


## Project rename (2026-11-04)

**Confirmed user request:** rename the software to Graft throughout project
source, documentation, tests and example configuration. The distribution, Python
package and console command are `graft`; stages run as `python -m graft.stages.<module>`.
New helper names, job labels, cache paths and project-specific metadata use the
same name. Scientific algorithms, parameters, database claims and stage gates
are unchanged by this rename.

Existing production databases, output trees, logs, frozen workers, manifests and
native jobs are not rewritten or migrated. Compatibility with artifacts carrying
the previous namespace has not been established; do not resume an existing run
with the renamed package without reviewing its pinned helpers, metadata and shared
submission registry/locks. This rename does not authorize resetting or resubmitting
jobs. Existing installation and checkout directory names are not renamed.

## Amber charge-generation deadline (2026-11-02)

**Confirmed user request:** limit ligand charge generation to ten minutes.

New Slurm/direct-SSH manifests pin `charge_timeout_s=600` independently of the
600-second complex-minimization deadline and the Slurm allocation. Propagate it
unchanged to every array task and calculator. Run antechamber in a dedicated
process session; at its deadline SIGKILL its process group (including SQM), wait
for the parent and record a terminal per-compound charge-generation TIMEOUT.
Do not proceed to parameterization/minimization/MMPBSA or use partial charges.
Native nonzero exits remain scientific failures. Existing scientific options,
pose restoration, claims, score persistence and downstream gates are unchanged.

Saved records without this field and already uploaded/submitted workers retain
their original behavior; no live process is canceled or implicitly resubmitted.
The limit covers the complete antechamber/SQM invocation, excluding earlier
receptor preparation and later parmchk2, minimization and GBSA. Tests use mocked
Amber programs plus real short Python parent/child processes to verify timeout
cleanup and inherited-lock release; no Amber accuracy validation is claimed.


## Amber checkpoint protocol validation repair (2026-11-02)

**Observed runtime bug:** new checkpoint input metadata was rejected by the
worker's legacy-only protocol guard before receptor/scientific preparation.
Accept the exact checkpoint protocol/settings with a pinned positive finite
minimization deadline, while retaining legacy ordinary/retry compatibility and
rejecting unknown protocols, changed settings and invalid deadlines. Producer and
worker share the protocol constants. Regression tests exercise the real worker
execute path instead of replacing it with a mock; 199 Amber regressions pass.

**Scoped production recovery:** iteration 63's original Slurm array 167242 had
500 terminal COMPLETED tasks, each with only the exact protocol-rejection log,
released locks, no receptor LEaP input, no ligand calculation log and no results.
Archive original manifest, native/task terminal evidence and a SQLite backup;
retain its remote tree and original workers. Replace only its local pending
manifest with a new owned array for the same 500 still-claimed unscored compounds,
using the corrected worker and unchanged scientific inputs/settings. Do not edit
submitted workers, reset database claims, or extend this repair to uncertain,
live or scientifically executed tasks. This is a scoped repair, not an automatic
retry policy or scientific accuracy validation.
Replacement JobId 167742 was submitted by the existing supervisor. Read-only
inspection confirmed identical scientific input apart from the unique job name
and 377 tasks had reached ligand calculation, with no protocol rejection.


## Default Amber checkpoint scoring (2026-11-02)

**Confirmed user request:** apply iteration 60's time-limited minimization and
saved-coordinate scoring to ordinary Amber calculations.

**Implementation choice:** newly created Slurm arrays and direct-SSH runs pin
`minimization_timeout_s=600`. Reuse the verified retry worker: save ASCII native
restarts every ten minimization steps (`ntwr=-10, ntxo=1`); after the minimization
deadline kill and wait for serial sander, validate the highest readable full-atom
finite checkpoint and run single-frame MMPBSA on those exact saved coordinates.
Normal native completion still requires valid final energy and coordinates.
Missing/invalid checkpoints and native scientific errors produce failures, not
scores. Existing ff14SB/GAFF2, restraints, 500 cycles, solvent and entropy settings
are retained. New input metadata distinguishes the checkpoint-capable protocol;
result JSON and archived `minimization_status.json` distinguish completed from
truncated minimization and retain the checkpoint step.

New Slurm allocations default to one hour, separately from the 600-second
minimization deadline. `amber-slurm-time-limit` remains a positive integer number
of allocation seconds; values below 3600 (including older TOMLs' 600) are raised
to 3600 for newly created records, and larger limits are honored. The one-hour
hard limit can still terminate unusually long preparation/scoring. Direct SSH
uses the minimization deadline without a Slurm allocation.

This supersedes the ordinary-new-work exception in the earlier explicit timeout
retry section and the ten-minute allocation default for new records. All saved
records, including unprepared records without the checkpoint policy, retain their
pinned settings, workers, inputs and native JobIds. No submitted jobs, old scores,
failed compounds or frozen downstream selections are reset or retried by this
change. Production iter61 failures require a separate explicit retry request.
Truncated structures are not claimed to be converged or equivalent in ranking
quality to fully minimized structures. Regression tests mock scientific programs;
this change does not add a new real-target scientific validation.

**Verification:** 178 dedicated Amber regressions and the full 1,721-test suite
passed. Editable installation, compileall, package/CLI imports and diff whitespace
checks passed. No production jobs or databases were changed.


## Optional Adam backend for ordinary Prime GBSA (2026-11-02)

**Confirmed user request:** add `prime-gbsa-local-compute=true` with the same
shared-folder/SSH/localhost calculation and result-collection behavior as local
MD-GBSA. Slurm is not required on Adam. Omission/false retains ordinary native
Prime scheduling and its seven-slot limit. Saved submissions retain the original
backend even when flags change or Prime is disabled.

**Implementation choices:** strict optional `prime-gbsa-local-host="adam"`,
`prime-gbsa-local-work-dir="/home1/prime_share"`,
`prime-gbsa-local-schrodinger="/home/schrodinger/2025-3-IL"`, and
`prime-gbsa-local-cpus=16` (integer 1..16). These are independent of MD settings.
Use the existing readiness/atomic candidate claims, iteration-0 reference handling,
final top-N ranking and lowest-Glide pose input preparation. Preserve ordinary
Prime `prime-gbsa-flexdist` (default zero), default ligand minimization and positive
distance sidechain-only flexibility (`-rflexgroup side`), including independent
complex inputs and COMPLEX output. Do not substitute the MD residue protocol.

Freeze mode `adam_prime_batch_v1`, ownership, IDs, input/helper hashes, exact
native command, Adam paths, slot budget and license retry policy before launch.
All compounds share a single Prime/JobDJ batch, one subjob per original compound,
`-HOST localhost:<slots> -NJOBS <compound count>`. Keep the global Adam sixteen-slot
reservation and Glide/Prime exclusion shared with MD and other projects. Legacy
JobControl IDs and modern UUIDs use the verified API adapter; parent/child status,
command/directory identity, lost submission responses, immutable completed child
outputs and finite compound identities remain mandatory. Missing shared folders
or unjournaled artifacts never trigger duplicate submission. No implicit service
startup or migration of saved native/individual queues is added.

Import completed immutable subjob scores/poses while the parent runs, commit
before recording imported IDs, and retain them if the parent later fails. Collect
final native complexes/logs/journals locally, validate native output checksum,
import final scores and publish prime_gbsa_final.maegz before cleanup. Confirmed
per-compound atomtyping failures use existing failure records; unexplained missing
results and uncertain/failed native work retain inputs and submission identity.
License-only terminal failures use pinned bounded retries and archive the prior
attempt after terminal verification. No generic failure is silently resubmitted.
After successful commit and coordinate publication, reverify native completion,
write a durable collection receipt and remove only the owned shared tree through
an atomic tombstone rename; resume interrupted cleanup without recomputation.
Mixed batches with confirmed scientific failures keep their shared inputs for
recovery. The saved local manifest blocks stage advancement until retirement.

See examples/prime-gbsa-local.example.toml. Production TOMLs/jobs/DBs are not
changed to enable this new option automatically. Regression tests mock external
calculations; no ordinary-Prime scientific accuracy or throughput validation is
claimed for this newly added backend.

**Verification:** the workspace full suite passed 1,697 tests. After final
streaming/diagnostic refinements, the 32 dedicated local-Prime regressions passed;
the broader affected suites passed 363 tests before the last dedicated regression.
Compileall, package/CLI imports and diff whitespace checks passed. Tests cover
strict config, pinned scientific commands, legacy/native recovery, shared-folder
loss, database-before-cleanup ordering, interrupted deletion, bounded license
recovery, streamed-score persistence after parent failure, immutable completed
child collection, and transient diagnostics with successful final scores. External
ordinary Prime calculations were mocked; production local-Prime work was not
submitted or enabled by development.

## Cross-molecule Adam Prime frame batching (2026-11-02)

**Confirmed user request:** remove per-molecule GBSA serialization that leaves
Adam cores idle at each molecule's batch tail, keeping the total CPU/license
budget at sixteen. Slurm installation is not required for this single-host mode.

**Implementation choice:** prepare ready molecule inputs before admission, then
freeze their frames into one native Prime/JobDJ queue with
`-HOST localhost:<budget> -NJOBS <total frames>`. Multiple molecules share that
queue, so free slots can process the next molecule's frames immediately. At
most one unresolved parent reserves the host budget across projects; active or
uncertain old single-molecule batches keep their exact command and finish first.
The operational adapter groups only unsubmitted requests and preserves frozen
helpers, individual MD inputs, explicit ligand ASL, 6 A/residue REAL_MIN settings,
compound/frame titles and per-molecule ensemble statistics. Replicas of the same
original compound use different batches to preserve unique native title keys.

Persist group intent and molecule bindings before launch; retain native JobId
and recover incomplete bindings/launches without duplicate submission. Checksummed
combined frames are immutable. Require verified native parent/child completion,
validate every compound/frame identity and finite score, and publish exact native
complexes back to their original molecule directories under an exclusive
publication lock. Native results are not replaced with recomputed coordinates.
Compound score publication waits for the pooled parent's completion; partial
ensembles never satisfy MD/FEP/TL gates. Original per-compound retries and cleanup
still apply; archive/remove pooled inputs and output only after every member's
complete ensemble has been committed and collected, retaining journals/receipts
locally. Failed/uncertain groups and unrelated directories are retained.

This supersedes per-molecule native parent serialization for newly submitted
Adam work, including unsubmitted work in an existing frozen run, as explicitly
requested by the user. Existing calculations/scores are preserved. Native batch
initialization, I/O and the final queue tail can still leave some cores idle;
this change does not promise continuous 100 percent CPU utilization or validated
scientific ranking accuracy.

**Verification:** 308 affected regression tests pass for multi-molecule batching,
identity/count/nonfinite rejection, old-job recovery, immutable input checks,
interrupted binding/launch recovery, replica separation and all-member cleanup.
Compileall, package/CLI imports and diff checks pass. In the existing iteration-59
run, the supervisor submitted one 14-molecule / 280-frame native parent and native
JobControl inspection confirmed sixteen simultaneous frame subjobs, with completed
frames refilling from the common queue. This is execution/concurrency evidence,
not validation of energy accuracy or an end-to-end throughput benchmark.

## Adam legacy JobControl recovery and explicit MD retries (2026-11-02)

**Observed runtime evidence:** Adam's installed Prime launches legacy IDs such as
`adam-0-6ae80757`, even with a local JobServer running. `jsc info` rejects those
IDs. Installed `schrodinger.job.jobcontrol.Job` records verified the parent and
20 child jobs as completed/finished; `isDownloaded()` documents legacy completed
output transfer, and `download()` is explicitly a no-op for legacy jobs.

**Implementation correction:** route Adam operations through a versioned,
checksummed `control/jobcontrol-<sha256>.py` adapter in the owned shared run.
Import the exact frozen scientific helpers and adapt status, launch recovery and
collection APIs only. Never replace their pinned bytes, commands, inputs or
protocols. Native UUIDs retain jsc handling; legacy IDs use the installed Job API,
recursive parent/child identity and completion, successful parent exit, exact
launch directory/command and downloaded status. Legacy active jobs supplement
native listings and retain slot/submission reservations. Unknown/missing records,
live children, mismatched identity and ambiguous lost replies block collection
or resubmission. No cached file/log/zero exit alone establishes completion.

**Confirmed additional user request:** recalculate only failed iteration-59
CMPID_618046, CMPID_619885 and CMPID_619897 after gpu81 time synchronization.
Queue explicitly authorized retries in SQLite, archive consumed retry tokens and
previous records in `md_manual_retry_history`, and retain the normal bounded
automatic policy. Workers still verify terminal native jobs before archiving and
rearming, preserving successes and scientific settings. Back up the production DB
and retain native terminal evidence before this scoped operator request. Do not
reset live/uncertain jobs, change scheduler/service settings, or grant indefinite
automatic retries.

**Verification:** 170 affected tests passed with mocked JobControl/native APIs
and real temporary SQLite/files. Compileall, package/CLI imports and diff checks
passed. Read-only native inspection verified the installed legacy Job API. The
running supervisor recovered CMPID_618812's existing 20-frame legacy Prime result
and committed its finite MD-GBSA score without resubmission. The three explicit
MD retries were queued only after native terminal verification and a SQLite
backup with committed WAL; the original failed attempts remain archived.

## Adam shared-folder MD snapshot Prime backend (2026-11-02)

**Confirmed user request:** opt-in `md-gbsa-local-compute=true` saves selected MD
frames under `/home1/prime_share`, shared with Adam, submits Prime through SSH to
Adam's localhost without Slurm, collects results, and deletes that run's shared
inputs/results only after successful collection. Adam has at most 16 CPU/license
slots. Omission/false preserves the existing Slurm Prime backend and seven-slot
limit. Frozen selections/jobs keep their exact original backend and protocol.

**Implementation choices:** keep Desmond and validated frame extraction on the
existing MD host; stream only checksummed frames, identity, frame metadata and MD
journal into a UUID-owned shared directory. Optional `md-gbsa-local-host="adam"`,
`md-gbsa-local-work-dir="/home1/prime_share"`,
`md-gbsa-local-schrodinger="/home/schrodinger/2025-3-IL"`, and
`md-gbsa-local-cpus=16` (strict integer 1..16) configure new work. Both machines
must see the share at the same absolute path; verify a pinned ownership record
through SSH before claims. Pin helper hashes and all backend/protocol settings.
The localhost JobServer must already be configured/running; never start services
or install Slurm implicitly.

Following the preceding 6-Angstrom flexibility discussion, this new mode uses
`-job_type REAL_MIN -rflexdist 6.0 -rflexgroup residue`, explicit ligand identity
and `-out_type COMPLEX`, without `-frozen`. This allows backbone and sidechain
movement within the selected residues and default ligand minimization. This is
an implementation choice for the new protocol, not an accuracy validation or a
change to legacy `ENERGY -frozen` scores. Record the protocol in every ensemble.
Adam's installed 2025-3-IL help confirms these options. Use one native parent with
`-HOST localhost:<slots> -NJOBS <snapshots>` and single-thread native environments;
serialize parents on Adam, retain uncertain-launch reservations, extend the
existing durable remote registry and Glide/Prime fencing to both JobServers.
Only this explicitly requested Adam backend raises the seven-slot ceiling to 16.

Workers alone transport/submit/collect; SQLite remains local and authoritative.
Reverify MD completion on its original JobServer, journal Adam intent/JobId before
or during submission, and recover exact native jobs after disconnects. Verify
terminal native work and complete finite frame identities before publishing.
Bounded in-cycle retries archive/rearm only Adam Prime when it fails, retaining
successful MD and replicas; live/uncertain jobs never reset or resubmit.

Copy final complex coordinates, frame metadata, inputs' hashes, result JSON and
native journals into `09-md_gbsa/adam-results/CMPID_<id>/replicaNN/` before score
commit. In the same scientific transaction insert a pending cleanup record in
`md_gbsa_local_cleanup`; keep MD/FEP/next-cycle completion closed until it is
acknowledged. After commit reverify Adam's native terminal success and collected
output digest/result, save a local cleanup receipt, atomically rename only the
owned shared CMPID tree and remove it. Resume interrupted deletion from the
receipt without recomputation. Remove run helpers/ownership only after remote
registry retirement and no remaining compound tree. Failed/uncertain/uncommitted
work and other projects' directories remain untouched. Original MD trajectories
and inputs on the MD host are retained.

**Evidence/limits:** read-only Adam SSH/help inspection succeeded; its local
JobServer was not running, so real Prime calculation/energy/throughput and
cross-version structure compatibility have not been validated. Regression tests
use mocked native calculation/status/transport and real temporary SQLite/files.
The full suite passed 1,635 tests; after final cleanup/lost-active-list hardening,
the affected suites passed 276 tests. Editable installation, compileall, package
and CLI imports, and diff whitespace checks passed.
See `examples/md-gbsa-local.example.toml`; production TOMLs, jobs and DBs were not
changed by development.

## MD-GBSA cycle completion and bounded retry (2026-11-02)

**Confirmed user request:** resolve selected MD failures within their cycle,
either by a further calculation or a final failure, before declaring completion.
**Implementation choice:** one automatic retry per selected compound for the
entire cycle, not one per supervisor restart. Register the retry durably in
SQLite as soon as the first complete ensemble attempt fails. Keep the MD/FEP
completion gate closed until recovery is consumed and every selected compound
has a finite complete ensemble or a second terminal failure. A consumed retry
is never reopened automatically on later driver invocations. Existing consumed
restart-retry records count as the single retry; preserve active/uncertain native
jobs and frozen selections, inputs, settings, successes and native journals.
Workers alone verify native termination and archive/rearm the failed phase;
completed MD/replicas remain reusable. Missing/ambiguous identity stays pending,
not final failure. No new remote helper or scientific protocol is required.

Adopt the policy for newly entered MD work and the latest saved MD cycle on
restart; do not reopen all historical cycles. For an adopted incomplete cycle,
audit prematurely saved MD/iteration finish timestamps in
`score_completion_history`, unset their authoritative finishes, and retain their
original starts. Finish again only after the bounded retries resolve; display
selected/scored/final_failed counts. This supersedes preserving an early finish
that incorrectly preceded MD retry resolution.

Defer FEP selection until MD resolves. For an adopted cycle whose FEP selection
was already frozen early, refresh its MD-ranked candidates once after recovery,
archiving the old selection in `iteration_fep_selection_history` and the old TSV
as a content-addressed `.previous.tsv`. Imported FEP scores or a non-MD frozen
selection require explicit reconciliation and are never overwritten. FEP imports
continue to use the existing frozen selection until the refresh. Other frozen
selections retain their existing semantics. Final MD failures supply no score;
the existing finite-elite minimum still governs next-cycle generation.


## Automatic Slurm node selection (2026-10-26)

**Confirmed user request:** make `processes`, `worker-hosts` and
`worker-ssh-known-hosts` unnecessary for COMBICHEM Slurm execution.
**Implementation choice:** without `worker-hosts`, request two nodes with 192
physical cores each, preserving the previous 384-slot default, and let Slurm
choose nodes from `slurm-partition`. Optional `slurm-nodes` and
`slurm-cpus-per-node` override these defaults; all nodes request the same 1..192
physical cores. This selects the requested number of nodes, not every node in the
partition or only currently idle nodes. Resources can queue normally. A newly
added cpu3 becomes eligible without changing hostnames in the TOML; using three
nodes requires `slurm-nodes=3` (576 slots), with sufficient available resources.

Preserve explicit `worker-hosts` for pinned allocations; derive resource counts
from that mapping and reject conflicting explicit Slurm counts. The two-node /
384-slot ceiling remains for direct SSH/local mode; Slurm accepts larger node
counts. Derive Slurm `processes` from node count times cores per node regardless
of an optional legacy processes value. Coordinator processes remain independent.
The known-hosts option applies only to direct calculator SSH, not native Slurm
calculator sockets. Submission-host SSH still uses the normal SSH configuration.

Submit one allocation without `--nodelist` for automatic mode. The native batch
launcher expands its actual SLURM_JOB_NODELIST, validates node count, unique safe
names and requested CPUs, creates private per-node authentication metadata and
atomically saves allocation.json bound to its JobId before starting pure pools.
The local coordinator waits for this record, verifies node/core/JobId/version
identity and then uses the actual mapping for slot assignment and cleanup.
Keep requested resources separate from discovered runtime hosts so readiness and
reattachment do not change the launch signature. Reject mismatched saved/native
identities; preserve existing tokens and never reuse another allocation's pools.
Legacy explicitly named launch records without the new resource fields remain
readable. Lost submission replies, uncertain history, completion verification,
local SQLite/journals, scientific fingerprints and existing result protection
remain unchanged. Node expansion is operational; the driver performs no science.
New source still requires a separate output; no live projects are reset or moved.


## Slurm full-product computation and bounded local claim owners (2026-10-26)

**Confirmed user request:** move per-product preparation and result evaluation
from tensor to Slurm nodes, and separate local worker concurrency from the remote
calculation slots. This supersedes the earlier local product assembly/reference
selection/property evaluation implementation choice below.

**Implementation choices:** `worker-hosts` and `processes` still describe the
remote calculation slots. Slurm-only `coordinator-processes` defaults to
min(16, local CPU count, remote slot count), with explicit values from 1 through
the remote slot count. Each independent local claim owner manages a disjoint,
balanced set of calculator slots through bounded socket-reader threads; threads
never access SQLite or launch/coordinate workflow workers. The driver still only
supervises. Claims, result journals, global duplicate/target admission, cycle
transitions and authoritative persistence remain local and SQLite-coordinated.

Send each claimed batch's immutable parent, full-precision pose history, plan,
ordinal range and deadline to a pure node calculator. On that calculator perform
fragment assembly, compatible reference selection, constrained search, descriptors,
filters, canonical SMILES and output pose/history serialization in the existing
order. Stream each product back in ordinal order, then require an explicit complete
batch reply with exactly the claimed ordinal range. Cache reference/evaluation
objects per calculator connection. Input property/bump evaluation is remote too;
local workers retain planning bookkeeping and final export. No node opens SQLite,
claims workflow work or writes scientific output files.

Local owners fsync received product journals and flush existing bounded buffers.
Network readers use bounded queues; stop/error prevents further claims and drains
already submitted batches, including after another reader fails. A failed reader
retains its unfinished claim and committed cursor; never record a transport error
as a scientific UNRESOLVED product. Persistence failures retain durable journals
for existing idempotent recovery before rearming. The supervisor's existing grace
limit still bounds draining; a forced termination can require recomputation of
unreceived results. A target stop can receive remaining products from already
submitted batches; preserve poses while SQLite enforces target admission.

Preserve seeds, atom order/stereo, original-core constraints, Morgan radius 2 /
2048-bit Tanimoto selection, full-precision coordinates, descriptor/failure rules,
and journal recovery. Fingerprint the extracted product calculator and new adapter;
new source requires a separate output, never bypass old guards or reset live jobs.
Reduced local process/DB-writer concurrency does not eliminate per-result NFS fsync
or establish a measured 384-slot throughput improvement.


## Slurm COMBICHEM calculation pools with local coordination (2026-10-26)

**Confirmed user request and correction:** replace direct cpu1/cpu2 SSH calculator
connections with Slurm; keep task allocation, SQLite and result storage on the
host invoking graft. Do not move the coordinator onto a compute node. This
supersedes the earlier two-host SSH execution choice for new Slurm runs. Glide
submission remains unchanged; no existing jobs/results may be reset or cancelled.

**Implementation choices:** optional `execution-backend="slurm"`, `slurm-host`,
`slurm-partition`, `slurm-time-limit` (seconds), `slurm-memory-mb` (MiB, zero=all
node memory), and `slurm-poll-seconds`. Require equal `worker-hosts` counts on one
or two named nodes (1..192 physical cores each, total <=384); omit execution-host.
The invoking host activates the shared remote-env-script LOCALLY so Python,
RDKit and NumPy match the nodes; its hostname, DB and supervision never move.
Legacy local/SSH inputs remain supported. Use a separate output for new code and
protocol; preserve frozen-source guards, claims, poses and result journals.

Submit one sbatch allocation for the whole computation, with native no-requeue,
physical-core requests (`--hint=nomultithread`), explicit memory and time bounds.
One native srun step starts a pure-calculator process pool on each allocated node;
never submit a scheduler job per molecule or open SSH sessions to the nodes.
SSH to the submission host is control-only (sbatch/squeue/sacct/scancel). Persist
unique job-name/JobId launch journals; reconcile lost submission replies using
both active and terminal history, and never resubmit uncertain/live allocations.
Slurm resource settings and session IDs are operational; scientific source/input
guards remain mandatory. Queue time precedes the cumulative max-seconds timer;
Slurm allocation time also includes initialization/export/cleanup.

Local independent workers atomically claim SQLite work, assemble candidate graphs,
choose references, perform ranking/filter bookkeeping and persist buffered results.
Send constrained force-field searches, bump/methyl probes and elite-MCS to native
node pools over authenticated internal TCP sockets, retaining full-precision
coordinates, stable seeds, atom histories and calculator versions. Relay MCS
checkpoint/log events back to the local worker for DB/log persistence. Nodes do
not open SQLite, claim workflow work or write scientific result files. Per-node
private endpoint/token files and native logs are allocation-control metadata only.
The local supervisor still performs no scientific calculations. Load a sidechain
library only in workers that actually claim a planning job, to reduce coordinator
initialization overhead. Original-core/sidechain protocols remain unchanged.

Retain the exclusive local stage lock and inherited fork lock before any session
recovery. Reattach a matching active native allocation after client interruption;
rearm local abandoned work only under existing lock/session rules. Pools alone,
zero exits or cached output never establish workflow completion: require local
DB/export completion and verified native parent/step completion before writing a
matching session completion record. A failed/disconnected calculator stops its
claim owner; retain computed result journals and committed results. Stop only the
current allocation's pure pools on normal/exception exit; a shutdown timeout may
request cancellation of that allocation, never unrelated production jobs.

## Buffered COMBICHEM result persistence (2026-10-26)

**Confirmed user request:** reduce SQLite write contention by buffering results.
**Implementation choices:** `result-buffer-size=16` (1..256) and
`result-buffer-seconds=2.0` bound each worker buffer. Time is checked between
completed products, not by interrupting an ongoing scientific calculation. Flush
on size/time threshold, batch end, normal stop or caught exception. The separate EGFR
`examples/tmp/egfr-buffered.toml` uses `batch-size=32` to amortize claim/completion transactions too;
a batch size of one still forces a result flush after every product.

Before buffering a result, append/fsync its report, pose payload, history and
ordinal to a batch-owned JSONL journal in `<out-dir>/result-buffer/`. Commit a
bounded buffer in one SQLite transaction, including unique/target admission,
attempt counters, poses and cursors. Keep BUSY/LOCKED rollback/retry, WAL, foreign
keys and the 30-second busy timeout. Remove the journal only after commit.
On restart, after frozen-protocol validation and under the exclusive stage lock,
the supervisor launches one independent recovery worker before rearming claims.
It imports journals idempotently by parent/ordinal without recalculation, then
normal session recovery proceeds. A truncated final record is recomputed from
the saved cursor; malformed complete records stop recovery and retain the file.
Never reset live/uncertain jobs. The driver performs no scientific calculation.

SQLite remains authoritative for global target/count/state coordination. Progress
counters reflect committed results and can lag buffered computations. Concurrent
target completion still preserves all acquired poses but atomically limits new
eligible identities; buffering can do additional work before target detection.
Per-result journal fsync trades extra filesystem I/O for restart durability;
transaction count reduction is not a measured 384-worker throughput improvement.
Buffer implementation/source guards remain enforced; do not bypass old protocol
fingerprints. Existing live runs and stored outputs are not modified.

## Two-host COMBICHEM resources and contention recovery (2026-10-26)

**Confirmed user request:** cpu1 and cpu2 each provide 192 cores for COMBICHEM.
Support `worker-hosts = { cpu1 = 192, cpu2 = 192 }` with
`execution-host = "cpu1"`, for 384 single-threaded calculation slots in total.
Keep Glide on its existing submission path; the requested Slurm migration was
explicitly deferred. Default COMBICHEM execution remains local/min(16, CPU count).

**Implementation choice:** all SQLite-claiming processes remain on the execution
host. Slots assigned to the other host use persistent SSH pure-search helpers;
helpers never open SQLite, claim work, supervise stages or invoke other workers.
MCS, frame preparation and methyl probes remain with the original calculators on
the execution host. Shared source/input paths and identical Python/RDKit/NumPy
versions are required. Preserve seeds, atom order, stereo, atom histories and full
precision coordinates on requests and replies. Optional shared
`worker-ssh-known-hosts` resolves relative to the TOML and enables verified SSH
host keys. A transport failure stops the worker and retains its uncertain claim;
it must never become a terminal scientific UNRESOLVED attempt. Changed scientific
settings still require a separate output; never reset production jobs/results.

**Reported bug repairs:** retry rolled-back SQLite BUSY/LOCKED bookkeeping up to
eight times with jitter, retaining the 30-second busy timeout and the already
calculated result. Other SQL errors propagate. Idle claims avoid write locking
when all available batches are already running. Add a non-destructive per-parent
batch-state index. Separate saved `__worker_error__:PID` diagnostics from chemical
attachment sites in final analysis, retaining the original diagnostic rows.
These changes do not establish 384-slot production throughput or receptor accuracy.

**SSH multiplexing repair (2026-10-26):** inherited `ControlMaster=auto`
and a common cpu2 ControlPath caused per-connection session refusals and control
socket warnings with many calculator slots. Force `ControlMaster=no`,
`ControlPath=none`, and `ControlPersist=no` for pure-calculator SSH connections.
Disabling ControlMaster alone still permits reuse of an existing master. Retain
serialized authentication startup, host-key verification and keepalives. Do not
remove shared sockets, change global SSH/sshd settings or interrupt existing jobs.
The repeated `remote calculator ready` messages establish successful calculator
initialization despite the preceding fallback warnings, not completed products.
The change applies to newly launched workers; running workers retain their loaded
implementation and source-fingerprint checks remain enforced on restart.

## Direct COMBICHEM SSH execution (2026-10-26)

**Confirmed user request:** `graft combichem-3d egfr.toml` must support direct
execution on t41 without Slurm. Optional [combichem-3d] `execution-host` and
absolute remote `remote-env-script` dispatch the entire supervisor through SSH
before local output locking or initialization. TOML, inputs and source must be
visible at identical shared paths. Activate the remote environment, replace
PYTHONPATH with the shared source directory to avoid leaking Amber site-packages
into Schrödinger, and keep calculator threads at one. Forward debug/trace/export
flags and remote failures; prevent recursive dispatch. SQLite and multiprocessing
remain on the execution host; no worker coordinates other workers. Default local
execution remains unchanged. Existing jobs/results are not moved or reset.


## Elite-MCS frame cycles (2026-10-25; supersedes reference-parent/frontier growth defaults)

**Confirmed user correction:** reference parent ligands are pose references only,
not growing molecules. Start cycle 1 from the supplied reference-MCS alone,
retaining its 1–4 specified attachment anchors. Two anchors and K=10 yield 100
Cartesian attempts, not 24 reference-parent populations. Structure deduplication,
pose failures and output filters may reduce accepted molecules below 100.
Default growth-mode is now "frame-cycles". Preserve explicit "frontier" mode for
old synthetic/regression projects, never reinterpret or reset their checkpoints.

Prepare one bare MCS frame from a matching reference's actual retained subgraph,
cap cut valences with H and retain core coordinates. Reference substituents are
excluded. Each completed product selects its closest compatible reference pose
by Morgan radius-2/2048-bit Tanimoto for ORIGINAL reference-core coordinate
constraints; unmatched references never trigger unconstrained optimization.
The growing elite-MCS frame describes retained chemistry, while original reference
core atoms define fixed/restraint coordinates. Newly retained frame decorations
can relax under those original-core constraints. This is not docking/affinity scoring.

For cycle N+1 select up to elite-count=20 DISTINCT passing products from N only.
Calculate their MCS. If the concrete retained frame is chemically identical to N's
frame, halve the elite subset: 20→10→5→2→1. **Confirmed user change
(2026-10-26):** when reducing, sort the current subset by molecular weight and
discard the smallest molecules first, retaining the heavier half (floor, minimum
one). Initial elite selection still uses the configured QED/similarity ranking.
**Implementation choice:** calculate average molecular weight with RDKit MolWt
from the saved molecular structure, including hydrogens; equal weights retain
the original elite order. Reduced attempts use descending molecular weight,
including template selection; record weights alongside pose IDs in each attempt.
At one elite use its whole molecule as the frame. Equality uses canonical isomeric structure, not raw
SMARTS spelling. Reject/discard timed-out partial MCS and reduce the subset;
check the previous frame's retained UIDs, rings, formal charges and stereo.
Record attempts and template/elite IDs. If fewer passing products exist, use that
available ranked set; never substitute reference ligands or fabricate elites.

**Implementation repair (2026-10-26; reported CMPID_8/13):** saved SDF-derived
atom/bond traversal with chirality matching returned only 17 retained heavy atoms,
including a lone sidechain ring carbon, although both molecules share a 26-atom
stereocompatible subgraph. Normalize graph-only FMCS inputs through canonical
isomeric SMILES while retaining chirality/charge matching. Extract the frame from
the original template pose/UIDs, never from the normalized copy. Enable both atom
and bond CompleteRingsOnly, reject mappings cutting ring bonds, and verify the
concrete extracted frame matches every selected elite with chirality enabled.
Regression graphs reproduce the reported pair; this is graph/coordinate-preservation
evidence, not validation of receptor energetics or scientific ranking.

**Confirmed logging request (2026-10-26):** INFO logs each MCS attempt's previous
frame, complete selected elite ID/pose/SMILES/MolWt list, template, raw and readable
MCS SMARTS, extracted frame SMILES/atom count/status, and reduction kept/discarded
pose IDs. Persist input elite SMILES and weights in the checkpoint as well.
Timed-out partial MCS is discarded and never presented as an accepted structure.

**Resume diagnostics:** existing output is resumable only with the original frozen
inputs/scientific settings/calculator source. Fingerprint mismatch errors identify
changed manifest keys/files and explain using a new [combichem-3d].out-dir, or
--export-only for old results. Never bypass the guard or overwrite old calculations.

**Confirmed distance choice:** molecular bond distance, not Euclidean distance.
On newly retained sidechain atoms, find replaceable terminal H directions and
independently test methyl probes with only the original iteration-0 core fixed;
all sidechains may relax jointly.
For every PASS heavy-atom site compute the MINIMUM shortest bond-path length to
any previous attachment atom. Select up to next-attachment-count=3 with the
per-initial-branch balancing/cycle-cap policy below; within a branch prefer greatest
such distance and break ties by stable UID. One logical site per H-bearing heavy
atom, including ring C-H/N-H, not one per individual H. This definition of terminal
H preserves earlier elemental/H substitution rules; it does not restrict heavy
atoms to graph degree one. If fewer than three pass, use those available; if none
pass, preserve the explicit clash/unresolved evidence and stop. Real fragments
replace H directly, followed by a fresh joint constrained search and bump checks.
Only selected sites form the full next Cartesian product, including later-cycle -H choices.

Cycle creation, ranked selection, frame preparation claims and checkpointing are
SQLite-coordinated. Calculators perform elite MCS/probes, never coordinate workers.
One immutable frame per cycle; products are not independently queued as parents.
Persist MCS/probe checkpoints and cycles.jsonl; restarting under the exclusive
stage lock rearms abandoned local work without losing poses or repeating completed
MCS/probes. Keep old results, jobs and frozen protocol guards intact.

Use stop-mode="cycles" (the new frame-mode default when not explicitly overridden)
to finish each configured cycle within max-seconds. A legacy target-count=10
would otherwise cut the first 100-product space short and cannot supply 20 elites.
Explicit target/time modes retain their partial-search behavior; do not silently
claim full-cycle completion when interrupted. Changed growth protocol requires a
new output. Legacy root driver/Glide/GBSA behavior is unchanged.

**Confirmed elite criterion:** the user selected QED. Set elite-rank-by="qed"
as the default, descending, with compound ID then pose ID as deterministic ties.
Rank distinct passing molecules from the immediately preceding cycle only. QED
is not binding affinity. Reference similarity remains an explicit alternative;
external Glide/GBSA scores must not be fabricated or copied from reference ligands.

## Optional later growth, joint sidechain relaxation and atom cycle tags (2026-10-26)

**Confirmed user changes:** enumerate partially substituted products at later
frame cycles, optimize old and new sidechains together with only the original
iteration-0 core fixed, and expose each generated atom's attachment cycle.

At frame cycles >=2 add -H to every selected site's saved candidate pool if absent,
without removing any sampled heavy fragment. Keep cycle 1's configured Cartesian
product and explicit frontier behavior unchanged. With K=10 heavy fragments and
three selected sites enumerate 11^3=1331 combinations: 30 single-site, 300 two-site,
1000 three-site and one all-H no-op. Existing H-enabled pools already reserve an
H slot within K and must not duplicate it. Preserve all combinations, mixed-radix
cursors, masks and atom histories in SQLite; do not silently drop all-H. It is the
existing frame's identity, not a new unique compound. Only non-H additions consume
a root growth cycle. Record expanded sites/count in each attempt and summarize
mask counts in the final log. Every attempted combination retains normal constrained
search and bump/filter gates. Active-root MCS acceptance remains mandatory.

For frame-cycle methyl probes remove the parent-heavy-fixed-first phase: local
H-direction starts and constrained ETKDG/torsion searches all permit previous and
current sidechains to move. The fixed/restraint map contains only the original
history.core UIDs, never the enlarged frame_uids. Actual products already use that
joint map and retain it. The EGFR input explicitly sets core-constraint="fixed";
other explicit restraint settings and opt-in legacy frontier probe behavior remain
unchanged. Keep core displacement, stereo, receptor/internal bump checks and the
100-iteration capped-minimization policy. Record constraint_scope in search reports.

Add public integer atom property graft_added_cycle from saved added_iteration:
original core=0, generated fragment atoms=their addition cycle. Preserve these
values through trimming, no-ops, assembly and restoration; never relabel old atoms
with the current cycle. Export atom.iprop.graft_added_cycle in both SDF files
using RDKit integer atom-property lists, which restore atom properties on read.
Hydrogen birth is not tracked: leave it missing (n/a), and retain any INFERRED
history provenance/assumptions rather than promoting inferred chronology to fact.
Changes require a new output; existing jobs and scientific results remain intact.

## Per-initial-attachment growth caps, balanced selection and final log analysis (2026-10-26)

**Confirmed user requirements:** configure max growth cycles per initial attachment,
select later attachment points fairly across original branches, and append a complete
cycle/frame/attachment analysis to the end of run.log. Show attachment positions in
the requested CH*/c* display convention with 1-based frame atom numbers, alongside
ordinary computational SMILES. Display notation is never used for chemistry.

**Confirmed input simplification (2026-10-26):** in frame-cycles, positive dummy
map values in the initial reference-mcs encode maximum growth cycles directly.
For `c1nc(N[*:2])c2cc(-c3ccc([*:1])cc3)[nH]c2n1`, the N branch grows at most twice
and the phenyl branch once. `[*:999]` and an unnumbered `[*]` mean unlimited.
Repeated values are valid: two `[*:2]` sites remain two distinct two-cycle roots.
Assign internal root IDs 0,1,... by initial dummy input order, independently from
map values; persist that mapping, input values and limits in each history and log.
Global max-iteration/time bounds still apply. This supersedes the separate limit
setting as the recommended input for new runs.

**Compatibility interpretation:** retain the previous nonempty
`initial-attachment-max-cycles` map/string as a legacy ID-label input. A SMARTS
containing explicit `[*:0]` also retains the legacy label interpretation, preserving
old :0/:1 artificial/explicit projects; in that mode map numbers do not impose
cycle caps. Reject duplicate/absent IDs in legacy mode. Do not reinterpret old
saved histories or bypass fingerprints. Use positive dummy values and omit the
legacy setting for the new notation. Legacy root/Glide/LibInvent dummy semantics
are unchanged. A growth cycle counts once
per original branch with an actual non-H addition, even for multiple simultaneous
sites on that branch. -H no-ops and probes do not consume saved growth cycles.
Persist original-label/branch mapping, growth counters and cumulative selected-site
counts in pose histories, through MCS extraction and restart. Reject assembly and
skip methyl probing/selection on exhausted roots. Preserve capped branches' existing
chemistry. Stop explicitly with attachment_cycle_limits_reached when candidate
roots are exhausted; this is an expected configured stop, not an unresolved search.

**Confirmed active-root acceptance change (2026-10-26):** a chemically expanded
MCS is insufficient when it removes all structural follow-up growth sites from a
root whose growth budget remains. For histories with per-root cycle-limit metadata
(including new map-cycle 999/unlimited roots), require at least one newly retained,
H-bearing heavy atom per still-active initial root, using the existing terminal-H
candidate definition. Exhausted roots do not require follow-up sites. Preserve
uncapped legacy empty-limit histories' previous MCS behavior. This is a structural
acceptance condition; methyl probing and finite clash searches remain separate.

Reject such MCS attempts as missing_active_root_sites, record required/missing
root IDs and per-root candidate counts, and continue the same molecular-weight
subset reduction. Consider all bounded ring/stereo-compatible template mappings
before concluding that an active root is missing. At one elite use the whole
molecule and apply the same condition. If it still cannot supply a required site,
stop explicitly with required_growth_sites_unavailable, retaining checkpoints and
results; do not loop forever, fabricate a frame, or label this a completed growth
budget. Report the rejection evidence in live and final log analysis. Do not
consume growth counters during these checks. The reported 65/39 pair now rejects
its 25-atom MCS and reduces to CMPID_65's full 31-atom structure, which retains
three structural N-branch candidates; actual bump eligibility requires calculation.

**Balanced selection interpretation:** among eligible probe-PASS sites, prioritize
roots with fewer slots selected in the current cycle, then fewer cumulative slots,
then the root's best remaining shortest-bond distance, then numeric root label.
Within a root retain descending bond distance and UID ties. This gives each active
root one slot before assigning extras when capacity permits, rotates extras, and
fills unused slots from other roots when a root has insufficient passing sites.
Keep full K^m product enumeration and all existing constrained search/bump gates.
This supersedes the former global distance/UID top-N selection; do not rewrite old
selections or apply new caps retrospectively to old saved results.

Read all final analysis data from one read-only SQLite snapshot; all SQL stays in
database.py. Append totals and per-cycle counts/property ranges/convergence/errors,
frame SMILES and site-marked forms, MCS subset reduction and selected elites,
PASS/CLASH_REJECT/UNRESOLVED sites with distances, initial root, selection and
limit-exclusion evidence. Show legacy selection policy and missing counters honestly
when analyzing old runs. Rendering/logging does not initialize or mutate scientific
state. Future successful executions append this block after export; old completed
run.log may receive it on explicit user request. New policy/source/settings require
a new output folder, retaining old results and source fingerprints.

## Bounded force-field relaxation before bump checks (2026-10-26)

**Confirmed user change:** the EGFR COMBICHEM 3D project now sets
optimization-iterations=100. Stop each MMFF/UFF minimization at that iteration
limit; incomplete convergence alone must not make a candidate UNRESOLVED.
RDKit Minimize return code 0 records convergence; code 1 records iteration_limit
and continues with the resulting coordinates. This applies to methyl probes and
real products. Other return codes/exceptions, missing parameters, nonfinite
energy/coordinates, core displacement and stereo failures remain genuine errors.
All eligible poses still require receptor/internal bump and output-filter checks.
No pose passes merely because minimization ended. Record convergence, return code,
configured iteration limit and aggregate optimization status counts in attempt/probe
reports; preserve nonconvergence explicitly rather than labelling it converged.
This limit counts minimizer iterations, not seconds; it is separate from the
project's 48-hour cumulative compute budget. Other explicit iteration settings and
legacy scientific workflows are unchanged. Existing results/fingerprints remain
immutable; a changed protocol requires a fresh output. Tests verify return-code
handling, geometry/bump gates and durable reporting, not real-receptor quality or
an empirically measured speed/acceptance improvement.

## Bounded random sidechain pools (2026-10-25)

**Confirmed user change:** restrict attached fragments to 5–10 atoms and select
10 random candidates, with the count configurable in the input TOML.
**Implementation interpretation:** count heavy atoms only (atomic number >1),
excluding attachment dummies and explicit/implicit hydrogens, consistent with
existing sidechain size controls. New defaults are sidechain-min-heavy-atoms=5,
sidechain-max-heavy-atoms=10, sidechains-per-site=10, sidechain-selection="random",
sidechain-include-h=false. The -H parser remains supported; explicitly enabling
it reserves one of K slots for -H, leaving K-1 sampled heavy fragments. Explicit
site pools must also obey size eligibility and K; too few eligible candidates
produce a clear error rather than silent pool shrinkage. The artificial toy keeps
explicit ordered/H-enabled controls and its original small fragments.

Sampling without replacement is reproducible from seed and atom UID, independent
of worker order and library row order (sample sorted canonical SMILES). Only
candidate pools are sampled: still enumerate their full K^N/product(N_i) spaces,
subject to recorded time/count termination. Save actual pools in durable plans
and include size/sampling settings in the frozen scientific manifest.

**Historical implementation interpretation (frontier/target mode only):** interpret the repeated
"limit to 10" as a separate final-new-unique-compound cap as well. The default
3D target-count is 10; the copyable scoped settings explicitly override legacy
root target-count/stop-mode and any legacy sidechain-max-heavy-atoms=8. Use
stop-mode="target" for the cap; time mode retains its existing continue-to-time
meaning. Admission of new passing identities is capped inside the same SQLite
transaction as result persistence, so parallel completions cannot overshoot.
Preserve surplus valid geometry/properties/history with output_passed=false and
target_count_limited evidence; never relabel them as clashes or discard them.
Imported identities and alternate poses do not count as new unique compounds.
Changed sampling/size settings require a separate output, preserving old results.

## COMBICHEM 3D execution logs (2026-10-25, revised for concise structure summaries)

**Confirmed user change:** default logs emphasize iteration input frames and
result structures. INFO prints bounded FRAME previews (CMPID, pose, parent SMILES,
core SMARTS), periodic attempted/unique counts and remaining time, then per-iteration
PASS unique/pose totals, CLASH_REJECT/UNRESOLVED counts and RESULT SMILES previews.
`log-structures` controls preview size (default 3, range 0–20); complete inventories
stream to `iterationNN-structures.jsonl`, retaining parent links and output_passed
flags. Iteration imports/baselines are labelled with their source iteration;
valid saved geometry poses are distinct from filter-passing output structures.
Full pose coordinates and growth histories remain in the existing SDF/JSONL files.

`--debug` / `log-level="DEBUG"` adds compact per-parent plans, baseline counts and
worker events, without per-product starts or repeated optimization-error lists.
Only `--trace` / `log-level="TRACE"` requests verbose per-probe/product diagnostics.
`log-interval` defaults to 10 seconds. Timestamp/PID-tagged logs flush to stdout
and append to the dedicated output `run.log`. The legacy root debug chemistry
setting is unchanged. Log controls are operational; calculations, failure
classification, exhaustive enumeration and saved scientific data are unchanged.

## Approximate imported history (2026-10-25, supersedes earlier no-inference rule)

**Confirmed user change:** when the existing project TOML omits `history`, infer
imported ancestry from parent structure and `reference-mcs`. Shared-project mode
defaults `infer-history=true`; standalone mode defaults false. Explicit history
always wins, including errors for missing/invalid explicit files. Users may set
`infer-history=false` to retain strict explicit-history requirements.

Remove terminal attachment dummies from the query while retaining their core
anchor correspondence. Enumerate up to 4096 chirality-compatible core matches,
choose the lexicographically smallest mapped atom-index tuple, and record match
count, ambiguity, cap and the selected mapping. Core coordinates are the mapped
parent pose coordinates; no alignment or minimization occurs. Infer each connected
component of non-core heavy atoms as a fragment/branch; record its core contacts,
including bridging/multi-contact components. These are approximate graph groups,
not recovered chemical synthesis fragments. Default core birth is 0 and all
non-core components are assumed born at `inferred-parent-iteration=1`; changing
that positive integer changes the assumed imported parent iteration, not evidence
about its real history. Downstream additions retain exact generated ancestry.

Store `provenance.status=INFERRED`, method, assumptions and ambiguity in each
history and preserve it through descendant/output histories. Missing core matches,
invalid parents or unsupported attachment count fail without dropping records.
Persist `input-cache/inferred-history.json` atomically; incompatible inferred
history/source changes stop resume rather than overwriting saved results.

## Shared project TOML inputs for COMBICHEM 3D (2026-10-25)

**Confirmed user change:** `graft combichem-3d` accepts the existing project
input TOML. Reuse shared receptor/parent/library/reference inputs and append
3D-only controls under `[combichem-3d]` and `[combichem-3d.filters]`, using the
control names from `examples/combichem-3d/toy-inputs/grow.toml`. Explicit section
values override shared values. Resolve every local path against that input TOML.
Keep standalone 3D TOMLs working and reject unknown 3D section keys.

**Confirmed native input change:** parent poses come from `reference-pose`
(`.mae/.maegz` supported), and the fixed receptor comes from the unique
`*_recep.mae` member of `dock-grid`. Explicit `[combichem-3d].parents/receptor`
overrides remain supported. Export through the installed Schrödinger Python,
without docking, minimization, hydrogen addition or coordinate alignment. Keep
original files unchanged; validate parent count, atom order/identity/charge,
bond count and coordinates, and receptor atom/element/residue/coordinate
preservation. PDB rounding and native HID/HIE/HIP→HIS residue naming are allowed;
record original native identities/coordinates in `atom_source_map.json`.
Reject absent/ambiguous grid receptors and multi-structure receptor members.
Only explicitly marked `b_glide_receptor` pose-viewer records are excluded,
with their source indices recorded. Cache exports atomically under the separate
3D output `input-cache/native-inputs`, freeze source/helper hashes and verify
cached file hashes on resume. Changed inputs never overwrite saved results.
`schrodinger` / `SCHRODINGER` selects the local suite; no docking jobs are submitted.

Reuse `sidechain-library`. Explicit `reference-smiles` wins; otherwise read
iteration-0 reference SMILES from the original project DB read-only, without
migration/claims, or use the exported reference-pose ligands if no DB exists.
Default output remains `<project out-dir>/combichem-3d`, with a separate DB.
Explicit authoritative history takes precedence and must match exported atom
indices. Without it, use the user-authorized INFERRED import protocol above.
Native structures alone never establish the actual synthesis chronology. The existing reference-mcs may supply only a
missing history query. Copy additional controls from
`examples/combichem-3d/project-settings.example.toml`; paths resolve against the
real project TOML, never the toy folder. Legacy supervision/jobs are unchanged.

## Opt-in COMBICHEM 3D pose growth (2026-10-25)

**Confirmed user requirements:** implement `graft combichem-3d growth.toml` as
an independent local workflow with prepared fixed receptor PDB/SDF, aligned 3D
parent SDF, explicit Reference-MCS atom/coordinate mapping, authoritative atom
UID/branch/fragment/birth history, a single-ended fragment library including -H,
and property/similarity reference SMILES. The original no-inference requirement is superseded by the approximate-import
protocol above; retain its uncertainty labels. Default absolute max iteration is 1. Imported
iteration-1 parents can start growth at 2. Support 1–4 initial attachment atoms.

Iteration 1 enumerates the full configured core Cartesian product K^N; core
methyl probes there are diagnostic, not a replacement for checking each product.
At N>=2 find H-bearing heavy atoms across every fragment added at N-1, replace
one H per atom, and enumerate product(N_i) over all probe-PASS sites together.
Keep old terminal atoms, internal bonds and specified stereochemistry. Retain all
new fragments as the next frontier; no same-iteration recursive expansion, mN
single-site shortcut, symmetry-site deletion, beam search or hidden sampling.
-H is an explicit no-op choice; final chemical identities deduplicate by isomeric
SMILES while separate poses/frontier histories remain available.

For each site, independently try a methyl probe with parent heavy atoms fixed,
then rescue with only the explicit Reference-MCS constrained. Use constrained
ETKDG/torsion starts and MMFF/UFF; distinguish exact fixed points from finite
position restraints and check final maximum core displacement and stereo. Do
not freely rotate ring/amide bonds. PASS requires a valid clash-passing pose;
CLASH_REJECT only describes the configured finite valid search. Embedding,
parameter, optimization and insufficient-pose failures are UNRESOLVED, never
clashes. Record baseline clashes separately. Assemble real products from the
unprobed parent, and repeat joint constrained search plus receptor/internal bump
checks; independent passing probes never imply multi-fragment compatibility.

The fixed-receptor checker uses spatial indexing and radius-sum overlap, explicit
count/tolerance controls, 1–2/1–3 exclusions and configurable 1–4 policy. Water,
cofactor/metal and H policies are explicit. Ligand force fields contain no receptor
repulsion. This is MCS-constrained sidechain conformational search + receptor
clash filtering, not docking or affinity prediction. No external docking engine
is required. The radius model does not validate H-bond/metal coordination physics.

Use a separate output/SQLite DB. Independent local calculators atomically claim
bounded parent/product batches; the supervisor only supervises and keeps iterations
sequential. Preserve WAL, foreign keys, 30-second timeout, CMPID identity,
per-combination commits, big-integer cursors, all poses/history and failure/deferred
records. Never materialize the full product. Up to 384 processes total (default min(16, CPU count)), seed, search and
filter settings, output-vs-intermediate pruning, 30-minute default compute budget,
target/time stopping and restart behavior are configured explicitly. Save partial
search evidence on limits/Ctrl+C; never reset live calculators. Existing legacy
Glide/GBSA workflows, projects, results, native jobs and defaults are unchanged.

**Implementation protocol and limits:** `combichem3d_v1` uses heavy-atom UID history,
keeps supplied and optimized H coordinates in poses, and stores input/source/runtime
fingerprints. Artifact formats, complete input history convention, configuration,
minimal dependencies, commands and runnable artificial inputs are documented in
`docs/COMBICHEM_3D.md` and `examples/combichem-3d/`. Artificial RDKit tests include
individually passing probes with colliding real fragments. They do not validate
real-receptor accuracy or 10k–100k/30-minute throughput on 16 cores/64 GB.

## Readable SMARTS lines in MCS logs (2026-10-25)

**Confirmed user request:** immediately follow each `MCS SMARTS` and
`MCS SMARTS summary` line with an additional readable SMARTS representation.
For display only, relax the generic ring predicates as in the existing summary
and render simple atomic-number queries using element symbols, e.g. `[#6]` as
`[C,c]`, retaining both aromatic and aliphatic alternatives. Preserve complex
atom conditions, isotope/charge/chirality/map annotations and connectivity.
Keep the original lines, computational SMARTS, saved snapshots, files and all
scientific matching/docking/generation behavior unchanged.

## Return deleted populations to Generate during supervision (2026-10-25)

**Confirmed user request:** when the current generated iteration has no compounds
because its population was deleted, return from a later pending stage to Generate.
Check at stage boundaries and after downstream pending workers; rebuild the normal
sequential stage queue for that same iteration. Recognize deletion using the
existing zero-row plus durable prior-population evidence predicate. A nonempty
population with zero druglike passes does not trigger regeneration. Preserve
`--once` behavior and iteration-0 reference scheduling.

The driver only redirects independent workers. Generate owns all cleanup through
the existing stage locks, native-job reconciliation, archived iteration directory,
SQLite/WAL backup and transactional metadata reset. Unknown/live jobs, partial
deletions, missing ownership and later dependent compounds retain their blockers.
A frozen MD selection keeps its recovery ownership and prevents automatic rerouting
or reset even if its compounds were deleted. No scores, native jobs or other
iterations are reset by the supervisor. Existing supervisors need a graceful
restart to load this driver change.

## MD-GBSA readiness before source-file preparation (2026-10-24)

**Implementation repair for the reported iteration-7 failure:** before preparing
new MD work, check persisted upstream completion and require at least one finite
Prime result in an eligible completed state. Share the eligible-state/finite-score
predicate with the atomic selection transaction. Check before opening/hashing the
Prime complex file, uploading helpers, remote compatibility checks or any launch.
The supervisor reports the same eligibility blocker for an unsaved MD selection.

An iteration with all compounds rejected by drug likeness or failed upstream
remains blocked with an explicit no-eligible-Prime-results reason, rather than
raising a misleading missing-coordinate-file traceback. Do not create an empty
selection, mark MD complete, relax filters, regenerate compounds or advance the
iteration. Enough valid preceding elites remain mandatory for new generation.
Existing saved MD selections bypass this new-work preflight and retain native
recovery, immutable membership and protocols even when current eligibility or
configuration changes. Eligible new work still requires the verified final Prime
coordinates and existing compatibility checks; SQLite rechecks readiness and
freezes/claims the ranking atomically after compatibility validation.

## Combichem timeout rejection and continued halving (2026-10-24)

**Confirmed user change:** for new automatic ranked combichem snapshots in
iteration N>1, reject a timed-out MCS attempt and continue with the highest-ranked
floor half, including `2 -> 1`. At one elite, use the existing validated terminal
sidechain replacement and actual per-compound scaffold provenance. This
supersedes stopping on timeouts in the earlier ranked-elite and search-budget
policies; it does not change the configured per-search timeout.

Distinguish RDKit cancellation using `MCSSearchTimeoutError`, a `RuntimeError`
subclass. Discard the partial MCS completely. Record `status=mcs_timeout`, subset
IDs/count, `timeout_seconds`, failure message and `mcs_smarts=null` in the attempt
history of the accepted immutable snapshot. Log the rejection while searching
and its timeout/discard evidence on creation/resume. New ranked snapshots use
`elite_mcs_policy=ranked_halving_v2`; saved v1 snapshots remain unchanged and are
never recomputed to adopt this change.

Invalid/empty MCS results and unrelated failures still stop. Reference/iteration-1
inference, explicit/fixed cores and LibInvent behavior retain their error policy.
Preserve all preceding/fixed core, attachment and decomposition validation,
completion gates, scores, saved cuts and native jobs. A timeout rejection does
not establish a maximum MCS or scientific accuracy of the resulting compounds.

## Configurable MCS search budget (2026-10-24)

**Implementation repair for the reported iteration-7 timeout:** expose
`mcs-timeout` in the project TOML as a positive integer in seconds (default 60),
rejecting booleans, floats, strings and nonpositive values. Apply the configured
budget to each new reference/elite MCS search; do not overwrite it during runtime
initialization. The former timeout error named unsupported CLI flags; report the
TOML setting and supported explicit generation-core override instead.

Log each ranked combichem subset size, its search budget and rejection/acceptance
before continuing, so a completed all-elite search cannot conceal a later subset
timeout. Chemical validation remains unchanged. Canceled searches never use
their partial MCS; the later confirmed combichem timeout policy above permits
ranked subset reduction, while other inference paths still stop.
Saved scaffold snapshots, scientific results and native jobs remain unchanged.
New workers reload the TOML budget; already running searches keep their budget.
A longer timeout does not guarantee completion or establish scientific accuracy.

## Configurable positive MD snapshot count (2026-10-23)

**Confirmed user request:** remove Graft's artificial 20–100 snapshot limit.
`md-gbsa-snapshots` accepts any positive integer, with default 20 and no configured
upper bound. Reject zero, negative values, booleans, floats and strings. This is
Graft validation, not a Prime minimum-size requirement.

For two or more snapshots, preserve distinct evenly spaced frames in the configured
production analysis window. For one snapshot, select the final production frame.
Still reject incomplete trajectories and requests exceeding available distinct
frames. A single observation stores its energy as the mean and `std=0.0` as an
explicit storage convention; this does not estimate sampling uncertainty. With
multiple observations (including replicas), keep the sample standard deviation.
Apply identical statistics in native collection, ensemble merging and DB validation.
Default protocols, existing immutable selections, deployed remote helpers, live
jobs and scientific results remain unchanged; new counts apply to new selections.

## Restart recovery of missing final-iteration GBSA scores (2026-10-23)

**Confirmed user request, clarified to resume only the final calculation:** on
restart, resume the latest existing iteration (including 0) at its last entered
GBSA stage. A frozen MD selection or even one finite MD-GBSA score establishes MD
as that stage. Do not backfill any missing Prime scores in that cycle, including
those of other compounds without MD scores; retire stale Prime retry intents.
Only missing selected MD results are retried. Otherwise resume Prime or Amber if
already entered; retain the normal full sequence for a new iteration.

When Prime is the last stage, retry membership follows its final configured top-N
(all references for iteration 0). MD membership stays in the immutable saved
selection. Keep native recovery of earlier live/uncertain submissions and claims;
skip earlier completed workers. Respect disabled Prime and explicitly requested
other iterations. Unselected compounds and upstream failures are not new targets.
Existing successful scores remain intact. Earlier-cycle MD results do not disable
Prime for a newly entered cycle. This clarification supersedes retrying both
Prime and MD failures after the current cycle has already entered MD.

The supervisor records durable SQLite retry intents only for terminal failures in
the corresponding stage, once per restart. Existing pending/running work follows
normal recovery; workers alone verify and rearm failed calculations. An unfinished
intent gates stage completion and is resumed after a crash, without generating a
new retry on every worker poll. A repeated terminal failure waits for another
supervisor restart. Missing/ambiguous JobIds or any live/unknown native parent or
child block reset for reconciliation.

Workers preserve old failure evidence and native journals. MD retries archive only
the failed phase with a durable, idempotent move plan. A failed snapshot Prime job
reuses completed MD and prepared frames; failed MD or trajectory analysis reruns
MD using the same frozen protocol. Successful replicas and other compounds remain
unchanged. Legacy frozen remote helpers need no replacement. This recovery policy
supersedes terminal failures being permanently skipped on supervisor restart; it
does not establish scientific validity of a repeated calculation.

## Combichem ranked-elite MCS reduction (2026-10-23)

**Confirmed user request, superseding the earlier automatic combichem fallback:**
for each new automatic combichem iteration N>1, sort the selected N-1 elites by
its active score, then ID. Infer the MCS of all elites first. If it does not
safely extend the preceding generation core, repeat on the highest-ranked floor
half, stopping at one: e.g. `10 -> 5 -> 2 -> 1`, or `7 -> 3 -> 1`.

A multi-elite candidate must have strictly more retained heavy atoms and contain
the previous retained core. Compare chemical graphs after removing attachment
dummies, independent of atom maps, serialization order and SMARTS ring-query
spelling. Require valid terminal single-bond attachments, the fixed docking core,
and successful decomposition of every elite in that candidate subset. A valid
extension is accepted immediately; otherwise halve again. Non-single boundaries
and zero attachments reject that attempt. Invalid MCS errors still stop.
The later confirmed timeout policy above rejects canceled attempts and halves
again, without using an incomplete search.

At one elite, use the existing terminal-sidechain replacement protocol rather
than a whole-molecule MCS. Preserve actual per-compound scaffold provenance for
this parent and the existing saved-cut/empty-batch recovery. Missing/incompatible
history still stops. This does not guarantee MW or ROT increases every cycle.

The configured elite count is unchanged; only the MCS input prefix shrinks.
Persist the complete ranked ID list, actual subset IDs, each attempt's count,
SMARTS and outcome, and the accepted scaffold in the immutable iteration
snapshot. The original policy recorded `elite_mcs_policy=ranked_halving_v1`;
new snapshots use v2 under the confirmed timeout-rejection policy above.
Log the reduction on creation/resume.
Explicitly supplied/fixed saved cores, iteration 1, mol2mol/LibInvent behavior,
prior restarts, docking protocols, scores/results/jobs and all previously saved
iteration scaffolds remain unchanged. Apply this policy only to new snapshots.

## Optional Prime and Glide elite mode (2026-10-23)

**Confirmed user request:** support strict boolean `amber-gbsa = false` and
`prime-gbsa = false`, and select elites using Glide when Prime is disabled.
Prime defaults to false; enable new calculations explicitly with `prime-gbsa = true` (2026-11-29 user request). `amber-gbsa` aliases `amber_gbsa` and the legacy
`amber-gbsa-enabled`; conflicting aliases are errors. `md-gbsa=true` requires
Prime enabled for new MD work; the current combichem project disables MD too.

With Prime off, finish the full generation/druglike/LigPrep/Glide population,
retire saved upstream submissions and require enough finite docking scores.
Select exactly the preceding iteration's lowest finite Glide scores, breaking
ties by compound ID. Continue to use `prime-gbsa-elite-count` for the elite count
(default 10); it is not a requirement to calculate Prime. New generation snapshots
record `elite_score_source=glide`; saved snapshots retain their selection source.
LibInvent still starts TL from the original prior, validates decomposition and
vocabulary, and exports a distinct `glide_score` column. Never write docking
scores into Prime/MD score columns. Terminal downstream GBSA failures do not
invalidate a retained finite final docking score in this explicitly chosen mode.
The docking constraint and constrained SP pose selection remain unchanged.

The driver omits disabled new Amber/Prime work, including unscored reference
calculations, but recovers existing Amber manifests, Prime submissions/claims,
and frozen MD work before advancing. Disabling a flag never cancels native jobs
or deletes results. Uncertain/orphan claims remain blocked for reconciliation;
no automatic reset. New FEP exports use docking scores in Glide mode, with no
unfinished-Prime requirement; existing frozen FEP selections/imports are retained.
Restart an existing driver once after changing Amber/Prime switches; MD's existing
runtime opt-in handling remains supported. This mode explicitly supersedes the
GBSA-required generation baseline when `prime-gbsa=false`; default GBSA behavior
remains unchanged. Glide ranking alone is not validated as an affinity estimate.

```toml
amber-gbsa = false
prime-gbsa = false
md-gbsa = false
prime-gbsa-elite-count = 10
```

## Automatic combichem boundary recovery (2026-10-23)

**Implementation repair for the reported blocked run:** an automatically inferred
MCS can end at a carbonyl carbon, placing a C=O double bond across the generation
boundary. Never convert that bond to a single bond or discard the offending
elite. For a new automatic combichem iteration N>1 only, reuse exactly N-1's
saved scaffold through the existing validation: valid terminal single-bond
attachments, containment of its generation core and the fixed docking core,
and successful decomposition of every selected elite. Missing/incompatible
history still stops. Explicitly supplied cores and iteration 1 still reject
non-single boundaries. Record `fallback_reason=non_single_attachment_boundary`,
attempted MCS, preceding iteration and current elite IDs in the immutable snapshot;
log the fallback on creation/resume. Existing snapshots, results, jobs and
scientific bond orders remain unchanged. This execution repair does not establish
that the resulting scaffold improves target affinity.

## Optional Desmond / Prime MD-GBSA (2026-10-21)

**Confirmed user requirements, implemented:** strict boolean TOML `md-gbsa`
(default `false`) enables `prime_gbsa -> md-gbsa -> FEP` for generated iterations
and `prime_gbsa -> md-gbsa` for iteration-0 reference compounds.
Without this flag, legacy scheduling/ranking remains unchanged. Saved MD work is
recovered even if the flag is subsequently disabled; an existing frozen MD
policy continues to govern that iteration's downstream selection.

**Iteration-0 scheduling repair (2026-10-22, user-requested):** references also
run optional MD after all reference Prime calculations retire. Apply the same
finite-Prime ranking and input ratio/count (default best half), using final
optimized Prime complexes. References with imported finite Prime scores are
eligible. No generation, LigPrep, Glide or FEP is added to iteration 0. The
supervisor completes pending reference MD before advancing to generated work;
saved selections recover even with the flag disabled. Preserve all scores,
reference identities, native jobs and frozen protocols. Existing drivers must
restart to load this repair; no running process or job is reset automatically.

After the final Prime candidate set and all saved upstream jobs retire, freeze
finite completed Prime results in ascending score/ID order: the best half
(rounded up), or `md-gbsa-input-count` when supplied. Freeze ownership, protocol,
remote paths, source/helper hashes and candidate IDs in one SQLite transaction.
Do not refill failures or change this selection when TOML/ranking changes.
**EGFR configuration update (2026-10-22, user-requested):** both active EGFR
project TOMLs explicitly set `md-gbsa-input-count = 20`, overriding the 50%
ratio. Select the best 20 finite eligible Prime results (all if fewer than 20).
This applies to new selections, including iteration 0; frozen selections and
submitted work remain unchanged.
Use the published final optimized per-ligand Prime receptor/ligand pair, preserving
`CMPID_<id>` and original atom IDs, bonds, ligand identity and ions/metals/cofactors.
Unsupported parameters or identity changes fail that compound; no silent removal.

**Implemented scientific protocol, not a user-validated accuracy claim:**
OPLS4, SPC water, orthorhombic 10 Å buffer, neutralization and 0.15 M NaCl;
installed Desmond standard NPT relaxation (160 ps in the verified installation),
then configurable additional equilibration (default 1 ns), then separate
unrestrained NPT production (300 K, 1.01325 bar; default 5 ns, configurable to
20 ns or other positive durations). One replica by default; replicas use distinct
seeds. Select a configurable positive number of distinct frames (default 20,
no fixed upper bound) from the final 80% of production, excluding equilibration.
For two or more frames, retain evenly spaced selection; for one, use the final
production frame. Retain original receptor components
and remove only solvent/ions added by the builder. Record ligand RMSD after
receptor-backbone alignment; do not invent a convergence claim or independence
of correlated frames. Prime uses verified native `-job_type ENERGY -frozen`
single-point calculations with explicit ligand identity and no minimization.
Store every frame score/time/RMSD, native journals, replica means, ensemble mean,
sample standard deviation (not SEM) and snapshot count. Publish only a complete,
finite ensemble across every requested replica.

SQLite stores `md_gbsa_score`, `md_gbsa_std`, `md_gbsa_snapshots`, immutable
`iteration_md_gbsa_selection` and `compound_md_gbsa_result`; preserve Prime scores.
The immediately preceding iteration's MD mean exclusively ranks elites and FEP
when that iteration has an MD policy (or MD is enabled). No Prime fallback for
missing MD results. Old frozen FEP selections are preserved; exporting them under
a newly added MD policy requires explicit reconciliation. Imports still honor the
original frozen FEP selection. Enough finite MD elites remain mandatory for TL,
which still starts from the original LibInvent prior.

Desmond runs through native `slurm-gpu`, one GPU per umbrella workflow, up to
`md-gbsa-gpus` (default/cap 20) active tasks in this project. Prime snapshot batches
run through `slurm-cpu` with at most `min(7, md-gbsa-cpus)` concurrent native jobs
(default CPU budget 384, existing seven-job ceiling retained). Ensembles queue
behind other active Prime work. A shared local submission mutex and durable SSH
registry extend Glide/Prime fencing across the local and Slurm JobServers.
Unknown launches and unavailable JobServers block resubmission/advancement.
Persist intent before submission, recover exact JobIds, require terminal native
parent/children and validated output before publishing; a zero launcher exit or
cached file alone never proves completion. Native checkpoints/output remain in
the frozen remote workspace; restart reconnects, never blindly restarts dynamics.
Confirmed native failure preserves checkpoints for operator-directed recovery.

Use `graft md-gbsa project.toml --iteration N` or the normal supervisor. Local
artifacts use `09-md_gbsa`; new FEP artifacts following it use `10-fep`. Preserve
existing `09-fep`/legacy directories and all saved job paths. Enabling MD for an
existing project backfills the latest completed generated iteration before the
next generation; it does not schedule MD for every historical iteration.


**Runtime opt-in repair (2026-10-21):** workers reload TOML independently. A
driver launched with MD disabled can otherwise reach FEP after MD is enabled,
then retry FEP forever because its original stage list omits MD. The supervisor
now rereads the MD flag at stage boundaries and before retrying blocked FEP,
inserts an independent MD worker after Prime/before FEP when needed, and waits
for persisted MD completion. Saved MD selections still recover when disabled;
no worker invokes another worker, no scores/jobs are reset, and frozen protocols
remain unchanged. A driver already running older code requires one graceful
restart; changing files cannot replace functions already loaded in that process.

**External evidence (isolated smoke, not production or 5 ns validation):**
on 2026-10-21, an optimized EGFR pair completed 160 ps standard relaxation,
2 ps extra equilibration and 2 ps production using GPU Desmond on Slurm `gpu56`,
Slurm job `99331`; the native log identifies `gdesmond`, GPU device 0 and CUDA.
Twenty distinct production snapshots passed atom/connectivity validation.
Prime snapshot scoring completed through `slurm-cpu` on `cpu2`, Slurm parent
`99332`, with 20 finite energies: mean −86.16107092256735 kcal/mol and sample
standard deviation 2.526891884724623 kcal/mol. Both native parents and all returned
children were verified terminal; both parents were DONE. The real ensemble was
stored in a separate validation SQLite DB and selected through the MD elite/FEP
APIs while preserving the copied Prime score (−83.11457050598983). Production DB
was opened read-only. Evidence: `examples/egfr-mol2mol/output/analysis/`
`md-gbsa-smoke-20261021T121655Z/validated-slurm-2026-1/verification.json`, with
snapshot TSV, terminal JobServer records and logs; native data remain in a
dedicated remote workspace. These numbers validate execution/collection, not
a converged affinity estimate.
The site JobServer is **2026-1, API v1.19.4**; installed 2026-3 client API v1.21.2
(and 2026-2 v1.20.5) cannot launch against it. Smoke execution explicitly used
`/share/opt/schrodinger/2026-1`. Default configured suite remains 2026-3; preflight
rejects this mismatch before claiming compounds. Set an explicitly compatible
`md-gbsa-schrodinger` or upgrade the site server; never silently downgrade or
restart a production JobServer. Full 5/20 ns accuracy/convergence remains unverified.

**Regression evidence:** 1,184 full-suite tests passed; an additional deleted-MD
recovery regression was subsequently included in a 74-test targeted pass.
Editable installation, syntax/import checks and diff whitespace checks passed.
An intermittent concurrent first-open WAL transition observed during testing was
fixed with bounded BUSY/LOCKED retries within the existing 30-second limit; other
SQLite errors propagate and close the connection.

Configuration example (remote paths remain remote):

```toml
md-gbsa = true
md-gbsa-production-ns = 5.0
md-gbsa-equilibration-ns = 1.0
md-gbsa-snapshots = 20
md-gbsa-analysis-start-fraction = 0.2
md-gbsa-input-ratio = 0.5
md-gbsa-input-count = 20  # overrides ratio
md-gbsa-replicates = 1
md-gbsa-seed = 20261021
md-gbsa-gpus = 20
md-gbsa-cpus = 384
md-gbsa-ssh-host = "slurm"
md-gbsa-gpu-host = "slurm-gpu"
md-gbsa-cpu-host = "slurm-cpu"
md-gbsa-schrodinger = "/share/opt/schrodinger/2026-1" # explicitly tested site version
md-gbsa-remote-work-dir = "/homes1/chchae/graft-md-gbsa-runs"
```

## Confirmed calculation naming (2026-10-21)

The user requested fresh projects and waived compatibility with prior work for
this rename. All Prime stage identifiers now use `prime_gbsa`, including
`prime_gbsa_score`, `prime_gbsa_running`, `prime_gbsa_done`, failure stage
`prime_gbsa`, CLI `graft prime_gbsa`, and directory `08-prime_gbsa`.
The user subsequently requested the same corrected spelling everywhere,
including Python module names, states, CLI, TOML, manifests and output paths.
TOML uses `prime-gbsa-input-count`, `prime-gbsa-flexdist`,
`prime-gbsa-license-retry-seconds`, and `prime-gbsa-license-retries`.
Other renamed Prime keys are `prime-gbsa-elite-count`, `prime-gbsa-receptor`,
and `prime-gbsa-cpus`. Internal Python settings retain `prime_gbsa_*`.
Native job basenames are `ligprep`, `glide`, and `prime_gbsa`; new Amber
Slurm names are `amber-<UUID>` without `graft-` or `run-`.
The external executable `prime_mmgbsa`, vendor Maestro property names such as
`r_psp_MMGBSA_dG_Bind`, and native JobServer recognition remain unchanged.
This is a naming change; selection, scientific parameters, seven-job Prime
limit, submission fencing, and completion/recovery checks remain in force.
No existing results, jobs, or project directories were deleted by this change.


## Confirmed numbered output layout (2026-10-21)

For new iteration workspaces, format iteration numbers with a minimum of two
digits: `iter00`, `iter01`, `iter02`, …, `iter10`, …, `iter100`.
Use fixed stage directory names in execution order:
`01-scaffold`, `02-generate` (both LibInvent and combichem), `03-druglike`,
`04-synthetic_feasibility`, `05-ligprep`, `06-glide`, `07-amber_gbsa`,
`08-prime_gbsa`, optional `09-md_gbsa`, then `10-fep` when MD is present
(or `09-fep` without MD). Earlier optional stages retain their assigned numbers when skipped.
These paths supersede unnumbered output examples elsewhere in this document for
new work. The default Amber receptor is `<out-dir>/iter00/08-prime_gbsa/receptor.maegz`.
Explicit configured input paths retain their meaning.

Preserve existing legacy iteration/stage paths for restart, saved JobIds, native
launch directories and source fingerprints; do not rename production artifacts.
For iterations >=10, existing unnumbered stage children identify legacy layout.
New stages in a legacy iteration retain that layout. Mixed legacy/new iterations
must both participate in resource admission, manifest recovery, readiness and
completion checks. Duplicate old/new trees for the same iteration or stage must
stop with a reconciliation error rather than silently ignoring saved work.
Use the selected iteration basename for `.previous/<iteration>-<timestamp>`
archives. Scientific calculations, SQLite states and scheduling do not change.


## Evidence, authority, and scope

This specification was reconstructed on 2026-10-12 from the user-supplied development instructions, repository `AGENTS.md`, `docs/DEVELOPMENT_HANDOFF.md`, source, tests, `pyproject.toml`, README, and current EGFR configuration. The complete historical development conversation was unavailable. Working-tree changes, including uncommitted queue timing and concise pose-merge logging, were reviewed.

The following distinction applies throughout:

- **Confirmed constraints:** explicitly stated development requirements in the user-supplied instructions and repository guidance, consolidated under section 1.
- **Documented baseline:** behavior specified by the current handoff and corroborated by code/tests, described in sections 2–12. Preserve it for compatibility, but its historical user adoption is not independently verified. An implementation detail is not automatically a scientific requirement.
- **Unresolved or proposed:** listed in section 14. Do not treat these as approved additions or silently resolve conflicts.

The Amber screening change in section 15 supersedes docking-based Prime selection when enabled; other projects retain the documented Prime-only baseline. Explicit later user decisions supersede this document. When evidence conflicts and no later user decision is available, record the conflict and preserve the documented baseline while seeking clarification for work that depends on it. This document does not authorize new production calculations.

The later confirmed workflow in section 16 supersedes earlier selection/count
baselines for new iterations; preserve the historical policy for saved work.
Section 17 supersedes individual Prime buffering for new submissions; retain
legacy queue recovery.

## 1. Confirmed purpose and constraints

Graft performs iterative congeneric lead optimization around a known scaffold/core using REINVENT4/LibInvent, LigPrep, reference-guided constrained Glide, MM-GBSA, and optional FEP staging. SQLite is the workflow source of truth.

Workers are separate subprocesses. Each inspects SQLite, atomically claims eligible work, performs calculation, persists results, updates compound state, and exits. Workers do not invoke or coordinate directly with other workers. The driver supervises; it must not become a monolithic scientific calculation workflow.

One `compound` row represents one original molecule, not each LigPrep state. Preserve `CMPID_<SQLite compound id>` in calculation structures. Use one state column and centralized definitions; retain failure diagnostics. SQLite uses WAL, busy timeout, and foreign keys. Claims and transitions are atomic; migrations never discard results.

For REINVENT4 generation, iteration 1 samples the original LibInvent prior. Later iterations perform short TL from that original prior, rather than recursively fine-tuning the preceding TL model. Preserve scaffold dummy `[*]` versus decoration dummy `*`. Before TL, validate decomposed elite pairs against the configured original prior vocabulary; exclude unsupported-token pairs from training only, record their IDs/reasons, and preserve database compounds and scientific results. A vocabulary lookup failure must stop TL rather than bypass validation. The optional combichem generator described in section 6 assembles local sidechains without REINVENT or TL.

Select the reference pose with highest Morgan radius-2/2048-bit Tanimoto among MCS-compatible iteration-0 references. MCS determines the constrained core; similarity determines the reference pose. Across LigPrep states, retain the minimum Glide score and its corresponding pose. Preserve validated scientific behavior and never invent external program options.

Persist completed Glide reference groups immediately. MM-GBSA waits for target-count and all LigPrep/Glide processing, including retryable upstream work. Select the final docking top-N (or Amber-ranked top-N when section 15 screening is enabled) and atomically check readiness/rank/claim. Calculate only compounds without existing GBSA results. Later LibInvent elite selection uses GBSA results; sufficient valid results are required before generating the next iteration.

LigPrep defaults: pH 7.4, tolerance 1.0, Epik maximum states 2, maximum stereoisomers 1. Do not pass `-r 1` to Schrödinger 2026-3; it is interpreted as `-retain` in this environment.

FEP is optional and disabled by default. Until a production protocol is defined, support candidate export and score import rather than automated FEP+ calculations.

Each target has separate TOML, DB, inputs, and outputs, sharing the installed package. Local relative configuration paths resolve against the TOML directory.

## 2. Environment and components — documented baseline

- Package `graft`, observed version `0.1.0`, Python >=3.11, setuptools>=70, `src/` layout, CLI entry point `graft.cli:main`.
- Normal Python dependencies: RDKit, NumPy, scikit-learn and threadpoolctl (the latter three support diagnostic projection/statistics). Standard-library SQLite, TOML, subprocess, CSV/JSON/gzip, and POSIX file locking support workflow management. Pytest supplies tests.
- Production: Linux, Schrödinger Suite 2026-3, JobServer/observer, SLURM, CPU compute hosts. macOS development is mentioned; Windows support is not established.
- REINVENT4/LibInvent and optional AiZynthFinder run in separately provisioned local or SSH environments. They and Schrödinger are external dependencies, not ordinary Graft pip dependencies. REINVENT sampling/TL currently select `cuda:0`.
- Exact RDKit, REINVENT4, AiZynthFinder, PyTorch/CUDA versions and environment locks are not pinned in the reviewed files.
- Schrödinger resolution: stage `--schrodinger`, then `SCHRODINGER`, then `/home1/schrodinger/2026-3`. `run` currently has no `--schrodinger`; use the environment variable.

Responsibilities: `config.py` configuration; `database.py` SQL/claims/locks; `states.py` state definitions; `driver.py` supervision; `stages/` independent entry points; `chemistry/` scaffold/similarity/SA; remote adapters SSH transport; recovery modules durable native submissions; `prime_gbsa_queue.py` individual-job queue; `schrodinger_guard.py` submission fencing. `_core.py` retains substantial prototype calculation logic and compatibility wrappers. Module placement is an engineering direction, not a requirement to reproduce internal duplication.

## 3. Configuration and project isolation — documented baseline

Current project format is flat TOML. Required keys: `dock-grid`, `reference-pose`, `out-dir`, `target-count`, `max-iteration`, `host`. REINVENT4 additionally requires `libinvent-prior` and `sample-size`. With `sidechain-library`, combichem needs no prior/REINVENT runtime and uses `sample-size` as a positive assembly-batch size (omission default 3000).

`project` defaults to the TOML filename stem. Database location is `<out-dir>/<project>.sqlite`. On first use, if only the legacy DB beside the TOML exists, copy it using SQLite backup, including committed WAL results; preserve the original. An existing output DB takes precedence and is never overwritten. Driver/stage/migration lock files and WAL/SHM reside beside the output DB.

Expand and resolve local paths against the TOML directory. SSH prior/env/work/config paths are absolute paths on the remote host and must not be resolved locally. CLI result-import paths resolve against shell cwd.

Current `examples/egfr.toml`:

```toml
libinvent-prior = "/home1/astrazeneca/REINVENT/priors/libinvent.prior"
reinvent-ssh-host = "tensor"
reinvent-remote-env = "/home1/astrazeneca/REINVENT/env"
reinvent-remote-work-dir = "/home1/astrazeneca/REINVENT/graft-runs"
reference-pose = "./input/egfr-ligands-docked.maegz"
reference-mcs = "c1nc(N[*:0])c2cc(-c3ccc([*:1])cc3)[nH]c2n1"
dock-grid = "./input/egfr-grid.zip"
out-dir = "./output"
sample-size = 3000
target-count = 1000
max-iteration = 100
host = "t41-cpu:128"
ligprep-cpus = 64
glide-cpus = 96
tail-timeout = 300
glide-job-timeout = 1800
elite-tl-epochs = 3
amber_gbsa = false
amber-cpus = 124
amber-keep-count = 200
amber-ssh-host = "t41"
amber-remote-env = "/home1/amber26/envs/AmberTools26"
amber-conda-init = "/home1/amber26/miniforge3/etc/profile.d/conda.sh"
amber-remote-work-dir = "/home1/chchae/graft-amber-runs"
amber-receptor = "./output/iter00/08-prime_gbsa/receptor.maegz"
amber-charge-method = "bcc"
amber-ssh-config = "/home1/chchae/.ssh/config"
# prime-gbsa-input-count omitted: 200 without Amber, 50 with Amber
prime-gbsa-elite-count = 20
prime-gbsa-license-retry-seconds = 300
prime-gbsa-license-retries = 3
ligprep-ph = 7.4
ligprep-pht = 1.0
ligprep-max-states = 2
ligprep-max-stereo = 1
fep-enabled = false
fep-input-count = 10
synthetic-feasibility-enabled = false
aizynth-nproc = 8
aizynth-config = "/home1/astrazeneca/AiZynthFinder/policy_data/config.yml"
aizynth-ssh-host = "tensor"
aizynth-remote-env = "/home1/astrazeneca/AiZynthFinder/env"
aizynth-remote-work-dir = "/home1/astrazeneca/AiZynthFinder/graft-runs"
```

These are environment-specific values, not proof that the paths/hosts are accessible in another environment.

| Optional key | Observed loader default |
| --- | --- |
| `tail-timeout` | 300 seconds |
| `glide-job-timeout` | 1800 seconds; 0 disables |
| `elite-tl-epochs` | 3 |
| `prime-gbsa-input-count` | 200 |
| `prime-gbsa-elite-count` | 10 |
| `prime-gbsa-flexdist` | 0.0 Å (frozen receptor) |
| `fep-enabled`, `fep-input-count` | false, 20 |
| `synthetic-feasibility-enabled` | true |
| `aizynth-nproc`, `aizynth-cli` | 8, `aizynthcli` |
| `prime-gbsa-license-retry-seconds`, `prime-gbsa-license-retries` | 300, 3 |
| LigPrep pH/tolerance/states/stereo | 7.4 / 1.0 / 2 / 1 |

Synthetic assessment requires `aizynth-config` when enabled. CPU overrides and `aizynth-nproc` must be positive integers, job timeout nonnegative, retry count nonnegative, retry delay positive; reject bool as an integer for these validated settings. CPU overrides require one host entry. Bare hosts retain vendor defaults; explicit multiple-host slot counts are summed for LigPrep/Glide splitting. The legacy `prime-gbsa-cpus` setting does not increase the new queue ceiling. Legacy elite/diversity keys must not alter the current previous-iteration GBSA elite policy. A retained `ligprep-ring-confs` key does not authorize `-r 1`.

## 4. Database and state contract — documented baseline

Connection settings: `journal_mode=WAL`, `busy_timeout=30000`, `foreign_keys=ON`.

`compound`: `id INTEGER PRIMARY KEY AUTOINCREMENT`; unique non-null `name`; non-null `smiles`; integer `iteration` default 0; nullable real `dG_exp`, `docking_score`, `prime_gbsa_score`, `amber_gbsa_score`, `fep_score`, `sa_score`, `similarity`; nullable `synthetic_feasibility` restricted to 0/1; non-null `state`; nullable `failed_stage`, `failure_message`; nullable `similar_to` referencing `compound(id)`; creation/modification timestamps. Index iteration, state, and similar_to. The application ensures reference selection points to iteration 0.

States: `reference`, `generated`, `sa_rejected`, `synthetic_running`, `ligprep_running`, `ligprepped`, `glide_running`, `docked`, `amber_running`, `prime_gbsa_running`, `prime_gbsa_done`, `fep_running`, `fep_done`, `failed`.

Generated compounds start at `generated`; references start at `reference`, not through generation. Synthetic evaluation temporarily uses `synthetic_running`, normally returning to `generated` with assessment fields populated. Reference GBSA can use `prime_gbsa_running`/`prime_gbsa_done`. Export alone does not mean FEP completion. Permanent GBSA failures use `failed_stage="prime_gbsa"`; command name `prime_gbsa` is distinct.

Use write transactions such as `BEGIN IMMEDIATE` for claims. Schema upgrades preserve legacy columns and results, inferring state from legacy status/score fields only when initially adding state. Reinitialization never overwrites active or terminal state. Do not delete/rebuild a DB containing compounds but lacking references. Never reset all running claims indiscriminately.

## 5. Supervision and iteration gates — documented baseline

Current handoff, driver, and tests specify a single-thread, single-iteration supervisor. Select the iteration once and pass it explicitly to every worker. One stage subprocess runs at a time:

`generate → synthetic (enabled) → ligprep → glide → amber-gbsa (enabled) → prime_gbsa → fep export (enabled)`.

Exit after that iteration; do not automatically advance N+1. Default selection prioritizes missing/recoverable iteration-0 GBSA, otherwise oldest unfinished generated iteration, otherwise next new iteration. Explicit later iterations first process pending reference GBSA. Iteration 0 runs Amber GBSA (when enabled) before Prime MM-GBSA, using supplied reference poses without generation/LigPrep/Glide.

**Confirmed stage timing display:** after a supervised Generate, LigPrep, Glide docking,
Amber MM-GBSA or Prime MM-GBSA stage fully completes, print its total wall time in
`HH:MM:SS.s`. Persist per-iteration/per-stage start and verified finish in SQLite
`stage_timing`. Include queue waits, polling, recovery and downtime between
supervisor restarts. Worker exit zero alone cannot finish a timer: the existing
DB and external-submission completion checks must both pass. Failed, paused or
interrupted attempts retain the first start without a finish. Preserve the first
verified finish on reruns, and never modify scientific state/results for timing.
Prime recovery starts the Prime timer but cannot finish the final Prime stage.
**Confirmed pending timing display (2026-11-02):** MD-GBSA pending driver
lines also show `elapsed=HH:MM:SS.s` from the persisted iteration/stage
start, including waiting, polling and restart recovery, as Amber pending
lines already do. Reading elapsed time never finishes or resets the timer.
The start is the first supervised pass recorded by this implementation; work
before timing was introduced cannot be reconstructed from compound timestamps.
Per-worker invocation and per-native-job timings remain distinct from this total. One completion line also reports original-compound
result counts (ok/failed) and `wall/compound` (full stage wall time divided by
those counts, a throughput measure rather than individual runtime). Generate
counts retained molecules, excluding SA rejections; later failures do not erase
generation/LigPrep completion. Docking/GBSA counts finite scores and separately
attributes terminal failures to that stage. Prime completed single-compound queue
logs additionally supply native job mean/median/min/max and timing coverage;
Amber new remote results record monotonic per-compound elapsed seconds including
parameterization, minimization and scoring, excluding shared receptor setup and
executor waiting. Preserve cached results and old workers without adding missing
times. Missing/invalid timings display n/a or partial coverage, never zero or
estimated per-compound runtimes. Grouped LigPrep/Glide runtimes are not individual
compound timings. Diagnostic summaries never submit jobs or change scientific
results, claims, readiness or completion checks.

Driver/stage locks prevent duplicate local workers. Exit status 0 is insufficient: check DB completion, saved submissions, and native parent/child terminal state. Retry only the incomplete stage. `--once` stops at the first failed/incomplete stage. Default poll delay is 30 seconds; MM-GBSA delay is capped at 5 seconds. Native queries/download/extraction add to observed refill delay. Ctrl-C/SIGTERM stops local supervision responsively while preserving external submission recovery.

LigPrep requires target-count, finished generation worker, and enabled synthetic assessment. Glide waits for all LigPrep work, including retryable work, and upstream worker exit. MM-GBSA requires finished upstream processing. Terminal failures count as processed; retryable work and Glide tail timeouts do not.

N+1 generation requires all preceding iterations to satisfy completion: target-count; no unfinished upstream work; no `prime_gbsa_running`; each final selected top-N compound (Amber-ranked when enabled) has a finite Prime GBSA score or terminal failure; at least `prime-gbsa-elite-count` finite GBSA results. Explicit generation cannot bypass the gate. Top-N-excluded compounds need no GBSA. Ending an individual driver iteration does not itself require enough elites for a next generation.

## 6. References, MCS, scaffold, and generation — documented baseline

**Confirmed clean iteration start (2026-10-20 user change):** before the first
generation of a new iteration, clear any preexisting `output/iterN/` content from
the active calculation path, after the preceding-iteration/elite gates pass and
before publishing scaffolds or generation inputs. Preserve scientific artifacts
by moving the entire orphaned directory to `output/.previous/iterN-<timestamp>/`
and recreate an empty `iterN`. Never consume that archive as calculation input.
Do not alter SQLite compounds, results, saved scaffold/pools/cursors or iteration 0.
Existing compounds, scaffold/combichem/selection/batch records establish a resume
and prevent whole-directory cleanup. Add `iteration_workspace(iteration,
prepared_at)` non-destructively and checkpoint preparation before generation,
including absent/empty directories. This also protects zero-row retries before a
scaffold is saved; stage/iteration timing alone does not establish prior work.

Perform cleanup only inside the generation stage lock. Before moving anything,
check native active jobs and saved/logged JobIds, including parent/child terminal
status. Lookup failures, live/unknown jobs, uncertain launches, unresolved Prime
queues, Amber manifests or REINVENT remote-run markers retain all files and stop
generation for reconciliation. Do not infer completion from cached output or
local remote-status snapshots. Protect configured inputs/DB under `iterN` by
stopping rather than relocating them; refuse iteration/archive root symlinks.
Same-iteration restarts retain working data; existing stage-level cleanup still
applies when starting new LigPrep/Glide/Prime calculations. The archive preserves
results and diagnostics; it does not reclaim disk space.

**Confirmed combichem addition (2026-10-20 user interview):** a nonempty local
`sidechain-library = "./input/edges-50k.smi"` selects combichem; omission retains
REINVENT4. Resolve the library against the TOML directory. Keep the same
generation worker, SQLite state model, completion gates and downstream
synthetic/SA/LigPrep/constrained Glide/optional Amber/Prime processing.
Combichem performs no REINVENT sampling, TL or prior-vocabulary lookup.

Reuse the existing supplied elite/core policy, reference bootstrap, preceding
finite Prime elite selection, fixed-core option and immutable scaffold recovery.
Combichem accepts one or more explicitly supplied terminal dummy attachments.
For dummy-free supplied or inferred cores, use every detected external attachment
position, rather than the LibInvent top-two restriction. A single position is
valid; zero positions may use the same validated N-1 scaffold fallback for a
new automatic core, with one or more labelled attachments and all elites
decomposable. Preserve the fixed docking core. Reject non-single attachment
boundaries. Existing LibInvent behavior, including its two-attachment requirement,
remains unchanged. Record the generation method in new scaffold snapshots and
reject a generator switch within a saved unfinished iteration; downstream stages
restore the saved core regardless of the current generator setting.

**Confirmed single-elite combichem terminal replacement (2026-10-20 user change):**
For new iteration N>1 with exactly one selected finite Prime elite and no
effective supplied core or pinned fixed scaffold, skip automatic MCS extraction.
This supersedes the former whole-elite C-H expansion policy. Require exactly
N-1's valid saved generation core/scaffold, containing the fixed docking core,
and successful decomposition of the connected elite against that scaffold.
For symmetric attachment environments, validate alternative RDKit atom matches
rather than rejecting the elite after only the first match. Keep the first valid
decomposition and use that exact atom mapping for terminal-sidechain cut selection;
undeclared branches, overlapping decorators and multiple core contacts remain
invalid. Preserve already saved snapshots, cuts and scientific results.
Preserve its number of attachments and their labels 0..K-1, where K is the
attachment count. Map each attachment to its own external elite sidechain.
**Implementation choice:** enumerate non-ring single bonds in that sidechain,
including its original core/sidechain boundary. A candidate must disconnect a
nonempty distal component entirely within that sidechain, leaving all previous
core atoms connected on the retained side. Choose one candidate uniformly per
attachment, remove the complete distal component and replace its bond with a
terminal single-bond dummy carrying that attachment's label. Whole-sidechain
replacement at its original boundary is allowed; internal branches and whole
terminal rings may be removed, but never split a ring or cut a multiple bond.
No C-H position or growth-only fallback is required. Do not pool sidechains or
borrow another sidechain's cut to fill missing positions; stop on incompatible
input or an attachment without a valid cut. Preserve charge, isotopes and
specified stereochemistry in retained atoms, the saved preceding core and the
fixed docking constraint. The new generation query describes only the retained
heavy-atom core. New library fragments replace the removed terminal pieces.

Persist source `single_elite_sidechain_replacement`, elite ID, canonical elite
SMILES (`replacement_elite_smiles`), per-label candidate cuts
(`replacement_candidates`), selected cuts (`replacement_cuts`) and
`replacement_from_iteration` in the immutable SQLite scaffold snapshot.
Each cut records its bond index, retained/distal atom indices and all removed
atom indices, referring to the recorded canonical elite SMILES. Store lists in
attachment-label order and resume without recomputing or randomizing the choice.
Preserve every existing snapshot, including old `single_elite_sidechain_expansion`
snapshots with singular/plural expansion metadata, compounds, pools, cursors,
scores and submissions. The replacement policy applies only to new snapshots;
an exhausted saved iteration is not silently reset. Keep completion and configured
elite-count gates, supplied/fixed-core precedence, initial reference bootstrap,
multi-elite combichem, library sampling, RO5/QED/SA filters and REINVENT4 behavior.
Replacement permits smaller compounds but does not guarantee RO5 acceptance or
that the finite Cartesian pool reaches target-count.

**Confirmed sidechain size option (2026-10-20 user change):** optional TOML
`sidechain-max-heavy-atoms = 10` restricts newly drawn library pools to fragments
with at most 10 heavy atoms, before weighted sampling. Accept positive integers
only; omission means no size limit. Count all elements with atomic number >1,
excluding hydrogen isotopes and attachment dummies. The limit applies to each
incoming library fragment, not the assembled molecule or any retained elite
sidechain segment. Record oversize fragments in `sidechain_rejected.tsv`; stop
if no eligible fragments remain. Pin the limit in the iteration's saved combichem
plan and retain it across restarts, pool refills and attachment retries. Legacy
plans without the setting remain unlimited. TOML changes affect new iteration
plans only; preserve existing compounds, pools, cursors and scientific results.

Read the library's first whitespace-delimited field as SMILES (optional trailing
name is ignored). Accept valid connected molecules with exactly one terminal
`*`/`[*]` and a single bond to a heavy atom. Carbon-free fragments are allowed.
Preserve charge, elements and specified stereochemistry. Canonicalize/deduplicate;
skip invalid, disconnected, multi-ended or duplicate fragments and
record their source line/SMILES/reason. Stop if no eligible fragments remain.
Independently draw at most 1000 unique eligible sidechains per attachment,
without replacement within a site; reuse across sites is allowed. Favor smaller
fragments and draw fresh pools for each new iteration and refill round, restoring
the active saved pools on restart. **Implementation choice:** weighted sampling without replacement
uses weight `1/heavy_atoms`, where dummy atoms and hydrogens do not count.

Use the full Cartesian product of these pools as the candidate space. Process
it lazily in bounded batches until the existing filtered `target-count` is met;
do not allocate the complete product or implicitly sample a smaller product.
**Confirmed stopping policy (user choice A):** stop traversal as soon as the
filtered generated population reaches `target-count`. The full Cartesian
product is the candidate space; unvisited combinations need not be assembled
or scored. The current batch may finish, with database insertion capped at the
remaining target. Final SA-ratio selection still follows the existing policy.
**Implementation choice:** a random offset and coprime stride permute Cartesian
indices reproducibly. Remove matched scaffold/sidechain dummies and join their
neighbors by single bonds using RDKit molzip; sanitize products and retain
isomeric SMILES. Record attempted combination indices, sidechain source lines and
assembly outcomes, followed by the existing per-batch descriptor/druglikeness
reports. Preserve DB-wide uniqueness, full-batch RO5/QED/SA preselection and final
SA-ratio selection. Zero-insertion batches advance to the next combinations.
**Confirmed pool-refill policy (2026-10-20 user change):** when the current
Cartesian product is exhausted below target, keep every compound, scientific
result, scaffold and completed batch. Independently draw fresh sidechain pools
with the same weighting and up-to-1000-per-attachment rule, save a new round and
continue until target-count. Cross-round pool/combination overlap is allowed;
DB-wide compound uniqueness and the unchanged RO5/QED/SA filters still apply.
This supersedes stopping merely because a sampled pool is exhausted. If every
pool already contains the entire eligible library, a redraw cannot add new
combinations: report incomplete exhaustion rather than loop over that full space.
A changed/missing library blocks creation of a new round while preserving state;
active committed rounds resume without needing the library file.

SQLite `iteration_combichem` stores the active immutable round's pools, seed,
source library path/SHA256, scaffold, weighting, Cartesian ordering and batch
size, plus a separate TEXT cursor. New plans have `round=0`; legacy plans without
round metadata are round 0 and keep their original payload. On refill, one
`BEGIN IMMEDIATE` transaction verifies exhaustion (or the confirmed empty-batch
retry threshold below) and target shortage, archives
the exact previous plan/cursor in non-destructively added
`iteration_combichem_history(iteration,round,plan,next_index)` with primary key
`(iteration,round)`, and installs the next numbered plan with cursor zero.
Concurrent refill attempts return the already installed round rather than replace
it. Keep the saved scaffold (except an authorized attachment retry), library
identity/path, attachment labels, weighting and batch size. Pool drawing/loading is outside the transaction; commit the new
plan before assembling anything from it. Crash/restart reuses the committed plan.
Commit insertions and cursor advancement together, checking round identity as
well as batch bounds/cursor so an older round's batch cannot apply to a new round.
Legacy two-value progress is accepted only in round 0. Same-round committed-batch
replay cannot readmit rejected rows. Retain all active/archive records on failure;
refill appends a round rather than resetting an exhausted iteration or its results.

**Confirmed attachment retry after empty batches (2026-10-20 user choice):**
For adaptive single-elite terminal-replacement scaffolds, switch attachment
positions after 10 consecutive committed generation batches insert zero new
compounds. A batch is up to `sample-size` combinations, including the shorter
last batch of a pool. Count zero insertions after assembly, validity, duplicate
and RO5/QED/SA preselection; a committed insertion of even one compound resets
the streak. Carry it across ordinary pool refills and restarts. Uncommitted
errors/interruption and replayed batches do not count. Track new commits only;
legacy reports/cursors cannot establish an earlier streak and start at zero.

Choose uniformly from the original saved elite's untried combinations of valid
per-label terminal cuts. Retain the same elite, preceding core, docking core,
attachment count/labels and chemical validation; never repeat a tried cut tuple.
Stop incomplete if all combinations have been tried. This applies to saved and
new adaptive replacement snapshots, including an already partly generated
iteration; fixed/supplied cores and multi-elite MCS scaffolds retain their policy.
At the threshold, a still-partial round may be archived with its actual cursor
and unused combinations preserved; create a new numbered round with fresh pools
and the new attachment selection. Preserve every compound and scientific result.
The immutable `iteration_scaffold` remains the original base snapshot. Each
changed round stores `base_scaffold_smiles`, `attachment_revision`, and its full
`attachment_selection` (query/scaffold, source elite, candidate/selected cuts and
preceding iteration). Ordinary pool refills copy this selection/revision.
Publish each changed round's scaffold metadata and show its actual scaffold in
round logs. Resume the exact committed variant without reselecting attachments.

Non-destructively add `combichem_batch` with iteration, round, TEXT start/end,
attachment revision, inserted count, commit-order ID and unique batch identity.
Commit this outcome with compound insertion and cursor advancement; count the
trailing zero outcomes for the active attachment revision. SQLite verifies the
10-batch threshold, target shortage, original elite/candidate provenance and
untried cuts inside the same transaction that archives/installs the round.
Concurrent changes install one round. Record each new compound's producing round
in `combichem_compound_origin` (compound FK with delete cascade); if it becomes a
single elite in the next cycle, use that round's actual saved scaffold from the
active/history plans rather than guessing from the base iteration snapshot.
Legacy compounds with no origin retain the base-snapshot interpretation. Missing
recorded provenance stops rather than guessing. Old replacement snapshots with
literal dummy atoms in a mistakenly serialized generation query derive the
intended retained-core query from their saved concrete scaffold for matching;
never rewrite the old snapshot or its scientific results.

Round 0 retains legacy artifacts in `iterN/combichem/`; later rounds write plans,
sidechain exclusions, assembly CSV/TSV and druglikeness reports in
`iterN/combichem/round-NNNNNN/` to avoid overwriting earlier batches. SQLite remains
the source of truth. Stop creating rounds/assembling combinations at target-count,
then apply the existing descriptor backfill and SA-ratio selection. Finite
libraries/chemical filters still do not guarantee enough acceptable compounds.
No production docking/GBSA or target-ranking validation follows from RDKit tests.

Import iteration-0 ligands from multi-structure MAEGZ via Schrödinger `utilities/structconvert` to SDF and RDKit canonical isomeric SMILES. Titles become names; empty titles use `REF_<four-digit index>`. Reject duplicate titles and zero usable references. Diagnose unreadable structures; the current receptor guard skips structures with >200 heavy atoms. Preserve experimental values and finite preexisting reference GBSA.

Reference properties: docking `r_i_docking_score`/`docking_score`; experimental `r_csv_dG\_exp`/`r_csv_dG_exp`/`dG_exp`/`r_user_dG_exp`/`r_i_dG_exp` (first readable numeric value, in this order); GBSA `r_psp_MMGBSA_dG_Bind`/`r_psp_MMGBSA_dG_Bind(NS)`/`prime_gbsa_score`. Nonfinite reference GBSA is unscored. No experimental-unit conversion is specified.

Scaffold cases: infer MCS and attachments when no core supplied; add attachment sites to a supplied dummy-free core; accept a complete scaffold with `[*:0]` and `[*:1]` without adding dummy atoms again. Exclude incompatible references from pose candidates; no compatible reference is an error.

**Confirmed generation/docking MCS inputs (2026-10-14, latest user update):**
`reference-mcs` defines the fixed docking constraint from iteration-0 references.
It must be a valid nonempty SMARTS matching an original pose, but needs no
LibInvent attachment points. When omitted, infer the docking MCS from those
references. Persist it in row 0; later generation inputs never replace it.
Iteration 0 uses supplied reference poses and does not perform generation.

**Confirmed fixed-generation flag (2026-10-14):** optional TOML
`elite-mcs-fixed` is a strict boolean, default `false`. With `true`, reuse the
first chosen generation MCS **and its attachment-bearing scaffold** for later
new cycles. Persist `elite_mcs_fixed=true` and `fixed_from_iteration` in each
new generation snapshot. Reuse the first prior fixed snapshot on restart or
subsequent cycles; changing/removing TOML `elite-mcs` cannot replace that pinned
core. When enabling fixed mode after the same supplied input was already used,
reuse its original saved scaffold rather than redetermining attachment sites.
Without explicit `elite-mcs`, fixed mode can pin the saved initial fallback;
if no supplied/fallback input exists, pin the normally inferred first core.
With `false`, use the adaptive policy below: apply an unconsumed supplied input
once, then recompute from preceding elites on every new cycle. Turning fixed
mode off affects new snapshots only; existing snapshots/jobs remain immutable.
Re-enabling fixed mode reuses its previously pinned scaffold. Fixed mode still
uses immediately preceding elites (for TL from the original prior in REINVENT4), obeys
completion/decomposition gates, and retains the iteration-0 docking constraint.
Logs identify fixed cores as `fixed elite-mcs from iteration N`.

Optional TOML `elite-mcs` is a nonempty SMARTS string used for generation.
The `run` and `generate` commands (including the TOML-only supervisor shorthand)
also accept `--elite-mcs 'SMARTS'`. This invocation's CLI value takes precedence
over TOML without editing it. The supervisor forwards the override only to
generation workers, including retries. Existing snapshots and fixed cores remain
immutable; the same one-time application policy applies to CLI and TOML values.
The following describes the default adaptive mode (`elite-mcs-fixed=false`).
Apply it once to the first new generation snapshot started with that value,
even when the iteration number is greater than 1. Starting at iteration 3 uses
it for iteration 3 TL/sampling; iteration 4 derives its MCS from iteration 3
elites. **Confirmed fallback:** when `elite-mcs` is absent, use `reference-mcs`
as the project's first generation effective elite MCS, once. Existing preceding
generated compounds or scaffold snapshots, including legacy rows without the
application marker, establish that bootstrap generation has already occurred.
Therefore missing `elite-mcs` in a continuing project uses preceding-iteration
elites rather than reapplying the reference fallback. Record this bootstrap
default as `initial_elite_mcs` in the iteration-0 snapshot when initializing the
cores; row 0 does not consume the one-time generation application. A saved
iteration-0 fallback is retained across later reference TOML changes. An explicit
`elite-mcs` for a new generation takes precedence. If both are absent, infer
the first generation MCS from iteration-0 references. Subsequent new iterations
N>1 infer their generation MCS/scaffold from exactly the selected
`prime-gbsa-elite-count` finite Prime elites of N-1 (20 in EGFR), after existing
completion gates. Supplied later-generation cores use those same elites for
attachment analysis and TL. Do not infer from all compounds or pooled history.

**Confirmed attachment fallback (2026-10-19):** for a new iteration N>1,
if automatic generation MCS inference succeeds but finds fewer than two attachment
boundaries, validate and reuse exactly N-1's SQLite-saved generation core and
attachment-bearing scaffold. Require a valid saved core/scaffold, exactly two
terminal single-bond dummy attachments labelled 0 and 1, containment of both the
saved generation core and the fixed docking core, and successful decomposition
of every selected N-1 elite. Do not replace or silently drop elites. Missing or
incompatible previous scaffolds stop generation; do not search older snapshots
or guess a smaller core. User-supplied effective cores, initial generation,
MCS timeout/invalid results and other scaffold errors retain their error behavior
except for the later confirmed ranked combichem timeout-rejection policy above.
Record source `previous_iteration_scaffold_fallback`, current elite `source_ids`,
`fallback_from_iteration`, `fallback_reason` and `attempted_mcs_smarts` in the
new immutable snapshot. Do not copy the previous input's application marker.
Log the fallback on creation/resume; resumes reuse the saved choice without
recomputing. Preserve completion gates, fixed-core pinning, original-prior TL,
prior-vocabulary preflight, docking constraints and all existing snapshots/results/jobs.

**Two-attachment automatic MCS adjustment (2026-10-21):** the user delegated
selection of a safe policy for automatic MCS cores with more than two attachment
boundaries. For new automatic LibInvent generation snapshots in N>1, count
external bonds, including multiple bonds leaving the same core atom, before
choosing attachments. Do not silently select two sites and leave other branches
unrepresented. Validate exactly N-1's saved two-attachment scaffold against the
fixed docking core and all selected elites; missing/incompatible history stops
without saving a new snapshot.

Implementation choice under that delegation: preserve the previous retained
core and its two attachment labels. In the highest-ranked elite, consider
inferred-MCS embeddings containing that retained core and extend each attachment
along single-bond, acyclic, nonbranching common prefixes only. Stop before a
branch, ring, multiple bond, the inferred-MCS boundary, or a terminal atom that
would consume the entire decorator. Prefer the largest verified candidate,
using canonical scaffold SMILES to break ties. This is a conservative linear
extension rule, not a globally maximal two-boundary MCS search or a distance-only
site selection. It never deletes a dummy while leaving an undeclared branch.

Require exact canonical isomeric molecule recovery after decomposition and
reassembly for every selected elite, including the previous scaffold used as
fallback. Preserve the fixed docking core. If no extension passes, reuse the
validated preceding scaffold with `fallback_reason=excess_attachment_sites`.
Persist adjusted cores as `source=previous_attachment_guided_mcs`, with
`attachment_from_iteration`, `attempted_mcs_smarts`, `attempted_attachment_count`
and all current elite IDs. Fallbacks also record the attempted core/count.
This policy supersedes the earlier no-shrink rule only for excessive boundaries
in new automatic N>1 LibInvent cores. It does not change supplied cores,
iteration 1, already pinned fixed cores, saved snapshots, combichem, elite
selection, original-prior TL, vocabulary checks or completion gates. New fixed
mode may pin the normally adjusted first choice; later resumes reuse it.
Validation covers molecular graph decomposition/reassembly, not new target
ranking, real TL/sampling or docking/GBSA calculations.

Persist the effective supplied value as `supplied_elite_mcs` in the immutable
SQLite generation snapshot. Resumes, failed TL/sampling and replenishment reuse
that snapshot; unchanged TOML values do not reapply the input each cycle. A new
supplied value applies once at the next new generation snapshot. Existing
snapshots/jobs remain unchanged. Old snapshots without the explicit application
marker do not consume a newly explicit `elite-mcs`, but do establish prior
generation for the reference fallback. Use the generation scaffold for
both TL and sampling. Nearest-reference filtering and core mapping use the
fixed docking constraint, not the generation MCS. Generation scaffolds must
contain that constraint and support LibInvent attachments/decomposition; an
expanded generation core need not match an original pose. Insufficient compatible
TL pairs still stop generation; the new input cannot bypass prior completion gates.

Persist the automatic core, scaffold, source and input IDs once in SQLite
`iteration_scaffold`; row 0 stores the fixed docking core (legacy rows may also retain a scaffold), and
rows N store generation scaffolds plus `docking_mcs_smarts`.
Publish derivative files in `iterN/scaffold/`, including separate
`mcs.smarts` (generation) and `docking_mcs.smarts` (docking); also publish
the initial `output/docking_mcs.smarts` from row 0.
**Confirmed MCS logging (2026-10-14):** at the default `log_level=1`,
show `[MCS] Initial docking constraint: <SMARTS>` and
`[MCS] Iteration N generation core (<source>): <SMARTS>` when a scaffold
is created or restored in generation, including completed-generation resumes.
**Confirmed log update (2026-10-16):** generation also prints
`[MCS] Iteration N generation scaffold SMILES: <stored scaffold_smiles>` beside
the generation SMARTS. Use the recorded attachment-bearing LibInvent scaffold,
without converting query SMARTS into a guessed molecule. Glide prints docking
constraints only (including preserved legacy constraints); suppress its generation
core and scaffold SMILES summaries. These are reporting changes only.
For readable generation logs, omit generic atom `&R`/`&!R` and bond
`&@`/`&!@` predicates from the display string when the result parses as SMARTS.
Label changed strings `generation core summary` to distinguish a relaxed display
from the actual query. Preserve chirality and specific ring-count expressions.
Automatic MCS extraction also prints `MCS SMARTS summary` immediately after
`MCS SMARTS`, using the same display simplification even if attachment analysis fails.
Full SMARTS remain in SQLite and `iterN/scaffold/mcs.smarts`; MCS search,
scientific matching and the docking constraint retain the original conditions.
The supervisor
must retain these summaries before the work-start marker and on idle workers,
without marking an idle worker active or starting calculation timers.
When an older iteration preserves a different Glide core, label that constraint
separately. Reporting saved cores must not recompute MCS or change scores/jobs. For `user_elite_mcs` snapshots, log the source as
`saved elite-mcs`, with `absent from current TOML` or `current TOML differs`
when appropriate. The label describes stored provenance, not current input.
Removing/changing a TOML input does not replace an existing generation snapshot.
Resume/replenish the same iteration from that snapshot, never recomputing
its core beneath compounds or live jobs. Existing pre-upgrade iterations
retain their original project-level `mcs.smarts` and
`libinvent_scaffold.smi`; missing originals require restoration rather than
recalculation. Saved older iteration snapshots lacking `docking_mcs_smarts`
retain the generation core they already used for docking; never change live
or uncertain jobs. New iterations use the separated-core policy.
The original reference pose library remains unchanged: the fixed docking
constraint must match at least one original pose, with no unconstrained fallback. MCS timeout,
empty/invalid core and fewer than two input molecules remain errors. Insufficient
attachment sites stop generation unless the validated previous-scaffold fallback
above succeeds. RDKit's bare map-zero dummy is serialized explicitly as
`[*:0]` before the established scaffold/decoration vocabulary conversion.

Observed automatic MCS settings: at least two input ligands; timeout 60 seconds; threshold 1.0; maximize bonds; element atom comparison; bond-order comparison; ring matches ring only; complete rings for both atoms and bonds; no valence matching. The atom-level complete-ring setting excludes isolated substituent-ring atoms that otherwise break scaffold sanitization or single-bond LibInvent decomposition. Apply this correction only to new automatic MCS searches; supplied cores and saved snapshots remain unchanged. Invalid, empty, or timed-out MCS is an error. Do not invent CLI flags from old diagnostic wording. Exact attachment heuristics require scientific regression fixtures/source, not arbitrary replacement.

Iteration 1 samples original prior. Later iterations select finite GBSA elites from exactly N-1, ascending GBSA then docking score then ID, decompose into scaffold/decorators, and train from original prior. Unusable decompositions are diagnosed; at least two usable pairs are needed. Pair files are `scaffold<TAB>decorators`; shuffle seed 12345; validation approximately 20%, at least one, leaving training rows. Preserve dummy vocabulary and attachment ordering; verify decomposition/reassembly.

Observed REINVENT settings: sampling `run_type="sampling"`, `device="cuda:0"`, unique molecules and randomized SMILES, `num_smiles=sample-size`; TL `run_type="transfer_learning"`, CUDA 0, epochs and save interval equal `elite-tl-epochs`, batch size 16, num_refs 0, sample batch size 100, standardize/randomize true, randomize_all false, internal diversity true. These are compatibility settings, not independently established universal optima.

TL vocabulary preflight runs in the configured REINVENT runtime: local Python or the SSH host's environment Python, loading the original prior on CPU. Use its token pattern and both true scaffold/decoration vocabularies, plus the installed input reader's column restrictions. Filter before train/validation splitting; record exclusions in `elite_skipped.tsv` and vocabulary metadata in `elite_vocabulary.json`. Do not change molecule strings, database rows, score fields, elite ranking, or select replacement elites implicitly. Keep the minimum of two usable pairs; stop with a diagnostic if filtering leaves fewer.

Read generated CSV, reject invalid/empty RDKit molecules, canonicalize isomeric
SMILES, and remove internal and DB-wide duplicates (including references).
**Confirmed druglikeness preselection (2026-10-16):** calculate all 16 RDKit
properties for that valid novel batch before capping it at `target-count` or
inserting rows. Apply the user-supplied `filter_druglike` policy: for N inputs,
keep at most `ceil(N/2)` molecules with `rdk_ro5_violations<=1`, ranked by QED
descending and SA ascending. Equal QED/SA ties retain input order. The quota is
half of all valid novel inputs, not half of the RO5-passing subset. Do not relax
RO5 or fill the quota with failing molecules when too few pass. Return results
in original input order, annotating `druglike_selected` and rejection reason
`ro5_violations` or `qed_rank` (None for selected inputs).

In one SQLite write transaction, recheck DB-wide duplicates and the current
iteration count, then insert passing molecules in their original input order
up to the remaining iteration target, together with all computed properties.
The final target cap preserves that input order; it does not rerank the passing
half a second time. Names follow `GEN_I<iteration:02d>_<sequence:06d>`; structure
titles use CMPID. Keep one row per admitted original molecule; preselection
rejects are not inserted into `compound`. Save all valid novel batch inputs,
16 properties and selection/reason in unique `druglike_selection-<timestamp>.csv`
reports beside `generated.csv`; `batch_index` identifies the batch input, not a
SQLite/CMPID identifier. Reports describe preselection before the final DB cap.
Sampling CSV remains intact; property failures create no partially inserted
batch. New rows already contain descriptors, avoiding a second calculation.
Retain existing compounds/results and backfill missing legacy properties only.
Repeat sampling within an underfilled iteration; zero druglike insertions while
under target is an error. The existing later SA acceptance filter remains a
separate gate, controlled by `sa-accepted-ratio` (default .75).

**Confirmed local SA scoring change (2026-10-14; calculation order superseded
by druglikeness preselection above):** the generation worker calculates the unmodified RDKit bundled
SA score for every missing `sa_score` in that iteration, independently of the
AiZynthFinder switch. Re-running an explicitly selected completed generation
iteration also backfills missing scores. `sa-score-cpus` is a positive integer
(default 1); local process count is capped by CPU affinity/availability and batch
size. Calculation processes receive molecular inputs only; the generation worker writes
the validated values through `database.py`. Preselection scoring failures retain
the sampling CSV; legacy property-backfill failures retain existing compounds for retry. Existing scores, workflow states, failure details and other
scientific results are preserved. No remote SA calculation is enabled by this change.

**Confirmed RDKit property extension (2026-10-16):** after sampling, calculate
the following properties for every valid novel input before druglikeness
preselection. Store them in nullable `compound` columns for molecules admitted
to the DB, before the later SA acceptance filter:

| Field | Type / calculation |
| --- | --- |
| `rdk_sa_score` | REAL; unmodified bundled RDKit SA score, 1–10 |
| `rdk_qed` | REAL; default RDKit weighted QED |
| `rdk_mw` | REAL; average molecular weight, `Descriptors.MolWt` (g/mol) |
| `rdk_clogp` | REAL; Wildman–Crippen `MolLogP` |
| `rdk_tpsa` | REAL; RDKit default TPSA (Å²; default excludes S/P contributions) |
| `rdk_hbd`, `rdk_hba` | INTEGER; RDKit Lipinski donor/acceptor counts |
| `rdk_rotatable_bonds` | INTEGER; explicit RDKit Strict definition |
| `rdk_formal_charge` | INTEGER; signed total formal charge |
| `rdk_heavy_atoms` | INTEGER; number of nonhydrogen atoms |
| `rdk_aromatic_rings` | INTEGER; RDKit aromatic ring count |
| `rdk_fraction_csp3` | REAL; fraction of carbon atoms that are sp3 |
| `rdk_ro5_violations` | INTEGER 0–4; count MW>500, cLogP>5, HBD>5, HBA>10 |
| `rdk_veber_pass` | INTEGER 0/1; strict rotatable bonds<=10 AND TPSA<=140 |
| `rdk_pains_alerts` | INTEGER; count of matching RDKit PAINS A/B/C catalog entries |
| `rdk_brenk_alerts` | INTEGER; count of matching RDKit BRENK catalog entries |

Use original generated SMILES, without salt stripping, neutralization or LigPrep
state selection. Alerts count matched filter types, not substructure occurrences;
zero means no match in that catalog. RO5/QED/SA participate in the preselection
above; Veber and alerts are stored/report-only and add no rejection rules. `sa-score-cpus` now controls the whole property batch;
subprocesses receive SMILES and an optional existing SA value and never write DB.
Calculate the batch before committing through `database.py`; invalid inputs/results
retain sampling inputs and existing rows for retry without partial batch writes.

Add fields non-destructively; copy existing valid legacy `sa_score` into missing
`rdk_sa_score`. Retain `sa_score` as a compatibility alias, and fill missing aliases
in either direction, including synthetic SA imports. Never overwrite an existing
value or scientific state/failure diagnostic. SA ranking uses `rdk_sa_score`, with
legacy fallback for unbackfilled rows. Existing frozen acceptance selections stay
unchanged. An explicit generation rerun backfills missing properties even at target
count and on completed/rejected rows; it does not resample completed iterations or
recalculate nonmissing properties.

**Confirmed reference property extension (2026-10-16):** initial reference import
also computes all 16 `rdk_` properties from the imported original SMILES. Opening
an existing project backfills missing iteration-0 properties from DB SMILES,
without requiring the original MAEGZ again. Use `sa-score-cpus` and the same
local RDKit calculator; calculate the whole missing batch before committing.
Preserve existing property values, the legacy SA alias, IDs, states, failure
records and scientific scores. A failed batch retains reference rows for retry.
References are measured only: apply neither druglikeness selection nor SA
acceptance filtering, and never create an iteration-0 acceptance selection.
Definitions: [RDKit descriptors](https://www.rdkit.org/docs/source/rdkit.Chem.rdMolDescriptors.html),
[filter catalogs](https://rdkit.org/docs/source/rdkit.Chem.rdfiltercatalog.html),
[Lipinski](https://doi.org/10.1016/S0169-409X(96)00423-1),
[Veber](https://pubmed.ncbi.nlm.nih.gov/12036371/).

**Confirmed SA acceptance filter (2026-10-14, latest user update):** after
the full generated iteration reaches `target-count` and all SA scores are valid,
accept the lowest-SA-score fraction configured by `sa-accepted-ratio` (default
0.75; a finite number with `0 < ratio <= 1`). Rank by SA score ascending, then
compound ID; keep `ceil(compound_count * ratio)` compounds. `target-count` still
counts compounds admitted after druglikeness preselection, before SA filtering. Store excluded rows and scores
in state `sa_rejected`; they do not enter synthetic assessment, LigPrep, Glide
or GBSA, and count as processed for completion gates. Freeze the ratio/counts
in SQLite `iteration_sa_selection` and commit rejected states in that same write
transaction. Resumes and TOML changes retain the saved selection. Underfilled
batches are scored but not filtered until the full population is available.
Iteration 0 is exempt. Existing iterations that already started downstream work
or contain scientific results/failures retain their prior population; never reset
those jobs or results to apply this new filter. Ratio 1 accepts every compound.
The SA heuristic is a selection criterion, not proof of a feasible synthesis route.

## 7. Local/SSH execution and synthetic assessment — documented baseline

Local adapters invoke installed `reinvent`/`aizynthcli`. SSH adapters keep SQLite local, use noninteractive authentication and normal host-key checks, unique remote directories, and remote env/bin executables. Upload required inputs, retain exact remote configuration and diagnostic logs, download successful outputs through temporary files and atomic rename. Failed remote commands must not import stale local results. Remote files remain for diagnosis. SSH mode does not require a local installation of the remote calculator.

**Implementation compatibility (2026-10-18):** LibInvent TL runs through a
standalone launcher in the selected REINVENT environment, uploaded alongside SSH
inputs. It restores the encoder's documented `(batch, sequence, dimensions)`
output and `(layers, batch, dimensions)` hidden/cell shapes after upstream
squeezing. This supports singleton training/validation batches and singleton
final batches without duplicating/dropping pairs, changing the split, skipping
TL, or modifying the installed REINVENT package. Original-prior selection,
vocabulary checks and all completion gates remain unchanged. Tests exercise
actual optional REINVENT encoder/decoder forward/backward passes; they do not
establish end-to-end production training or scientific ranking quality.

Synthetic assessment runs after generation before LigPrep when enabled. AiZynthFinder YAML supplies policy and stock; default `--nproc 8`. Store `NULL` for unassessed, 1 for at least one solved route, 0 for none within the configured search. Both 0 and 1 proceed to LigPrep; this is an assessment, not a filter, and 0 is not proof of impossibility.

JSON/JSON.gz input contains a `data` list, canonicalizable `target`, and either `number_of_solved_routes` or `is_solved`. Match by canonical SMILES in the selected iteration. Reject unknown/duplicate targets or conflicting existing assessments atomically; identical reimports are idempotent.

Compute RDKit bundled SA score locally (1–10, lower easier), saving before route search and preserving it if route search fails. Keep existing SA values, fill missing scores on reassessment/import, and do not rerun completed searches solely to backfill SA. Imports into docked/GBSA-complete/failed rows preserve scientific scores, workflow state, and failure details.

## 8. LigPrep and Glide — documented baseline

**Confirmed fresh-calculation file policy (2026-10-14):** starting new
LigPrep, Glide or Prime work must clear previous working artifacts before
rebuilding the inputs and submitting calculations. Move old artifacts out of the
active calculation path into a timestamped archive; never use a cached file
alone to complete new work. LigPrep verifies logged/saved parents and children
before clearing its old directory, and writes the current `CMPID_<id>` inputs
after cleanup. Glide treats newly LigPrepped groups as new work: retire verified
terminal records/results before fresh submission, even if input bytes match.
Prime rebuilds its PV and extracts its receptor from the current grid for every
new queue, unless an explicit receptor input is configured; preserve that input.
Completed score-bearing queue history remains available for final-coordinate
publication. Polling/restart of the same saved submission continues to recover
its original JobId without deleting its inputs. Live, unknown or uncertain jobs
block cleanup and duplicate submission. An entirely obsolete compound queue may
be archived only after every saved child is verified terminal or unsubmitted;
an active entry without a child identity remains unresolved. For an interrupted
child with `launching=true` and no JobId, run the existing interrupted-submission
reconciliation before deciding whether an obsolete queue can be archived.
Recover logged/native JobIds and verify all children terminate, or positively
establish no launch client, JobServer history or unexplained calculation
artifacts after the registration grace period. Never submit obsolete compounds
while reconciling that queue; failed/ambiguous queries retain it with the cause.

A LigPrep file with zero current mapped compounds is an input error, not proof
that all Glide molecules scientifically failed. Keep claims retryable and stop.
LigPrep may retry the historical exact `No LigPrep structures for reference group`
Glide failure when docking/Prime/FEP scores are all absent, preserving SA and
other scientific values; unrelated terminal failures remain terminal.


LigPrep normally uses one iteration job. Input rows are `<SMILES> CMPID_<id>`. Command shape:

```text
ligprep -ismi input.smi -omae ligprep.maegz -epik
  -We,-ph,7.4,-pht,1.0,-ms,2 -s 1 -HOST <host> [-NJOBS N] -WAIT
```

Save `ligprep_job.json` before launch; save JobId from output immediately while the existing WAIT command runs. Recover that exact job on restart, downloading only terminal output. Unknown launch/status prevents resubmission. Retain records until DB commits. Legacy logs need recoverable JobIds.

Glide groups prepared ligands by selected reference. Constrained SP input uses `POSE_OUTTYPE ligandlib`, `POSES_PER_LIG 1`, `USE_REF_LIGAND True`, `CORE_RESTRAIN True`, `CORECONS_FALLBACK False`, with reference pose and core mapping. Submit `glide <input> -HOST <host> [-NJOBS N] -OVERWRITE`, without WAIT. Explicit splitting preserves the scientific backend/constraints.

**Confirmed Glide allocation change (2026-10-14):** treat `glide-cpus`, or
the explicit host slot counts when omitted, as one shared resource budget
for the iteration's reference groups. The splitter records actual prepared
structure counts (including LigPrep states) in `ligprep_counts.json`.
Allocate at least one slot to each nonempty group when possible, then
distribute remaining slots in proportion to those counts with deterministic
integer remainders and a cap at the group's structure count. Older adapters
without this metadata use original compound counts. Set each new group's
`HOST` slots and `NJOBS` to its allocation. Equal-size groups therefore
approximate cores/reference-groups; large groups receive larger allocations.
Multiple explicit hosts retain their individual remaining-slot limits;
bare hosts retain vendor defaults because no explicit budget is known.

Recover and collect all existing groups before allocating new submissions.
Reserve the exact saved host requests for live/uncertain jobs; never resize,
cancel or resubmit them to fit a new budget. Missing/unknown requests or
legacy requests exceeding the current budget block new submissions until
those jobs terminate. If there are fewer available slots than groups,
launch larger groups first and defer the rest to later worker passes.
Deferred groups keep pending DB state and cannot release the MM-GBSA gate.
Log prepared counts and assigned `NJOBS`/`HOST` for each new submission.
This resource allocation changes no docking constraints, scientific input,
best-pose selection, immediate group persistence or submission fencing.

Each completed group publishes results immediately. Select minimum `r_i_docking_score` per CMPID and corresponding pose. Publish merged `best_poses.maegz` atomically before DB score commits. The merged file has one best pose per original compound.

Fingerprint `ligprep.maegz`. Changed or missing legacy fingerprints invalidate stale derived Glide files only when safe; preserve live/uncertain artifacts, SQLite results, and failed states. Save group `glide_job.json` before launch; recover authoritative jobs by launch directory ahead of old logs/outputs. All parent/descendant jobs must terminate before matching output import. A failed child log or cached pose does not permit duplicate submission.

Completion fraction defaults to 0.95. Tail timeout 300 seconds limits worker waiting only, never cancels jobs or releases the GBSA gate. Separate group job timeout 1800 seconds (0 disables) uses native start time, submission time fallback, across restarts. Checkpoint stop intent before `jsc stop --force` for live parent/children; keep running claims until all terminate; mark only unscored timed-out compounds terminal Glide failures. Preserve completed scores.

## 9. MM-GBSA — documented baseline

For generated iterations, check target-count and absence of all upstream states; rank by final Amber scores when section 15 is enabled, otherwise final docking scores, with stable ties; select top `prime-gbsa-input-count`, including already scored rows; atomically claim only unscored `docked` rows. Never claim `prime_gbsa_running` as new work. Preserve top-N ranking positions of existing scores.

Receptor comes from `prime-gbsa-receptor` when configured, otherwise from the grid archive. Input is receptor-first followed by corresponding best ligand poses. Preserve structure titles, properties, and coordinates when splitting.

New submissions use `compound_queue_v1`, manifest `iterN/prime_gbsa/prime_gbsa_job.json`, individual files/records under `queue-<timestamp>/CMPID_<id>/`, and receptor plus one ligand per Prime job:

```text
prime_mmgbsa <input.maegz> -OVERWRITE -HOST <bare-host> -NJOBS 1
```

Maximum seven active/uncertain jobs across all iterations of one project, including resource-waiting jobs. Host slots/legacy CPU settings cannot raise this ceiling. Multiple hosts are round-robin. Persist individual completed scores and refill released slots without waiting for the slowest job; workers exit after each queue pass. Separate jobs repeat free-receptor preparation under the same Prime settings.

**Confirmed optional receptor flexibility:** TOML `prime-gbsa-flexdist = 6.0`
enables whole-residue receptor flexibility within 6 Å of the individual ligand.
Accept finite nonnegative numbers, rejecting booleans/strings/nonfinite values.
Omission or zero retains the installed 2026-3 default: frozen receptor and flexible
ligand, with no new Prime command flags. Positive values use verified native
`-rflexdist <distance> -rflexgroup residue`. Also request `-out_type COMPLEX`
for positive values so native output retains optimized receptor coordinates;
the default PV output instead pairs the input receptor with optimized ligands.
Keep native compound identity, energy properties, score extraction and final
coordinate publication. This changes the selected scientific protocol, with no
speed or ranking-quality claim; do not recalculate/relabel existing scores.

Save `prime_gbsa_flexdist` in each newly created queue before preparing or submitting
jobs. Freeze this value for every member, including pending members, across
restart, refill and TOML changes. Queues without this metadata retain the legacy
zero/frozen protocol. An existing child's saved exact command always wins over
current configuration/queue command construction, including license recovery.
Legacy batch recovery also keeps its original command. Apply the option to new
reference queues and generated queues equally; preserve the seven-slot limit,
submission fencing and readiness gates. Local installed help/source, option
parsing and native ASL whole-residue selection were checked without submitting
Prime work. Flexible-mode minimization/energies have not been externally validated.

Prefer `r_psp_MMGBSA_dG_Bind`, then NS/property-name fallbacks. Accept only submitted IDs and finite scores. Preserve existing GBSA values. Commit score/state before queue checkpoint. Definitive new-job failure or terminal score absence fails only that compound. Explicit legacy atomtyping failure uses `failed_stage="prime_gbsa"`; ambiguous legacy failures remain retryable. Preserve other jobs/results.

License default is initial attempt plus three retries, 300-second delay. Backoff with no live/uncertain launch releases its slot; status/download failures or uncertain launches retain identity/slot. Under stage lock, reset only unscored running claims absent from saved submissions to `docked` (or `reference` for iteration 0). Recover saved jobs before new work.

Preserve old batch submissions/resource requests and scores; do not cancel them during migration. Legacy running-parent collection uses only matching DONE child immutable snapshots via `jsc tail-file`, not `jsc download` of a running parent; cache by parent/child JobId and validate IDs. Later parent failure never discards persisted child scores. Recover former streaming-policy work after docking completion. Archive obsolete legacy batch directories only with verified ended jobs and noncurrent membership; preserve mixed, live, uncertain, and obsolete individual queues for reconciliation.

Iteration 0 is exempt from generation/top-N counts: calculate all unscored eligible reference poses regardless of docking score. Map source names to DB IDs and rename calculation copies only. Preserve reference source identity/coordinates/experimental values. Same queue and recovery rules; terminal failures do not loop forever.

## 10. Submission fencing and interrupted launches — documented baseline

A launch-host, per-user shared submission mutex covers native JobServer check and launch across projects. Live opposing Glide/Prime parents or children, including orphan/duplicate jobs, block new submissions. Unknown/unavailable status blocks launch. While Glide blocks GBSA refill, collect already-submitted GBSA results normally. Same-kind grouping/queue concurrency remains supported.

Before Prime launch save host/start time; checkpoint JobId from each output line immediately. For launching-without-JobId, inspect surviving clients, `jsc list --any-status --launch-dir <directory> --id-only`, `jsc info --json`, and matching fresh log identities. An empty Slurm queue is not evidence of no submission. Guarded retry requires successful history lookup, no surviving client/unidentified artifact, and 60-second registration grace expiry. Preserve an audit copy and results. Unknown host, ambiguous history, or lookup failure stays pending.

## 11. FEP and CLI — documented baseline

FEP export selects lowest GBSA, ties by ID, top `fep-input-count`, writing `iterN/fep/fep_candidates.tsv` columns: `id`, `name`, `smiles`, `docking_score`, `prime_gbsa_score`, `fep_score`, `state`. Import TSV requires `id`, `fep_score`; reject out-of-candidate-set IDs, duplicates, and nonfinite values before updates. Valid imports set `fep_done`; current importer can update a selected candidate's existing FEP value. Export alone is the supervisor's completed final stage; no automated FEP calculation or wait is defined.

Commands below assume cwd `examples/`, an installed package, and available configured calculators:

```bash
graft run egfr.toml --iteration 0
graft run egfr.toml --iteration 1
graft egfr.toml --iteration 1
graft run egfr.toml --iteration 1 --once
graft run egfr.toml --iteration 1 --poll-interval 5
graft generate egfr.toml --iteration 1
graft synthetic-feasibility egfr.toml --iteration 1
graft ligprep egfr.toml --iteration 1
graft glide egfr.toml --iteration 1
graft prime_gbsa egfr.toml --iteration 1
graft fep egfr.toml --iteration 1
graft fep egfr.toml --iteration 1 --import-scores fep_scores.tsv
graft synthetic-feasibility egfr.toml --iteration 1 --import-results results.json.gz
graft status egfr.toml
```

Standalone modules also run as `python -m graft.stages.<module>`. Glide accepts poll interval, completion fraction (0.95), and tail timeout override. Starting another iteration requires another supervisor invocation. Explicit generated iterations are 1..max-iteration; supervisor additionally accepts 0.

Format-only synthetic result example (CCO is not an asserted EGFR candidate):

```json
{"data": [{"target": "CCO", "number_of_solved_routes": 1}]}
```

Format-only FEP input; replace ID with an eligible actual candidate and use literal tabs:

```text
id	fep_score
123	-8.2
```

## 12. Outputs and elapsed time — documented baseline

Output DB: `output/<project>.sqlite`. Iteration artifacts include `iter0/prime_gbsa/`, `iterN/reinvent/generated.csv`, sampling/TL TOML, `elite_selected.tsv`, `elite_train.smi`, `elite_valid.smi`, `TL_libinvent.model`, synthetic directory/results, LigPrep directory, Glide group files and `best_poses.maegz`, MM-GBSA queue/manifests, FEP candidate TSV, native logs, and SSH reproduction records. These are output contracts; score values depend on real calculations and are not supplied as fabricated expected results.

`status` reports iteration/state counts; docking/GBSA/FEP counts and minima; synthetic assessed and solved counts. Supervisor prints startup configuration once, suppresses repeated initialization noise, and prints concise idle skip reasons. **Confirmed console verbosity change (2026-10-13):** flat TOML `log_level` defaults to 1 (`log-level` is an alias; conflicting values are rejected). Accept integers >=1, excluding bool. Level 1 shows stage/iteration summaries and total completion times; level 2 also shows worker invocation timing and stage-internal progress; level >=3 displays individual compound/reference-group docking, Prime and external-command output. Amber native per-compound logs display at level >=3 after artifact download; they are not a live remote stream. Failure summaries and tracebacks remain visible at every level. This applies to supervised and standalone stages; filtering never changes result persistence, JobId checkpointing, queue refill or scientific state. Retain native logs and save suppressed helper-command output in `graft_commands.log` under the configured output directory (reference import) or the stage work directory (including generation); never use the project root for these logs. Save Prime launch output in `prime_launch.log`, and Glide launch output in `glide_launch.log` in the corresponding work directory. Concise pose-merge logging is an observed uncommitted change, not a scientific constraint.

**Confirmed terse MM-GBSA polling (2026-10-16):** each normal level-1 compound
queue pass prints one line containing iteration-wide `running` (PRIME_GBSA_RUNNING
compound rows) and `saved` (finite persisted GBSA scores), plus this queue's
`active`, `waiting`, project queue `limit`, and `scores updated` in that pass.
The running count includes queued waiting claims; saved includes earlier queues
and existing scores from the same iteration, not only this pass's new results.
Suppress repeated worker recovery/submitted messages and routine driver
still-running pending lines at level 1; retain them at level >=2. Quiet worker
starts must still emit the supervisor work marker and start invocation timing.
Failure, uncertain-launch, query/transfer and submission-blocking diagnostics
remain visible at every level. Legacy batches retain one running line when no
compound-queue summary is available. Completion checks, polling intervals,
seven-job refill and scientific state are unchanged.


Active invocation duration, including errors, is `HH:MM:SS.s`; keep idle polls concise. Distinguish native calculation time from worker duration. Queue manifests/archives store started_at/finished_at and report total wall time including waiting, collection, and restart downtime. Legacy queue start can be recovered from its nanosecond run-directory timestamp. This queue timing feature is present in reviewed uncommitted code/docs/tests.

Confirmed addition requested on 2026-10-12: after MM-GBSA completes, publish
`iterN/prime_gbsa/prime_gbsa_final.maegz` containing the native final structures from
successful results. Keep receptor and ligand entries, CMPID titles, coordinates
and native score properties unchanged; per-compound receptor structures remain
paired with their ligands. Merge completed queue manifests plus the finishing
queue, including each compound once, and exclude failed results. Publish through
a temporary MAEGZ and atomic rename before archiving the queue. A merge failure
retains the queue and committed scores for retry without calculation resubmission.
Missing successful native output is an error, not a reason to use docking/input
coordinates. Legacy completed batches copy their native output atomically to the
same final filename. This postprocessing does not launch new calculations.

SQLite `iteration_timing` stores start and verified finish. Pause/failure never marks finish. Preserve original start across restarts and first finish on reruns. For legacy iterations use earliest compound creation UTC and label estimated. Driver reports total including polling/recovery/downtime only after configured stage completion.

## 13. Implementation order, verification, and completion

1. Package/config/DB/state/locks/CLI: install/import, path isolation, atomic claims, duplicate-worker rejection, non-destructive migration including WAL.
2. Reference/scaffold/identity: title handling, three scaffold cases, MCS compatibility, dummy vocabulary, attachment decomposition/reassembly fixtures.
3. Generation/TL/local/SSH: valid novel insertions, target replenishment, original-prior restart, N-1 elites, stale-result rejection.
4. Synthetic/SA: nullable semantics, no filtering, idempotent atomic imports/backfills, preservation after local/remote failures.
5. LigPrep/Glide/recovery: parameters, identity/pose-score correspondence, immediate group publication, native completion, safe fingerprints, two distinct timeouts.
6. MM-GBSA/reference/legacy recovery: atomic final top-N, seven-slot cap, independent refill, commit ordering, license/status failure handling, reference eligibility, preserved legacy results.
7. Supervisor/FEP/logging/timing: shared explicit iteration, verified stage barriers, once/restart/signal behavior, one-iteration exit, reference-first handling, export/import, persistent timing.

Run in a Python >=3.11 environment with dependencies, from repository root:

```bash
python -m pip install -e .
python -m pytest
python -m compileall -q src tests
python -c "import graft; import graft.cli"
```

Regression criteria: concurrent claimers receive disjoint work; score-bearing compounds retain top-N positions; ties are stable; generation shortage/retryable upstream work blocks progression; enough elites alone cannot bypass unfinished top-N; nonfinite GBSA cannot supply elites; completed driver iteration need not have next-generation elite count; native child activity and uncertain submissions override exit 0/cached output; crash before/after JobId save and between DB commit/checkpoint does not duplicate work; tail timeout does not release GBSA; job timeout survives restart; one of seven completed jobs frees one slot immediately; individual failure preserves other results; reference GBSA works without docking; invalid synthetic/FEP imports do not partially update; timing survives restarts and never finishes paused work.

External validation requires an authorized small isolated project using the installed calculator versions. Check source/output titles, one best pose per compound, coordinates and native score properties against SQLite, plus interruption/resume without duplicate jobs. Preserve production DB/jobs/results. Mock tests cannot establish real scientific correctness.

Completion means required behavior passes relevant automated checks, scientific adapters have an explicitly reported external-validation status, documentation agrees, and remaining environment/protocol ambiguities are disclosed. Do not claim production validation from mock results.

## 14. Uncertainties, differences, and implementation gaps

### Unresolved decisions and missing evidence

- Full prior conversation is absent. Historical adoption of documented features/defaults is unverified; section 1 contains the explicit preserved constraints.
- Scheduling: old architecture text says workers can run concurrently; latest handoff/code/tests say one iteration with sequential supervision. The original ban on a sequential monolith is preserved as separation of calculation from supervision. If that wording meant mandatory simultaneous stage supervision, the conflict needs a user decision. Preserve the latest documented baseline meanwhile.
- Exact runtime versions/locks, active Graft Python environment, GPU/CUDA compatibility, licenses, JobServer/SLURM host configuration and remote-path accessibility require provisioning evidence. The reviewed shell used Python 3.9 and lacked RDKit and a `graft` executable; no runtime tests were performed during specification reconstruction.
- Production FEP+ protocol, score units and reference convention are undefined. Experimental dG units/conversion are also unspecified. These do not block export/import-only FEP or preservation of input experimental values.
- Operational continuation scope: whether a rebuilt implementation must resume current production DB/live legacy submissions requires confirmation and representative safe copies. Compatibility behavior is documented here; access to live state is not assumed.
- Equal-Tanimoto reference tie policy and exact scaffold attachment edge cases lack a standalone user-approved contract. Use supplied source/regression fixtures for fidelity rather than inventing scientific behavior.

### Observed differences and incomplete engineering requirements

- Earlier README top-100 wording has been updated by the explicit Amber prescreen change: the EGFR example uses Glide top-200, restrained Amber minimization/scoring, then Prime top-50 by Amber score. Loader omission default for Prime-only projects is now 200.
- Old architecture concurrency text and state-chain diagrams omit later supervisor/synthetic/reference behavior; they are not sufficient specifications.
- SQL/configuration logic and raw state strings still exist in `_core.py` and some stages despite centralization guidance. Full centralization and enum-only use are incomplete; preserve behavior while addressing relevant work, not through a wholesale rewrite.
- Version pinning and an executable end-to-end scientific validation record were not established by this review. Tests were inspected, not run; compliance of all code paths is not proven.
- `examples/input/egfr-ligands.toml` describes separate Mol2Mol TL and is not connected to the current LibInvent project flow. Do not turn it into a mandatory feature.
- Structured TOML sections are a long-term proposal, not current support or confirmed required functionality. Broad rewrites, Windows support, further unrequested scoring filters, and automatic production FEP are outside established scope.

### Files and information to provide for reconstruction

- Latest source/tests, this specification, development guidance, `pyproject.toml`, and project TOML, including relevant uncommitted scientific/recovery changes.
- Multi-ligand reference MAEGZ, prepared Glide grid ZIP, and optional separate MM-GBSA receptor. Small regression fixtures for atom mapping, attachment decomposition, and multi-state best-pose selection.
- Compatible original LibInvent prior and REINVENT runtime/version/environment; local or remote access details without embedding credentials.
- Schrödinger 2026-3 installation, working JobServer/observer/SLURM hosts and licenses; a Graft Python >=3.11 environment with RDKit and pytest.
- If enabling synthetic evaluation: AiZynthFinder YAML, compatible models/stock and runtime, representative JSON/JSON.gz results.
- If resuming/migrating: safe DB backup and representative saved manifests/native logs/job-status responses, plus explicit treatment of live submissions.
- If using FEP score import: eligible ID/score TSV and externally defined score meaning. Automated FEP requires a separate approved protocol.

## 15. AmberTools prescreen before Prime — 2026-10-12 user change

**Confirmed latest user change (2026-10-13):** Amber is optional and disabled
by default, including in the EGFR example. Without Amber, send the final Glide
top-200 directly to Prime. Setting `amber_gbsa = true` selects Glide top-200 for
Amber, then Amber top-50 for Prime. The legacy `amber-gbsa-enabled` key remains
supported; conflicting switches are rejected. The omitted `amber-keep-count`
default is 200; omitted `prime-gbsa-input-count` is 200 without Amber and 50 with Amber.
Explicit count settings override these defaults. Iteration 0 still processes all
eligible references, with Amber only when enabled. Preserve existing scores and
saved submissions; changing the option does not cancel or reset running jobs.

**Confirmed user change (latest selection/minimization policy):** after the entire
generated iteration's Glide work finishes, select only the 200 original compounds
with the lowest finite Glide scores. Run Amber GBSA for this selected set, then
send its 50 lowest finite Amber scores to Prime MM-GBSA. `amber-keep-count`
(default 200) now means the Glide-ranked Amber input count, and
`prime-gbsa-input-count` sets the Prime count. This supersedes the former all-docked-pose
Amber calculation and Amber-based top-500 reduction. Keep the current EGFR host
on t41 and 124 parallel single-core calculations; omission defaults remain unchanged.
Store `compound.amber_gbsa_score` separately from Prime `prime_gbsa_score`, and preserve
all scientific results and saved jobs. Use the prepared receptor at
`output/iter0/prime_gbsa/receptor.maegz`, each iteration's
`iterN/glide/best_poses.maegz`, and `CMPID_<id>` calculation identity.
`iterN/amber_gbsa/` remains separate from `iterN/prime_gbsa/`. Iteration 0 still scores
all eligible reference poses with Amber before unscored Prime references, without
Glide/top-N filtering. Recover existing Prime and Amber submissions intact first,
including legacy Amber submissions containing more than the new Glide shortlist.

**Implementation choices:** break Glide ties by SQLite ID. Rank the complete
finite-score Glide population before excluding scored, failed or running rows;
they retain their selection positions, and failures do not refill from outside
the Glide top-200. Within this set, break Amber ties by Glide score then ID.
Existing Amber scores outside the Glide shortlist remain stored and in the full
score export, but cannot enter new Prime selection. Unscored outside compounds
need no Amber result for Prime/iteration/generation readiness; legacy running
claims and saved remote work still require recovery. Smaller successful sets
produce smaller candidate lists; terminal failures never receive invented scores.

**Confirmed scientific change:** start from the Glide pose, restrain both protein
and ligand heavy atoms, minimize the combined complex, then evaluate Amber
MM-GBSA from the minimized complex snapshot. Use exactly:

```text
ntr=1,
restraint_wt=2.0,
restraintmask='!@H=',
```

Keep ff14SB protein/GAFF2 ligand parameters, AM1-BCC (`amber-charge-method="bcc"`,
optional `"abcg2"`), igb=5, mbondi2 radii and saltcon=0.15 M. Restore the original
atom-matched Glide coordinates after AM1-BCC parameterization and verify LEaP
preserves ligand identity/positions before intentional complex minimization.
Use the original `complex.inpcrd` as both the starting coordinates and Sander
restraint reference; preserve it and the original docking poses. Write a separate
`complex.minimized.rst7`, then pass that frame to MMPBSA.py's single-trajectory
complex/receptor/ligand evaluation. Positional restraints are used for minimization
only; the subsequent MM-GBSA energy evaluation does not add their penalty.
Prime continues to use its established Glide-pose input flow.

**Minimization implementation choices pending scientific evaluation:** Sander
`imin=1`, nonperiodic `ntb=0`, `cut=999.0`, implicit solvent `igb=5`, `saltcon=0.15`,
maximum 500 cycles with 250 initial steepest-descent cycles, followed by conjugate
gradient under the installed default method. A finite final energy, final-results
section and readable finite-coordinate restart establish completed minimization;
reaching the cycle limit does not establish convergence. Record that termination
and retain `minimize.in`/`minimize.out` locally for review. A failed/incomplete
minimization must stop this compound's MM-GBSA and record its diagnostic.
No MD or entropy estimate is performed. New runs record the versioned
`restrained_minimized_ff14SB_GAFF2_igb5_mbondi2_salt0.15_no_entropy_v2` protocol and
restraint/minimization settings; existing scores are not recomputed or relabelled.
Obtain ligand net charge from the actual docked LigPrep state. Translate prepared
histidine and explicit cysteine protonation/disulfide states without deleting
unsupported residues/cofactors. Receptor preparation errors stop the batch.
Amber and Prime scores represent different protocols and are not interchangeable.
No target-ranking validation or throughput claim is established.

**Confirmed receptor normalization change:** immediately after Maestro-to-PDB export,
preserve `receptor.pdb` and write a separate `receptor.normalized.pdb` for every
receptor/complex LEaP input. Change only fixed-column atom/residue names; preserve
coordinates, atom order, chain/residue/insertion identifiers, other fields and TER
boundaries. Normalize NMA to NME (`CA` to `CH3`, methyl hydrogens to
`HH31/HH32/HH33`), ACE methyl hydrogens to the same names, and backbone H1 to H
only on the amino acid connected to ACE. Determine HIS from HD1/HE2 (HID/HIE/HIP);
validate explicit states, and fail if neither ring hydrogen exists. Validate cap
atom sets/geometry, diagnose unsupported input without deleting atoms, make the
operation idempotent, and record name changes in `calculation.log`.

**Implementation choices:** ACE connection requires adjacent residues in the same
chain/TER segment and a C–N distance of 1.0–1.8 Å. Unresolved alternate conformers,
duplicate atom names and multiple PDB models fail explicitly. ff14SB's loaded
ACE/NME templates use different names; rename their atoms in LEaP to match the
normalized PDB, retaining force-field types, charges and connectivity. Bundle the
normalizer with each remote worker and record `receptor-pdb-v1` in input metadata.
No receptor topology cache is used: remove stale outputs under the acquired run
lock, reject LEaP errors even with exit zero, require nonempty topology/coordinate
products and parse them with ParmEd before any MM-GBSA calculation. Saved jobs and
scientific scores remain intact; this does not authorize resubmitting production work.

Configuration is flat TOML. `amber_gbsa` defaults false;
`examples/egfr.toml` disables it and retains `amber-cpus=124`, `amber-keep-count=200`;
the loader CPU default remains 128 for omitted settings.
keep-count must be >= `prime-gbsa-input-count`. CPU/count settings are positive integers
and reject bool. SSH host defaults tensor, environment defaults
`/home1/amber26/envs/AmberTools26`, conda initialization defaults
`/home1/chchae/anaconda3/etc/profile.d/conda.sh`, and remote work defaults
`/home1/chchae/graft-amber-runs`. The initialization script was located on tensor
and these commands were checked in that runtime:

```bash
source /home1/chchae/anaconda3/etc/profile.d/conda.sh
conda activate /home1/amber26/envs/AmberTools26
source "$CONDA_PREFIX/amber.sh"
```

**Later confirmed host change:** the EGFR example now runs Amber on `t41`,
using `/home1/amber26/miniforge3/etc/profile.d/conda.sh`, then activating
`/home1/amber26/envs/AmberTools26` and sourcing `$CONDA_PREFIX/amber.sh`.
The existing configurable SSH adapter supports this sequence; other-project
loader defaults remain unchanged. Preserve the example's 124 concurrent single-core
calculations. REINVENT and AiZynthFinder stay on tensor. Saved runs retain their
original host/settings and must not be relocated or resubmitted implicitly.
A noninteractive SSH probe on t41 verified Python 3.12, ParmEd 4.3.1 and all
required Amber executables under that environment. A separate one-ligand EGFR
smoke run completed receptor normalization/LEaP, AM1-BCC, parmchk2, ligand/complex
LEaP and MMPBSA.py; finite results/logs were downloaded and the terminal marker
and released remote lock were verified. No production SQLite results/jobs were
modified. This verifies execution for one compound, not 124-way throughput or
scientific ranking quality.

`amber-receptor` defaults to `<out-dir>/iter00/08-prime_gbsa/receptor.maegz` and resolves
relative to TOML; SSH environment/work/init paths remain remote absolute paths.
Optional `amber-ssh-config` is a local SSH configuration file; normal host-key
checks and BatchMode remain enabled. Each remote invocation uses a unique run
folder. Up to 128 independent single-core calculations run within the Amber
worker, with OMP/OpenBLAS/MKL/NumExpr threads set to one. Another saved iteration
in the same project blocks a new batch; this is not a cluster resource allocator
or a host-wide limit across independent projects.

SQLite atomically ranks the final Glide top-`amber-keep-count` and claims its
eligible unscored compounds into `amber_running` only after target-count and all
upstream work finish. Readiness and Prime ranking use the same selected set. Successful results restore
`docked` or the prior score-bearing GBSA/FEP state; preserve existing scientific
scores. A native ligand failure records `failed_stage="amber_gbsa"` and its
message, marking unscored compounds failed while preserving completed Prime/FEP
state. Commit successful results on each poll, validating all IDs and finite
scores atomically. Existing results are idempotent; conflicting reimports fail.
Save `amber_job.json` before transport or launch. Remote inherited file locks
cover the coordinator and native children: reconnecting to the same run cannot
duplicate a still-running calculation, even after the coordinator dies. Unknown
SSH status preserves claims/submissions. Completion requires all submitted
results, a terminal remote marker, and a released lock. Archive the local record
only after result commits and artifact downloads. Changing compound identity,
receptor/pose fingerprints or saved runtime settings blocks recovery and retains
work for explicit reconciliation. Cached native output alone is never completion.

Before enabling Amber on an iteration with existing Prime submissions, the
supervisor recovers those exact jobs in a preliminary Prime recovery stage.
Standalone Amber waits for them, while standalone Prime can recover saved work
before the Amber gate; new Prime submissions wait for all Amber results and its
remote record retirement. Prime ranking and claiming, supervisor completion,
and next-generation eligibility use the same Amber-ranked top-N. Existing Prime
scores retain their positions in that ranking. Transfer-learning elites remain
finite Prime results from exactly the preceding iteration.

Commands:

```bash
graft run egfr.toml --iteration 1
graft amber-gbsa egfr.toml --iteration 1
graft prime_gbsa egfr.toml --iteration 1
```

Standalone Amber performs one submission/recovery pass; the supervisor polls it.
Local artifacts: run input/protocol manifest, receptor PDB and ligand MOL2 files,
per-compound native calculation logs and `FINAL_RESULTS_MMPBSA.dat`, remote
snapshots, completed records, `amber_scores.tsv`, `amber_top.tsv`, and
`prime_candidates.tsv`. `amber_scores.tsv` retains all stored scores, while
`amber_top.tsv` and Prime candidates include only finite Amber scores from the
Glide-selected input set. TSVs include both DB names and CMPID titles. Full Amber
topologies/intermediates remain in the recorded remote run folder. `status`
reports Amber scored counts and minimum separately from Prime.

Verification: regression tests cover non-destructive migrations, disjoint claims,
1,000→500→200 ranking, scored positions/ties, atomic result validation, recovery,
native lock inheritance, state/score preservation and standalone stage gates.
An isolated synthetic ACE–ALA–NME/ethanol smoke test exercised real Schrödinger
MAEGZ export, remote environment activation, Antechamber, parmchk2, LEaP,
MMPBSA.py, result download and SQLite persistence. This proves adapter operation
on that small fixture; it does not validate EGFR scores, 128-core throughput,
complex cofactors or production ranking quality. Production jobs/DBs were not run
or modified during verification.


Latest protocol verification: a separate one-compound EGFR smoke run on t41
completed the 500-cycle restrained complex minimization and evaluated MMPBSA.py
from `complex.minimized.rst7`. The requested mask selected all 2,286 receptor and
26 ligand heavy atoms, with finite relaxed coordinates and a finite GBSA score.
The smoke run reached its cycle limit before convergence; it validates runtime
integration, not convergence, target ranking or 124-way throughput. Original poses,
production SQLite results and submitted jobs were preserved.

## 16. Confirmed staged selection workflow — 2026-10-20

This later user-approved policy supersedes the pre-DB druglikeness, separate SA
filter, Amber top-200/Prime top-50 and Prime-only FEP selection descriptions above
for newly prepared iterations. Historical sections retain evidence for restoring
legacy iterations; they do not override this policy. Do not reset existing work.

The sequential supervisor runs:
`generate → druglike → synthetic (optional) → LigPrep → Glide → Amber (optional) → Prime → FEP export (optional)`.
LigPrep remains mandatory preparation for constrained docking. Each stage stays
an independent subprocess coordinated by SQLite. Preserve atomic claims, native
JobId recovery, parallel Glide groups, immediate results, seven Prime slots and
cross-project submission exclusion. This policy authorizes code changes, not
production calculations or an automated FEP protocol.

**Generation and drug likeness:** for a new iteration, `target-count` counts
valid, canonical, DB-wide unique generated molecules before drug likeness,
subject to the confirmed generation element filter below.
Persist every admitted molecule in original input order, up to that raw target;
leave properties nullable until the independent druglike worker runs. Invalid,
duplicate and over-target sampling entries do not become compound rows. Commit
combichem rows, origin, batch outcome and cursor atomically as before. Stop at
the raw target; do not generate replacements for druglikeness rejections.

**Confirmed generation element filter (2026-10-20):** newly admitted molecules
from both combichem and LibInvent must contain only H, C, N, O, F, P, S, Cl,
Br and I. Use RDKit atomic numbers, including every disconnected component;
reject the entire candidate for any other element or dummy atom before
descriptor calculation, selection and target-count insertion. This project
allowlist targets GAFF2/AM1-BCC compatibility and deliberately excludes B, Si,
other nonlisted elements and metals; it is not an exhaustive statement of
standalone AM1 parameter support. Br remains allowed, and isotopes follow their
element. Apply to new batch admissions under raw and legacy generation policies,
independent of Amber's enabled flag. Excluded candidates do not count toward the
target. Log rejected row counts and per-element counts; retain original generated
CSVs as evidence. Preserve existing compound/reference rows, scores, scaffold and
combichem plans/cursors, and live/submitted jobs. Never retrospectively remove
existing molecules or alter calculator parameters. An allowed element set does
not guarantee successful charge typing, convergence or scientific validity.

Once generation finishes, compute all 16 existing RDKit properties for the full
iteration from DB SMILES. Apply unchanged RO5<=1 and at most ceil(population/2)
selection by QED descending then SA ascending, with ID ties. Select globally,
not independently per generation batch. Preserve all rejected compound rows,
properties and explicit reasons in `compound_druglike_selection`; use state
`druglike_rejected`. Freeze population, accepted count and optional SA ratio in
`iteration_druglike_selection`. Publish a report from committed DB selection in
`iterN/druglike/druglike_selection.csv`, regenerating it safely after a crash.
LigPrep/synthetic/Glide cannot proceed before this committed selection. Rejected
rows count as processed and never enter those calculations. Iteration 0 remains
exempt. Default `sa-accepted-ratio` is now 1.0; a smaller explicit ratio additionally
keeps the lowest-SA fraction of the druglike survivors within this same stage.

**Compatibility:** `iteration_workspace.generation_policy` is added
non-destructively. Existing workspace records default to `legacy`; new prepared
workspaces explicitly pin `raw_v1` before generation. Existing compounds,
scaffold/pool/SA snapshots and old workspaces retain pre-DB selection/target
semantics and saved scientific behavior. Their new druglike worker is a no-op.
Legacy generation reruns still backfill properties. New raw generation does not
compute properties or perform selection; rerun druglike to backfill its report.
A frozen raw population cannot be extended by increasing target-count.

**Confirmed TOML naming correction:** use `amber-input-count` for the
Glide-ranked population entering Amber. Preserve `amber-keep-count` as a legacy
alias without changing stored submissions or scientific parameters. Each value
must be a positive integer; if both are present they must agree, including when
Amber is disabled. Omission remains 500. Keep existing internal API attributes
for compatibility; historical sections above may retain the old spelling.

**Amber and Prime:** after all docking finishes, evaluate final finite Glide
best 500 with Amber when enabled. Default `amber-input-count=500` and
`prime-gbsa-input-count=200`; explicitly supplied counts override them. Prime uses the
best 200 finite Amber results within the configured shortlist when Amber is
enabled. With Amber disabled, existing finite Amber results may still supply
ranking. If the available Amber result set is empty after upstream completion,
use final finite Glide best 200. Amber-only terminal failures may be claimed by
Prime under this fallback; other terminal failures remain terminal. Preserve
Amber failure messages in non-destructively added `amber_failure` records so
Prime claims/retries/success cannot make completed Amber work appear pending
or resubmit it. Running,
retryable, uncertain or saved external jobs are not evidence of an empty result
set and never trigger a bypass. Partial Amber results supply fewer than 200;
do not fill from docking or mix score scales. Existing scores retain ranking
positions. Permanent failures do not trigger lower-ranked refill. All ranking,
readiness and claims remain transactional. Iteration 0 still evaluates all
eligible reference poses without 500/200 limits.

**FEP candidates:** default `fep-input-count=20`, optional and disabled by default
in the loader; the EGFR example enables candidate export. After upstream work
finishes, choose one ranking source for that iteration: finite Prime results,
otherwise finite Amber results, otherwise finite Glide results. Lower is better;
ID breaks ties. Select at most 20 from that one source. A partial higher-tier
set is not filled from lower tiers. Reject nonfinite scores. Freeze candidate
IDs, ranking scores and source in `iteration_fep_selection` and export those
records atomically, including source, all score columns and current state.
Restart/count changes or later scores never replace frozen candidates. Validate
imports against that snapshot, allow candidates without Prime scores, reject
unknown/outside/duplicate/nonfinite/conflicting results atomically, and preserve
other scientific scores and failure diagnostics. Old Prime-only imports may
freeze their legacy candidate set; raw iterations must export before importing.
Saved submissions, native jobs, running workers/claims and unfinished eligible
Prime work block a new export/fallback. FEP remains export/import only, not
execution or a convergence/fitness claim. Next-iteration generation still
requires finite immediately preceding Prime elites; FEP fallback does not
change that gate or make FEP completion a prerequisite.

EGFR now sets `amber_gbsa=true`, `amber-input-count=500`,
`prime-gbsa-input-count=200`, `fep-enabled=true`, `fep-input-count=20`, and
`sa-accepted-ratio=1.0`. Keep target-specific paths, hosts, scientific parameters,
sidechain size and raw target as explicitly configured. Existing submitted jobs
and results remain recoverable; do not retrospectively filter them.


## 17. Confirmed native Prime batching (2026-10-20)

The user's later request supersedes individual submission/refill for **new**
Prime work. Submit the complete selected unscored set in one native request,
`-NJOBS <number of selected compounds>`, using aggregate `-HOST` slots of seven.
Prime/JobDJ schedules the subjobs and refills slots; Graft no longer maintains
an individual submission buffer for new work. This does not promise that all
subjobs are registered with JobServer immediately: native JobDJ controls launch.
Multiple hosts share seven slots, rather than each receiving seven. One saved
native batch reserves the project budget; another iteration's saved/uncertain
submission blocks launch. Preserve the project stage lock and shared cross-project
Glide/Prime exclusion. This is a scheduling change, not a change to stage order,
counts, ranking, claims, or the FEP protocol.

Save `native_batch_v1` with exact command/input identities and retain durable
JobId recovery. Existing `compound_queue_v1` queues continue their original
seven-slot individual-refill recovery without rewriting their inputs or commands.
Older unversioned native batches also retain their existing recovery path.
Request `-report_prime_log yes` so per-entry diagnostics survive batches larger
than 100 compounds. Collect completed matching native children immediately, committing finite scores
before checkpointing imported subjob IDs. Parent exit alone never proves success;
verify terminal parent/children and download before final import. Preserve failed
batch manifests as audit records. A terminal license failure after partial import
releases only unscored compounds for a fresh smaller request. Never reset live or
uncertain jobs, discard committed scores, or overwrite their corresponding poses.

Preserve configured flexibility per original molecule. Installed Schrödinger
2026-3 source confirms that PV-mode batching selects the union of receptor regions
over all input ligands and shares free-receptor optimization. Therefore positive
`prime-gbsa-flexdist` uses native complex-input mode: construct one original receptor
plus one selected ligand per complex, retaining coordinates/compound IDs and
marking ligand atoms with `i_graft_batch_ligand`; pass `-ligand
"atom.i_graft_batch_ligand 1"`, `-rflexdist <configured distance>`,
`-rflexgroup residue`, and `-out_type COMPLEX`. Native `_prepareComplexInput`
initializes/optimizes each complex's receptor independently. Frozen-receptor
work retains PV input. This source verification establishes the intended native
path; it does not establish numerical equivalence of real scientific energies.

Publish final native coordinates atomically, deduplicating scored compound IDs
and preferring previously published structures. Preserve partial completed-child
coordinates on verified terminal failure as well as normal parent completion.
A merge/transfer/status failure leaves the live identity intact for recovery.
Do not alter submitted production jobs merely to migrate scheduling.

**Output-loss recovery repair (2026-10-30; implementation choice):** a failed
native parent can leave a DONE child whose output is permanently unavailable.
Retain pending recovery unless every native job is terminal, both parent and
missing children explicitly report completed download and output deletion, a
successful exact-identity `jsc list-files --json` query reports no remaining
server files or errors, and the child's native output is absent locally.
Only with that evidence, record the missing child metadata as
`unavailable_subjobs` (never as imported), publish retained scored coordinates,
and archive the failed submission before releasing only unscored claims for
retry. Preserve scores, poses and the failed JobId audit. Failed queries,
remaining local/server output, incomplete evidence or live jobs stay pending.


## 18. Confirmed fresh start after deleting iteration compounds (2026-10-20)

The user confirmed manual deletion of iteration-2 compound rows and requested
that the first generation start back up and clear leftover calculation data and
DB metadata automatically. This extends section 4's clean-start behavior.

Treat an iteration as a deleted population only when it has **zero compound
rows** plus evidence that compounds previously existed: a frozen druglike/SA
selection, saved compound origins, or a committed combichem batch with insertions.
A saved workspace, scaffold or zero-insertion plan alone remains a normal retry;
never clear such resumable work. An iteration retaining any compounds is also
resumed. A partially deleted/replaced frozen population must fail clearly before
sampling rather than resetting remaining results or silently accepting new IDs.

Perform cleanup under the generate lock and all other stage locks. Verify saved
native parents/children are terminal and no live jobs belong to the iteration.
Unknown status, unreconciled remote work markers, active stages or uncertain launches
block cleanup. Verified retired remote records may be archived under the
2026-11-04 reconciliation policy above. Archive the original iteration folder under
`output/.previous/iterN-<timestamp>/`; save a complete SQLite backup including
committed WAL as `database-before-reset-*.sqlite` in the archive before deleting
any metadata. The initial observed recovery used `database-before-reset.sqlite`.
Keep reference/other-iteration compound rows and the AUTOINCREMENT sequence.

In one transaction clear only the deleted iteration's scaffold, pools/cursors,
combichem history/origins/batches, frozen druglike/SA/FEP selections and associated
orphan selection/failure rows. New frozen druglike rows persist their iteration
in `compound_druglike_selection`, in the same transaction as the selection.
Non-destructive migration backfills that column only from surviving compounds;
already orphaned legacy rows remain NULL rather than receiving guessed owners.
Attribute orphan IDs through this saved selection ownership, saved origins or
the original druglike report; independent nonempty sources must agree. This
supports deletion of both compound rows and output folders when ownership was
stored beforehand. Never guess ID ranges or delete all global orphans.
Missing/contradictory ownership evidence still blocks automatic reset; legacy
populations deleted before migration require original evidence or an explicitly
authorized, separately backed-up repair. Later dependent iteration
compounds also block reset. Restart timing and pin a fresh raw_v1 workspace in
the same transaction. Roll back and restore the files on reset failure; retained
backups permit retry. Never overwrite a previous backup.

The initial production recovery was observed through the already running driver:
old iteration-2 compound count was zero with a frozen population of 10,000;
backup and reset preserved iterations 0/1, regenerated 10,000 new compound IDs,
accepted 5,000 for LigPrep, and left `PRAGMA foreign_key_check` empty. This is
state/recovery evidence, not validation of scientific score values.


## 19. Confirmed Amber SLURM and debug populations (2026-10-20)

This later user request supersedes earlier Prime population defaults: new Prime
selection defaults to 50 original compounds, both with and without Amber. Explicit
`prime-gbsa-input-count` still overrides it. The EGFR example uses Amber 500 → Prime 50.

`use-slurm = true` originally applied only to Amber. The confirmed 2026-11-04
request above extends it to new native LigPrep/Glide jobs on `slurm-cpu`. Omission
or false preserves direct Amber SSH execution (EGFR: t41) and the original
LigPrep/Glide `host`; Prime configuration is unchanged. Amber Slurm defaults
are SSH host `slurm`, partition `cpu`,
`amber-slurm-cpus=384` (validated 1..384), environment
`/share/opt/amber26/envs/AmberTools26`, and shared work directory
`/homes1/<current-user>/graft-amber-slurm-runs`. Override these with
`amber-slurm-host`, `amber-slurm-partition`, `amber-slurm-env`,
`amber-slurm-work-dir`; optional `amber-slurm-conda-init` enables conda activation.
Without that optional key source the shared environment's `amber.sh` directly.
Do not activate Amber or calculate on the submission host. Use system Python
there for journals, status and result transfer only.

Implementation choice: split the total budget into at most two independent
single-node sbatch allocations of at most 192 CPUs each, capped by the submitted
compound count. **Superseded for new submissions by the confirmed job array
change below; preserve this format for saved work.** All shards together request at most 384 CPUs. Use srun for each
scientific worker and keep native thread counts at one. The local Amber stage
owns SQLite; remote calculators never coordinate stages. Persist parent/shard
identities before submission, reconcile uncertain sbatch responses by unique name
through both squeue and sacct, and never resubmit when lookup is unavailable or
ambiguous. Completion requires terminal successful Slurm parent/steps, all submitted
results, the remote done marker and released inherited worker lock. Persist partial
results while queued/running. Failed or uncertain jobs retain claims/manifests for
reconciliation. Preserve saved t41 work; changed runtime settings require recovery
with the original configuration, not relocation or duplicate submission.

`debug = true` divides `target-count`, `sample-size`, Amber input count, Prime
input count, Prime elite count and FEP candidate count by ten using integer floor
and minimum one. Omission/false leaves populations unchanged. Thus Amber 500 → 50,
Prime 50 → 5, FEP 20 → 2. It does not scale CPUs, iterations, epochs, scientific
parameters, or LigPrep state/stereo settings. Generated downstream populations
inherit the smaller generation target. Iteration-0 reference scoring still uses
all eligible references. Existing frozen selections, submitted work and scores
are retained; use a separate output directory for a fresh debug project. Existing
LibInvent vocabulary/minimum training-pair checks still apply.

Read-only cluster inspection verified cpu nodes and sbatch/srun options and the
shared Amber environment. Regression tests mock external calculations; no real
SLURM calculation, throughput or scientific ranking validation is claimed.


## 20. Confirmed Prime sidechain-only flexibility (2026-10-20)

The user requested replacing `-rflexgroup residue` with `-rflexgroup side`
for new flexible Prime MM-GBSA batches. Keep the configured `prime-gbsa-flexdist`
unchanged (EGFR: 6 Å). Positive distances now permit only receptor sidechains
within that distance to move; the receptor backbone remains fixed. Preserve
ligand minimization, independent per-ligand complex inputs, `COMPLEX` output,
scientific identity, scoring and the seven-slot limit. Zero/omitted distance
continues to use the frozen-receptor protocol without flexibility flags.

This supersedes the whole-residue choice in sections 12 and 17 for newly
created native batches only. Existing saved native commands (including unlaunched
requests and license retries) and legacy individual queues retain their exact
original protocol, including pending queue members. Do not migrate live jobs,
recompute results or relabel old scores. Installed 2026-3 `prime_mmgbsa -h`
confirms `side` support; regression tests verify command creation and recovery.
No real minimization, speedup, energy or ranking validation is claimed.

## 21. Confirmed Amber one-core Slurm job arrays (2026-10-20)

**Confirmed job-name correction (2026-10-21):** new Amber Slurm array
records pin `slurm_job_name="amber-<UUID>"`, removing both `graft-` and
`run-` from the queue display while retaining the full unique UUID. Internal
`run_id`/directories retain `run-<UUID>`. Previously pinned job names (including
`amber-run-<UUID>`) remain unchanged. Saved records
without this field retain `graft-amber-<run_id>`, including unprepared legacy
records. Uploaded inputs, native jobs, submission journals and name-based
uncertain-submission recovery are not renamed or rewritten.

New `use-slurm=true` work uses a single `slurm_array_v1` manifest and submits
one array task per original selected compound. Task index maps to the immutable
saved `input.json` entry order. Request one node, one task and one CPU per array
element, `--hint=nomultithread`, and `--array=0-(N-1)%min(N,amber-slurm-cpus)`.
The existing 1..384 CPU setting now limits simultaneously running array tasks;
Slurm may run fewer according to resource availability and account limits.
Use `srun --ntasks=1 --cpus-per-task=1`, unchanged Amber activation and native
single-thread limits. Each task requests 2 GiB (`--mem=2G`) rather than all node
memory; this initial resource choice is not a measured sufficiency guarantee.
Task completion releases its allocation independently. Direct t41 work is unchanged.

Prepare isolated `tasks/<index>/` inputs locally with one saved compound entry
and `cpus=1`; share only read-only source receptor/bond/ligand inputs through
relative links inside the uploaded run. Keep each task's receptor normalization,
LEaP preparation, logs, outputs, terminal marker and inherited lock isolated.
Receptor preparation repeats per task to avoid shared mutable scientific products.
Keep AM1-BCC, GAFF2, ff14SB, pose restoration, restrained minimization and scoring
protocols unchanged. Each task calculates only its mapped compound; remote tasks
never access SQLite or launch other stages.

Persist unique run identity before submission and array JobId immediately on
response. Recover uncertain submission through both squeue array base IDs and
sacct array task IDs under the saved unique name, including terminal history.
Unknown/ambiguous history blocks resubmission. Query all expected task IDs and
reported steps; missing/unexpected task histories never establish completion.
Retire a manifest only after verified native success, all result IDs (scores or
recorded ligand failures), all task done markers and all inherited lock releases.
Stream completed results to SQLite on every successful poll, including successes
from other tasks when one reports a receptor preparation failure. Infrastructure
failure or uncertainty retains the manifest and unscored claims; no implicit
resubmission or reset. Download logs under original CMPID directories, with each
task's receptor log stored as `receptor_calculation.log`. Keep Slurm stdout/stderr
separate by `%A_%a` remotely.

Saved `slurm_batches_v1`/`slurm_single_v1` records and their uploaded workers,
commands, resources, JobIds and scientific results retain exact legacy recovery;
do not migrate, cancel, relocate or resubmit them. Existing saved settings must
still match. New arrays apply only to newly created records, including iteration
0. Regression tests validate scheduling, isolation, partial-result persistence and
restart logic using mocks; no real array calculation, throughput, memory sizing
or scientific ranking validation is claimed.


## 22. Confirmed Amber SLURM 30-minute limit (2026-10-20)

**Superseding user change (2026-10-21):** newly created Amber Slurm array
records now pin `slurm_time_limit="00:10:00"` and submit with
`sbatch --time=00:10:00`, limiting each original-compound task to 10 minutes of
allocation runtime including preparation/calculation and excluding queue waiting.
Existing records keep their saved 30-minute or partition-default limits, including
not-yet-prepared records. Do not update existing jobs or uploaded inputs/workers.
The verified TIMEOUT recovery policy below remains unchanged: retain scores,
record unscored timed-out compounds as terminal Amber failures, and proceed through
the existing readiness/ranking gates without resubmission. Direct SSH is unchanged.
The original 30-minute policy below is retained as historical context only.
TOML now exposes `amber-slurm-time-limit = 600` (default), in seconds.
Validate a positive integer (reject bool, float and strings), normalize to
`HH:MM:SS` for Slurm, and pin it only when creating new array records.
Keep it outside remote-environment settings so editing the TOML does not block
recovery of an existing manifest, which retains its original time limit.

New Amber Slurm array records pin `slurm_time_limit="00:30:00"` and copy it
into the immutable remote input. Submit with `sbatch --time=00:30:00`: each
original-compound task has 30 minutes of allocation runtime, including receptor
preparation and scientific calculation, excluding queue waiting. This is a
scheduler limit, not a change to minimization or scoring parameters. Slurm
terminates tasks reaching the limit under its configured termination policy.

Saved records without this field retain the original partition-default limit,
including not-yet-prepared records. Never update existing jobs or uploaded workers.
Direct SSH work and legacy single/batch recovery remain unchanged.

**Later confirmed timeout recovery correction (2026-10-20):** for new and saved
one-compound arrays, a verified terminal TIMEOUT must not block the whole stage.
Use the immutable input entry order to map array indices to compound IDs. Require
complete native task/step history, every task terminal, and every inherited lock
released. Non-timeout tasks still require COMPLETED parents/steps, a done marker
and a result. Only TIMEOUT tasks may lack their done marker/result. Preserve any
already persisted result; for a timed-out task without a result, store a terminal
Amber failure with failed_stage="amber_gbsa" and a task-specific TIMEOUT message.
Keep Prime/FEP results and states intact. Retain timeout IDs and native state in
the completed run archive, and download logs before retiring the manifest. Resume
Prime selection through its existing readiness/ranking gates using valid Amber
scores (including the existing zero-score fallback policy). Do not retry or
resubmit timed-out tasks. Missing history, surviving locks, unrelated native
failures and missing successful-task results continue to retain the manifest.
Use current read-only status/collection helpers for saved arrays without changing
uploaded scientific workers, inputs, native resources or JobIds. A finished job
may leave squeue with an "Invalid job id specified" nonzero response; handle only
that specific absence by querying sacct and requiring the same complete verified
history. Other queue errors remain uncertain and block recovery. DB commits and
archive retries must be idempotent. This supersedes the timeout retention policy
above and the blanket native-success/marker requirements in sections 19 and 21
only for these verified array timeouts. Mock tests cover recovery and Prime
readiness; no real cluster timeout or scientific calculation was exercised.

## 23. Iteration distribution reporting (2026-10-21)

**Confirmed user request:** provide a combined chemical-space map, substituent
structure comparison and physicochemical/calculation-score distributions, and
record the cumulative population status as each iteration progresses.

**Implementation choices:** a separate read-only diagnostic subprocess, supervised
by the driver, writes `output/analysis/index.html`, `summary.json`, the latest
`iterNN.html`/`iterNN.json` cumulative checkpoint for each iteration, cached local
SVG depictions under `molecules/`, and an append-only `distribution.log`. Console
summaries also enter an existing redirected run log. These are diagnostics, not
scientific selection inputs or additional completion gates.

**Later confirmed user correction (2026-10-21):** refresh automatically only
after verified FEP stage completion (currently candidate export, not an
automated FEP calculation). With FEP disabled, refresh after verified Prime
GBSA completion instead. This supersedes the earlier Generate-completion
trigger. Do not report for reference-only iteration 0, earlier stages, recovery
passes, or pending/retry worker passes.
A report failure is visible but does not stop scientific supervision. Unchanged
snapshot/event/template combinations do not append duplicate log records.
`distribution-report = false` disables automatic reports;
The former `distribution-report-interval` setting is obsolete and ignored.
Manual `graft report project.toml [--iteration N]` reads existing DB data through
N (including references), without project initialization, migrations, claims,
external-program calls or descriptor backfills. Standalone scientific stage
commands retain their existing behavior; use the manual command to refresh them.

Use a single read-only SQLite transaction for compounds, saved scaffold snapshots
and recorded Druglike memberships. Exclude nonfinite values from statistics and
show valid/missing counts; do not replace missing scores with zero. Full-population
20-bin histograms and min/quartile/median/max summaries support all DB rows,
recorded Druglike passes and finite Prime-scored subsets separately. Property
fields: MW, cLogP, TPSA, QED and SA; scores: Glide, Amber GBSA, Prime GBSA and FEP.
Missing descriptor values remain missing until scientific workers persist them.
Legacy cohorts without recorded Druglike membership remain explicitly unknown.

For bounded diagnostic overhead, map at most 2,000 compounds in a deterministic,
score-independent iteration-balanced sample. Morgan radius 2/2048-bit PCA uses a
fixed seed and freezes the first non-degenerate generated sample's mean/components
in `chemical_space_pca.json`; subsequent snapshots transform on those axes without
refitting. Reference-only/degenerate previews do not freeze a model. PCA is the
implemented projection, rather than the previously discussed UMAP option. Report
training coverage/explained variance; a 2D projection does not prove structural
identity, diversity or improved binding.

For each iteration, estimate internal diversity as one minus mean pairwise
Morgan/Tanimoto similarity on at most 200 deterministically sampled molecules.
Also report the median maximum Tanimoto to the immediately preceding iteration's
finite Prime top `prime-gbsa-elite-count` compounds (ties by ID); this is not ancestry.
Show sample, pair and elite counts; missing/insufficient populations give n/a.

Use the exact saved generation scaffold and existing attachment-aware decomposition
on at most 200 sampled original molecules. Show matched/total counts, scaffold
identity and labelled attachment sites, and draw the top six fragments per site
with frequencies among matched molecules. Do not infer new scaffolds, relax
constraints, assign new parent relationships or compare R labels across different
scaffolds. Existing symmetry matching is deterministic, not a unique chemical
assignment. Clickable molecule structures, iteration/cohort/color filters and
per-iteration boxplots/histograms work offline; copy HTML together with its
`molecules/` folder. Computations and checks here do not validate target ranking.

## Explicit Amber timeout retry (2026-11-02)

**Confirmed user request:** recalculate iteration 60's 413 unscored Amber
failures and score the available coordinates when the ten-minute limit is hit.

**Implementation choice:** `python -m graft.stages.amber_retry PROJECT --iteration 60
--source FINISHED_ARRAY_MANIFEST --watch` creates one durable owned retry array
in `07-amber_gbsa/timeout-retry`. Reverify original native termination and released
locks, source fingerprints and exact identities; select only unscored terminal
Amber failures from that finished array. Preserve existing successful scores and
already submitted Prime jobs. Pin a 600-second **minimization** deadline and a
separate one-hour Slurm allocation to allow parameterization and GBSA scoring.
This is an explicit retry policy; ordinary new/saved arrays keep their existing
scheduler limit and scientific protocol. It does not retroactively recover
coordinates that older timed-out tasks never saved.

The retry worker retains ff14SB/GAFF2, mbondi2, igb=5, saltcon=0.15, restrained
500-cycle minimization, original reference coordinates and single-frame MMPBSA
without entropy. Only retry inputs add native `ntwr=-10, ntxo=1`: a restart every
ten minimization steps. At deadline kill and wait for serial sander, select the
highest readable full-atom finite checkpoint, and score those exact coordinates.
The last saved checkpoint can precede the interruption by up to ten steps.
Incomplete checkpoints are rejected; absent valid coordinates, parameterization
errors and scientific failures never generate invented scores. Completed runs
continue to require native final energy and coordinate validation.

Persist completed-versus-time-limit provenance in result JSON, archived
`minimization_status.json` and the database's non-destructive `amber_retry_result`
journal, retaining the original failure message. A successful explicit retry
clears only its previous Amber failure marker and restores the compound's
appropriate state. Existing results and live/unrelated states are preserved;
conflicts roll back the batch. Collect native terminal results and logs before
retiring the retry manifest. Reconnection reuses its JobId and immutable inputs;
a completed retry is never implicitly submitted again. Existing production Prime
selections are not reset or replayed by this maintenance worker.

**Evidence/limits:** installed AmberTools26 on an allocated CPU node generated
periodic minimization restarts. A separate ACE-ALA-NME interruption smoke test
validated a readable finite checkpoint after killing sander at 0.5 seconds. This
checks native checkpoint mechanics, not ranking accuracy or equivalent scientific
quality of truncated versus fully minimized structures. The one-hour hard limit
can still fail exceptionally long preparation/scoring; those failures retain
their diagnostics and do not supply fabricated energies.


## Adaptive LibInvent elite MCS and alternate sites (2026-11-04)

**Confirmed user requirement:** for new automatic LibInvent generation snapshots
in adaptive mode, try a score-ranked prefix of the configured elites (EGFR: 10),
halving with integer division, e.g. 10 -> 5 -> 2 -> 1, when the MCS is unchanged.
Compare chemical retained-core graphs, independent of SMARTS spelling, atom order
and dummy labels. Keep explicit supplied inputs, pinned fixed cores, bootstrap
iteration 1 and all existing immutable snapshots under their existing rules.
At one elite, retain exactly the immediately preceding generation core and choose
chemically different attachment positions; do not adopt the whole elite or extend
its core by terminal-sidechain replacement. A dummy-bearing supplied core retains
its non-dummy MCS; attachment markers are replaced. Label swaps and molecular
symmetry alone do not establish different positions. If no valid alternative
exists, stop without creating a generation snapshot or changing scientific results.
This supersedes unchanged-scaffold fallback for new adaptive LibInvent snapshots.
Existing combichem/3D grow protocols and saved plans remain unchanged.

Implementation: enumerate actual single-bond, acyclic external boundaries of the
top-ranked elite's embeddings of the saved concrete retained core. Keep exactly
two terminal attachment markers, preserve the fixed docking core and retained
stereochemistry, reject undeclared branches, and require exact decomposition and
reassembly of the top elite plus at least two of the original selected elites.
Choose deterministically by canonical scaffold SMILES and freeze the result,
ranked IDs and attempt history in SQLite. No hydrogen decorators are invented.
If an automatic MCS has invalid attachment counts, reject the attempt and halve;
retain the validated conservative two-boundary extension for excess attachments
when it produces a different core. LibInvent MCS timeouts/invalid chemistry still
stop. TL uses the original selected population and original prior with its existing
minimum-two-pairs and vocabulary gates; reducing MCS inputs does not reduce the
configured elite count or duplicate a singleton for training. Tests establish
molecular graph behavior and restart recovery, not production TL or affinity.


## Fill MD GPU vacancies before GBSA postprocessing (2026-11-04)

**Confirmed user requirement:** for 24 selected molecules and 20 available MD
GPU slots, admit the remaining four MDs as soon as completed native MDs free
slots, before frame extraction/transfer or Prime GBSA processing. GPU MD and
CPU GBSA may overlap within the same independently supervised MD-GBSA worker.
The driver and its single-iteration sequential supervision are unchanged.

The worker first queries MD-only native status for all unresolved GPU owners
and jobs missing from progress.json, including lost-response recovery; it then
fills available GPU capacity. Running and uncertain launches reserve slots;
terminal native parent plus terminal children are required before returning a
slot. MD completion never publishes an ensemble score. New MD intent is saved
before SSH; unknown replies, unavailable status and orphaned launch artifacts
never authorize duplicate submission. A failed terminal MD also releases its
GPU slot while the existing ensemble failure/retry rules remain in force.
Only after admission does the worker extract/transfer all ready local-Prime
frames, submit/recover native Prime batches and commit validated full ensembles.
Cross-project Glide/Prime fences still govern CPU Prime submission, independently
of MD admission. Existing CPU budgets, GPU caps and scientific protocols remain.

Use a checksummed operational adapter under the frozen remote run's control/
directory. It verifies and imports that run's original native.py and uses its
exact workflow and native command; never overwrite frozen scientific helpers,
input settings, JobIds or protocol hashes to apply the scheduling change.
MD-only queries avoid downloading trajectories or extracting frames. Existing
runs can use the adapter at the next worker invocation. Tests cover 24/20
admission order, uncertainty reservations, lost progress/replies, exact command
recovery, parent/child completion and GBSA result/cleanup gates. Mock tests do
not measure production throughput or validate scientific MD/GBSA accuracy.


## MD-GBSA pending progress counts (2026-11-04)

**Confirmed user requirement:** driver MD-GBSA pending lines include original
compound counts for queued, running, calculated and db_committed, with db_pending
for calculated results not yet persisted. Counts read the frozen selection,
last worker progress snapshot and finite SQLite scores; no native jobs are queried
or launched by the driver. Calculated includes committed molecules and requires
all requested replicas to report complete MD+GBSA ensembles. MD-only completion,
frame transfer and pending/running Prime remain running. Missing submission
records count as queued (not a native JobServer assertion); corrupt snapshots or
missing selected rows are unknown. Failures have a separate optional count.
Committed SQLite results override stale/missing progress. Preserve the pending
reason and elapsed time, including nonzero worker exits. Logging changes never
commit scientific results or change workflow completion gates.


## Reuse existing LibInvent attachment positions when alternatives exhaust (2026-11-04, latest choice)

**Confirmed user requirement:** keep the ranked 10 -> 5 -> 2 -> 1 MCS policy
and first prefer chemically different valid attachment positions at the terminal
fallback. When no valid different positions exist, reuse exactly N-1's saved
MCS and attachment-bearing scaffold and continue new decoration generation.
This supersedes the earlier stop-on-no-alternative rule for new adaptive
LibInvent snapshots. Never use the singleton's full structure as a new MCS.
Validate the saved core, its two labelled single-bond attachments and fixed
docking core. Require exact decomposition/reassembly of the top elite and at
least two of the originally selected elites before site reuse; missing, invalid
or incompatible preceding scaffolds still stop. Preserve the original selected
training population, vocabulary checks, minimum-two usable TL pairs and TL from
the original configured prior; no synthetic singleton training duplication.
Save source=previous_mcs_reused_attachments, fallback_reason=
no_alternate_attachment_points, compatible elite IDs, previous scaffold and
ranked attempt history (terminal status=reused_attachments). Logs explicitly
identify the reused positions and continued decoration generation. New snapshots
use ranked_halving_alternate_attachments_v2 and freeze the choice on restart.
Existing snapshots/results/jobs and the independent combichem protocols remain
unchanged. RDKit structure validation is not a production TL/sampling validation.


## Best-elite generation core with internal sidechain attachments (2026-11-04, latest requirement)

**Confirmed user requirement:** when automatic ranked MCS reduction reaches its
single-best-elite fallback, construct a new generation core from that molecule
with at least two attachment points located in the sidechains attached to the
preceding scaffold. Retain the ranked 10 -> 5 -> 2 -> 1 search; LibInvent supports
exactly two attachments, satisfying that minimum, one in each old sidechain.
This supersedes terminal same-core position search and unchanged-position reuse
for new automatic LibInvent snapshots. Do not invoke single-molecule FindMCS or
adopt the entire best molecule without decoration boundaries.

Implementation: use the preceding concrete scaffold's attachment-aware best-elite
embedding, preserving both the previous retained core and fixed docking query.
Enumerate terminal single-bond, non-ring cuts whose retained and distal endpoints
both belong to the same old sidechain. Exclude the original core-sidechain bonds.
Keep each sidechain root in the new core and replace a distal component by that
sidechain's original label 0/1. Never split a ring or change bond order, charge,
isotope or retained stereochemistry. Rank candidates by largest retained heavy
core, then bond indices in the canonical best molecule for deterministic ties.
Build each candidate using the existing validated terminal-fragmentation helper;
require exact isomeric decomposition/reassembly of the best molecule and at least
two of the original selected training elites. Select the first passing candidate.
MCS construction uses only the best molecule; training support does not redefine
that source. TL still uses the full originally selected preceding-iteration elite
population, the original prior, vocabulary checks and minimum-two usable pairs.
Never duplicate the best molecule or silently skip TL to satisfy that minimum.

Persist source=single_elite_sidechain_mcs, source_ids=[best_id], new retained-core
SMARTS and two-site scaffold, eligible cut groups, selected cuts and canonical
source molecule, compatible elite IDs, prior scaffold and core atom indices.
Use policy ranked_halving_single_elite_sidechains_v1 and the same named terminal
attempt status. Logs show the best ID and internal-sidechain attachment choice.
Missing internal cuts (e.g. a one-atom halogen or an unsubstituted cyclic sidechain)
or insufficient compatible training data stop explicitly rather than reusing old
positions. Saved snapshots, generated compounds, submitted jobs and old protocol
records remain immutable; this applies only to new snapshots. Independent
combichem generation behavior is unchanged. Molecular regression tests and a
read-only reconstruction from real EGFR elites validate graph behavior, not
production TL/sampling, docking or GBSA accuracy.


## Reuse previous LibInvent scaffold on insufficient sidechain training support (2026-11-04, latest correction)

**Confirmed user requirement:** allow previous-scaffold reuse in the reported
iteration-3 case: valid best-elite internal-sidechain scaffold candidates exist,
but none supports at least two of the originally selected training elites.
This narrowly supersedes the insufficient-training stop in the preceding
best-elite requirement. Keep ranked halving and prefer a validated new core.
Only after all candidates fail and at least one exactly reconstructs the best
elite but lacks a second compatible training elite, reuse exactly N-1's saved
MCS and attachment-bearing scaffold. Validate its core, two labelled terminal
single-bond attachments and fixed docking query; require exact isomeric
reconstruction of the best elite and at least two original training elites.
Missing internal cuts, invalid chemistry/saved scaffolds, MCS timeouts and
insufficient training support even for the previous scaffold still stop.

Persist source=previous_mcs_reused_attachments, fallback_reason=
insufficient_sidechain_training_elites, compatible elite IDs, original ranked
source IDs, previous scaffold and terminal attempt status=reused_attachments.
New ranked snapshots use policy ranked_halving_single_elite_sidechains_v2.
Logs identify the training-support reason and reuse of existing attachment
positions for continued decoration generation. Preserve all original selected
TL inputs, original-prior restart, minimum-two usable pairs and vocabulary
checks. Existing immutable snapshots, results, jobs and combichem are unchanged.
Regression coverage includes the reported EGFR lactam elite, strict reuse
validation, snapshot recovery and original-prior TL/sampling with reuse.
These checks do not validate production scientific calculations or affinity.

**Verification:** 197 affected regressions passed. The full suite reported
1,893 passed, seven skipped and the previously documented unrelated failure in
`test_combichem_3d.py::test_real_probes_pass_but_actual_fragment_combination_collides_with_itself`.
Editable installation, compileall, package/CLI imports and diff whitespace checks
passed. Read-only reconstruction of the actual iteration-2 MD-ranked top ten
confirmed exact previous-scaffold reuse with all ten elites compatible. No
production database rows, saved snapshots or native jobs were changed or launched.


## Reuse previous LibInvent scaffold when internal sidechain cuts are unavailable (2026-11-04)

**Confirmed user requirement:** extend validated previous-scaffold reuse to the
reported iteration-4 failure, where the best elite has a one-carbon methyl
sidechain with no eligible internal single bond. This supersedes the earlier
missing-internal-cut stop rule for new adaptive LibInvent snapshots. Keep ranked
10 -> 5 -> 2 -> 1 search and prefer a validated new core when possible.

At the terminal best-elite fallback, if either old sidechain has no eligible
internal cut, reuse exactly N-1's saved MCS and attachment-bearing scaffold.
Retain saved-core, two labelled terminal single-bond attachment and fixed docking
query validation. Require exact isomeric decomposition/reassembly of the best
elite and at least two originally selected training elites. Invalid saved
scaffolds/chemistry, incompatible best elites, insufficient previous-scaffold
training support and MCS timeouts still stop. Do not split rings or substitute
old boundary cuts to manufacture new internal attachment positions.

Persist source=previous_mcs_reused_attachments, fallback_reason=
missing_internal_sidechain_cut, fallback_sidechain_label, compatible elite IDs,
original ranked source IDs, previous scaffold and terminal attempt status=
reused_attachments. New ranked snapshots use policy
ranked_halving_single_elite_sidechains_v3. Logs identify the missing-cut reason
and continued new decoration generation using existing attachment positions.
The insufficient-training fallback retains its existing validation and reason.
Preserve the original selected TL population, original-prior restart, vocabulary
checks and minimum-two usable pairs. Existing immutable snapshots, compounds,
results, submitted jobs and independent combichem protocols remain unchanged.
Regression tests validate molecular graphs/workflow recovery, not production
TL/sampling or affinity.


**Verification:** 233 affected scaffold, vocabulary, iteration and combichem
regressions passed; compileall, package/CLI imports and diff whitespace checks
passed. Read-only reconstruction of the actual iteration-3 MD-ranked top ten
reproduced 10 -> 5 -> 2 -> 1 with missing_internal_sidechain_cut at label 1 and
all ten elites compatible with the exact preceding scaffold. During verification,
the existing supervisor picked up the change, saved the v3 fallback snapshot,
generated iteration 4's 10,000 compounds and advanced its 5,000 druglike passes
to ligprep_running. No manual database edits, resets or job submissions were
performed. This is workflow evidence, not scientific accuracy validation; the
full test suite was not rerun for this extension.


## Reject unusable adaptive LibInvent MCS candidates (2026-11-05)

**Observed runtime bug:** iteration 2 accepted a different top-two MCS whose
attachment-bearing scaffold could not decompose either source elite, leaving
zero usable TL pairs. A matching common substructure alone does not establish
valid attachment boundaries or nonempty decorators.

**Implementation repair:** before accepting a different automatic ranked MCS,
require exact isomeric decomposition/reassembly of every elite in that ranked
prefix. Record `elite_decomposition_failed` and continue the existing halving
and validated best-elite/previous-scaffold fallback when this check fails.
Preserve saved immutable snapshots, original ranked TL inputs, vocabulary and
minimum-two checks, original-prior restart and fixed docking constraints.
This validation applies to new snapshots; it does not reset saved plans or jobs.
Regression tests include the reported EGFR top two and undeclared branches.
Read-only reconstruction of the actual top ten selects the validated previous
scaffold; all ten reconstruct exactly and pass the saved vocabulary checks.
These checks do not validate external TL/sampling or affinity.

**Verification:** 148 focused regressions passed. The full suite reported 1,901
passed, seven skipped and the previously documented unrelated
`test_combichem_3d.py::test_real_probes_pass_but_actual_fragment_combination_collides_with_itself`
failure. Compileall, package/CLI imports and diff whitespace checks passed.
No production database, saved plan, calculation or submitted job was changed.


## LibInvent hydrogen decorations (2026-11-05)

**Confirmed user requirement:** support an unsubstituted attachment position as
hydrogen in LibInvent elite decomposition, training and sampled-product assembly.
This supersedes the earlier prohibition on hydrogen decorators for this LibInvent
path. Keep exactly two declared attachment sites and the original prior, selected
elite population, vocabulary gate and minimum-two usable training-pair gate.

**Implementation choice:** represent an ordinary hydrogen decoration by a whole
fragment `*`, e.g. `*|*CN1CCCC1`. This uses the original prior's existing tokens;
do not introduce unsupported `[H]` training tokens or empty fields. After the
existing heavy-atom decomposition fails, match a temporary explicit-H copy, keep
all undeclared-branch/contact/overlap checks, and accept only exact canonical
isomeric decomposition/reassembly. Do not replace isotope-labelled hydrogen by
ordinary H or change charge, bond order or stereochemistry to make a pair fit.
Automatic LibInvent candidate validation uses the same hydrogen-aware checks.
Shared combichem decomposition, fragment admission and assembly remain unchanged.

Both local and SSH LibInvent sampling/TL run through the standalone launcher.
Within that process only, expand a whole decoration `*` to native `*[H]` before
REINVENT assembly and remove ordinary explicit H from the product. Ordinary
fragments retain native behavior; blank fields remain invalid. Do not edit the
installed REINVENT package, prior, previously uploaded workers or saved scaffold
snapshots. A saved scaffold can now produce valid new TL pairs without replacing
its snapshot. Every new SSH invocation uploads its launcher into its own run
folder; preserve existing remote JobIds, directories and recovery semantics.
Models trained with this convention require this launcher when sampling.

Tests cover the reported two EGFR elites, one/two hydrogen decorations, same-atom
sites, isotope and stereochemical preservation, undeclared branches, connected
sidechains, invalid valence/fragments, training vocabulary and launcher routing.
These graph/runtime checks do not establish affinity or production sampling quality.

**Verification:** full suite: 1,920 passed, seven skipped, with the previously
recorded unrelated real-fragment collision assertion failure in
`tests/test_combichem_3d.py`. Compileall, package/CLI imports and diff checks passed.
A read-only CPU probe of the installed LibInvent original prior accepted both
reported H-containing pairs, produced finite likelihoods and gradients, and
reconstructed both molecules through the native assembly function with the
process-local adapter. No prior/model was saved by that probe. The existing
production supervisor independently loaded this change, accepted two of ten
selected elites without rewriting the saved scaffold, completed TL/sampling and
inserted new iteration-2 compounds. This is observed workflow compatibility,
not docking/GBSA accuracy or a guarantee of sampling diversity/quality.
