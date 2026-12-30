# Bounded recovery for an earlier, measured CTS hold-buffer limit.
# Run only in the CTS interpreter. Keep ORFS's placement, logging, setup
# sequence, hold margins and LEC path, changing just the insertion ceiling.
if {[llength [info procs repair_timing_helper]] != 1 ||
    [llength [info commands r2g_cts_original_helper]] ||
    $::env(SKIP_CTS_REPAIR_TIMING)} {
    error "R2G CTS recovery requires the standard ORFS timing helper"
}
rename repair_timing_helper r2g_cts_original_helper
proc repair_timing_helper {args} {
    if {[llength $args] != 0} {
        error "Unexpected CTS timing helper arguments"
    }
    puts "R2G_CTS_BUFFER_PERCENT 40"
    r2g_cts_original_helper -max_buffer_percent 40
}
