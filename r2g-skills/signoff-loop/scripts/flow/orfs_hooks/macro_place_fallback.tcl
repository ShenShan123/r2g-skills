# r2g: a second way to place hard macros, for when rtl_macro_placer gives up.
#
# Passed to ORFS as MACRO_PLACEMENT_TCL by run_orfs.sh for a design with hard
# macros whose config.mk names no MACRO_PLACEMENT_TCL of its own. ORFS sources it
# just before it calls rtl_macro_placer (scripts/macro_place_util.tcl); nothing is
# placed here. It wraps that one command: the placer runs exactly as ORFS asks,
# and only if it ends in an error are the macros placed by shelf packing.
#
# Why: rtl_macro_placer aborts on designs it cannot partition -- seen on a real
# RISC-V SoC with two sky130_sram_1rw1r_128x256_8 and 12k cells, in a core with
# twice the room the macros need:
#     [ERROR MPL-0045] Cannot find a balanced partitioning for the clusters.
# That is the placer's search failing, not the design not fitting, and it stops
# the flow at floorplan with nothing to repair.
#
# The fallback is deliberately plain: macros in rows from the lower-left core
# corner, tallest first, each with the platform halo (MACRO_PLACE_HALO) around
# it, R0, fixed, with the same soft placement blockage over macro + halo that
# rtl_macro_placer leaves. If they do not fit that way the original error stands.
# (references/failure-patterns.md "Hard macros with a real layout", item 6.)

proc r2g_macro_shelf_place { } {
  set block [ord::get_db_block]
  set dbu [$block getDbUnitsPerMicron]
  set core [$block getCoreArea]
  lassign $::env(MACRO_PLACE_HALO) halo_x halo_y
  set hx [expr { int(round($halo_x * $dbu)) }]
  set hy [expr { int(round($halo_y * $dbu)) }]
  # placement grid: the first row's site, so macro origins sit on cell sites
  set step_x 1
  set step_y 1
  foreach row [$block getRows] {
    set site [$row getSite]
    set step_x [$site getWidth]
    set step_y [$site getHeight]
    break
  }
  set macros {}
  foreach inst [$block getInsts] {
    set master [$inst getMaster]
    if { ![$master isBlock] } { continue }
    lappend macros [list [$master getHeight] [$master getWidth] [$inst getName]]
  }
  set macros [lsort -decreasing -integer -index 0 \
    [lsort -decreasing -integer -index 1 [lsort -index 2 $macros]]]
  # two passes: find every position first, touch the database only if all fit
  set x0 [expr { [$core xMin] + $hx }]
  set x $x0
  set y [expr { [$core yMin] + $hy }]
  set shelf 0
  set spots {}
  foreach m $macros {
    lassign $m h w name
    if { $x > $x0 && $x + $w + $hx > [$core xMax] } {
      set x $x0
      set y [expr { $y + $shelf + 2 * $hy }]
      set shelf 0
    }
    set px [expr { [$core xMin] + (($x - [$core xMin] + $step_x - 1) / $step_x) * $step_x }]
    set py [expr { [$core yMin] + (($y - [$core yMin] + $step_y - 1) / $step_y) * $step_y }]
    if { $px + $w + $hx > [$core xMax] || $py + $h + $hy > [$core yMax] } {
      error "r2g: the macros do not fit the core in rows with a\
        [format %.1f $halo_x] x [format %.1f $halo_y] um halo ($name is the first that does not)"
    }
    lappend spots [list $name $px $py $w $h]
    set x [expr { $px + $w + 2 * $hx }]
    if { $h > $shelf } { set shelf $h }
  }
  foreach s $spots {
    lassign $s name px py w h
    set inst [$block findInst $name]
    $inst setPlacementStatus UNPLACED
    $inst setOrient R0
    $inst setLocation $px $py
    $inst setPlacementStatus FIRM
    set b [odb::dbBlockage_create $block \
      [expr { max($px - $hx, [$core xMin]) }] [expr { max($py - $hy, [$core yMin]) }] \
      [expr { min($px + $w + $hx, [$core xMax]) }] [expr { min($py + $h + $hy, [$core yMax]) }] $inst]
    $b setSoft
    puts "r2g: macro $name at ([format %.3f [expr { double($px) / $dbu }]],\
      [format %.3f [expr { double($py) / $dbu }]]) R0"
  }
  return [llength $spots]
}

if { [llength [info commands r2g_rtl_macro_placer_stock]] == 0 } {
  rename rtl_macro_placer r2g_rtl_macro_placer_stock
  proc rtl_macro_placer { args } {
    if { ![catch { r2g_rtl_macro_placer_stock {*}$args } err] } {
      return
    }
    puts "r2g: rtl_macro_placer stopped: $err"
    # whatever the placer left half done goes; its blockages too
    set block [ord::get_db_block]
    foreach b [$block getBlockages] {
      if { [$b getInstance] != "NULL" } { odb::dbBlockage_destroy $b }
    }
    if { [catch { r2g_macro_shelf_place } n] } {
      puts "r2g: no fallback placement: $n"
      error $err
    }
    puts "r2g: MACRO PLACEMENT FALLBACK -- $n macros placed in rows (shelf packing), not by rtl_macro_placer"
  }
}
