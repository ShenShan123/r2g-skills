"""Read-only pre-action physical covariates from a measured ASAP7 SS state.

A state can be the root, or the parent of a margin probe. The caller chooses
that state. Descendants, sibling actions and their verdicts are never read.
No field here authorizes execution. Unmeasured values remain None.
"""
from collections import Counter, defaultdict
from pathlib import Path
import re

import feedback_coupling as coupling
from asap7_sta_audit import check, read, sha


FIELDS = (
    'slew_violations_per_mapped_net', 'slew_violating_net_fraction',
    'driver_slew_excess_ratio', 'peak_slew_excess_ratio', 'slew_concentration',
    'max_fanout', 'violating_max_fanout', 'critical_max_fanout',
    'endpoint_boundary_fraction', 'setup_pin_proxy_fraction',
    # Neither the number of pinless nets nor the STA endpoint population was
    # recorded in this producer. Never silently substitute the above proxies.
    'slew_violations_per_total_net', 'violating_endpoint_fraction',
)


def _internal_nets(bindings):
    """Return the declared unique internal driver pin and load count per net.

    The TSV producer labels a single OUTPUT instance. Missing/ambiguous
    drivers (including power nets) cannot supply an internal fanout. Require
    one and only one pin on that instance before attributing its transition.
    """
    grouped = defaultdict(list)
    for pin, row in bindings.items():
        grouped[row['net']].append(pin)
    drivers, loads = {}, {}
    for net, pins in grouped.items():
        sources = {bindings[p]['driver'] for p in pins}
        check(len(sources) == 1, 'conflicting driver declarations')
        instance = sources.pop()
        if instance:
            pins_on_driver = [p for p in pins if p.rpartition('/')[0] == instance]
            if len(pins_on_driver) == 1:
                drivers[net] = pins_on_driver[0]
                loads[net] = len(pins)-1
    return len(grouped), drivers, loads


def _values(metrics, log, checks, bindings):
    values = dict.fromkeys(FIELDS)
    count, drivers, loads = _internal_nets(bindings)
    check(count > 0 and len(checks) == metrics['setup_count'] > 0, 'empty observation')
    values['max_fanout'] = max(loads.values(), default=None)
    values['endpoint_boundary_fraction'] = sum(c['type'] == 'output_delay' for c in checks)/len(checks)
    ports = re.findall(r'^PORTS (\d+) (\d+) (\d+)$', log, re.M)
    if len(ports) == 1:
        counts = tuple(map(int, ports[0]))
        if (counts == tuple(metrics.get(k) for k in ('inputs', 'outputs', 'registers'))
                and sum(counts[1:]) > 0):
            # all_registers -clock_pins + all_outputs is an observable scale,
            # not the number of analyzed data, async and output endpoints.
            values['setup_pin_proxy_fraction'] = len(checks)/sum(counts[1:])
    path_pins = {pt['pin'] for c in checks for pt in c['source_path']}
    if path_pins <= bindings.keys():
        # Maximum of internal nets on *failing data paths*, excluding clocks.
        critical = {bindings[p]['net'] for p in path_pins}
        values['critical_max_fanout'] = max((loads[n] for n in critical & loads.keys()), default=None)

    limits = coupling._violations(metrics, log)['slew']
    values['slew_violations_per_mapped_net'] = len(limits)/count
    if not limits:
        values['slew_violating_net_fraction'] = 0.
        return values
    # Only max-slew rows. The same pin may separately violate capacitance.
    section = log.split('\nmax slew\n', 1)[1].split('\nmax capacitance\n', 1)[0]
    excess = {}
    for line in section.splitlines():
        if '(VIOLATED)' in line:
            pin, limit, actual, _, _ = line.split()
            check(float(limit) == limits[pin], 'mismatched pin limit')
            excess[pin] = (float(actual)-limits[pin])/limits[pin]
    check(excess.keys() == limits.keys(), 'incomplete slew data')
    values['peak_slew_excess_ratio'] = max(excess.values())
    if excess.keys() <= bindings.keys():
        nets = Counter(bindings[pin]['net'] for pin in excess)
        values['slew_violating_net_fraction'] = len(nets)/count
        values['slew_concentration'] = max(nets.values())/len(excess)
        if nets.keys() <= drivers.keys():
            values['violating_max_fanout'] = max(loads[n] for n in nets)
            # An unreported driver cannot be reconstructed from a sink value.
            values['driver_slew_excess_ratio'] = max(
                (excess[drivers[n]] for n in nets if drivers[n] in excess), default=None)
    return values


def extract(row):
    """Read only the authenticated SS files for this physical parent."""
    try:
        d = Path(row['out'])
        # Require the live producer, layout, report hashes, units, binding,
        # STA counts and reporting precision checks used by the planner.
        if coupling.observe(d, row)['status'] != 'MEASURED':
            return dict.fromkeys(FIELDS)
        values = _values(row['metrics']['SS'], (d/'SS.log').read_text(),
                         read(d/'joint-paths.json')['checks'], coupling._bindings(d/'joint-bindings.tsv'))
        check(all(sha(d/name) == row['artifacts'][name]
                  for name in ('SS.log', 'joint-paths.json', 'joint-bindings.tsv')), 'changed SS input')
        return values
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError):
        return dict.fromkeys(FIELDS)
