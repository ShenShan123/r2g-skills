"""Verify private ASAP7 post-CTS development receipts without invoking tools.

The caller supplies an authenticated worker archive and a trusted project from
rsi_runs.load_runs. Hash checks bind the contents, not the issuer. The worker
does not export CTS databases or 6_final.odb. compact=True is only for replay
of a previously verified receipt, never admission of a new measurement.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from . import harness_forge, rsi_evidence as ev
from .rsi_evidence import check, number
from .rsi_runs import UM, LVT

# The worker, signoff script, binary and upper-metal recipe used by this protocol.
TOOLS = dict(worker="1182ee1ffcc22cc93a01f89ee124addeab23bd3b79c40006e722d94ebb30205c",
             kit="c5792fc762ac1d3e71d120f1f76024c46106b46c65e4d0b75eb7cb62b0d2cbaf",
             binary="6454121a552fc8625fa27f474dfc699f2d82a10a8959238168f2c2249988fd48")
UM_LEF = "b85075d3d09115984491fd3f4410c6dbadc8eea745c41428e57a0eabd812e372"
COMPACT = {"sta.json", "proof/signoff.json", "6_final.sdc"}
ARTIFACTS = COMPACT | {"6_final.gds", "6_final.odb", "6_final.v", "flow.log", "signoff.log"}
_SDC_KEEP = re.compile(
    r"^\s*(create_clock|create_generated_clock|set_clock_\w+|set_input_delay|set_output_delay|"
    r"set_max_delay|set_min_delay|set_false_path|set_multicycle_path|set_disable_timing|"
    r"set_case_analysis|set_load|set_driving_cell|set_input_transition|set_max_transition|"
    r"set_max_capacitance|set_max_fanout|set_timing_derate)\b")


def _sha(data):
    return sha256(data).hexdigest()


def _read(path, expected=None):
    check(path.is_file() and not path.is_symlink(), "missing or linked "+path.name)
    data = path.read_bytes()
    check(data and (expected is None or _sha(data) == expected), "artifact mismatch "+path.name)
    return data


def _json(data, *, sta=False):
    def unique(pairs):
        row = {}
        for k, v in pairs:
            # OpenROAD repeats instance count and area before and after removing fills.
            check(k not in row or (sta and k in ("finish__design__instance__count",
                                                  "finish__design__instance__area")), "duplicate field "+k)
            check(type(v) is not float or number(v), "non-finite field "+k)
            row[k] = v
        return row
    return json.loads(data, object_pairs_hook=unique)


def _applied(sdc):
    """Mirror run_bare.applied_constraints's sorted, rounded command multiset."""
    lines = [re.sub(r"-?\d+\.\d+", lambda m: "%.3f" % float(m[0]), " ".join(line.split()))
             for line in sdc.splitlines() if _SDC_KEEP.match(line)]
    return _sha("\n".join(sorted(lines)).encode())


def _source(p, q, result, config):
    case, top, sources = p["case"], result["top"], result["sources"]
    base = Path(q["source"])
    project = base / "out" / f"asap7_{case}_bare"
    tech = base.parent / "repo/r2g-skills/signoff-loop/assets/platforms/asap7/recipes/asap7_tech_um_skip.lef"
    prefix, sep, suffix = config.partition(f"# >>> r2g recipe {UM}\n")
    check(sep and ev.digest(prefix) == p["baseline"]["config_hash"]
          and suffix == f"override export TECH_LEF = {tech}\n# <<< r2g recipe {UM}\n"
          and "PRE_GLOBAL_ROUTE_TCL" not in prefix and "ASAP7_USE_VT" not in prefix
          and re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", top)
          and config.startswith(f"export DESIGN_NAME = {top}\nexport PLATFORM = asap7\n"),
          "unverified control config")
    rtl, = re.findall(r"^export VERILOG_FILES = (.+)$", prefix, re.M)
    rtl = rtl.split()
    expected = {str(project/"constraints"/f) for f in
                ("constraint.sdc", "asap7_pin_window.lef", "asap7_tech_asym.lef", "pdn_m1m2m3.tcl")}
    check(sources.keys() == expected | {str(tech), *rtl} and sources[str(tech)] == UM_LEF
          and all(ev.HEX.fullmatch(x) for x in sources.values()), "incomplete source manifest")
    files = {str(Path(k).relative_to(project/"rtl")): sources[k] for k in rtl}
    if "source_protocol" in p:
        check(ev.digest(files)==p["rtl"], "source paths changed")
    check(ev.Origin.from_case(dict(top=top, source_sha256=files)).as_record() == p["origin"],
          "different source or top")


def _signoff(sign, p, result, gds):
    inputs = sign["inputs"]
    env = [sign["deck_drc_sha256"], sign["deck_lvs_sha256"], inputs["pex_library_sha256"]]
    # evolution_cost.environment hashes JSON with the default spacing.
    check(_sha(json.dumps(env).encode()) == p["environment"] and all(ev.HEX.fullmatch(h) for h in env)
          and inputs["original_gds_sha256"] == gds and sign["top"] == result["top"]
          and Path(sign["design_dir"]).parts[-2:] == (p["case"], result["id"])
          and all(ev.HEX.fullmatch(inputs[k]) for k in ("drc_gds_sha256", "lvs_gds_sha256", "source_cdl_sha256")),
          "unbound signoff, decks or PEX")
    check(sign["drc_mode"] == "flat" and sign["drc_groups"] == {"A": "333 rule checks", "B": "ACTIVE.AUX.3"}
          and sign["drc_rules_reported"] == 334
          and all(sign[k]["complete"] is True for k in ("drc_group_a", "drc_group_b"))
          and sign["drc_group_b"]["stopped_after_group_a_violations"] is False
          and all(type(sign[k]["exit"]) is int and sign[k]["exit"] == 0
                  for k in ("drc_group_a", "drc_group_b", "lvs_detail"))
          and sign["lvs"] == sign["lvs_detail"]["verdict"] == "CORRECT"
          and sign["drc"] == ("violations" if sign["drc_results"] else "clean")
          and number(sign["wall_s"]) and 0 < sign["wall_s"] <= result["signoff_s"] + 0.1,
          "incomplete DRC A/B or LVS")


def _metrics(sta, sign, hashes, baseline):
    m = dict(lvs="clean", time_unit="ps", drc_violations=sign["drc_results"], drc_rules=sign["drc_violations"],
             area=sta["finish__design__instance__area__stdcell"], power=sta["finish__power__total"],
             leakage=sta["finish__power__leakage__total"], gds=hashes["6_final.gds"], report=hashes["proof/signoff.json"])
    for phase in ("setup", "hold"):
        m[phase+"_wns"] = sta[f"finish__timing__{phase}__ws"]
        m[phase+"_tns"] = sta[f"finish__timing__{phase}__tns"]
        m[phase+"_violating_endpoints"] = sta[f"finish__timing__drv__{phase}_violation_count"]
    ev.metrics(m)
    check(type(sta["finish__flow__errors__count"]) is int and not sta["finish__flow__errors__count"]
          and all(number(m[k]) and m[k] > 0 for k in ("area", "power", "leakage"))
          and m["leakage"] <= m["power"]
          and all(sta[f"finish__design__{k}__area"] == baseline["ppa"][k] for k in ("core", "die")),
          "invalid STA or physical measurements")
    return m


def _logs(files, sign, candidate):
    log = files["flow.log"].decode(errors="replace")
    root, top = sign["design_dir"], sign["top"]
    base = f"{root}/work/results/asap7/{top}/base/"
    check(base+"6_final.gds" in log and re.search(rb"^module\s+" + top.encode() + rb"\b", files["6_final.v"], re.M)
          and _json(files["signoff.log"]) == {k: sign[k] for k in ("top", "drc", "drc_results", "lvs", "wall_s")},
          "unbound logs or netlist")
    start, end = "R2G_ECO_BEGIN", "R2G_ECO_END"
    check(log.count(start) == log.count(end) == int(candidate), "wrong ECO injection count")
    if candidate:
        source = "source "+root+"/eco.tcl"
        lines = log.splitlines()
        check(lines.count(source) == 1 and lines.index("read_db "+base+"4_cts.odb")
              < lines.index("read_sdc "+base+"4_cts.sdc") < lines.index(source)
              < lines.index(start) < lines.index(end), "invalid ECO injection order")


def verify(path: Path, p, *, control=None, compact=False):
    """Recompute a receipt. compact=True requires a previously verified full receipt for comparison.

    A worker failure retains the entire elapsed cost with no usable outcome.
    Corrupt or incomplete evidence raises ValueError and must not be scored.
    """
    try:
        return _verify(Path(path), p, control, compact)
    except (KeyError, TypeError, AttributeError, IndexError, OSError, OverflowError) as exc:
        raise ValueError(f"invalid physical archive: {exc}") from exc


def _verify(path, p, control, compact):
    check(type(compact) is bool and not path.is_symlink() and not (path/"proof").is_symlink(), "invalid archive")
    result = _json(_read(path/"result.json"))
    q = _json(_read(path/"request.json", result["request"]))
    case, name, program = q["case"], q["id"], q["program"]
    candidate = program is not None
    check(set(q) == {"case", "config", "report", "gds", "id", "limit", "program", "source"}
          and re.fullmatch("C[0-9]{5}", case) and p["case"] == result["case"] == path.parent.name == case
          and re.fullmatch("[a-z][a-z0-9_]{0,32}", name) and result["id"] == path.name == name
          and (name == "control") == (not candidate) == (control is None)
          and Path(q["source"]).is_absolute() and Path(q["source"]).name == case
          and type(q["limit"]) is int and 1 <= q["limit"] <= 600, "wrong physical request")
    if "source_protocol" in p:
        from .harness_source31 import staged_hash
        check(staged_hash(p)==q["config"] and p["source"]==q["source"],"staged menu drift")
    else:
        check(p["slots"][0]["passed"] is p["slots"][0]["valid"] is True
              and p["slots"][0]["recipes"] == [UM, LVT] and p["slots"][0]["config_hash"] == q["config"],
              "ineligible or mismatched project")
    check(p["aliases"] == p["abnormal"] == [] and p["promotion_authorized"] is False and p["family"]
          and _sha(p["family"].encode()) == p["family_hash"] and ev.HEX.fullmatch(p["receipt"])
          and p["scope"] == ev.digest(["asap7", p["environment"], p["build"], 4, .55]) and p["cores"] == 4
          and p["baseline"]["passed"] is True
          and all(q[k] == p["baseline"][k] for k in ("gds", "report")), "ineligible or mismatched project")
    if candidate:
        script = harness_forge.tcl(program).encode()
        check(control["ok"] is True and control["id"] == "control" and control["program"] is None
              and control["project"] == p["receipt"] and control["case"] == case
              and control["family_hash"] == p["family_hash"]
              and control["receipt"] == ev.digest({k:v for k,v in control.items() if k != "receipt"}),
              "invalid control receipt")
    seconds = result["seconds"]
    check(type(result["ok"]) is bool and number(seconds) and seconds > 0 and ev.HEX.fullmatch(result["request"]),
          "invalid worker status or cost")
    row = dict(case=case, id=name, family=p["family"], family_hash=p["family_hash"], project=p["receipt"],
               program=program, request=result["request"], result=ev.digest(result), seconds=seconds,
               control=control["receipt"] if candidate else None, promotion_authorized=False,
               ok=result["ok"], metrics=None, reason=None)
    if not result["ok"]:
        check(isinstance(result["error"], str) and result["error"].strip(), "missing worker failure")
        row["reason"] = result["error"]
        return dict(row, receipt=ev.digest(row))
    check(all(number(result[k]) and result[k] > 0 for k in ("flow_s", "signoff_s"))
          and result["flow_s"] + result["signoff_s"] <= seconds <= q["limit"] + 1
          and all(result[k] == v for k, v in TOOLS.items()), "invalid worker profile or cost")
    hashes = result["artifacts"]
    checkpoint = result["checkpoint"]
    check(hashes.keys() == ARTIFACTS and set(checkpoint) == {"4_cts.odb", "4_cts.sdc"}
          and all(ev.HEX.fullmatch(x) for x in [*hashes.values(), *checkpoint.values(), result["config"]]),
          "missing artifact or CTS identity")
    binding = {k:result[k] for k in ("top", "config", "checkpoint", *TOOLS)}
    binding.update(source=q["source"], sources=ev.digest(result["sources"]), sdc=hashes["6_final.sdc"])
    if candidate:
        check(binding == control["binding"], "different control, environment, constraints or CTS")
        check(_read(path/"eco.tcl", result["script"]) == script and result["script"] == _sha(script),
              "different Tcl program")
    else:
        check("script" not in result and not (path/"eco.tcl").exists(), "unexpected control intervention")
    _source(p, q, result, _read(path/"config.mk", result["config"]).decode())
    required = COMPACT if compact else ARTIFACTS - {"6_final.odb"}
    files = {n:_read(path/n, hashes[n]) for n in sorted(required)}
    check(_applied(files["6_final.sdc"].decode()) == p["baseline"]["sdc"], "changed applied constraints")
    sign = _json(files["proof/signoff.json"])
    _signoff(sign, p, result, hashes["6_final.gds"])
    if not compact:
        _logs(files, sign, candidate)
    m = _metrics(_json(files["sta.json"], sta=True), sign, hashes, p["baseline"])
    row.update(metrics=m, binding=binding, flow_s=result["flow_s"], signoff_s=result["signoff_s"])
    return dict(row, receipt=ev.digest(row))
