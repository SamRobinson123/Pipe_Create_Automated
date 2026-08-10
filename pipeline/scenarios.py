"""Named scenarios: override validation and a small SQLite store.
A scenario is nothing more than a named set of overrides layered on the
immutable data-computed baseline (see pipe_create_model.apply_overrides)."""
import sqlite3
from datetime import datetime, timezone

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
