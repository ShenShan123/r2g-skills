# run_orfs.sh installs this hook when a hard-macro design does not supply its
# own MACRO_PLACEMENT_TCL. ORFS still runs rtl_macro_placer with its exact args.
# Example: MPL-0045 on a 12k-cell RISC-V design with two SKY130 SRAMs despite
# sufficient core area (references/failure-patterns.md, "Hard macros", item 6).
#
# Keep the original tallest-first rows when legal. Only search additional
# packings after a failed stock search and a failed row plan. No rotations,
# smaller halos, floorplan growth, or changes to an existing placement script.
namespace eval r2g_mpl {}

proc r2g_mpl::snapshot {block options} {
  # ORFS passes all four defaults explicitly. HierRTLMP::setGlobalFence
  # interprets the all-zero rectangle as the core. Accept just that default
  # or no fence, never a partial, repeated or nonzero specification.
  set fences {}
  foreach i [lsearch -all -regexp $options {^-fence_[lu][xy]$}] {
    set key [lindex $options $i]
    set value [lindex $options $i+1]
    if {$key in $fences || ![string is double -strict $value] || $value != 0} {
      error "explicit or malformed fence"
    }
    lappend fences $key
  }
  if {[llength $fences] ni {0 4} || [llength [$block getRegions]] || [llength [$block getBlockages]]} {
    error "constrained floorplan"
  }
  set saved {}
  foreach inst [$block getInsts] {
    if {[$inst isFixed]} { error "fixed component" }
    if {![$inst isBlock]} { continue }
    if {[catch {$inst getHalo} halo]} { error "cannot verify instance halo" }
    if {$halo ne "NULL" || [$inst getOrient] ne "R0"} {
      error "instance-specific halo or orientation"
    }
    dict set saved [$inst getName] [list [$inst getLocation] [$inst getPlacementStatus]]
  }
  if {![dict size $saved]} { error "no hard macros" }
  return $saved
}

# All distances below are integer DBU relative to the core's lower left.
proc r2g_mpl::snap {value pitch} {
  return [expr {(($value + $pitch - 1) / $pitch) * $pitch}]
}

# In column mode swap only the packing axes. The physical master stays R0.
# The first-fit variants also use remaining space in earlier shelves.
proc r2g_mpl::pack {macros core pitch halo mode} {
  lassign $core width height
  lassign $pitch sx sy
  lassign $halo hx hy
  set vertical [string match columns* $mode]
  if {$vertical} {
    lassign [list $height $width $sy $sx $hy $hx] width height sx sy hx hy
  }
  set order {}
  dict for {name size} $macros {
    lassign $size w h
    if {$vertical} { lassign $size h w }
    lappend order [list $h $w $name]
  }
  set order [lsort -decreasing -integer -index 0 \
    [lsort -decreasing -integer -index 1 [lsort -index 2 $order]]]
  set shelves {}
  set spots {}
  set next_y [snap $hy $sy]
  foreach m $order {
    lassign $m h w name
    # The first member of each shelf is its tallest. Use snapped positions
    # for both the wrap decision and the next shelf's clearance.
    set i [expr {[string match *-first-fit $mode] ? 0 : max(0,[llength $shelves]-1)}]
    for {} {$i < [llength $shelves]} {incr i} {
      lassign [lindex $shelves $i] x y
      if {$x + $w + $hx <= $width} { break }
    }
    if {$i == [llength $shelves]} {
      set x [snap $hx $sx]
      set y $next_y
      if {$x + $w + $hx > $width || $y + $h + $hy > $height} { return {} }
      set next_y [snap [expr {$y + $h + 2*$hy}] $sy]
      lappend shelves {}
    }
    lset shelves $i [list [snap [expr {$x + $w + 2*$hx}] $sx] $y]
    if {$vertical} {
      dict set spots $name [list $y $x]
    } else {
      dict set spots $name [list $x $y]
    }
  }
  return $spots
}

proc r2g_mpl::plan {macros core pitch halo choice} {
  switch -- $choice {
    rows-only    { set modes rows }
    columns-only { set modes columns }
    default      { set modes {rows columns rows-first-fit columns-first-fit} }
  }
  foreach mode $modes {
    set spots [pack $macros $core $pitch $halo $mode]
    if {[dict size $spots]} { return [list $mode $spots] }
  }
  error "no packing fits the site grid with the requested halo"
}

# No pre-existing blockages were permitted in snapshot. Clean up only the
# failed placer's soft halos, never a foreign obstruction.
proc r2g_mpl::cleanup {block saved} {
  set pending [$block getBlockages]
  foreach b $pending {
    set inst [$b getInstance]
    if {![$b isSoft] || $inst eq "NULL" || ![dict exists $saved [$inst getName]]} {
      error "unexpected placement blockage"
    }
  }
  foreach b $pending { odb::dbBlockage_destroy $b }
}

proc r2g_mpl::recover {block saved options} {
  set dbu [$block getDbUnitsPerMicron]
  set core [$block getCoreArea]
  set ox [$core xMin]
  set oy [$core yMin]
  set dims [list [expr {[$core xMax]-$ox}] [expr {[$core yMax]-$oy}]]
  set site [[lindex [$block getRows] 0] getSite]
  set pitch [list [$site getWidth] [$site getHeight]]
  if {[lindex $pitch 0] <= 0 || [lindex $pitch 1] <= 0} { error "invalid site grid" }
  lassign $::env(MACRO_PLACE_HALO) halo_x halo_y
  set ix [lsearch -exact $options -halo_width]
  set iy [lsearch -exact $options -halo_height]
  # OpenROAD takes a single explicit halo dimension for both axes.
  if {$ix >= 0 || $iy >= 0} {
    if {$ix < 0} { set ix $iy }
    if {$iy < 0} { set iy $ix }
    set halo_x [expr {max($halo_x,[lindex $options $ix+1])}]
    set halo_y [expr {max($halo_y,[lindex $options $iy+1])}]
  }
  if {$halo_x < 0 || $halo_y < 0} { error "invalid halo" }
  set hx [expr {int(ceil($halo_x * $dbu))}]
  set hy [expr {int(ceil($halo_y * $dbu))}]
  set macros {}
  foreach name [dict keys $saved] {
    set master [[$block findInst $name] getMaster]
    if {[$master getWidth] <= 0 || [$master getHeight] <= 0} { error "invalid macro size" }
    dict set macros $name [list [$master getWidth] [$master getHeight]]
  }
  set choice auto
  if {[info exists ::env(R2G_MACRO_PLACE)]} { set choice $::env(R2G_MACRO_PLACE) }
  lassign [plan $macros $dims $pitch [list $hx $hy] $choice] mode spots
  cleanup $block $saved
  set created {}
  if {[catch {
    dict for {name xy} $spots {
      lassign $xy px py
      incr px $ox
      incr py $oy
      lassign [dict get $macros $name] w h
      set inst [$block findInst $name]
      $inst setPlacementStatus UNPLACED
      $inst setOrient R0
      $inst setLocation $px $py
      $inst setPlacementStatus FIRM
      set bbox [$inst getBBox]
      if {[$inst getOrient] ne "R0" || [$inst getPlacementStatus] ne "FIRM"
          || [$bbox xMin] != $px || [$bbox yMin] != $py
          || [$bbox xMax] != $px+$w || [$bbox yMax] != $py+$h} {
        error "placement mismatch for $name"
      }
      set b [odb::dbBlockage_create $block [expr {$px-$hx}] [expr {$py-$hy}] \
               [expr {$px+$w+$hx}] [expr {$py+$h+$hy}] $inst]
      lappend created $b
      $b setSoft
    }
  } reason]} {
    foreach b $created { odb::dbBlockage_destroy $b }
    error $reason
  }
  puts "r2g: MACRO PLACEMENT FALLBACK -- [dict size $spots] macros placed in $mode (shelf packing), choice=$choice"
  dict for {name xy} $spots {
    lassign $xy x y
    puts [format "r2g: macro %s at (%.3f, %.3f) R0" $name \
      [expr {double($x+$ox)/$dbu}] [expr {double($y+$oy)/$dbu}]]
  }
}

if {[llength [info commands r2g_rtl_macro_placer_stock]] == 0} {
  rename rtl_macro_placer r2g_rtl_macro_placer_stock
  proc rtl_macro_placer {args} {
    set unavailable [catch {
      set block [ord::get_db_block]
      r2g_mpl::snapshot $block $args
    } saved]
    if {![catch { r2g_rtl_macro_placer_stock {*}$args } err]} { return $err }
    # Do not turn configuration errors, file failures, or insufficient total
    # area (MPL-0016/0065) into apparent placement successes.
    if {![regexp {\mMPL-(0003|0004|0010|0040|0045)\M} $err]} { error $err }
    puts "r2g: rtl_macro_placer stopped: $err"
    if {$unavailable} {
      puts "r2g: no fallback placement: $saved"
      error $err
    }
    if {[catch {r2g_mpl::recover $block $saved $args} reason]} {
      puts "r2g: no fallback placement: $reason"
      if {[catch {
        dict for {name state} $saved {
          lassign $state xy status
          set inst [$block findInst $name]
          $inst setPlacementStatus UNPLACED
          $inst setOrient R0
          $inst setLocation {*}$xy
          $inst setPlacementStatus $status
        }
        r2g_mpl::cleanup $block $saved
      } restore_error]} { puts "r2g: macro rollback failed: $restore_error" }
      error $err
    }
  }
}
