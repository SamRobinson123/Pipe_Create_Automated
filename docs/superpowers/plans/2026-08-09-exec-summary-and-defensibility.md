# Exec Summary Page + Assumption Defensibility Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a workbook-mirroring Executive Summary landing page and per-assumption
"Show the math" evidence (formula + numerator/denominator + source SQL) to the
Streamlit app.

**Architecture:** The model functions in `pipeline/pipe_create_model.py` keep their
intermediate numbers in the frames they already return (evidence columns), so the UI
only formats numbers the model actually used. A new pure module
`pipeline/exec_summary.py` computes the workbook's pipe-waterfall table from the
cached frames. Two page files render them.

**Tech Stack:** pandas, Streamlit, pytest. Spec:
`docs/superpowers/specs/2026-08-09-exec-summary-and-defensibility-design.md`.

## Global Constraints

- Least/simplest code (CLAUDE.md): plain groupby/merge, no premature helpers.
- Evidence must come from the model's own computation — the UI never recomputes math.
- SQL shown in the UI is imported from `pipeline/synapse_pull.py` constants, never copied.
- Snapshot frame contract: sorted by `snapshot_date`, `Opp_Id`/`Bookings_Team_static`/
  `Stage_Pipe_Category` are categorical; every new groupby on them passes `observed=True`.
- All existing tests must keep passing; run `python -m pytest -q` after each task.
- Fiscal quarters are calendar quarters (`fq_label`: Q1 = Jan–Mar, FY26 = 2026).

---

### Task 1: Win-rate evidence columns

**Files:**
- Modify: `pipeline/pipe_create_model.py` (`compute_win_rate`, ~lines 108–150)
- Test: `tests/test_pipe_create_model.py`

**Interfaces:**
- Produces: `compute_win_rate(...)` returns the existing columns PLUS
  `Won_Count` (int, territory's own), `Decided_Count` (int, own — equals the
  existing `Sample_Size`), `Rollup_Source` (str: `'own'` or the Region/Geo name
  the rate was borrowed from), `Pool_Won_Count`, `Pool_Decided_Count`
  (the numbers the rate is actually computed from; equal to own counts when not
  rolled up). Invariant: `Win_Rate == Pool_Won_Count / Pool_Decided_Count`.

- [ ] **Step 1: Write the failing test** (append to `tests/test_pipe_create_model.py`,
  reusing that file's existing fact/bts fixtures — follow the file's current fixture
  naming):

```python
def test_win_rate_evidence_reconciles(fact_df, bts_df):
    out = compute_win_rate(fact_df, bts_df, as_of='2026-06-30')
    # every row's rate is exactly its pool counts ratio
    assert (out['Win_Rate'] == out['Pool_Won_Count'] / out['Pool_Decided_Count']).all()
    # non-rolled rows: pool == own and source is 'own'
    own = out[~out['Rolled_Up']]
    assert (own['Pool_Won_Count'] == own['Won_Count']).all()
    assert (own['Rollup_Source'] == 'own').all()
    # rolled rows name a real Region or Geo
    rolled = out[out['Rolled_Up']]
    pools = set(bts_df['BTS_Region']) | set(bts_df['BTS_Geo']) | {'Unassigned'}
    assert rolled['Rollup_Source'].isin(pools).all()
    # Sample_Size stays the territory's own decided count
    assert (out['Sample_Size'] == out['Decided_Count']).all()
```

- [ ] **Step 2: Run** `python -m pytest tests/test_pipe_create_model.py -q -k evidence`
  — expect FAIL (KeyError on `Pool_Won_Count`).

- [ ] **Step 3: Implement.** In `compute_win_rate`, replace everything after
  `pooled = rollup_thin_samples(...)` (including the existing denominator-recompute
  loop) with the block below. `rollup_thin_samples` overwrote `Won_Count` in place
  for rolled rows, so re-derive both own and pool columns from `agg`:

```python
    region_n = agg.groupby('BTS_Region')['Decided_Count'].sum()
    geo_n = agg.groupby('BTS_Geo')['Decided_Count'].sum()
    region_w = agg.groupby('BTS_Region')['Won_Count'].sum()
    geo_w = agg.groupby('BTS_Geo')['Won_Count'].sum()

    pooled['Won_Count'] = agg['Won_Count']              # territory's own
    pooled['Pool_Won_Count'] = agg['Won_Count']
    pooled['Pool_Decided_Count'] = agg['Decided_Count']
    pooled['Rollup_Source'] = 'own'
    for idx in pooled.index[pooled['Rolled_Up']]:
        r, g = pooled.loc[idx, 'BTS_Region'], pooled.loc[idx, 'BTS_Geo']
        if region_n[r] >= sample_floor:
            src, w, n = r, region_w[r], region_n[r]
        else:
            src, w, n = g, geo_w[g], geo_n[g]
        pooled.loc[idx, ['Rollup_Source', 'Pool_Won_Count', 'Pool_Decided_Count']] = \
            [src, w, n]
    pooled['Win_Rate'] = pooled['Pool_Won_Count'] / pooled['Pool_Decided_Count']

    out = pooled.rename(columns={'Decided_Count': 'Sample_Size'})
    out['Decided_Count'] = out['Sample_Size']
    return out[['Booking_Team_Static', 'Win_Rate', 'Sample_Size', 'Rolled_Up',
                'Won_Count', 'Decided_Count', 'Rollup_Source',
                'Pool_Won_Count', 'Pool_Decided_Count']]
```

  Delete the now-redundant old `denom` loop. Note `rollup_thin_samples` still runs
  (it sets `Rolled_Up`); its overwritten `Won_Count` values in `pooled` are replaced
  by the explicit columns above, so behavior for `Win_Rate` is unchanged.

- [ ] **Step 4: Run** `python -m pytest -q` — all tests pass (existing win-rate tests
  assert the original four columns, which are unchanged).

- [ ] **Step 5: Commit** `git add -A && git commit -m "feat: win-rate evidence columns (numerator/denominator/rollup source)"`

---

### Task 2: ASP, mix, slip, waterfall evidence + window metadata

**Files:**
- Modify: `pipeline/pipe_create_model.py` (`compute_asp`, `compute_mix_split`,
  `compute_slip_dist`, `compute_waterfall_dist`, `compute_assumptions`)
- Test: `tests/test_pipe_create_model.py`

**Interfaces:**
- Produces:
  - `compute_asp` returns a DataFrame indexed by `Booking_Team_Static` with columns
    `ASP`, `ASP_Created_$`, `ASP_Opp_Count`; invariant `ASP == ASP_Created_$ / ASP_Opp_Count`.
  - `compute_mix_split` returns DataFrame with `Mix_Segment` (dict) + `Mix_Total_$`.
  - `compute_slip_dist` returns DataFrame with `Slip_Dist` (dict) + `Slip_N` (cohort size).
  - `compute_waterfall_dist` returns DataFrame with `Waterfall_Dist` (dict) + `Waterfall_N`.
  - `compute_assumptions(...)` result carries
    `out.attrs['window'] = {'as_of': str, 'window_start': str, 'trailing_quarters': int}`.
- Consumers `back_solve`, pages, and `apply_overrides` read only existing columns —
  unaffected. (`.copy(deep=True)` and pickling both preserve `attrs`.)

- [ ] **Step 1: Write the failing tests:**

```python
def test_asp_evidence_reconciles(fact_df):
    out = compute_asp(fact_df, as_of='2026-06-30')
    assert (out['ASP'] == out['ASP_Created_$'] / out['ASP_Opp_Count']).all()

def test_assumptions_window_metadata(fact_df, snap_df, bts_df):
    out = compute_assumptions(fact_df, snap_df, bts_df, as_of='2026-06-30')
    w = out.attrs['window']
    assert w['trailing_quarters'] == 6
    assert w['as_of'] == '2026-06-30'
    # evidence columns rode through the joins
    for col in ('ASP_Created_$', 'ASP_Opp_Count', 'Slip_N', 'Waterfall_N',
                'Mix_Total_$', 'Pool_Won_Count'):
        assert col in out.columns
```

- [ ] **Step 2: Run** — expect FAIL.

- [ ] **Step 3: Implement.**

```python
def compute_asp(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    # Trailing average deal size: total created Product NACV / distinct opps.
    df = _window(fact_df, as_of, trailing_quarters)
    g = df.groupby('Booking_Team_Static')
    out = pd.DataFrame({'ASP_Created_$': g['Product_NACV'].sum(),
                        'ASP_Opp_Count': g['Opportunity_id'].nunique()})
    out['ASP'] = out['ASP_Created_$'] / out['ASP_Opp_Count']
    return out
```

  `compute_mix_split`: keep the existing weights computation; return
  `pd.DataFrame({'Mix_Segment': <existing series>, 'Mix_Total_$': df.groupby('Booking_Team_Static')['Product_NACV'].sum()})`.

  `compute_slip_dist`: after building `cohort`, add
  `n = cohort.groupby('Bookings_Team_static', observed=True).size().rename('Slip_N')`
  and return `pd.concat([<existing dict series>, n], axis=1)`.

  `compute_waterfall_dist`: same pattern with `Waterfall_N` grouped on
  `Booking_Team_Static`.

  `compute_assumptions`: joins are unchanged (joining a DataFrame instead of a Series
  keeps working). After `out['Open_Pipe'] = ...` add:

```python
    out.attrs['window'] = {
        'as_of': pd.Timestamp(as_of).strftime('%Y-%m-%d'),
        'window_start': trailing_start(as_of, trailing_quarters).strftime('%Y-%m-%d'),
        'trailing_quarters': trailing_quarters,
    }
```

- [ ] **Step 4: Run** `python -m pytest -q` — all pass. (`pages/1_Assumptions.py`
  reads `base[['Booking_Team_Static', 'ASP']]` — still present.)

- [ ] **Step 5: Commit** `git commit -am "feat: evidence columns + window metadata for ASP/mix/slip/waterfall"`

---

### Task 3: Assumptions page — "Show the math" expanders + SQL provenance

**Files:**
- Modify: `pages/1_Assumptions.py`, `app_lib.py`
- Test: `tests/test_app_smoke.py` (follow its existing AppTest pattern)

**Interfaces:**
- Consumes: evidence columns and `attrs['window']` from Tasks 1–2;
  `FACT_SQL`, `SNAP_SQL_TEMPLATE`, `BTS_SQL` from `pipeline.synapse_pull`.
- Produces: `app_lib.pull_summaries(data) -> dict[str, str]` — one human-readable
  line per cached frame.

- [ ] **Step 1: Write the failing smoke test:**

```python
def test_assumptions_page_shows_math():
    at = AppTest.from_file('pages/1_Assumptions.py', default_timeout=120).run()
    assert not at.exception
    labels = [e.label for e in at.expander]
    assert sum('Show the math' in l for l in labels) >= 4   # WR, slip, waterfall, ASP
```

- [ ] **Step 2: Run** — expect FAIL (0 matching expanders).

- [ ] **Step 3: Implement.** In `app_lib.py`:

```python
def pull_summaries(data):
    """One-line description of each cached pull, for the provenance expanders."""
    fact, snap, bts = data['fact'], data['snap'], data['bts']
    return {
        'fact': (f"{len(fact):,} rows, {fact['Opportunity_id'].nunique():,} distinct opps, "
                 f"created {fact['Create_Date'].min():%Y-%m-%d} → {fact['Create_Date'].max():%Y-%m-%d}"),
        'snap': (f"{len(snap):,} rows, {snap['Opp_Id'].nunique():,} distinct opps, "
                 f"snapshots {snap['snapshot_date'].min():%Y-%m-%d} → {snap['snapshot_date'].max():%Y-%m-%d}"),
        'bts': f"{len(bts):,} active team mappings",
    }
```

  In `pages/1_Assumptions.py`, import
  `from pipeline.synapse_pull import FACT_SQL, SNAP_SQL_TEMPLATE, BTS_SQL` and add,
  after each block's table, an expander. Win Rate example (repeat the pattern per
  block with its own formula/evidence columns — do not factor into a helper until
  it exists three times identically; the evidence columns differ per block):

```python
w = base.attrs['window']
sums = app_lib.pull_summaries(data)

with st.expander('Show the math — Win Rate'):
    st.markdown(
        f"**Formula:** `Win_Rate = Won_Count / Decided_Count` over deals created "
        f"{w['window_start']} → {w['as_of']} (trailing {w['trailing_quarters']} quarters).\n\n"
        "- **Decided** = Closed Won + Closed Lost only (deferred is pushed out, not decided), "
        "and the close date must be ≤ as-of (no look-ahead).\n"
        "- Territories with fewer than 30 decided deals borrow the pooled Region "
        "(or Geo) rate — `Rollup_Source` names the pool; the pool's counts are shown.")
    ev = base[['Booking_Team_Static', 'Won_Count', 'Decided_Count',
               'Rollup_Source', 'Pool_Won_Count', 'Pool_Decided_Count', 'Win_Rate']]
    st.dataframe(ev.style.format({'Win_Rate': '{:.1%}'}), use_container_width=True)
    st.markdown(f"**Source data** — `sku_nacv_fact` pull: {sums['fact']}. "
                "Mandatory filters: `Period_1` only (other periods duplicate rows); "
                "excluded stages are renewals/admin/duplicates; excluded teams are "
                "non-selling (Account Management, Global). Rollup pools come from the "
                "territory mapping pull.")
    st.code(FACT_SQL, language='sql')
    st.code(BTS_SQL, language='sql')
```

  Blocks and their evidence columns:
  - **Win Rate** — as above.
  - **Slip** — formula: "first-ever snapshot appearance = create; final snapshot's
    CloseDate quarter = resolution; distribution of quarters-out over the cohort,
    per territory." Evidence: `Slip_N` next to the existing per-bucket table.
    SQL: `st.code(SNAP_SQL_TEMPLATE.format(start='<pull start>'), language='sql')`
    and `sums['snap']`.
  - **Waterfall** — formula: "quarters from Create_Date to Close_Date of resolved
    deals (won/lost/deferred), per territory." Evidence: `Waterfall_N`. SQL: fact.
  - **Mix** — evidence: `Mix_Total_$` (the $-weight denominator). SQL: fact.
  - **ASP** — formula `ASP = ASP_Created_$ / ASP_Opp_Count`; evidence table of the
    three columns. SQL: fact.

- [ ] **Step 4: Run** `python -m pytest -q` — pass.

- [ ] **Step 5: Commit** `git commit -am "feat: show-the-math expanders with evidence and source SQL on Assumptions page"`

---

### Task 4: Exec summary engine — existing pipe, status split, pushes

**Files:**
- Create: `pipeline/exec_summary.py`
- Test: `tests/test_exec_summary.py`

**Interfaces:**
- Consumes: `first_snapshot_per_opp`, `last_snapshot_per_opp` from
  `pipeline.pipe_create_model`; snapshot frame contract (sorted, categorical).
- Produces: `existing_and_pushes(snap_df, fy_start, q_index, as_of) -> dict` with keys
  `Closed Won`, `Closed`, `Open`, `In Q Push (Inflow)`, `In Q Push (Outflow)`,
  `Pre Q Push (Inflow)`, `Pre Q Push (Outflow)`, `Adjusted Existing Total Pipe`
  (floats; outflows negative). Semantics (from the workbook, verified against its
  values: `Adjusted = Open + all four push terms`):
  - Population is anchored at **FY start**: opps open in the last snapshot before
    `fy_start`, valued at that snapshot's `Total_NACV`.
  - "Existing pipe for the quarter" = those opps whose FY-start CloseDate falls in
    the quarter; split Won/Closed/Open by their latest state within
    `min(quarter_end, as_of)`.
  - Pre-Q push = FY-start CloseDate vs CloseDate in the last snapshot before
    quarter start (membership change → inflow/outflow at FY-start NACV).
  - In-Q push = CloseDate at quarter start vs at `min(quarter_end, as_of)`, over all
    opps open at quarter start (not just FY-start opps).
  - Future quarters (`q_start > as_of`): pushes are 0; existing pipe uses current
    state instead of quarter-start state.

- [ ] **Step 1: Write failing tests** with a small synthetic frame:

```python
import pandas as pd
from pipeline.exec_summary import existing_and_pushes

def snap_row(opp, date, close, nacv, cat='Early Stage'):
    return {'Opp_Id': opp, 'snapshot_date': pd.Timestamp(date),
            'Bookings_Team_static': 'T1', 'CloseDate': pd.Timestamp(close),
            'Total_NACV': nacv, 'Stage_Pipe_Category': cat}

def make_snap(rows):
    return pd.DataFrame(rows).sort_values('snapshot_date', ignore_index=True)

FY = pd.Timestamp('2026-01-01')

def test_existing_pipe_status_split():
    snap = make_snap([
        snap_row('A', '2025-12-30', '2026-02-15', 100),          # open at FY start, Q1 close
        snap_row('A', '2026-02-20', '2026-02-15', 100, 'Won'),   # wins in Q1
        snap_row('B', '2025-12-30', '2026-03-01', 50),           # open at FY start, Q1 close
        snap_row('B', '2026-02-20', '2026-03-01', 50, 'Lost'),   # loses in Q1
        snap_row('C', '2025-12-30', '2026-01-20', 70),           # stays open
        snap_row('C', '2026-03-30', '2026-01-20', 70),
    ])
    r = existing_and_pushes(snap, FY, 0, as_of=pd.Timestamp('2026-04-01'))
    assert r['Closed Won'] == 100
    assert r['Closed'] == 50
    assert r['Open'] == 70

def test_in_q_push_outflow():
    snap = make_snap([
        snap_row('D', '2025-12-30', '2026-02-01', 200),   # Q1 close at FY start
        snap_row('D', '2026-02-10', '2026-05-01', 200),   # pushed to Q2 during Q1
    ])
    r = existing_and_pushes(snap, FY, 0, as_of=pd.Timestamp('2026-04-01'))
    assert r['In Q Push (Outflow)'] == -200
    r2 = existing_and_pushes(snap, FY, 1, as_of=pd.Timestamp('2026-04-01'))
    assert r2['Pre Q Push (Inflow)'] == 200   # arrived in Q2's window before Q2 began

def test_adjusted_identity():
    snap = make_snap([
        snap_row('E', '2025-12-30', '2026-02-01', 10),
        snap_row('F', '2025-12-30', '2026-02-05', 20),
        snap_row('F', '2026-02-10', '2026-06-01', 20),    # pushed out in-quarter
    ])
    r = existing_and_pushes(snap, FY, 0, as_of=pd.Timestamp('2026-04-01'))
    assert r['Adjusted Existing Total Pipe'] == (
        r['Open'] + r['In Q Push (Inflow)'] + r['In Q Push (Outflow)']
        + r['Pre Q Push (Inflow)'] + r['Pre Q Push (Outflow)'])
```

- [ ] **Step 2: Run** `python -m pytest tests/test_exec_summary.py -q` — FAIL (no module).

- [ ] **Step 3: Implement `pipeline/exec_summary.py`:**

```python
"""Executive-summary pipe waterfall — mirrors the 'Executive Summary' sheet of
Pipeline Creation Quarter Product V20.xlsm. Pure functions over the cached frames.

Row semantics (verified against the workbook's values, 2026-08-09):
- population anchored at FY start; Adjusted = Open + all four push rows;
- Total Pipe = Adjusted + Create-for-close + Pull-In + Closed;
- Blended Win Rate = Target / Total Pipe (the REQUIRED rate, not historical).
"""
import pandas as pd

from pipeline.pipe_create_model import (
    first_snapshot_per_opp, last_snapshot_per_opp, quarters_out, to_quarter,
)

OPEN = lambda s: ~s['Stage_Pipe_Category'].isin(['Won', 'Lost'])


def quarter_bounds(fy_start, i):
    qs = pd.Timestamp(fy_start) + pd.DateOffset(months=3 * i)
    return qs, qs + pd.DateOffset(months=3) - pd.Timedelta(days=1)


def _in_q(close_dates, qs, qe):
    return (close_dates >= qs) & (close_dates <= qe)


def existing_and_pushes(snap_df, fy_start, q_index, as_of):
    qs, qe = quarter_bounds(fy_start, q_index)
    cutoff = min(qe, as_of)

    base = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] < fy_start])
    base = base[OPEN(base)]
    if qs > as_of:                       # future quarter: current state, no pushes
        cur = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] <= as_of])
        cur = cur[OPEN(cur) & _in_q(cur['CloseDate'], qs, qe)]
        return {'Closed Won': 0.0, 'Closed': 0.0, 'Open': cur['Total_NACV'].sum(),
                'In Q Push (Inflow)': 0.0, 'In Q Push (Outflow)': 0.0,
                'Pre Q Push (Inflow)': 0.0, 'Pre Q Push (Outflow)': 0.0,
                'Adjusted Existing Total Pipe': cur['Total_NACV'].sum()}

    at_qs = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] < qs])
    latest = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] <= cutoff])

    exist = base[_in_q(base['CloseDate'], qs, qe)]
    state = latest.reindex(exist.index)['Stage_Pipe_Category']
    won = exist['Total_NACV'][state == 'Won'].sum()
    lost = exist['Total_NACV'][state == 'Lost'].sum()
    open_ = exist['Total_NACV'][~state.isin(['Won', 'Lost'])].sum()

    # Pre-Q push: FY-start close date vs quarter-start close date, FY-start opps.
    cd_qs = at_qs.reindex(base.index)['CloseDate']
    was_in, now_in = _in_q(base['CloseDate'], qs, qe), _in_q(cd_qs, qs, qe)
    pre_in = base['Total_NACV'][~was_in & now_in.fillna(False)].sum()
    pre_out = -base['Total_NACV'][was_in & ~now_in.fillna(False)].sum()

    # In-Q push: quarter-start close date vs close date at cutoff, opps open at qs.
    open_qs = at_qs[OPEN(at_qs)]
    cd_end = latest.reindex(open_qs.index)['CloseDate']
    was_in, now_in = _in_q(open_qs['CloseDate'], qs, qe), _in_q(cd_end, qs, qe)
    inq_in = open_qs['Total_NACV'][~was_in & now_in.fillna(False)].sum()
    inq_out = -open_qs['Total_NACV'][was_in & ~now_in.fillna(False)].sum()

    adjusted = open_ + inq_in + inq_out + pre_in + pre_out
    return {'Closed Won': won, 'Closed': lost, 'Open': open_,
            'In Q Push (Inflow)': inq_in, 'In Q Push (Outflow)': inq_out,
            'Pre Q Push (Inflow)': pre_in, 'Pre Q Push (Outflow)': pre_out,
            'Adjusted Existing Total Pipe': adjusted}
```

- [ ] **Step 4: Run** `python -m pytest tests/test_exec_summary.py -q` — pass; then full suite.

- [ ] **Step 5: Commit** `git commit -am "feat: exec-summary engine — existing pipe and push rows"`

---

### Task 5: Exec summary engine — creates, pull-in, totals

**Files:**
- Modify: `pipeline/exec_summary.py`
- Test: `tests/test_exec_summary.py`

**Interfaces:**
- Consumes: `existing_and_pushes` (Task 4); `back_solve`, `compute_historic_floor`
  from `pipeline.pipe_create_model`; `targets_for_quarter` from `pipeline.inputs`;
  assumptions frame (with `Slip_Dist` dicts).
- Produces: `compute_exec_summary(fact, snap, bts, targets_df, assumptions, fy_start,
  as_of=None) -> pd.DataFrame` — index = the 14 workbook row labels (constant
  `ROW_ORDER`), columns = `['Q1', 'Q2', 'Q3', 'Q4', 'FY']`.

- [ ] **Step 1: Write failing tests:**

```python
def test_creates_split_by_slip():
    # one create of 100 in Q1, blended slip {'0': .6, '1': .4}
    close_in = creates_for_close({'2026Q1': 100.0}, {'0': 0.6, '1': 0.4, '2': 0, '3+': 0},
                                 fy_start=FY, q_index=1)
    assert close_in == 40.0          # Q1 create closing in Q2 = 100 * slip['1']

def test_exec_summary_shape(monkeypatch):
    # full table over synthetic minimal inputs — asserts row labels & identity
    ...  # build tiny fact/snap/bts/targets/assumptions fixtures as in test file
    tbl = compute_exec_summary(fact, snap, bts, targets_df, assumptions, FY,
                               as_of=pd.Timestamp('2026-04-01'))
    assert list(tbl.columns) == ['Q1', 'Q2', 'Q3', 'Q4', 'FY']
    got = tbl.loc['Total Pipe', 'Q1']
    want = (tbl.loc['Adjusted Existing Total Pipe', 'Q1']
            + tbl.loc['Pipe Create $ (for close in period)', 'Q1']
            + tbl.loc['Pull-In (Closed)', 'Q1'] + tbl.loc['Closed', 'Q1'])
    assert abs(got - want) < 1e-6
```

  (Write the `test_exec_summary_shape` fixtures fully in the test file: 3-opp snap
  frame from Task 4's `make_snap`, a 2-row fact frame, a 1-row bts frame, a targets
  frame with one Q1 month, and an assumptions frame built by calling
  `compute_assumptions` on those inputs.)

- [ ] **Step 2: Run** — FAIL.

- [ ] **Step 3: Implement** in `pipeline/exec_summary.py`:

```python
ROW_ORDER = ['Existing Pipe (for close in period)', 'Closed Won', 'Closed', 'Open',
             'In Q Push (Inflow)', 'In Q Push (Outflow)',
             'Pre Q Push (Inflow)', 'Pre Q Push (Outflow)',
             'Adjusted Existing Total Pipe',
             'New Pipe Create $ (all close dates)',
             'Pipe Create $ (for close in period)',
             'Available To Close Pipe (Open)', 'Pull-In (Closed)',
             'Total Pipe', 'Bookings Target', 'Required (Blended) Win Rate']


def blended_slip(assumptions):
    """$-weighted (by ASP_Created_$, fallback equal-weight) average slip dict."""
    dists = [r['Slip_Dist'] for _, r in assumptions.iterrows()
             if isinstance(r['Slip_Dist'], dict)]
    if not dists:
        return {'0': 0.0}
    keys = {k for d in dists for k in d}
    return {k: sum(d.get(k, 0) for d in dists) / len(dists) for k in keys}


def creates_for_close(creates_by_quarter, slip, fy_start, q_index):
    """Σ over create-quarters c ≤ q of create$(c) × slip_weight(q − c)."""
    qs, _ = quarter_bounds(fy_start, q_index)
    q_label = to_quarter(qs)
    total = 0.0
    for c_label, amt in creates_by_quarter.items():
        if c_label <= q_label:
            total += amt * slip.get(quarters_out(c_label, q_label), 0.0)
    return total
```

  Then `compute_exec_summary` assembles per quarter `i in range(4)`:
  1. `existing_and_pushes(snap, fy_start, i, as_of)` → first 9 rows.
  2. Actual creates per quarter from `first_snapshot_per_opp(snap)`:
     first-seen date in `[qs, min(qe, as_of)]`, summed `Total_NACV`, keyed by
     `to_quarter(qs)`. For quarters where `qe > as_of` (current/future), the
     create $ is the model ask instead:
     `back_solve(assumptions, targets_for_quarter(targets_df, qs), quarters_ahead=<i - current_q_index>, historic_floor=compute_historic_floor(fact, qs))['Pipe_Create_Needed'].dropna().sum()`
     (0 if no targets for the quarter).
  3. `New Pipe Create $ (all close dates)` = that quarter's create $.
  4. `Pipe Create $ (for close in period)` = `creates_for_close(fy_creates, blended_slip(assumptions), fy_start, i)` where `fy_creates` covers FY quarters only.
  5. `Pull-In (Closed)` = `creates_for_close(pre_fy_creates, slip, fy_start, i)` where
     `pre_fy_creates` = actual creates in the 4 quarters before `fy_start`
     (from snapshots first-seen; quarters before the snapshot window are absent → 0,
     footnoted on the page).
  6. `Available To Close Pipe (Open)` = `Adjusted + Pipe Create for close`.
  7. `Total Pipe` = `Adjusted + Create-for-close + Pull-In + Closed`.
  8. `Bookings Target` = `sum(targets_for_quarter(targets_df, qs).values())`.
  9. `Required (Blended) Win Rate` = `Target / Total Pipe` (NaN when Total Pipe is 0).
  `FY` column = row-wise sum, except win rate = FY target / FY total pipe.
  `Existing Pipe (for close in period)` = `Closed Won + Closed + Open`.
  Territory/Geo filtering happens in the page (Task 6) by pre-filtering the input
  frames — this function takes the frames as given.

- [ ] **Step 4: Run** `python -m pytest -q` — pass.

- [ ] **Step 5: Commit** `git commit -am "feat: exec-summary engine — creates, pull-in, totals"`

---

### Task 6: Executive Summary page

**Files:**
- Create: `pages/0_Executive_Summary.py`
- Modify: `app.py` (add the page to the bullet list)
- Test: `tests/test_app_smoke.py`

**Interfaces:**
- Consumes: `compute_exec_summary`, `ROW_ORDER`; `app_lib.get_data`,
  `get_base_assumptions`, `apply_overrides`, `overrides`, `scenario_banner`,
  `freshness_stamps`, `get_targets_df`, `pull_summaries`.

- [ ] **Step 1: Write the failing smoke test:**

```python
def test_exec_summary_page_runs():
    at = AppTest.from_file('pages/0_Executive_Summary.py', default_timeout=300).run()
    assert not at.exception
```

- [ ] **Step 2: Run** — FAIL (file missing).

- [ ] **Step 3: Implement `pages/0_Executive_Summary.py`:**

```python
"""Executive summary — the workbook's pipe-waterfall table, computed live.
Mirrors 'Executive Summary' in Pipeline Creation Quarter Product V20.xlsm."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.exec_summary import compute_exec_summary, ROW_ORDER

st.set_page_config(page_title='Executive Summary', layout='wide')
st.title('Executive Summary')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

bts = data['bts']
c1, c2 = st.columns(2)
geo = c1.selectbox('Geo', ['All'] + sorted(bts['BTS_Geo'].dropna().unique()))
terr_opts = bts if geo == 'All' else bts[bts['BTS_Geo'] == geo]
terr = c2.selectbox('Territory', ['All'] + sorted(terr_opts['Bookings_Team_Static']))

teams = set(bts['Bookings_Team_Static'])
if geo != 'All':
    teams = set(bts.loc[bts['BTS_Geo'] == geo, 'Bookings_Team_Static'])
if terr != 'All':
    teams = {terr}

assumptions = app_lib.apply_overrides(app_lib.get_base_assumptions(data),
                                      app_lib.overrides())
fy_start = pd.Timestamp(f'{pd.Timestamp.today().year}-01-01')


@st.cache_data(show_spinner='Computing executive summary...')
def _table(pulled_at, geo, terr, n_overrides):
    d = app_lib.get_data()
    a = app_lib.apply_overrides(app_lib.get_base_assumptions(d), app_lib.overrides())
    fact = d['fact'][d['fact']['Booking_Team_Static'].isin(teams)]
    snap = d['snap'][d['snap']['Bookings_Team_static'].isin(teams)]
    a = a[a['Booking_Team_Static'].isin(teams)]
    t = app_lib.get_targets_df()
    if t is not None:
        t = t[t['Territory'].isin(teams)]
    return compute_exec_summary(fact, snap, d['bts'], t, a, fy_start,
                                as_of=pd.Timestamp.today().normalize())


tbl = _table(data['pulled_at'], geo, terr, len(app_lib.overrides()))
fy = fy_start.year % 100
show = tbl.rename(columns={c: (f'FY{fy}/{c}' if c != 'FY' else f'FY{fy}')
                           for c in tbl.columns})
money = show.drop(index='Required (Blended) Win Rate')
st.dataframe(money.style.format('${:,.0f}', na_rep='—'), use_container_width=True)
wr = show.loc[['Required (Blended) Win Rate']]
st.dataframe(wr.style.format('{:.1%}', na_rep='—'), use_container_width=True)
st.caption('Required (Blended) Win Rate = Bookings Target ÷ Total Pipe — the rate '
           'the ask implies, not the historical rate. '
           'Pull-In counts only creates within the cached snapshot window '
           '(~5 quarters); earlier creates are not visible to the app. '
           'Elapsed quarters show actual creates; current and future quarters show '
           'the model ask.')
for k, v in app_lib.pull_summaries(data).items():
    st.caption(f'{k}: {v}')
```

  Note the closure bug trap: `_table` uses `teams`/`fy_start` from module scope —
  they're captured per-run and the cache key includes `geo`/`terr`, so stale-closure
  results can't be served. `n_overrides` busts the cache when overrides change.
  In `app.py`, add `'- **Executive Summary** — the workbook waterfall, live\n'` to
  the bullet list.

- [ ] **Step 4: Run** `python -m pytest -q` — pass.

- [ ] **Step 5: Reconciliation sanity check (manual, not CI):** run a scratch script
  comparing `compute_exec_summary` (no filters) against the workbook's Executive
  Summary values (rows 8–28 dumped earlier). Expect same order of magnitude per
  row; exact matches are NOT expected (snapshot window differs, workbook is a
  point-in-time export). Record deltas in the commit message.

- [ ] **Step 6: Commit** `git commit -am "feat: executive summary page mirroring workbook waterfall"`

---

## Self-review notes

- Spec coverage: evidence columns (Tasks 1–2), expanders + SQL (Task 3), exec engine
  (Tasks 4–5), page + filters + provenance (Task 6). Reconciliation contract →
  Task 6 step 5. Historical-vs-required win rate contrast → caption in Task 6.
- `use_container_width` is deprecated in the installed Streamlit; existing pages
  still use it, so new code follows the existing pattern (consistency over churn);
  migration is out of scope.
- Type consistency: `compute_asp` return-type change is absorbed inside
  `compute_assumptions` joins; `back_solve` reads `row['ASP']` from the joined
  frame — column name unchanged.
