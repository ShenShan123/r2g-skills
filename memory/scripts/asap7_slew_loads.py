"""Read-only connectivity checks for unannotated drivers in ASAP7 DEV runs.

The caller binds both STA logs, the coverage script and the extracted SPEF
to one routed database. Only reviewed no-load driver classes are accepted.
"""
from collections import Counter
import re

from asap7_sta_audit import check


_COVERAGE = r"""
set block [ord::get_db_block]
foreach pin $pins {
  if {[string first / $pin] < 0} {
    foreach b [$block getBTerms] {
      if {[$b getName] ne $pin} {continue}
      set net [$b getNet]
      if {$net eq "NULL" || $net eq ""} {
        puts "PIN $pin PORT [$b getIoType] NONE 0 0 NONE"
      } else {
        set w [$net getWire]
        set wire [expr {$w eq "NULL" || $w eq "" ? "NONE" : "PRESENT"}]
        puts "PIN $pin PORT [$b getIoType] [$net getName] [llength [$net getITerms]] [llength [$net getBTerms]] $wire"
      }
    }
    continue
  }
  lassign [split $pin /] instance port
  set inst [$block findInst $instance]
  set master [[$inst getMaster] getName]
  foreach it [$inst getITerms] {
    set mt [$it getMTerm]
    set label [$mt getName]
    set io [$mt getIoType]
    set net [$it getNet]
    if {$label eq $port} {
      if {$net eq "NULL" || $net eq ""} {
        puts "PIN $pin $master $io NONE 0 0 NONE"
      } else {
        set w [$net getWire]
        set wire [expr {$w eq "NULL" || $w eq "" ? "NONE" : "PRESENT"}]
        puts "PIN $pin $master $io [$net getName] [llength [$net getITerms]] [llength [$net getBTerms]] $wire"
      }
    } elseif {$io eq "INPUT" && $net ne "NULL" && $net ne ""} {
      puts "INPUT $instance/$label [$net getName]"
    }
  }
}
puts COVERAGE_DONE
"""


def _drivers(text):
    found = re.findall(r'^Found (\d+) unannotated drivers\.\n(.*?)'
                       r'^Found (\d+) partially unannotated drivers\.$', text, re.M | re.S)
    check(len(found) == 1, 'Expected one parasitic annotation report')
    count, body, partial = found[0]
    pins = body.split()
    check(int(partial) == 0 and len(pins) == len(set(pins)) == int(count),
          'Incomplete or duplicate driver names')
    check(all(re.fullmatch(r'[A-Za-z_0-9]+(?:/[A-Za-z_0-9]+|\[\d+\])?', p) for p in pins),
          'Unsupported driver name')
    return sorted(pins)


def tcl_suffix(ss_log, ff_log):
    """Append to a fresh SS STA invocation using the identical routed ODB."""
    pins = _drivers(ss_log)
    check(_drivers(ff_log) == pins, 'Different unannotated drivers across views')
    return '\nset pins {' + ' '.join(pins) + '}' + _COVERAGE


def _spef_check(spef, inputs, unused_nets):
    """Resolve exact instance, pin, direction and parent net for each input."""
    names = {}
    nets = set()
    matched = set()
    net = None
    with spef.open() as src:
        for line in src:
            if line.startswith('*D_NET '):
                key = line.split()[1]
                check(key in names and net is None, 'Unresolved or nested SPEF net')
                net = names[key].replace(r'\.', '.')
                check(net not in nets and net not in unused_nets, 'Duplicate or unexpected SPEF net')
                nets.add(net)
            elif line.startswith('*END'):
                net = None
            elif line.startswith('*I '):
                _, term, direction, *_ = line.split()
                inst, pin = term.split(':')
                check(inst in names and net is not None, 'Unresolved SPEF instance')
                name = names[inst] + '/' + pin
                if name in inputs:
                    check(name not in matched and direction == 'I' and net == inputs[name],
                          'Related input does not match SPEF')
                    matched.add(name)
            elif len(line) > 1 and line[0] == '*' and line[1].isdigit():
                key, value = line.split(maxsplit=1)
                check(key not in names, 'Ambiguous SPEF name')
                names[key] = value.strip()
    check(nets and net is None and matched == inputs.keys(), 'Missing SPEF data or related input')


def verify(ss_log, ff_log, coverage_log, spef):
    """Reject incomplete reports, wired drivers and unexplained loads."""
    pins = _drivers(ss_log)
    check(pins == _drivers(ff_log) == _drivers(coverage_log), 'Driver set changed')
    check(coverage_log.rstrip().endswith('\nCOVERAGE_DONE')
          and len(re.findall('^COVERAGE_DONE$', coverage_log, re.M)) == 1
          and not re.search(r'^\[(?:WARNING|ERROR) |^(?:Error|Warning):', coverage_log, re.M),
          'Incomplete or ambiguous coverage run')
    counts = Counter()
    inputs = {}
    expected_inputs = set()
    seen = set()
    ports = []
    unused = set()
    for line in coverage_log.splitlines():
        if line.startswith('INPUT '):
            _, term, net = line.split()
            check(term not in inputs, 'Repeated input')
            inputs[term] = net
        elif line.startswith('PIN '):
            _, pin, cell, direction, net, iterms, bterms, wire = line.split()
            check(pin not in seen and wire == 'NONE', 'Duplicate or wired driver')
            seen.add(pin)
            if net != 'NONE':
                check(net not in unused, 'Repeated single-terminal net')
                unused.add(net)
            if cell == 'PORT':
                check('/' not in pin and direction == 'INPUT' and net != 'NONE'
                      and (iterms, bterms) == ('0', '1'), 'Loaded or unexpected port')
                ports.append(pin)
                counts['unused_primary_input'] += 1
            elif re.fullmatch(r'clkload[0-9]+/Y', pin):
                check(direction == 'OUTPUT' and net == 'NONE' and (iterms, bterms) == ('0', '0'),
                      'Clock load output is connected')
                expected_inputs.add(pin[:-1] + 'A')
                counts['unconnected_clock_load_output'] += 1
            else:
                check(cell.startswith(('HAx', 'FAx')) and pin.endswith(('/CON', '/SN'))
                      and direction == 'OUTPUT' and net != 'NONE' and (iterms, bterms) == ('1', '0'),
                      'Unexpected or loaded cell output')
                instance = pin.split('/')[0]
                terms = ('A', 'B', 'CI') if cell.startswith('FAx') else ('A', 'B')
                expected_inputs.update(instance + '/' + term for term in terms)
                counts[cell[:2] + '_single_terminal_output'] += 1
    check(sorted(seen) == pins and inputs.keys() == expected_inputs, 'Incomplete connectivity records')
    _spef_check(spef, inputs, unused)
    return dict(counts=dict(counts), total=len(seen), partial=0, other_loads=0, wire_count=0,
                ports=ports, related_input_pins_in_spef=len(inputs),
                clock_load_inputs_in_spef=sum(k.startswith('clkload') for k in inputs))
