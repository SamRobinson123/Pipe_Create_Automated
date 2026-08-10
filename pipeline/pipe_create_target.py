# pipeline/pipe_create_target.py
"""CLI: total pipe-create needed, current quarter + 3 out.
Thin wrapper over pipe_create_model — all logic lives there.
Uses the parquet cache when present; pulls fresh otherwise (needs az login)."""
from pathlib import Path

import pandas as pd

from pipeline.pipe_create_model import (
    back_solve, compute_assumptions, compute_historic_floor, fq_label)
from pipeline.inputs import load_targets, targets_for_quarter
from pipeline.synapse_pull import load_cache, refresh_all

ROOT = Path(__file__).parent.parent
DATA = ROOT / 'data'


def main():
    cache = load_cache(DATA)
    if cache is None:
        print('No cache found — pulling from Synapse (needs az login, ~2 min)...')
        refresh_all(DATA)
        cache = load_cache(DATA)
    print(f"Data as of: {cache['pulled_at']}")

    as_of = pd.Timestamp.today().normalize()
    assumptions = compute_assumptions(cache['fact'], cache['snap'], cache['bts'], as_of)
    targets_df = load_targets(ROOT / 'Targets.xlsx')

    this_q = pd.Timestamp.today().to_period('Q').start_time
    print()
    print(f"{'Quarter':<12}{'Total Pipe Create Needed':>28}")
    print('-' * 40)
    for i in range(4):
        q_start = this_q + pd.DateOffset(months=3 * i)
        targets = targets_for_quarter(targets_df, q_start)
        floor = compute_historic_floor(cache['fact'], q_start)
        result = back_solve(assumptions, targets, quarters_ahead=i, historic_floor=floor)
        total = result['Pipe_Create_Needed'].dropna().sum() if not result.empty else 0.0
        print(f"{fq_label(q_start):<12}${total:>27,.0f}")


if __name__ == '__main__':
    main()
