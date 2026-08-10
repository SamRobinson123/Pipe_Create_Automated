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

import pytest
from pipeline.scenarios import ScenarioStore


@pytest.fixture
def store(tmp_path):
    return ScenarioStore(tmp_path / 'scenarios.db')


def test_create_list_archive(store):
    sid = store.create('Q4 downside', 'sam')
    rows = store.list()
    assert [r['name'] for r in rows] == ['Q4 downside']
    store.archive(sid)
    assert store.list() == []
    assert store.list(include_archived=True)[0]['archived'] == 1


def test_set_override_roundtrips_apply_shape(store):
    sid = store.create('s1', 'sam')
    store.set_override(sid, 'In_Q_Win_Rate', 'DACH', 0.30, 0.35,
                       rationale='softer DACH pipeline', origin='user', author='sam')
    assert store.overrides_dict(sid) == {('In_Q_Win_Rate', 'DACH'): 0.30}


def test_set_override_upserts(store):
    sid = store.create('s1', 'sam')
    store.set_override(sid, 'ASP', 'DACH', 90000.0, 100000.0, 'x', 'user', 'sam')
    store.set_override(sid, 'ASP', 'DACH', 95000.0, 100000.0, 'y', 'user', 'sam')
    assert store.overrides_dict(sid) == {('ASP', 'DACH'): 95000.0}
    assert len(store.overrides_detail(sid)) == 1


def test_invalid_override_raises_and_not_stored(store):
    sid = store.create('s1', 'sam')
    with pytest.raises(ValueError):
        store.set_override(sid, 'Win_Rate', 'DACH', 1.5, 0.4, 'x', 'user', 'sam')
    assert store.overrides_dict(sid) == {}


def test_journal_records_set_and_remove(store):
    sid = store.create('s1', 'sam')
    store.set_override(sid, 'Win_Rate', 'DACH', 0.38, 0.40, 'why', 'agent', 'sam')
    store.remove_override(sid, 'Win_Rate', 'DACH', 'sam')
    j = store.journal(sid)
    assert [r['action'] for r in j] == ['remove', 'set']
    assert j[1]['origin'] == 'agent' and j[1]['rationale'] == 'why'


def test_draft_singleton(store):
    a = store.draft_id('sam')
    b = store.draft_id('sam')
    assert a == b
    assert store.list() == []  # draft hidden from the named-scenario list
