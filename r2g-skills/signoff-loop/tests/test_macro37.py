"""Exercise the actual Tcl hook with mock OpenDB objects. No OpenROAD required."""
import shutil
import subprocess
from pathlib import Path

import pytest


HOOK = Path(__file__).resolve().parents[1] / "scripts/flow/orfs_hooks/macro_place_fallback.tcl"
TCL = shutil.which("tclsh")
pytestmark = pytest.mark.skipif(not TCL, reason="requires a Tcl interpreter")


# Deliberately leave the origin nonzero. All mocks fail on unknown calls.
MOCK = r"""
namespace eval ord {proc get_db_block {} {return block}}
namespace eval odb {
  proc dbBlockage_create {block x y x2 y2 m} {
    set b "halo_$m"
    dict set ::halos $b [list $x $y $x2 $y2]
    interp alias {} $b {} marker $m
    return $b
  }
  proc dbBlockage_destroy b {dict unset ::halos $b}
}
proc marker {name key} {
  switch -- $key {
    isSoft {return 1}
    setSoft {return}
    getInstance {return $name}
    default {error $key}
  }
}
set env(MACRO_PLACE_HALO) {1 1}
set env(R2G_MACRO_PLACE) auto
set before {b {1 4} a {5 2} c {4 5} d {2 4}}
set coords {}
set status {}
set orientation {}
set halos {}
set constraint {}
set cause MPL-0045
set db_error {}
set step {1 1}
set dims {11 12}
set called {}
set origin {10 20}
proc block {key args} {
  switch -- $key {
    getRegions {return [expr {$::constraint eq "region" ? "r" : ""}]}
    getBlockages {return [dict keys $::halos]}
    getRows {return row}
    getCoreArea {return core}
    getDbUnitsPerMicron {return 1}
    getInsts {return [dict keys $::before]}
    findInst {return [lindex $args 0]}
    default {error $key}
  }
}
proc row key {if {$key eq "getSite"} {return site};error $key}
proc site key {dict get [dict create getWidth [lindex $::step 0] getHeight [lindex $::step 1]] $key}
proc rect {xy wh key} {
  lassign $xy x y
  lassign $wh w h
  dict get [dict create xMin $x yMin $y xMax [expr {$x+$w}] yMax [expr {$y+$h}]] $key
}
proc core key {rect $::origin $::dims $key}
proc instance {name key args} {
  switch -- $key {
    getName - getMaster - getBBox {return $name}
    getWidth {return [lindex [dict get $::before $name] 0]}
    getHeight {return [lindex [dict get $::before $name] 1]}
    isBlock {return 1}
    isFixed {return [expr {$::constraint eq "fixed"}]}
    getHalo {
      if {$::constraint eq "unknown_halo"} {error "unknown OpenDB method"}
      return [expr {$::constraint eq "halo" ? "special" : "NULL"}]
    }
    getOrient {return [dict get $::orientation $name]}
    setOrient {dict set ::orientation $name [lindex $args 0]}
    getPlacementStatus {return [dict get $::status $name]}
    setPlacementStatus {dict set ::status $name [lindex $args 0]}
    getLocation {return [dict get $::coords $name]}
    setLocation {dict set ::coords $name $args}
    xMin - yMin - xMax - yMax {
      if {$key eq "xMax" && $name eq $::db_error} {return 12345}
      return [rect [dict get $::coords $name] [dict get $::before $name] $key]
    }
    default {error $key}
  }
}
foreach name [dict keys $before] {
  dict set coords $name {1 2}
  dict set status $name UNPLACED
  dict set orientation $name R0
  interp alias {} $name {} instance $name
}
proc rtl_macro_placer args {
  lappend ::called $args
  if {$::cause eq "ok"} {return "stock ok"}
  error $::cause
}
proc check {condition} {
  if {![uplevel 1 [list expr $condition]]} {error "check failed: $condition"}
}
"""


def run(tmp_path, body):
    script = tmp_path / "test.tcl"
    script.write_text(MOCK + "\nsource [lindex $argv 0]\n" + body)
    result = subprocess.run([TCL, str(script), str(HOOK)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_stock_untouched_and_sourcing_idempotent(tmp_path):
    log = run(tmp_path, """
source [lindex $argv 0]
set cause ok
set constraint fixed
check {[rtl_macro_placer -halo_width 10 -report_directory {my path}] eq "stock ok"}
check {$called eq {{-halo_width 10 -report_directory {my path}}}}
check {![dict size $halos]}
""")
    assert "FALLBACK" not in log


def test_default_rows_retain_coordinates(tmp_path):
    log = run(tmp_path, """
set dims {35 25}
rtl_macro_placer -halo_height 1 -halo_width 1
check {[dict get $coords c] eq {11 21}}
check {[dict get $coords d] eq {17 21}}
check {[dict get $coords b] eq {21 21}}
check {[dict get $coords a] eq {24 21}}
check {[dict get $halos halo_a] eq {23 20 30 24}}
""")
    assert "MACRO PLACEMENT FALLBACK -- 4 macros placed in rows " in log


@pytest.mark.parametrize("cause", ["0003", "0004", "0010", "0040", "0045"])
def test_mixed_sizes_fit_in_columns_without_rotation(tmp_path, cause):
    log = run(tmp_path, f"set cause {{[ERROR MPL-{cause}] failed search}}\n" + """
rtl_macro_placer
check {[llength $called] == 1 && [dict size $halos] == 4}
check {[dict get $coords a] eq {11 21}}
check {[dict get $coords c] eq {11 25}}
check {[dict get $coords d] eq {18 21}}
check {[dict get $coords b] eq {18 27}}
check {[lsort -unique [dict values $orientation]] eq "R0"}
check {[lsort -unique [dict values $status]] eq "FIRM"}
""")
    assert "placed in columns " in log


def test_rows_only_is_a_control(tmp_path):
    log = run(tmp_path, """
set env(R2G_MACRO_PLACE) rows-only
check {[catch rtl_macro_placer msg] && $msg eq $cause}
check {![dict size $halos]}
set env(R2G_MACRO_PLACE) columns-only
rtl_macro_placer
""")
    assert "choice=columns-only" in log and log.count("MACRO PLACEMENT FALLBACK") == 1


def test_orfs_zero_fence_defaults_use_whole_core(tmp_path):
    log = run(tmp_path, """
rtl_macro_placer -halo_width 1 -halo_height 1 -fence_lx 0.0 -fence_ly 0.0 -fence_ux 0.0 -fence_uy 0.0
check {[dict size $halos] == 4}
""")
    assert "placed in columns " in log


def test_snap_before_wrap_and_halo_spacing(tmp_path):
    # Core 9x14, two 3x4 macros, 1 DBU halo, 2x3 pitch. y=3 needs
    # a second y>=9. The previous calculation based on unsnapped y gave 0 gap
    # in some pitches. Here also check the real off-by-one wrap case.
    run(tmp_path, """
lassign [r2g_mpl::plan {a {3 4} b {3 4}} {9 14} {2 3} {1 1} auto] mode m
check {$mode eq "rows" && $m eq {a {2 3} b {2 9}}}
lassign [r2g_mpl::plan {a {3 3} b {3 3}} {11 14} {2 3} {1 1} auto] mode m
check {$mode eq "rows" && $m eq {a {2 3} b {2 9}}}
""")


@pytest.mark.parametrize("dims,mode", [
    ("b {1 4} a {3 3} c {5 3} d {1 5}", "rows-first-fit"),
    ("b {3 2} a {1 3} c {3 3} d {3 6}", "columns-first-fit"),
])
def test_filling_earlier_shelves(tmp_path, dims, mode):
    log = run(tmp_path, "set before {" + dims + "}\nrtl_macro_placer")
    assert f"placed in {mode} " in log


@pytest.mark.parametrize("guard", [
    "set constraint fixed", "set constraint halo", "set constraint unknown_halo", "set constraint region",
    "dict set orientation a MY", "dict set halos foreign {1 2 3 4}",
    "set cause MPL-0016", "set cause MPL-0065", "set cause MPL-0068",
    "set cause MPL-0011", "set cause {invalid argument}", "set dims {4 4}",
    "set db_error d",
])
def test_failed_or_ineligible_recovery_keeps_original_error_and_state(tmp_path, guard):
    log = run(tmp_path, guard + """
set initial [list $coords $status $orientation $halos]
check {[catch rtl_macro_placer reason] && $reason eq $cause}
check {$initial eq [list $coords $status $orientation $halos]}
check {[llength $called] == 1}
""")
    assert "MACRO PLACEMENT FALLBACK" not in log


def test_rollback_stock_partial_and_fallback_writes(tmp_path):
    run(tmp_path, """
set initial [list $coords $status $orientation $halos]
proc r2g_rtl_macro_placer_stock args {
  a setOrient MY
  a setLocation 65 84
  a setPlacementStatus LOCKED
  odb::dbBlockage_create block 10 20 30 40 a
  error MPL-0045
}
set db_error b
check {[catch rtl_macro_placer msg] && $msg eq $cause}
check {$initial eq [list $coords $status $orientation $halos]}
""")


@pytest.mark.parametrize("args", [
    "-fence_lx 2", "-fence_ly 0", "-halo_width 3", "-halo_height 3",
    "-fence_lx 0.0 -fence_ly 0.0 -fence_ux 12.0 -fence_uy 10.0",
    "-fence_lx 0 -fence_ly 0 -fence_ux 0 -fence_uy 0 -fence_uy 0",
    "-fence_lx 0 -fence_ly 0 -fence_ux 0 -fence_uy unknown",
])
def test_never_ignore_overrides(tmp_path, args):
    log = run(tmp_path, "check {[catch {rtl_macro_placer " + args + "} reason] && $reason eq $cause}")
    assert "MACRO PLACEMENT FALLBACK" not in log


def test_geometry_randomized(tmp_path):
    # Independently check the expanded rectangles for all selected plans.
    run(tmp_path, """
expr {srand(37)}
set successes 0
for {set i 0} {$i < 500} {incr i} {
  set macros {}
  foreach name {m0 m1 m2 m3 m4 m5 m6 m7} {
    dict set macros $name [list [expr {int(1+rand()*11)}] [expr {int(1+rand()*15)}]]
  }
  set halo [list [expr {int(rand()*5)}] [expr {int(rand()*4)}]]
  set pitch [list [expr {int(1+rand()*5)}] [expr {int(1+rand()*6)}]]
  set core [list [expr {int(20+rand()*46)}] [expr {int(24+rand()*40)}]]
  if {[catch {r2g_mpl::plan $macros $core $pitch $halo auto} plan]} {
    check {$plan eq "no packing fits the site grid with the requested halo"}
    continue
  }
  incr successes
  lassign $plan mode spots
  lassign $core width height
  lassign $halo hx hy
  lassign $pitch sx sy
  check {[dict size $spots] == [dict size $macros]}
  set boxes {}
  dict for {name xy} $spots {
    lassign $xy x y
    lassign [dict get $macros $name] w h
    check {$x%$sx == 0 && $y%$sy == 0}
    set l [expr {$x-$hx}]
    set b [expr {$y-$hy}]
    set r [expr {$x+$w+$hx}]
    set t [expr {$y+$h+$hy}]
    check {$l>=0 && $b>=0 && $r<=$width && $t<=$height}
    foreach box $boxes {
      lassign $box l2 b2 r2 t2
      check {$r<=$l2 || $r2<=$l || $t<=$b2 || $t2<=$b}
    }
    lappend boxes [list $l $b $r $t]
  }
}
check {$successes>100}
""")
