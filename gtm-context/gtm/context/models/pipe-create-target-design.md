# Pipe Create Target Model — Design & Context

**When to load**: Before writing any code for the pipe-create target/back-solve pipeline. Defines the four assumption blocks, how they combine, and the back-solve formula.
**Requires**: `tables/sku-nacv-fact.md` (win rate, splits, waterfall) · `tables/opp-daily-snapshot.md` (slip, currently-open pipe) · `tables/territory-mapping.md` (geo rollup) · `sql/conventions.md`
**Then load**: `pipeline/pipe_create_target.py` for the actual code — built first as a notebook
(`notebooks/pipe_create_target.ipynb`) per the usual convention, then moved to a script at the
user's explicit request once the four assumption blocks were validated cell-by-cell. Same
functions, same comments explaining what each block does and why — just no markdown cells.
**Used by**: `analysis/gtm-dashboard.md` (pipe-create target/actual comparison), extends `pipeline/pipe_create.py`

**Goal**: Given a bookings target for a future quarter, back-solve how much pipe must be created (in $ and, once split, by territory/segment/source) to hit it.
**Algorithm**: No ML fit anywhere in this model. Four historical-rate lookups (win rate, mix split, slip, waterfall) combined algebraically, then a direct division to back-solve pipe create. This is a **decision explicitly made over a multi-constraint optimizer or per-deal ML classifiers** — see "Decisions" below.
**Related**: `models/win-probability-design.md` (separate model — per-deal win probability is not used here; this model uses aggregate historical win rate, not the scored `Win_Prob`)

---

## Core principle

Simplest math with the fewest moving parts. Every assumption is a **flat historical rate**
(trailing-quarter average), not a fitted model. Do not introduce a classifier, regression, or
optimizer here unless flat rates are demonstrated to be too noisy at the territory grain —
and even then, extend one block at a time rather than rebuilding the whole thing.

**Build format**: a Jupyter notebook, mirroring `notebooks/win_probability.ipynb` — not a
`.py` script. Every code cell is preceded by a markdown cell explaining what it does and why,
so each of the four assumption blocks and the final back-solve can be checked and sanity-tested
independently before trusting the next step. Prefer plain, explicit pandas over clever
one-liners; prefer duplicating a few lines over an early abstraction. If a cell needs more than
a few lines of comments to explain itself, split it into two cells instead.

---

## The four assumption blocks

### 1. Win rate — from `[src].[sku_nacv_fact]`

```
Win_Rate = Closed_Won_Count / (Closed_Won_Count + Closed_Lost_Count)
```

- Use the bucketed `Stage` column (`'Closed Won'` vs `'Closed'` restricted to `StageName = 'Closed Lost'` only — exclude `Closed Deferred`, same exclusion logic as `win-probability-design.md`; deferred is pushed out, not decided).
- Grain: `Booking_Team_Static` (territory). Roll up to `BTS_Region`/`Geo` when a territory's closed-deal count is too thin (floor TBD — start at 30 decided deals/trailing window, matching the win-probability model's population-size instinct).
- Window: **trailing 4–6 quarters**, not all-history — conversion has degraded YoY (see `coverage-curve.md`), so an all-history blend overstates current win rate. Recompute every quarter as new closed deals land.

### 2. Historic mix split — Tier / Segment / Source, from `[src].[sku_nacv_fact]`

- Population: pipe **created**, not closed — this block breaks a territory-level pipe-create $ target down into sub-targets, so it needs the historical creation mix, not the win mix.
- Group `Segment` (Tier) and `Opportunity_Source_Logic` (mapped `Source`) within `Booking_Team_Static`, as % of total created `Product NACV` (or opp count, kept separate — do not blend $ mix and count mix into one %).
- Same trailing-window and thin-sample rollup logic as block 1.
- Output: a set of weights that sum to 1.0 per territory, applied downstream to split the back-solved pipe-create target.

### 3. Slip — from `[rep].[trf_opp_daily_snapshot_new]`

This is a **cohort** calculation, not a single aggregate — it needs the snapshot table's
multi-row-per-opp structure, not just the latest state.

- Cohort definition: opps whose first-ever snapshot appearance falls in quarter N — reuse
  `pipe_create.py`'s `_actuals()` logic exactly (`MIN(snapshot_date)` taken over the full frame
  **including the pre-quarter buffer**, filtered to in-quarter only after the min — see
  `gtm-dashboard.md` for why skipping the buffer overstates week-1/quarter-1 creates).
- Resolution: for each opp in the cohort, take its **final** snapshot (latest `snapshot_date`
  available) and read the quarter implied by its final `CloseDate` — not an intermediate
  snapshot. A deal that slipped three times before finally closing counts once, at its final
  resting quarter. Using an intermediate snapshot would double-count slip events.
- Output: `Slip_Dist[territory] = {0: %, 1: %, 2: %, '3+': %}` — % of a quarter's created pipe
  that ultimately closes in the same quarter (0), next quarter (1), two out (2), three-plus (3+).
- This block answers: *"of the pipe I'm about to create this quarter, how much of it actually
  resolves this quarter vs later?"*

### 4. Waterfall / deal-cycle — from `[src].[sku_nacv_fact]`

Distinct from block 3: this answers *"given a deal is open today, how many quarters until it
resolves?"* — needed to spread **currently open pipe** (not new creates) across future close
quarters.

- Create date: `Stage_1_Start_Date_Corrected`. Close date: `Opp_Closed_Date`, any outcome
  (`Closed` bucket = Won + Lost + Deferred — deal-cycle length doesn't care about outcome, only
  that it resolved).
- Quarters-to-close = calendar-quarter difference between create quarter and close quarter.
- Group by `Booking_Team_Static`, output the same `{0, 1, 2, '3+'}` distribution shape as block 3,
  but this one is indexed by **current deal age**, not creation-quarter cohort — apply it to the
  open-pipe population as of today, bucketed by how long each open deal has already been alive
  (age-in-quarters), not by when it was created relative to the target quarter.

---

## Combining the blocks

```
Currently open pipe (by territory, bucketed by current age-in-quarters)
    │
    ▼  apply Waterfall (block 4) → spread across future close quarters
    │
    ▼  apply Win Rate (block 1) → convert $ pipe to $ expected bookings
    │
  = Expected bookings from pipe already on hand, by target quarter

Target bookings (target quarter) − Expected bookings from pipe on hand
  = Bookings gap that must come from pipe NOT YET created

Bookings gap
    ÷ ( Slip-into-quarter %  (block 3, the "0 quarters out" bucket)
        × Win Rate            (block 1) )
  = Pipe Create $ needed, this quarter, to close the gap

Pipe Create $ needed
    × Mix split weights (block 2)
  = Pipe Create $ needed, by Tier / Segment / Source
```

## Decisions locked in

- **Slip/waterfall = flat historical rates**, not per-deal ML-predicted. Revisit only if flat
  territory-level rates prove too noisy in validation (e.g. compare a quarter's back-solved
  pipe-create target against what was actually needed, once that quarter closes).
- **Back-solve = direct division**, not a multi-constraint optimizer. `Pipe Create $ needed =
  Gap / (Slip-in-quarter % × Win Rate %)` is invertible algebra — no goal-seek or `scipy.optimize`
  call is needed for the core number. If a future requirement adds a second binding constraint
  (e.g. solve jointly for both a $ target and an opp-count target under a rep-capacity ceiling),
  that becomes a genuine optimization problem and should be scoped as a separate extension, not
  folded into this back-solve.

---

## Thin-sample handling (applies to all four blocks)

Same rollup instinct as the win-probability model's population-size sensitivity: if a
territory's trailing-window sample (decided deals for block 1, created deals for block 2,
cohort size for block 3, resolved deals for block 4) falls below a floor, roll up one level
(Territory → Region → Geo) via the `bts` mapping (`territory-mapping.md`) rather than using a
noisy small-N rate. Flag rolled-up rows in the output so a stakeholder can see which
territories are using a borrowed rate.

---

## Output schema (proposed)

`assumptions.parquet` — one row per territory (or rolled-up grain):

| Column | Notes |
|--------|-------|
| `Territory` / `Region` / `Geo` | Grain actually used (post-rollup) |
| `Win_Rate` | Block 1 |
| `Mix_Segment`, `Mix_Source` | Block 2, dict/JSON of weights summing to 1.0 |
| `Slip_0`, `Slip_1`, `Slip_2`, `Slip_3plus` | Block 3 |
| `Waterfall_0`, `Waterfall_1`, `Waterfall_2`, `Waterfall_3plus` | Block 4 |
| `Rolled_Up` | bool — whether this territory borrowed a Region/Geo rate |
| `Sample_Size` | decided/created/cohort count backing the rate, for auditability |

`pipe_create_targets.parquet` — one row per (Territory, target quarter, Segment, Source):

| Column | Notes |
|--------|-------|
| `Target_Quarter` | |
| `Territory` / `Segment` / `Source` | |
| `Bookings_Target` | Input, from `Target_Monthly.csv` (existing `load_territory_targets()`) |
| `Expected_Bookings_From_Open_Pipe` | From waterfall + win rate applied to current open pipe |
| `Bookings_Gap` | Target − expected-from-open-pipe |
| `Pipe_Create_Needed` | Gap ÷ (Slip-in-quarter × Win Rate) |
| `Pipe_Create_Needed_Split` | Pipe_Create_Needed × mix weight, at Segment/Source grain |

---

## Refresh cadence

Recompute all four assumption blocks quarterly, as soon as the prior quarter's closed deals
and snapshot history are final — same trigger logic as the win-probability model's retraining
rule (new quarter of closed deals available). No architectural change on refresh — it's an
aggregate recompute, not a re-fit.

---

## Handoff

- Ready to write code → `pipeline/pipe_create_target.py` (see note above — moved from notebook to script at the user's request)
- Need table/column details → `tables/sku-nacv-fact.md` (blocks 1, 2, 4) · `tables/opp-daily-snapshot.md` (block 3, currently-open pipe)
- Need territory rollup logic → `tables/territory-mapping.md`
- Integrating into the dashboard → `analysis/gtm-dashboard.md`, extends `pipeline/pipe_create.py`
