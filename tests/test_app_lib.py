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
