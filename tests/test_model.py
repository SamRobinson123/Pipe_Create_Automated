import pandas as pd
import pytest
from pipeline.pipe_create_model import (
    to_quarter, quarters_out, fq_label, trailing_start,
    rollup_thin_samples, compute_win_rate, compute_mix_split, compute_asp,
    compute_slip_dist, compute_waterfall_dist, compute_assumptions, back_solve,
    compute_historic_floor,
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
    # Sample_Size is always territory's own count, even when rolled up
    assert t2['Sample_Size'] == 1

def test_mix_split_weights_sum_to_one():
    rows = [('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 300.0, '2026-01-10', '2026-12-10'),
            ('o1', 'T1', 'Open Stage', 'Tier 2', 'Sales Sourced', 100.0, '2026-01-10', '2026-12-10')]
    mix = compute_mix_split(make_fact(rows), as_of='2026-06-30')
    assert mix.loc['T1', 'Mix_Segment'] == pytest.approx({'Tier 1': 0.75, 'Tier 2': 0.25})
    assert mix.loc['T1', 'Mix_Total_$'] == pytest.approx(400.0)

def test_asp():
    rows = [('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 300.0, '2026-01-10', '2026-12-10'),
            ('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-12-10'),
            ('o1', 'T1', 'Open Stage', 'Tier 2', 'Sales Sourced', 200.0, '2026-01-10', '2026-12-10')]
    asp = compute_asp(make_fact(rows), as_of='2026-06-30')
    # 600 total NACV / 2 distinct opps
    assert asp.loc['T1', 'ASP'] == pytest.approx(300.0)


def test_asp_evidence_reconciles():
    rows = [('o0', 'T1', 'Open Stage', 'Tier 1', 'Sales Sourced', 300.0, '2026-01-10', '2026-12-10'),
            ('o1', 'T1', 'Open Stage', 'Tier 2', 'Sales Sourced', 200.0, '2026-01-10', '2026-12-10')]
    out = compute_asp(make_fact(rows), as_of='2026-06-30')
    assert (out['ASP'] == out['ASP_Created_$'] / out['ASP_Opp_Count']).all()


def test_assumptions_window_metadata():
    fact = make_fact([('o0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced',
                       100.0, '2026-01-10', '2026-02-10')])
    snap = make_snap([('o0', '2026-01-10', 'T1', '2026-02-10', 100.0)])
    out = compute_assumptions(fact, snap, BTS, as_of='2026-06-30')
    w = out.attrs['window']
    assert w['trailing_quarters'] == 6
    assert w['as_of'] == '2026-06-30'
    for col in ('ASP_Created_$', 'ASP_Opp_Count', 'Slip_N', 'Waterfall_N',
                'Mix_Total_$', 'Pool_Won_Count'):
        assert col in out.columns

def test_unassigned_pool_rollup():
    # Two unmapped territories (not in BTS) both roll up into shared Unassigned pool.
    # BTS has only T1, T2; we add T_unmapped_1 and T_unmapped_2 with 1 win each.
    rows = ([('a%d' % i, 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10')
             for i in range(50)]  # T1 region pool: 50 won, 0 lost
            + [('b0', 'T_unmapped_1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10'),
               ('b1', 'T_unmapped_2', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10')])
    wr = compute_win_rate(make_fact(rows), BTS, as_of='2026-06-30', sample_floor=30)
    # Both unmapped territories should roll up to Unassigned (different geo/region than T1, T2)
    t_unmapped_1 = wr.loc[wr['Booking_Team_Static'] == 'T_unmapped_1'].iloc[0]
    t_unmapped_2 = wr.loc[wr['Booking_Team_Static'] == 'T_unmapped_2'].iloc[0]
    # Both are thin (1 < 30) and share Unassigned pool
    assert t_unmapped_1['Rolled_Up']
    assert t_unmapped_2['Rolled_Up']
    # Unassigned pool = 2 won, 0 lost -> 1.0 rate
    assert t_unmapped_1['Win_Rate'] == pytest.approx(1.0)
    assert t_unmapped_2['Win_Rate'] == pytest.approx(1.0)
    # Each keeps its own sample size
    assert t_unmapped_1['Sample_Size'] == 1
    assert t_unmapped_2['Sample_Size'] == 1


def test_win_rate_evidence_reconciles():
    rows = ([('a%d' % i, 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced',
              100.0, '2026-01-10', '2026-02-10') for i in range(30)]
            + [('b0', 'T2', 'Closed Lost', 'Tier 1', 'Sales Sourced',
                100.0, '2026-01-10', '2026-02-10')])
    out = compute_win_rate(make_fact(rows), BTS, as_of='2026-06-30', sample_floor=30)
    # every row's rate is exactly its pool counts ratio
    assert (out['Win_Rate'] == out['Pool_Won_Count'] / out['Pool_Decided_Count']).all()
    # non-rolled rows: pool == own and source is 'own'
    own = out[~out['Rolled_Up']]
    assert (own['Pool_Won_Count'] == own['Won_Count']).all()
    assert (own['Rollup_Source'] == 'own').all()
    # rolled rows name a real Region or Geo
    rolled = out[out['Rolled_Up']]
    pools = set(BTS['BTS_Region']) | set(BTS['BTS_Geo']) | {'Unassigned'}
    assert len(rolled) > 0 and rolled['Rollup_Source'].isin(pools).all()
    # Sample_Size stays the territory's own decided count
    assert (out['Sample_Size'] == out['Decided_Count']).all()


def test_win_rate_in_q_pre_q_split():
    # In-Q (create & close same quarter): 2 deals, 2 won -> 100%.
    # Pre-Q (created earlier quarter): 2 deals, 1 won -> 50%. Blended = 75%.
    rows = [('i0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10'),
            ('i1', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-04-05', '2026-05-01'),
            ('p0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-05-10'),
            ('p1', 'T1', 'Closed Lost', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-06-10')]
    wr = compute_win_rate(make_fact(rows), BTS, as_of='2026-06-30', sample_floor=1)
    row = wr.loc[wr['Booking_Team_Static'] == 'T1'].iloc[0]
    assert row['In_Q_Win_Rate'] == pytest.approx(1.0)
    assert row['Pre_Q_Win_Rate'] == pytest.approx(0.5)
    assert row['Win_Rate'] == pytest.approx(0.75)
    assert row['In_Q_Decided_Count'] == 2
    assert row['Pre_Q_Decided_Count'] == 2
    # evidence reconciles per split
    assert row['In_Q_Win_Rate'] == pytest.approx(
        row['In_Q_Pool_Won_Count'] / row['In_Q_Pool_Decided_Count'])
    assert row['Pre_Q_Win_Rate'] == pytest.approx(
        row['Pre_Q_Pool_Won_Count'] / row['Pre_Q_Pool_Decided_Count'])


def test_back_solve_uses_split_rates():
    # Denominator uses IN-Q rate; expected-from-open-pipe uses PRE-Q rate.
    assumptions = pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.4,
        'In_Q_Win_Rate': 0.6, 'Pre_Q_Win_Rate': 0.2,
        'Sample_Size': 100, 'Rolled_Up': False,
        'Mix_Segment': {'Tier 1': 1.0},
        'Slip_Dist': {'0': 0.5, '1': 0.5},
        'Waterfall_Dist': {'0': 0.5, '1': 0.5},
        'ASP': 50_000.0, 'Open_Pipe': 1_000_000.0,
    }])
    res = back_solve(assumptions, {'T1': 500_000.0}, quarters_ahead=0)
    row = res.iloc[0]
    # expected = 1M * 0.5 * PRE-Q 0.2 = 100k; gap = 400k
    # needed = 400k / (slip0 0.5 * IN-Q 0.6) = 1,333,333
    assert row['Expected_Bookings_From_Open_Pipe'] == pytest.approx(100_000)
    assert row['Pipe_Create_Needed'] == pytest.approx(400_000 / 0.3)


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
    assert slip.loc['T1', 'Slip_Dist'] == pytest.approx({'0': 0.5, '2': 0.5})
    assert slip.loc['T1', 'Slip_N'] == 2


def test_slip_dist_no_lookahead():
    rows = [('o2', '2026-01-10', 'T1', '2026-03-01', 100.0),
            ('o3', '2026-01-10', 'T1', '2026-03-15', 100.0)]
    future = rows + [('o2', '2026-09-10', 'T1', '2026-12-01', 100.0)]  # after as_of
    a = compute_slip_dist(make_snap(rows), as_of='2026-06-30', trailing_quarters=2)
    b = compute_slip_dist(make_snap(future), as_of='2026-06-30', trailing_quarters=2)
    assert a.loc['T1', 'Slip_Dist'] == b.loc['T1', 'Slip_Dist']


def test_waterfall_dist():
    rows = [('o0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10'),
            ('o1', 'T1', 'Closed Lost', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-05-10'),
            ('o2', 'T1', 'Closed Deferred', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-05-10')]
    wf = compute_waterfall_dist(make_fact(rows), as_of='2026-06-30')
    assert wf.loc['T1', 'Waterfall_Dist'] == pytest.approx({'0': 1/3, '1': 2/3})
    assert wf.loc['T1', 'Waterfall_N'] == 3


def test_back_solve_algebra():
    assumptions = pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.25,
        'In_Q_Win_Rate': 0.25, 'Pre_Q_Win_Rate': 0.25,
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
        'In_Q_Win_Rate': 0.25, 'Pre_Q_Win_Rate': 0.25,
        'Rolled_Up': False, 'Mix_Segment': {}, 'Slip_Dist': {'0': 0.4},
        'Waterfall_Dist': {'0': 0.5}, 'ASP': 50_000.0, 'Open_Pipe': 0.0,
    }])
    res = back_solve(assumptions, {}, quarters_ahead=0)
    assert res.empty


def test_slip_dist_negative_quarters_clamps_to_zero():
    # Opp already closed when first seen (enters feed post-close) — CloseDate before first-seen quarter.
    # Should land in '0' bucket, not create negative keys like '-1'.
    rows = [
        ('o1', '2026-01-10', 'T1', '2025-11-01', 100.0),  # first seen Q1'26, closed Q4'25
        ('o2', '2026-01-10', 'T1', '2026-03-15', 100.0),  # Q1'26 create, Q1'26 close -> '0'
    ]
    slip = compute_slip_dist(make_snap(rows), as_of='2026-06-30', trailing_quarters=4)
    # Both should land in '0' bucket; no negative keys should exist
    assert slip.loc['T1', 'Slip_Dist'] == pytest.approx({'0': 1.0})
    assert '1' not in slip.loc['T1', 'Slip_Dist']
    assert '-1' not in slip.loc['T1', 'Slip_Dist']


def test_compute_assumptions_with_empty_territory_cohort():
    # T1 has full data; T2 has a decided deal (for win_rate) but no snapshots.
    # compute_assumptions returns T2 with NaN Slip_Dist (no snapshots in the cohort).
    # back_solve's isinstance guard must handle this NaN without raising an error.
    fact_rows = [('o0', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10'),
                 ('o1', 'T2', 'Closed Lost', 'Tier 1', 'Sales Sourced', 100.0, '2026-01-10', '2026-02-10')]
    snap_rows = [('o0', '2026-01-10', 'T1', '2026-02-10', 100.0)]  # T2 has no snapshots

    fact = make_fact(fact_rows)
    snap = make_snap(snap_rows)
    bts = pd.DataFrame({
        'Bookings_Team_Static': ['T1', 'T2'],
        'BTS_Region': ['R1', 'R2'],
        'BTS_Geo': ['AMS', 'EMEA'],
    })

    assumptions = compute_assumptions(fact, snap, bts, as_of='2026-06-30')
    # Both territories should be present
    assert len(assumptions) == 2
    t2 = assumptions[assumptions['Booking_Team_Static'] == 'T2'].iloc[0]
    # T2 has no snapshots, so Slip_Dist is NaN (missing key in join result)
    # back_solve's isinstance guard handles NaN by treating it as non-dict
    slip_dist = t2.get('Slip_Dist')
    assert pd.isna(slip_dist) or slip_dist == {}
    # back_solve must not raise when Slip_Dist is NaN
    res = back_solve(assumptions, {'T1': 100_000.0, 'T2': 50_000.0}, quarters_ahead=0)
    assert len(res) == 2


def test_back_solve_historic_floor_raises_below_floor():
    # Same setup as test_back_solve_algebra, but the target is now small enough
    # (or open pipe large enough) that raw need comes out negative — the floor
    # from last year's actual creates should win.
    assumptions = pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.25,
        'In_Q_Win_Rate': 0.25, 'Pre_Q_Win_Rate': 0.25,
        'Sample_Size': 100, 'Rolled_Up': False,
        'Mix_Segment': {'Tier 1': 1.0},
        'Slip_Dist': {'0': 0.4, '1': 0.6},
        'Waterfall_Dist': {'0': 0.5, '1': 0.5},
        'ASP': 50_000.0, 'Open_Pipe': 1_000_000.0,
    }])
    # target = 50k: expected = 125k (as before) -> gap = -75k -> raw = -750k
    floor = pd.Series({'T1': 2_000_000.0}, name='Historic_Floor')
    res = back_solve(assumptions, {'T1': 50_000.0}, quarters_ahead=0, historic_floor=floor)
    row = res.iloc[0]
    assert row['Pipe_Create_Raw'] == pytest.approx(-750_000)
    assert row['Historic_Floor'] == pytest.approx(2_000_000.0)
    assert row['Pipe_Create_Needed'] == pytest.approx(2_000_000.0)
    assert row['Implied_Opp_Count'] == pytest.approx(2_000_000.0 / 50_000.0)


def test_back_solve_historic_floor_unchanged_above_floor():
    # Raw need comfortably clears the floor -> Pipe_Create_Needed stays the raw value.
    assumptions = pd.DataFrame([{
        'Booking_Team_Static': 'T1', 'Win_Rate': 0.25,
        'In_Q_Win_Rate': 0.25, 'Pre_Q_Win_Rate': 0.25,
        'Sample_Size': 100, 'Rolled_Up': False,
        'Mix_Segment': {'Tier 1': 1.0},
        'Slip_Dist': {'0': 0.4, '1': 0.6},
        'Waterfall_Dist': {'0': 0.5, '1': 0.5},
        'ASP': 50_000.0, 'Open_Pipe': 1_000_000.0,
    }])
    floor = pd.Series({'T1': 1_000.0}, name='Historic_Floor')
    res = back_solve(assumptions, {'T1': 500_000.0}, quarters_ahead=0, historic_floor=floor)
    row = res.iloc[0]
    assert row['Pipe_Create_Raw'] == pytest.approx(3_750_000)
    assert row['Pipe_Create_Needed'] == pytest.approx(3_750_000)


def test_compute_historic_floor_windows_prior_year_quarter():
    # Quarter under evaluation starts 2026-08-01 (Q3 FY26) -> floor window is
    # the same quarter one year earlier: 2025-08-01 through 2025-10-31.
    rows = [
        ('o1', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 100.0, '2025-08-01', '2025-09-01'),
        ('o2', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 200.0, '2025-10-31', '2025-11-15'),
        # Just outside the window (one day after) -- must be excluded.
        ('o3', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 900.0, '2025-11-01', '2025-12-01'),
        # Just before the window -- must be excluded.
        ('o4', 'T1', 'Closed Won', 'Tier 1', 'Sales Sourced', 900.0, '2025-07-31', '2025-08-15'),
    ]
    floor = compute_historic_floor(make_fact(rows), quarter_start='2026-08-01')
    assert floor.loc['T1'] == pytest.approx(300.0)


# --- apply_overrides (moved into model core from app_lib) ---

def _mini_assumptions():
    return pd.DataFrame([{
        'Booking_Team_Static': 'DACH',
        'Win_Rate': 0.40, 'In_Q_Win_Rate': 0.35, 'Pre_Q_Win_Rate': 0.45,
        'ASP': 100000.0,
        'Slip_Dist': {'0': 0.6, '1': 0.3, '2': 0.1},
        'Waterfall_Dist': {'0': 0.5, '1': 0.4, '3+': 0.1},
        'Open_Pipe': 1_000_000.0,
    }])


def test_apply_overrides_in_model_core_scalar():
    from pipeline.pipe_create_model import apply_overrides
    base = _mini_assumptions()
    out = apply_overrides(base, {('In_Q_Win_Rate', 'DACH'): 0.30})
    assert out.loc[0, 'In_Q_Win_Rate'] == 0.30


def test_apply_overrides_baseline_immutable():
    from pipeline.pipe_create_model import apply_overrides
    base = _mini_assumptions()
    apply_overrides(base, {('In_Q_Win_Rate', 'DACH'): 0.30,
                           ('Slip_0', 'DACH'): 0.8})
    assert base.loc[0, 'In_Q_Win_Rate'] == 0.35
    assert base.loc[0, 'Slip_Dist'] == {'0': 0.6, '1': 0.3, '2': 0.1}


def test_apply_overrides_slip_rescales_to_one():
    from pipeline.pipe_create_model import apply_overrides
    base = _mini_assumptions()
    out = apply_overrides(base, {('Slip_0', 'DACH'): 0.8})
    dist = out.loc[0, 'Slip_Dist']
    assert dist['0'] == 0.8
    assert abs(sum(dist.values()) - 1.0) < 1e-9
