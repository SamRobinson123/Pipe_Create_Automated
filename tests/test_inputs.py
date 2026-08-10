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
