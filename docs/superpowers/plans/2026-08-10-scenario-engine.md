# Scenario Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the session-state override dict with persistent named scenarios (SQLite) carrying baseline value, rationale, origin, and an audit journal — the Phase 0–1 foundation of Pipe Create Studio.

**Architecture:** `apply_overrides` moves from `app_lib.py` into the pure model core (`pipeline/pipe_create_model.py`). A new `pipeline/scenarios.py` holds override validation and a small sqlite3-backed `ScenarioStore` (no ORM). The Streamlit app's `overrides()` helper is re-pointed at a singleton draft scenario in the store; the baseline (data-computed assumptions) is never mutated — overrides layer on top exactly as today.

**Tech Stack:** Python 3, pandas, stdlib `sqlite3` + `dataclasses`, pytest, Streamlit (existing app shell).

## Global Constraints

- Least and simplest code possible (CLAUDE.md): no ORM, no premature abstraction, plain functions over classes where possible.
- The baseline assumptions DataFrame is immutable through this interface — `apply_overrides` must never mutate its input.
- Override blocks are exactly: `Win_Rate`, `In_Q_Win_Rate`, `Pre_Q_Win_Rate`, `ASP`, `Slip_0`, `Waterfall_0` (the set already supported by `apply_overrides`).
- Override dict shape everywhere: `{(block, territory): float}` — the store must round-trip this shape so `back_solve(apply_overrides(base, ovr), ...)` needs no changes.
- DB file lives at `data/scenarios.db` (the `data/` dir already exists and is gitignored).
- Existing tests (`pytest tests/ -q`) must stay green after every task.

---

### Task 1: Move `apply_overrides` into the model core

**Files:**
- Modify: `pipeline/pipe_create_model.py` (add function near `back_solve`)
- Modify: `app_lib.py:21-43` (delete body, re-export from model core)
- Test: `tests/test_model.py` (append)

**Interfaces:**
- Produces: `pipe_create_model.apply_overrides(assumptions: pd.DataFrame, overrides: dict[tuple[str, str], float]) -> pd.DataFrame` — identical behavior to the current `app_lib.apply_overrides`.
- `app_lib.apply_overrides` remains importable (aliased) so existing pages/tests don't break.

- [ ] **Step 1: Write the failing tests** (append to `tests/test_model.py`)

```python
from pipeline.pipe_create_model import apply_overrides


def _mini_assumptions():
    import pandas as pd
    return pd.DataFrame([{
        'Booking_Team_Static': 'DACH',
        'Win_Rate': 0.40, 'In_Q_Win_Rate': 0.35, 'Pre_Q_Win_Rate': 0.45,
        'ASP': 100000.0,
        'Slip_Dist': {'0': 0.6, '1': 0.3, '2': 0.1},
        'Waterfall_Dist': {'0': 0.5, '1': 0.4, '3+': 0.1},
        'Open_Pipe': 1_000_000.0,
    }])


def test_apply_overrides_in_model_core_scalar():
    base = _mini_assumptions()
    out = apply_overrides(base, {('In_Q_Win_Rate', 'DACH'): 0.30})
    assert out.loc[0, 'In_Q_Win_Rate'] == 0.30


def test_apply_overrides_baseline_immutable():
    base = _mini_assumptions()
    apply_overrides(base, {('In_Q_Win_Rate', 'DACH'): 0.30,
                           ('Slip_0', 'DACH'): 0.8})
    assert base.loc[0, 'In_Q_Win_Rate'] == 0.35
    assert base.loc[0, 'Slip_Dist'] == {'0': 0.6, '1': 0.3, '2': 0.1}


def test_apply_overrides_slip_rescales_to_one():
    base = _mini_assumptions()
    out = apply_overrides(base, {('Slip_0', 'DACH'): 0.8})
    dist = out.loc[0, 'Slip_Dist']
    assert dist['0'] == 0.8
    assert abs(sum(dist.values()) - 1.0) < 1e-9
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_model.py -q -k apply_overrides`
Expected: FAIL — `ImportError: cannot import name 'apply_overrides' from 'pipeline.pipe_create_model'`

- [ ] **Step 3: Move the implementation**

In `pipeline/pipe_create_model.py`, add `import copy` at the top and paste the function (verbatim from `app_lib.py:21-43`) after `back_solve`:

```python
def apply_overrides(assumptions, overrides):
    """overrides: {(block, territory): value}. Blocks 'Win_Rate', 'In_Q_Win_Rate',
    'Pre_Q_Win_Rate' and 'ASP' replace the scalar. 'Slip_0' / 'Waterfall_0' set
    that dict's '0' bucket and rescale the remaining buckets so the distribution
    still sums to 1."""
    out = assumptions.copy(deep=True)
    for (block, territory), value in overrides.items():
        mask = out['Booking_Team_Static'] == territory
        if not mask.any():
            continue
        idx = out.index[mask][0]
        if block in ('Win_Rate', 'In_Q_Win_Rate', 'Pre_Q_Win_Rate', 'ASP'):
            out.loc[idx, block] = value
        elif block in ('Slip_0', 'Waterfall_0'):
            col = 'Slip_Dist' if block == 'Slip_0' else 'Waterfall_Dist'
            dist = copy.deepcopy(out.at[idx, col]) or {}
            rest = {k: v for k, v in dist.items() if k != '0'}
            rest_sum = sum(rest.values())
            scale = (1 - value) / rest_sum if rest_sum > 0 else 0
            new = {k: v * scale for k, v in rest.items()}
            new['0'] = value
            out.at[idx, col] = new
    return out
```

In `app_lib.py`, delete the function body (lines 21–43) and the now-unused `import copy`, and change the model-core import line to:

```python
from pipeline.pipe_create_model import compute_assumptions, apply_overrides  # noqa: F401 — re-export for pages
```

- [ ] **Step 4: Run the full suite**

Run: `pytest tests/ -q`
Expected: all pass (existing `test_app_lib.py` override tests still import from `app_lib`, which now re-exports).

- [ ] **Step 5: Commit**

```bash
git add pipeline/pipe_create_model.py app_lib.py tests/test_model.py
git commit -m "refactor: move apply_overrides into model core with immutability tests"
```

---

### Task 2: Override validation

**Files:**
- Create: `pipeline/scenarios.py`
- Test: `tests/test_scenarios.py` (create)

**Interfaces:**
- Produces: `scenarios.validate_override(block: str, value: float, baseline_value: float | None) -> tuple[bool, str | None]` — `(ok, message)`. `ok=False` blocks the write (message says why); `ok=True` with a message is a warning (large relative change); `(True, None)` is clean.

- [ ] **Step 1: Write the failing tests** (create `tests/test_scenarios.py`)

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_scenarios.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'pipeline.scenarios'`

- [ ] **Step 3: Implement** (create `pipeline/scenarios.py`)

```python
"""Named scenarios: override validation and a small SQLite store.
A scenario is nothing more than a named set of overrides layered on the
immutable data-computed baseline (see pipe_create_model.apply_overrides)."""

RATE_BLOCKS = ('Win_Rate', 'In_Q_Win_Rate', 'Pre_Q_Win_Rate', 'Slip_0', 'Waterfall_0')
VALID_BLOCKS = RATE_BLOCKS + ('ASP',)
WARN_REL_CHANGE = 0.5  # warn above ±50% relative change vs baseline


def validate_override(block, value, baseline_value):
    """Returns (ok, message). ok=False blocks the write; ok=True with a
    message is a warning the caller should surface."""
    if block not in VALID_BLOCKS:
        return False, f'Unknown block {block!r}; expected one of {VALID_BLOCKS}'
    if block in RATE_BLOCKS and not (0 < value < 1):
        return False, f'{block} must be between 0 and 1 (exclusive), got {value}'
    if block == 'ASP' and value <= 0:
        return False, f'ASP must be positive, got {value}'
    if baseline_value:
        rel = (value - baseline_value) / baseline_value
        if abs(rel) > WARN_REL_CHANGE:
            return True, f'{block} changed {rel:+.0%} vs baseline {baseline_value:g} — double-check'
    return True, None
```

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_scenarios.py -q`
Expected: PASS (5 tests)

- [ ] **Step 5: Commit**

```bash
git add pipeline/scenarios.py tests/test_scenarios.py
git commit -m "feat: override bounds validation for scenario writes"
```

---

### Task 3: SQLite ScenarioStore with audit journal

**Files:**
- Modify: `pipeline/scenarios.py` (append)
- Test: `tests/test_scenarios.py` (append)

**Interfaces:**
- Consumes: `validate_override` from Task 2.
- Produces: `ScenarioStore(db_path)` with:
  - `create(name, author) -> int` (scenario id; unique name among non-archived)
  - `list(include_archived=False) -> list[dict]` (`id, name, author, created_at, archived, n_overrides`)
  - `archive(scenario_id) -> None`
  - `set_override(scenario_id, block, territory, value, baseline_value, rationale, origin, author) -> None` — validates (raises `ValueError` when blocked), upserts, journals
  - `remove_override(scenario_id, block, territory, author) -> None` — deletes, journals
  - `overrides_dict(scenario_id) -> dict[tuple[str, str], float]` — the shape `apply_overrides` takes
  - `overrides_detail(scenario_id) -> list[dict]` — full rows incl. baseline/rationale/origin
  - `journal(scenario_id=None) -> list[dict]` — audit rows, newest first
  - `draft_id(author) -> int` — get-or-create the singleton draft scenario named `__draft__`

- [ ] **Step 1: Write the failing tests** (append to `tests/test_scenarios.py`)

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_scenarios.py -q`
Expected: FAIL — `ImportError: cannot import name 'ScenarioStore'`

- [ ] **Step 3: Implement** (append to `pipeline/scenarios.py`)

```python
import sqlite3
from datetime import datetime, timezone

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scenarios (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS overrides (
    scenario_id INTEGER NOT NULL REFERENCES scenarios(id),
    block TEXT NOT NULL,
    territory TEXT NOT NULL,
    baseline_value REAL,
    override_value REAL NOT NULL,
    rationale TEXT,
    origin TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scenario_id, block, territory)
);
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    scenario_id INTEGER NOT NULL,
    action TEXT NOT NULL,           -- 'set' | 'remove'
    block TEXT NOT NULL,
    territory TEXT NOT NULL,
    baseline_value REAL,
    override_value REAL,
    rationale TEXT,
    origin TEXT,                    -- 'user' | 'agent'
    author TEXT NOT NULL
);
"""

DRAFT_NAME = '__draft__'


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


class ScenarioStore:
    def __init__(self, db_path):
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    def create(self, name, author):
        cur = self._db.execute(
            'INSERT INTO scenarios (name, author, created_at) VALUES (?, ?, ?)',
            (name, author, _now()))
        self._db.commit()
        return cur.lastrowid

    def list(self, include_archived=False):
        q = ('SELECT s.*, COUNT(o.block) AS n_overrides FROM scenarios s '
             'LEFT JOIN overrides o ON o.scenario_id = s.id '
             'WHERE s.name != ? {arch} GROUP BY s.id ORDER BY s.created_at DESC'
             ).format(arch='' if include_archived else 'AND s.archived = 0')
        return [dict(r) for r in self._db.execute(q, (DRAFT_NAME,))]

    def archive(self, scenario_id):
        self._db.execute('UPDATE scenarios SET archived = 1 WHERE id = ?', (scenario_id,))
        self._db.commit()

    def set_override(self, scenario_id, block, territory, value,
                     baseline_value, rationale, origin, author):
        ok, msg = validate_override(block, value, baseline_value)
        if not ok:
            raise ValueError(msg)
        self._db.execute(
            'INSERT INTO overrides (scenario_id, block, territory, baseline_value, '
            'override_value, rationale, origin, updated_at) VALUES (?,?,?,?,?,?,?,?) '
            'ON CONFLICT(scenario_id, block, territory) DO UPDATE SET '
            'override_value=excluded.override_value, baseline_value=excluded.baseline_value, '
            'rationale=excluded.rationale, origin=excluded.origin, updated_at=excluded.updated_at',
            (scenario_id, block, territory, baseline_value, value, rationale, origin, _now()))
        self._journal(scenario_id, 'set', block, territory, baseline_value,
                      value, rationale, origin, author)
        self._db.commit()

    def remove_override(self, scenario_id, block, territory, author):
        self._db.execute(
            'DELETE FROM overrides WHERE scenario_id=? AND block=? AND territory=?',
            (scenario_id, block, territory))
        self._journal(scenario_id, 'remove', block, territory,
                      None, None, None, None, author)
        self._db.commit()

    def overrides_dict(self, scenario_id):
        rows = self._db.execute(
            'SELECT block, territory, override_value FROM overrides WHERE scenario_id=?',
            (scenario_id,))
        return {(r['block'], r['territory']): r['override_value'] for r in rows}

    def overrides_detail(self, scenario_id):
        rows = self._db.execute(
            'SELECT * FROM overrides WHERE scenario_id=? ORDER BY territory, block',
            (scenario_id,))
        return [dict(r) for r in rows]

    def journal(self, scenario_id=None):
        if scenario_id is None:
            rows = self._db.execute('SELECT * FROM journal ORDER BY id DESC')
        else:
            rows = self._db.execute(
                'SELECT * FROM journal WHERE scenario_id=? ORDER BY id DESC', (scenario_id,))
        return [dict(r) for r in rows]

    def draft_id(self, author):
        row = self._db.execute(
            'SELECT id FROM scenarios WHERE name=?', (DRAFT_NAME,)).fetchone()
        if row:
            return row['id']
        return self.create(DRAFT_NAME, author)

    def _journal(self, scenario_id, action, block, territory,
                 baseline_value, value, rationale, origin, author):
        self._db.execute(
            'INSERT INTO journal (ts, scenario_id, action, block, territory, '
            'baseline_value, override_value, rationale, origin, author) '
            'VALUES (?,?,?,?,?,?,?,?,?,?)',
            (_now(), scenario_id, action, block, territory,
             baseline_value, value, rationale, origin, author))
```

Note: `create` inserts `__draft__` via `draft_id`, and `list` filters it out by name — that is what `test_draft_singleton` checks.

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_scenarios.py -q`
Expected: PASS (11 tests)

- [ ] **Step 5: Commit**

```bash
git add pipeline/scenarios.py tests/test_scenarios.py
git commit -m "feat: SQLite ScenarioStore with audit journal and draft scenario"
```

---

### Task 4: Point the Streamlit app at the store

**Files:**
- Modify: `app_lib.py` (replace `overrides()` and `scenario_banner()`, add store accessor)
- Modify: `pages/1_Assumptions.py` (reset button + active-overrides table use the store; override writes carry rationale/origin)
- Test: `tests/test_app_lib.py` (append)

**Interfaces:**
- Consumes: `ScenarioStore` from Task 3.
- Produces:
  - `app_lib.get_store() -> ScenarioStore` (singleton on `data/scenarios.db` via `st.cache_resource`)
  - `app_lib.overrides() -> dict[tuple[str, str], float]` — now reads the draft scenario from the store (same return shape as before, so `apply_overrides(base, app_lib.overrides())` call sites in pages are untouched)
  - `app_lib.set_override(block, territory, value, baseline_value, rationale='') -> str | None` — writes to draft with `origin='user'`, returns warning message if any, raises `ValueError` on blocked values
  - `app_lib.clear_overrides() -> None`
  - `app_lib.AUTHOR` — `getpass.getuser()`

- [ ] **Step 1: Write the failing tests** (append to `tests/test_app_lib.py`; test the store-wiring logic without Streamlit by exercising a `ScenarioStore` the same way `app_lib` will)

```python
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
```

- [ ] **Step 2: Run test to verify it passes already** (it exercises Tasks 1+3 integration; it should pass — this is the contract the wiring depends on)

Run: `pytest tests/test_app_lib.py -q`
Expected: PASS. (This task's remaining risk is Streamlit wiring, covered by `tests/test_smoke_app.py` in Step 4.)

- [ ] **Step 3: Rewire `app_lib.py` and `pages/1_Assumptions.py`**

In `app_lib.py`, add `import getpass` and replace the `overrides()` / `scenario_banner()` block (`app_lib.py:107-115`) with:

```python
AUTHOR = getpass.getuser()


@st.cache_resource
def get_store():
    from pipeline.scenarios import ScenarioStore
    return ScenarioStore(DATA / 'scenarios.db')


def overrides():
    store = get_store()
    return store.overrides_dict(store.draft_id(AUTHOR))


def set_override(block, territory, value, baseline_value, rationale=''):
    """Write a user-directed override to the draft scenario. Returns a warning
    string (large change) or None; raises ValueError if the value is blocked."""
    from pipeline.scenarios import validate_override
    ok, msg = validate_override(block, value, baseline_value)
    if not ok:
        raise ValueError(msg)
    store = get_store()
    store.set_override(store.draft_id(AUTHOR), block, territory, value,
                       baseline_value, rationale, 'user', AUTHOR)
    return msg


def clear_overrides():
    store = get_store()
    sid = store.draft_id(AUTHOR)
    for (block, territory) in list(store.overrides_dict(sid)):
        store.remove_override(sid, block, territory, AUTHOR)


def scenario_banner():
    n = len(overrides())
    if n:
        st.warning(f'SCENARIO (draft) — {n} assumption(s) modified from base. '
                   'Reset on the Assumptions page.', icon='⚠️')
```

In `pages/1_Assumptions.py`:
- Replace `ovr = app_lib.overrides()` reads as-is (shape unchanged).
- Replace the reset handler (`pages/1_Assumptions.py:26-28`) body `ovr.clear()` with `app_lib.clear_overrides()`.
- Wherever the page currently writes `ovr[(block, terr)] = value` after a widget edit, replace with `app_lib.set_override(block, terr, value, baseline_value)` inside `try/except ValueError as e: st.error(str(e))`, and `st.caption(warning)` when a warning string is returned. (`baseline_value` is the base assumptions value already displayed beside the widget on this page.)
- In the "Active overrides" table (`pages/1_Assumptions.py:186-189`), switch to `store.overrides_detail(...)` so Rationale and Origin columns show:

```python
if ovr:
    st.subheader('Active overrides')
    store = app_lib.get_store()
    detail = store.overrides_detail(store.draft_id(app_lib.AUTHOR))
    st.table(pd.DataFrame(detail)[['block', 'territory', 'baseline_value',
                                   'override_value', 'rationale', 'origin']])
```

- [ ] **Step 4: Run the full suite including the app smoke test**

Run: `pytest tests/ -q`
Expected: all pass (`test_smoke_app.py` exercises the pages headlessly and will catch wiring mistakes).

- [ ] **Step 5: Commit**

```bash
git add app_lib.py pages/1_Assumptions.py tests/test_app_lib.py
git commit -m "feat: persist overrides in draft scenario with rationale, origin, audit journal"
```

---

### Task 5: Scenario comparison

**Files:**
- Modify: `pipeline/scenarios.py` (append pure function)
- Test: `tests/test_scenarios.py` (append)

**Interfaces:**
- Consumes: `apply_overrides`, `back_solve` from `pipeline.pipe_create_model`; `ScenarioStore.overrides_dict`.
- Produces: `scenarios.compare_scenarios(assumptions, targets_by_territory, quarters_ahead, overrides_a, overrides_b, historic_floor=None) -> pd.DataFrame` — columns `Territory`, `Pipe_Create_Needed_A`, `Pipe_Create_Needed_B`, `Delta` (B − A). Pure: takes override dicts, not scenario ids, so it works for ephemeral what-ifs too.

- [ ] **Step 1: Write the failing test** (append to `tests/test_scenarios.py`)

```python
def test_compare_scenarios_delta():
    import pandas as pd
    from pipeline.scenarios import compare_scenarios
    base = pd.DataFrame([{
        'Booking_Team_Static': 'DACH',
        'Win_Rate': 0.40, 'In_Q_Win_Rate': 0.50, 'Pre_Q_Win_Rate': 0.40,
        'ASP': 100000.0,
        'Slip_Dist': {'0': 0.5, '1': 0.5},
        'Waterfall_Dist': {'0': 1.0},
        'Open_Pipe': 0.0,
    }])
    targets = {'DACH': 1_000_000.0}
    out = compare_scenarios(base, targets, 0, {}, {('In_Q_Win_Rate', 'DACH'): 0.25})
    row = out.iloc[0]
    # A: 1M / (0.5 * 0.50) = 4M ; B: 1M / (0.5 * 0.25) = 8M
    assert row['Pipe_Create_Needed_A'] == 4_000_000.0
    assert row['Pipe_Create_Needed_B'] == 8_000_000.0
    assert row['Delta'] == 4_000_000.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_scenarios.py -q -k compare`
Expected: FAIL — `ImportError: cannot import name 'compare_scenarios'`

- [ ] **Step 3: Implement** (append to `pipeline/scenarios.py`)

```python
def compare_scenarios(assumptions, targets_by_territory, quarters_ahead,
                      overrides_a, overrides_b, historic_floor=None):
    """Side-by-side asks for two override sets on the same baseline.
    Pure — pass ScenarioStore.overrides_dict(id) or an ephemeral dict."""
    from pipeline.pipe_create_model import apply_overrides, back_solve
    a = back_solve(apply_overrides(assumptions, overrides_a),
                   targets_by_territory, quarters_ahead, historic_floor)
    b = back_solve(apply_overrides(assumptions, overrides_b),
                   targets_by_territory, quarters_ahead, historic_floor)
    out = (a[['Territory', 'Pipe_Create_Needed']]
           .merge(b[['Territory', 'Pipe_Create_Needed']],
                  on='Territory', suffixes=('_A', '_B')))
    out['Delta'] = out['Pipe_Create_Needed_B'] - out['Pipe_Create_Needed_A']
    return out
```

- [ ] **Step 4: Run the full suite**

Run: `pytest tests/ -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add pipeline/scenarios.py tests/test_scenarios.py
git commit -m "feat: compare_scenarios side-by-side ask deltas"
```
