"""Render the GRT patch inside a pinned SS scratch scene, never into config.mk."""
import re

from asap7_slew_trial import allowed_margins, propose


def trial_body(manifest, probe, checkpoint, *, binding, attempted, live_corner, scratch,
               platform_config, fastroute):
    """Do not accept an LLM-supplied Tcl string or even its requested margin."""
    choice = propose(manifest, probe, checkpoint, binding=binding, attempted=attempted,
                     live_corner=live_corner, scratch=scratch)
    if choice['next_step'] != 'scratch_trial':
        return choice, None
    return choice, render_action(manifest, choice['margin'], platform_config=platform_config,
                                 fastroute=fastroute)


def render_action(manifest, margin, *, platform_config, fastroute):
    """Render only. The caller binds the scratch scene and owns every stage gate."""
    if type(margin) is not int or margin not in allowed_margins(manifest):
        raise ValueError('Slew margin outside the task action space')
    # Support only the reviewed ASAP7 platform syntax. These inputs are taken
    # from the pinned toolchain by the caller, never interpolated verbatim.
    def declarations(knob):
        return [s.strip() for s in platform_config.splitlines()
                if re.match(r'^\s*(?:export\s+)?' + knob + r'\b', s)]

    def literal(knob):
        line, = declarations(knob)
        result, = re.findall(r'^export ' + knob + r'\s+\?= (M[1-9][0-9]*)$', line)
        return result
    first, clock, last = map(literal, ('MIN_ROUTING_LAYER', 'MIN_CLK_ROUTING_LAYER', 'MAX_ROUTING_LAYER'))
    if not int(first[1:]) <= int(clock[1:]) < int(last[1:]):
        raise ValueError('Inconsistent routing layers')
    command, = [s.strip() for s in fastroute.splitlines()
                if s.lstrip().startswith('set_global_routing_layer_adjustment')]
    adj, = re.findall(r'^set_global_routing_layer_adjustment '
                      r'\$::env\(MIN_ROUTING_LAYER\)-\$::env\(MAX_ROUTING_LAYER\) (0\.[0-9]+)$',
                      command)
    bans = []
    for i, line in enumerate(declarations('DONT_USE_CELLS')):
        match = re.fullmatch(r'export DONT_USE_CELLS\s+(\+?=)\s+(.+)', line)
        if not match or match[1] != ('+=' if i else '='):
            raise ValueError('Unsupported cell exclusion override')
        bans.extend(match[2].split())
    if not bans or not all(re.fullmatch('[A-Za-z0-9*_.]+', x) for x in bans):
        raise ValueError('Invalid cell exclusions')
    return '''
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
''' % (first, last, clock, last, first, last, adj, ' '.join(bans), margin)
