"""Pipe-create model as pure functions: (dataframes, parameters) -> outputs.

No connections, printing, or file I/O here. Design:
gtm-context/gtm/context/models/pipe-create-target-design.md.
Every rate is a flat historical rate over a trailing window ending at `as_of`;
no input row dated after `as_of` may influence any output (back-test rule).
"""
import copy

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
    # Buckets are exactly '0'/'1'/'2'/'3+', never negative. A deal resolved at-or-before
    # its cohort quarter (common for opps entering the feed already closed) counts as '0'.
    ay, aq = int(q_a[:4]), int(q_a[5])
    by, bq = int(q_b[:4]), int(q_b[5])
    diff = (by - ay) * 4 + (bq - aq)
    if diff < 0:
        return '0'
    return str(diff) if diff < 3 else '3+'


def to_quarter_col(dates):
    """Vectorized to_quarter for a whole date column — per-row .apply(to_quarter)
    was a measured hotspot on the 70K+-row frames."""
    dates = pd.to_datetime(dates)
    # Int64 (not plain int) so a stray NaT can't flip year/quarter to floats
    # and turn every label into '2026.0Q1.0'.
    return (dates.dt.year.astype('Int64').astype(str) + 'Q'
            + dates.dt.quarter.astype('Int64').astype(str))


def quarters_out_col(q_a, q_b):
    """Vectorized quarters_out over two label columns; same '0'/'1'/'2'/'3+'
    bucketing (negative diffs count as '0')."""
    diff = ((q_b.str[:4].astype(int) - q_a.str[:4].astype(int)) * 4
            + (q_b.str[5].astype(int) - q_a.str[5].astype(int)))
    clipped = diff.clip(lower=0)
    return clipped.astype(str).mask(clipped >= 3, '3+')


def first_snapshot_per_opp(snap_df):
    """First snapshot row per opp, indexed by Opp_Id. Skips the expensive
    32M-row sort when the frame is already snapshot_date-sorted (load_cache
    guarantees this); test fixtures and ad-hoc frames still get sorted."""
    if not snap_df['snapshot_date'].is_monotonic_increasing:
        snap_df = snap_df.sort_values('snapshot_date')
    return snap_df.drop_duplicates(subset='Opp_Id', keep='first').set_index('Opp_Id')


def last_snapshot_per_opp(snap_df):
    """Last snapshot row per opp, indexed by Opp_Id. Same sorted-input contract
    as first_snapshot_per_opp."""
    if not snap_df['snapshot_date'].is_monotonic_increasing:
        snap_df = snap_df.sort_values('snapshot_date')
    return snap_df.drop_duplicates(subset='Opp_Id', keep='last').set_index('Opp_Id')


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
    """Compute historical win rates over trailing window, with sample-floor rollup.

    Sample_Size is always the territory's OWN decided count, even when Rolled_Up —
    the rate's actual backing sample is the Region/Geo pool; Rolled_Up=True flags that
    the rate was borrowed and tells a stakeholder why the territory's own rate is not
    directly used.
    """
    df = _window(fact_df, as_of, trailing_quarters)
    # Decided = won or lost only (deferred is pushed out, not decided), and the
    # decision itself must be knowable at as_of — a deal closing later leaks the future.
    df = df[df['StageName'].isin(DECIDED_STAGES)]
    df = df[df['Close_Date'] <= pd.Timestamp(as_of)]
    df = df.drop_duplicates(subset='Opportunity_id')
    df = df.assign(Is_Won=df['StageName'].isin(WON_STAGES))
    # In-Q = created and closed in the same quarter (mostly deals logged near
    # signing — they win ~3x more often than pipe carried across quarters, so
    # the blended rate alone is misleading; workbook splits the same way).
    df = df.assign(Is_InQ=(to_quarter_col(df['Create_Date'])
                           == to_quarter_col(df['Close_Date'])))

    df = df.assign(Won_InQ=df['Is_Won'] & df['Is_InQ'])
    agg = (df.groupby('Booking_Team_Static')
             .agg(Decided_Count=('Opportunity_id', 'count'),
                  Won_Count=('Is_Won', 'sum'),
                  In_Q_Decided_Count=('Is_InQ', 'sum'),
                  In_Q_Won_Count=('Won_InQ', 'sum'))
             .reset_index())
    agg['Pre_Q_Decided_Count'] = agg['Decided_Count'] - agg['In_Q_Decided_Count']
    agg['Pre_Q_Won_Count'] = agg['Won_Count'] - agg['In_Q_Won_Count']

    agg = agg.merge(bts_df, left_on='Booking_Team_Static',
                    right_on='Bookings_Team_Static', how='left')
    agg[['BTS_Region', 'BTS_Geo']] = agg[['BTS_Region', 'BTS_Geo']].fillna('Unassigned')

    # Pool each split independently: a territory thin on in-Q deals borrows the
    # Region (or Geo) pool for that split only. Region rollup pools use raw
    # won/decided counts so a borrowed rate is the pool's true rate.
    out = agg.copy()
    for prefix in ('', 'In_Q_', 'Pre_Q_'):
        won, dec = f'{prefix}Won_Count', f'{prefix}Decided_Count'
        region_w = agg.groupby('BTS_Region')[won].sum()
        region_n = agg.groupby('BTS_Region')[dec].sum()
        geo_w = agg.groupby('BTS_Geo')[won].sum()
        geo_n = agg.groupby('BTS_Geo')[dec].sum()
        out[f'{prefix}Pool_Won_Count'] = agg[won]
        out[f'{prefix}Pool_Decided_Count'] = agg[dec]
        out[f'{prefix}Rollup_Source'] = 'own'
        for idx in out.index[agg[dec] < sample_floor]:
            r, g = out.loc[idx, 'BTS_Region'], out.loc[idx, 'BTS_Geo']
            if region_n[r] >= sample_floor:
                src, w, n = r, region_w[r], region_n[r]
            else:
                src, w, n = g, geo_w[g], geo_n[g]
            out.loc[idx, [f'{prefix}Rollup_Source', f'{prefix}Pool_Won_Count',
                          f'{prefix}Pool_Decided_Count']] = [src, w, n]
        pool_n = out[f'{prefix}Pool_Decided_Count']
        out[f'{prefix}Win_Rate'] = (out[f'{prefix}Pool_Won_Count'] / pool_n).where(pool_n > 0)

    out['Rolled_Up'] = out['Rollup_Source'] != 'own'
    out['Sample_Size'] = out['Decided_Count']
    return out[['Booking_Team_Static', 'Win_Rate', 'Sample_Size', 'Rolled_Up',
                'Won_Count', 'Decided_Count', 'Rollup_Source',
                'Pool_Won_Count', 'Pool_Decided_Count',
                'In_Q_Win_Rate', 'In_Q_Won_Count', 'In_Q_Decided_Count',
                'In_Q_Rollup_Source', 'In_Q_Pool_Won_Count', 'In_Q_Pool_Decided_Count',
                'Pre_Q_Win_Rate', 'Pre_Q_Won_Count', 'Pre_Q_Decided_Count',
                'Pre_Q_Rollup_Source', 'Pre_Q_Pool_Won_Count', 'Pre_Q_Pool_Decided_Count']]


def compute_mix_split(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    # Population is pipe CREATED (any outcome so far), $-weighted by Segment.
    df = _window(fact_df, as_of, trailing_quarters)
    sums = df.groupby(['Booking_Team_Static', 'Segment'])['Product_NACV'].sum()
    weights = sums / sums.groupby(level=0).transform('sum')
    mix = (weights.rename('Weight').reset_index()
           .groupby('Booking_Team_Static')
           .apply(lambda g: dict(zip(g['Segment'], g['Weight'])),
                  include_groups=False)
           .rename('Mix_Segment'))
    total = df.groupby('Booking_Team_Static')['Product_NACV'].sum().rename('Mix_Total_$')
    return pd.concat([mix, total], axis=1)


def compute_asp(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    # Trailing average deal size: total created Product NACV / distinct opps.
    df = _window(fact_df, as_of, trailing_quarters)
    g = df.groupby('Booking_Team_Static')
    out = pd.DataFrame({'ASP_Created_$': g['Product_NACV'].sum(),
                        'ASP_Opp_Count': g['Opportunity_id'].nunique()})
    out['ASP'] = out['ASP_Created_$'] / out['ASP_Opp_Count']
    return out


def compute_slip_dist(snap_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    """Cohort slip: first-ever snapshot appearance = create; FINAL snapshot's
    CloseDate quarter = resolution. First-seen is computed over the FULL frame
    (pre-window buffer rows included) and only then filtered — filtering first
    would resurrect buffer opps as window-start creates (verified $22.47M error
    in the dashboard build)."""
    as_of = pd.Timestamp(as_of)
    df = snap_df[snap_df['snapshot_date'] <= as_of]   # no look-ahead

    first_seen = (first_snapshot_per_opp(df)[['snapshot_date', 'Bookings_Team_static']]
                  .rename(columns={'snapshot_date': 'Cohort_Snapshot'}))
    start = trailing_start(as_of, trailing_quarters)
    first_seen = first_seen[first_seen['Cohort_Snapshot'] >= start]
    first_seen['Cohort_Quarter'] = to_quarter_col(first_seen['Cohort_Snapshot'])

    final_row = (last_snapshot_per_opp(df)[['CloseDate']]
                 .rename(columns={'CloseDate': 'Final_CloseDate'}))
    final_row['Resolved_Quarter'] = to_quarter_col(final_row['Final_CloseDate'])

    cohort = first_seen.join(final_row, how='inner').reset_index()
    cohort['Quarters_Out'] = quarters_out_col(cohort['Cohort_Quarter'],
                                              cohort['Resolved_Quarter'])

    counts = cohort.groupby(['Bookings_Team_static', 'Quarters_Out'], observed=True).size()
    dist = (counts / counts.groupby(level=0, observed=True).transform('sum')
            ).rename('Pct').reset_index()
    dicts = (dist.groupby('Bookings_Team_static', observed=True)
                 .apply(lambda g: dict(zip(g['Quarters_Out'], g['Pct'])),
                        include_groups=False)
                 .rename('Slip_Dist'))
    n = (cohort.groupby('Bookings_Team_static', observed=True).size()
               .rename('Slip_N'))
    return pd.concat([dicts, n], axis=1)


def compute_waterfall_dist(fact_df, as_of, trailing_quarters=TRAILING_QUARTERS_DEFAULT):
    """Deal-cycle: quarters from create to resolution, any outcome (won/lost/deferred)."""
    df = _window(fact_df, as_of, trailing_quarters)
    df = df[df['StageName'].isin(RESOLVED_STAGES)]
    df = df[df['Close_Date'] <= pd.Timestamp(as_of)]
    df = df.assign(
        Create_Quarter=to_quarter_col(df['Create_Date']),
        Close_Quarter=to_quarter_col(df['Close_Date']))
    df['Quarters_To_Close'] = quarters_out_col(df['Create_Quarter'],
                                               df['Close_Quarter'])

    counts = df.groupby(['Booking_Team_Static', 'Quarters_To_Close']).size()
    dist = (counts / counts.groupby(level=0).transform('sum')).rename('Pct').reset_index()
    dicts = (dist.groupby('Booking_Team_Static')
                 .apply(lambda g: dict(zip(g['Quarters_To_Close'], g['Pct'])),
                        include_groups=False)
                 .rename('Waterfall_Dist'))
    n = df.groupby('Booking_Team_Static').size().rename('Waterfall_N')
    return pd.concat([dicts, n], axis=1)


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
    # Window metadata for the "show the math" UI — survives .copy() and pickle.
    out.attrs['window'] = {
        'as_of': pd.Timestamp(as_of).strftime('%Y-%m-%d'),
        'window_start': trailing_start(as_of, trailing_quarters).strftime('%Y-%m-%d'),
        'trailing_quarters': trailing_quarters,
    }
    return out


def compute_historic_floor(fact_df, quarter_start):
    """Pipe created in the same quarter one year earlier, per territory — the
    minimum ask for that quarter (a territory never plans to create less than
    it actually created a year ago). Uses Create_Date, $-sum of Product_NACV."""
    start = pd.Timestamp(quarter_start) - pd.DateOffset(years=1)
    end = start + pd.DateOffset(months=3) - pd.Timedelta(days=1)
    df = fact_df[(fact_df['Create_Date'] >= start) & (fact_df['Create_Date'] <= end)]
    return df.groupby('Booking_Team_Static')['Product_NACV'].sum().rename('Historic_Floor')


def back_solve(assumptions, targets_by_territory, quarters_ahead, historic_floor=None):
    """gap = target - open_pipe*waterfall[bucket]*PRE_Q win rate (existing pipe
    was by definition created in an earlier quarter);
    raw = gap / (slip['0'] * IN_Q win rate) (the in-quarter share of new creates
    closes in its create quarter, where the in-Q rate applies — same split the
    planning workbook uses). Direct division, no optimizer.
    When historic_floor is given, Pipe_Create_Needed is floored at what the
    territory actually created in the same quarter a year ago — a territory
    never plans to create less than it did last year, even if the raw
    algebra says the open pipe already covers the target."""
    bucket = str(quarters_ahead) if quarters_ahead < 3 else '3+'
    rows = []
    for _, row in assumptions.iterrows():
        target = targets_by_territory.get(row['Booking_Team_Static'])
        if target is None:
            continue
        wf = row['Waterfall_Dist'] if isinstance(row['Waterfall_Dist'], dict) else {}
        pre_q_wr = row['Pre_Q_Win_Rate'] if pd.notna(row['Pre_Q_Win_Rate']) else 0
        in_q_wr = row['In_Q_Win_Rate'] if pd.notna(row['In_Q_Win_Rate']) else 0
        expected = row['Open_Pipe'] * wf.get(bucket, 0) * pre_q_wr
        gap = target - expected
        sd = row['Slip_Dist'] if isinstance(row['Slip_Dist'], dict) else {}
        denom = sd.get('0', 0) * in_q_wr
        raw = gap / denom if denom > 0 else None

        floor = 0.0
        if historic_floor is not None:
            floor = historic_floor.get(row['Booking_Team_Static'], 0.0)
            if pd.isna(floor):
                floor = 0.0

        if raw is not None:
            needed = max(raw, floor)
        else:
            needed = floor if floor > 0 else None

        asp = row['ASP'] if pd.notna(row.get('ASP')) else None
        rows.append({
            'Territory': row['Booking_Team_Static'],
            'Bookings_Target': target,
            'Expected_Bookings_From_Open_Pipe': expected,
            'Bookings_Gap': gap,
            'Pipe_Create_Raw': raw,
            'Historic_Floor': floor,
            'Pipe_Create_Needed': needed,
            'Implied_Opp_Count': (needed / asp) if (needed is not None and asp) else None,
        })
    return pd.DataFrame(rows, columns=[
        'Territory', 'Bookings_Target', 'Expected_Bookings_From_Open_Pipe',
        'Bookings_Gap', 'Pipe_Create_Raw', 'Historic_Floor', 'Pipe_Create_Needed',
        'Implied_Opp_Count'])


def apply_overrides(assumptions, overrides):
    """overrides: {(block, territory): value}. Blocks 'Win_Rate', 'In_Q_Win_Rate',
    'Pre_Q_Win_Rate' and 'ASP' replace the scalar. 'Slip_0' / 'Waterfall_0' set
    that dict's '0' bucket and rescale the remaining buckets so the distribution
    still sums to 1."""
    out = assumptions.copy(deep=True)
    for (block, territory), value in overrides.items():
        mask = out['Booking_Team_Static'] == territory
        if not mask.any():
            continue
        idx = out.index[mask][0]
        if block in ('Win_Rate', 'In_Q_Win_Rate', 'Pre_Q_Win_Rate', 'ASP'):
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
