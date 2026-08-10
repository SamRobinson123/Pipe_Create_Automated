from pipeline.scenarios import validate_override


def test_rate_out_of_bounds_blocked():
    ok, msg = validate_override('In_Q_Win_Rate', 1.5, 0.35)
    assert not ok and 'between 0 and 1' in msg
    ok, _ = validate_override('Slip_0', -0.1, 0.6)
    assert not ok


def test_asp_must_be_positive():
    ok, msg = validate_override('ASP', -5.0, 100000.0)
    assert not ok and 'positive' in msg


def test_unknown_block_blocked():
    ok, msg = validate_override('Coverage', 0.5, None)
    assert not ok and 'Unknown' in msg


def test_large_relative_change_warns_but_allows():
    ok, msg = validate_override('Win_Rate', 0.10, 0.40)  # -75% relative
    assert ok and msg is not None and '%' in msg


def test_clean_override():
    assert validate_override('Win_Rate', 0.38, 0.40) == (True, None)
