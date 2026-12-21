# keep_port_bufs.tcl -- r2g 2026-12-16 recipe candidate for LVS "Different numbers of ports" from merged OUTPUT ports.
# Sourced as PRE_GLOBAL_PLACE_TCL. Evidence (dev C03877): synthesis drives axi_araddr[i] and axi_awaddr[i] from two
# buffers on the same input net; ORFS global_place.tcl runs remove_buffers (GPL_TIMING_DRIVEN=1), which leaves both
# output ports on one net; buffer_ports then gives that net one buffer and 6_final.v writes `assign awaddr = araddr`.
# Two port labels on one driven net -> Calibre LVS sees 39 fewer layout ports (INCORRECT, every device matched).
# An input->output feedthrough is NOT this case (Calibre deletes it as a passthrough on both sides and matches).
# Fix: mark every buffer whose output drives an OUTPUT port, when two or more such buffers share one input net,
# dont_touch (dbInst doNotTouch persists in the odb, so later buffer removal in repair_timing keeps them too).
set r2g_kpb_groups [dict create]
foreach inst [[ord::get_db_block] getInsts] {
  set m [$inst getMaster]
  if {![string match "BUF*" [$m getName]] && ![string match "HB*" [$m getName]]} { continue }
  set in ""; set out ""
  foreach it [$inst getITerms] {
    set mt [$it getMTerm]
    if {[$mt getSigType] ne "SIGNAL"} { continue }
    if {[$mt getIoType] eq "INPUT"} { set in [$it getNet] }
    if {[$mt getIoType] eq "OUTPUT"} { set out [$it getNet] }
  }
  if {$in eq "" || $in eq "NULL" || $out eq "" || $out eq "NULL"} { continue }
  set drives_port 0
  foreach bt [$out getBTerms] { if {[$bt getIoType] eq "OUTPUT"} { set drives_port 1 } }
  if {!$drives_port} { continue }
  dict lappend r2g_kpb_groups [$in getName] $inst
}
set r2g_kpb_n 0
dict for {net insts} $r2g_kpb_groups {
  if {[llength $insts] < 2} { continue }
  foreach inst $insts { $inst setDoNotTouch 1; incr r2g_kpb_n }
}
puts "R2G_KEEP_PORT_BUFS protected=$r2g_kpb_n groups=[dict size $r2g_kpb_groups]"
