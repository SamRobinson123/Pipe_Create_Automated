"""Named scenarios: override validation and a small SQLite store.
A scenario is nothing more than a named set of overrides layered on the
immutable data-computed baseline (see pipe_create_model.apply_overrides)."""

RATE_BLOCKS = ('Win_Rate', 'In_Q_Win_Rate', 'Pre_Q_Win_Rate', 'Slip_0', 'Waterfall_0')
VALID_BLOCKS = RATE_BLOCKS + ('ASP',)
WARN_REL_CHANGE = 0.5  # warn above ±50% relative change vs baseline


def validate_override(block, value, baseline_value):
    """Returns (ok, message). ok=False blocks the write; ok=True with a
    message is a warning the caller should surface."""
    if block not in VALID_BLOCKS:
        return False, f'Unknown block {block!r}; expected one of {VALID_BLOCKS}'
    if block in RATE_BLOCKS and not (0 < value < 1):
        return False, f'{block} must be between 0 and 1 (exclusive), got {value}'
    if block == 'ASP' and value <= 0:
        return False, f'ASP must be positive, got {value}'
    if baseline_value:
        rel = (value - baseline_value) / baseline_value
        if abs(rel) > WARN_REL_CHANGE:
            return True, f'{block} changed {rel:+.0%} vs baseline {baseline_value:g} — double-check'
    return True, None
