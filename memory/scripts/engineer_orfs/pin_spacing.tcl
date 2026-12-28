# SKY130HD default pin geometry. Work on the loaded ODB, never a donor's coordinates.
proc r2g_pin_exclusions {} {
  set block [ord::get_db_block]
  set die [$block getDieArea]
  set dbu [$block getDbUnitsPerMicron]
  set layer [[ord::get_db_tech] findLayer met3]
  set gap [$layer getSpacing]
  set width [$layer getWidth]
  set half [expr {$width/2.0}]
  set depth [expr {ceil(double([$layer getArea])/$width)}]
  if {$dbu != 1000 || $gap != 300 || $depth != 800 || $width != 300
      || $::env(IO_PLACER_H) ne "met3" || $::env(IO_PLACER_V) ne "met2"} {
    error "Unsupported met3 pin geometry"
  }
  foreach key {IO_CONSTRAINTS PLACE_PINS_ARGS FOOTPRINT FOOTPRINT_TCL FLOORPLAN_DEF} {
    if {[info exists ::env($key)] && [string trim $::env($key)] ne ""} {
      error "Existing IO constraints take precedence: $key"
    }
  }
  foreach port [$block getBTerms] {
    if {[$port getSigType] in {POWER GROUND}} {continue}
    foreach pin [$port getBPins] {
      if {[$pin getPlacementStatus] in {FIRM LOCKED COVER}} {error "Fixed terminal"}
    }
  }
  set regions {}
  foreach net [$block getNets] {
    if {![$net isSpecial] || [$net getSigType] ni {POWER GROUND}} {continue}
    foreach wire [$net getSWires] {
      foreach box [$wire getWires] {
        if {[$box isVia] || [$box getTechLayer] ne $layer} {continue}
        foreach {side dx} [list right [expr {max(0,[$die xMax]-$depth-[$box xMax])}] \
                                 left [expr {max(0,[$box xMin]-[$die xMin]-$depth)}]] {
          if {$dx >= $gap} {continue}
          set halo [expr {ceil(sqrt($gap*$gap-$dx*$dx))+$half+1}]
          set lo [expr {max([$die yMin],[$box yMin]-$halo)/double($dbu)}]
          set hi [expr {min([$die yMax],[$box yMax]+$halo)/double($dbu)}]
          if {$lo < $hi} {dict set regions "$side:$lo-$hi" 1}
        }
      }
    }
  }
  set opts {}
  foreach region [lsort [dict keys $regions]] {lappend opts -exclude $region}
  puts "R2G_PIN_EXCLUSIONS [dict size $regions]"
  return $opts
}
