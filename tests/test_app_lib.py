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


def test_draft_overrides_shape_matches_apply_overrides(tmp_path):
    from pipeline.scenarios import ScenarioStore
    from pipeline.pipe_create_model import apply_overrides
    import pandas as pd
    store = ScenarioStore(tmp_path / 's.db')
    sid = store.draft_id('sam')
    store.set_override(sid, 'Win_Rate', 'DACH', 0.30, 0.40, 'test', 'user', 'sam')
    base = pd.DataFrame([{'Booking_Team_Static': 'DACH', 'Win_Rate': 0.40,
                          'In_Q_Win_Rate': 0.35, 'Pre_Q_Win_Rate': 0.45, 'ASP': 1.0,
                          'Slip_Dist': {'0': 1.0}, 'Waterfall_Dist': {'0': 1.0},
                          'Open_Pipe': 0.0}])
    out = apply_overrides(base, store.overrides_dict(sid))
    assert out.loc[0, 'Win_Rate'] == 0.30
