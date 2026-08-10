"""Shared helpers for the Streamlit pages: cached data access, scenario
overrides, and common UI chrome. Pure logic (apply_overrides) is testable
without Streamlit."""
import copy
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from pipeline.pipe_create_model import compute_assumptions
from pipeline.synapse_pull import load_cache
from pipeline.inputs import load_targets, load_headcount

ROOT = Path(__file__).parent
DATA = ROOT / 'data'
TARGETS_XLSX = ROOT / 'Targets.xlsx'
HEADCOUNT_XLSX = ROOT / 'Headcount.xlsx'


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


def overrides():
    return st.session_state.setdefault('overrides', {})


def scenario_banner():
    n = len(overrides())
    if n:
        st.warning(f'SCENARIO — {n} assumption(s) modified from base. '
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
