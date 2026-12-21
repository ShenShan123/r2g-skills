# gap_close.tcl -- r2g 2026-12-16 recipe candidate for ASAP7 GATE.S.3, sourced as POST_GLOBAL_ROUTE_TCL.
#
# Evidence (recipes_dev, wave 1): 67/72 GATE.S.3 marker columns of the dev set hold a FILLERxp5 that is the ONLY filler
# in its gap, mostly between two BUFx2 / TIELOx1 / BUFx3; the rest hold a FILLERxp5 at the end of a FILLER run. Every
# other ASAP7 fill cell (FILLER, DECAPx1..x10) is an even number of sites wide, so a row whose gaps are all an even
# number of sites is filled without any FILLERxp5. `detailed_placement -disallow_one_site_gaps` is deprecated and a
# no-op in this OpenROAD (wave 1: 0 cells moved).
#
# Runs AFTER the last legalisation (post-GRT repair), before detail route and fill:
#   R2G_GAP_MODE=one   no 1-site gap is left
#   R2G_GAP_MODE=even  every gap is an even number of sites (default)
# A bad gap is fixed by shifting the abutting chain of movable cells on one side by ONE site, into the gap (shrink) or
# away from it (grow). Each cell moves at most once, by one site. Fixed/firm cells (tap cells), multi-row and non-CORE
# masters never move. A move is refused if a moved cell would sit on a vertical M2/M3 special wire that blocks a layer
# its pins use (the same rule as DPL's "Blocked layers" check, dpl/src/infrastructure/Grid.cpp markBlocked), and a
# left-chain move is refused if it would make the (already processed) gap at the chain's far end bad. With detail
# placement padding p (CELL_PAD_IN_SITES_DETAIL_PLACEMENT, re-applied by ORFS global_route.tcl) no move may leave a gap
# below p. Moved nets are re-routed incrementally.

proc r2g_gap_bad {mode g} {
  if {$mode eq "one"} { return [expr {$g == 1}] }
  return [expr {$g % 2 == 1}]
}

# used-layer mask per master (DPL network.cxx: a pin on routing level L <= 3 uses L and L+1)
proc r2g_umask {m} {
  upvar #0 r2g_umask_cache c
  set n [$m getName]
  if {[info exists c($n)]} { return $c($n) }
  set k 0
  foreach mt [$m getMTerms] {
    foreach mp [$mt getMPins] {
      foreach b [$mp getGeometry] {
        set ly [$b getTechLayer]
        if {$ly eq "NULL" || $ly eq ""} { continue }
        if {[$ly getType] ne "ROUTING"} { continue }
        set lv [$ly getRoutingLevel]
        if {$lv > 3} { continue }
        set k [expr {$k | (1 << $lv) | (1 << ($lv + 1))}]
      }
    }
  }
  set c($n) $k
  return $k
}

proc r2g_gap_close {mode} {
  set mg 0
  if {[info exists ::env(CELL_PAD_IN_SITES_DETAIL_PLACEMENT)]} { set mg $::env(CELL_PAD_IN_SITES_DETAIL_PLACEMENT) }
  set block [ord::get_db_block]
  set rows [$block getRows]
  set site [[lindex $rows 0] getSite]
  set sw [$site getWidth]
  set rh [$site getHeight]
  set cx0 [[$block getCoreArea] xMin]
  array set rlo {}
  array set rhi {}
  foreach r $rows {
    set bb [$r getBBox]
    set rlo([$bb yMin]) [$bb xMin]
    set rhi([$bb yMin]) [$bb xMax]
  }
  set ys [lsort -integer [array names rlo]]

  # blocked site ranges per row: vertical non-via special wires on routing levels 2..3 (DPL markBlocked)
  array set blk {}
  foreach net [$block getNets] {
    if {![$net isSpecial]} { continue }
    foreach swire [$net getSWires] {
      foreach sb [$swire getWires] {
        if {[$sb isVia]} { continue }
        if {[$sb getWireShapeType] eq "DRCFILL"} { continue }
        set ly [$sb getTechLayer]
        if {[$ly getType] ne "ROUTING"} { continue }
        set lv [$ly getRoutingLevel]
        if {$lv < 2 || $lv > 3} { continue }
        set bxl [$sb xMin]; set bxh [$sb xMax]; set byl [$sb yMin]; set byh [$sb yMax]
        if {!($bxh - $bxl < $byh - $byl)} { continue }
        set slo [expr {int(floor(double($bxl - $cx0) / $sw))}]
        set shi [expr {int(ceil(double($bxh - $cx0) / $sw))}]
        foreach y $ys {
          if {$y + $rh > $byl && $y < $byh} { lappend blk($y) [list $slo $shi [expr {1 << $lv}]] }
        }
      }
    }
  }

  array set cells {}
  foreach i [$block getInsts] {
    if {![$i isPlaced]} { continue }
    set bb [$i getBBox]
    set movable [expr {[$i getPlacementStatus] eq "PLACED" && [[$i getMaster] getType] eq "CORE"
                       && [$bb yMax] - [$bb yMin] <= $rh}]
    foreach y $ys {
      if {$y >= [$bb yMin] && $y < [$bb yMax]} {
        lappend cells($y) [list [$bb xMin] [$bb xMax] $i $movable 0]
      }
    }
  }

  set n_fixed 0
  set n_moved 0
  set n_left 0
  set n_blocked 0
  foreach y $ys {
    if {![info exists cells($y)]} { continue }
    set L [lsort -integer -index 0 $cells($y)]
    set n [llength $L]
    set B {}
    if {[info exists blk($y)]} { set B $blk($y) }
    for {set k 0} {$k <= $n} {incr k} {
      set xl [expr {$k == 0 ? $rlo($y) : [lindex $L [expr {$k - 1}] 1]}]
      set xr [expr {$k == $n ? $rhi($y) : [lindex $L $k 0]}]
      set g [expr {($xr - $xl) / $sw}]
      if {![r2g_gap_bad $mode $g]} { continue }
      # candidate moves {first last dx}; the right chain first (its far gap is processed later in the sweep)
      set cands {}
      if {$k < $n} {
        set j $k
        while {$j + 1 < $n && [lindex $L [expr {$j + 1}] 0] <= [lindex $L $j 1]} { incr j }
        set far [expr {(($j + 1 == $n ? $rhi($y) : [lindex $L [expr {$j + 1}] 0]) - [lindex $L $j 1]) / $sw}]
        if {$g - 1 >= $mg} { lappend cands [list $k $j [expr {-$sw}]] }
        if {$far >= 1 && $far - 1 >= $mg} { lappend cands [list $k $j $sw] }
      }
      if {$k > 0} {
        set i [expr {$k - 1}]
        while {$i > 0 && [lindex $L [expr {$i - 1}] 1] >= [lindex $L $i 0]} { incr i -1 }
        set far [expr {([lindex $L $i 0] - ($i == 0 ? $rlo($y) : [lindex $L [expr {$i - 1}] 1])) / $sw}]
        if {$far >= 1 && $far - 1 >= $mg && $g - 1 >= $mg && ![r2g_gap_bad $mode [expr {$far - 1}]]} {
          lappend cands [list $i [expr {$k - 1}] $sw]
        }
        if {![r2g_gap_bad $mode [expr {$far + 1}]]} { lappend cands [list $i [expr {$k - 1}] [expr {-$sw}]] }
      }
      set done 0
      foreach c $cands {
        lassign $c a b dx
        set ok 1
        for {set m $a} {$m <= $b && $ok} {incr m} {
          set e [lindex $L $m]
          if {![lindex $e 3] || [lindex $e 4]} { set ok 0; break }
          set um [r2g_umask [[lindex $e 2] getMaster]]
          set s0 [expr {([lindex $e 0] + $dx - $cx0) / $sw}]
          set s1 [expr {([lindex $e 1] + $dx - $cx0) / $sw}]
          foreach bk $B {
            if {[lindex $bk 0] < $s1 && [lindex $bk 1] > $s0 && ($um & [lindex $bk 2])} { set ok 0; incr n_blocked; break }
          }
        }
        if {!$ok} { continue }
        for {set m $a} {$m <= $b} {incr m} {
          set e [lindex $L $m]
          set inst [lindex $e 2]
          set loc [$inst getLocation]
          $inst setLocation [expr {[lindex $loc 0] + $dx}] [lindex $loc 1]
          lset L $m [list [expr {[lindex $e 0] + $dx}] [expr {[lindex $e 1] + $dx}] $inst 1 1]
          incr n_moved
        }
        set done 1
        break
      }
      if {$done} { incr n_fixed } else { incr n_left }
    }
  }
  puts "R2G_GAP_CLOSE mode=$mode pad=$mg gaps_fixed=$n_fixed cells_moved=$n_moved gaps_left=$n_left blocked_tries=$n_blocked"
}

if {![info exists ::r2g_gap_test]} {
  set r2g_gap_mode [expr {[info exists ::env(R2G_GAP_MODE)] ? $::env(R2G_GAP_MODE) : "even"}]
  global_route -start_incremental
  r2g_gap_close $r2g_gap_mode
  # an even pass can leave a few 1-site gaps where no parity move was legal; a one pass then clears most of them
  if {$r2g_gap_mode eq "even"} { r2g_gap_close one }
  check_placement -verbose
  global_route -end_incremental
}
