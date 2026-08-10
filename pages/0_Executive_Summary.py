"""Executive summary — the workbook's pipe-waterfall table, computed live.
Mirrors 'Executive Summary' in Pipeline Creation Quarter Product V20.xlsm."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.exec_summary import compute_exec_summary

st.set_page_config(page_title='Executive Summary', layout='wide')
st.title('Executive Summary')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

bts = data['bts']
c1, c2 = st.columns(2)
geo = c1.selectbox('Geo', ['All'] + sorted(bts['BTS_Geo'].dropna().unique()))
terr_opts = bts if geo == 'All' else bts[bts['BTS_Geo'] == geo]
terr = c2.selectbox('Territory',
                    ['All'] + sorted(terr_opts['Bookings_Team_Static']))

fy_start = pd.Timestamp(f'{pd.Timestamp.today().year}-01-01')


# Frames come from the shared cache_resource loader inside; the cache key is
# (pulled_at, filters, override count) so filter/override changes recompute.
@st.cache_data(show_spinner='Computing executive summary...')
def _table(pulled_at, geo, terr, n_overrides):
    d = app_lib.get_data()
    b = d['bts']
    teams = set(b['Bookings_Team_Static'])
    if geo != 'All':
        teams = set(b.loc[b['BTS_Geo'] == geo, 'Bookings_Team_Static'])
    if terr != 'All':
        teams = {terr}
    a = app_lib.apply_overrides(app_lib.get_base_assumptions(d), app_lib.overrides())
    a = a[a['Booking_Team_Static'].isin(teams)]
    fact = d['fact'][d['fact']['Booking_Team_Static'].isin(teams)]
    snap = d['snap'][d['snap']['Bookings_Team_static'].isin(teams)]
    t = app_lib.get_targets_df()
    if t is not None:
        t = t[t['Territory'].isin(teams)]
    return compute_exec_summary(fact, snap, b, t, a, fy_start,
                                as_of=pd.Timestamp.today().normalize())


tbl = _table(data['pulled_at'], geo, terr, len(app_lib.overrides()))
fy = fy_start.year % 100
show = tbl.rename(columns={c: (f'FY{fy}/{c}' if c != 'FY' else f'FY{fy}')
                           for c in tbl.columns})
money = show.drop(index='Required (Blended) Win Rate')
st.dataframe(money.style.format('${:,.0f}', na_rep='—'),
             use_container_width=True, height=560)
wr = show.loc[['Required (Blended) Win Rate']]
st.dataframe(wr.style.format('{:.1%}', na_rep='—'), use_container_width=True)

st.caption('Required (Blended) Win Rate = Bookings Target ÷ Total Pipe — the rate '
           'the ask implies, not the historical rate. '
           'Pull-In counts only creates within the cached snapshot window '
           '(~5 quarters); earlier creates are not visible to the app. '
           'Elapsed quarters show actual creates; the current and future quarters '
           'show the model ask.')
for k, v in app_lib.pull_summaries(data).items():
    st.caption(f'{k}: {v}')
