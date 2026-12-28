"""ASAP7 STA inputs use ps. Convert once when writing PPA, recheck at signoff.

Clock support is limited to the registered single-clock SDC template. It
requires one literal "set clk_period <ps>" and one "create_clock -period"
using that variable or the same literal. No Tcl evaluation or clock inference.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

FINISH_TIMING = {
    'setup_wns': 'finish__timing__setup__ws',
    'setup_tns': 'finish__timing__setup__tns',
    'hold_wns': 'finish__timing__hold__ws',
    'hold_tns': 'finish__timing__hold__tns',
    'clock_skew_setup': 'finish__clock__skew__setup',
    'clock_skew_hold': 'finish__clock__skew__hold',
    'setup_violation_count': 'finish__timing__drv__setup_violation_count',
    'hold_violation_count': 'finish__timing__drv__hold_violation_count',
    'max_cap_violations': 'finish__timing__drv__max_cap',
    'max_slew_violations': 'finish__timing__drv__max_slew',
}
_COUNTS = {'setup_violation_count', 'hold_violation_count', 'max_cap_violations', 'max_slew_violations'}


def finish_timing(report: dict) -> dict:
    return {k: report[v] for k, v in FINISH_TIMING.items() if v in report}


def read_object(path: Path) -> dict:
    try:
        obj = json.loads(path.read_text())
        return obj if isinstance(obj, dict) else {}
    except (ValueError, OSError):
        return {}


def unit_context(project: Path, ppa: dict | None = None) -> dict | None:
    """None keeps the legacy ns path. A conflicting ASAP7 signal fails closed.

    Presynthesis has no run yet. Once a PPA is involved require its actual
    run-meta.json too, never a pointer to the latest backend run.
    """
    manifest = read_object(project / 'manifest.json')
    try:
        config = (project / 'constraints/config.mk').read_text(errors='replace')
    except OSError:
        config = ''
    platforms = re.findall(r'(?m)^[ \t]*(?:export[ \t]+)?PLATFORM[ \t]*[:?]?=[ \t]*([^\s#]+)', config)
    run = Path(ppa['run_dir']) if ppa and isinstance(ppa.get('run_dir'), str) and ppa['run_dir'] else None
    meta = read_object(run / 'run-meta.json') if run else {}
    reported = (ppa or {}).get('timing_units')
    reported_platform = reported.get('platform') if isinstance(reported, dict) else None
    if 'asap7' not in [*platforms, manifest.get('platform'), meta.get('platform'), reported_platform]:
        return None
    evidence = {'platform': 'asap7', 'source_unit': manifest.get('sta_time_unit'),
                'summary_unit': 'ns', 'status': 'unknown'}
    if manifest.get('platform') != 'asap7' or manifest.get('sta_time_unit') != '1ps':
        return dict(evidence, reason='missing_or_conflicting_asap7_manifest')
    if platforms != ['asap7']:
        return dict(evidence, reason='missing_or_conflicting_asap7_config')
    if ppa is not None and (not run or run.resolve().parent != (project / 'backend').resolve()
                            or meta.get('platform') != 'asap7' or meta.get('run_tag', run.name) != run.name
                            or ppa.get('run_tag') != run.name or meta.get('sta_time_unit', '1ps') != '1ps'):
        return dict(evidence, reason='missing_or_conflicting_asap7_run')
    return dict(evidence, status='verified', ns_per_unit=0.001)


def _valid(values: dict) -> dict:
    # Treat malformed metrics as absent, including JSON bool (an int in Python).
    return {k: v for k, v in values.items()
            if type(v) in (int, float) and math.isfinite(v)
            and (k not in _COUNTS or (v >= 0 and int(v) == v))}


def metrics_ns(raw: dict) -> dict:
    # Keep OpenSTA's unconstrained WNS sentinel beyond the rejection threshold.
    return {k: v if k in _COUNTS or v >= 1e30 else v / 1000 for k, v in _valid(raw).items()}


def normalize_ppa(ppa: dict, context: dict, stage: str) -> None:
    """Only called once on raw ORFS metrics. No fallback to loose flow.log regexes."""
    summary = ppa['summary']
    raw = _valid(summary['timing'])
    staged = _valid(summary.pop('timing_staged', {}))
    ppa['timing_units'] = dict(context, stage=stage, raw_timing=raw, raw_timing_staged=staged)
    summary['timing'] = metrics_ns(raw) if context['status'] == 'verified' else {}
    if staged and context['status'] == 'verified':
        summary['timing_staged'] = metrics_ns(staged)


def verified_timing(project: Path, ppa: dict) -> tuple[dict, dict | None]:
    """Reject legacy, stale, intermediate-stage or twice-converted ASAP7 reports."""
    ppa = ppa if isinstance(ppa, dict) else {}
    context = unit_context(project, ppa)
    summary = ppa.get('summary')
    timing = (summary.get('timing') or {}) if isinstance(summary, dict) else {}
    if context is None:
        return timing, None
    if context['status'] != 'verified':
        return {}, context
    raw = _valid(finish_timing(read_object(Path(ppa['run_dir']) / 'logs/6_report.json')))
    units = ppa.get('timing_units')
    expected = dict(context, stage='finish', raw_timing=raw)
    if (not raw or not isinstance(units, dict) or any(units.get(k) != v for k, v in expected.items())
            or not isinstance(timing, dict) or timing != _valid(timing) or timing != metrics_ns(raw)):
        return {}, dict(context, status='unknown', reason='missing_or_inconsistent_finish_timing')
    return timing, expected


def clock_ns(project: Path, context: dict) -> float | None:
    """Read the registered single-clock SDC. Ambiguous edits are unknown."""
    if context['status'] != 'verified':
        return None
    try:
        sdc = (project / 'constraints/constraint.sdc').read_text()
    except (OSError, UnicodeError):
        return None
    # Accept one command per line as in the registered project template.
    # Reject competing clock definitions even if hidden after a semicolon.
    lines = [line.split('#', 1)[0].strip().removesuffix(';').strip() for line in sdc.splitlines()]
    if any(';' in line or re.match(r'create_generated_clock\b', line)
           or re.search(r'^set_(?:cmd_)?units\b.*-time\b', line) for line in lines):
        return None
    assignments = [line for line in lines if re.match(r'set\s+clk_period\b', line)]
    clocks = [line for line in lines if re.match(r'create_clock\b', line)]
    if len(assignments) != 1 or len(clocks) != 1:
        return None
    match = re.fullmatch(r'set\s+clk_period\s+(\S+)', assignments[0])
    periods = re.findall(r'(?:^|\s)-period\s+(\S+)', clocks[0])
    if not match or len(periods) != 1:
        return None
    try:
        raw = float(match[1])
        if periods[0] in ('$clk_period', '${clk_period}'):
            if lines.index(assignments[0]) > lines.index(clocks[0]):
                return None
        elif float(periods[0]) != raw:
            return None
    except ValueError:
        return None
    return raw / 1000 if math.isfinite(raw) and raw > 0 else None
