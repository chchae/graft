# T1–T9 current progress

## 2026-12-06 publication: CReM parallelism and LigPrep CPU budget

Final combined source/test verification: **3,358 passed / 8 skipped / zero
failures** (132.75 s; 361 warnings). Compileall, package/CLI imports and staged
whitespace checks pass. This includes the parallel site/2D-pool implementation,
its durable recovery tests, and four LigPrep subjobs per explicit CPU slot
(capped by input count). The EGFR example publishes only `ligprep-cpus = 384`,
producing `-HOST slurm-cpu:384 -NJOBS 1536` for 50,000 inputs. Other pre-existing
example changes, AGENTS edits, input deletions, production DB/output/jobs and
local diagnostic/backup artifacts are excluded. Earlier wheel/source-signature
audits describe their CReM implementation snapshot; this final suite also covers
the subsequent LigPrep scheduling update. No production job was canceled,
resubmitted or reset to publish the source.

## 2026-12-06 parallel CReM sites and 2D pools — applied

The approved performance change is applied to the working tree. Existing
16 local claim owners now multiplex SQLite-claimed site tasks through their
assigned native slots; a parent's sites no longer execute as one serial planning
call. Site tasks from all parents can fill the 384-slot allocation when enough
independent work exists. Probe seeds, site/radius ordering within each site,
CReM options and chemistry remain unchanged. Each site has its own fsynced
journal. Native calculators perform no workflow SQL.

Global 2D canonicalization and quality/fingerprint calculations use bounded
64-molecule chunks on the existing allocation. Idle owners release calculator
sessions at the pool barrier, allowing the pool owner to use all allocated slots.
Replies are consumed in the original input order; parent-balanced admission,
duplicate/operation ownership, identities, descriptor values, fingerprint bytes,
anchor keys and downstream diversity policy remain unchanged. Ordinary local/
SSH planning retains its sequential compatibility behavior.

Final installed verification: **3,351 passed / 8 skipped / zero failures**
(137.36 s; 361 warnings, including the existing Python fork deprecations).
Seventeen new cases cover concurrent claims, reverse completion order, site
journal isolation/replay, transport/storage/deadline recovery, additive migration,
zero-site parents, ordered bounded maps, workflow-DB-free native calculations,
serial/native plan-and-probe equality and two-owner pool-session handoff.
Compileall, package/CLI imports and whitespace checks pass. All 138 runtime
Python files match the final wheel, which passes isolated import/canonicalization
smoke checks. All 127 untouched original runtime modules remain byte-identical.

Additional before/after audits compare complete candidate rows in 12 seed/target
cases and complete parent plans/probe histories with a real toy CReM library,
including saved-report reuse and missing-radius errors. The candidate's earlier
full suite passed 3,348 cases before the final three migration/parity cases were
added. Local socket/tiny-chemistry tests do not establish production throughput,
affinity or continuous full-core occupancy. Actual speedup needs measurement in
a new generation run; the already-running iteration 9 was not restarted.

Original source, candidate, final wheel, hashes, equivalence reports and installed
full-suite log are under `tmp/crem-parallel-20261206/`. The restoration tool
`python tmp/crem-parallel-20261206/restore-runtime.py --check` is read-only.
After stopping the relevant controller, `--restore` restores the preserved
original runtime and removes only this release's new source files, refusing later
source edits. A same-path probe proves old/new signatures differ and restoration
recovers the exact original signature. No production restoration, DB/job/claim/
output mutation or saved-fingerprint rewrite was performed by this development
work. The source change applies to new generation jobs; retain the original
runtime for original-version unfinished-run recovery.

## 2026-12-05 Git publication verification

The publication includes the completed ownership refactoring and its regression
coverage, existing Glide basename/MD cleanup recovery fixes, the compact Amber
progress messages, and the user-requested `MAX_ITERATIONS 50` for new Glide
inputs. Final source/test tree: **3,334 passed / 8 skipped / zero failures**
(119.13 s; existing 352 warnings). Compileall, package/CLI imports and staged
whitespace checks pass. Target-specific example settings, input deletions,
production DB/output/job artifacts, AGENTS changes and local diagnostic bundles
are excluded. Earlier wheel/hash audits describe their dated refactoring
snapshot; subsequent requested logging/minimization changes are covered by this
final test run. No new external scientific calculation was submitted to validate
these changes.

## 2026-12-05 completion of the reviewed follow-up

The complete candidate is now **applied to the working tree**. Post-install full
suite: **3,334 passed / 8 skipped / zero failures** (131.54 s; existing 352
warnings). Compileall, imports, whitespace checks and isolated final-wheel
imports/temporary-schema/chemistry smoke checks pass. All 136 installed runtime
Python files match the final wheel; the 126 starting runtime files are either
identical to their original or match their explicitly listed candidate changes.
No production DB, target configuration, claim, job, output or saved hash was
modified by this rollout.

Recovery artifacts are under `tmp/refactor-complete-20261205/`:
`original/` preserves the starting tree, `runtime-before/` preserves the runtime,
and `deployment.json` records before/after source hashes. Run
`python tmp/refactor-complete-20261205/restore-runtime.py --check` for a read-only
integrity check. After stopping the relevant controller, `--restore` restores
this continuation's original runtime for original-version job recovery. It
refuses later source edits and never changes scientific data or job manifests.
Actual restore/re-check and refusal of later edits were tested on an isolated
copy; production restoration was not executed. The earlier Prime/Glide extraction
remains part of that starting version. Logs and machine-readable audits are in
the same artifact directory. This is a working-tree delivery, not a Git push or
a real external-program scientific validation.

All remaining reviewed ownership boundaries are implemented: DB domain modules
behind the compatibility facade, workflow SQL delegation, pure LibInvent
decomposition/refinement, focused combichem configuration helpers, and source
fencing for extracted DB implementations. The earlier Prime/Glide boundary work
remains in place. No ORM, universal scheduler, immutable settings rewrite,
scientific protocol change or CReM tail-policy change was introduced.

Candidate verification: **3,334 passed / 8 skipped**, versus **3,309 / 8** at the
start of this continuation. All 265 original database API signatures, decorators
and normalized function bodies match; 148 config cases match their original
values/errors. The wheel contains every exact runtime source and passes isolated
imports/temporary-schema/chemistry checks. Five CLI help entry points are
byte-identical, and compileall/import checks pass. Existing warnings remain.

Original sources, candidate, wheel and audits are kept under
`tmp/refactor-complete-20261205/`. The source guard extension deliberately changes
submission/generation identity; old incomplete work needs its original runtime.
The same-path old/new/restored fingerprint probe passes. Saved scientific hashes
and production DBs/jobs/results are never rewritten to accept a refactor.

## 2026-12-05 incremental follow-up

Prime orchestration bodies now live in `stages/prime_gbsa_flow.py` behind the
unchanged core APIs. Glide supervisor evidence inspection is owned by
`glide_recovery.supervisor_completion_reason`. Explicit compatibility bindings,
SQL/transaction semantics, recovery/publication order and native helper content
are preserved. This is the first applied unit of the newly reviewed plan;
fingerprint-sensitive database/config restructuring remains a separate step.
See the current DEVELOPMENT_HANDOFF entry for audit and review details.

Verification for this delivery:

- Full pre-change working-tree baseline: **3,297 passed / 8 skipped**.
- Final complete working tree: **3,309 passed / 8 skipped**, including 12 added
  cases. Existing 352 warnings remain; no original expectation was weakened.
- Pre-change core overlay with Prime/follow-up contracts: **39 passed**.
- Prime-focused tests: **266 passed**; intermediate driver/recovery group:
  **139 passed**; after the suite-lookup correction, output-path/gate/driver/
  stage/Amber group: **159 passed**.
- Prime normalized AST, legacy SQL text, 85 existing core signatures and all
  untouched core functions match the pre-change snapshot. All 122 untouched
  existing source files remain byte-identical, including fingerprint targets.
- Five CLI help entry points are byte-identical before/after. Compileall,
  package/CLI/new-flow imports and whitespace checks pass. A fresh wheel includes
  the exact final source and imports successfully without installing it into the
  shared environment. `agy-left` reported no actionable findings after review.

The first final-suite attempt caught early `args.schrodinger` evaluation in the
Glide gate. The implementation now resolves it only at native query time;
existing output-path expectations were retained and suite-less local-evidence
tests were strengthened. The final full-suite result above includes the fix.
Logs, source/CLI audits and before/after wheels are in
`/tmp/graft-refactor-20261205*`. These are verification artifacts, not a production
native smoke test or scientific energy benchmark. No production DB, native
submission, saved fingerprint or target-specific configuration was changed.

The verification figures below this follow-up are the historical November
baseline, not results for the December source tree.

Latest bug-fix verification: **2,904 passed / zero failed / seven skipped**.
See [verified Glide input recovery](../diagnostics/GLIDE_INPUT_RECOVERY.md).

Updated 2026-11-15 KST. This table describes the verified **local working tree**,
including previously existing uncommitted features. It is not an assertion that
all runtime changes have been committed or deployed. Historical phase reports
retain their original results; this is the current entry point.

| Phase | Current status | Implemented and retained scope |
|---|---|---|
| T1 | Complete within safe scope | Four unused imports removed; two fingerprint-sensitive candidates and legacy APIs retained |
| T2 | Main implementation applied | SMILES/fingerprint/Tanimoto ownership separated; legacy mutable binding and canonicalizer overrides retained |
| T3 | Main implementation applied | DB connection/schema/state/small-query ownership moved; adapters, some business SQL and core reverse hooks remain |
| T4 | Main implementation applied | TOML loading in config; initialization in project; original configure API and ordering retained |
| T5 | Complete within equal-contract scope | Three JSON writers shared; incompatible durability/standalone helpers kept separate |
| T6 | Six orchestration boundaries applied | Prime, training, MD, scaffold, Glide, driver; deeper native loops/scientific algorithms retained |
| T7 | Characterization expanded; runtime transition held | 17 new cases cover selection, singleton legacy binding, writer forwarding, failure cleanup and real fork inheritance |
| T8 | Local types/contracts documented | Existing narrow annotations retained; payload/ownership guide added; no global strict-check or broad typing rollout |
| T9 | Refreshed verification and documentation | Current full suite 2,904 passed / 0 failed / 7 skipped; science/live multi-host recovery remains unverified |

## Next boundaries

- Current `database.connect` and several query/state functions deliberately call
  core compatibility hooks. Direct leaf calls would remove tested monkeypatch
  seams; define that compatibility policy before removing the remaining cycle.
- Native SQLite context commits/rolls back and does not close the connection.
  The legacy adapter closes on exit. Do not unify these lifetimes implicitly.
- `_elite_training_rows` returns ordered `(usable, skipped)`: usable tuples are
  `(id, name, smiles, iteration, docking_score, score, heavy_atoms,
  ligand_efficiency, scaffold, decorators)`; skipped tuples are
  `(id, name, invalid_tokens_json, scaffold, decorators, reason)`. The caller
  captures decomposition/token callbacks before loading the prior vocabulary.
- `_freeze_new_md_selection` returns the original dictionary with `ids` and
  `settings`; remote compatibility/local preparation precede the existing atomic
  readiness/rank/claim transaction. A typing cleanup must not add coercion/schema
  validation or change None/exception behavior.
- `_recover_prime_gbsa_work` retains three mode-specific pollers and legacy JobId
  retirement ordering. It must not substitute cached output for native completion.
- Legacy distributed install remembers the first worker process-wide, local
  fallback forwards a non-None writer, Slurm omits it, and SSH temporarily assigns
  the child module search callable until child exit. These actual contracts are
  characterized, not endorsed as the future design. Explicit callable selection
  still requires a versioned/fingerprinted deployment and equivalent recovery,
  writer/claim and child-process behavior. No T7 runtime switch was made here.

## Release state

The follow-up is organized as six commits: the previously validated source/test
baseline (including its existing feature dependencies and earlier T2–T6 refactors),
MD/clash test expectations, process-exit checks, pytest isolation, T7 contracts,
and final evidence/documentation. The subsequent user push instruction authorizes
publishing the coherent current project source. Target-specific example changes,
input deletions, production outputs/databases and macOS metadata are excluded.

A smaller test-only Git candidate passed 2,624 cases with seven skips. Its runtime
lacked the existing local features, so its count is separate from the full current
working-tree result. The final complete source/test Git candidate is exported and
verified separately. The complete wheel/source archive remains an unpublished,
SHA256-identified package artifact; Git push does not install it on production.
See [the refinement report](REFINEMENT_REPORT.md) for all verification boundaries.
