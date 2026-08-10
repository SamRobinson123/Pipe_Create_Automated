# pages/3_Back_Test.py
"""Replay the prior (most recently closed) quarter as of its day 1 and compare
vs actuals. Scope is PRIOR QUARTER ONLY (project-owner decision) — no
quarter picker. Quarters without Targets.xlsx coverage show prediction-vs-
actual bookings only, with an explicit note (no fake zeros)."""
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

import app_lib
from pipeline.backtest import replay_quarter, PRE_QUARTER_BUFFER_DAYS
from pipeline.inputs import targets_for_quarter
from pipeline.pipe_create_model import fq_label

HISTORY_PATH = Path(__file__).parent.parent / 'data' / 'backtest_history.parquet'

st.set_page_config(page_title='Back-Test', layout='wide')
st.title('Back-Test — Model vs Actual')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

snap = data['snap']

# Scope: prior quarter only. q_start is the start of the quarter immediately
# before the current one (e.g. if today is in Q3'26, q_start is Q2'26 start).
q_start = (pd.Timestamp.today().to_period('Q').start_time
           - pd.DateOffset(months=3))

# Guard: need enough pre-quarter snapshot history to build day-1 assumptions
# and open pipe (buffer-aware first-seen logic needs a runway before day 1).
min_snap = snap['snapshot_date'].min()
# +1: the buffer plus the day-1 anchor itself.
if min_snap > (q_start - pd.Timedelta(days=PRE_QUARTER_BUFFER_DAYS + 1)):
    st.info('Not enough snapshot history to back-test the prior quarter yet.')
    st.stop()

choice = fq_label(q_start)
st.subheader(f'Replaying {choice} as of day 1')

targets_df = app_lib.get_targets_df()
targets = targets_for_quarter(targets_df, q_start) if targets_df is not None else {}

# Cached: the replay reduces the full snapshot frame several times and is far
# too slow to re-run on every widget interaction (e.g. the Store button below).
# Keyed on (pulled_at, q_start, targets); frames come from the shared
# cache_resource loader inside, so they aren't hashed.
@st.cache_data(show_spinner='Replaying as of day 1...')
def _replay_cached(pulled_at, q_start, targets):
    d = app_lib.get_data()
    return replay_quarter(q_start, d['fact'], d['snap'], d['bts'], targets)


result = _replay_cached(data['pulled_at'], q_start, targets)

act = result['actuals']
pred = result['prediction']

st.subheader('Actuals')
st.dataframe(act.style.format({
    'Actual_Created_$': '${:,.0f}', 'Actual_Bookings_From_Creates_$': '${:,.0f}',
    'In_Quarter_Conversion': '{:.1%}', 'Actual_Needed_Pipe': '${:,.0f}',
}, na_rep='—'), use_container_width=True)

if targets:
    st.subheader('Model prediction (day-1 replay) vs actual')
    comp = (pred.set_index('Territory')[['Pipe_Create_Raw', 'Historic_Floor',
                                         'Pipe_Create_Needed']]
            .rename(columns={'Pipe_Create_Needed': 'Model_Predicted_Needed'})
            .join(act[['Actual_Created_$', 'Actual_Needed_Pipe']], how='outer'))
    comp['Miss_%'] = ((comp['Model_Predicted_Needed'] - comp['Actual_Needed_Pipe'])
                      / comp['Actual_Needed_Pipe'])
    st.dataframe(comp.style.format({
        'Pipe_Create_Raw': '${:,.0f}', 'Historic_Floor': '${:,.0f}',
        'Model_Predicted_Needed': '${:,.0f}', 'Actual_Created_$': '${:,.0f}',
        'Actual_Needed_Pipe': '${:,.0f}', 'Miss_%': '{:+.0%}',
    }, na_rep='—'), use_container_width=True)

    st.subheader('Error decomposition')
    st.caption('Conversion_Error: how much of the miss disappears when the model '
               'uses the ACTUAL in-quarter conversion. Residual_Error: what remains '
               '(mix/target-shape effects). Large conversion error = the slip/win-rate '
               'blocks are the noisy ones — the evidence for/against upgrading a block.')
    dec = result['decomposition']
    if not dec.empty:
        st.dataframe(dec.set_index('Territory').style.format('${:,.0f}', na_rep='—'),
                     use_container_width=True)
else:
    st.info(f'Targets.xlsx does not cover {choice} — showing actuals and replayed '
            'assumptions only; target/gap framing unavailable (not zero — unknown).')

with st.expander('Replayed assumptions (as of day 1 — no look-ahead)'):
    st.dataframe(result['assumptions'][
        ['Booking_Team_Static', 'In_Q_Win_Rate', 'Pre_Q_Win_Rate', 'Win_Rate',
         'Sample_Size', 'Rolled_Up', 'ASP', 'Open_Pipe']
    ].style.format({'In_Q_Win_Rate': '{:.1%}', 'Pre_Q_Win_Rate': '{:.1%}',
                    'Win_Rate': '{:.1%}', 'ASP': '${:,.0f}', 'Open_Pipe': '${:,.0f}'},
                   na_rep='—'), use_container_width=True)

if targets:
    if st.button('Store this replay in history'):
        # Per-territory grain: one row per territory so history preserves the
        # mix, not just the quarter total.
        rows = (pred.set_index('Territory')[['Pipe_Create_Needed']]
                .rename(columns={'Pipe_Create_Needed': 'Model_Predicted_Needed'})
                .join(act[['Actual_Needed_Pipe', 'Actual_Created_$']], how='outer')
                .rename(columns={'Actual_Created_$': 'Actual_Created'})
                .reset_index())
        rows['Miss_Pct'] = ((rows['Model_Predicted_Needed'] - rows['Actual_Needed_Pipe'])
                            / rows['Actual_Needed_Pipe']).where(
                            rows['Actual_Needed_Pipe'].notna() & (rows['Actual_Needed_Pipe'] != 0))
        rows['Quarter'] = choice
        rows['Stored_At'] = datetime.now(timezone.utc).isoformat()
        rows = rows[['Quarter', 'Territory', 'Model_Predicted_Needed',
                     'Actual_Needed_Pipe', 'Actual_Created', 'Miss_Pct', 'Stored_At']]
        if HISTORY_PATH.exists():
            history = pd.read_parquet(HISTORY_PATH)
            history = history[history['Quarter'] != choice]
            history = pd.concat([history, rows], ignore_index=True)
        else:
            history = rows
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        history.to_parquet(HISTORY_PATH, index=False)
        st.success(f'Stored {choice} in back-test history.')

st.subheader('History')
st.caption('History is stored in data/backtest_history.parquet (tracked in git).')
if HISTORY_PATH.exists():
    history = pd.read_parquet(HISTORY_PATH)
    st.dataframe(history.style.format({
        'Model_Predicted_Needed': '${:,.0f}', 'Actual_Needed_Pipe': '${:,.0f}',
        'Actual_Created': '${:,.0f}', 'Miss_Pct': '{:+.0%}',
    }, na_rep='—'), use_container_width=True)
    # Chart stays one bar per quarter: aggregate territories to totals first.
    by_q = history.groupby('Quarter')[['Model_Predicted_Needed', 'Actual_Needed_Pipe']].sum()
    by_q['Miss_Pct'] = ((by_q['Model_Predicted_Needed'] - by_q['Actual_Needed_Pipe'])
                        / by_q['Actual_Needed_Pipe']).where(by_q['Actual_Needed_Pipe'] != 0)
    st.bar_chart(by_q['Miss_Pct'])
else:
    st.caption('No stored back-tests yet — store the prior-quarter replay above to start '
               'accumulating the accuracy trend.')
