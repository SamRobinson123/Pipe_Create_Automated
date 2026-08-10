# pages/2_Forward_Targets.py
"""Pipe-create needed, current quarter + 3 out, expandable Geo -> Region ->
Territory. Missing targets show '—', never $0 (UI rule — the CLI keeps $0)."""
import io

import pandas as pd
import streamlit as st

import app_lib
from pipeline.inputs import targets_for_quarter
from pipeline.pipe_create_model import back_solve, compute_historic_floor, fq_label

st.set_page_config(page_title='Forward Targets', layout='wide')
st.title('Forward Targets')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()
app_lib.freshness_stamps(data)
app_lib.scenario_banner()

targets_df = app_lib.get_targets_df()
if targets_df is None:
    st.error('Targets.xlsx not found at the repo root. Expected columns: '
             'Geo, Territory, Product, then monthly date columns.')
    st.stop()

assumptions = app_lib.apply_overrides(app_lib.get_base_assumptions(data),
                                      app_lib.overrides())
bts = data['bts']
geo_map = bts.set_index('Bookings_Team_Static')[['BTS_Geo', 'BTS_Region']]

this_q = pd.Timestamp.today().to_period('Q').start_time
export_frames = []

for i in range(4):
    q_start = this_q + pd.DateOffset(months=3 * i)
    label = fq_label(q_start)
    targets = targets_for_quarter(targets_df, q_start)
    st.subheader(label)
    if not targets:
        st.markdown('**—** _No targets loaded for this quarter '
                    '(Targets.xlsx does not cover it). Not zero — unknown._')
        continue
    floor = compute_historic_floor(data['fact'], q_start)
    res = back_solve(assumptions, targets, quarters_ahead=i, historic_floor=floor)
    res = res.merge(geo_map, left_on='Territory', right_index=True, how='left')
    res[['BTS_Geo', 'BTS_Region']] = res[['BTS_Geo', 'BTS_Region']].fillna('Unassigned')

    total = res['Pipe_Create_Needed'].dropna().sum()
    opps = res['Implied_Opp_Count'].dropna().sum()
    floor_bound = ((res['Pipe_Create_Needed'] == res['Historic_Floor']) &
                   (res['Historic_Floor'] > res['Pipe_Create_Raw'])).sum()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric('Total Pipe Create Needed', f'${total:,.0f}')
    c2.metric('Implied Opp Count', f'{opps:,.0f}')
    c3.metric('Territories with targets', len(res))
    c4.metric('Floor-bound territories', f'{floor_bound:,.0f}')

    for geo, geo_df in res.groupby('BTS_Geo'):
        with st.expander(f"{geo} — ${geo_df['Pipe_Create_Needed'].dropna().sum():,.0f}"):
            show = geo_df[['BTS_Region', 'Territory', 'Bookings_Target',
                           'Expected_Bookings_From_Open_Pipe', 'Bookings_Gap',
                           'Historic_Floor', 'Pipe_Create_Raw',
                           'Pipe_Create_Needed', 'Implied_Opp_Count']]
            st.dataframe(show.style.format({
                'Bookings_Target': '${:,.0f}',
                'Expected_Bookings_From_Open_Pipe': '${:,.0f}',
                'Bookings_Gap': '${:,.0f}',
                'Historic_Floor': '${:,.0f}',
                'Pipe_Create_Raw': '${:,.0f}',
                'Pipe_Create_Needed': '${:,.0f}',
                'Implied_Opp_Count': '{:,.0f}',
            }, na_rep='—'), use_container_width=True)
    export_frames.append(res.assign(Quarter=label))

# Cached so the (slow) openpyxl serialization doesn't run on every rerun —
# only when the underlying result frames actually change.
@st.cache_data
def _export_xlsx(df):
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    return buf.getvalue()


if export_frames:
    st.download_button('Download all quarters (xlsx)',
                       _export_xlsx(pd.concat(export_frames)),
                       file_name='pipe_create_targets.xlsx')
