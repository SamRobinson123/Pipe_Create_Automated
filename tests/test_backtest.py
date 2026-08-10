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
        ('o1', '2025-12-30', 'T1', '2026-02-15', 100.0, 'Early Stage'),
        # o2: already won before Q1 — not open pipe
        ('o2', '2025-12-30', 'T1', '2025-12-20', 200.0, 'Won'),
        # o3: first appears IN Q1 — not standing at day 1
        ('o3', '2026-01-10', 'T1', '2026-03-01', 300.0, 'Early Stage'),
    ]
    pipe = day1_open_pipe(make_snap(rows), Q1)
    assert pipe.loc['T1'] == pytest.approx(100.0)


def test_quarter_actuals_created_and_conversion():
    rows = [
        # o3 created in Q1 (first seen 2026-01-10), won in Q1
        ('o3', '2026-01-10', 'T1', '2026-03-01', 300.0, 'Early Stage'),
        ('o3', '2026-03-02', 'T1', '2026-03-01', 300.0, 'Won'),
        # o4 created in Q1, still open at quarter end (slips)
        ('o4', '2026-01-15', 'T1', '2026-05-01', 100.0, 'Early Stage'),
        ('o4', '2026-03-30', 'T1', '2026-05-01', 100.0, 'Late Stage'),
        # o5 pre-existing (first seen before Q1) — not a Q1 create
        ('o5', '2025-12-01', 'T1', '2026-02-01', 500.0, 'Early Stage'),
    ]
    act = quarter_actuals(make_snap(rows), Q1).loc['T1']
    assert act['Actual_Created_$'] == pytest.approx(400.0)     # o3 + o4
    assert act['Actual_Created_Count'] == 2
    assert act['Actual_Bookings_From_Creates_$'] == pytest.approx(300.0)  # o3 won in-Q
    assert act['In_Quarter_Conversion'] == pytest.approx(300.0 / 400.0)


def test_actual_needed_pipe_definition():
    rows = [('o3', '2026-01-10', 'T1', '2026-03-01', 300.0, 'Early Stage'),
            ('o3', '2026-03-02', 'T1', '2026-03-01', 300.0, 'Won'),
            ('o4', '2026-01-15', 'T1', '2026-05-01', 100.0, 'Early Stage')]
    act = quarter_actuals(make_snap(rows), Q1).loc['T1']
    # needed = actual bookings from creates / conversion = 300 / 0.75 = 400
    assert act['Actual_Needed_Pipe'] == pytest.approx(400.0)
