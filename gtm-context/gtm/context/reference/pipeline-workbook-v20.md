# Pipeline Creation Quarter Product V20.xlsm — the legacy planning workbook

**What this is**: the manually-maintained Excel model this repo's pipe-create
pipeline replaces. It still holds the reference logic for the executive-summary
waterfall, the In-Q/Pre-Q win-rate split, slip weights, and pull-in mechanics —
the app (`pages/0_Executive_Summary.py`, `pipeline/exec_summary.py`,
`pipeline/pipe_create_model.py`) mirrors its semantics. Load this file when you
need to know *why* the app computes a row the way it does, or when reconciling
app output against the workbook.

**File**: repo root, `Pipeline Creation Quarter Product V20.xlsm` (~24 sheets,
macro-enabled; VBA not analyzed — data/formula layer documented here).
**Analyzed**: 2026-08-09, by dumping structures and formulas via openpyxl
(`data_only=False`). Cell references below are verified, not inferred.

---

## Sheet inventory (what to look at, what to ignore)

| Sheet | Grain / size | Role |
|---|---|---|
| **Pipeline Waterfall (Quarterly)** | (Geo, Territory, Product, Quarter), 1,785 rows × 49 cols | THE core model — see below |
| Pipeline Waterfall OLD | same shape | Prior version; `Productivity` still SUMIFS against it (stale-reference landmine) |
| **Executive Summary** | pivot + formula table | The exec view the app's page 0 mirrors; all rows GETPIVOTDATA over `Pipeline Flow` |
| **Pipeline Flow** | (Geo, Territory, Tier, Product, Source, Deal Type, Stage) × FY26/Q1..Q4, 37,731 rows | Pivot source: each row tagged with a `Stage` category (Open, Closed, Closed Won, In/Pre Q Push In/Outflow, Adjusted Pipe, New Pipe Create, Available To Close, Pull-In, Total Pipe, Target) |
| Opps | one row per opp, 34,892 rows × 25 | Cleaned opp extract; has dedup logic (`OppDupFlag`, `OccurrenceCount`), `days_offset`/`Adjusted Age` age corrections |
| Pipe Create By Split | 113,113 rows | Pipe create allocated by Source/Deal Type/Segment % splits → `Allocated Dollars`, `Transposed Allocated`, `Pull-In` |
| Create VS Close | (Territory, Q_Bucket, Closed, Create, Close), 3,541 rows | Raw create→close quarter matrix feeding slip weights |
| Quarter Matrix | pivot | Create-vs-close quarter pivot (the slip-weight source view) |
| Pipe Create Chart | small | Quarterly create actuals/forecast + blended win rate incl. **carve** columns; headcount block (also in `Head Count`) |
| Historic Floor | 194 rows | Same-quarter-last-year create floor (the app's `compute_historic_floor` equivalent) |
| Productivity | 49×16 | Per-territory create $ vs headcount (SUMIFS on the **OLD** waterfall sheet) |
| ASP | Region × quarter | Trailing deal size by region |
| Head Count / Mapping | small | Headcount by territory-quarter; Geo/Region/Territory map |
| Geo Source Summary / Geo Opp Count / Opp Count (Summary) | summaries | Reporting views |
| NACV Reassignment / Pipeline Reallocation | small | Manual adjustment logs |
| Sheet1 / Sheet2 | copies/scratch | Ignore |

## The core model — Pipeline Waterfall (Quarterly)

Rows are sorted by quarter *within* (Territory, Product); the transposition
formulas depend on that physical sort. Column letters (verified):
`G` Pre Q Bookings · `H` Adj Bookings · `I` Targets · `L/M` Closed Won/Lost ·
`N` Existing Pipe · `O/P` In Q Inflow/Outflow · `Q/R` Pre Q Inflow/Outflow ·
`S` Pipe Create · `T..AB` Q0..Q+8 wt · `AC..AK` Q0..Q+8 (close) ·
`AL` Pipe Transposed · `AM/AN` In-Q / Pre-Q Win Rate (derived) ·
`AO/AP/AQ` Pipe Won In Q / Pre Q / total · `AV/AW` In-Q / Pre-Q Win Rate (base input).

Key formulas (row 30 shown; identical pattern everywhere):

```text
Q0 (close)   = $S30*T30                                  # own-quarter creates × Q0 wt
Q+k (close)  = IF(AND($B(30−k)=$B30, $C(30−k)=$C30), $S(30−k)*<Q+k wt>(30−k), 0)
               # creates from k quarters earlier (same territory+product row
               # k above) × that row's Q+k weight — a literal diagonal transpose
Pipe Transposed = SUM(AC:AK)          # $ closing IN this quarter, from all create quarters
Pipe Won In Q   = AC × AM             # own-quarter creates closing now × In-Q rate
Pipe Won Pre Q  = SUM(AD:AK) × AN     # older creates closing now × Pre-Q rate
Pre Q Bookings  = L + (N + O + Q + R) × AN
               # Closed Won + (existing pipe + in-Q inflow + pre-Q net pushes) × Pre-Q rate
Adj Bookings    = G + AP              # Pre-Q bookings + transposed pre-Q wins
Difference      = Targets − Pre Q Bookings ; Adj Difference = Targets − Adj Bookings
```

**Semantics the app inherited (and where):**

- **In-Q vs Pre-Q win rate** — In-Q applies only to pipe closing in its create
  quarter (`AC`); Pre-Q applies to everything closing later (`AD:AK`) *and* to
  existing/carried pipe. Base rates live in AV/AW (per territory-product,
  manually set, e.g. 0.55–0.75 in-Q vs 0.13–0.49 pre-Q); AM/AN are those bases
  × a scaling factor (~0.8747 in sampled rows — a haircut applied to base rates;
  the exact factor's cell wasn't located, treat AM/AN as "adjusted rates").
  → App: `In_Q_Win_Rate` / `Pre_Q_Win_Rate` in `compute_win_rate`, used the same
  way in `back_solve` (in-Q on the create denominator, pre-Q on open pipe).
- **Slip weights Q0..Q+8** — hardcoded per (territory, product) row, sourced
  from the Create VS Close / Quarter Matrix analysis. The app computes the same
  thing empirically per territory (`compute_slip_dist`, buckets 0/1/2/3+ instead
  of 0..8).
- **Pull-In** — earlier-quarter creates closing in the current quarter via the
  transpose. → App: `creates_for_close` over pre-FY creates in
  `pipeline/exec_summary.py`.
- **Existing pipe & pushes** — quarterly per-opp categorization (population
  anchored at FY start; push = CloseDate quarter-membership change, split
  in-quarter vs pre-quarter). The Executive Summary sheet identity
  `Adjusted = Open + InQ_in + InQ_out + PreQ_in + PreQ_out` and
  `Total Pipe = Adjusted + Create-for-close + Pull-In + Closed` were verified
  against sheet values and are replicated in `existing_and_pushes`.
- **"Blended Win Rate" on the Executive Summary sheet** = `Target ÷ Total Pipe`
  (`=C26/C25`) — the *required* rate, not a historical rate. The app labels it
  accordingly.
- **Historic blended win rates** (Pipe Create Chart): FY24–FY25 actuals run
  14–27% per quarter — this is the "win rate is ~20–25%" intuition; it's the
  *blended close-quarter* rate, not comparable to per-split rates. The
  "With Carve" forecast column adjusts the blended forecast rate (Q1'26:
  0.14 → 0.173).

## Known quirks / landmines in the workbook

- `Productivity` SUMIFS point at **`Pipeline Waterfall OLD `** (with trailing
  space), not the current waterfall sheet — numbers there can silently lag.
- The transpose formulas break if rows are re-sorted (they reference fixed
  offsets guarded only by territory+product equality checks).
- `Adj Bookings = G + AP` excludes `Pipe Won In Q` (AO) — in-quarter-created
  wins are not credited in Adj Bookings, only in `Pipe Won` (AQ).
- Slip weights and win rates are manual inputs — no formula trail to source
  data; the app replaces both with computed trailing-window equivalents.
- Duplicate sheets (`Sheet1` ≈ `Opps`, `Sheet2` ≈ `Head Count`) — ignore.
- Macro layer (VBA) exists but was not analyzed; all documented logic is in the
  cell formulas.

## Reconciliation status (app vs workbook, 2026-08-09, all-territory)

| Row | Workbook FY26/Q1 | App Q1 | Why different |
|---|---|---|---|
| Open (existing) | $82.2M | $81.0M | ✓ close |
| Existing Pipe | $122.7M | $114.2M | snapshot window vs live extract |
| Pull-In | $15.6M | $29.6M | app sees only ~2 usable pre-FY quarters; weights differ (3+ bucket vs Q0..Q8) |
| Total Pipe | $119.4M | $161.8M | sum of above + point-in-time export |

Identities hold exactly in both. Exact value parity is not expected — the
workbook is a point-in-time manual export; the app recomputes from the live
snapshot cache.
