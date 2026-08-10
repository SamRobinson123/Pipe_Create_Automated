# tests/test_smoke_app.py
"""App boots against a synthetic cache without error (streamlit AppTest)."""
import json
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).parent.parent / 'app.py'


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
        'Total_NACV': [100.0], 'Stage_Pipe_Category': ['Early Stage']})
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
    at = AppTest.from_file(str(APP_PATH)).run(timeout=30)
    assert not at.exception


def test_exec_summary_page_runs(synthetic_cache):
    page = APP_PATH.parent / 'pages' / '0_Executive_Summary.py'
    at = AppTest.from_file(str(page)).run(timeout=120)
    assert not at.exception


def test_assumptions_page_shows_math(synthetic_cache):
    page = APP_PATH.parent / 'pages' / '1_Assumptions.py'
    at = AppTest.from_file(str(page)).run(timeout=60)
    assert not at.exception
    labels = [e.label for e in at.expander]
    assert sum('Show the math' in l for l in labels) >= 4  # WR, slip, waterfall, ASP
