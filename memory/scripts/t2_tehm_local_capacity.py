"""Necessary capacity test for native trials; never an execution decision.

A possible pool still goes through the original complete-action and source gates.
No signature interpolation, source promotion, cross-turn cache, or new history.
"""
from t2_tehm_execution_policy import MIN_SOURCE_GROUPS

VERSION = 'tehm-low-overhead-v1'


def capacity_groups(units, index, excluded, situation):
    """Overestimate source capacity, returning None when context is undetermined.

    check/platform equality and source eligibility are required by the original
    exact selector too. We deliberately do NOT further filter by action, numeric
    parameter, signature or positive verifier details here: that could undercount
    a pool and suppress an otherwise valid native candidate. Counting >= the
    threshold conveys no approval; the original selector must still check it.
    """
    for key in ('check', 'platform'):
        field = situation.get(key)
        if not isinstance(field, str) or field in ('', 'None', 'UNKNOWN'):
            return None
    eligible = {
        unit['unit_id'] for unit in units
        if unit.get('source_eligible')
        and (unit.get('shared_label') or {}).get('admitted') is True
        and all((unit.get('raw_row', {}).get('situation') or {}).get(key)
                == situation[key] for key in ('check', 'platform'))
    }
    return sorted({
        entry['source_group'] for entry in index.get('entries', [])
        if entry.get('unit_id') in eligible
        and entry.get('ip_family') not in excluded
        and entry.get('source_group') and entry.get('ip_family')
    })
