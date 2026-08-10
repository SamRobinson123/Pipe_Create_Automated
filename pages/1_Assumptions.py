"""One card per assumption block: values, provenance (window, sample size,
rollup badge), and scenario override controls."""
import pandas as pd
import streamlit as st

import app_lib
from pipeline.pipe_create_model import TRAILING_QUARTERS_DEFAULT, SAMPLE_FLOOR_DEFAULT
from pipeline.synapse_pull import FACT_SQL, SNAP_SQL_TEMPLATE, BTS_SQL

st.set_page_config(page_title='Assumptions', layout='wide')
st.title('Assumptions')

data = app_lib.get_data()
if data is None:
    st.warning('No data cached — refresh from Synapse on the home page.')
    st.stop()

app_lib.freshness_stamps(data)
app_lib.scenario_banner()
base = app_lib.get_base_assumptions(data)
ovr = app_lib.overrides()

st.caption(f'All rates: trailing {TRAILING_QUARTERS_DEFAULT} quarters ending today. '
           '"Rolled up" = territory sample below floor; rate borrowed from Region/Geo.')

if ovr and st.button('Reset all overrides to base'):
    app_lib.clear_overrides()
    st.rerun()


def _apply(block, terr, value, baseline_value, rationale):
    """Stage one override on the draft scenario; surface block/warning inline."""
    try:
        warning = app_lib.set_override(block, terr, value, baseline_value, rationale)
    except ValueError as e:
        st.error(str(e))
        return
    if warning:
        st.caption(warning)

w = base.attrs.get('window', {})
sums = app_lib.pull_summaries(data)
FACT_FILTER_NOTES = (
    "Mandatory `sku_nacv_fact` filters: `Period_1` only (other periods duplicate "
    "rows); non-zero NACV; Product/Service/Platinum-support records; New Business/"
    "Expansion/Upsell/PS deal types; renewal/admin/duplicate stages excluded; "
    "non-selling teams (Account Management, Global) excluded.")

# --- Win Rate ---
st.subheader('Win Rate')
st.caption('In-Q = created and closed in the same quarter (mostly deals logged '
           'near signing — they win far more often). Pre-Q = pipe carried across '
           'quarters. The model uses the split rates; Blended is context only.')
wr = base[['Booking_Team_Static', 'In_Q_Win_Rate', 'Pre_Q_Win_Rate', 'Win_Rate',
           'Sample_Size', 'Rolled_Up']].copy()
st.dataframe(wr.style.format({'In_Q_Win_Rate': '{:.1%}', 'Pre_Q_Win_Rate': '{:.1%}',
                              'Win_Rate': '{:.1%}'}, na_rep='—'),
             use_container_width=True)
with st.expander('Override a territory win rate'):
    terr = st.selectbox('Territory', base['Booking_Team_Static'], key='wr_terr')
    row = base.loc[base['Booking_Team_Static'] == terr].iloc[0]
    cur_in = float(row['In_Q_Win_Rate']) if pd.notna(row['In_Q_Win_Rate']) else 0.0
    cur_pre = float(row['Pre_Q_Win_Rate']) if pd.notna(row['Pre_Q_Win_Rate']) else 0.0
    val_in = st.slider('In-Q win rate', 0.0, 1.0,
                       ovr.get(('In_Q_Win_Rate', terr), cur_in), 0.01, key='wr_in_val')
    val_pre = st.slider('Pre-Q win rate', 0.0, 1.0,
                        ovr.get(('Pre_Q_Win_Rate', terr), cur_pre), 0.01, key='wr_pre_val')
    why = st.text_input('Rationale (optional)', key='wr_why')
    if st.button('Apply', key='wr_apply'):
        if val_in != cur_in:
            _apply('In_Q_Win_Rate', terr, val_in, cur_in, why)
        if val_pre != cur_pre:
            _apply('Pre_Q_Win_Rate', terr, val_pre, cur_pre, why)
        st.rerun()

with st.expander('Show the math — Win Rate'):
    st.markdown(
        f"**Formula:** `Win_Rate = Won_Count / Decided_Count` over deals created "
        f"{w.get('window_start')} → {w.get('as_of')} "
        f"(trailing {w.get('trailing_quarters', TRAILING_QUARTERS_DEFAULT)} quarters), "
        "computed separately for **In-Q** deals (Create_Date and Close_Date in the "
        "same quarter) and **Pre-Q** deals (created in an earlier quarter).\n\n"
        "- **Decided** = Closed Won + Closed Lost only (deferred is pushed out, "
        "not decided), and the close date must be ≤ as-of (no look-ahead).\n"
        "- The back-solve uses **Pre-Q** for expected bookings from existing open "
        "pipe and **In-Q** for the new-create denominator — same split as the "
        "planning workbook's waterfall.\n"
        f"- Territories with fewer than {SAMPLE_FLOOR_DEFAULT} decided deals in a "
        "split borrow that split's pooled Region (or Geo) rate — the rollup-source "
        "column names the pool and the pool's counts are shown, so every rate is "
        "checkable as pool won ÷ pool decided.")
    ev = base[['Booking_Team_Static',
               'In_Q_Won_Count', 'In_Q_Decided_Count', 'In_Q_Rollup_Source',
               'In_Q_Pool_Won_Count', 'In_Q_Pool_Decided_Count', 'In_Q_Win_Rate',
               'Pre_Q_Won_Count', 'Pre_Q_Decided_Count', 'Pre_Q_Rollup_Source',
               'Pre_Q_Pool_Won_Count', 'Pre_Q_Pool_Decided_Count', 'Pre_Q_Win_Rate',
               'Won_Count', 'Decided_Count', 'Win_Rate']]
    st.dataframe(ev.style.format({'In_Q_Win_Rate': '{:.1%}', 'Pre_Q_Win_Rate': '{:.1%}',
                                  'Win_Rate': '{:.1%}'}, na_rep='—'),
                 use_container_width=True)
    st.markdown(f"**Source data** — `sku_nacv_fact` pull: {sums['fact']}. "
                f"{FACT_FILTER_NOTES} Rollup pools come from the territory mapping pull.")
    st.code(FACT_SQL, language='sql')
    st.code(BTS_SQL, language='sql')

# --- Slip ---
st.subheader('Slip (created pipe → resolution quarter)')
slip_rows = [{'Territory': r['Booking_Team_Static'],
              **{f'Q+{k}': v for k, v in sorted((r['Slip_Dist'] or {}).items())}}
             for _, r in base.iterrows() if isinstance(r['Slip_Dist'], dict)]
st.dataframe(pd.DataFrame(slip_rows), use_container_width=True)
with st.expander('Override a territory in-quarter slip (Q+0 bucket)'):
    terr = st.selectbox('Territory', base['Booking_Team_Static'], key='slip_terr')
    row = base.loc[base['Booking_Team_Static'] == terr].iloc[0]
    cur = (row['Slip_Dist'] or {}).get('0', 0.0) if isinstance(row['Slip_Dist'], dict) else 0.0
    val = st.slider('In-quarter %', 0.0, 1.0, ovr.get(('Slip_0', terr), cur), 0.01, key='slip_val')
    why = st.text_input('Rationale (optional)', key='slip_why')
    if st.button('Apply', key='slip_apply'):
        _apply('Slip_0', terr, val, cur, why)
        st.rerun()

with st.expander('Show the math — Slip'):
    st.markdown(
        "**Formula:** an opp's *create* is its first-ever appearance in the daily "
        "snapshot feed; its *resolution quarter* is the CloseDate on its final "
        "snapshot. `Q+k` = share of the territory's cohort resolving k quarters "
        f"after create, over cohorts created {w.get('window_start')} → "
        f"{w.get('as_of')}. First-seen is computed over the FULL feed before "
        "windowing, so opps that existed before the window can't be resurrected "
        "as new creates.\n\n`Slip_N` = cohort size behind each territory's distribution.")
    ev = base[['Booking_Team_Static', 'Slip_N']].dropna()
    st.dataframe(ev, use_container_width=True)
    st.markdown(f"**Source data** — daily snapshot pull: {sums['snap']}. "
                "One row per opp per day; duplicate (opp, day) rows are dropped on load.")
    st.code(SNAP_SQL_TEMPLATE.format(start='<pull start: today − 15 months − 14 days>'),
            language='sql')

# --- Waterfall ---
st.subheader('Waterfall (deal-cycle length of resolved deals)')
wf_rows = [{'Territory': r['Booking_Team_Static'],
            **{f'Q+{k}': v for k, v in sorted((r['Waterfall_Dist'] or {}).items())}}
           for _, r in base.iterrows() if isinstance(r['Waterfall_Dist'], dict)]
st.dataframe(pd.DataFrame(wf_rows), use_container_width=True)

with st.expander('Show the math — Waterfall'):
    st.markdown(
        "**Formula:** for resolved deals (won, lost, or deferred), `Q+k` = share "
        "closing k quarters after their Create_Date quarter, per territory, over "
        f"deals created {w.get('window_start')} → {w.get('as_of')} and closed by "
        "as-of (no look-ahead).\n\n`Waterfall_N` = resolved-deal count behind each "
        "territory's distribution.")
    ev = base[['Booking_Team_Static', 'Waterfall_N']].dropna()
    st.dataframe(ev, use_container_width=True)
    st.markdown(f"**Source data** — `sku_nacv_fact` pull: {sums['fact']}. {FACT_FILTER_NOTES}")
    st.code(FACT_SQL, language='sql')

# --- Mix ---
st.subheader('Mix Split ($-weighted, by Segment)')
mix_rows = [{'Territory': r['Booking_Team_Static'],
             **(r['Mix_Segment'] if isinstance(r['Mix_Segment'], dict) else {})}
            for _, r in base.iterrows()]
st.dataframe(pd.DataFrame(mix_rows), use_container_width=True)

with st.expander('Show the math — Mix Split'):
    st.markdown(
        "**Formula:** each segment's share = segment's created Product NACV ÷ "
        "territory's total created Product NACV (`Mix_Total_$`), over pipe created "
        f"{w.get('window_start')} → {w.get('as_of')}, any outcome so far.")
    ev = base[['Booking_Team_Static', 'Mix_Total_$']].dropna()
    st.dataframe(ev.style.format({'Mix_Total_$': '${:,.0f}'}), use_container_width=True)
    st.markdown(f"**Source data** — `sku_nacv_fact` pull: {sums['fact']}. {FACT_FILTER_NOTES}")
    st.code(FACT_SQL, language='sql')

# --- ASP ---
st.subheader('ASP (trailing avg deal size)')
st.dataframe(base[['Booking_Team_Static', 'ASP']]
             .style.format({'ASP': '${:,.0f}'}), use_container_width=True)
with st.expander('Override a territory ASP'):
    terr = st.selectbox('Territory', base['Booking_Team_Static'], key='asp_terr')
    cur = float(base.loc[base['Booking_Team_Static'] == terr, 'ASP'].iloc[0] or 0)
    val = st.number_input('ASP ($)', min_value=0.0, value=ovr.get(('ASP', terr), cur),
                          step=1000.0, key='asp_val')
    why = st.text_input('Rationale (optional)', key='asp_why')
    if st.button('Apply', key='asp_apply'):
        _apply('ASP', terr, val, cur, why)
        st.rerun()

with st.expander('Show the math — ASP'):
    st.markdown(
        "**Formula:** `ASP = ASP_Created_$ / ASP_Opp_Count` — total created Product "
        "NACV ÷ distinct opps, per territory, over pipe created "
        f"{w.get('window_start')} → {w.get('as_of')}. Every row is checkable: "
        "numerator ÷ denominator = the ASP shown above.")
    ev = base[['Booking_Team_Static', 'ASP_Created_$', 'ASP_Opp_Count', 'ASP']]
    st.dataframe(ev.style.format({'ASP_Created_$': '${:,.0f}', 'ASP': '${:,.0f}'},
                                 na_rep='—'), use_container_width=True)
    st.markdown(f"**Source data** — `sku_nacv_fact` pull: {sums['fact']}. {FACT_FILTER_NOTES}")
    st.code(FACT_SQL, language='sql')

if ovr:
    st.subheader('Active overrides')
    store = app_lib.get_store()
    detail = store.overrides_detail(store.draft_id(app_lib.AUTHOR))
    st.table(pd.DataFrame(detail)[['block', 'territory', 'baseline_value',
                                   'override_value', 'rationale', 'origin']])
