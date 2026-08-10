"""Exec-summary engine tests — synthetic snapshot frames with known pushes,
creates and closes; row categories asserted one at a time."""
import pandas as pd
import pytest

from pipeline.exec_summary import (
    existing_and_pushes, creates_for_close, compute_exec_summary, ROW_ORDER,
)
from pipeline.pipe_create_model import compute_assumptions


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


def test_in_q_push_outflow_and_pre_q_inflow():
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


def test_creates_split_by_slip():
    # one create of 100 in Q1, blended slip {'0': .6, '1': .4}
    close_in = creates_for_close({'2026Q1': 100.0},
                                 {'0': 0.6, '1': 0.4, '2': 0.0, '3+': 0.0},
                                 fy_start=FY, q_index=1)
    assert close_in == pytest.approx(40.0)   # Q1 create closing in Q2 = 100 * slip['1']


def test_exec_summary_shape():
    fact = pd.DataFrame({
        'Opportunity_id': ['o1', 'o2'], 'Booking_Team_Static': ['T1', 'T1'],
        'StageName': ['Closed Won', 'Closed Lost'], 'Segment': ['Tier 1', 'Tier 1'],
        'Source': ['Sales Sourced', 'Sales Sourced'], 'Product_NACV': [100.0, 50.0],
        'Create_Date': pd.to_datetime(['2026-01-10', '2026-01-15']),
        'Close_Date': pd.to_datetime(['2026-02-10', '2026-03-01'])})
    snap = make_snap([
        snap_row('o1', '2026-01-10', '2026-02-10', 100),
        snap_row('o1', '2026-02-15', '2026-02-10', 100, 'Won'),
        snap_row('o2', '2026-01-15', '2026-03-01', 50),
        snap_row('o2', '2026-03-05', '2026-03-01', 50, 'Lost'),
    ])
    bts = pd.DataFrame({'Bookings_Team_Static': ['T1'], 'BTS_Region': ['R1'],
                        'BTS_Geo': ['AMS'], 'BTS_Territory': ['T1']})
    targets_df = pd.DataFrame({'Territory': ['T1'], 'Product': ['P'],
                               'Month': [pd.Timestamp('2026-01-01')], 'Target': [500.0]})
    assumptions = compute_assumptions(fact, snap, bts, as_of='2026-04-01',
                                      sample_floor=1)
    tbl = compute_exec_summary(fact, snap, bts, targets_df, assumptions, FY,
                               as_of=pd.Timestamp('2026-04-01'))
    assert list(tbl.columns) == ['Q1', 'Q2', 'Q3', 'Q4', 'FY']
    assert list(tbl.index) == ROW_ORDER
    got = tbl.loc['Total Pipe', 'Q1']
    want = (tbl.loc['Adjusted Existing Total Pipe', 'Q1']
            + tbl.loc['Pipe Create $ (for close in period)', 'Q1']
            + tbl.loc['Pull-In (Closed)', 'Q1'] + tbl.loc['Closed', 'Q1'])
    assert got == pytest.approx(want)
    assert tbl.loc['Bookings Target', 'Q1'] == pytest.approx(500.0)
