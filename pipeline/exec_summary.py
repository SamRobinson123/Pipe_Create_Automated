"""Executive-summary pipe waterfall — mirrors the 'Executive Summary' sheet of
Pipeline Creation Quarter Product V20.xlsm. Pure functions over the cached frames.

Row semantics (verified against the workbook's values, 2026-08-09):
- population anchored at FY start; Adjusted = Open + all four push rows;
- Total Pipe = Adjusted + Create-for-close + Pull-In + Closed;
- Blended Win Rate = Target / Total Pipe (the REQUIRED rate, not historical).
"""
import pandas as pd

from pipeline.pipe_create_model import (
    back_solve, compute_historic_floor, first_snapshot_per_opp,
    last_snapshot_per_opp, quarters_out, to_quarter,
)
from pipeline.inputs import targets_for_quarter

ROW_ORDER = ['Existing Pipe (for close in period)', 'Closed Won', 'Closed', 'Open',
             'In Q Push (Inflow)', 'In Q Push (Outflow)',
             'Pre Q Push (Inflow)', 'Pre Q Push (Outflow)',
             'Adjusted Existing Total Pipe',
             'New Pipe Create $ (all close dates)',
             'Pipe Create $ (for close in period)',
             'Available To Close Pipe (Open)', 'Pull-In (Closed)',
             'Total Pipe', 'Bookings Target', 'Required (Blended) Win Rate']


def _is_open(state):
    return ~state['Stage_Pipe_Category'].isin(['Won', 'Lost'])


def quarter_bounds(fy_start, i):
    qs = pd.Timestamp(fy_start) + pd.DateOffset(months=3 * i)
    return qs, qs + pd.DateOffset(months=3) - pd.Timedelta(days=1)


def _in_q(close_dates, qs, qe):
    return (close_dates >= qs) & (close_dates <= qe)


def existing_and_pushes(snap_df, fy_start, q_index, as_of):
    """First nine waterfall rows for one quarter. Population is anchored at the
    last snapshot before FY start; pushes are CloseDate moves relative to that
    anchor (pre-quarter) or to the quarter-start state (in-quarter)."""
    qs, qe = quarter_bounds(fy_start, q_index)
    cutoff = min(qe, pd.Timestamp(as_of))

    if qs > as_of:                       # future quarter: current state, no pushes
        cur = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] <= as_of])
        cur = cur[_is_open(cur) & _in_q(cur['CloseDate'], qs, qe)]
        open_ = cur['Total_NACV'].sum()
        return {'Closed Won': 0.0, 'Closed': 0.0, 'Open': open_,
                'In Q Push (Inflow)': 0.0, 'In Q Push (Outflow)': 0.0,
                'Pre Q Push (Inflow)': 0.0, 'Pre Q Push (Outflow)': 0.0,
                'Adjusted Existing Total Pipe': open_}

    base = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] < fy_start])
    base = base[_is_open(base)]
    at_qs = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] < qs])
    latest = last_snapshot_per_opp(snap_df[snap_df['snapshot_date'] <= cutoff])

    exist = base[_in_q(base['CloseDate'], qs, qe)]
    state = latest.reindex(exist.index)['Stage_Pipe_Category']
    won = exist['Total_NACV'][(state == 'Won').values].sum()
    lost = exist['Total_NACV'][(state == 'Lost').values].sum()
    open_ = exist['Total_NACV'][(~state.isin(['Won', 'Lost'])).values].sum()

    # Pre-Q push: FY-start close date vs quarter-start close date, FY-start opps.
    cd_qs = at_qs.reindex(base.index)['CloseDate']
    was_in = _in_q(base['CloseDate'], qs, qe)
    now_in = _in_q(cd_qs, qs, qe).fillna(False)
    pre_in = base['Total_NACV'][(~was_in & now_in).values].sum()
    pre_out = -base['Total_NACV'][(was_in & ~now_in).values].sum()

    # In-Q push: quarter-start close date vs close date at cutoff, opps open at qs.
    open_qs = at_qs[_is_open(at_qs)]
    cd_end = latest.reindex(open_qs.index)['CloseDate']
    was_in = _in_q(open_qs['CloseDate'], qs, qe)
    now_in = _in_q(cd_end, qs, qe).fillna(False)
    inq_in = open_qs['Total_NACV'][(~was_in & now_in).values].sum()
    inq_out = -open_qs['Total_NACV'][(was_in & ~now_in).values].sum()

    adjusted = open_ + inq_in + inq_out + pre_in + pre_out
    return {'Closed Won': won, 'Closed': lost, 'Open': open_,
            'In Q Push (Inflow)': inq_in, 'In Q Push (Outflow)': inq_out,
            'Pre Q Push (Inflow)': pre_in, 'Pre Q Push (Outflow)': pre_out,
            'Adjusted Existing Total Pipe': adjusted}


def blended_slip(assumptions):
    """Equal-weight average slip dict across territories with a slip cohort."""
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


def compute_exec_summary(fact, snap, bts, targets_df, assumptions, fy_start,
                         as_of=None):
    """The workbook table: rows = ROW_ORDER, columns Q1..Q4 + FY.
    Elapsed quarters use actual creates from the snapshot feed; the current and
    future quarters use the model's back-solved ask. Territory/Geo filtering is
    the caller's job (pre-filter the input frames)."""
    fy_start = pd.Timestamp(fy_start)
    as_of = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.today().normalize()
    slip = blended_slip(assumptions)

    # Actual creates per quarter label (first-ever snapshot appearance).
    first = first_snapshot_per_opp(snap)
    first_q = first.assign(Create_Q=first['snapshot_date'].dt.year.astype(str) + 'Q'
                           + first['snapshot_date'].dt.quarter.astype(str))
    actual_creates = first_q.groupby('Create_Q')['Total_NACV'].sum().to_dict()

    # Pre-FY creates (for Pull-In): the 4 quarters before FY start that the
    # snapshot window covers. The window's FIRST quarter is excluded — every opp
    # alive at window start "first appears" there, so its first-seen sums are
    # standing pipe, not creates (same buffer-resurrection landmine the slip
    # block guards against). Earlier quarters aren't visible at all (footnoted).
    window_first_q = to_quarter(snap['snapshot_date'].min())
    pre_fy_creates = {}
    for i in range(-4, 0):
        qs, _ = quarter_bounds(fy_start, i)
        label = to_quarter(qs)
        if label > window_first_q:
            pre_fy_creates[label] = actual_creates.get(label, 0.0)

    current_q_start = as_of.to_period('Q').start_time
    cols = {}
    fy_creates = {}
    for i in range(4):
        qs, qe = quarter_bounds(fy_start, i)
        row = existing_and_pushes(snap, fy_start, i, as_of)

        if qe <= as_of:                     # fully elapsed: actual creates
            create = actual_creates.get(to_quarter(qs), 0.0)
        else:                               # current/future: model ask
            targets = targets_for_quarter(targets_df, qs) if targets_df is not None else {}
            if targets:
                ahead = max(0, (qs.year - current_q_start.year) * 4
                            + (qs.quarter - current_q_start.quarter))
                res = back_solve(assumptions, targets, quarters_ahead=ahead,
                                 historic_floor=compute_historic_floor(fact, qs))
                create = res['Pipe_Create_Needed'].dropna().sum()
            else:
                create = 0.0
        fy_creates[to_quarter(qs)] = create

        row['New Pipe Create $ (all close dates)'] = create
        row['Pipe Create $ (for close in period)'] = creates_for_close(
            fy_creates, slip, fy_start, i)
        row['Pull-In (Closed)'] = creates_for_close(pre_fy_creates, slip, fy_start, i)
        row['Available To Close Pipe (Open)'] = (
            row['Adjusted Existing Total Pipe']
            + row['Pipe Create $ (for close in period)'])
        row['Total Pipe'] = (row['Adjusted Existing Total Pipe']
                             + row['Pipe Create $ (for close in period)']
                             + row['Pull-In (Closed)'] + row['Closed'])
        targets = targets_for_quarter(targets_df, qs) if targets_df is not None else {}
        row['Bookings Target'] = float(sum(targets.values()))
        row['Existing Pipe (for close in period)'] = (
            row['Closed Won'] + row['Closed'] + row['Open'])
        row['Required (Blended) Win Rate'] = (
            row['Bookings Target'] / row['Total Pipe'] if row['Total Pipe'] else float('nan'))
        cols[f'Q{i + 1}'] = row

    tbl = pd.DataFrame(cols).reindex(ROW_ORDER)
    tbl['FY'] = tbl.drop(index='Required (Blended) Win Rate').sum(axis=1)
    fy_total = tbl.loc['Total Pipe', 'FY']
    tbl.loc['Required (Blended) Win Rate', 'FY'] = (
        tbl.loc['Bookings Target', 'FY'] / fy_total if fy_total else float('nan'))
    return tbl
