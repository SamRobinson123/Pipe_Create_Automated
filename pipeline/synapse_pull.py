# pipeline/synapse_pull.py
"""Synapse pulls -> local parquet cache. The app/CLI render from cache only;
refresh is explicit (~2 min, needs az login + VPN).

Cached frame contracts:
  fact: Opportunity_id, Booking_Team_Static, StageName, Segment, Source,
        Product_NACV, Create_Date, Close_Date
  snap: Opp_Id, snapshot_date, Bookings_Team_static, CloseDate, Total_NACV,
        Stage_Pipe_Category (per-snapshot stage bucket: 'Early Stage'/'Late Stage'/
        'Meeting'/'Pending' (open), 'Won'/'Lost' (resolved), needed by the back-test
        engine)
  bts:  Bookings_Team_Static, BTS_Region, BTS_Geo, BTS_Territory
"""
import json
import os
import struct
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyodbc
from azure.identity import AzureCliCredential
from dotenv import load_dotenv

ROOT = Path(__file__).parent.parent
load_dotenv(ROOT / '.env')

SQL_COPT_SS_ACCESS_TOKEN = 1256

# Mandatory sku_nacv_fact filters — omitting any one returns garbage rows
# (see gtm-context/gtm/context/tables/sku-nacv-fact.md).
FACT_SQL = """
SELECT
    N.Opportunity_id,
    N.Booking_Team_Static,
    N.StageName,
    N.Segment,
    CASE WHEN N.Opportunity_Source_Logic = 'Lead Sourced' THEN 'Marketing Sourced'
         ELSE N.Opportunity_Source_Logic END AS Source,
    N.NACV_USD - N.Uplift_USD AS Product_NACV,
    N.Stage_1_Start_Date_Corrected AS Create_Date,
    N.Opp_Closed_Date AS Close_Date
FROM [src].[sku_nacv_fact] AS N
WHERE N.Period               = 'Period_1'
  AND N.NACV_USD            != 0
  AND N.Record_Type         IN ('Product','Service','Platinum support')
  AND N.Deal_Type           IN ('New Business','Expansion','Upsell','Professional services')
  AND N.Booking_Team_Static NOT IN ('Account Management','Global','QAS Account Management')
  AND N.Booking_Team_Static IS NOT NULL
  AND N.StageName           NOT IN (
      'Closed - Duplicate','Stage 6 - Closed - Admin','Stage 7 - Churned',
      'Opportunity Rejected','Stage 0 - Renewal Outreach Not Started','0 - First Interaction'
  )
"""

SNAP_SQL_TEMPLATE = """
SELECT
    snap.Opp_Id,
    snap.snapshot_date,
    snap.Bookings_Team_static,
    snap.CloseDate,
    snap.Total_NACV,
    snap.Stage_Pipe_Category
FROM [rep].[trf_opp_daily_snapshot_new] snap
WHERE snap.snapshot_date >= '{start}'
"""

BTS_SQL = """
SELECT Bookings_Team_Static, BTS_Region, BTS_Geo, BTS_Territory
FROM [sharepoint].[Map_Booking_Team_Static_live]
WHERE ActiveTeam = 'Active'
"""


def get_conn():
    # az login supplies auth; the ODBC driver has no "use the CLI's cached login"
    # mode, so fetch the token and hand it to pyodbc directly.
    token = AzureCliCredential().get_token('https://database.windows.net/.default').token
    token_bytes = token.encode('utf-16-le')
    token_struct = struct.pack(f'<I{len(token_bytes)}s', len(token_bytes), token_bytes)
    return pyodbc.connect(os.environ['SYNAPSE_CONN_STR'],
                          attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct})


def refresh_all(data_dir):
    data_dir = Path(data_dir)
    data_dir.mkdir(exist_ok=True)
    # 5 quarters + buffer (project owner decision, 2026-08-07): covers the slip
    # block's usable trailing history; back-testing is scoped to the prior
    # quarter only.
    snap_start = (pd.Timestamp.today().normalize()
                  - pd.DateOffset(months=15)
                  - pd.Timedelta(days=14)).strftime('%Y-%m-%d')

    with get_conn() as conn:
        fact = pd.read_sql(FACT_SQL, conn)
        snap = pd.read_sql(SNAP_SQL_TEMPLATE.format(start=snap_start), conn)
        bts = pd.read_sql(BTS_SQL, conn)

    # pyodbc date columns arrive as datetime.date objects — convert before caching.
    for col in ('Create_Date', 'Close_Date'):
        fact[col] = pd.to_datetime(fact[col])
    for col in ('snapshot_date', 'CloseDate'):
        snap[col] = pd.to_datetime(snap[col])

    # Store sorted by snapshot_date — load_cache and the per-opp first/last
    # reductions in pipe_create_model rely on this order to skip re-sorting 32M rows.
    snap = snap.sort_values('snapshot_date', ignore_index=True)
    snap = _snap_categoricals(snap)

    fact.to_parquet(data_dir / 'fact.parquet', index=False)
    snap.to_parquet(data_dir / 'snapshots.parquet', index=False)
    bts.to_parquet(data_dir / 'territory_map.parquet', index=False)
    meta = {'pulled_at': datetime.now(timezone.utc).isoformat()}
    (data_dir / 'meta.json').write_text(json.dumps(meta))
    return meta


def _snap_categoricals(snap):
    # The snapshot frame is huge (32M+ rows) but its string columns have few
    # distinct values — category dtype cuts RAM ~10x and speeds every
    # downstream filter/groupby. No-op if already categorical.
    for col in ('Opp_Id', 'Bookings_Team_static', 'Stage_Pipe_Category'):
        snap[col] = snap[col].astype('category')
    return snap


def load_cache(data_dir):
    data_dir = Path(data_dir)
    if not (data_dir / 'meta.json').exists():
        return None
    meta = json.loads((data_dir / 'meta.json').read_text())
    snap = pd.read_parquet(data_dir / 'snapshots.parquet')
    # Sorted + categorical contract: refresh_all writes the frame pre-sorted
    # with category dtypes (parquet round-trips them), so on a current cache
    # both fixups below are no-ops. A pre-migration cache pays them ONCE —
    # migrate_cache() rewrites it in the new format.
    if not snap['snapshot_date'].is_monotonic_increasing:
        snap = snap.sort_values('snapshot_date', ignore_index=True)
    snap = _snap_categoricals(snap)
    return {
        'fact': pd.read_parquet(data_dir / 'fact.parquet'),
        'snap': snap,
        'bts': pd.read_parquet(data_dir / 'territory_map.parquet'),
        'pulled_at': meta['pulled_at'],
    }


def migrate_cache(data_dir):
    """One-time rewrite of an old cache into the sorted+categorical format so
    load_cache never pays the ~50s sort/convert again. Safe to re-run."""
    data_dir = Path(data_dir)
    snap = pd.read_parquet(data_dir / 'snapshots.parquet')
    if not snap['snapshot_date'].is_monotonic_increasing:
        snap = snap.sort_values('snapshot_date', ignore_index=True)
    snap = _snap_categoricals(snap)
    snap.to_parquet(data_dir / 'snapshots.parquet', index=False)


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'migrate':
        migrate_cache(ROOT / 'data')
        print('cache migrated to sorted+categorical format')
