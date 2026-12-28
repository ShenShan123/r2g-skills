"""Scratch-only ASAP7 RVT GRT feedback. No provider, signoff or memory writes.

    ctx = prepare(name, pressure_sdc)
    base = step(ctx, root / 'baseline')
    sized = step(ctx, root / 'sized', {'op': 'setup', 'margin': 0}, base)
    buffered = step(ctx, root / 'buffered', {'op': 'slew', 'slew': 10, 'cap': 0}, sized)

A caller can branch from any measured parent, including the original baseline.
Each view reloads the persisted ODB, avoiding stale in-memory routing estimates.
Use separate processes for concurrent steps (child CPU accounting).
"""
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import resource
import shutil
import subprocess
import time

from asap7_sta_audit import check, overlay, read, save, scalar, sha
from asap7_threeway import patch

CORNERS = ('SS', 'FF')
FLAGS = dict(strict='UNKNOWN', paper_data=False, write_back=False,
             formal_launch_allowed=False, automatic_execution=False)


@dataclass(frozen=True)
class Scene:
    name: str
    sdc: Path
    source_odb: Path
    period_ps: int
    binding: str
    top: str
    profile: str
    floorplan_log: Path | None
    pins: tuple
    external: bool


def _scenario(sdc, top=None, port=None):
    # read_sdc can execute Tcl. Only accept the complete, fixed benchmark grammar.
    lines = sdc.splitlines()
    check(len(lines) == 6, 'Expected the orfs20 clock and IO profile')
    design = re.fullmatch(r'current_design ([A-Za-z_]\w*)', lines[0])
    clock = re.fullmatch(r'create_clock -name core_clk -period (\d+) \[get_ports \{([A-Za-z_]\w*)\}\]', lines[1])
    check(design and clock, 'Invalid design or clock')
    period = int(clock[1])
    top, port = top or design[1], port or clock[2]
    source = (f'current_design {top}\ncreate_clock -name core_clk -period 5000.0000 '
              '[get_ports {' + port + '}]\nset_clock_uncertainty 0.0000 core_clk\n'
              'set_propagated_clock [get_clocks {core_clk}]\n')
    check(overlay(source, top, port, period, 'orfs20') == sdc, 'Changed or unsupported pressure SDC')
    return top, period


def prepare(name, sdc, *, source_odb=None, floorplan_log=None):
    """Lock the frozen case, or screen an external ASAP7 GRT under the same tool profile.

    An external case borrows platform and action limits only. Its floorplan
    area check stays unknown without the corresponding 2_1_floorplan.log.
    """
    import asap7_threeway_backend as b
    check(re.fullmatch(r'[A-Za-z0-9_.-]+', name), 'Invalid case name')
    external = source_odb is not None
    check(external or name in b.designs, 'Need source_odb for new RTL')
    profile = name if name in b.designs else b.designs[0]
    files = b.inputs(profile)
    sdc = Path(sdc).resolve(strict=True)
    if external:
        source = Path(source_odb).resolve(strict=True)
        check(source.is_file() and source.suffix == '.odb', 'Expected a global route database')
        floor = Path(floorplan_log).resolve(strict=True) if floorplan_log else None
        common = b.identify(profile)
        pins = {str(p): common[str(p)] for k, p in files.items()
                if k in ('binary','suppressions','manifest','setrc','platform','screenplan')
                or k.startswith('lib_')}
        route = b.platform / 'fastroute.tcl'
        pins[str(route)] = sha(route)
        pins[str(source)] = sha(source)
        if floor:
            pins[str(floor)] = sha(floor)
        job = {}
    else:
        check(floorplan_log is None, 'Frozen floorplan cannot be overridden')
        source = files['odb']
        floor = source.parents[1] / 'logs/2_1_floorplan.log'
        pins = b.bound(name)['inputs']
        job = b.p['jobs'][name]
    pins[str(sdc)] = sha(sdc)
    top, period = _scenario(sdc.read_text(), job.get('top'), job.get('port'))
    for module in ('asap7_feedback_eda','asap7_threeway_backend','asap7_sta_audit',
                   'asap7_threeway','asap7_slew_render','asap7_slew_trial'):
        path = Path(__file__).resolve().with_name(module + '.py')
        pins[str(path)] = sha(path)
    key = json.dumps([name, str(source), str(sdc), external, pins], sort_keys=True)
    return Scene(name, sdc, source, period, hashlib.sha256(key.encode()).hexdigest(),
                 top, profile, floor, tuple(sorted(pins.items())), external)


def _render(manifest, action, **platform):
    check(type(action) is dict, 'Expected one bounded action')
    if action.get('op') == 'slew':
        check(set(action) == {'op','slew','cap'}, 'Invalid slew action')
        return patch(manifest, dict(slew=action['slew'], cap=action['cap']), **platform)
    check(action.get('op') == 'setup' and set(action) == {'op','margin'}, 'Invalid setup action')
    margin = action['margin']
    rule = manifest['allowlist']['SETUP_SLACK_MARGIN']
    check(type(margin) is int and margin in (0, 200) and rule['type'] == 'enum'
          and str(margin) in rule['values'] and 'SETUP_SLACK_MARGIN' not in manifest['immutable']['knobs'],
          'Invalid setup margin')
    # Preserve the same platform, placement and incremental routing sequence.
    body = patch(manifest, dict(slew=10, cap=0), **platform)
    target = 'repair_design -verbose -slew_margin 10\n'
    check(body.count(target) == 1, 'Unexpected repair template')
    return body.replace(target, f'repair_timing -setup -setup_margin {margin} -repair_tns 100 -verbose\n')


MEASURE = r"""
if {![grt::have_routes]} {error "Missing global routes"}
puts "TOP [[ord::get_db_block] getName]"
check_placement -verbose
puts PLACEMENT_OK
estimate_parasitics -global_routing
check_setup -verbose
measure_live view
report_tns -max -digits 6
report_tns -min -digits 6
set inps [all_inputs -no_clocks]
set outs [all_outputs]
set regs [all_registers -clock_pins]
set dpins [all_registers -data_pins]
puts "PORTS [llength $inps] [llength $outs] [llength $regs]"
foreach {key src dst} [list rr $regs $dpins ir $inps $dpins ro $regs $outs io $inps $outs] {
    puts "BEGIN $key"
    report_checks -from $src -to $dst -path_delay max -format summary -digits 5
    puts "END $key"
}
report_check_types -max_slew -max_capacitance -violators -format end -digits 5
puts FEEDBACK_DONE
"""


def _parse(text, top, counts):
    check(text.rstrip().endswith('FEEDBACK_DONE') and
          not re.search(r'^\[(WARNING|ERROR) |^(Warning|Error):', text, re.M),
          'Incomplete or ambiguous view')
    check(re.findall(r'^ time (\S+)', text, re.M) == ['1ps'] and
          re.findall(r'^TOP (.+)$', text, re.M) == [top] and
          text.splitlines().count('PLACEMENT_OK') == 1, 'Wrong unit, design or placement')
    ports, = re.findall(r'^PORTS (\d+) (\d+) (\d+)$', text, re.M)
    stats = counts(text, 'view')
    stats.update(zip(('inputs','outputs','registers'), map(int, ports)))
    check(all(stats[k] > 0 for k in ('inputs','outputs','registers','instances','rounded_area_um2')),
          'Incomplete interface or area')
    for kind, edge in [('setup','max'), ('hold','min')]:
        n = stats[kind + '_count'] = stats.pop(kind)
        tns = stats[kind + '_tns_ps'] = scalar(text, rf'^tns {edge} (\S+)$')
        slack = stats[kind + '_ps']
        check((n > 0 and tns < 0 and slack < 0) or (not n and tns == 0 and slack >= 0),
              'Inconsistent timing violation count')
    for group in ('rr','ir','ro','io'):
        block, = re.findall(rf'^BEGIN {group}\n(.*?)^END {group}$', text, re.M|re.S)
        if group != 'rr' and block.strip().endswith('No paths found.'):
            stats[group + '_ps'] = None
        else:
            values = [float(x) for x in re.findall(r'^.+[ \t]+([-+]?\d+\.\d+)$', block, re.M)]
            check(values and all(math.isfinite(x) and abs(x) < 1e20 for x in values),
                  'Missing timing path group ' + group)
            stats[group + '_ps'] = min(values)
    return stats


def _tool(out, binary, label, body, inputs, cost, timeout):
    script, log = out / (label + '.tcl'), out / (label + '.log')
    with script.open('x') as f:
        f.write(body)
    cmd = [str(binary), '-no_init','-no_splash','-threads','6','-exit',script.name]
    receipt = dict(command=cmd, script_sha256=sha(script), rc=None, inputs_verified=False,
                   openroad_invocations=1, model_requests=0, tokens=0, orfs_flows=0, **FLAGS)
    start = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    cost['openroad_invocations'] += 1
    try:
        with log.open('x') as f:
            receipt['rc'] = subprocess.run(cmd, cwd=out, stdout=f, stderr=subprocess.STDOUT,
                                           timeout=timeout).returncode
        receipt['inputs_verified'] = (sha(script) == receipt['script_sha256'] and
                                      all(sha(Path(f)) == h for f,h in inputs.items()))
        check(receipt['rc'] == 0 and receipt['inputs_verified'], f'{label} failed or inputs changed')
        return log.read_text()
    finally:
        u = resource.getrusage(resource.RUSAGE_CHILDREN)
        receipt.update(wall_s=time.monotonic()-start, log_sha256=sha(log),
                       cpu_s=u.ru_utime+u.ru_stime-cpu.ru_utime-cpu.ru_stime)
        for key in ('wall_s','cpu_s'):
            cost[key] += receipt[key]
        save(out / (label + '.receipt.json'), receipt)


def _parent(ctx, parent):
    out = Path(parent['out'])
    check(parent == read(out / 'result.json') and parent['status'] == 'MEASURED'
          and parent['binding'] == ctx.binding and parent['placement_ok'] is True
          and parent['strict'] == 'UNKNOWN', 'Unverified parent or scene mismatch')
    db = out / 'trial.odb'
    check(str(db) == parent['odb'] and sha(db) == parent['odb_sha256'], 'Changed parent layout')
    for name, digest in parent['artifacts'].items():
        check(sha(out / name) == digest, 'Changed parent evidence')
    return db


def step(ctx, out, action=None, parent=None, *, timeout=750, inspect_paths=False):
    """Measure the immutable starting point or branch from a measured result."""
    import asap7_threeway_backend as b
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    cost = dict(openroad_invocations=0, wall_s=0., cpu_s=0., model_requests=0, tokens=0, orfs_flows=0)
    result = dict(name=ctx.name, out=str(out), binding=ctx.binding, action=action, external=ctx.external,
                  period_ps=ctx.period_ps, parent_sha256=None, status='UNKNOWN', error=None, metrics={},
                  area_ok=None, placement_ok=None, odb=None, odb_sha256=None, cost=cost, **FLAGS)
    try:
        check((action is None) == (parent is None), 'An edit requires a measured parent')
        inputs = dict(ctx.pins)
        db = out / 'trial.odb'
        files = b.inputs(ctx.profile)
        source = ctx.source_odb
        if parent is not None:
            source = _parent(ctx, parent)
            result['parent_sha256'] = inputs[str(source)] = parent['odb_sha256']
            receipt = source.parent / 'result.json'
            inputs[str(receipt)] = sha(receipt)
        check(all(sha(Path(f)) == h for f,h in inputs.items()), 'Changed input')
        shutil.copyfile(ctx.sdc, out / 'constraint.sdc')
        inputs[str(out / 'constraint.sdc')] = inputs[str(ctx.sdc)]
        check(sha(out / 'constraint.sdc') == inputs[str(ctx.sdc)], 'Pressure SDC mismatch')
        save(out / 'inputs.json', dict(files=inputs, source_odb=str(source), sdc=str(ctx.sdc),
                                       profile=ctx.profile, binding=ctx.binding))
        manifest = read(files['manifest'])
        if action is None:
            shutil.copyfile(source, db)
            check(sha(db) == inputs[str(source)], 'Baseline ODB copy mismatch')
        else:
            check(re.fullmatch(r'[/A-Za-z_0-9.+-]+', str(source)), 'Bad parent ODB path')
            edit = _render(manifest, action, platform_config=files['platform'].read_text(),
                           fastroute=(b.platform/'fastroute.tcl').read_text())
            body = b.init(ctx.profile, 'SS', source) + b.metrics + edit
            raw = _tool(out, files['binary'], 'edit', body, inputs, cost, timeout)
            check(raw.rstrip().endswith('TRIAL_DONE'), 'Edit did not complete')
            result['edit_warnings'] = sorted(set(re.findall(r'^\[WARNING ([^\]]+)\]', raw, re.M)))
        inputs[str(db)] = sha(db)
        metrics = {}
        for corner in CORNERS:
            body = b.init(ctx.profile, corner, db.name) + b.metrics + MEASURE
            if corner == 'SS' and inspect_paths:
                from feedback_coupling import inline
                check(body.count('puts FEEDBACK_DONE') == 1, 'ambiguous observation point')
                body = body.replace('puts FEEDBACK_DONE', inline() + '\nputs FEEDBACK_DONE')
            raw = _tool(out, files['binary'], corner, body, inputs, cost, timeout)
            metrics[corner] = _parse(raw, ctx.top, b.counts)
        for key in ('instances','rounded_area_um2','inputs','outputs','registers'):
            check(metrics['SS'][key] == metrics['FF'][key], 'Inconsistent corner observations')
            if parent and key in ('inputs','outputs','registers'):
                check(parent['metrics']['SS'][key] == metrics['SS'][key], 'Interface changed')
        if ctx.floorplan_log:
            area = scalar(ctx.floorplan_log.read_text(), r'^Design area (\d+) um\^2')
            limit = (area - .5) * (1 + manifest['area']['stdcell']['soft_rel_increase'])
            result['area_ok'] = metrics['SS']['rounded_area_um2'] + .5 <= limit
        result.update(status='MEASURED', placement_ok=True, metrics=metrics,
                      odb=str(db), odb_sha256=inputs[str(db)])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
    result['artifacts'] = {p.name:sha(p) for p in sorted(out.iterdir()) if p.is_file() and p != out/'trial.odb'}
    save(out / 'result.json', result)
    return result
