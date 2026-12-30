#!/usr/bin/env python3
"""Optional ASAP7 pre-route observation from a verified worker CTS snapshot.

Install this file as probes/rsi_eco_probe.py beside the existing private worker.
From that workspace run python3 -B probes/rsi_eco_probe.py REQUEST.json ...
Outputs are byte comparisons of two exports only. No route or signoff authority.
"""
from __future__ import annotations

import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

if Path(__file__).resolve().parent.name == "probes":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import rsi_eco_worker as worker
    import harness_forge as forge
else:
    # Public checkouts can evaluate recorded observations without the
    # installation-specific worker. Never substitute a local EDA executable.
    worker = None
    if Path(__file__).with_name("rsi_eco_worker.py").is_file():
        from tools import rsi_eco_worker as worker
    from r2g_agent import harness_forge as forge


def check(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


# This ORFS script loads 4_cts and sources the hook before pin access or routing.
ROUTE = "62ecbe631ba00d87a62237210a4f8f26f16250aff70f0a8c0ba921da738a6e23"
SCHEMA = "r2g-cts-observation-1"
BIND = ("case", "config", "gds", "report", "source")


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _script(dest, program):
    check(re.fullmatch(r"/[a-zA-Z0-9/._-]+", str(dest)), "unsafe export path")
    eco = forge.tcl(forge.validate(program))
    def export(phase):
        return f"write_def {dest}/{phase}.def\nwrite_verilog {dest}/{phase}.v\n"
    return export("before") + eco + export("after") + 'puts "R2G_PROBE_EXIT"\nexit 0\n'


def _check_control(ref, spec):
    req, old = read(ref/"request.json"), read(ref/"result.json")
    check(set(spec) == set(BIND) | {"id", "limit", "program"} and
          all(spec[k] == req[k] for k in BIND) and req["program"] is None and
          old["ok"] is True and old["case"] == req["case"] and
          req["id"] == old["id"] == "control" and old["request"] == sha(ref/"request.json")
          and type(spec["limit"]) is int and 1 <= spec["limit"] <= 600, "control mismatch")
    check(re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*",old["top"]) and
          set(old["checkpoint"]) == {"4_cts.odb", "4_cts.sdc"} and
          old["worker"] == sha(Path(worker.__file__)) and
          old["binary"] == sha(worker.ORFS/"tools/install/OpenROAD/bin/openroad") and
          old["config"] == sha(ref/"config.mk") and
          all(sha(Path(k)) == v for k,v in old["sources"].items()) and
          ROUTE == sha(worker.ORFS/"flow/scripts/global_route.tcl"), "site drift")
    return old


def _execute(ref, spec, dest, result, deadline):
    old = _check_control(ref, spec)
    check(type(result["limit"]) is int and 1 <= result["limit"] <= 60, "probe budget")
    script = dest/"inspect.tcl"
    script.write_text(_script(dest, spec["program"]))
    result.update(control=sha(ref/"result.json"), checkpoint=old["checkpoint"],
                  site=ROUTE, compiler=sha(Path(forge.__file__)), script=sha(script),
                  eco=sha256(forge.tcl(spec["program"]).encode()).hexdigest())
    prior = ref.parent/spec["id"]
    if (prior/"request.json").is_file():
        check(read(prior/"request.json") == spec, "different arm request")
        if (prior/"result.json").is_file():
            check(read(prior/"result.json")["script"] == result["eco"], "different arm Tcl")
    config, work = dest/"config.mk", dest/"work"
    shutil.copyfile(ref/"config.mk", config)
    check(sha(config) == old["config"], "config drift")
    cts = work/"results/asap7"/old["top"]/"base"
    cts.mkdir(parents=True)
    for name, digest in old["checkpoint"].items():
        shutil.copyfile(ref/"work"/cts.relative_to(work)/name, cts/name)
        check(sha(cts/name) == digest, "CTS drift")
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(dest), TMPDIR=str(dest),
               LD_LIBRARY_PATH=str(worker.ORFS.parent / "pylib311"),
               NUM_CORES="2", OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
    cpus = sorted(os.sched_getaffinity(0))[-2:]
    args = ["nice", "-n", str(max(0, 18-os.nice(0))), "taskset", "-c", ",".join(map(str,cpus)),
            "make", "-j1", "NUM_CORES=2", "DESIGN_CONFIG="+str(config), "WORK_HOME="+str(work),
            "PRE_GLOBAL_ROUTE_TCL="+str(script), "do-5_1_grt"]
    result.update(cpus=cpus, nice=max(18, os.nice(0)))
    check(time.monotonic() < deadline, "probe deadline")
    worker.run(args, dest/"flow.log", env, deadline, worker.ORFS/"flow")
    log = (dest/"flow.log").read_text(errors="replace")
    check(all(log.count(t) == 1 for t in ("R2G_ECO_BEGIN","R2G_ECO_END","R2G_PROBE_EXIT"))
          and not list(cts.glob("5*")) and
          all(sha(cts/n) == v for n,v in old["checkpoint"].items()), "unexpected route or CTS drift")
    for phase in ("before","after"):
        files = {ext:dest/(phase+"."+ext) for ext in ("def","v")}
        check(all(p.stat().st_size > 0 for p in files.values()), "empty observation")
        result[phase] = {ext:sha(p) for ext,p in files.items()}
    result["ok"] = True


def probe(root, spec, limit=45):
    """Trusted caller supplies a worker request. Reuse an identical saved attempt."""
    check(worker is not None, "physical probe requires the private site worker")
    root = Path(root).resolve(strict=True)
    case, name = spec["case"], spec["id"]
    check(re.fullmatch(r"C[0-9]{5}", case) and re.fullmatch(r"[a-z][a-z0-9_]{0,32}", name)
          and name != "control" and root.stat().st_mode & 0o077 == 0
          and root.stat().st_uid == os.getuid(), "private probe required")
    out = root/"probes"
    for path in (out, out/case):
        path.mkdir(mode=0o700, exist_ok=True)
        check(path.resolve() == path and path.stat().st_mode & 0o077 == 0, "unsafe output")
    ref, dest = root/case/"control", out/case/name
    with (out/".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dest.exists():
            check(not dest.is_symlink() and read(dest/"request.json") == spec, "different probe")
            old = read(dest/"result.json")
            check(old["request"] == _digest(spec) and old["limit"] == limit, "changed cache")
            if old["ok"]:
                _check_control(ref, spec)
                check(old["control"] == sha(ref/"result.json") and old["site"] == ROUTE
                      and old["log"] == sha(dest/"flow.log")
                      and old["script"] == sha(dest/"inspect.tcl")
                      and (dest/"inspect.tcl").read_text() == _script(dest,spec["program"])
                      and all(sha(dest/(p+"."+ext)) == old[p][ext] for p in ("before","after")
                              for ext in ("def","v")), "changed cache")
            return dict(old, cached=True)
        dest.mkdir(mode=0o700)
        start = time.monotonic()
        result = dict(ok=False, schema=SCHEMA, case=case, id=name, request=_digest(spec),
                      limit=limit, cached=False, signoff=False)
        try:
            (dest/"request.json").write_text(json.dumps(spec,sort_keys=True)+"\n")
            _execute(ref,spec,dest,result,start+min(limit,spec["limit"]))
        except Exception as exc:
            result["error"] = str(exc)[:500]
        finally:
            result["seconds"] = time.monotonic()-start
            if (dest/"flow.log").is_file():
                result["log"] = sha(dest/"flow.log")
            (dest/"result.json").write_text(json.dumps(result,sort_keys=True,indent=2)+"\n")
        return result


def hint(result, previous=()):
    """Compare like-for-like byte exports. Never infer physical equivalence."""
    def valid(r):
        return (r.get("ok") is True and r.get("schema") == SCHEMA and r.get("signoff") is False
                and r.get("site") == ROUTE and r.get("id") and r.get("case")
                and all(isinstance(r.get(k), dict) and set(r[k]) == names
                        for k,names in (("before",{"def","v"}), ("after",{"def","v"}),
                                        ("checkpoint",{"4_cts.odb","4_cts.sdc"})))
                and all(isinstance(x,str) and re.fullmatch("[a-f0-9]{64}", x) for x in
                        [r.get("control"), *r["checkpoint"].values(),
                         *r["before"].values(), *r["after"].values()]))
    status, matches = "unavailable", []
    if valid(result):
        matches = [r["id"] for r in previous if valid(r) and r["id"] != result["id"]
                   and all(r[k] == result[k] for k in
                           ("case","control","site","checkpoint","before","after"))]
        status = ("same_as_cts" if result["before"] == result["after"] else
                  "duplicate" if matches else "distinct")
    return dict(status=status, matches=matches, signoff=False)


if __name__ == "__main__":
    os.umask(0o077)
    base = Path(__file__).resolve().parents[1]
    previous = []
    for name in sys.argv[1:]:
        check(re.fullmatch("[a-zA-Z0-9_]+[.]json",name), "bad filename")
        row = probe(base, read(base/name))
        print(json.dumps(dict(result=row, hint=hint(row,previous))), flush=True)
        previous.append(row)
    sys.exit(int(not previous or not all(r["ok"] for r in previous)))
