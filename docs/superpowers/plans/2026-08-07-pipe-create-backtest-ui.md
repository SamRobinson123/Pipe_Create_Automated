# Pipe Create Back-Test UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Streamlit app that presents pipe-create targets, shows every model assumption with provenance, and back-tests the model against closed quarters — replacing the 24-sheet `Pipeline Creation Quarter Product V20.xlsm` workbook.

**Architecture:** Split the existing `pipeline/pipe_create_target.py` into pure-function model code (`pipe_create_model.py`), a Synapse pull/cache layer (`synapse_pull.py`), and a replay engine (`backtest.py`). The Streamlit app (`app.py` + `pages/`) renders only from the local parquet cache plus `Targets.xlsx`/`Headcount.xlsx`. Spec: `docs/superpowers/specs/2026-08-07-pipe-create-backtest-ui-design.md`.

**Tech Stack:** Python 3.13, pandas, pyodbc + azure-identity (AAD token auth), openpyxl, pyarrow (parquet), Streamlit, pytest.

## Global Constraints

- Read `gtm-context/gtm/context/models/pipe-create-target-design.md` and `sql/conventions.md` before touching model logic. No ML anywhere — flat historical rates only.
- All quarter-bucket keys are **strings** (`'0'`, `'1'`, `'2'`, `'3+'`), never ints — mixed-key dicts break parquet.
- Percentage-of-group math uses `counts / counts.groupby(level=0).transform('sum')` — never `.groupby(level=0).apply(lambda s: s / s.sum())` (duplicates the index level).
- Convert pyodbc date columns with `pd.to_datetime()` immediately after every `pd.read_sql`.
- Strip whitespace from Excel `Territory` values before grouping (source files have stray-space duplicate keys).
- Excel date column headers are `datetime.datetime`, not `pd.Timestamp` — filter with `isinstance(c, datetime.datetime)`.
- `.groupby(...).apply(...)` calls that build dicts pass `include_groups=False`.
- UI shows "—" for missing targets, never $0. The CLI keeps its existing $0 convention.
- Mandatory `sku_nacv_fact` filters (Period, record type, deal type, excluded teams/stages) on every fact pull — omitting any returns garbage.
- Model functions take dataframes + parameters; no connections, printing, or file I/O inside `pipe_create_model.py` or `backtest.py`.
- `SAMPLE_FLOOR = 30`, `TRAILING_QUARTERS = 6` defaults; territory→region→geo rollup with `Rolled_Up` flag.
- Trailing windows are anchored to an explicit `as_of` argument, never `pd.Timestamp.today()` inside model code.

---

### Task 0: Repo hygiene — git init, .gitignore, requirements

**Files:**
- Create: `.gitignore`
- Create: `requirements.txt`

**Interfaces:**
- Produces: a git repo all later tasks commit into.

- [ ] **Step 1: git init and .gitignore**

```bash
cd "C:\Dev\Pipe Create Targets Pipeline Automated"
git init
```

`.gitignore`:

```
.env
data/
output/
__pycache__/
*.pyc
.remember/
*.xlsm
Targets.xlsx
Headcount.xlsx
```

(The Excel/xlsm files carry real financial targets — keep them out of git.)

- [ ] **Step 2: requirements.txt**

```
pandas
pyarrow
pyodbc
azure-identity
python-dotenv
openpyxl
streamlit
pytest
```

- [ ] **Step 3: Verify environment**

Run: `pip install -r requirements.txt` then `python -c "import streamlit, pyarrow; print('ok')"`
Expected: `ok`

- [ ] **Step 4: Initial commit**

```bash
git add -A
git status   # verify .env, data/, Excel files are NOT staged
git commit -m "chore: init repo with existing pipeline, context docs, and specs"
```

---

### Task 1: Model module — helpers, win rate, mix, ASP (pure functions)

**Files:**
- Create: `pipeline/pipe_create_model.py`
- Test: `tests/test_model.py`

**Interfaces:**
- Produces (exact signatures later tasks rely on):
  - `to_quarter(d) -> str` (e.g. `'2026Q3'`)
  - `quarters_out(q_a: str, q_b: str) -> str` (`'0'|'1'|'2'|'3+'`)
  - `fq_label(quarter_start) -> str` (e.g. `'Q3 FY26'`)
  - `trailing_start(as_of, trailing_quarters) -> pd.Timestamp`
  - `rollup_thin_samples(df, grain_cols, count_col, rate_cols, sample_floor) -> pd.DataFrame`
  - `compute_win_rate(fact_df, bts_df, as_of, trailing_quarters=6, sample_floor=30) -> pd.DataFrame` with columns `['Booking_Team_Static','Win_Rate','Sample_Size','Rolled_Up']`
  - `compute_mix_split(fact_df, as_of, trailing_quarters=6) -> pd.Series` name `Mix_Segment`, index Booking_Team_Static, values dict
  - `compute_asp(fact_df, as_of, trailing_quarters=6) -> pd.Series` name `ASP`, index Booking_Team_Static
- `fact_df` contract (established here, produced for real by Task 4): one row per SKU line with columns `Opportunity_id, Booking_Team_Static, StageName, Segment, Source, Product_NACV, Create_Date, Close_Date` (dates already datetime64).
- Constants: `WON_STAGES = ['Closed Won','6 - Closed/Pending','Stage 5 - Closed Won']`, `DECIDED_STAGES = WON_STAGES + ['Closed Lost']`, `RESOLVED_STAGES = DECIDED_STAGES + ['Closed Deferred']`, `OPEN_EXCLUDED_STAGES = RESOLVED_STAGES` (open = not in any resolved bucket).

- [ ] **Step 1: Write failing tests**

```python
# tests/test_model.py
import pandas as pd
import pytest
from pipeline.pipe_create_model import (
    to_quarter, quarters_out, fq_label, trailing_start,
    rollup_thin_samples, compute_win_rate, compute_mix_split, compute_asp,
)

def make_fact(rows):
    df = pd.DataFrame(rows, columns=[
        'Opportunity_id', 'Booking_Team_Static', 'StageName', 'Segment',
        'Source', 'Product_NACV', 'Create_Date', 'Close_Date'])
    df['Create_Date'] = pd.to_datetime(df['Create_Date'])
    df['Close_Date'] = pd.to_datetime(df['Close_Date'])
    return df

BTS = pd.DataFrame({
    'Bookings_Team_Static': ['T1', 'T2'],
    'BTS_Region': ['R1', 'R1'],
    'BTS_Geo': ['AMS', 'AMS'],
})

def test_quarter_helpers():
    assert to_quarter('2026-08-15') == '2026Q3'
    assert quarters_out('2026Q3', '2026Q3') == '0'
    assert quarters_out('2026Q3', '2027Q1') == '2'
    assert quarters_out('2026Q1', '2027Q1') == '3+'
    assert fq_label('2026-07-01') == 'Q3 FY26'
    assert trailing_start('2026-08-06', 6) == pd.Timestamp('2025-02-06')

def test_win_rate_basic():
    # T1: 3 won, 1 lost within window -> 0.75; floor=2 so no rollup
    rows = [(f'o{i}', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced',
             100.0, '2026-01-10', '2026-03-10') for i in range(3)]
    rows.append(('o3', 'T1', 'Closed Lost', 'Tier 1', 'Sales Sourced',
                 100.0, '2026-01-10', '2026-03-10'))
    wr = compute_win_rate(make_fact(rows), BTS, as_of='2026-06-30', sample_floor=2)
    row = wr.loc[wr['Booking_Team_Static'] == 'T1'].iloc[0]
    assert row['Win_Rate'] == pytest.approx(0.75)
    assert row['Sample_Size'] == 4
    assert not row['Rolled_Up']

def test_win_rate_no_lookahead():
    # Same data, but one extra deal decided AFTER as_of must not change the rate
    base = [('o0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-03-10'),
            ('o1', 'T1', 'Closed Lost', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-03-10')]
    future = base + [('o2', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-09-10')]
    wr_base = compute_win_rate(make_fact(base), BTS, as_of='2026-06-30', sample_floor=1)
    wr_future = compute_win_rate(make_fact(future), BTS, as_of='2026-06-30', sample_floor=1)
    assert wr_base['Win_Rate'].tolist() == wr_future['Win_Rate'].tolist()

def test_rollup_borrows_region_rate():
    rows = ([('a%d' % i, 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10')
             for i in range(30)]
            + [('b0', 'T2', 'Closed Lost', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10')])
    wr = compute_win_rate(make_fact(rows), BTS, as_of='2026-06-30', sample_floor=30)
    t2 = wr.loc[wr['Booking_Team_Static'] == 'T2'].iloc[0]
    assert t2['Rolled_Up']
    # Region pool = 30 won + 1 lost
    assert t2['Win_Rate'] == pytest.approx(30 / 31)

def test_mix_split_weights_sum_to_one():
    rows = [('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 300.0, '2026-01-10', '2026-12-10'),
            ('o1', 'T1', 'Open Stage', 'Tier 2', 'Sales Sourced', 100.0, '2026-01-10', '2026-12-10')]
    mix = compute_mix_split(make_fact(rows), as_of='2026-06-30')
    assert mix.loc['T1'] == pytest.approx({'Tier 1': 0.75, 'Tier 2': 0.25})

def test_asp():
    rows = [('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 300.0, '2026-01-10', '2026-12-10'),
            ('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-12-10'),
            ('o1', 'T1', 'Open Stage', 'Tier 2', 'Sales Sourced', 200.0, '2026-01-10', '2026-12-10')]
    asp = compute_asp(make_fact(rows), as_of='2026-06-30')
    # 600 total NACV / 2 distinct opps
    assert asp.loc['T1'] == pytest.approx(300.0)
```

- [ ] **Step 2: Run tests, verify they fail**

Run: `python -m pytest tests/test_model.py -v`
Expected: FAIL — `ModuleNotFoundError: pipeline.pipe_create_model` (add empty `pipeline/__init__.py` and `tests/__init__.py` if needed).

- [ ] **Step 3: Implement**

```python
# pipeline/pipe_create_model.py
"""Pipe-create model as pure functions: (dataframes, parameters) -> outputs.

No connections, printing, or file I/O here. Design:
gtm-context/gtm/context/models/pipe-create-target-design.md.
Every rate is a flat historical rate over a trailing window ending at `as_of`;
no input row dated after `as_of` may influence any output (back-test rule).
"""
import pandas as pd

SAMPLE_FLOOR_DEFAULT = 30
TRAILING_QUARTERS_DEFAULT = 6

WON_STAGES = ['Closed Won', '6 - Closed/Pending', 'Stage 5 - Closed Won']
DECIDED_STAGES = WON_STAGES + ['Closed Lost']
RESOLVED_STAGES = DECIDED_STAGES + ['Closed Deferred']
OPEN_EXCLUDED_STAGES = RESOLVED_STAGES


def to_quarter(d):
    t = pd.Timestamp(d)
    return f"{t.year}Q{(t.month - 1) // 3 + 1}"


def quarters_out(q_a, q_b):
    # Str labels only ('0'/'1'/'2'/'3+') — mixed int/str dict keys break parquet.
    ay, aq = int(q_a[:4]), int(q_a[5])
    by, bq = int(q_b[:4]), int(q_b[5])
    diff = (by - ay) * 4 + (bq - aq)
    return str(diff) if diff < 3 else '3+'


def fq_label(quarter_start):
    t = pd.Timestamp(quarter_start)
    return f"Q{(t.month - 1) // 3 + 1} FY{t.year % 100}"


def trailing_start(as_of, trailing_quarters):
    return pd.Timestamp(as_of).normalize() - pd.DateOffset(months=3 * trailing_quarters)


def _window(fact_df, as_of, trailing_quarters):
    """Rows created in the trailing window AND fully knowable at as_of."""
    as_of = pd.Timestamp(as_of)
    start = trailing_start(as_of, trailing_quarters)
    df = fact_df[fact_df['Create_Date'] >= start]
    return df[df['Create_Date'] <= as_of]


def rollup_thin_samples(df, grain_cols, count_col, rate_cols,
                        sample_floor=SAMPLE_FLOOR_DEFAULT):
    _territory, region, geo = grain_cols
    region_rates = df.groupby(region)[rate_cols + [count_col]].sum()
    geo_rates = df.groupby(geo)[rate_cols + [count_col]].sum()

    out = df.copy()
    out['Rolled_Up'] = False
    thin = out[count_col] < sample_floor
    for idx in out.index[thin]:
        r, g = out.loc[idx, region], out.loc[idx, geo]
        source = (region_rates.loc[r]
                  if region_rates.loc[r, count_col] >= sample_floor
                  else geo_rates.loc[g])
        out.loc[idx, rate_cols] = source[rate_cols].values
        out.loc[idx, 'Rolled_Up'] = True
    return out


def compute_win_rate(fact_df, bts_df, as_of,
                     trailing_quarters=TRAILING_QUARTERS_DEFAULT,
                     sample_floor=SAMPLE_FLOOR_DEFAULT):
    df = _window(fact_df, as_of, trailing_quarters)
    # Decided = won or lost only (deferred is pushed out, not decided), and the
    # decision itself must be knowable at as_of — a deal closing later leaks the future.
    df = df[df['StageName'].isin(DECIDED_STAGES)]
    df = df[df['Close_Date'] <= pd.Timestamp(as_of)]
    df = df.drop_duplicates(subset='Opportunity_id')
    df = df.assign(Is_Won=df['StageName'].isin(WON_STAGES))

    # Region rollup pools use raw won/decided counts (not averaged rates) so a
    # borrowed rate is the region's true pooled rate.
    agg = (df.groupby('Booking_Team_Static')
             .agg(Decided_Count=('Opportunity_id', 'count'), Won_Count=('Is_Won', 'sum'))
             .reset_index()
             .merge(bts_df, left_on='Booking_Team_Static',
                    right_on='Bookings_Team_Static', how='left'))
    agg[['BTS_Region', 'BTS_Geo']] = agg[['BTS_Region', 'BTS_Geo']].fillna('Unassigned')

    pooled = rollup_thin_samples(
        agg, grain_cols=('Booking_Team_Static', 'BTS_Region', 'BTS_Geo'),
        count_col='Decided_Count', rate_cols=['Won_Count'],
        sample_floor=sample_floor)
    # Rolled-up rows got the pooled Won_Count but kept their own Decided_Count;
    # recompute the denominator from the pool for those rows.
    region_n = agg.groupby('BTS_Region')['Decided_Count'].sum()
    geo_n = agg.groupby('BTS_Geo')['Decided_Count'].sum()
    denom = agg['Decided_Count'].copy()
    for idx in pooled.index[pooled['Rolled_Up']]:
        r, g = pooled.loc[idx, 'BTS_Region'], pooled.loc[idx, 'BTS_Geo']
        denom.loc[idx] = region_n[r] if region_n[r] >= sample_floor else geo_n[g]
    pooled['Win_Rate'] = pooled['Won_Count'] / denom

    out = pooled.rename(columns={'Decided_Count': 'Sample_Size'})
    return out[['Booking_Team_Static', 'Win_Rate', 'Sample_Size', 'Rolled_Up']]


def compute_mix_split(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    # Population is pipe CREATED (any outcome so far), $-weighted by Segment.
    df = _window(fact_df, as_of, trailing_quarters)
    sums = df.groupby(['Booking_Team_Static', 'Segment'])['Product_NACV'].sum()
    weights = sums / sums.groupby(level=0).transform('sum')
    return (weights.rename('Weight').reset_index()
            .groupby('Booking_Team_Static')
            .apply(lambda g: dict(zip(g['Segment'], g['Weight'])),
                   include_groups=False)
            .rename('Mix_Segment'))


def compute_asp(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    # Trailing average deal size: total created Product NACV / distinct opps.
    df = _window(fact_df, as_of, trailing_quarters)
    g = df.groupby('Booking_Team_Static')
    return (g['Product_NACV'].sum() / g['Opportunity_id'].nunique()).rename('ASP')
```

- [ ] **Step 4: Run tests, verify pass**

Run: `python -m pytest tests/test_model.py -v`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add pipeline/pipe_create_model.py pipeline/__init__.py tests/
git commit -m "feat: pure-function model module — helpers, win rate, mix, ASP"
```

---

### Task 2: Model module — slip, waterfall, assumptions assembly, back-solve

**Files:**
- Modify: `pipeline/pipe_create_model.py` (append)
- Test: `tests/test_model.py` (append)

**Interfaces:**
- Consumes: Task 1 helpers/constants.
- Produces:
  - `compute_slip_dist(snap_df, as_of, trailing_quarters=6) -> pd.Series` name `Slip_Dist`, index Bookings_Team_static, values dict of `'0'/'1'/'2'/'3+'` → pct
  - `compute_waterfall_dist(fact_df, as_of, trailing_quarters=6) -> pd.Series` name `Waterfall_Dist`, same shape
  - `compute_assumptions(fact_df, snap_df, bts_df, as_of, open_pipe=None, trailing_quarters=6, sample_floor=30) -> pd.DataFrame` — one row per territory, columns `['Booking_Team_Static','Win_Rate','Sample_Size','Rolled_Up','Mix_Segment','Slip_Dist','Waterfall_Dist','ASP','Open_Pipe']`. `open_pipe` (Series, index territory) overrides the fact-derived open pipe — the back-test passes day-1 snapshot pipe here.
  - `back_solve(assumptions, targets_by_territory: dict, quarters_ahead: int) -> pd.DataFrame` columns `['Territory','Bookings_Target','Expected_Bookings_From_Open_Pipe','Bookings_Gap','Pipe_Create_Needed','Implied_Opp_Count']`
- `snap_df` contract (produced by Task 4): `Opp_Id, snapshot_date, Bookings_Team_static, CloseDate, Total_NACV` (dates datetime64).

- [ ] **Step 1: Write failing tests**

```python
# append to tests/test_model.py
from pipeline.pipe_create_model import (
    compute_slip_dist, compute_waterfall_dist, compute_assumptions, back_solve,
)

def make_snap(rows):
    df = pd.DataFrame(rows, columns=[
        'Opp_Id', 'snapshot_date', 'Bookings_Team_static', 'CloseDate', 'Total_NACV'])
    df['snapshot_date'] = pd.to_datetime(df['snapshot_date'])
    df['CloseDate'] = pd.to_datetime(df['CloseDate'])
    return df

def test_slip_dist_uses_final_snapshot_and_buffer():
    rows = [
        # o1 first seen IN the buffer before Q1'26 — must NOT count as a Q1 create
        ('o1', '2025-12-28', 'T1', '2026-02-01', 100.0),
        ('o1', '2026-01-05', 'T1', '2026-02-01', 100.0),
        # o2 created in Q1'26; CloseDate slipped Q1 -> Q3; final snapshot wins
        ('o2', '2026-01-10', 'T1', '2026-03-01', 100.0),
        ('o2', '2026-05-10', 'T1', '2026-08-01', 100.0),
        # o3 created and resolved in Q1'26
        ('o3', '2026-01-10', 'T1', '2026-03-15', 100.0),
    ]
    slip = compute_slip_dist(make_snap(rows), as_of='2026-06-30', trailing_quarters=2)
    # Cohort = o2 (final close 2026Q3 -> '2'), o3 ('0'); o1 excluded (buffer first-seen
    # is pre-window). NOTE: o1's exclusion here comes from the trailing window start,
    # which serves as the buffer boundary — first-seen is computed over the FULL frame
    # then filtered, so o1 is correctly dated 2025-12-28, not 2026-01-05.
    assert slip.loc['T1'] == pytest.approx({'0': 0.5, '2': 0.5})

def test_slip_dist_no_lookahead():
    rows = [('o2', '2026-01-10', 'T1', '2026-03-01', 100.0),
            ('o3', '2026-01-10', 'T1', '2026-03-15', 100.0)]
    future = rows + [('o2', '2026-09-10', 'T1', '2026-12-01', 100.0)]  # after as_of
    a = compute_slip_dist(make_snap(rows), as_of='2026-06-30', trailing_quarters=2)
    b = compute_slip_dist(make_snap(future), as_of='2026-06-30', trailing_quarters=2)
    assert a.loc['T1'] == b.loc['T1']

def test_waterfall_dist():
    rows = [('o0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10'),
            ('o1', 'T1', 'Closed Lost', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-05-10'),
            ('o2', 'T1', 'Closed Deferred', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-05-10')]
    wf = compute_waterfall_dist(make_fact(rows), as_of='2026-06-30')
    assert wf.loc['T1'] == pytest.approx({'0': 1/3, '1': 2/3})

def test_back_solve_algebra():
    assumptions = pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.25,
        'Sample_Size': 100, 'Rolled_Up': False,
        'Mix_Segment': {'Tier 1': 1.0},
        'Slip_Dist': {'0': 0.4, '1': 0.6},
        'Waterfall_Dist': {'0': 0.5, '1': 0.5},
        'ASP': 50_000.0, 'Open_Pipe': 1_000_000.0,
    }])
    res = back_solve(assumptions, {'T1': 500_000.0}, quarters_ahead=0)
    row = res.iloc[0]
    # expected = 1M * waterfall['0']=0.5 * wr 0.25 = 125k; gap = 375k
    # needed = 375k / (slip['0']=0.4 * 0.25) = 3.75M; opps = 3.75M / 50k = 75
    assert row['Expected_Bookings_From_Open_Pipe'] == pytest.approx(125_000)
    assert row['Pipe_Create_Needed'] == pytest.approx(3_750_000)
    assert row['Implied_Opp_Count'] == pytest.approx(75)

def test_back_solve_missing_territory_target_skipped():
    assumptions = pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.25, 'Sample_Size': 10,
        'Rolled_Up': False, 'Mix_Segment': {}, 'Slip_Dist': {'0': 0.4},
        'Waterfall_Dist': {'0': 0.5}, 'ASP': 50_000.0, 'Open_Pipe': 0.0,
    }])
    res = back_solve(assumptions, {}, quarters_ahead=0)
    assert res.empty
```

- [ ] **Step 2: Run tests, verify the new ones fail**

Run: `python -m pytest tests/test_model.py -v` — new tests FAIL with ImportError.

- [ ] **Step 3: Implement**

```python
# append to pipeline/pipe_create_model.py

def compute_slip_dist(snap_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    """Cohort slip: first-ever snapshot appearance = create; FINAL snapshot's
    CloseDate quarter = resolution. First-seen is computed over the FULL frame
    (pre-window buffer rows included) and only then filtered — filtering first
    would resurrect buffer opps as window-start creates (verified $22.47M error
    in the dashboard build)."""
    as_of = pd.Timestamp(as_of)
    df = snap_df[snap_df['snapshot_date'] <= as_of]   # no look-ahead

    first_seen = (df.sort_values('snapshot_date')
                    .groupby('Opp_Id')
                    .first()[['snapshot_date', 'Bookings_Team_static']]
                    .rename(columns={'snapshot_date': 'Cohort_Snapshot'}))
    start = trailing_start(as_of, trailing_quarters)
    first_seen = first_seen[first_seen['Cohort_Snapshot'] >= start]
    first_seen['Cohort_Quarter'] = first_seen['Cohort_Snapshot'].apply(to_quarter)

    final_row = (df.sort_values('snapshot_date')
                   .groupby('Opp_Id').last()[['CloseDate']]
                   .rename(columns={'CloseDate': 'Final_CloseDate'}))
    final_row['Resolved_Quarter'] = final_row['Final_CloseDate'].apply(to_quarter)

    cohort = first_seen.join(final_row, how='inner').reset_index()
    cohort['Quarters_Out'] = [
        quarters_out(c, r)
        for c, r in zip(cohort['Cohort_Quarter'], cohort['Resolved_Quarter'])]

    counts = cohort.groupby(['Bookings_Team_static', 'Quarters_Out']).size()
    dist = (counts / counts.groupby(level=0).transform('sum')).rename('Pct').reset_index()
    return (dist.groupby('Bookings_Team_static')
                .apply(lambda g: dict(zip(g['Quarters_Out'], g['Pct'])),
                       include_groups=False)
                .rename('Slip_Dist'))


def compute_waterfall_dist(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    """Deal-cycle: quarters from create to resolution, any outcome (won/lost/deferred)."""
    df = _window(fact_df, as_of, trailing_quarters)
    df = df[df['StageName'].isin(RESOLVED_STAGES)]
    df = df[df['Close_Date'] <= pd.Timestamp(as_of)]
    df = df.assign(
        Create_Quarter=df['Create_Date'].apply(to_quarter),
        Close_Quarter=df['Close_Date'].apply(to_quarter))
    df['Quarters_To_Close'] = [
        quarters_out(c, r)
        for c, r in zip(df['Create_Quarter'], df['Close_Quarter'])]

    counts = df.groupby(['Booking_Team_Static', 'Quarters_To_Close']).size()
    dist = (counts / counts.groupby(level=0).transform('sum')).rename('Pct').reset_index()
    return (dist.groupby('Booking_Team_Static')
                .apply(lambda g: dict(zip(g['Quarters_To_Close'], g['Pct'])),
                       include_groups=False)
                .rename('Waterfall_Dist'))


def compute_open_pipe(fact_df):
    """Open pipe as of the data pull (current state only — replays pass their own)."""
    df = fact_df[~fact_df['StageName'].isin(OPEN_EXCLUDED_STAGES)]
    return df.groupby('Booking_Team_Static')['Product_NACV'].sum().rename('Open_Pipe')


def compute_assumptions(fact_df, snap_df, bts_df, as_of, open_pipe=None,
                        trailing_quarters=TRAILING_QUARTERS_DEFAULT,
                        sample_floor=SAMPLE_FLOOR_DEFAULT):
    win = compute_win_rate(fact_df, bts_df, as_of, trailing_quarters, sample_floor)
    if open_pipe is None:
        open_pipe = compute_open_pipe(fact_df)
    out = (win.set_index('Booking_Team_Static')
              .join(compute_mix_split(fact_df, as_of, trailing_quarters))
              .join(compute_slip_dist(snap_df, as_of, trailing_quarters))
              .join(compute_waterfall_dist(fact_df, as_of, trailing_quarters))
              .join(compute_asp(fact_df, as_of, trailing_quarters))
              .join(open_pipe.rename('Open_Pipe'))
              .reset_index())
    out['Open_Pipe'] = out['Open_Pipe'].fillna(0)
    return out


def back_solve(assumptions, targets_by_territory, quarters_ahead):
    """gap = target - open_pipe*waterfall[bucket]*win_rate;
    needed = gap / (slip['0'] * win_rate). Direct division, no optimizer."""
    bucket = str(quarters_ahead) if quarters_ahead < 3 else '3+'
    rows = []
    for _, row in assumptions.iterrows():
        target = targets_by_territory.get(row['Booking_Team_Static'])
        if target is None:
            continue
        wf = row['Waterfall_Dist'] if isinstance(row['Waterfall_Dist'], dict) else {}
        expected = row['Open_Pipe'] * wf.get(bucket, 0) * row['Win_Rate']
        gap = target - expected
        sd = row['Slip_Dist'] if isinstance(row['Slip_Dist'], dict) else {}
        denom = sd.get('0', 0) * row['Win_Rate']
        needed = gap / denom if denom > 0 else None
        asp = row['ASP'] if pd.notna(row.get('ASP')) else None
        rows.append({
            'Territory': row['Booking_Team_Static'],
            'Bookings_Target': target,
            'Expected_Bookings_From_Open_Pipe': expected,
            'Bookings_Gap': gap,
            'Pipe_Create_Needed': needed,
            'Implied_Opp_Count': (needed / asp) if (needed is not None and asp) else None,
        })
    return pd.DataFrame(rows, columns=[
        'Territory', 'Bookings_Target', 'Expected_Bookings_From_Open_Pipe',
        'Bookings_Gap', 'Pipe_Create_Needed', 'Implied_Opp_Count'])
```

- [ ] **Step 4: Run full test file, verify pass**

Run: `python -m pytest tests/test_model.py -v` — all PASS.

- [ ] **Step 5: Commit**

```bash
git add pipeline/pipe_create_model.py tests/test_model.py
git commit -m "feat: slip/waterfall blocks, assumptions assembly, back-solve"
```

---

### Task 3: Input loaders — Targets.xlsx and Headcount.xlsx

**Files:**
- Create: `pipeline/inputs.py`
- Test: `tests/test_inputs.py`

**Interfaces:**
- Produces:
  - `load_targets(path) -> pd.DataFrame` columns `['Territory', 'Product', 'Month', 'Target']` (long format, Month is Timestamp, Territory stripped)
  - `targets_for_quarter(targets_df, quarter_start) -> dict` Territory → summed $ for the quarter's 3 months; `{}` if no month columns cover that quarter
  - `load_headcount(path) -> pd.DataFrame` columns `['Geo','Region','Territory', <quarter labels>]` with quarter label columns like `"Q3'26"`, Territory stripped

- [ ] **Step 1: Write failing tests** (build tiny xlsx fixtures with openpyxl in the test)

```python
# tests/test_inputs.py
import datetime
import openpyxl
import pandas as pd
import pytest
from pipeline.inputs import load_targets, targets_for_quarter, load_headcount

@pytest.fixture
def targets_xlsx(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['Geo', 'Territory', 'Product',
               datetime.datetime(2026, 7, 1), datetime.datetime(2026, 8, 1),
               datetime.datetime(2026, 9, 1)])
    ws.append(['AMS', 'T1', 'Tosca', 100.0, 100.0, 100.0])
    ws.append(['AMS', ' T1 ', 'qTest', 50.0, 50.0, 50.0])   # whitespace dupe key
    p = tmp_path / 'Targets.xlsx'
    wb.save(p)
    return p

def test_targets_quarter_sum_and_whitespace(targets_xlsx):
    t = load_targets(targets_xlsx)
    q = targets_for_quarter(t, '2026-07-01')
    assert q == {'T1': pytest.approx(450.0)}   # whitespace dupe merged

def test_targets_missing_quarter_empty(targets_xlsx):
    t = load_targets(targets_xlsx)
    assert targets_for_quarter(t, '2027-01-01') == {}

def test_headcount(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['Geo', 'Region', 'Territory', "Q3'26", "Q4'26"])
    ws.append(['AMS', 'R1', ' T1 ', 5, 6])
    p = tmp_path / 'Headcount.xlsx'
    wb.save(p)
    hc = load_headcount(p)
    assert hc.loc[0, 'Territory'] == 'T1'
    assert hc.loc[0, "Q3'26"] == 5
```

- [ ] **Step 2: Run, verify fail** — `python -m pytest tests/test_inputs.py -v` → ImportError.

- [ ] **Step 3: Implement**

```python
# pipeline/inputs.py
"""Excel input loaders. Files arrive from finance as Excel — read directly, no conversion.
Territory keys carry stray whitespace in the source files; strip on load, always."""
import datetime
import pandas as pd


def load_targets(path):
    raw = pd.read_excel(path).dropna(axis=1, how='all')
    raw['Territory'] = raw['Territory'].str.strip()
    # Excel date headers arrive as datetime.datetime, NOT pd.Timestamp —
    # isinstance(c, pd.Timestamp) matches nothing here.
    month_cols = [c for c in raw.columns if isinstance(c, datetime.datetime)]
    long = raw.melt(id_vars=['Territory', 'Product'], value_vars=month_cols,
                    var_name='Month', value_name='Target').dropna(subset=['Target'])
    long['Month'] = pd.to_datetime(long['Month'])
    return long[['Territory', 'Product', 'Month', 'Target']]


def targets_for_quarter(targets_df, quarter_start):
    start = pd.Timestamp(quarter_start)
    months = [start + pd.DateOffset(months=i) for i in range(3)]
    df = targets_df[targets_df['Month'].isin(months)]
    if df.empty:
        return {}
    return df.groupby('Territory')['Target'].sum().to_dict()


def load_headcount(path):
    df = pd.read_excel(path).dropna(axis=1, how='all')
    df['Territory'] = df['Territory'].str.strip()
    return df
```

- [ ] **Step 4: Run, verify pass** — `python -m pytest tests/test_inputs.py -v`.

- [ ] **Step 5: Commit**

```bash
git add pipeline/inputs.py tests/test_inputs.py
git commit -m "feat: Excel input loaders for targets and headcount"
```

---

### Task 4: Synapse pull + parquet cache module

**Files:**
- Create: `pipeline/synapse_pull.py`
- Test: manual (needs VPN/az login — no unit tests for SQL pulls; cache-freshness helper is pure and inline-tested)

**Interfaces:**
- Consumes: `.env` `SYNAPSE_CONN_STR`; az login session.
- Produces:
  - `refresh_all(data_dir: Path) -> dict` — pulls and writes `fact.parquet`, `snapshots.parquet`, `territory_map.parquet`, plus `meta.json` (`{"pulled_at": iso}`); returns the meta dict
  - `load_cache(data_dir: Path) -> dict | None` — `{'fact': df, 'snap': df, 'bts': df, 'pulled_at': str}`, None if cache absent
- Cached frame contracts match Tasks 1-2: fact has `Opportunity_id, Booking_Team_Static, StageName, Segment, Source, Product_NACV, Create_Date, Close_Date`; snap has `Opp_Id, snapshot_date, Bookings_Team_static, CloseDate, Total_NACV`; bts has `Bookings_Team_Static, BTS_Region, BTS_Geo, BTS_Territory`.

- [ ] **Step 1: Implement**

```python
# pipeline/synapse_pull.py
"""Synapse pulls -> local parquet cache. The app/CLI render from cache only;
refresh is explicit (~2 min, needs az login + VPN)."""
import json
import os
import struct
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyodbc
from azure.identity import AzureCliCredential
from dotenv import load_dotenv

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / '.env')

SQL_COPT_SS_ACCESS_TOKEN = 1256
SNAPSHOT_HISTORY_YEARS = 2   # wide enough to back-test any quarter in range

# Mandatory sku_nacv_fact filters — omitting any one returns garbage rows
# (see gtm-context/gtm/context/tables/sku-nacv-fact.md).
FACT_SQL = """
SELECT
    N.Opportunity_id,
    N.Booking_Team_Static,
    N.StageName,
    N.Segment,
    CASE WHEN N.Opportunity_Source_Logic = 'Lead Sourced' THEN 'Marketing Sourced'
         ELSE N.Opportunity_Source_Logic END AS Source,
    N.NACV_USD - N.Uplift_USD AS Product_NACV,
    N.Stage_1_Start_Date_Corrected AS Create_Date,
    N.Opp_Closed_Date AS Close_Date
FROM [src].[sku_nacv_fact] AS N
WHERE N.Period               = 'Period_1'
  AND N.NACV_USD            != 0
  AND N.Record_Type         IN ('Product','Service','Platinum support')
  AND N.Deal_Type           IN ('New Business','Expansion','Upsell','Professional services')
  AND N.Booking_Team_Static NOT IN ('Account Management','Global','QAS Account Management')
  AND N.Booking_Team_Static IS NOT NULL
  AND N.StageName           NOT IN (
      'Closed - Duplicate','Stage 6 - Closed - Admin','Stage 7 - Churned',
      'Opportunity Rejected','Stage 0 - Renewal Outreach Not Started','0 - First Interaction'
  )
"""

SNAP_SQL_TEMPLATE = """
SELECT
    snap.Opp_Id,
    snap.snapshot_date,
    snap.Bookings_Team_static,
    snap.CloseDate,
    snap.Total_NACV
FROM [rep].[trf_opp_daily_snapshot_new] snap
WHERE snap.snapshot_date >= '{start}'
"""

BTS_SQL = """
SELECT Bookings_Team_Static, BTS_Region, BTS_Geo, BTS_Territory
FROM [sharepoint].[Map_Booking_Team_Static_live]
WHERE ActiveTeam = 'Active'
"""


def get_conn():
    # az login supplies auth; the ODBC driver has no "use the CLI's cached login"
    # mode, so fetch the token and hand it to pyodbc directly.
    token = AzureCliCredential().get_token('https://database.windows.net/.default').token
    token_bytes = token.encode('utf-16-le')
    token_struct = struct.pack(f'<I{len(token_bytes)}s', len(token_bytes), token_bytes)
    return pyodbc.connect(os.environ['SYNAPSE_CONN_STR'],
                          attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct})


def refresh_all(data_dir):
    data_dir = Path(data_dir)
    data_dir.mkdir(exist_ok=True)
    snap_start = (pd.Timestamp.today().normalize()
                  - pd.DateOffset(years=SNAPSHOT_HISTORY_YEARS)).strftime('%Y-%m-%d')

    with get_conn() as conn:
        fact = pd.read_sql(FACT_SQL, conn)
        snap = pd.read_sql(SNAP_SQL_TEMPLATE.format(start=snap_start), conn)
        bts = pd.read_sql(BTS_SQL, conn)

    # pyodbc date columns arrive as datetime.date objects — convert before caching.
    for col in ('Create_Date', 'Close_Date'):
        fact[col] = pd.to_datetime(fact[col])
    for col in ('snapshot_date', 'CloseDate'):
        snap[col] = pd.to_datetime(snap[col])

    fact.to_parquet(data_dir / 'fact.parquet', index=False)
    snap.to_parquet(data_dir / 'snapshots.parquet', index=False)
    bts.to_parquet(data_dir / 'territory_map.parquet', index=False)
    meta = {'pulled_at': datetime.now(timezone.utc).isoformat()}
    (data_dir / 'meta.json').write_text(json.dumps(meta))
    return meta


def load_cache(data_dir):
    data_dir = Path(data_dir)
    if not (data_dir / 'meta.json').exists():
        return None
    meta = json.loads((data_dir / 'meta.json').read_text())
    return {
        'fact': pd.read_parquet(data_dir / 'fact.parquet'),
        'snap': pd.read_parquet(data_dir / 'snapshots.parquet'),
        'bts': pd.read_parquet(data_dir / 'territory_map.parquet'),
        'pulled_at': meta['pulled_at'],
    }
```

- [ ] **Step 2: Manual verification (needs az login)**

Run: `python -c "from pipeline.synapse_pull import refresh_all, load_cache; refresh_all('data'); c = load_cache('data'); print({k: (len(v) if hasattr(v, '__len__') else v) for k, v in c.items()})"`
Expected: row counts for fact/snap/bts and a pulled_at timestamp. (~2 min.)

- [ ] **Step 3: Commit**

```bash
git add pipeline/synapse_pull.py
git commit -m "feat: synapse pull + parquet cache layer"
```

---

### Task 5: Rewrite CLI as thin wrapper; verify output matches

**Files:**
- Modify: `pipeline/pipe_create_target.py` (full rewrite as wrapper)

**Interfaces:**
- Consumes: `compute_assumptions`, `back_solve`, `fq_label` (model); `load_targets`, `targets_for_quarter` (inputs); `load_cache`, `refresh_all` (synapse_pull).
- Produces: same terminal table as today (quarter label + total pipe create, current + 3 out; $0 when no targets — CLI convention).

- [ ] **Step 1: Capture current output for comparison**

Run: `python pipeline/pipe_create_target.py > /tmp/before.txt` (or PowerShell: `> before.txt`). Requires az login; if offline, use the cache from Task 4.

- [ ] **Step 2: Rewrite**

```python
# pipeline/pipe_create_target.py
"""CLI: total pipe-create needed, current quarter + 3 out.
Thin wrapper over pipe_create_model — all logic lives there.
Uses the parquet cache when present; pulls fresh otherwise (needs az login)."""
from pathlib import Path

import pandas as pd

from pipeline.pipe_create_model import back_solve, compute_assumptions, fq_label
from pipeline.inputs import load_targets, targets_for_quarter
from pipeline.synapse_pull import load_cache, refresh_all

ROOT = Path(__file__).parent.parent
DATA = ROOT / 'data'


def main():
    cache = load_cache(DATA)
    if cache is None:
        print('No cache found — pulling from Synapse (needs az login, ~2 min)...')
        refresh_all(DATA)
        cache = load_cache(DATA)
    print(f"Data as of: {cache['pulled_at']}")

    as_of = pd.Timestamp.today().normalize()
    assumptions = compute_assumptions(cache['fact'], cache['snap'], cache['bts'], as_of)
    targets_df = load_targets(ROOT / 'Targets.xlsx')

    this_q = pd.Timestamp.today().to_period('Q').start_time
    print()
    print(f"{'Quarter':<12}{'Total Pipe Create Needed':>28}")
    print('-' * 40)
    for i in range(4):
        q_start = this_q + pd.DateOffset(months=3 * i)
        targets = targets_for_quarter(targets_df, q_start)
        result = back_solve(assumptions, targets, quarters_ahead=i)
        total = result['Pipe_Create_Needed'].dropna().sum() if not result.empty else 0.0
        print(f"{fq_label(q_start):<12}${total:>27,.0f}")


if __name__ == '__main__':
    main()
```

Run as `python -m pipeline.pipe_create_target` (package-relative imports).

- [ ] **Step 3: Compare against captured output**

Run: `python -m pipeline.pipe_create_target`
Expected: same quarters and totals within rounding of Step 1's capture. Small deltas are expected only if the underlying data changed between runs — investigate anything > 1%. (Win-rate denominators for rolled-up territories now use the pooled sample; if that produces a legit small difference, verify it's explainable per Task 1's rollup change and note it in the commit message.)

- [ ] **Step 4: Run all tests** — `python -m pytest tests/ -v` — all PASS.

- [ ] **Step 5: Commit**

```bash
git add pipeline/pipe_create_target.py
git commit -m "refactor: CLI is now a thin wrapper over the model module"
```

---

### Task 6: Streamlit shell — data loading, freshness, refresh, scenario store

**Files:**
- Create: `app.py`
- Create: `app_lib.py`
- Test: `tests/test_app_lib.py`

**Interfaces:**
- Produces (used by every page):
  - `app_lib.get_data() -> dict | None` — cached-frame dict (st.cache_data wrapped) or None
  - `app_lib.get_base_assumptions(data) -> pd.DataFrame` — `compute_assumptions` at today, cached
  - `app_lib.apply_overrides(assumptions, overrides: dict) -> pd.DataFrame` — overrides keyed `(block, territory) -> value`; blocks: `'Win_Rate'`, `'ASP'` (scalar overrides), `'Slip_0'`, `'Waterfall_0'` (bucket-0 dict-entry overrides)
  - `app_lib.scenario_banner()` — renders the "SCENARIO — N assumptions modified" banner when `st.session_state['overrides']` is non-empty
  - `app_lib.freshness_stamps()` — renders Synapse pulled-at + Excel last-modified stamps
- Session state keys: `st.session_state['overrides']: dict[(str, str), float]`.

- [ ] **Step 1: Write failing test for the pure part (apply_overrides)**

```python
# tests/test_app_lib.py
import pandas as pd
import pytest
from app_lib import apply_overrides

def base():
    return pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.25, 'Sample_Size': 10,
        'Rolled_Up': False, 'Mix_Segment': {'Tier 1': 1.0},
        'Slip_Dist': {'0': 0.4, '1': 0.6}, 'Waterfall_Dist': {'0': 0.5, '1': 0.5},
        'ASP': 50_000.0, 'Open_Pipe': 1_000_000.0,
    }])

def test_override_win_rate():
    out = apply_overrides(base(), {('Win_Rate', 'T1'): 0.30})
    assert out.iloc[0]['Win_Rate'] == pytest.approx(0.30)

def test_override_slip_bucket_renormalizes_rest():
    out = apply_overrides(base(), {('Slip_0', 'T1'): 0.5})
    sd = out.iloc[0]['Slip_Dist']
    assert sd['0'] == pytest.approx(0.5)
    assert sum(sd.values()) == pytest.approx(1.0)   # '1' rescaled to 0.5

def test_no_override_is_identity_copy():
    b = base()
    out = apply_overrides(b, {})
    assert out.iloc[0]['Win_Rate'] == b.iloc[0]['Win_Rate']
    assert out is not b   # never mutate the base frame
```

- [ ] **Step 2: Run, verify fail** — `python -m pytest tests/test_app_lib.py -v`.

- [ ] **Step 3: Implement app_lib.py**

```python
# app_lib.py
"""Shared helpers for the Streamlit pages: cached data access, scenario
overrides, and common UI chrome. Pure logic (apply_overrides) is testable
without Streamlit."""
import copy
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from pipeline.pipe_create_model import compute_assumptions
from pipeline.synapse_pull import load_cache
from pipeline.inputs import load_targets, load_headcount

ROOT = Path(__file__).parent
DATA = ROOT / 'data'
TARGETS_XLSX = ROOT / 'Targets.xlsx'
HEADCOUNT_XLSX = ROOT / 'Headcount.xlsx'


def apply_overrides(assumptions, overrides):
    """overrides: {(block, territory): value}. Blocks 'Win_Rate' and 'ASP'
    replace the scalar. 'Slip_0' / 'Waterfall_0' set that dict's '0' bucket and
    rescale the remaining buckets so the distribution still sums to 1."""
    out = assumptions.copy(deep=True)
    for (block, territory), value in overrides.items():
        mask = out['Booking_Team_Static'] == territory
        if not mask.any():
            continue
        idx = out.index[mask][0]
        if block in ('Win_Rate', 'ASP'):
            out.loc[idx, block] = value
        elif block in ('Slip_0', 'Waterfall_0'):
            col = 'Slip_Dist' if block == 'Slip_0' else 'Waterfall_Dist'
            dist = copy.deepcopy(out.at[idx, col]) or {}
            rest = {k: v for k, v in dist.items() if k != '0'}
            rest_sum = sum(rest.values())
            scale = (1 - value) / rest_sum if rest_sum > 0 else 0
            new = {k: v * scale for k, v in rest.items()}
            new['0'] = value
            out.at[idx, col] = new
    return out


@st.cache_data(show_spinner='Loading cached data...')
def _load_cache_cached(cache_buster):
    return load_cache(DATA)


def get_data():
    meta = DATA / 'meta.json'
    buster = meta.stat().st_mtime if meta.exists() else 0
    return _load_cache_cached(buster)


@st.cache_data(show_spinner='Computing assumptions...')
def _assumptions_cached(pulled_at, as_of):
    cache = load_cache(DATA)
    return compute_assumptions(cache['fact'], cache['snap'], cache['bts'], as_of)


def get_base_assumptions(data):
    as_of = pd.Timestamp.today().normalize()
    return _assumptions_cached(data['pulled_at'], as_of)


def get_targets_df():
    return load_targets(TARGETS_XLSX) if TARGETS_XLSX.exists() else None


def get_headcount_df():
    return load_headcount(HEADCOUNT_XLSX) if HEADCOUNT_XLSX.exists() else None


def overrides():
    return st.session_state.setdefault('overrides', {})


def scenario_banner():
    n = len(overrides())
    if n:
        st.warning(f'SCENARIO — {n} assumption(s) modified from base. '
                   'Reset on the Assumptions page.', icon='⚠️')


def freshness_stamps(data):
    cols = st.columns(3)
    cols[0].caption(f"Synapse data: {data['pulled_at'][:16]} UTC")
    for c, p, label in ((cols[1], TARGETS_XLSX, 'Targets.xlsx'),
                       (cols[2], HEADCOUNT_XLSX, 'Headcount.xlsx')):
        if p.exists():
            m = datetime.fromtimestamp(p.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
            c.caption(f'{label}: modified {m}')
        else:
            c.caption(f'{label}: ⚠ missing')
```

- [ ] **Step 4: Implement app.py**

```python
# app.py
"""Pipe Create Targets — entry page. Run: streamlit run app.py"""
import streamlit as st

import app_lib
from pipeline.synapse_pull import refresh_all

st.set_page_config(page_title='Pipe Create Targets', layout='wide')
st.title('Pipe Create Target Model')

data = app_lib.get_data()

if data is None:
    st.info('No data cached yet. Refresh from Synapse to get started '
            '(requires az login + VPN, ~2 minutes).')
else:
    app_lib.freshness_stamps(data)
    app_lib.scenario_banner()
    st.markdown(
        '- **Assumptions** — every rate the model uses, with provenance and scenario controls\n'
        '- **Forward Targets** — pipe-create needed, current quarter + 3 out\n'
        '- **Back-Test** — replay closed quarters vs actuals\n'
        '- **Productivity** — per-rep feasibility vs headcount')

if st.button('Refresh from Synapse'):
    try:
        with st.spinner('Pulling from Synapse (~2 min)...'):
            refresh_all(app_lib.DATA)
        st.cache_data.clear()
        st.rerun()
    except Exception as e:   # keep serving the old cache on failure
        st.error(f'Refresh failed — still showing previous data. Error: {e}')
```

- [ ] **Step 5: Run tests + boot check**

Run: `python -m pytest tests/test_app_lib.py -v` — PASS.
Run: `streamlit run app.py` — page loads; with Task 4's cache present it shows stamps, else the guided empty state.

- [ ] **Step 6: Commit**

```bash
git add app.py app_lib.py tests/test_app_lib.py
git commit -m "feat: streamlit shell — cache loading, refresh, scenario store"
```

---

### Task 7: Assumptions page

**Files:**
- Create: `pages/1_Assumptions.py`

**Interfaces:**
- Consumes: `app_lib.get_data/get_base_assumptions/apply_overrides/overrides/scenario_banner`.

- [ ] **Step 1: Implement**

```python
# pages/1_Assumptions.py
"""One card per assumption block: values, provenance (window, sample size,
rollup badge), and scenario override controls."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.pipe_create_model import TRAILING_QUARTERS_DEFAULT

st.set_page_config(page_title='Assumptions', layout='wide')
st.title('Assumptions')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()

app_lib.freshness_stamps(data)
app_lib.scenario_banner()
base = app_lib.get_base_assumptions(data)
ovr = app_lib.overrides()

st.caption(f'All rates: trailing {TRAILING_QUARTERS_DEFAULT} quarters ending today. '
           '"Rolled up" = territory sample below floor; rate borrowed from Region/Geo.')

if ovr and st.button('Reset all overrides to base'):
    ovr.clear()
    st.rerun()

# --- Win Rate ---
st.subheader('Win Rate')
wr = base[['Booking_Team_Static', 'Win_Rate', 'Sample_Size', 'Rolled_Up']].copy()
st.dataframe(wr.style.format({'Win_Rate': '{:.1%}'}), use_container_width=True)
with st.expander('Override a territory win rate'):
    terr = st.selectbox('Territory', base['Booking_Team_Static'], key='wr_terr')
    cur = float(base.loc[base['Booking_Team_Static'] == terr, 'Win_Rate'].iloc[0])
    val = st.slider('Win rate', 0.0, 1.0, ovr.get(('Win_Rate', terr), cur), 0.01, key='wr_val')
    if st.button('Apply', key='wr_apply'):
        ovr[('Win_Rate', terr)] = val
        st.rerun()

# --- Slip ---
st.subheader('Slip (created pipe → resolution quarter)')
slip_rows = [{'Territory': r['Booking_Team_Static'],
              **{f'Q+{k}': v for k, v in sorted((r['Slip_Dist'] or {}).items())}}
             for _, r in base.iterrows() if isinstance(r['Slip_Dist'], dict)]
st.dataframe(pd.DataFrame(slip_rows), use_container_width=True)
with st.expander('Override a territory in-quarter slip (Q+0 bucket)'):
    terr = st.selectbox('Territory', base['Booking_Team_Static'], key='slip_terr')
    row = base.loc[base['Booking_Team_Static'] == terr].iloc[0]
    cur = (row['Slip_Dist'] or {}).get('0', 0.0) if isinstance(row['Slip_Dist'], dict) else 0.0
    val = st.slider('In-quarter %', 0.0, 1.0, ovr.get(('Slip_0', terr), cur), 0.01, key='slip_val')
    if st.button('Apply', key='slip_apply'):
        ovr[('Slip_0', terr)] = val
        st.rerun()

# --- Waterfall ---
st.subheader('Waterfall (deal-cycle length of resolved deals)')
wf_rows = [{'Territory': r['Booking_Team_Static'],
            **{f'Q+{k}': v for k, v in sorted((r['Waterfall_Dist'] or {}).items())}}
           for _, r in base.iterrows() if isinstance(r['Waterfall_Dist'], dict)]
st.dataframe(pd.DataFrame(wf_rows), use_container_width=True)

# --- Mix ---
st.subheader('Mix Split ($-weighted, by Segment)')
mix_rows = [{'Territory': r['Booking_Team_Static'],
             **(r['Mix_Segment'] if isinstance(r['Mix_Segment'], dict) else {})}
            for _, r in base.iterrows()]
st.dataframe(pd.DataFrame(mix_rows), use_container_width=True)

# --- ASP ---
st.subheader('ASP (trailing avg deal size)')
st.dataframe(base[['Booking_Team_Static', 'ASP']]
             .style.format({'ASP': '${:,.0f}'}), use_container_width=True)
with st.expander('Override a territory ASP'):
    terr = st.selectbox('Territory', base['Booking_Team_Static'], key='asp_terr')
    cur = float(base.loc[base['Booking_Team_Static'] == terr, 'ASP'].iloc[0] or 0)
    val = st.number_input('ASP ($)', min_value=0.0, value=ovr.get(('ASP', terr), cur),
                          step=1000.0, key='asp_val')
    if st.button('Apply', key='asp_apply'):
        ovr[('ASP', terr)] = val
        st.rerun()

if ovr:
    st.subheader('Active overrides')
    st.table(pd.DataFrame([{'Block': b, 'Territory': t, 'Value': v}
                           for (b, t), v in ovr.items()]))
```

- [ ] **Step 2: Boot check** — `streamlit run app.py`, open Assumptions page: five blocks render; apply a win-rate override; banner appears on the home page too; reset clears it.

- [ ] **Step 3: Commit**

```bash
git add pages/1_Assumptions.py
git commit -m "feat: assumptions page with provenance and scenario overrides"
```

---

### Task 8: Forward Targets page

**Files:**
- Create: `pages/2_Forward_Targets.py`

**Interfaces:**
- Consumes: `back_solve`, `fq_label`, `targets_for_quarter`, app_lib helpers, `bts` frame for Geo/Region rollup.

- [ ] **Step 1: Implement**

```python
# pages/2_Forward_Targets.py
"""Pipe-create needed, current quarter + 3 out, expandable Geo -> Region ->
Territory. Missing targets show '—', never $0 (UI rule — the CLI keeps $0)."""
import io

import pandas as pd
import streamlit as st

import app_lib
from pipeline.inputs import targets_for_quarter
from pipeline.pipe_create_model import back_solve, fq_label

st.set_page_config(page_title='Forward Targets', layout='wide')
st.title('Forward Targets')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

targets_df = app_lib.get_targets_df()
if targets_df is None:
    st.error('Targets.xlsx not found at the repo root. Expected columns: '
             'Geo, Territory, Product, then monthly date columns.')
    st.stop()

assumptions = app_lib.apply_overrides(app_lib.get_base_assumptions(data),
                                      app_lib.overrides())
bts = data['bts']
geo_map = bts.set_index('Bookings_Team_Static')[['BTS_Geo', 'BTS_Region']]

this_q = pd.Timestamp.today().to_period('Q').start_time
export_frames = []

for i in range(4):
    q_start = this_q + pd.DateOffset(months=3 * i)
    label = fq_label(q_start)
    targets = targets_for_quarter(targets_df, q_start)
    st.subheader(label)
    if not targets:
        st.markdown('**—** _No targets loaded for this quarter '
                    '(Targets.xlsx does not cover it). Not zero — unknown._')
        continue
    res = back_solve(assumptions, targets, quarters_ahead=i)
    res = res.merge(geo_map, left_on='Territory', right_index=True, how='left')
    res[['BTS_Geo', 'BTS_Region']] = res[['BTS_Geo', 'BTS_Region']].fillna('Unassigned')

    total = res['Pipe_Create_Needed'].dropna().sum()
    opps = res['Implied_Opp_Count'].dropna().sum()
    c1, c2, c3 = st.columns(3)
    c1.metric('Total Pipe Create Needed', f'${total:,.0f}')
    c2.metric('Implied Opp Count', f'{opps:,.0f}')
    c3.metric('Territories with targets', len(res))

    for geo, geo_df in res.groupby('BTS_Geo'):
        with st.expander(f"{geo} — ${geo_df['Pipe_Create_Needed'].dropna().sum():,.0f}"):
            show = geo_df[['BTS_Region', 'Territory', 'Bookings_Target',
                           'Expected_Bookings_From_Open_Pipe', 'Bookings_Gap',
                           'Pipe_Create_Needed', 'Implied_Opp_Count']]
            st.dataframe(show.style.format({
                'Bookings_Target': '${:,.0f}',
                'Expected_Bookings_From_Open_Pipe': '${:,.0f}',
                'Bookings_Gap': '${:,.0f}',
                'Pipe_Create_Needed': '${:,.0f}',
                'Implied_Opp_Count': '{:,.0f}',
            }, na_rep='—'), use_container_width=True)
    export_frames.append(res.assign(Quarter=label))

if export_frames:
    buf = io.BytesIO()
    pd.concat(export_frames).to_excel(buf, index=False)
    st.download_button('Download all quarters (xlsx)', buf.getvalue(),
                       file_name='pipe_create_targets.xlsx')
```

- [ ] **Step 2: Boot check** — quarters with targets show metrics + expandable geo tables; 2027 quarters show the "—" note; download produces a valid xlsx; applying an override on the Assumptions page changes the numbers here and shows the banner.

- [ ] **Step 3: Commit**

```bash
git add pages/2_Forward_Targets.py
git commit -m "feat: forward targets page with rollup, export, missing-target handling"
```

---

### Task 9: Back-test engine

**Files:**
- Create: `pipeline/backtest.py`
- Test: `tests/test_backtest.py`

**Interfaces:**
- Consumes: model functions (Task 1-2 signatures).
- Produces:
  - `day1_open_pipe(snap_df, q_start) -> pd.Series` — index Bookings_Team_static, $ open pipe standing at quarter start (latest snapshot per opp at or before day 1, buffer-aware, still-open = CloseDate >= q_start)
  - `quarter_actuals(snap_df, q_start) -> pd.DataFrame` — per territory: `Actual_Created_$`, `Actual_Created_Count`, `Actual_Bookings_From_Creates_$` (creates that resolved in-quarter won... see note), `In_Quarter_Conversion` (share of created $ that closed in-quarter), `Actual_Needed_Pipe` (= actual bookings ÷ in-quarter conversion; NaN if conversion is 0)
  - `replay_quarter(q_start, fact_df, snap_df, bts_df, targets: dict) -> dict` with keys `'assumptions'` (as-of day-1 frame), `'prediction'` (back_solve result), `'actuals'` (quarter_actuals frame), `'decomposition'` (DataFrame: per territory, error attributed per block)
- **Definition note (from spec):** the snapshot table has no reliable per-opp outcome column in our cached slice, so "closed won in-quarter" is approximated as: cohort opp whose final CloseDate falls in-quarter AND which stops appearing in the feed by quarter-end with Total_NACV > 0. If this proves noisy against known actuals, extend the snap pull with `Stage_Pipe_Category` and use `Won` explicitly — that column exists in the source table (`tables/opp-daily-snapshot.md`). Implement WITH `Stage_Pipe_Category` from the start: add it to `SNAP_SQL_TEMPLATE` in Task 4 (one-line change, re-pull once) — the approximation above is the fallback only if the re-pull is impractical when this task runs.

- [ ] **Step 1: Add `Stage_Pipe_Category` to the snapshot pull**

In `pipeline/synapse_pull.py`, add `snap.Stage_Pipe_Category,` to `SNAP_SQL_TEMPLATE`'s SELECT list. Re-run the refresh (manual, ~2 min) so the cache carries it. Update the snap contract note in Task 4's docstring.

- [ ] **Step 2: Write failing tests**

```python
# tests/test_backtest.py
import pandas as pd
import pytest
from pipeline.backtest import day1_open_pipe, quarter_actuals, replay_quarter

def make_snap(rows):
    df = pd.DataFrame(rows, columns=[
        'Opp_Id', 'snapshot_date', 'Bookings_Team_static', 'CloseDate',
        'Total_NACV', 'Stage_Pipe_Category'])
    df['snapshot_date'] = pd.to_datetime(df['snapshot_date'])
    df['CloseDate'] = pd.to_datetime(df['CloseDate'])
    return df

Q1 = '2026-01-01'

def test_day1_open_pipe_uses_latest_pre_quarter_state():
    rows = [
        # o1: open standing at day 1 (last pre-Q snapshot open, closes in Q1)
        ('o1', '2025-12-30', 'T1', '2026-02-15', 100.0, 'Pipe'),
        # o2: already won before Q1 — not open pipe
        ('o2', '2025-12-30', 'T1', '2025-12-20', 200.0, 'Won'),
        # o3: first appears IN Q1 — not standing at day 1
        ('o3', '2026-01-10', 'T1', '2026-03-01', 300.0, 'Pipe'),
    ]
    pipe = day1_open_pipe(make_snap(rows), Q1)
    assert pipe.loc['T1'] == pytest.approx(100.0)

def test_quarter_actuals_created_and_conversion():
    rows = [
        # o3 created in Q1 (first seen 2026-01-10), won in Q1
        ('o3', '2026-01-10', 'T1', '2026-03-01', 300.0, 'Pipe'),
        ('o3', '2026-03-02', 'T1', '2026-03-01', 300.0, 'Won'),
        # o4 created in Q1, still open at quarter end (slips)
        ('o4', '2026-01-15', 'T1', '2026-05-01', 100.0, 'Pipe'),
        ('o4', '2026-03-30', 'T1', '2026-05-01', 100.0, 'Pipe'),
        # o5 pre-existing (first seen before Q1) — not a Q1 create
        ('o5', '2025-12-01', 'T1', '2026-02-01', 500.0, 'Pipe'),
    ]
    act = quarter_actuals(make_snap(rows), Q1).loc['T1']
    assert act['Actual_Created_$'] == pytest.approx(400.0)     # o3 + o4
    assert act['Actual_Created_Count'] == 2
    assert act['Actual_Bookings_From_Creates_$'] == pytest.approx(300.0)  # o3 won in-Q
    assert act['In_Quarter_Conversion'] == pytest.approx(300.0 / 400.0)

def test_actual_needed_pipe_definition():
    rows = [('o3', '2026-01-10', 'T1', '2026-03-01', 300.0, 'Pipe'),
            ('o3', '2026-03-02', 'T1', '2026-03-01', 300.0, 'Won'),
            ('o4', '2026-01-15', 'T1', '2026-05-01', 100.0, 'Pipe')]
    act = quarter_actuals(make_snap(rows), Q1).loc['T1']
    # needed = actual bookings from creates / conversion = 300 / 0.75 = 400
    assert act['Actual_Needed_Pipe'] == pytest.approx(400.0)
```

- [ ] **Step 3: Run, verify fail** — ImportError.

- [ ] **Step 4: Implement**

```python
# pipeline/backtest.py
"""Replay engine: rebuild the world as of day 1 of a closed quarter and compare
the model's back-solve against what actually happened. No look-ahead: every
assumption is computed with as_of = day before quarter start."""
import pandas as pd

from pipeline.pipe_create_model import (
    back_solve, compute_assumptions, to_quarter, quarters_out,
)

PRE_QUARTER_BUFFER_DAYS = 14


def _q_end(q_start):
    return pd.Timestamp(q_start) + pd.DateOffset(months=3) - pd.Timedelta(days=1)


def day1_open_pipe(snap_df, q_start):
    """Open pipe standing at quarter start: each opp's LATEST snapshot at or
    before day 1 (never GETDATE-style exact-date matching — weekends/ETL gaps),
    kept if that state is open ('Pipe')."""
    q_start = pd.Timestamp(q_start)
    pre = snap_df[snap_df['snapshot_date'] < q_start]
    latest = pre.sort_values('snapshot_date').groupby('Opp_Id').last()
    standing = latest[latest['Stage_Pipe_Category'] == 'Pipe']
    return (standing.groupby('Bookings_Team_static')['Total_NACV'].sum()
            .rename('Open_Pipe'))


def quarter_actuals(snap_df, q_start):
    """Per-territory actuals for the quarter: pipe created (first-seen in-quarter,
    buffer-aware), bookings from those creates that WON in-quarter, in-quarter
    conversion, and the implied 'pipe actually needed'."""
    q_start = pd.Timestamp(q_start)
    q_end = _q_end(q_start)

    # First-seen over the FULL frame (buffer included), THEN filter to in-quarter —
    # filtering first resurrects buffer opps as day-1 creates.
    first = (snap_df.sort_values('snapshot_date').groupby('Opp_Id').first()
             [['snapshot_date', 'Bookings_Team_static', 'Total_NACV']]
             .rename(columns={'snapshot_date': 'first_seen'}))
    creates = first[(first['first_seen'] >= q_start) & (first['first_seen'] <= q_end)]

    in_q = snap_df[(snap_df['snapshot_date'] >= q_start)
                   & (snap_df['snapshot_date'] <= q_end)]
    won_in_q = set(in_q.loc[in_q['Stage_Pipe_Category'] == 'Won', 'Opp_Id'])

    creates = creates.assign(Won_In_Q=creates.index.isin(won_in_q))
    g = creates.groupby('Bookings_Team_static')
    out = pd.DataFrame({
        'Actual_Created_$': g['Total_NACV'].sum(),
        'Actual_Created_Count': g.size(),
        'Actual_Bookings_From_Creates_$':
            creates[creates['Won_In_Q']].groupby('Bookings_Team_static')['Total_NACV'].sum(),
    }).fillna(0)
    out['In_Quarter_Conversion'] = (
        out['Actual_Bookings_From_Creates_$'] / out['Actual_Created_$']).where(
        out['Actual_Created_$'] > 0)
    out['Actual_Needed_Pipe'] = (
        out['Actual_Bookings_From_Creates_$'] / out['In_Quarter_Conversion']).where(
        out['In_Quarter_Conversion'] > 0)
    return out


def _decompose(prediction, assumptions, actuals, targets):
    """Attribute prediction error per block: re-run back_solve swapping in the
    ACTUAL in-quarter conversion for the modeled slip['0']*win_rate denominator,
    and attribute the movement. Simple one-swap attribution — good enough to say
    'the miss is mostly conversion, not mix'."""
    swapped = assumptions.copy(deep=True)
    for idx, row in swapped.iterrows():
        t = row['Booking_Team_Static']
        if t in actuals.index and pd.notna(actuals.loc[t, 'In_Quarter_Conversion']):
            conv = actuals.loc[t, 'In_Quarter_Conversion']
            wr = row['Win_Rate'] if row['Win_Rate'] > 0 else 1
            sd = dict(row['Slip_Dist'] or {})
            sd['0'] = conv / wr   # so slip['0'] * win_rate == actual conversion
            swapped.at[idx, 'Slip_Dist'] = sd
    repred = back_solve(swapped, targets, quarters_ahead=0)
    merged = (prediction.set_index('Territory')[['Pipe_Create_Needed']]
              .rename(columns={'Pipe_Create_Needed': 'Model'})
              .join(repred.set_index('Territory')[['Pipe_Create_Needed']]
                    .rename(columns={'Pipe_Create_Needed': 'With_Actual_Conversion'}))
              .join(actuals[['Actual_Needed_Pipe']]))
    merged['Conversion_Error'] = merged['With_Actual_Conversion'] - merged['Model']
    merged['Residual_Error'] = (merged['Actual_Needed_Pipe']
                                - merged['With_Actual_Conversion'])
    return merged.reset_index()


def replay_quarter(q_start, fact_df, snap_df, bts_df, targets):
    q_start = pd.Timestamp(q_start)
    as_of = q_start - pd.Timedelta(days=1)
    open_pipe = day1_open_pipe(snap_df, q_start)
    assumptions = compute_assumptions(fact_df, snap_df, bts_df, as_of,
                                      open_pipe=open_pipe)
    prediction = back_solve(assumptions, targets, quarters_ahead=0)
    actuals = quarter_actuals(snap_df, q_start)
    decomposition = (_decompose(prediction, assumptions, actuals, targets)
                     if targets else pd.DataFrame())
    return {'assumptions': assumptions, 'prediction': prediction,
            'actuals': actuals, 'decomposition': decomposition}
```

- [ ] **Step 5: Run tests** — `python -m pytest tests/test_backtest.py tests/test_model.py -v` — PASS.

- [ ] **Step 6: Commit**

```bash
git add pipeline/backtest.py pipeline/synapse_pull.py tests/test_backtest.py
git commit -m "feat: back-test replay engine with no-look-ahead and error decomposition"
```

---

### Task 10: Back-Test page

**Files:**
- Create: `pages/3_Back_Test.py`

**Interfaces:**
- Consumes: `replay_quarter`, `quarter_actuals` (Task 9), app_lib helpers, `targets_for_quarter`.

- [ ] **Step 1: Implement**

```python
# pages/3_Back_Test.py
"""Replay a closed quarter as of its day 1 and compare vs actuals.
Quarters without Targets.xlsx coverage show prediction-vs-actual bookings only,
with an explicit note (no fake zeros)."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.backtest import replay_quarter
from pipeline.inputs import targets_for_quarter
from pipeline.pipe_create_model import fq_label

st.set_page_config(page_title='Back-Test', layout='wide')
st.title('Back-Test — Model vs Actual')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
app_lib.freshness_stamps(data)

snap = data['snap']
this_q = pd.Timestamp.today().to_period('Q').start_time
earliest = snap['snapshot_date'].min() + pd.DateOffset(months=3)  # need pre-Q history
q_starts = []
q = earliest.to_period('Q').start_time + pd.DateOffset(months=3)
while q + pd.DateOffset(months=3) <= this_q:   # closed quarters only
    q_starts.append(q)
    q = q + pd.DateOffset(months=3)

if not q_starts:
    st.info('Not enough snapshot history to back-test any closed quarter yet.')
    st.stop()

label_map = {fq_label(q): q for q in q_starts}
choice = st.selectbox('Quarter to replay', list(label_map))
q_start = label_map[choice]

targets_df = app_lib.get_targets_df()
targets = targets_for_quarter(targets_df, q_start) if targets_df is not None else {}

with st.spinner(f'Replaying {choice} as of day 1...'):
    result = replay_quarter(q_start, data['fact'], snap, data['bts'], targets)

act = result['actuals']
pred = result['prediction']

st.subheader('Actuals')
st.dataframe(act.style.format({
    'Actual_Created_$': '${:,.0f}', 'Actual_Bookings_From_Creates_$': '${:,.0f}',
    'In_Quarter_Conversion': '{:.1%}', 'Actual_Needed_Pipe': '${:,.0f}',
}, na_rep='—'), use_container_width=True)

if targets:
    st.subheader('Model prediction (day-1 replay) vs actual')
    comp = (pred.set_index('Territory')[['Pipe_Create_Needed']]
            .rename(columns={'Pipe_Create_Needed': 'Model_Predicted_Needed'})
            .join(act[['Actual_Created_$', 'Actual_Needed_Pipe']], how='outer'))
    comp['Miss_%'] = ((comp['Model_Predicted_Needed'] - comp['Actual_Needed_Pipe'])
                      / comp['Actual_Needed_Pipe'])
    st.dataframe(comp.style.format({
        'Model_Predicted_Needed': '${:,.0f}', 'Actual_Created_$': '${:,.0f}',
        'Actual_Needed_Pipe': '${:,.0f}', 'Miss_%': '{:+.0%}',
    }, na_rep='—'), use_container_width=True)

    st.subheader('Error decomposition')
    st.caption('Conversion_Error: how much of the miss disappears when the model '
               'uses the ACTUAL in-quarter conversion. Residual_Error: what remains '
               '(mix/target-shape effects). Large conversion error = the slip/win-rate '
               'blocks are the noisy ones — the evidence for/against upgrading a block.')
    dec = result['decomposition']
    if not dec.empty:
        st.dataframe(dec.set_index('Territory').style.format('${:,.0f}', na_rep='—'),
                     use_container_width=True)
else:
    st.info(f'Targets.xlsx does not cover {choice} — showing actuals and replayed '
            'assumptions only; target/gap framing unavailable (not zero — unknown).')

with st.expander('Replayed assumptions (as of day 1 — no look-ahead)'):
    st.dataframe(result['assumptions'][
        ['Booking_Team_Static', 'Win_Rate', 'Sample_Size', 'Rolled_Up', 'ASP', 'Open_Pipe']
    ].style.format({'Win_Rate': '{:.1%}', 'ASP': '${:,.0f}', 'Open_Pipe': '${:,.0f}'},
                   na_rep='—'), use_container_width=True)
```

- [ ] **Step 2: Boot check** — pick Q1'26 and Q2'26: actuals table populates; with targets present the comparison + decomposition render; a pre-2026 quarter (if in range) shows the no-targets note.

- [ ] **Step 3: Commit**

```bash
git add pages/3_Back_Test.py
git commit -m "feat: back-test page — replay vs actuals with error decomposition"
```

---

### Task 11: Productivity page + accuracy trend + smoke test

**Files:**
- Create: `pages/4_Productivity.py`
- Modify: `pages/3_Back_Test.py` (append accuracy-trend section)
- Test: `tests/test_smoke_app.py`

**Interfaces:**
- Consumes: everything prior; `load_headcount` quarter columns like `"Q3'26"`.

- [ ] **Step 1: Implement Productivity page**

```python
# pages/4_Productivity.py
"""Pipe-create ask per rep vs each territory's historical per-rep production.
Flags asks above the territory's historical max."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.inputs import targets_for_quarter
from pipeline.pipe_create_model import back_solve, fq_label, to_quarter

st.set_page_config(page_title='Productivity', layout='wide')
st.title('Productivity — Is the ask achievable?')

data = app_lib.get_data()
hc = app_lib.get_headcount_df()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
if hc is None:
    st.error('Headcount.xlsx not found at repo root. Expected columns: '
             "Geo, Region, Territory, then quarter columns like \"Q3'26\".")
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

assumptions = app_lib.apply_overrides(app_lib.get_base_assumptions(data),
                                      app_lib.overrides())
targets_df = app_lib.get_targets_df()

# Historical per-rep creates: quarterly created $ per territory / that quarter's headcount.
fact = data['fact']
hist = fact.assign(Create_Q=fact['Create_Date'].apply(to_quarter))
hist_q = (hist.groupby(['Booking_Team_Static', 'Create_Q'])['Product_NACV']
          .sum().rename('Created_$').reset_index())

def hc_label(create_q):        # '2026Q3' -> "Q3'26"
    return f"Q{create_q[5]}'{create_q[2:4]}"

hc_long = hc.melt(id_vars=['Geo', 'Region', 'Territory'],
                  var_name='HC_Q', value_name='Reps')
hist_q['HC_Q'] = hist_q['Create_Q'].map(hc_label)
hist_q = hist_q.merge(hc_long[['Territory', 'HC_Q', 'Reps']],
                      left_on=['Booking_Team_Static', 'HC_Q'],
                      right_on=['Territory', 'HC_Q'], how='inner')
hist_q['Per_Rep_$'] = hist_q['Created_$'] / hist_q['Reps'].replace(0, pd.NA)
hist_max = hist_q.groupby('Booking_Team_Static')['Per_Rep_$'].max().rename('Hist_Max_Per_Rep')

this_q = pd.Timestamp.today().to_period('Q').start_time
for i in range(4):
    q_start = this_q + pd.DateOffset(months=3 * i)
    label = fq_label(q_start)
    st.subheader(label)
    targets = (targets_for_quarter(targets_df, q_start)
               if targets_df is not None else {})
    if not targets:
        st.markdown('**—** _No targets for this quarter._')
        continue
    res = back_solve(assumptions, targets, quarters_ahead=i)
    hc_q_label = f"Q{(q_start.month - 1) // 3 + 1}'{q_start.year % 100}"
    reps = (hc_long[hc_long['HC_Q'] == hc_q_label]
            .set_index('Territory')['Reps'])
    view = (res.set_index('Territory')[['Pipe_Create_Needed']]
            .join(reps).join(hist_max))
    view['Ask_Per_Rep'] = view['Pipe_Create_Needed'] / view['Reps'].replace(0, pd.NA)
    view['Exceeds_Hist_Max'] = view['Ask_Per_Rep'] > view['Hist_Max_Per_Rep']
    st.dataframe(view.style.format({
        'Pipe_Create_Needed': '${:,.0f}', 'Reps': '{:,.1f}',
        'Hist_Max_Per_Rep': '${:,.0f}', 'Ask_Per_Rep': '${:,.0f}',
    }, na_rep='—').apply(
        lambda r: ['background-color: #ffcccc' if r.get('Exceeds_Hist_Max') else ''] * len(r),
        axis=1), use_container_width=True)
    n_flag = int(view['Exceeds_Hist_Max'].fillna(False).sum())
    if n_flag:
        st.caption(f'⚠ {n_flag} territories asked to exceed their historical '
                   'max per-rep pipe production.')
```

- [ ] **Step 2: Append accuracy trend to Back-Test page**

```python
# append to pages/3_Back_Test.py
st.subheader('Accuracy trend — all back-testable quarters')
if st.button('Compute trend (replays every quarter — may take a minute)'):
    rows = []
    for q in q_starts:
        t = targets_for_quarter(targets_df, q) if targets_df is not None else {}
        if not t:
            continue
        r = replay_quarter(q, data['fact'], snap, data['bts'], t)
        pred_total = r['prediction']['Pipe_Create_Needed'].dropna().sum()
        act_total = r['actuals']['Actual_Needed_Pipe'].dropna().sum()
        if act_total:
            rows.append({'Quarter': fq_label(q), 'Model': pred_total,
                         'Actual': act_total,
                         'Miss_%': (pred_total - act_total) / act_total})
    if rows:
        trend = pd.DataFrame(rows).set_index('Quarter')
        st.bar_chart(trend['Miss_%'])
        st.dataframe(trend.style.format(
            {'Model': '${:,.0f}', 'Actual': '${:,.0f}', 'Miss_%': '{:+.0%}'}),
            use_container_width=True)
    else:
        st.info('No quarters have both snapshot history and target coverage.')
```

- [ ] **Step 3: Smoke test**

```python
# tests/test_smoke_app.py
"""App boots against a synthetic cache without error (streamlit AppTest)."""
import json
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest


@pytest.fixture
def synthetic_cache(tmp_path, monkeypatch):
    fact = pd.DataFrame({
        'Opportunity_id': ['o1'], 'Booking_Team_Static': ['T1'],
        'StageName': ['Closed Won'], 'Segment': ['Tier 1'],
        'Source': ['Sales Sourced'], 'Product_NACV': [100.0],
        'Create_Date': [pd.Timestamp('2026-01-10')],
        'Close_Date': [pd.Timestamp('2026-02-10')]})
    snap = pd.DataFrame({
        'Opp_Id': ['o1'], 'snapshot_date': [pd.Timestamp('2026-01-10')],
        'Bookings_Team_static': ['T1'], 'CloseDate': [pd.Timestamp('2026-02-10')],
        'Total_NACV': [100.0], 'Stage_Pipe_Category': ['Pipe']})
    bts = pd.DataFrame({'Bookings_Team_Static': ['T1'], 'BTS_Region': ['R1'],
                        'BTS_Geo': ['AMS'], 'BTS_Territory': ['T1']})
    fact.to_parquet(tmp_path / 'fact.parquet', index=False)
    snap.to_parquet(tmp_path / 'snapshots.parquet', index=False)
    bts.to_parquet(tmp_path / 'territory_map.parquet', index=False)
    (tmp_path / 'meta.json').write_text(json.dumps({'pulled_at': '2026-08-07T00:00:00'}))
    import app_lib
    monkeypatch.setattr(app_lib, 'DATA', tmp_path)
    return tmp_path


def test_home_page_boots(synthetic_cache):
    at = AppTest.from_file('app.py').run(timeout=30)
    assert not at.exception
```

- [ ] **Step 4: Run everything**

Run: `python -m pytest tests/ -v` — all PASS.
Run: `streamlit run app.py` — walk all four pages against the real cache; apply an override; verify the banner shows on every page.

- [ ] **Step 5: Commit**

```bash
git add pages/4_Productivity.py pages/3_Back_Test.py tests/test_smoke_app.py
git commit -m "feat: productivity page, accuracy trend, app smoke test"
```

---

## Self-Review Notes

- **Spec coverage:** Assumptions/Forward/Back-Test/Productivity pages → Tasks 7/8/10/11; pure-model refactor → 1-2; cache layer + explicit refresh + failure banner → 4/6; no-look-ahead + buffer rules → Tasks 2/9 tests; error decomposition → Task 9; scenario overrides + banner → 6/7; exports → 8; "—" never $0 in UI → 8/10/11; freshness stamps → 6; hosting path needs no task (architecture property).
- **Type consistency:** `compute_assumptions` output columns match what `back_solve`, `apply_overrides`, and all pages consume; snap contract updated once (Task 9 Step 1) and used by backtest tests.
- **Known deltas from current code:** win-rate rollup now uses pooled region counts (more correct than the old averaged-rate borrow — flagged in Task 5's comparison step); CLI moves to `python -m pipeline.pipe_create_target`.
