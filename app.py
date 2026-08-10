"""Pipe Create Targets — entry page. Run: streamlit run app.py"""
import streamlit as st

import app_lib
from pipeline.synapse_pull import refresh_all

st.set_page_config(page_title='Pipe Create Targets', layout='wide')
st.title('Pipe Create Target Model')

data = app_lib.get_data()

if data is None:
    st.info('No data cached yet. Refresh from Synapse to get started '
            '(requires az login + VPN, ~2 minutes).')
else:
    app_lib.freshness_stamps(data)
    app_lib.scenario_banner()
    st.markdown(
        '- **Executive Summary** — the workbook pipe waterfall, computed live\n'
        '- **Assumptions** — every rate the model uses, with provenance and scenario controls\n'
        '- **Forward Targets** — pipe-create needed, current quarter + 3 out\n'
        '- **Back-Test** — replay closed quarters vs actuals\n'
        '- **Productivity** — per-rep feasibility vs headcount')

if st.button('Refresh from Synapse'):
    try:
        with st.spinner('Pulling from Synapse (~2 min)...'):
            refresh_all(app_lib.DATA)
        st.cache_data.clear()
        st.rerun()
    except Exception as e:   # keep serving the old cache on failure
        st.error(f'Refresh failed — still showing previous data. Error: {e}')
