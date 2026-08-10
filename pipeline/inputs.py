"""Excel input loaders. Files arrive from finance as Excel — read directly, no conversion.
Territory keys carry stray whitespace in the source files; strip on load, always."""
import datetime
import pandas as pd


def load_targets(path):
    raw = pd.read_excel(path).dropna(axis=1, how='all')
    raw['Territory'] = raw['Territory'].str.strip()
    # Excel date headers arrive as datetime.datetime, NOT pd.Timestamp —
    # isinstance(c, pd.Timestamp) matches nothing here.
    month_cols = [c for c in raw.columns if isinstance(c, datetime.datetime)]
    long = raw.melt(id_vars=['Territory', 'Product'], value_vars=month_cols,
                    var_name='Month', value_name='Target').dropna(subset=['Target'])
    long['Month'] = pd.to_datetime(long['Month'])
    return long[['Territory', 'Product', 'Month', 'Target']]


def targets_for_quarter(targets_df, quarter_start):
    start = pd.Timestamp(quarter_start)
    months = [start + pd.DateOffset(months=i) for i in range(3)]
    df = targets_df[targets_df['Month'].isin(months)]
    if df.empty:
        return {}
    return df.groupby('Territory')['Target'].sum().to_dict()


def load_headcount(path):
    df = pd.read_excel(path).dropna(axis=1, how='all')
    df['Territory'] = df['Territory'].str.strip()
    return df
