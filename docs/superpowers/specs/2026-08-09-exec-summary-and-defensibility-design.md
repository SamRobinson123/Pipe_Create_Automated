# Executive Summary page + Assumption Defensibility — Design

Date: 2026-08-09
Status: approved pending user review
Branch: feature/backtest-ui

## Goal

Two additions to the Streamlit app:

1. A new landing page, **Executive Summary**, mirroring the "Executive Summary"
   sheet of `Pipeline Creation Quarter Product V20.xlsm`: a quarter-by-quarter
   pipe waterfall for the current FY, computed live from the cached Synapse data.
2. **Assumption defensibility** on the existing Assumptions page: every
   assumption gets a "Show the math" expander with the formula, the per-territory
   numerator/denominator evidence the model actually used, the exact SQL that
   pulled the source data, and a summary of each data pull.

## Decisions already made (with the user)

- Exec summary = new first page (`pages/0_Executive_Summary.py`), not a section
  or an export.
- Defensibility = expanders on the Assumptions page (no separate methodology page).
- Full per-territory audit trail — the model returns its own evidence columns;
  the UI never recomputes the math (drift between shown math and real math is
  the failure mode we're designing against).
- Exec summary mirrors the workbook row-for-row, quarters as columns
  (current FY Q1–Q4 + FY total). The workbook's side pivot table is skipped.
- Filters: Territory + Geo selectboxes (default All), from the territory map.

## Part 1 — Executive Summary page

### Table structure (from the workbook, verified 2026-08-09)

Columns: FY26/Q1 … FY26/Q4, FY total. Rows:

| Row | Source of truth in our data |
|-----|------------------------------|
| Existing Pipe (for close in period) | Sum of Closed Won + Closed + Open below |
| — Closed Won | Opps open at FY-quarter-relevant start with CloseDate in quarter, latest snapshot `Stage_Pipe_Category == 'Won'` |
| — Closed | Same population, latest category `'Lost'` |
| — Open | Same population, still open |
| In Q Push (Inflow / Outflow) | CloseDate moved into / out of the quarter between quarter-start snapshot and later snapshots |
| Pre Q Push (Inflow / Outflow) | CloseDate moved into / out of the quarter before the quarter started (first-seen CloseDate vs quarter-start CloseDate) |
| Adjusted Existing Total Pipe | Open + net pushes (reconciles to workbook identity) |
| New Pipe Create $ (all close dates) | Elapsed quarters: actual creates (first-seen in quarter, from snapshots). Future quarters: model back-solve create target |
| Pipe Create $ (for close in period) | Creates × slip weights (Q+0 bucket of quarters between create and close), same machinery as `Slip_Dist` |
| Available To Close Pipe (Open) | Adjusted open pipe + create-for-close-in-period |
| Pull-In (Closed) | Expected close contribution from other quarters' creates via slip weights (replicated from workbook's Pipeline Flow categorization) |
| Total Pipe | Adjusted + Create-for-close + Pull-In + Closed (identity verified against workbook values) |
| Bookings Target | `Targets.xlsx` via `targets_for_quarter` |
| Blended Win Rate | **Target ÷ Total Pipe** — the *required* win rate implied by the ask (workbook formula `=C26/C25`), NOT the historical win rate. Label it "Required (blended) win rate" and show the historical blended rate next to it for contrast. |

### Reconciliation contract

The workbook's per-row values (all-territory, FY26) are captured as a fixture.
A test computes our table from a synthetic frame exercising each category;
a manual reconciliation script (not CI) compares against the workbook within
tolerance — snapshot windows differ (our cache holds ~5 quarters), so exact
FY26/Q1 matching is not expected and the spec does not require it. Where our
number can't match for data-coverage reasons, the page footnotes it.

### Implementation shape

- New module `pipeline/exec_summary.py`: pure function
  `compute_exec_summary(fact, snap, bts, targets_df, assumptions, fy_start) -> DataFrame`
  (rows × quarters). Push in/out and category tagging live here, testable
  without Streamlit.
- `pages/0_Executive_Summary.py`: filters, cached call
  (`st.cache_data` keyed on `pulled_at` + filter values), formatted table
  ($ formatting, win-rate %), scenario banner, `freshness_stamps`, and a
  per-pull provenance strip (rows, distinct opps, date span of each cached frame).

## Part 2 — Assumption defensibility

### Model changes (`pipeline/pipe_create_model.py`)

Each `compute_*` keeps its working numbers in the returned frame (added
columns only — existing consumers unaffected):

- `compute_win_rate`: add `Won_Count`, `Decided_Count` (own counts),
  `Rollup_Source` (`'own'` / region name / geo name), `Pool_Won_Count`,
  `Pool_Decided_Count` when rolled up — so `Win_Rate = Pool_Won/Pool_Decided`
  is verifiable for every row.
- `compute_asp`: return DataFrame with `ASP`, `Created_$`, `Opp_Count`
  (`ASP = Created_$ / Opp_Count`).
- `compute_slip_dist` / `compute_waterfall_dist`: add `Slip_N` / `Waterfall_N`
  (cohort size per territory behind the distribution).
- `compute_mix_split`: add `Mix_Total_$` (denominator).
- `compute_assumptions`: also return window metadata
  (`as_of`, `window_start`, `trailing_quarters`) — attached as `DataFrame.attrs`
  or a small dict alongside; pages read it for the formula text.

### Assumptions page

Under each block's existing table, an expander **"Show the math"** containing:

1. **Formula** in plain math (markdown/`st.latex`), with the window filled in
   from the metadata, plus the stage-set definitions (WON/DECIDED/RESOLVED).
2. **Per-territory evidence table**: numerator, denominator, resulting value,
   rollup flag + pool source. Formatted so `numerator / denominator = value`
   is visibly checkable per row.
3. **Source SQL** (`st.code(..., language='sql')`) — `FACT_SQL`,
   `SNAP_SQL_TEMPLATE`, `BTS_SQL` imported from `pipeline/synapse_pull.py`
   (single source of truth; never a copy), each followed by:
   - a one-line plain-English purpose,
   - a data-pull summary computed live from the cached frame (row count,
     distinct opps, date span),
   - one sentence per mandatory filter explaining why (condensed from
     `gtm-context/gtm/context/tables/*.md`).

Which SQL appears under which block follows lineage: Win Rate / ASP / Mix /
Waterfall → fact pull (+ territory map for rollup); Slip → snapshot pull.

## Testing

- Evidence reconciliation: for every territory,
  `Won_Count(or pool)/Decided_Count(or pool) == Win_Rate`,
  `Created_$/Opp_Count == ASP`, `Slip_N`/`Waterfall_N` match cohort sizes.
- `compute_exec_summary` unit tests on a small synthetic snapshot frame with
  known pushes, creates, and closes — each row category asserted.
- Existing 27 tests unchanged; app smoke test covers the new page import.

## Out of scope

- Product / Deal Type / Tier filters (columns not in the cached pulls).
- The workbook's side pivot table.
- Any change to the back-solve math itself.
