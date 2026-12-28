# Yosys does not substitute -D into a sourced script. Supply it to the ABC commands.
proc target_script {template period} {
  if {![string is integer -strict $period] || $period <= 0} {error "Invalid target"}
  set file [open $template r]
  set source_text [read $file]
  close $file
  set path [file join $::env(OBJECTS_DIR) [file tail $template]]
  if {$::env(PLATFORM) eq "sky130hd" && $period eq "5" && [file tail $template] eq "abc_area.script"} {
    # Original custom script receives no internal mapping delay arguments.
    file copy -force $template $path
    puts "R2G_STOCK_AREA [lindex [exec sha256sum $path] 0]"
    return $path
  }
  set out [open $path w]
  set count 0
  foreach line [split $source_text "\n"] {
    if {[regexp {^(map|&nf|upsize|dnsize)( |$)} $line]} {
      append line " -D $period"
      incr count
    }
    puts $out $line
  }
  close $out
  if {!$count} {error "No ABC mapping target was bound"}
  puts "R2G_ABC_TARGET [file tail $template] $period $count [lindex [exec sha256sum $path] 0]"
  return $path
}
