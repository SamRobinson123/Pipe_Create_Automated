"""Replay engine: rebuild the world as of day 1 of a closed quarter and compare
the model's back-solve against what actually happened. No look-ahead: every
assumption is computed with as_of = day before quarter start.

Scope note: back-testing is intended for the PRIOR (most recently closed)
quarter only — a project-owner decision. This module takes q_start as a plain
parameter and does not enforce that scope itself; callers are responsible for
only invoking replay_quarter with a closed quarter.

Data contract note: the real observed Stage_Pipe_Category values in the
cached snapshot slice are ['Early Stage', 'Late Stage', 'Lost', 'Meeting',
'Pending', 'Won'] — there is NO 'Pipe' value and NO 'Deferred' value, despite
what tables/opp-daily-snapshot.md says (that doc is stale). 'Won' and 'Lost'
are the only resolved categories; everything else is open pipe.
"""
import pandas as pd

from pipeline.pipe_create_model import (
    back_solve, compute_assumptions, compute_historic_floor,
    first_snapshot_per_opp, last_snapshot_per_opp, to_quarter, quarters_out,
)

PRE_QUARTER_BUFFER_DAYS = 14

RESOLVED_CATEGORIES = ['Won', 'Lost']


def _q_end(q_start):
    return pd.Timestamp(q_start) + pd.DateOffset(months=3) - pd.Timedelta(days=1)


def day1_open_pipe(snap_df, q_start):
    """Open pipe standing at quarter start: each opp's LATEST snapshot at or
    before day 1 (never GETDATE-style exact-date matching — weekends/ETL gaps),
    kept if that state is open (Stage_Pipe_Category not in RESOLVED_CATEGORIES)."""
    q_start = pd.Timestamp(q_start)
    pre = snap_df[snap_df['snapshot_date'] < q_start]
    latest = last_snapshot_per_opp(pre)
    standing = latest[~latest['Stage_Pipe_Category'].isin(RESOLVED_CATEGORIES)]
    return (standing.groupby('Bookings_Team_static', observed=True)['Total_NACV'].sum()
            .rename('Open_Pipe'))


def quarter_actuals(snap_df, q_start):
    """Per-territory actuals for the quarter: pipe created (first-seen in-quarter,
    buffer-aware), bookings from those creates that WON in-quarter, in-quarter
    conversion, and the implied 'pipe actually needed'."""
    q_start = pd.Timestamp(q_start)
    q_end = _q_end(q_start)

    # First-seen over the FULL frame (buffer included), THEN filter to in-quarter —
    # filtering first resurrects buffer opps as day-1 creates.
    first = (first_snapshot_per_opp(snap_df)
             [['snapshot_date', 'Bookings_Team_static', 'Total_NACV']]
             .rename(columns={'snapshot_date': 'first_seen'}))
    creates = first[(first['first_seen'] >= q_start) & (first['first_seen'] <= q_end)]

    in_q = snap_df[(snap_df['snapshot_date'] >= q_start)
                   & (snap_df['snapshot_date'] <= q_end)]
    won_in_q = set(in_q.loc[in_q['Stage_Pipe_Category'] == 'Won', 'Opp_Id'])

    creates = creates.assign(Won_In_Q=creates.index.isin(won_in_q))
    g = creates.groupby('Bookings_Team_static', observed=True)
    out = pd.DataFrame({
        'Actual_Created_$': g['Total_NACV'].sum(),
        'Actual_Created_Count': g.size(),
        'Actual_Bookings_From_Creates_$':
            creates[creates['Won_In_Q']]
            .groupby('Bookings_Team_static', observed=True)['Total_NACV'].sum(),
    }).fillna(0)
    out['In_Quarter_Conversion'] = (
        out['Actual_Bookings_From_Creates_$'] / out['Actual_Created_$']).where(
        out['Actual_Created_$'] > 0)
    out['Actual_Needed_Pipe'] = (
        out['Actual_Bookings_From_Creates_$'] / out['In_Quarter_Conversion']).where(
        out['In_Quarter_Conversion'] > 0)
    return out


def _decompose(prediction, assumptions, actuals, targets, floor):
    """Attribute prediction error per block: re-run back_solve swapping in the
    ACTUAL in-quarter conversion for the modeled slip['0']*win_rate denominator,
    and attribute the movement. Simple one-swap attribution — good enough to say
    'the miss is mostly conversion, not mix'. Uses the same historic_floor as the
    original prediction so the decomposition isolates the conversion swap only."""
    swapped = assumptions.copy(deep=True)
    for idx, row in swapped.iterrows():
        t = row['Booking_Team_Static']
        if t in actuals.index and pd.notna(actuals.loc[t, 'In_Quarter_Conversion']):
            conv = actuals.loc[t, 'In_Quarter_Conversion']
            # back_solve's denominator is slip['0'] * In_Q_Win_Rate, so the
            # conversion swap must invert the same rate.
            wr = row['In_Q_Win_Rate'] if row['In_Q_Win_Rate'] > 0 else 1
            sd = dict(row['Slip_Dist'] or {})
            sd['0'] = conv / wr   # so slip['0'] * win_rate == actual conversion
            swapped.at[idx, 'Slip_Dist'] = sd
    repred = back_solve(swapped, targets, quarters_ahead=0, historic_floor=floor)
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
    floor = compute_historic_floor(fact_df, q_start)
    prediction = back_solve(assumptions, targets, quarters_ahead=0, historic_floor=floor)
    actuals = quarter_actuals(snap_df, q_start)
    decomposition = (_decompose(prediction, assumptions, actuals, targets, floor)
                     if targets else pd.DataFrame())
    return {'assumptions': assumptions, 'prediction': prediction,
            'actuals': actuals, 'decomposition': decomposition}
