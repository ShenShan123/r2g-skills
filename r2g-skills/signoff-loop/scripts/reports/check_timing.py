#!/usr/bin/env python3
"""
Post-backend timing gate with tiered response based on WNS and TNS.

Reads reports/ppa.json and classifies timing into tiers based on the WORSE
of the WNS tier and the TNS tier:
  clean        (WNS >= 0,  TNS >= 0)         — proceed to signoff
  minor        (WNS >= -2, TNS >= -10)        — agent auto-fixes
  moderate     (WNS >= -5, TNS >= -100)       — stop, present options
  severe       (WNS < -5  OR TNS < -100)      — stop, strong warning
  unconstrained (WNS > 1e+30)                 — stop, SDC config error

The combined tier = max(wns_tier, tns_tier) where severity ordering is:
  clean < minor < moderate < severe < unconstrained

The thresholds are in ns. ppa.json carries WNS/TNS in the platform's liberty time unit (ps on
asap7), so they are converted to that unit before tiering; on ns platforms the factor is 1.0 and
nothing changes. Before 2026-12-08 asap7 was tiered in ps against ns thresholds, so every miss
over 5 ps read `severe` (failure-patterns.md "ASAP7 Fmax ... ps").

Writes reports/timing_check.json. Top-level values, including the historical
wns_ns and clock_period_ns aliases, stay in the platform unit for SDC edits.
Use normalized_ns for display or comparison across technologies.

Exit codes:
  0 — proceed (clean or minor auto-fixable)
  1 — user decision needed (moderate / severe / unconstrained)
  2 — usage error or missing data
"""
import json
import math
import re
import sys
from pathlib import Path

# ns per STA/liberty time unit, as in fmax_search._PLATFORM_TIME_UNIT_NS (keep the two in sync).
_PLATFORM_TIME_UNIT_NS = {"asap7": 0.001}


def read_platform(project: Path) -> str:
    """PLATFORM from constraints/config.mk ('' when absent)."""
    config_file = project / 'constraints' / 'config.mk'
    if not config_file.exists():
        return ''
    for line in config_file.read_text(encoding='utf-8', errors='ignore').splitlines():
        m = re.match(r'\s*(?:export\s+)?PLATFORM\s*[:?]?=\s*(\S+)', line)
        if m:
            return m.group(1)
    return ''


def finite(value):
    """JSON number, excluding booleans and non-finite or overflowing values."""
    return type(value) in (int, float) and -sys.float_info.max <= value <= sys.float_info.max


def time_scale(project, *sources):
    """Return ns per raw STA unit. Never infer the unit from slack magnitude."""
    platform = read_platform(project).lower()
    scale = _PLATFORM_TIME_UNIT_NS.get(platform, 1.0) if platform else None
    for source in sources:
        if not isinstance(source, dict):
            continue
        if 'time_unit_ns' in source:
            declared = source['time_unit_ns']
            if not finite(declared) or declared not in (0.001, 1.0):
                return None
            if scale is not None and declared != scale:
                return None
            scale = declared
        if 'time_unit' in source:
            unit = source['time_unit']
            if unit not in ('ps', 'ns'):
                return None
            factor = 0.001 if unit == 'ps' else 1.0
            if scale is not None and scale != factor:
                return None
            scale = factor
    return scale if scale is not None else 1.0  # Legacy, unitless ns reports.


def normalized_ns(value, scale):
    """Only raw fields enter this conversion. OpenSTA sentinels are not times."""
    if scale is None or not finite(value) or abs(value) > 1e30:
        return None
    return value * scale


def format_time(value, unit):
    if not finite(value):
        return 'N/A'
    if value > 1e30:
        return 'unconstrained'
    # Preserve the sign of a near-zero miss instead of displaying -0.0000.
    number = f'{value:.6g}' if 0 < abs(value) < .0001 else f'{value:.4f}'
    return f'{number} {unit}'


# Severity ordering for tier comparison
TIER_ORDER = {'clean': 0, 'minor': 1, 'moderate': 2, 'severe': 3, 'unconstrained': 4}


def worse_tier(a: str, b: str) -> str:
    """Return the more severe of two tiers."""
    return a if TIER_ORDER.get(a, 0) >= TIER_ORDER.get(b, 0) else b


def classify_wns(wns: float, moderate_thr: float, severe_thr: float) -> str:
    """Classify WNS into a tier."""
    if wns > 1e+30:
        return 'unconstrained'
    if wns < severe_thr:
        return 'severe'
    if wns < moderate_thr:
        return 'moderate'
    if wns < 0:
        return 'minor'
    return 'clean'


def classify_tns(tns: float, moderate_thr: float, severe_thr: float) -> str:
    """Classify TNS into a tier."""
    if tns < severe_thr:
        return 'severe'
    if tns < moderate_thr:
        return 'moderate'
    if tns < 0:
        return 'minor'
    return 'clean'


def read_clock_period(project: Path) -> float | None:
    """Read clock period from constraint.sdc."""
    sdc_file = project / 'constraints' / 'constraint.sdc'
    if not sdc_file.exists():
        return None
    sdc_text = sdc_file.read_text(encoding='utf-8', errors='ignore')
    m = re.search(r'set\s+clk_period\s+([\d.]+)', sdc_text)
    try:
        value = float(m.group(1)) if m else None
    except ValueError:
        return None
    return value if finite(value) and 0 < value <= 1e30 else None


def read_core_utilization(project: Path) -> float | None:
    """Read CORE_UTILIZATION from config.mk."""
    config_file = project / 'constraints' / 'config.mk'
    if not config_file.exists():
        return None
    for line in config_file.read_text(encoding='utf-8', errors='ignore').splitlines():
        m = re.match(r'export\s+CORE_UTILIZATION\s*=\s*([\d.]+)', line)
        if m:
            try:
                value = float(m.group(1))
            except ValueError:
                return None
            return value if finite(value) else None
    return None


def build_options_moderate(wns: float, tns: float, violation_count,
                           clock_period: float | None,
                           utilization: float | None,
                           wns_tier: str, tns_tier: str, *, unit='ns') -> list[dict]:
    """Build numbered fix options for moderate timing violations."""
    options = []
    if clock_period and wns < 0:
        new_period = math.ceil((clock_period + abs(wns) * 1.5) * 2) / 2
        options.append({
            'number': len(options) + 1,
            'action': 'increase_clock_period',
            'description': f'Increase clock period from {clock_period} {unit} to {new_period} {unit} '
                           f'(+{new_period - clock_period:.1f} {unit}) and re-run backend',
            'new_value': new_period,
            'risk': 'low — conservative, reduces target frequency',
        })
    if utilization and utilization > 15:
        new_util = max(10, utilization - 10)
        options.append({
            'number': len(options) + 1,
            'action': 'reduce_utilization',
            'description': f'Reduce CORE_UTILIZATION from {utilization}% to {new_util}% '
                           f'and re-run backend',
            'new_value': new_util,
            'risk': 'low — gives placer more freedom, increases die area',
        })
    if clock_period and wns < 0 and utilization and utilization > 15:
        new_period = math.ceil((clock_period + abs(wns)) * 2) / 2
        new_util = max(10, utilization - 5)
        options.append({
            'number': len(options) + 1,
            'action': 'adjust_both',
            'description': f'Increase clock period to {new_period} {unit} AND '
                           f'reduce utilization to {new_util}%, re-run backend',
            'new_value': {'clock_period': new_period, 'utilization': new_util},
            'risk': 'low — balanced approach',
        })
    options.append({
        'number': len(options) + 1,
        'action': 'accept_and_proceed',
        'description': 'Accept timing violations and proceed to signoff anyway',
        'risk': 'high — chip will not meet target frequency',
    })
    options.append({
        'number': len(options) + 1,
        'action': 'stop_and_restructure',
        'description': 'Stop flow. Restructure RTL to shorten critical paths.',
        'risk': 'none — no further resources spent until design is fixed',
    })
    return options


def build_options_severe(wns: float, tns: float, violation_count,
                         clock_period: float | None,
                         utilization: float | None,
                         wns_tier: str, tns_tier: str, *, unit='ns') -> list[dict]:
    """Build numbered fix options for severe timing violations."""
    options = []
    if clock_period and wns < 0:
        new_period = math.ceil((clock_period + abs(wns) * 2.0) * 2) / 2
        options.append({
            'number': len(options) + 1,
            'action': 'increase_clock_period',
            'description': f'Significantly increase clock period from {clock_period} {unit} '
                           f'to {new_period} {unit} (+{new_period - clock_period:.1f} {unit}) '
                           f'and re-run backend',
            'new_value': new_period,
            'risk': 'medium — large frequency reduction, may not meet system requirements',
        })
    if utilization and utilization > 15:
        new_util = max(10, utilization - 15)
        options.append({
            'number': len(options) + 1,
            'action': 'reduce_utilization',
            'description': f'Reduce CORE_UTILIZATION from {utilization}% to {new_util}% '
                           f'and re-run backend',
            'new_value': new_util,
            'risk': 'low — gives placer much more freedom, significantly increases die area',
        })
    options.append({
        'number': len(options) + 1,
        'action': 'accept_and_proceed',
        'description': 'Accept timing violations and proceed to signoff anyway '
                       '(WARNING: chip will NOT work at target frequency)',
        'risk': 'very high — non-functional at target frequency',
    })
    options.append({
        'number': len(options) + 1,
        'action': 'stop_and_restructure',
        'description': 'Stop flow. Restructure RTL or change target frequency. (RECOMMENDED)',
        'risk': 'none — prevents wasting signoff time on a broken design',
    })
    return options


def build_options_unconstrained(clock_period: float | None) -> list[dict]:
    """Build fix options for unconstrained timing (SDC mismatch)."""
    return [
        {
            'number': 1,
            'action': 'fix_sdc_and_rerun',
            'description': 'Run validate_config.py to find the SDC/RTL clock port mismatch, '
                           'fix constraint.sdc, re-run synthesis and backend',
            'risk': 'none — this is always the right fix',
        },
        {
            'number': 2,
            'action': 'stop',
            'description': 'Stop flow entirely. The GDS is non-functional without timing constraints.',
            'risk': 'none',
        },
    ]


def format_timing_summary(wns, tns, violation_count, clock_period,
                          wns_tier, tns_tier, unit: str = 'ns') -> str:
    """Format a human-readable timing summary line (values in `unit`, the platform's)."""
    parts = [f'WNS = {format_time(wns, unit)} [{wns_tier}]']
    parts.append(f'TNS = {format_time(tns, unit)}' + (f' [{tns_tier}]' if finite(tns) else ''))
    if violation_count != 'N/A':
        parts.append(f'Violations = {violation_count}')
    if clock_period:
        pct = abs(wns) / clock_period * 100 if wns < 0 else 0
        parts.append(f'Clock = {clock_period} {unit}')
        if pct > 0:
            parts.append(f'WNS is {pct:.1f}% of period')
    return '  ' + ', '.join(parts)


def _journal(project, before_path, after_path, strategy):
    """Append a check=timing fix_event to <project>/reports/fix_log.jsonl."""
    import hashlib, time
    b = json.loads(Path(before_path).read_text(encoding="utf-8"))
    a = json.loads(Path(after_path).read_text(encoding="utf-8"))
    before_tier = b.get("tier")
    after_tier = a.get("tier")
    # The real timing_check.json uses keys 'wns'/'clock_period' (this script writes
    # them). Read those primary, with legacy '*_ns' fallback for older artifacts.
    _bw = b.get("wns", b.get("wns_ns"))
    _aw = a.get("wns", a.get("wns_ns"))
    clock = a.get("clock_period", a.get("clock_period_ns"))
    sid = hashlib.sha1((str(project) + "timing" + str(time.time())).encode()).hexdigest()[:16]
    # 'cleared' ONLY when timing is actually closed (after tier == clean). 'minor'
    # still means WNS<0 — not closed — so it can be at most a 'win'.
    if after_tier == "clean":
        verdict = "cleared"
    elif abs(_aw or 0) < abs(_bw or 0):
        verdict = "win"
    elif abs(_aw or 0) > abs(_bw or 0):
        verdict = "regression"
    else:
        verdict = "no_change"
    row = {
        "check": "timing", "iter": 1, "strategy": strategy,
        "before": abs(_bw) if _bw is not None else None,
        "after": abs(_aw) if _aw is not None else None,
        "verdict": verdict, "from_stage": None, "fix_session_id": sid,
        "violation_class": before_tier, "after_status": after_tier,
        "before_categories": json.dumps({"tier": before_tier}),
        "cumulative_config": json.dumps({"clock_period_ns": clock}),
        # Parity with fix_signoff.sh fix_log rows (symptom-indexed memory, spec 2026-06-09):
        # config_delta is the knob this fix moved; timing has no curated boolean
        # predicates in symptom v1 (the tier is carried as violation_class), so {}.
        "config_delta": json.dumps({"clock_period_ns": clock}),
        "predicates": {},
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    log = Path(project) / "reports" / "fix_log.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as f:
        f.write(json.dumps(row) + "\n")


def main():
    if '--journal' in sys.argv:
        import argparse
        parser = argparse.ArgumentParser(prog='check_timing.py --journal')
        parser.add_argument('--journal', action='store_true')
        parser.add_argument('--project', required=True)
        parser.add_argument('--before', required=True)
        parser.add_argument('--after', required=True)
        parser.add_argument('--strategy', required=True)
        args = parser.parse_args()
        _journal(args.project, args.before, args.after, args.strategy)
        return 0

    if len(sys.argv) < 2:
        print('usage: check_timing.py <project-dir> [--wns-threshold <ns>] [--tns-threshold <ns>]',
              file=sys.stderr)
        sys.exit(2)

    project = Path(sys.argv[1])
    ppa_file = project / 'reports' / 'ppa.json'
    out_file = project / 'reports' / 'timing_check.json'

    # WNS thresholds
    wns_moderate = -2.0
    wns_severe = -5.0
    # TNS thresholds
    tns_moderate = -10.0
    tns_severe = -100.0

    # Parse optional overrides
    args = sys.argv[2:]
    i = 0
    while i < len(args):
        if args[i] == '--wns-threshold' and i + 1 < len(args):
            try:
                wns_moderate = float(args[i + 1])
                wns_severe = wns_moderate * 2.5
            except ValueError:
                print(f'ERROR: invalid --wns-threshold: {args[i + 1]}', file=sys.stderr)
                sys.exit(2)
            i += 2
        elif args[i] == '--tns-threshold' and i + 1 < len(args):
            try:
                tns_moderate = float(args[i + 1])
                tns_severe = tns_moderate * 10.0
            except ValueError:
                print(f'ERROR: invalid --tns-threshold: {args[i + 1]}', file=sys.stderr)
                sys.exit(2)
            i += 2
        else:
            i += 1

    if not ppa_file.exists():
        print(f'WARNING: {ppa_file} not found. Run extract_ppa.py first.', file=sys.stderr)
        sys.exit(2)

    try:
        ppa = json.loads(ppa_file.read_text(encoding='utf-8', errors='ignore'))
    except json.JSONDecodeError as e:
        print(f'ERROR: failed to parse {ppa_file}: {e}', file=sys.stderr)
        sys.exit(2)

    # Thresholds above are in ns; convert them to the unit ppa.json reports in.
    summary = ppa.get('summary') if isinstance(ppa, dict) else None
    timing = summary.get('timing') if isinstance(summary, dict) else None
    timing = timing if isinstance(timing, dict) else {}
    time_unit_ns = time_scale(project, ppa, timing)
    if time_unit_ns == .001:
        wns_moderate, wns_severe, tns_moderate, tns_severe = (
            t / time_unit_ns for t in (wns_moderate, wns_severe, tns_moderate, tns_severe))

    if not all(finite(t) for t in (wns_moderate, wns_severe, tns_moderate, tns_severe)):
        print('ERROR: thresholds must be finite.', file=sys.stderr)
        sys.exit(2)

    wns = timing.get('setup_wns')
    tns_raw = timing.get('setup_tns')
    violation_count = timing.get('setup_violation_count', 'N/A')
    if not finite(violation_count) or violation_count < 0 or int(violation_count) != violation_count:
        violation_count = 'N/A'
    hold_wns = timing.get('hold_wns')
    hold_tns = timing.get('hold_tns')

    # Fail closed on malformed measurements. Missing optional fields in
    # older PPA reports remain absent, including in the converted view.
    if (time_unit_ns is None or not finite(wns) or wns < -1e30
            or any(v is not None and (not finite(v) or not -1e30 <= v <= 0)
                   for v in (tns_raw, hold_tns))
            or hold_wns is not None and (not finite(hold_wns) or hold_wns < -1e30)):
        result = {
            'tier': 'unknown', 'wns': None, 'tns': None,
            'wns_tier': 'unknown', 'tns_tier': 'unknown',
            'message': 'Missing or invalid timing values or units in ppa.json.',
            'options': [
                {'number': 1, 'action': 'proceed_anyway',
                 'description': 'Proceed to signoff (the GDS may be non-functional)',
                 'risk': 'unknown'},
                {'number': 2, 'action': 'stop',
                 'description': 'Stop and investigate why timing data is missing',
                 'risk': 'none'},
            ],
        }
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(result, indent=2), encoding='utf-8')
        print('TIMING GATE:', result['message'])
        print('DECISION NEEDED — choose an option:')
        for opt in result['options']:
            print(f"  [{opt['number']}] {opt['description']} (risk: {opt['risk']})")
        sys.exit(1)

    clock_period = read_clock_period(project)
    utilization = read_core_utilization(project)
    unit = 'ps' if time_unit_ns == .001 else 'ns'

    # Classify WNS and TNS independently
    wns_tier = classify_wns(wns, wns_moderate, wns_severe)
    tns = tns_raw if tns_raw is not None else 0.0
    tns_tier = classify_tns(tns, tns_moderate, tns_severe)

    # Combined tier = worse of the two (except unconstrained is WNS-only)
    if wns_tier == 'unconstrained':
        combined_tier = 'unconstrained'
    else:
        combined_tier = worse_tier(wns_tier, tns_tier)

    wns_display = format_time(wns, unit)
    tns_display = format_time(tns_raw, unit)

    result = {
        'wns': wns,
        'tns': tns_raw,
        # diagnose_signoff_fix._timing_plan keys on `wns_ns`/`clock_period_ns`
        # (its tcheck schema), so the on-disk timing_check.json the fix loop hands
        # it MUST carry those aliases or period_relax produces no SDC edit. Emit
        # these legacy aliases in the SAME unit as the SDC and Fmax winner.
        'wns_ns': wns,
        'wns_tier': wns_tier,
        'tns_tier': tns_tier,
        'tier': combined_tier,
        'violation_count': violation_count,
        'clock_period': clock_period,
        'clock_period_ns': clock_period,
        'utilization': utilization,
        # wns/tns/clock_period and the thresholds are all in this unit (ns per unit).
        'time_unit_ns': time_unit_ns,
        'time_unit': unit,
        'hold_wns': hold_wns,
        'hold_tns': hold_tns,
        'thresholds': {
            'wns_moderate': wns_moderate,
            'wns_severe': wns_severe,
            'tns_moderate': tns_moderate,
            'tns_severe': tns_severe,
        },
    }

    result['normalized_ns'] = {
        k: normalized_ns(result[k], time_unit_ns)
        for k in ('wns', 'tns', 'hold_wns', 'hold_tns', 'clock_period')
    }
    summary_line = format_timing_summary(
        wns, tns_raw, violation_count, clock_period, wns_tier, tns_tier, unit=unit)

    # --- Tier: UNCONSTRAINED ---
    if combined_tier == 'unconstrained':
        result['auto_fixable'] = False
        result['options'] = build_options_unconstrained(clock_period)
        result['message'] = (
            'Timing is unconstrained. Check the SDC clock and RTL port binding.'
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(result, indent=2), encoding='utf-8')

        print(f'TIMING GATE FAILED [UNCONSTRAINED]')
        print(summary_line)
        print()
        print('Root cause: SDC clock port name does not match RTL port.')
        print('The entire backend ran without timing constraints.')
        print()
        print('DECISION NEEDED — choose an option:')
        for opt in result['options']:
            print(f"  [{opt['number']}] {opt['description']} (risk: {opt['risk']})")
        sys.exit(1)

    # --- Tier: SEVERE ---
    if combined_tier == 'severe':
        result['auto_fixable'] = False
        result['options'] = build_options_severe(
            wns, tns, violation_count, clock_period, utilization, wns_tier, tns_tier, unit=unit)
        escalation = []
        if wns_tier == 'severe':
            escalation.append(f'WNS={wns_display} is below {wns_severe} {unit} threshold')
        if tns_tier == 'severe':
            escalation.append(f'TNS={tns_display} is below {tns_severe} {unit} threshold')
        result['message'] = (
            f'Severe timing violations. {"; ".join(escalation)}. '
            f'The chip will NOT work at the target frequency.'
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(result, indent=2), encoding='utf-8')

        print(f'TIMING GATE FAILED [SEVERE] (wns_tier={wns_tier}, tns_tier={tns_tier})')
        print(summary_line)
        if wns_tier != tns_tier:
            print(f'  Note: tier escalated by {"TNS" if tns_tier == "severe" else "WNS"}')
        print()
        print('DECISION NEEDED — choose an option:')
        for opt in result['options']:
            print(f"  [{opt['number']}] {opt['description']} (risk: {opt['risk']})")
        sys.exit(1)

    # --- Tier: MODERATE ---
    if combined_tier == 'moderate':
        result['auto_fixable'] = False
        result['options'] = build_options_moderate(
            wns, tns, violation_count, clock_period, utilization, wns_tier, tns_tier, unit=unit)
        escalation = []
        if wns_tier in ('moderate', 'severe'):
            escalation.append(f'WNS={wns_display}')
        if tns_tier in ('moderate', 'severe'):
            escalation.append(f'TNS={tns_display}')
        result['message'] = (
            f'Moderate timing violations ({", ".join(escalation)}). '
            f'Timing is not closed — user decision required.'
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(result, indent=2), encoding='utf-8')

        print(f'TIMING GATE FAILED [MODERATE] (wns_tier={wns_tier}, tns_tier={tns_tier})')
        print(summary_line)
        if wns_tier != tns_tier:
            print(f'  Note: tier escalated by {"TNS" if TIER_ORDER[tns_tier] > TIER_ORDER[wns_tier] else "WNS"}')
        print()
        print('DECISION NEEDED — choose an option:')
        for opt in result['options']:
            print(f"  [{opt['number']}] {opt['description']} (risk: {opt['risk']})")
        sys.exit(1)

    # --- Tier: MINOR ---
    if combined_tier == 'minor':
        new_period = None
        if clock_period:
            new_period = math.ceil((clock_period + abs(wns) + 1.0) * 2) / 2
        result['auto_fixable'] = True
        result['suggested_clock_period'] = new_period
        result['normalized_ns']['suggested_clock_period'] = normalized_ns(new_period, time_unit_ns)
        result['message'] = f'Minor timing violations (WNS={wns_display}, TNS={tns_display}).'
        if new_period:
            result['message'] += (f' Suggested clock period change from {clock_period} {unit} '
                                  f'to {new_period} {unit} if relaxation is permitted.')
        result['options'] = []
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(result, indent=2), encoding='utf-8')

        print(f'TIMING GATE [MINOR] (wns_tier={wns_tier}, tns_tier={tns_tier}) — auto-fixable')
        print(summary_line)
        if new_period and clock_period:
            print(f'  Suggested fix: increase clock period '
                  f'{clock_period} {unit} -> {new_period} {unit} (+{new_period - clock_period:.1f} {unit})')
        print('  Retain the registered clock for fixed-period tasks.')
        sys.exit(0)

    # --- Tier: CLEAN ---
    result['auto_fixable'] = False
    result['options'] = []
    result['message'] = f'Setup timing clean. WNS={wns_display}, TNS={tns_display}.'
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(result, indent=2), encoding='utf-8')

    print(f'TIMING GATE PASSED [CLEAN]')
    print(summary_line)
    if hold_wns is not None and isinstance(hold_wns, (int, float)) and hold_wns < 0:
        hold_tns_val = f', hold_tns={format_time(hold_tns, unit)}' if hold_tns is not None else ''
        print(f'  Note: Hold violations present (hold_wns={format_time(hold_wns, unit)}{hold_tns_val}) — '
              f'not blocking, but worth reviewing.')
    sys.exit(0)


if __name__ == '__main__':
    main()
