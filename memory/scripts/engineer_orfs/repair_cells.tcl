# Match the process library's exclusion list. Preserve existing instances, but
# detect newly inserted cells and existing instances changed to excluded masters.
proc repair_exclusions {patterns} {
  set excluded {}
  set by_master {}
  foreach inst [[ord::get_db_block] getInsts] {
    set cell [[$inst getMaster] getName]
    if {![dict exists $by_master $cell]} {
      set blocked 0
      foreach pattern $patterns {
        if {[string match $pattern $cell]} {
          set blocked 1
          break
        }
      }
      dict set by_master $cell $blocked
    }
    if {[dict get $by_master $cell]} {
      dict set excluded [$inst getName] $cell
    }
  }
  return $excluded
}

proc check_repair_cells {patterns before} {
  set after [repair_exclusions $patterns]
  dict for {name cell} $after {
    if {![dict exists $before $name] || [dict get $before $name] ne $cell} {
      error "Early repair introduced excluded cell $name ($cell)"
    }
  }
  set checksum [lindex [exec sha256sum << [join $patterns "\n"]] 0]
  puts "R2G_CELL_POLICY $checksum [llength $patterns] [dict size $before] [dict size $after] 0"
}
