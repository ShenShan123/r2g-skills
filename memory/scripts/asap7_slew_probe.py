"""Read driver and endpoint transitions at the same edge in one saved SS timing scene."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time

from asap7_pressure_paths import saved_case
from asap7_slew_diagnosis import diagnose, ERRORS
from asap7_sta_audit import check, parse, read, save, sha, tcl


def queries(nets):
    targets = sorted({p for n in nets for p in [n['driver_pin'],n['worst_pin'],*n['sink_pins']]})
    check(targets and all(re.fullmatch(r'[\w.$\[\]/-]+', name, re.ASCII) for name in targets),
          'Unsupported pin syntax')
    # Direct lookup, no glob matching or eval of bus subscripts.
    program = 'foreach name {' + ' '.join(targets) + r"""} {
    set pin [sta::find_pin $name]
    if {$pin == "NULL" || [get_full_name $pin] ne $name} {error "Pin mismatch"}
    puts "PIN_PS $name [get_property $pin slew_max_rise] [get_property $pin slew_max_fall]"
}
puts PIN_PROBE_DONE
"""
    return targets, program


def violations(log):
    check(log.count('\nmax slew\n')==1, 'Expected a single slew table')
    return sorted(line.split() for line in log.split('\nmax slew\n')[1].splitlines()
                  if '(VIOLATED)' in line)


def parse_pins(log, targets, reference, original):
    before, marker, body = log.partition('STA_AUDIT_DONE\n')
    check(marker and parse(before+marker, 'orfs20') == reference, 'Reference did not reproduce')
    check(violations(before)==violations(original), 'Individual violations did not reproduce')
    lines = body.strip().splitlines()
    check(len(lines)==len(targets)+1 and lines[-1]=='PIN_PROBE_DONE', 'Incomplete pin observations')
    data = {}
    for pin, line in zip(targets,lines):
        tag, actual, rise, fall = line.split()
        check(tag=='PIN_PS' and actual==pin and pin not in data, 'Ambiguous pin identity')
        values = dict(rise=float(rise),fall=float(fall))
        check(all(math.isfinite(v) and 0 < v < 1e20 for v in values.values()), 'Unmeasured edge')
        data[pin] = values
    return data


def prioritize(net, values, limit):
    """Compare an edge to the failing pin's limit, not the driver's own eligibility."""
    dst, src = values[net['worst_pin']], values[net['driver_pin']]
    reported = net['reported_slew_ps']
    check(all(abs(max(values[pin].values())-actual)<.0001 for pin,actual in reported.items()),
          'Pin measurement contradicts slew table')
    check(net['worst_pin'] in net['sink_pins'] and net['worst_pin'] in reported
          and (net['driver_pin'] in reported)==(net['driver_status']=='VIOLATION')
          and reported.get(net['driver_pin'])==net['driver_slew_ps'], 'Inconsistent pin roles')
    edges = [edge for edge, value in dst.items() if abs(value-net['worst_slew_ps']) < .01]
    check(edges and 0 < limit < net['worst_slew_ps'] and
          abs(net['worst_slew_ps'] + net['worst_slack_ps'] - limit) < .01,
          'Mismatch with measured violation')
    record = dict(net=net['net'], driver=net['driver_pin'], endpoint=net['worst_pin'],
                  endpoint_limit_ps=limit, driver_edges_ps=src, endpoint_edges_ps=dst,
                  reported_driver_violation=net['driver_status']=='VIOLATION')
    if len(edges)!=1:
        return dict(record, priority='UNKNOWN', reason='ambiguous_edge')
    edge = edges[0]
    start, end = src[edge], dst[edge]
    if abs(start-limit)<.01:
        return dict(record, priority='UNKNOWN', reason='within_report_precision')
    at_source = start>limit
    controls = [values[pin][edge] for pin in net['sink_pins'] if pin not in reported]
    listed = [values[pin][edge] for pin in net['sink_pins'] if pin in reported]
    # Unlisted pins are measured controls, never assumed to meet their own constraints.
    record['sink_comparison'] = dict(listed=len(listed), unlisted=len(controls),
        listed_range_ps=[min(listed),max(listed)],
        unlisted_range_ps=[min(controls),max(controls)] if controls else None,
        unlisted_below_reference=sum(v < limit-.01 for v in controls))
    if at_source and end-start >= start-limit:
        record['inspect_both'] = 'Also inspect load distribution. The edge change exceeds the excess at the driver.'
    return dict(record, edge=edge, delta_ps=round(end-start,6),
                priority='inspect_driver_and_load' if at_source else 'inspect_distributed_load_and_route',
                next_check=('Check input transition, driver sizing and fanout load before route edits.'
                            if at_source else 'Compare near and far sinks, RC and load placement before buffering.'),
                stop_condition='Reassess on a new layout or corner. Do not infer the driver limit from the sink.')


def probe(screen, audit, destination, binary):
    screen, audit, destination = map(Path,(screen,audit,destination))
    plan = read(screen/'plan.json')
    check(binary.is_absolute() and str(binary)==plan['binary'] and sha(binary)==plan['pins'][str(binary)],
          'Use the registered OpenROAD executable')
    observations = diagnose(screen,audit)
    destination.mkdir(parents=True, exist_ok=False)
    limits = {}
    with (audit/'slew_pins.csv').open() as f:
        for row in csv.DictReader(f):
            limits[row['design'], row['pin']] = float(row['limit_ps'])
    receipts = []
    for item in observations:
        name = item['design']
        check(name and re.fullmatch(r'[A-Za-z0-9_-]+', name), 'Bad design name')
        folder = destination/name
        folder.mkdir()
        row = dict(design=name, status='UNKNOWN', model_requests=0, tokens=0, orfs_flows=0,
                   openroad_invocations=0, automatic_execution=False, write_back=False,
                   formal_launch_allowed=False, paper_data=False, evidence=item.get('evidence'))
        receipts.append(row)
        log = folder/'probe.log'
        script = folder/'probe.tcl'
        constraint = folder/'constraint.sdc'
        start = time.monotonic()
        try:
            check(item['status']=='LOCALIZED',item.get('reason','Unverified input'))
            ev = item['evidence']
            job = plan['jobs'][name]
            reference = saved_case(screen, plan, name, 'orfs20','SS',5000)
            paths = [str(binary), job['odb'], job['spef'], job['suppressions'], *plan['libraries']['SS']]
            def intact():
                return (sha(screen/'plan.json') == ev['plan_sha256'] and
                        sha(audit/'slew_pins.csv') == ev['pins_csv_sha256'] and
                        sha(constraint)==reference['hashes']['constraint.sdc'] and
                        all(sha(Path(k))==plan['pins'][k] for k in paths))
            targets, query = queries(item['nets'])
            constraint.write_bytes((screen/name/'orfs20-SS/constraint.sdc').read_bytes())
            script.write_text(tcl(job,plan['libraries']['SS']) + query)
            row['script_sha256'] = sha(script)
            check(intact(), 'Input drift')
            row['argv'] = [str(binary),'-no_init','-no_splash','-threads','2','-exit',script.name]
            with log.open('x') as out:
                row['openroad_invocations'] = 1
                row['rc'] = subprocess.run(row['argv'], cwd=folder, stdout=out, stderr=subprocess.STDOUT,
                                           timeout=600).returncode
            check(row['rc']==0 and intact() and sha(script)==row['script_sha256'], 'Failed or changed probe')
            original = (screen/name/'orfs20-SS/sta.log').read_bytes()
            check(hashlib.sha256(original).hexdigest()==reference['hashes']['sta.log'], 'Changed STA report')
            values = parse_pins(log.read_text(), targets, reference['measurement'], original.decode())
            nets = [prioritize(n,values,limits[name,n['worst_pin']]) for n in item['nets']]
            row.update(nets=nets, counts=dict(Counter(n['priority'] for n in nets)),status='MEASURED')
        except ERRORS + (subprocess.SubprocessError,) as exc:
            row['reason'] = str(exc)
        finally:
            row['wall_s'] = time.monotonic()-start
            if log.is_file():
                row['log_sha256']=sha(log)
            save(folder/'receipt.json',row)
            print(name,row['status'],row.get('reason',row.get('counts')),flush=True)
    save(destination/'result.json',receipts)
    return receipts


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('screen','audit','destination','binary'):
        parser.add_argument('--'+key,type=Path,required=True)
    rows=probe(**vars(parser.parse_args()))
    if not rows or any(r['status']!='MEASURED' for r in rows):
        raise SystemExit(1)
