"""Render the GRT patch inside a pinned SS scratch scene, never into config.mk."""
import re

from asap7_slew_trial import propose


def trial_body(manifest, probe, checkpoint, *, binding, attempted, live_corner, scratch,
               platform_config, fastroute):
    """Do not accept an LLM-supplied Tcl string or even its requested margin."""
    choice = propose(manifest, probe, checkpoint, binding=binding, attempted=attempted,
                     live_corner=live_corner, scratch=scratch)
    if choice['next_step'] != 'scratch_trial':
        return choice, None
    # Support only the reviewed ASAP7 platform syntax. These inputs are taken
    # from the pinned toolchain by the caller, never interpolated verbatim.
    def literal(knob):
        result, = re.findall(r'^export ' + knob + r'\s+\?= (M[1-9][0-9]*)$', platform_config, re.M)
        return result
    first, clock, last = map(literal, ('MIN_ROUTING_LAYER', 'MIN_CLK_ROUTING_LAYER', 'MAX_ROUTING_LAYER'))
    if not int(first[1:]) <= int(clock[1:]) < int(last[1:]):
        raise ValueError('Inconsistent routing layers')
    adj, = re.findall(r'^set_global_routing_layer_adjustment '
                      r'\$::env\(MIN_ROUTING_LAYER\)-\$::env\(MAX_ROUTING_LAYER\) (0\.[0-9]+)$',
                      fastroute, re.M)
    lines = [s for s in platform_config.splitlines() if s.startswith('export DONT_USE_CELLS ')]
    bans = [x for s in lines for x in s.split('=', 1)[1].split()]
    if not bans or not all(re.fullmatch('[A-Za-z0-9*_.]+', x) for x in bans):
        raise ValueError('Invalid cell exclusions')
    body = '''
if {![grt::have_routes]} {error "Missing global routes"}
set_routing_layers -signal %s-%s -clock %s-%s
set_global_routing_layer_adjustment %s-%s %s
estimate_parasitics -global_routing
measure_live before
set_dont_use {%s}
global_route -start_incremental
repair_design -verbose -slew_margin %d
detailed_placement
check_placement -verbose
global_route -end_incremental -resistance_aware -congestion_report_file trial.rpt
estimate_parasitics -global_routing
measure_live after
report_check_types -max_slew -max_capacitance -violators -format end -digits 5
write_db trial.odb
puts TRIAL_DONE
''' % (first, last, clock, last, first, last, adj, ' '.join(bans), choice['margin'])
    return choice, body
