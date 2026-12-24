# Versioned extraction benchmarks

The Bench page and `kb.benchmarks` share a single application service. Inference,
importing predictions, evaluation, and exporting are independent operations.
Nothing starts inference or a model request merely by opening the page.

## Data contract

Create a benchmark, save a draft version, verify its source objects, then publish
it. Published GT, routes, documents and imported result bundles are immutable.
GT changes require a new version. Document objects are SHA-256-addressed in the
private `benchmarks` object-store bucket and verified on read.

An abbreviated, synthetic manifest:

```json
{
  "schema_version": "1",
  "evaluation_only": true,
  "cases": [{
    "case_id": "EXAMPLE-01",
    "title": "Synthetic peptide example",
    "method": "rule_backbone",
    "targets": [{
      "target_id": "core",
      "name": "Core peptide",
      "backbone": "AAA",
      "count_unit_ids": ["core"]
    }],
    "documents": []
  }]
}
```

For inference, use `evaluation_only: false` and provide prepared Markdown/text
documents. Upload a document through `/api/bench-documents`, or freeze the
processed artifacts of an explicit Project ID using `kb.benchmarks.freeze_project`.
PDF conversion must be completed beforehand. Text names are basenames; resource
names may include relative folders such as `images/figure.png`. Absolute paths,
parent traversal and conflicting resource names are rejected. Source Project
freezing verifies the registered primary-content or known bundle-hash format.

`llm_judge` cases specify a nonempty `acceptance_criteria` for each target and
may describe component-based answers. `count_unit_ids` fixes the denominator:
a two-component answer can contribute two units, while a name-only polymer can
contribute one. IDs and canonical backbones must be unique within the case.
Rules and Judge routes are chosen in GT, without automatic route switching.

External prediction format:

```json
{
  "schema_version": "1",
  "version_id": "PUBLISHED-VERSION-ID",
  "stage": "external",
  "source_label": "My extractor",
  "predictions": [{
    "case_id": "EXAMPLE-01",
    "status": "COMPLETED",
    "templates": [{"template_name": "Core peptide", "sequence": "AAA"}]
  }]
}
```

Every case must be present. `templates: []` is an explicit empty answer; a
missing field is invalid input. Complete template objects, including notes and
blank sequences, are preserved. Functional modules are never imported into the
scored templates by the application. Original statuses, source hashes and
record references belong in each prediction's `provenance`.

The Web import section can download a result template for the selected dataset
version. The wrapper is shared across benchmarks; it pre-fills the version ID,
all case IDs, and titles in provenance, **without GT**. Blank entries start as
`INTERRUPTED` with an explicit fill-in error, rather than invented successful
answers. Replace each with its actual status, complete templates, and error.
An explicitly completed empty extraction is `COMPLETED` with `templates: []`.
The inline synthetic example describes the fields. The selected existing result
bundle can also be downloaded in this import format. Evaluation-report JSON is
a separate export and cannot be imported directly as a prediction bundle.
Importing saves a bundle; only the separate Eval action starts scoring.

## Inference and isolation

Choose a source Space and model. Each InferRun freezes the Space schema and
prompts, enabled processor order, skill content and resources, script bytes,
model name, request timeout, retry configuration, vision model and code hashes.
Credentials remain local and are never included in snapshots. Queued runs refuse
execution if the captured code changed; create a new run for a new implementation.

Each run uses a reserved validation Space; every case attempt uses a fresh
Project/Frame. Successful cases are preserved on retry. Earlier attempts remain
inspectable. Normal dataset lists exclude validation workspaces before pagination.
The tool-bound database filters all mapped reads to the current case, rejects
raw SQL/bulk updates, and validates writes at flush/commit. Object access is
read-only and limited to frozen inputs. Transaction locks fence commits against
Bench and background-job cancellation. GT and prior answers are not part of the
agent runtime. Uploaded Python remains subject to MKB's existing trusted-code
opt-in; tool scoping is not an OS sandbox for trusted scripts.

V1 uses **closed documents**: reading tools are available, external searches are
disabled and recorded as such in the run. This differs from an unrestricted
External Finder run. Compare runs with the same document and tool-access policy.

Initial, individual postprocessor and final snapshots retain full projection
records. Stage result bundles contain only complete templates. A successful
initial snapshot survives a later postprocessor failure; the final prediction
then records the failed attempt, rather than silently using the earlier answer.
Stopping a run prevents late scores/checkpoints from becoming completed results.
A server restart marks active runs interrupted and never restarts paid work.

## Scoring and Judge

Rule matching uses a saved valid `normalized_sequence`. Only an absent/empty
normalized field permits a deterministic backbone view of the original `sequence`.
A nonempty invalid normalized field is `NEEDS_REVIEW`, never silently repaired
from the original field. The stored Agent result
is never overwritten. Explicit repeat units can expand; unknown polymer length
is never invented. Modifications and terminal groups are outside this rubric.
Only explicitly listed auxiliary backbones are neutral.
Accepted notation includes standard title-case three-letter residues, explicit
phosphoresidues (`pSer`, `pThr`, `pTyr`), and single-residue counts such as `S5`.
An attached `[P]` on S/T/Y is ambiguous by default. Its meaning must be frozen
in the case's `notation_policy`: `attached_p` is `phosphate` or `proline`, with
nonempty `evidence` giving the source adjudication. Candidate notes and whichever
interpretation would match GT cannot choose this policy. Existing published
versions remain immutable; add the source policy in a new version. Ordinary
SP/TP/YP and explicit proline repeats `[P]3` preserve real P residues.
Parsing creates a comparison view only. A valid but incorrect saved normalized
sequence is still scored as saved, even if the original notation was correct.
Unsupported nonempty notation, ambiguous notation and invalid/oversized repeats
produce per-record review reasons and block an official score, rather than
silently becoming Agent false positives. Missing sequence remains missing data
under a rule task. Repeat expansion is capped at 20,000 residues in total.

The Judge sees the fixed acceptance criteria and **every field of each template**.
It classifies targets and candidates, with literal quotes from referenced
templates. It does not return numeric scores. The program computes TP/FP/FN and
deduplicates extra **backbones**, independent of the Judge's group count.
Mixed identities or conflicting classifications become `NEEDS_REVIEW`.
An extra group containing several records without resolved sequence identities
also requires review: merging unnamed entities cannot establish their FP count.
Several candidate groups may support the same core target; the target itself is
still judged and counted once. Example names in GT are not an exhaustive list,
but auxiliary candidates must establish an allowed complete object identity;
arbitrary sequence fragments are not made neutral by resemblance.
Extra JSON fields, fabricated quotes, duplicate keys/IDs and coverage failures
are rejected. Truncated, filtered or otherwise incomplete responses cannot score,
even if they contain a syntactically valid JSON prefix; reasoning without a final
answer is not a verdict. Responses are saved before validation and never repaired.

SDK/HTTP Judge defaults retain DeepSeek, temperature 0, disabled thinking,
3,000 output tokens and a 120-second timeout. The Web page explicitly selects
thinking enabled/high and 8,192 tokens by default, for both Eval and Infer+Eval.
Use `EvalSpec.thinking` and `reasoning_effort` to select it programmatically;
combined runs freeze this separately in `AgentSpec.eval_spec`. Thinking requests
omit temperature because the provider ignores it in that mode. Thinking mode,
effort and output budget are part of cache identity and comparison checks.
Local credentials follow MKB's `LLM_API_KEY`/`LLM_API_BASE`
settings (with the existing OpenAI-compatible fallback). Cache keys include the
exact payload, prompt, model and generation settings. Only validated decisions
are reusable. Re-evaluation/export never silently initiates inference. Exporting
never calls any model. Disable cache explicitly to request a new Judge decision.

Displayed metrics:

- Micro P = TP / (TP + FP), R = TP / (TP + FN), F1 = 2TP / (2TP + FP + FN).
- Core-full-hit rate: all GT units found; extra predictions do not affect it.
- Paper exact accuracy: all GT units found and zero extra predictions.
- GT-unit-weighted mean paper F1 is also retained in the summary.
- Inference failures, NOT_RELEVANT results and evaluation failures are counted
  separately. Inference failures contribute missing GT units, keeping the full
  denominator. Invalid/uncertain Judge decisions do not become official scores.

Scores from incomplete or unresolved evaluation are explicitly provisional.
`official` describes complete automated scoring, not independent scientific
certification. Literal evidence validation does not establish semantic truth.
Comparisons require identical dataset versions, scorer hashes and Judge prompts.
JSON exports preserve the complete payload; Excel includes metrics, case scores,
raw template records, provenance and raw Judge responses. Cells exceeding Excel's
length limit are explicitly truncated with a pointer to the full JSON export.

## CLI / SDK / HTTP

```bash
mkb bench list
mkb bench create "My benchmark"
mkb bench draft BENCHMARK-ID --input manifest.json
mkb bench validate VERSION-ID
mkb bench publish VERSION-ID
mkb bench import-results VERSION-ID --input results.json
mkb bench eval BUNDLE-ID
mkb bench infer VERSION-ID --space-id SPACE-ID --model openai/MODEL
mkb bench infer VERSION-ID --space-id SPACE-ID --model openai/MODEL --evaluate-after
mkb bench retry INFER-RUN-ID
mkb bench export EVAL-RUN-ID --output new-report.xlsx
```

The CLI waits synchronously; the Web UI uses durable JobActions and status polling.
The Web page retains the selected inference/evaluation and active tab in its URL
(`infer_run_id`, `eval_run_id`, `bench_tab`) so a reload restores the same run.
Result selectors, case details and snapshots label initial and final stages
explicitly; refreshing only reads persisted progress and never starts another run.
The inference list highlights the selected run. A separate, labeled detail
section binds its cost card, frozen configuration and paper list to the full run
ID and Space version. The paper list includes unstarted cases; selecting a paper
shows only that run's stage snapshots, with earlier attempts available separately.
Switching runs resets the paper/attempt selection and cost component so another
run's results or costs are not displayed under the new header. The former pinned
baseline banner and its navigation shortcuts were removed; historical baselines
and human evaluations remain available in the ordinary selectors. Presentation
metadata still provides default selection and validated cross-version links.
HTTP routes are under `/api/benchmarks`, `/api/bench-versions`,
`/api/bench-infer-runs`, `/api/bench-bundles`, and `/api/bench-eval-runs`.
Publishing requires publish permission; inference/evaluation/retry require job-start
permission. Startup adds seven `bench*` tables using `checkfirst`; it does not
drop/replace original scientific tables.

## Validation and private datasets

Unit/API tests run offline. Set `MKB_BENCH_TEST_DATABASE_URL` to a dedicated
PostgreSQL database with pgvector for integration tests; each test uses and removes
its own random schema. Never point tests at an irreplaceable database.

The real paper dataset, GT, historical predictions, raw responses and import
scripts stay outside this checkout under the user's private research directory.
The repository contains synthetic fixtures only. Historical mixed-version results
must be labeled as such; they are not a fresh, uniformly rerun baseline or an
independent generalization estimate.

## Reversible display curation

List endpoints accept `include_archived=true`; otherwise archived metadata is omitted. `POST /api/bench-records/{kind}/{id}/archive` accepts `{"archived": true, "reason": "..."}` or `{"archived": false}`. Scientific states, frozen manifests, prediction objects, scores, and evidence are preserved. Archiving an active run or a parent with active child work is refused. Direct read/export remains available. Archived version numbers are never reused.

`Benchmarks.configure_presentation(version_id, specification)` links a published scoring version to one full inference plus initial/final/human evaluations for default display. It validates identical frozen documents, complete official coverage, correct stages, and equality of all initial/final template snapshots with the selected bundles. It stores presentation metadata outside the frozen manifest and retains original version ownership. This supports rescoring unchanged predictions with an adjudicated GT without pretending that a different extraction was run.

## Reproduce the mineral v27 configuration

The [v27 release](../examples/spaces/biomineralization_v27.json) contains the
schema, extraction and review prompts, search policy, ordered processors and
normalizer checksum. It is a portable recipe. Use the installer below because
a generic Space import cannot resolve database-local script IDs. The older
`biomineralization_templates.json` is a legacy example and omits these bindings.

Run from the repository root with MKB installed. The offline command needs no
credentials. The other two commands use the configured PostgreSQL database.

```sh
python scripts/mineral_v27.py
python scripts/mineral_v27.py --check-installed
```

For a new deployment only, provision the MKB schema first. Review the
[normalizer](../examples/skills/sequence_normalizer/sequence_normalizer.py)
and the Python execution policy. An administrator must explicitly enable
`MKB_ALLOW_UPLOADED_PYTHON=true` for trusted installation and execution.
Run `python scripts/mineral_v27.py --install` from the backend working
directory with its configured storage. The installer verifies the checksum,
registers the script with a fresh ID and creates the Space in a single database
transaction. An identical existing Space is left intact. A different one
causes an error. No script runs during installation. The local revision
starts at 1, while v27 identifies the released configuration.

The processor order is Default reviewer, External Finder, then seq_norm.
Normal operation permits the configured searches. The Bench runner restricts
processors to the frozen documents. As in the release, `review_trackable` is
false. Run experiments in an isolated Bench workspace to avoid editing
production results. Configuration reproducibility does not recreate a
historical composite score, source papers, credentials or a model service.

## Where changes belong

| Purpose | Maintained location |
| --- | --- |
| Public contracts, runs, snapshots, exports | `src/mkb/benchmarks/{models,service,inference,reports}.py` |
| Mineral sequence scoring and Judge | `src/mkb/benchmarks/{scoring,judge}.py` |
| Public extraction configurations | `examples/spaces/` |
| HTTP and CLI entry points | `src/mkb/web/routers/benchmarks.py`, `src/mkb/benchmarks/cli.py` |
| Page, components and API | `frontend/src/pages/BenchPage.tsx`, `frontend/src/components/Bench*.tsx`, `frontend/src/api/benchmarks.ts` |
| Reproducible synthetic checks | `tests/test_benchmark*.py` |
| Bench usage and design | This document |

Keep datasets, ground truth, credentials, database snapshots, traces, model
outputs and local-only tools outside Git. Use a temporary directory for
one-off verification. Promote reusable verification into tests. Commit a
reviewable change with its tests and docs, push only to an authorized feature
branch, and compare remote and local commit IDs. Do not force-push or merge
without approval. Report any test skips and unpushed commits.

### Release checklist

1. Inspect `git status --short` and the staged diff. Review configuration and
   fixtures for private data. Run `python scripts/mineral_v27.py` and, on a
   configured workstation, `python scripts/mineral_v27.py --check-installed`.
2. In a clean checkout install `.[all,dev]`, run `python -m pytest` with a
   disposable pgvector database and build the wheel. In `frontend/` run
   `npm ci`, `npm run lint` and `npm run build`. Report skips and failures.
   The release tests check tracked entry points and known runtime paths.
   They do not replace review of the contents of the staged diff.
3. Push only the approved branch. Confirm `git rev-parse HEAD` matches
   `git ls-remote --heads origin refs/heads/BRANCH` for that branch.

## Ionic conductivity

Use the same Bench page, API and stage bundles as the mineral benchmark.
The [example Space](../examples/spaces/liverpool_ionics_core_v4_3.json)
contains general extraction and review instructions only. Import it as a
separate Space. The reviewer receives deterministic diagnostics and visual
tools when the Space has a measurements table. Logarithms and checks live
in snapshot diagnostics. Raw Agent rows are never patched by the scorer.

### Code map

| Path under `src/mkb/benchmarks/ionics/` | Role |
| --- | --- |
| `dataset.py` | Check a local release, retain the source IDs and bounds, optionally prepare private text and images |
| `values.py` | Parse formulas, temperatures and units, diagnose missing evidence and conflicting components |
| `scoring.py` | Group experimental rows, match one-to-one and aggregate record, field and paper metrics |
| `__init__.py` | Table selection and scorer fingerprint |

The page-specific tables live in `frontend/src/components/BenchIonics.tsx`.
Synthetic examples are in `tests/test_benchmarks_ionics.py`. The PostgreSQL
test in `tests/test_benchmarks_inference.py` exercises both stages with
substitute agents and a dedicated temporary schema.

### Import

Run from an initialized local MKB environment. For assessment alone, omit
`--with-documents`. For a full version the `pdf`, `materials` and `all` extras include
pypdfium2 and Pillow. The optional page renderer needs no API. It captures PDF
text and full page images for the primary PDF and each PDF supplement. It
does not perform OCR. Verify figure legibility before launching paid jobs.
The manifest includes private GT and must stay in local storage.

```sh
mkb bench create 'Lithium Ionic Conductivity'
mkb bench draft-ionics BENCH_ID --input /path/to/release.freeze.json --with-documents
mkb bench validate VERSION_ID
mkb bench publish VERSION_ID
```

The draft command consumes a local lockfile with checksums for the rules
and a separate frozen GT manifest. It expects the release directory layout
defined by `load_release`. It never publishes or starts inference. Other
datasets may use a standard JSON manifest with the new method. Do not mix
methods from the two domains in the same version.

A minimal evaluation-only manifest using synthetic values follows.

```json
{"evaluation_only":true,"cases":[
  {"case_id":"demo","title":"Synthetic example","method":"ionic_conductivity_v1",
   "targets":[{"target_id":"a","source_type":"table","lower":0.01,"upper":0.01,
     "measurement":{"composition":"LiF","temperature":"10","conductivity":0.01}}]}
]}
```

Use `measurements` instead of `templates` in predictions. Include every case.
Download the version-specific result template on the Runs tab. Only use an
empty array with COMPLETED for an explicit empty result. A case with no
targets must include its adjudicated `empty_reason`. No Judge is called.

### Scoring conventions

- Retain every GT row. Each distinct normalized composition, temperature and
  representative conductivity **within one paper** contributes one unit.
  The alignment lists all GT IDs for that unit. One matching sample is
  sufficient. Two different documented samples sharing that triple can
  both be returned without an extra penalty. Repeating the same sample is
  an extra prediction. Explicit matching sample labels and unique preparation
  temperatures disambiguate samples. Arbitrary natural-language paraphrases
  are not guaranteed to resolve.
- Exact numbers use decimal units in S/cm and Celsius. RT remains symbolic.
  Only targets marked 图读 can specify a nonzero inclusive conductivity interval.
  Do not infer component, unit or charge corrections from the answer key.
- Maximum bipartite matching determines hits. A second alignment using two
  equal fields explains errors without awarding partial record credit. The
  same pairs drive all three field diagnostics. Known auxiliary triples are
  neutral. Excluded outputs are errors. Unresolved novel entries are provisional
  extras and block official status. Changes to a frozen reference require a
  new version.
- Micro metrics pool positive papers. Macro F1 weights each positive paper
  equally. Full hit allows extras, exact requires no extras. Successful empty
  controls and their extra records are reported separately. Failure cannot
  pass an empty control. Incomplete or failed runs are never official.
- Keep raw, scored and derived counts separate. A perfect GT replay tests
  the software only. It is not an extraction baseline.
