# Pipe Create Back-Test UI — Design Spec

**Date**: 2026-08-07
**Status**: Approved design, pre-implementation
**Replaces**: `Pipeline Creation Quarter Product V20.xlsm` (24-sheet workbook) as the pipe-create
planning and presentation surface
**Builds on**: `pipeline/pipe_create_target.py` (working back-solve model) ·
`gtm-context/gtm/context/models/pipe-create-target-design.md` (model design — read it first)

---

## Purpose

A Streamlit app for building, validating, and presenting pipe-create targets to VP+ GTM
leadership. Three jobs:

1. **Show the assumptions** — every rate the model uses, where it came from, its sample size,
   and whether it was rolled up — so "where did this number come from?" always has an answer.
2. **Back-test the model** — replay closed quarters with only the data knowable at the time,
   compare against actuals, and decompose error by assumption block. This is the evidence gate
   for the design doc's "no ML unless flat rates prove too noisy" decision.
3. **Present forward targets** — pipe-create $ needed, opp counts, and per-rep productivity
   for the current quarter + 3 out, exportable for decks.

Audience: VP-level and higher GTM leadership (read). Single editor (Sam). Runs locally now;
architecture must not preclude hosting later.

Explicitly out of scope (decided during design):
- Manual override layers (`NACV Reassignment`, `Pipeline Reallocation` from the workbook) —
  the `Map_Booking_Team_Static_live` territory join solves this upstream.
- The gtm-dashboard integration layer described in `analysis/gtm-dashboard.md` — this is a
  standalone new report, not a tab in that dashboard.
- ML models — locked out by the model design doc until back-test results justify revisiting.

---

## Architecture

```
Synapse (az login + SYNAPSE_CONN_STR from .env)
   │  explicit "Refresh from Synapse" only (~2 min), never on page interaction
   ▼
data/ cache (parquet: fact deals, snapshot history, territory map)
   │
   ▼
pipeline/pipe_create_model.py   ← refactored from pipe_create_target.py
   │   pure functions: (dataframes, assumptions) → outputs
   │   no printing, no I/O, no connection handling inside the model
   ▼
app.py (Streamlit)              ← reads Targets.xlsx / Headcount.xlsx directly
   pages: Assumptions · Forward Targets · Back-Test · Productivity
```

### Components

**1. `pipeline/synapse_pull.py`** — connection + pull + cache
- `get_conn()` (AAD token via AzureCliCredential — existing pattern, moves here unchanged)
- One pull function per source: fact deals (sku_nacv_fact, trailing window + open pipe),
  snapshot history (trf_opp_daily_snapshot_new, full back-testable range + 14-day buffer),
  territory map. Each writes a parquet to `data/` with a pulled-at timestamp.
- Pulls wide enough date ranges that back-testing any quarter in range needs no re-pull:
  snapshot history from ~2 years back; fact table unfiltered by stage so both closed
  (assumptions) and open (current pipe) states are in one cached file.

**2. `pipeline/pipe_create_model.py`** — the model, as pure functions
- Refactor of `pipe_create_target.py`'s four blocks + back-solve. Signatures take dataframes
  and parameters (`as_of` date, trailing window, sample floor) — never connections.
- `compute_assumptions(fact_df, snap_df, bts_df, as_of, trailing_quarters, sample_floor)
  → assumptions DataFrame` (win rate, slip dist, waterfall dist, mix splits, ASP, open pipe,
  sample sizes, rolled-up flags). `as_of` is what makes back-testing work: all trailing
  windows end there, and no input row after it may influence any rate.
- `back_solve(assumptions, targets_by_territory, quarters_ahead) → results DataFrame`
  (per territory: target, expected-from-open-pipe, gap, pipe-create needed, tier/source split).
- ASP joins the model here (from the workbook's `ASP` sheet logic): trailing average
  Product NACV per opp at territory grain, same trailing window / rollup rules as the other
  blocks. Opp counts = pipe-create needed ÷ ASP.
- Existing correctness fixes carry over: string bucket keys ('0'/'1'/'2'/'3+'),
  `transform('sum')` for percentages, `pd.to_datetime` on pyodbc date columns,
  `include_groups=False`, whitespace-stripping on Excel territory keys.
- `pipe_create_target.py` remains as the CLI entry point, reimplemented as a thin wrapper
  over the model module (same terminal output as today).

**3. `pipeline/backtest.py`** — replay engine
- `replay_quarter(q_start, fact_df, snap_df, bts_df, targets) → BacktestResult`:
  - Assumptions via `compute_assumptions(..., as_of=q_start - 1 day)` — no look-ahead.
  - Day-1 open pipe from the snapshot table using the verified buffer pattern:
    first-seen computed over the full frame (14-day pre-quarter buffer included),
    filtered to in-quarter after the min.
  - Actuals from the same snapshot cohort: actual bookings, actual pipe created, actual
    in-quarter conversion of that quarter's creates.
  - "Actual needed pipe" = actual bookings ÷ actual in-quarter conversion — same
    definitional shape as the model's back-solve, so predicted vs actual is apples-to-apples.
- Error decomposition: recompute the model's prediction swapping in one actual rate at a
  time (actual win rate, actual slip, actual mix) and attribute the error movement to each
  block. Output: per-quarter, per-geo/territory table of miss-by-block.

**4. `app.py` + `pages/`** — Streamlit UI (pages detailed below)
- Session-state scenario store: overrides keyed by (block, territory). Model calls receive
  base assumptions merged with overrides.
- Renders only from `data/` parquet cache + the two Excel files. Shows freshness stamps for
  all three sources. "Refresh from Synapse" button triggers the pulls with a progress
  indicator; refresh failure keeps the old cache and shows a warning banner.

### Data flow rules

- The app never talks to Synapse during rendering. Cache-only.
- `Targets.xlsx` and `Headcount.xlsx` stay Excel (they arrive from finance as Excel); read
  at app load with last-modified stamps shown. Territory keys stripped of whitespace.
- Scenario overrides live in session state only — never written to the cache or the Excel
  files. A visible banner ("SCENARIO — N assumptions modified") appears on every page while
  any override is active, so a screenshot can't be mistaken for the base case.

---

## Pages

### 1. Assumptions
- One card per block: Win Rate, Slip, Waterfall, Mix Split, ASP. Each shows the
  per-territory table, trailing window, sample size, and a badge where the territory
  borrowed its Region/Geo rate (`Rolled_Up`).
- Scenario controls per block: override values (absolute or delta). All pages react.
- Reset-to-base button; scenario banner as above.

### 2. Forward Targets
- Quarter table (current + 3 out), expandable Geo → Region → Territory.
- Per territory: bookings target, expected-from-open-pipe, gap, pipe-create needed,
  tier/source split, implied opp count (÷ ASP).
- Quarters beyond Targets.xlsx coverage show "—" with an explanatory note — never fake $0
  in the UI (the CLI keeps its $0 convention; the UI is the presentation layer and must not
  show a zero that reads as "no pipe needed").
- Export current view to xlsx/csv.

### 3. Back-Test
- Quarter picker (closed quarters with sufficient snapshot history).
- Side-by-side: model-predicted (day-1 replay) vs actual — bookings from open pipe,
  pipe-create needed vs pipe actually created, and its actual conversion.
- Error decomposition panel: miss attributed per assumption block (win rate / slip / mix) —
  the "which block is noisy" evidence.
- Accuracy trend chart across all back-testable quarters, Geo and Territory grain.
- Quarters before Targets.xlsx coverage: predicted-vs-actual bookings comparison only, with
  an explicit note that target/gap framing is unavailable (no fake zeros).

### 4. Productivity
- Pipe-create-needed ÷ reps (Headcount.xlsx) per territory per quarter.
- Compared against that territory's historical pipe-created-per-rep (from the fact data).
- Flag rows where the ask exceeds the territory's historical max per-rep production.

---

## Error handling

- Missing target rows → "—" in the UI, never silent zeros.
- Thin samples → rolled-up badge (existing SAMPLE_FLOOR logic), visible wherever the rate
  is shown.
- Synapse refresh failure → keep serving previous cache, warning banner with the error.
- Missing cache (first run) → single guided state: "No data cached yet — run refresh"
  rather than a stack trace.
- Excel files missing/malformed → page-level error naming the file and expected columns.

## Testing

- Unit tests (pytest) on `pipe_create_model.py` and `backtest.py` with small synthetic
  dataframes:
  - Back-solve algebra (known inputs → hand-computed pipe-create needed).
  - Cohort/slip logic including the pre-quarter-buffer edge case (opp first seen in buffer
    must not count as an in-quarter create).
  - No-look-ahead: synthetic data with post-`as_of` rows; assert identical assumptions with
    and without those rows present.
  - Rollup: territory under sample floor borrows region rate and is flagged.
- Smoke test: app boots against a synthetic cache without error.

## Hosting path (later, not now)

Everything the app needs is the `data/` cache + two Excel files + env var. Hosting is
containerizing the Streamlit app and giving it those inputs; the explicit-refresh design
means the hosted app can run without interactive `az login` by refreshing via a scheduled
job instead. No structural change anticipated.

## Milestones (implementation order)

1. Refactor: extract `pipe_create_model.py` + `synapse_pull.py` from `pipe_create_target.py`;
   CLI keeps working identically. Unit tests for the model.
2. Cache + app shell: pulls to parquet, app boots, freshness stamps, Assumptions page
   (read-only).
3. Forward Targets page (incl. ASP/opp counts) + export.
4. Back-test engine + page.
5. Scenario overrides + Productivity page + polish.
