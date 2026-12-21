# hb_hold.tcl -- r2g 2026-12-16 recipe candidate for RSZ-0060 (hold repair hits the buffer cap). Sourced as PRE_CTS_TCL
# and PRE_GLOBAL_ROUTE_TCL. Evidence (dev hold panel): 352 input->register hold endpoints at WNS -70 ps need ~1500+
# buffers because the platform DONT_USE_CELLS (*xp*_ASAP7*) also bans the dedicated hold buffers HB1-4xp67, leaving
# BUFx2 (well under 1 ps of WNS per buffer in the CTS log). This wraps ORFS repair_timing_helper so that a combined call
# repairs SETUP with the normal cell set, then unsets dont_use on HB*xp67 for the HOLD pass only, then restores it.
# Optional R2G_MAX_BUFFER_PERCENT passes -max_buffer_percent.
# Restore (2026-12-20 cross-review): after each hold pass -- also when it raises -- the hook re-bans the HB cells that
# ORFS's CONFIGURED state bans: the DONT_USE_CELLS patterns (matched by get_lib_cells, the same matcher set_dont_use
# uses) plus each cell's liberty dont_use attribute (Resizer::copyDontUseFromLiberty). A design that allows an HB cell
# through DONT_USE_CELLS keeps it allowed. This is NOT the live resizer state: OpenROAD keeps that set inside the
# resizer with no Tcl query, so a RUNTIME `unset_dont_use` made by another hook before this one is not seen and that
# cell is banned again afterwards (confirmed in a real OpenROAD run, 2026-12-20 final review). The old wrapper left HB
# enabled after a caught error and re-banned HB cells a design had allowed through DONT_USE_CELLS.
proc r2g_hb_banned {hb} {
  set pattern_cells {}
  if {[info exists ::env(DONT_USE_CELLS)]} {
    foreach pattern $::env(DONT_USE_CELLS) {
      foreach c [get_lib_cells -quiet $pattern] { lappend pattern_cells [get_full_name $c] }
    }
  }
  set banned {}
  foreach c $hb {
    set liberty_dont_use [expr {![catch {get_property $c dont_use} v] && [string is true -strict $v]}]
    if {$liberty_dont_use || [lsearch -exact $pattern_cells [get_full_name $c]] >= 0} { lappend banned $c }
  }
  return $banned
}

proc r2g_hb_hold_pass {hb args} {
  set banned [r2g_hb_banned $hb]
  unset_dont_use $hb
  set rc [catch {r2g_hb_orig_rth {*}$args} result options]
  if {[llength $banned]} { set_dont_use $banned }
  return -options $options $result
}

if {[llength [info procs r2g_hb_orig_rth]] == 0} {
  rename repair_timing_helper r2g_hb_orig_rth
  proc repair_timing_helper {args} {
    set extra {}
    if {[info exists ::env(R2G_MAX_BUFFER_PERCENT)]} { set extra [list -max_buffer_percent $::env(R2G_MAX_BUFFER_PERCENT)] }
    set hb [get_lib_cells -quiet */HB*xp67_ASAP7_75t_*]
    if {[lsearch -exact $args -setup] >= 0 || [lsearch -exact $args -hold] >= 0 || [llength $hb] == 0} {
      if {[lsearch -exact $args -hold] >= 0 && [llength $hb] > 0} {
        r2g_hb_hold_pass $hb {*}$args {*}$extra
      } else {
        r2g_hb_orig_rth {*}$args {*}$extra
      }
      return
    }
    puts "R2G_HB_HOLD split: setup pass, then hold pass with [llength $hb] HB cells allowed"
    r2g_hb_orig_rth {*}$args -setup {*}$extra
    r2g_hb_hold_pass $hb {*}$args -hold {*}$extra
  }
}
