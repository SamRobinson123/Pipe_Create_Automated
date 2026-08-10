# pages/4_Productivity.py
"""Pipe-create ask per rep vs each territory's historical per-rep production.
Flags asks above the territory's historical max."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.inputs import targets_for_quarter
from pipeline.pipe_create_model import (
    back_solve, compute_historic_floor, fq_label, to_quarter_col)

st.set_page_config(page_title='Productivity', layout='wide')
st.title('Productivity — Is the ask achievable?')

data = app_lib.get_data()
hc = app_lib.get_headcount_df()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
if hc is None:
    st.error('Headcount.xlsx not found at repo root. Expected columns: '
             "Geo, Region, Territory, then quarter columns like \"Q3'26\".")
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

assumptions = app_lib.apply_overrides(app_lib.get_base_assumptions(data),
                                      app_lib.overrides())
targets_df = app_lib.get_targets_df()

# Historical per-rep creates: quarterly created $ per territory / that quarter's headcount.
fact = data['fact']
hist = fact.assign(Create_Q=to_quarter_col(fact['Create_Date']))
hist_q = (hist.groupby(['Booking_Team_Static', 'Create_Q'])['Product_NACV']
          .sum().rename('Created_$').reset_index())

def hc_label(create_q):        # '2026Q3' -> "Q3'26"
    return f"Q{create_q[5]}'{create_q[2:4]}"

hc_long = hc.melt(id_vars=['Geo', 'Region', 'Territory'],
                  var_name='HC_Q', value_name='Reps')
hist_q['HC_Q'] = hist_q['Create_Q'].map(hc_label)
hist_q = hist_q.merge(hc_long[['Territory', 'HC_Q', 'Reps']],
                      left_on=['Booking_Team_Static', 'HC_Q'],
                      right_on=['Territory', 'HC_Q'], how='inner')
hist_q['Per_Rep_$'] = hist_q['Created_$'] / hist_q['Reps'].replace(0, pd.NA)
hist_max = hist_q.groupby('Booking_Team_Static')['Per_Rep_$'].max().rename('Hist_Max_Per_Rep')

this_q = pd.Timestamp.today().to_period('Q').start_time
for i in range(4):
    q_start = this_q + pd.DateOffset(months=3 * i)
    label = fq_label(q_start)
    st.subheader(label)
    targets = (targets_for_quarter(targets_df, q_start)
               if targets_df is not None else {})
    if not targets:
        st.markdown('**—** _No targets for this quarter._')
        continue
    floor = compute_historic_floor(data['fact'], q_start)
    res = back_solve(assumptions, targets, quarters_ahead=i, historic_floor=floor)
    hc_q_label = f"Q{(q_start.month - 1) // 3 + 1}'{q_start.year % 100}"
    reps = (hc_long[hc_long['HC_Q'] == hc_q_label]
            .set_index('Territory')['Reps'])
    view = (res.set_index('Territory')[['Pipe_Create_Needed']]
            .join(reps).join(hist_max))
    view['Ask_Per_Rep'] = view['Pipe_Create_Needed'] / view['Reps'].replace(0, pd.NA)
    view['Exceeds_Hist_Max'] = view['Ask_Per_Rep'] > view['Hist_Max_Per_Rep']
    st.dataframe(view.style.format({
        'Pipe_Create_Needed': '${:,.0f}', 'Reps': '{:,.1f}',
        'Hist_Max_Per_Rep': '${:,.0f}', 'Ask_Per_Rep': '${:,.0f}',
    }, na_rep='—').apply(
        lambda r: ['background-color: #ffcccc' if r.get('Exceeds_Hist_Max') else ''] * len(r),
        axis=1), use_container_width=True)
    n_flag = int(view['Exceeds_Hist_Max'].fillna(False).sum())
    if n_flag:
        st.caption(f'⚠ {n_flag} territories asked to exceed their historical '
                   'max per-rep pipe production.')
