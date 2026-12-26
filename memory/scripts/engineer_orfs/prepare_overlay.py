"""Apply the SKY130HD DEV edits to a fresh ORFS flow overlay.

Usage: python3 prepare_overlay.py /path/to/orfs/flow NEW_ORFS_ROOT /path/to/yosys-abc
Use the generated flow with R2G_ENGINEER_EXECUTOR=sky130hd-abc-cts-v1.
Only the Makefile and scripts are copied. The remaining flow inputs are links.
"""
from pathlib import Path
import argparse
import os
import shutil


# Like the ORFS AutoTuner, change only the layer adjustment in an isolated
# hook. The make default (0.5) must never override a platform default.
STOCK_CAPACITY_REDUCTION = "0.2"
ROUTING_RULE = """
ifeq ($(origin ROUTING_LAYER_ADJUSTMENT),command line)
override export FASTROUTE_TCL := $(SCRIPTS_DIR)/r2g_fastroute.tcl
endif
"""


def parameterized_route(text):
    """Only adapt the reviewed single-range clock+signal platform contract."""
    lines = [x.strip() for x in text.splitlines() if x.strip() and not x.strip().startswith('#')]
    prefix = 'set_global_routing_layer_adjustment $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER) '
    if lines != [prefix+STOCK_CAPACITY_REDUCTION,
                 'set_routing_layers -clock $::env(MIN_CLK_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)',
                 'set_routing_layers -signal $::env(MIN_ROUTING_LAYER)-$::env(MAX_ROUTING_LAYER)']:
        raise ValueError('Incompatible SKY130HD FastRoute contract')
    lines[0] = prefix+'$::env(ROUTING_LAYER_ADJUSTMENT)'
    lines.append('puts "R2G_ROUTE_ADJUSTMENT $::env(ROUTING_LAYER_ADJUSTMENT)"')
    return '\n'.join(lines)+'\n'


def patch(rel,*edits):
    text=(src/rel).read_text()
    for a,b in edits:
        if text.count(a)!=1:
            raise ValueError(f'Incompatible ORFS revision in {rel}: {a[:50]}')
        text=text.replace(a,b)
    (dest/rel).write_text(text)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('flow',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('yosys_abc',type=Path)
    parser.add_argument('--bind-routing-adjustment',action='store_true')
    args=parser.parse_args()
    src=args.flow.resolve(strict=True)
    root=args.output.resolve()
    abc=args.yosys_abc.resolve(strict=True)
    if not abc.is_file() or not os.access(abc,os.X_OK) or not (src/'Makefile').is_file():
        parser.error('Expected an ORFS flow directory and an executable yosys-abc')
    if root==src or root.is_relative_to(src) or root.exists():
        parser.error('Choose a new output directory outside the source flow')
    dest=root/'flow'
    dest.mkdir(parents=True)
    for entry in src.iterdir():
        if entry.name not in {'Makefile','scripts','results','objects','logs','reports','work'}:
            (dest/entry.name).symlink_to(entry)
    shutil.copytree(src/'scripts',dest/'scripts',ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('bind_abc.tcl','repair_cells.tcl','pin_spacing.tcl'):
        shutil.copyfile(Path(__file__).with_name(name),dest/'scripts'/name)
    (dest/'scripts/r2g-abc').symlink_to(abc)
    # Only the task manifest may supply the default period. Reject a stale cache.
    patch('scripts/synth_preamble.tcl',('    lappend abc_args -D $clock_period','''    if {![string is integer -strict $clock_period] || $clock_period <= 0 ||
          $clock_period ne $::env(ABC_CLOCK_PERIOD_IN_PS)} { error "Stale or invalid ABC clock target" }
    source $::env(SCRIPTS_DIR)/bind_abc.tcl
    set abc_args [lreplace $abc_args 0 1 -script [target_script $abc_script $clock_period]]
    lappend abc_args -D $clock_period'''))
    if args.bind_routing_adjustment:
        stock = (src/'platforms/sky130hd/fastroute.tcl').read_text()
        (dest/'scripts/r2g_fastroute.tcl').write_text(parameterized_route(stock))
    variables = 'include $(FLOW_HOME)/scripts/variables.mk'
    routing_edits = [(variables, variables + ROUTING_RULE)] if args.bind_routing_adjustment else []
    patch('Makefile',*routing_edits,
          ('$(eval $(call do-copy,3_place,3_5_place_dp.odb,))','''ifeq ($(ENABLE_PLACE_REPAIR_TIMING),1)
$(eval $(call do-copy,3_place,3_6_place_repair_timing.odb,))
else
$(eval $(call do-copy,3_place,3_5_place_dp.odb,))
endif'''),('do-3_5_place_dp do-3_place do-3_place.sdc','do-3_5_place_dp do-3_place.sdc $(if $(filter 1,$(ENABLE_PLACE_REPAIR_TIMING)),do-3_6_place_repair_timing) do-3_place'))
    patch('scripts/io_placement.tcl',('  source_step_tcl PRE IO_PLACEMENT',"""  source_step_tcl PRE IO_PLACEMENT
  if {[info exists ::env(R2G_PIN_AVOID)] && $::env(R2G_PIN_AVOID) eq "1"} {
    source $::env(SCRIPTS_DIR)/pin_spacing.tcl
    set ::env(PLACE_PINS_ARGS) [r2g_pin_exclusions]
  }"""))
    patch('scripts/cts.tcl',('load_design 3_place.odb 3_place.sdc','''set prior 3_5_place_dp
if {[info exists ::env(ENABLE_PLACE_REPAIR_TIMING)] && $::env(ENABLE_PLACE_REPAIR_TIMING) eq "1"} {
  set prior 3_6_place_repair_timing
}
set active_sha [lindex [exec sha256sum $::env(RESULTS_DIR)/3_place.odb] 0]
if {$active_sha ne [lindex [exec sha256sum $::env(RESULTS_DIR)/$prior.odb] 0]} {
  error "CTS placement provenance mismatch"
}
load_design 3_place.odb 3_place.sdc
puts "R2G_CTS_INPUT $prior $active_sha"'''))
    patch('scripts/repair_timing_post_place.tcl',
      ('log_cmd repair_timing -repair_tns',"""source $::env(SCRIPTS_DIR)/repair_cells.tcl
if {![info exists ::env(DONT_USE_CELLS)] || ![llength $::env(DONT_USE_CELLS)]} {
  error "Missing platform cell exclusions for early repair"
}
set exclusions [lsort -unique $::env(DONT_USE_CELLS)]
set before_repair [repair_exclusions $exclusions]
set_dont_use $exclusions
log_cmd repair_timing -repair_tns"""),
      ('source_step_tcl POST REPAIR_TIMING_POST_PLACE',"""source_step_tcl POST REPAIR_TIMING_POST_PLACE
check_repair_cells $exclusions $before_repair"""),
      ('orfs_write_db $::env(RESULTS_DIR)/3_6_place_repair_timing.odb','''orfs_write_db $::env(RESULTS_DIR)/3_6_place_repair_timing.odb
puts "R2G_POSTPLACE_OUTPUT [lindex [exec sha256sum $::env(RESULTS_DIR)/3_6_place_repair_timing.odb] 0]"'''))
    patch('scripts/synth.tcl',('  log_cmd abc {*}$abc_args','  log_cmd abc {*}$abc_args -exe $::env(SCRIPTS_DIR)/r2g-abc'),('  extract_fa\n','''  set fa_args {}
  if {[info exists ::env(R2G_FA_MODE)]} {
    if {$::env(R2G_FA_MODE) eq "half"} {set fa_args {-ha}}
    if {$::env(R2G_FA_MODE) eq "full"} {set fa_args {-fa}}
  }
  puts "R2G_ADDER_EXTRACTION $fa_args"
  extract_fa {*}$fa_args
'''),('set synth_full_args [env_var_or_empty SYNTH_ARGS]','''set synth_full_args [env_var_or_empty SYNTH_ARGS]
if {[info exists ::env(R2G_USE_BOOTH)] && $::env(R2G_USE_BOOTH) eq "1"} {
  lappend synth_full_args -booth
  puts "R2G_BOOTH_REQUESTED"
}'''),('  log_cmd abc_new {*}$abc_args','''  set mapped_script [target_script $::env(SCRIPTS_DIR)/abc_speed_gia_only.script $clock_period]
  log_cmd abc_new -script $mapped_script {*}$abc_args'''))
