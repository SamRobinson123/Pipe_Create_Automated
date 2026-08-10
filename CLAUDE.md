# CLAUDE.md — GTM Analytics Context Index

This repo builds GTM reporting and forecasting on top of Salesforce (via Synapse) data:
weekly funnel dashboards, a win-probability model, and a pipe-create target/back-solve
model. This file is the entry point — it doesn't contain business logic itself, it routes
you to the right context file(s) before you write any query or code.

**Rule: load the relevant file(s) below before writing SQL, building a model, or touching
the pipeline. Don't rely on general knowledge of these tables — column names, filters, and
known pitfalls are documented and have already cost real debugging time (see each file's
"verified" notes).**

All file paths below are relative to `gtm-context/gtm/context/`, which is the actual context
folder and single source of truth — this CLAUDE.md is only the routing layer on top of it.
`gtm-context/gtm/context/README.md` is that folder's own master index (task→file map, full
file tree, source-table quick reference) — load it directly if this file doesn't cover your
task.

---

## Start here for any SQL

Load `gtm-context/gtm/context/sql/conventions.md` first, always. It covers stage/outcome logic,
date fields, financial field hierarchy, mandatory filters, and the territory join pattern that
every other file assumes you already know.

## Table reference — load based on what you're querying

| Table | File | Use for |
|-------|------|---------|
| `opportunity_live` | `gtm-context/gtm/context/tables/opportunity.md` | Current opp-level state, win/loss, MEDDPICC |
| `sku_nacv_fact` | `gtm-context/gtm/context/tables/sku-nacv-fact.md` | Product-level bookings/pipeline, win rate, deal-cycle length, tier/segment/source mix |
| `trf_opp_daily_snapshot_new` | `gtm-context/gtm/context/tables/opp-daily-snapshot.md` | Historical pipeline state, cohort/slip analysis, waterfall, coverage curve inputs |
| `Map_Booking_Team_Static_live` | `gtm-context/gtm/context/tables/territory-mapping.md` | Geo/Region/Territory rollup — required by every query that groups on territory |
| `call_summaries.csv` (Synapse serverless) | `gtm-context/gtm/context/tables/call-transcripts.md` | Raw call transcript pull |
| `call_signals_features.csv` | `gtm-context/gtm/context/tables/call-signals.md` | Derived call sentiment signals — dashboard/agent layer only, **not** a model feature source |
| Ready-to-run query templates | `gtm-context/gtm/context/sql/patterns.md` | Only if you need a full worked example — `conventions.md` is usually sufficient |

## Reference / non-data-contract knowledge

| File | Use for |
|------|---------|
| `gtm-context/gtm/context/reference/tricentis-competitive.md` | Product/competitor mapping — competitive-threat or build-vs-buy call signal analysis |
| `gtm-context/gtm/context/reference/pipeline-workbook-v20.md` | The legacy Excel planning workbook (`Pipeline Creation Quarter Product V20.xlsm`) — waterfall/transpose mechanics, In-Q vs Pre-Q win-rate split, slip weights, pull-in, exec-summary identities. Load when touching `pipeline/exec_summary.py`, the exec-summary page, the win-rate split, or reconciling app output against the workbook |

## Models — load design before code, every time

| Model | Design | Implementation |
|-------|--------|-----------------|
| Win probability (per-opp `Closed Won` likelihood) | `gtm-context/gtm/context/models/win-probability-design.md` | `gtm-context/gtm/context/models/implementation.md` |
| Pipe create target / back-solve (how much pipe must be created to hit a bookings target) | `gtm-context/gtm/context/models/pipe-create-target-design.md` | `gtm-context/gtm/context/models/pipe-create-target-implementation.md` *(not yet written)* |

**Win probability** feeds `Win_Prob` into `scored_opps.parquet` / `gtm_intel.parquet` for the
dashboard. **Pipe create target** is a separate, non-ML back-solve (flat historical rates +
direct division, not a fitted model) — see its design doc for why an optimizer/classifier was
explicitly ruled out. The two models don't share code; the pipe-create model does not consume
`Win_Prob` — it uses an aggregate historical win rate computed independently.

## Full pipeline integration

`gtm-context/gtm/context/analysis/gtm-dashboard.md` is the integration layer — ties coverage,
pipe-create actuals, win probability, and call sentiment into one dashboard. Load it when
working on `pipeline/run.py`, `pipeline/coverage.py`, `pipeline/pipe_create.py`, or the
dashboard output schema. It requires everything above except the competitive-reference file.

`gtm-context/gtm/context/analysis/coverage-curve.md` — coverage mechanics specifically (open
pipe, LTB, coverage×WoW). Load when working on the coverage curve in isolation from the rest
of the dashboard.

---

## Task-based quick routing

- **Writing any SQL query** → `gtm-context/gtm/context/sql/conventions.md`, then the relevant table file above
- **Win rate, deal-cycle length, or tier/segment/source mix** → `gtm-context/gtm/context/tables/sku-nacv-fact.md`
- **Slip, waterfall, or historical cohort tracking** → `gtm-context/gtm/context/tables/opp-daily-snapshot.md`
- **Anything grouped by Geo/Region/Territory** → `gtm-context/gtm/context/tables/territory-mapping.md` (mandatory join, never derive with CASE)
- **Building or extending the win-probability model** → `gtm-context/gtm/context/models/win-probability-design.md` → `gtm-context/gtm/context/models/implementation.md`
- **Building or extending the pipe-create target model** → `gtm-context/gtm/context/models/pipe-create-target-design.md`
- **Competitive/call-signal analysis** → `gtm-context/gtm/context/reference/tricentis-competitive.md` + `gtm-context/gtm/context/tables/call-signals.md`
- **Full dashboard/pipeline work** → `gtm-context/gtm/context/analysis/gtm-dashboard.md`

---

## Implementation conventions — read before writing any code

- **Notebooks, not scripts, for model/analysis code.** The pipe-create target build (and any
  new model work) should live in a Jupyter notebook — same pattern as
  `notebooks/win_probability.ipynb` — not a `.py` script, at least for the initial build.
  Notebooks make it possible to check each step's output before trusting the next one.
- **Every code cell gets a markdown cell above it** explaining, in plain language, what that
  cell does and why — not just a docstring or inline comment. The goal is that someone
  checking the notebook can follow the logic and catch an error or a context discrepancy
  (wrong filter, wrong table, misapplied assumption) without having to read the code line by
  line first.
- **Least and simplest code possible, always.** Prefer a plain `pandas` groupby/merge over a
  clever one-liner, prefer an obvious loop over a dense comprehension if it's clearer, and
  prefer duplicating three lines over adding an abstraction for something used twice. This
  matches the existing "Core principle" in `gtm-context/gtm/context/models/win-probability-design.md` and
  `gtm-context/gtm/context/models/pipe-create-target-design.md` — no ensembles, no premature helper functions, no
  cleverness that trades readability for fewer lines. If a cell needs more than a few lines
  to explain itself, that's a signal to break it into two cells, not to add more comments.

---

## Known landmines (see source files for full detail)

- Snapshot table (`trf_opp_daily_snapshot_new`) emits duplicate rows per (opp, date) —
  always `drop_duplicates()`.
- `sku_nacv_fact` mandatory filters (`Period = 'Period_1'`, excluded stages/teams) are not
  optional — omitting them returns garbage rows.
- Never use `Amount` or `Probability` on `opportunity_live` — legacy fields.
- Never derive Geo/Region/Territory with a CASE statement — always join the mapping table.
- Win rate and deal-cycle assumptions should use a trailing window (4–6 quarters), not
  all-history — conversion has degraded YoY.
