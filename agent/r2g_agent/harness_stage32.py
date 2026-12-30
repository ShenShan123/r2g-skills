"""Read-only replay of the three preselected R32 ASAP7 stage restarts.

Each restart has its *own* CTS output. Bind the input checkpoint to the
independently recorded control instead of requiring identical output CTS.
The measured export hashes below are the trust boundary. A receipt embeds
the request hash, which also seals the site-measured input checkpoint(s).
"""
from __future__ import annotations

from math import fsum
from pathlib import Path
import re

from . import (harness_joint as joint, harness_lab as lab,
               harness_physical as ph, harness_study31 as previous,
               rsi_evidence as ev)


WORKER = "baf4179356d320bc9a306e6fd1b9feab90ebfd393867af4ad1e758c9d79a6668"
PRIOR = "f58862ea4336d2e6b5bf1bef4a26a82ab09e29768d7aef876fe85aba0e449436"
RESULTS = {
    "C02463/speed": "3480fb02517fd47a9eab7bdae165430b900a2770f64b85bcb81e894f11a78856",
    "C00531/place": "01837786dbeddfcf23039b2b67ff0b83018c0d638424cb220216da100e5c7c5b",
    "C02881/cts": "4635e734bbf91434d747f7cd9cc7c85f0b1187f87f2378756855799c542833c3",
}
_FINISH = ["do-cts", "do-route", "do-finish", "do-gds"]
STAGES = {
    "speed": (None, ["ABC_AREA=0", "finish"]),
    "place": ("2_floorplan", ["ENABLE_PLACE_REPAIR_TIMING=1", "do-place", *_FINISH]),
    "cts": ("3_place", ["SETUP_SLACK_MARGIN=1", "TNS_END_PERCENT=50", *_FINISH]),
}
COMPACT = ph.COMPACT | {"flow.log", "signoff.log"}


def _trace(stage, text, base):
    """Require intervention evidence in the correct stage, not just flags in the request."""
    lines = text.splitlines()
    libs = [s for s in lines if s.startswith("read_liberty ")]
    ev.check(libs and all("_RVT_FF_" in s for s in libs) and "R2G_ECO_" not in text,
             "different library or unrequested ECO")
    expected = []
    abc = [s for s in lines if s.startswith("abc -script ")]
    if stage == "speed":
        ev.check(len(abc) == 1 and abc[0].split()[2].endswith("/abc_speed.script")
                 and "Using ABC speed script." in lines and "Using ABC area script." not in lines,
                 "missing ABC speed mapping")
        expected += [abc[0], "Running synth_odb.tcl, stage 1_synth",
                     "Running floorplan.tcl, stage 2_1_floorplan"]
    else:
        ev.check(not abc and "Running synth_odb.tcl, stage 1_synth" not in lines,
                 "unexpected resynthesis")
    if stage != "cts":
        expected += ["Running global_place_skip_io.tcl, stage 3_1_place_gp_skip_io",
                     "read_db "+base+"2_floorplan.odb", "read_sdc "+base+"2_floorplan.sdc",
                     "Running global_place.tcl, stage 3_3_place_gp",
                     "Running resize.tcl, stage 3_4_place_resized"]
        if stage == "place":
            expected += ["Repair setup and hold violations...", "repair_timing -repair_tns 100 -verbose"]
        expected.append("Running detail_place.tcl, stage 3_5_place_dp")
    else:
        ev.check("Running global_place.tcl, stage 3_3_place_gp" not in lines,
                 "unexpected replacement of placement")
    timing = ("repair_timing -setup_margin 1 -hold_margin 0 -repair_tns 50 -verbose" if stage == "cts"
              else "repair_timing -setup_margin 0 -hold_margin 0 -repair_tns 100 -verbose")
    expected += ["Running cts.tcl, stage 4_1_cts", "read_db "+base+"3_place.odb",
                 "read_sdc "+base+"3_place.sdc",
                 "clock_tree_synthesis -sink_clustering_enable -repair_clock_nets", timing,
                 "write_db "+base+"4_1_cts.odb", "Running global_route.tcl, stage 5_1_grt",
                 "read_db "+base+"4_cts.odb", "read_sdc "+base+"4_cts.sdc", timing,
                 "Running detail_route.tcl, stage 5_2_route", "Running final_report.tcl, stage 6_report"]
    cursor = iter(lines)
    ev.check(all(s in cursor for s in expected) and lines.count(timing) == 2
             and lines.count("repair_timing -repair_tns 100 -verbose") == int(stage == "place")
             and base+"6_final.gds" in text, "absent or out-of-order stage intervention")
    nets = re.findall(r"^\[INFO CTS-0008\] TritonCTS found (\d+) clock nets\.$", text, re.M)
    ev.check(len(nets) == 1, "missing clock-tree status")
    return int(nets[0])


def _measure(folder, project, parent, request, result, compact):
    stage = request["id"]
    ev.check(all(result[k] == parent[k] for k in ("config", "sources", "top"))
             and all(result[k] == v for k, v in ph.TOOLS.items())
             and result["stage_args"] == STAGES[stage][1] and "script" not in result
             and all(ev.number(result[k]) and result[k] > 0 for k in ("flow_s", "signoff_s"))
             and result["flow_s"] + result["signoff_s"] <= result["seconds"],
             "different intervention, tools, source or timing")
    hashes = result["artifacts"]
    output = result["checkpoint"]
    ev.check(set(hashes) == ph.ARTIFACTS and set(output) == {"4_cts.odb", "4_cts.sdc"}
             and all(ev.HEX.fullmatch(v) for v in [*hashes.values(), *output.values()]),
             "missing output artifacts")
    config = ph._read(folder/"config.mk", parent["config"]).decode()
    ph._source(project, request, result, config)
    ev.check("export ABC_AREA = 1" in config.splitlines(), "expected area-oriented control")
    keys = COMPACT if compact else ph.ARTIFACTS - {"6_final.odb"}
    files = {k: ph._read(folder/k, hashes[k]) for k in sorted(keys)}
    ev.check(hashes["6_final.sdc"] == parent["artifacts"]["6_final.sdc"]
             and ph._applied(files["6_final.sdc"].decode()) == project["baseline"]["sdc"],
             "changed applied constraints")
    sign = ph._json(files["proof/signoff.json"])
    ph._signoff(sign, project, result, hashes["6_final.gds"])
    ev.check(ph._json(files["signoff.log"]) == {k: sign[k] for k in
             ("top", "drc", "drc_results", "lvs", "wall_s")}, "different signoff log")
    if not compact:
        ph._logs(files, sign, False)
    base = f'{sign["design_dir"]}/work/results/asap7/{sign["top"]}/base/'
    nets = _trace(stage, files["flow.log"].decode(errors="replace"), base)
    metrics = ph._metrics(ph._json(files["sta.json"], sta=True), sign, hashes, project["baseline"])
    return metrics, nets


def _decision(base, floor, measured, seconds):
    if measured is None or seconds > 240:
        return dict(accepted=False, score=None, protected_score=ev.grade(base, floor), gain=0.,
                    risks=["timeout" if seconds > 240 else "failed"], closed=False)
    return joint.compare(base, floor, measured)


def _trial(directory, prior, key, project, paid, compact):
    c, stage = key.split("/")
    folder = directory/key
    ev.check(not any(path.is_symlink() for path in (folder.parent, folder, folder/"proof")),
             "linked trial")
    parent = prior/"physical"/c/"control"
    parent_data = ph._read(parent/"result.json")
    parent_result = ph._json(parent_data)
    ph._read(prior/"baseline"/c/"6_final.sdc", parent_result["artifacts"]["6_final.sdc"])
    source = ph._json(ph._read(parent/"request.json", parent_result["request"]))
    result = ph._json(ph._read(folder/"result.json", RESULTS[key]))
    request = ph._json(ph._read(folder/"request.json", result["request"]))
    checkpoint = STAGES[stage][0]
    inputs = request["inputs"]
    required = {checkpoint+ext for ext in (".odb", ".sdc")} if checkpoint else set()
    ev.check(request == dict(source, parent=ph._sha(parent_data), inputs=inputs, id=stage)
             and set(inputs) == required and all(ev.HEX.fullmatch(v) for v in inputs.values())
             and source["case"] == result["case"] == c and result["id"] == stage
             and source["source"] == project["source"] and source["program"] is None
             and source["limit"] == 240 and result["stage_worker"] == WORKER
             and type(result["ok"]) is bool and ev.number(result["seconds"]) and result["seconds"] > 0,
             "unbound restart or trial metadata")
    base = lab.baseline(project)
    ctrl, light = paid[c+"/control"], paid[c+"/light"]
    floor = joint.incumbent(project, ctrl, [light])
    measured = nets = None
    if result["ok"]:
        measured, nets = _measure(folder, project, parent_result, request, result, compact)
    else:
        ev.check(isinstance(result["error"], str) and result["error"].strip(), "missing failure evidence")
    seconds = result["seconds"]
    standalone = _decision(base, base, measured, seconds)
    decision = _decision(base, floor["metrics"], measured, seconds)
    selected = measured if decision["accepted"] else floor["metrics"]
    return dict(case=c, stage=stage, seconds=seconds, ok=result["ok"], error=result.get("error"),
                result_sha256=RESULTS[key], inputs=inputs, clock_nets=nets, metrics=measured,
                original=base, protected=floor["metrics"], protected_id=floor["id"],
                vs_original=standalone, vs_protected=decision,
                selected=stage if decision["accepted"] else floor["id"],
                selected_score=ev.grade(base, selected), closed=ev.closed(selected))


def study(root, directory=None):
    """Verify the compact archive, or verify the raw exports including GDS and netlist."""
    root = Path(root)
    prior = root/"R31"
    compact = directory is None
    folder = root/"physical" if compact else Path(directory)
    try:
        ph._read(prior/"receipts.json", PRIOR)
        projects, _ = previous.cohort(prior)
        paid = previous.audit(prior, prior/"physical", compact=True)
        ev.check(not folder.is_symlink() and set(RESULTS) == {
            str(f.relative_to(folder)) for f in folder.glob("*/*") if f.is_dir()
        }, "missing or extra trial")
        trials = {k: _trial(folder, prior, k, projects[k.split("/")[0]], paid, compact) for k in RESULTS}
    except (OSError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(f"invalid stage export: {exc}") from exc
    return dict(trials=trials, seconds=fsum(t["seconds"] for t in trials.values()),
                successes=sum(t["ok"] for t in trials.values()),
                improved=[k for k, t in trials.items() if t["vs_protected"]["accepted"]],
                gain=fsum(t["vs_protected"]["gain"] for t in trials.values()),
                previously_seen=True, promotion_authorized=False)
