"""Localize measured ASAP7 orfs20 SS violations on the saved post-route SPEF.

Only the single-driver, internal-net OpenRCX format from this screen is supported.
The STA report contains violators only. Missing driver measurements stay unknown.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import re

from asap7_pressure_paths import saved_case
from asap7_sta_audit import check, read, sha


ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError, csv.Error)
LIMITS = ['infer a physical cause from fanout alone', 'change the clock to clear slew',
          'infer a low or passing driver slew from its absence in the violations report',
          'apply SS observations to another repair corner', 'authorize an edit or claim signoff']


def _result(name, **fields):
    return dict(design=name, automatic_execution=False, formal_launch_allowed=False,
                write_back=False, unsupported_actions=list(LIMITS), **fields)


def _unknown(name, error):
    return _result(name, status='UNKNOWN', evidence={}, reason=str(error),
                   hypothesis=None, next_check='Restore consistent pinned evidence before diagnosis.')


def _violators(log, rows, summary, count):
    """Match the complete violation set, including each reported value and slack."""
    check(re.findall(r'^ time (\S+)', log, re.M) == ['1ps'], 'Ambiguous STA units')
    check(log.count('\nmax slew\n') == 1, 'Expected one max slew report')
    values = {}
    for line in log.split('\nmax slew\n')[1].splitlines():
        if '(VIOLATED)' not in line:
            continue
        pin, limit, slew, slack, state = line.split()
        limit, slew, slack = map(float, (limit, slew, slack))
        check(state == '(VIOLATED)' and pin not in values and 0 < limit < slew
              and slack < 0 and abs(limit - slew - slack) < .01, 'Invalid slew measurement')
        values[pin] = (limit, slew, slack)
    check(0 < count == len(values) == len(rows) == summary['pins'], 'Slew count mismatch')
    grouped = defaultdict(dict)
    for r in rows:
        pin = r['pin']
        actual = tuple(float(r[k]) for k in ('limit_ps', 'actual_ps', 'slack_ps'))
        check(values.pop(pin, None) == actual, 'Stale or duplicate pin measurement')
        grouped[r['net']][pin] = (r['master'], actual[1], actual[2])
    check(len(grouped) == summary['distinct_nets'] and
          {n: len(v) for n, v in grouped.items()} == summary['affected_by_net'],
          'Conflicting audited net counts')
    return grouped


def _localize(net, connections, affected, wire_pf):
    drivers = [p for p, (role, _) in connections.items() if role == 'O']
    check(len(drivers) == 1 and len(connections) > 1, 'Expected one driver and internal loads')
    driver = drivers[0]
    check(all(pin in connections and connections[pin][1] == master
              for pin, (master, _, _) in affected.items()), 'SPEF pin, net or master mismatch')
    worst = min(affected, key=lambda p: (affected[p][2], p))
    hit = driver in affected
    if hit:
        hypothesis = 'The violation is visible at the driver. Input transition or effective load may contribute.'
        next_check = ('Check input slew, cell drive and effective load at SS before considering '
                      'resizing or splitting loads. Recheck downstream slew and hold.')
    else:
        hypothesis = ('Only sink violations are listed. The driver may already have a slow transition. '
                      'Its absence from the report establishes neither low slew nor a passing limit.')
        next_check = ('First measure driver slew and its own applicable limit at SS. Compare driver '
                      'and sink transitions under the same conditions before attributing degradation '
                      'to distributed RC or considering routing changes or buffering.')
    return dict(net=net, driver_pin=driver, driver_master=connections[driver][1],
                sink_pins=sorted(p for p in connections if p!=driver),
                reported_slew_ps={p:row[1] for p,row in affected.items()},
                driver_status='VIOLATION' if hit else 'UNKNOWN',
                driver_slew_ps=affected[driver][1] if hit else None,
                sink_count=len(connections)-1, violating_sinks=len(affected)-int(hit),
                violating_pins=len(affected), worst_pin=worst, worst_slew_ps=affected[worst][1],
                worst_slack_ps=affected[worst][2], spef_net_pf_excluding_pin_cap=wire_pf,
                hypothesis=hypothesis, next_check=next_check)


def _spef(text, top, grouped):
    header, body = text.split('\n*NAME_MAP\n')
    required = {'DESIGN': f'"{top}"', 'DIVIDER': '/', 'DELIMITER': ':',
                'T_UNIT': '1 NS', 'C_UNIT': '1 PF', 'R_UNIT': '1 OHM'}
    for key, expected in required.items():
        check(re.findall(r'^\*'+key+r' (.*)$', header, re.M) == [expected], 'Unexpected SPEF '+key)
    check('"PIN_CAP NONE"' in header, 'Unknown SPEF pin capacitance convention')
    table, nets = body.split('\n*PORTS\n')
    names = {}
    for line in table.strip().splitlines():
        key, raw = line.split()
        name = re.sub(r'\\([.\[\]$])', r'\1', raw)
        check(key not in names and re.fullmatch(r'\*\d+', key) and '\\' not in name,
              'Ambiguous SPEF name map')
        names[key] = name

    # An instance terminal on an affected net must have exactly one owner,
    # including when an unrelated net is absent from the violation report.
    owners = Counter(names[m[1]] + '/' + m[2] for m in
                     re.finditer(r'^\*I (\*\d+):([^:\s]+) ', nets, re.M))
    seen, found = set(), {}
    for block in ('\n'+nets).split('\n*D_NET ')[1:]:
        first, _, body = block.partition('\n')
        key, pf = first.split()
        net = names[key]
        check(net not in seen and body.rstrip().endswith('*END'), 'Duplicate or truncated SPEF net')
        seen.add(net)
        if net not in grouped:
            continue
        check(math.isfinite(float(pf)) and float(pf) >= 0, 'Invalid net capacitance')
        check(body.startswith('*CONN\n') and body.count('*CONN\n') == 1 and '\n*CAP\n' in body,
              'Missing or ambiguous connection table')
        connections = {}
        for line in body.split('\n*CAP\n')[0].splitlines()[1:]:
            m = re.fullmatch(r'\*I (\*\d+):([^:\s]+) ([IO]) \*D (\S+)', line)
            check(m, 'Unsupported SPEF terminal')
            pin = names[m[1]] + '/' + m[2]
            check(pin not in connections and owners[pin] == 1, 'Ambiguous SPEF pin ownership')
            connections[pin] = (m[3], m[4])
        found[net] = _localize(net, connections, grouped[net], float(pf))
    check(found.keys() == grouped.keys(), 'Missing affected SPEF net')
    return sorted(found.values(), key=lambda r: (r['worst_slack_ps'], r['net']))


def _design(screen, plan, result, name, summary, rows, evidence):
    check(re.fullmatch(r'[A-Za-z_0-9-]+', name) and result['screen'][name]['complete'] is True,
          'Incomplete design')
    job = plan['jobs'][name]
    libraries = plan['libraries']['SS']
    check(len(set(libraries)) == len(libraries) == 5 and
          all('_RVT_SS_nldm_' in Path(f).name for f in libraries), 'Expected SS libraries')
    for f in [job['odb'], job['sdc'], job['suppressions'], *libraries]:
        check(sha(Path(f)) == plan['pins'][f], 'Changed STA input')
    spef = Path(job['spef']).read_bytes()
    digest = hashlib.sha256(spef).hexdigest()
    check(digest == plan['pins'][job['spef']], 'Changed SPEF')
    receipt = saved_case(screen, plan, name, 'orfs20', 'SS', 5000)
    check([r for r in result['rows'] if (r['design'], r['case'], r['corner']) ==
           (name, 'orfs20', 'SS')] == [receipt], 'SS receipt differs from screen result')
    folder = screen/name/'orfs20-SS'
    log = (folder/'sta.log').read_bytes()
    check(hashlib.sha256(log).hexdigest() == receipt['hashes']['sta.log'], 'Changed STA log')
    count = receipt['measurement']['slew']
    grouped = _violators(log.decode(), rows, summary, count)
    nets = _spef(spef.decode(), job['top'], grouped)
    drivers = sum(n['driver_status'] == 'VIOLATION' for n in nets)
    lead = nets[0]
    return _result(name, status='LOCALIZED', violating_pins=count, distinct_nets=len(nets),
                   driver_violation_nets=drivers, sink_only_nets=len(nets)-drivers, nets=nets,
                   hypothesis=lead['hypothesis'], next_check=lead['next_check'],
                   evidence=dict(evidence, case='orfs20', corner='SS', period_ps=5000,
                                 run_tag=job['run_tag'], spef_sha256=digest,
                                 odb_sha256=plan['pins'][job['odb']],
                                 receipt_sha256=sha(folder/'receipt.json'), hashes=receipt['hashes']))


def diagnose(screen, audit):
    """Return per-design diagnostics. Missing shared evidence blocks all affected designs."""
    names = [None]
    try:
        screen, audit = Path(screen), Path(audit)
        plan = read(screen/'plan.json')
        names = sorted(plan['jobs']) or [None]
        result = read(screen/'result.json')
        report = read(audit/'audit.json')
        check(plan['schema'] == 'asap7-postroute-screen-1' and plan['io_contract'] == 'BENCHMARK_ONLY'
              and result['input_hashes_verified'] is True and plan['write_back'] is False
              and all(x['formal_launch_allowed'] is False and x['paper_data'] is False
                      for x in (plan, result, report)), 'Unexpected screen scope')
        check(set(names) == set(report['designs']), 'Design list mismatch')
        csv_data = (audit/'slew_pins.csv').read_bytes()
        digest = hashlib.sha256(csv_data).hexdigest()
        check(digest == report['sha256']['slew_pins.csv'], 'Changed pin audit')
        rows = defaultdict(list)
        for r in csv.DictReader(csv_data.decode().splitlines(), strict=True):
            check(r['design'] in plan['jobs'], 'Unregistered design')
            rows[r['design']].append(r)
        evidence = dict(plan_sha256=sha(screen/'plan.json'), result_sha256=sha(screen/'result.json'),
                        audit_sha256=sha(audit/'audit.json'), pins_csv_sha256=digest)
    except ERRORS as error:
        return [_unknown(n, error) for n in names]
    output = []
    for name in names:
        try:
            summary = report['designs'][name]['slow_slew']
            output.append(_design(screen, plan, result, name, summary, rows[name], evidence))
        except ERRORS as error:
            output.append(_unknown(name, error))
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screen', type=Path, required=True)
    parser.add_argument('--audit', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(diagnose(args.screen, args.audit), indent=2, allow_nan=False))
