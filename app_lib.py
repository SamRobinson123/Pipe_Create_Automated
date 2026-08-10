"""Shared helpers for the Streamlit pages: cached data access, scenario
overrides, and common UI chrome. Pure logic (apply_overrides) is testable
without Streamlit."""
import getpass
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from pipeline.pipe_create_model import compute_assumptions, apply_overrides  # noqa: F401 — re-export for pages
from pipeline.synapse_pull import load_cache
from pipeline.inputs import load_targets, load_headcount

ROOT = Path(__file__).parent
DATA = ROOT / 'data'
TARGETS_XLSX = ROOT / 'Targets.xlsx'
HEADCOUNT_XLSX = ROOT / 'Headcount.xlsx'


# cache_resource, NOT cache_data: cache_data unpickles a fresh copy of the
# multi-GB snapshot frame on every rerun (~6s per widget click). cache_resource
# returns the same objects by reference — pages must treat the frames as
# read-only (they already do; anything derived goes through .copy()/.assign()).
@st.cache_resource(show_spinner='Loading cached data...')
def _load_cache_cached(cache_buster):
    return load_cache(DATA)


def get_data():
    meta = DATA / 'meta.json'
    buster = meta.stat().st_mtime if meta.exists() else 0
    return _load_cache_cached(buster)


@st.cache_data(show_spinner='Computing assumptions...')
def _assumptions_cached(pulled_at, as_of):
    # Reuse the already-loaded frames — re-reading parquet here transiently
    # held a second multi-GB snapshot copy in memory.
    cache = get_data()
    return compute_assumptions(cache['fact'], cache['snap'], cache['bts'], as_of)


def get_base_assumptions(data):
    as_of = pd.Timestamp.today().normalize()
    return _assumptions_cached(data['pulled_at'], as_of)


# mtime keys the cache so editing the Excel file busts it on the next rerun.
@st.cache_data
def _targets_cached(mtime):
    return load_targets(TARGETS_XLSX)


def get_targets_df():
    return (_targets_cached(TARGETS_XLSX.stat().st_mtime)
            if TARGETS_XLSX.exists() else None)


@st.cache_data
def _headcount_cached(mtime):
    return load_headcount(HEADCOUNT_XLSX)


def get_headcount_df():
    return (_headcount_cached(HEADCOUNT_XLSX.stat().st_mtime)
            if HEADCOUNT_XLSX.exists() else None)


def pull_summaries(data):
    """One-line description of each cached pull, for the provenance expanders."""
    fact, snap, bts = data['fact'], data['snap'], data['bts']
    return {
        'fact': (f"{len(fact):,} rows, {fact['Opportunity_id'].nunique():,} distinct opps, "
                 f"created {fact['Create_Date'].min():%Y-%m-%d} → {fact['Create_Date'].max():%Y-%m-%d}"),
        'snap': (f"{len(snap):,} rows, {snap['Opp_Id'].nunique():,} distinct opps, "
                 f"snapshots {snap['snapshot_date'].min():%Y-%m-%d} → {snap['snapshot_date'].max():%Y-%m-%d}"),
        'bts': f"{len(bts):,} active team mappings",
    }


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


def freshness_stamps(data):
    cols = st.columns(3)
    cols[0].caption(f"Synapse data: {data['pulled_at'][:16]} UTC")
    for c, p, label in ((cols[1], TARGETS_XLSX, 'Targets.xlsx'),
                       (cols[2], HEADCOUNT_XLSX, 'Headcount.xlsx')):
        if p.exists():
            m = datetime.fromtimestamp(p.stat().st_mtime).strftime('%Y-%m-%d %H:%M')
            c.caption(f'{label}: modified {m}')
        else:
            c.caption(f'{label}: ⚠ missing')
