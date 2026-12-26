"""RVT NLDM single-clock qualification. Only the smoke case creates an SDC."""
from decimal import Decimal, InvalidOperation
import gzip
import hashlib
from pathlib import Path
import re
import sys

import engineer_executor as executor
from t2a_task_manifests import allowlist
from t2_nb_firstlook import REFERENCE_POLICY

CODE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE/'r2g-skills/signoff-loop/scripts/flow'))
from platform_capability import probe_platform


def capability(flow):
    cap = probe_platform(str(flow), 'asap7')
    # Make success does not qualify a signoff deck.
    return {**cap, 'formal_launch_allowed': False,
            'unverified_checks': ['A2_drc_full_deck', 'A3_lvs', 'A5_antenna'],
            'profile': executor.ASAP7_VERSION}


def require_formal(cap):
    if (cap.get('platform') != 'asap7' or cap.get('strict_signoff_ready') is not True
            or cap.get('formal_launch_allowed') is not True or cap.get('unverified_checks')):
        raise ValueError('ASAP7 strict signoff unavailable. No formal launch.')


def period_ps(ns):
    try:
        ps = Decimal(str(ns))*1000
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('Invalid clock period') from exc
    if not ps.is_finite() or not 0 < ps <= 2147483647 or ps != ps.to_integral_value():
        raise ValueError('Expected positive whole ps supported by ABC')
    return str(int(ps))


def one_clock(top, port, ns, *, legacy_u80=False):
    if not all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) for name in (top, port)):
        raise ValueError('Single-clock template requires literal design and port names')
    if legacy_u80:
        # Only the old clock is converted. Its source SDC has no IO delay.
        return f"""current_design {top}
set clk_port_name {port}
set clk_period {period_ps(ns)}
set clk_port [get_ports $clk_port_name]
if {{[llength $clk_port] != 1}} {{error "Expected exactly one task clock port"}}
create_clock -name core_clk -period $clk_period $clk_port
set_clock_uncertainty 0.0 [get_clocks *]
"""
    # Match the ORFS gcd IO delay convention. Do not infer clocks from RTL.
    return f"""current_design {top}
set clk_name core_clock
set clk_port_name {port}
set clk_period {period_ps(ns)}
set clk_io_pct 0.2
set clk_port [get_ports $clk_port_name]
if {{[llength $clk_port] != 1}} {{error "Expected exactly one task clock port"}}
create_clock -name $clk_name -period $clk_period $clk_port
set non_clock_inputs [all_inputs -no_clocks]
set_input_delay [expr $clk_period * $clk_io_pct] -clock $clk_name $non_clock_inputs
set_output_delay [expr $clk_period * $clk_io_pct] -clock $clk_name [all_outputs]
"""


def config_text(config):
    return ''.join(f'export {k} = {v}\n' for k, v in sorted(config.items()))


def manifest(project, top, port, ns, utilization, *, legacy_u80=False):
    """Build a new task from a declared input list. Never mutate an existing SDC."""
    if type(utilization) is not int or not 5 <= utilization <= 90:
        raise ValueError('CORE_UTILIZATION must be a supported percentage')
    sdc = project/'constraints/constraint.sdc'
    if legacy_u80 and (period_ps(ns)!='5000' or utilization!=80):
        raise ValueError('Changed U80 clock or utilization')
    if sdc.read_text() != one_clock(top, port, ns,legacy_u80=legacy_u80):
        raise ValueError('SDC does not match the registered single-clock template')
    files = sorted((project/'rtl').rglob('*'))
    if not files or any(f.is_symlink() or not f.is_file() or f.suffix not in ('.v','.sv')
                        for f in files):
        raise ValueError('Require an explicit flat RTL file list')
    for f in [sdc, *files]:
        if f.resolve() != f or not re.fullmatch(r'[/A-Za-z0-9_.+-]+', str(f)):
            raise ValueError('Unbound project input or nonliteral Make path')
    cfg = dict(PLATFORM='asap7', ASAP7_USE_VT='RVT', LIB_MODEL='NLDM', CORNER='BC',
               DESIGN_NAME=top, VERILOG_FILES=' '.join(map(str, files)), SDC_FILE=str(sdc),
               CORE_UTILIZATION=str(utilization), CORE_ASPECT_RATIO='1', CORE_MARGIN='0.5',
               PLACE_DENSITY='0.90', ABC_AREA='0', ABC_CLOCK_PERIOD_IN_PS=period_ps(ns))
    if legacy_u80:
        cfg.update(ABC_AREA='1', SYNTH_MEMORY_MAX_BITS='131072')
    allowed = allowlist(cfg)
    # M4 is the lowest clock layer. Keep every editable interval ordered.
    allowed['MIN_ROUTING_LAYER'] = dict(type='enum', values=['M2','M3','M4'])
    allowed['MAX_ROUTING_LAYER'] = dict(type='enum', values=['M4','M5','M6','M7'])
    for key in list(allowed):
        if 'ANTENNA' in key or key in {'DIE_AREA','CORE_AREA','CORE_MARGIN'}:
            del allowed[key]
    area = {k:dict(ref=None,ref_stage='initial_2_1_floorplan',unit='um^2',max_rel_increase=1.)
            for k in ('stdcell','core','die')}
    area['stdcell'].update(max_rel_increase=None, soft_rel_increase=0.55)
    task = executor.configure(dict(
        **executor.ASAP7_PROFILE, schema='t2a-task-envelope-v1',
        task=project.name, source_project=str(project), expected_clock_period_ns=float(ns),
        clock_port=port, routing_policy='explicit-hook-v1', require_execution_binding=True,
        initial_config=cfg, initial_config_sha256=hashlib.sha256(config_text(cfg).encode()).hexdigest(),
        allowlist=allowed, area=area, area_reference_policy=REFERENCE_POLICY,
        util_variable='CORE_UTILIZATION', util_unit='percent_0_to_100',
        PLACE_DENSITY_unit='fraction_0_to_1', paper_data=False, write_back=False))
    task['immutable'] = dict(knobs=sorted(set(cfg)-set(allowed)),
                             files={str(f.relative_to(project)):'sha256:'+hashlib.sha256(f.read_bytes()).hexdigest()
                                    for f in [sdc, *files]})
    return task


def verify_libraries(effective):
    """Tie corner and time unit to the actual five files resolved by Make."""
    libraries = effective['LIB_FILES']['value'].split()
    rows = []
    for fname in libraries:
        path = Path(fname)
        with (gzip.open if fname.endswith('.gz') else open)(path,'rt') as f:
            header = f.read(150000)
        attr = {}
        for key in ('nom_voltage','nom_temperature','time_unit'):
            value = re.search(r'^\s*'+key+r'\s*:\s*"?([^";\s]+)',header,re.M)
            if not value:
                raise ValueError('Missing '+key+' in '+path.name)
            attr[key] = value[1]
        if (attr['time_unit'] != '1ps' or '_RVT_FF_nldm_' not in path.name
                or Decimal(attr['nom_voltage']) != Decimal('0.77') or Decimal(attr['nom_temperature']) != 0):
            raise ValueError('ASAP7 RVT FF library mismatch: '+path.name)
        rows.append(dict(path=fname, sha256=hashlib.sha256(path.read_bytes()).hexdigest(), **attr))
    if len(rows) != 5 or len({r['sha256'] for r in rows}) != 5:
        raise ValueError('Expected five distinct ASAP7 libraries')
    return rows
