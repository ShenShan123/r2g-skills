#!/usr/bin/env python3
"""Bounded local dry execution on trusted site-owned CTS+SDC. No routing or signoff.

A successful probe only permits a full trial. Only operator-provided checkpoint
hashes and an installed pinned ASAP7 toolchain are supported. The proposal
contains no shell/Tcl text. Never read untrusted constraints as a checkpoint.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"agent"))
from r2g_agent import harness_forge as forge, harness_physical as ph, rsi_evidence as ev

KIT="be0920ade029189d9b71bfaa700d50c82de1732d2b17fa52055f830a924b3564"


def prepare(install,index,checkpoint,digests,program):
    """Build a traced script from the fixed compiler, with no interpolated control text."""
    text=forge.tcl(program)
    ev.check(set(digests)=={"4_cts.odb","4_cts.sdc"} and all(isinstance(s,str) and ev.HEX.fullmatch(s)
             for s in digests.values()),"unverified checkpoint")
    for path in (install,checkpoint):
        ev.check(path.is_absolute() and re.fullmatch(r"/[a-zA-Z0-9/._-]+",str(path))
                 and ".." not in path.parts,"unsafe worker path")
    binary=install/"tools/install/OpenROAD/bin/openroad"
    ev.check(ph._sha(binary.read_bytes())==ph.TOOLS["binary"],"different OpenROAD build")
    kit=install/"flow/platforms/asap7"
    libs=[]
    for line in ph._read(index,KIT).decode().splitlines():
        digest,name=line.split("  ")
        ev.check(ph._sha((kit/name).read_bytes())==digest,"different ASAP7 library")
        if name.startswith("lib/"):
            libs.append("read_liberty "+str(kit/name))
    for name,digest in digests.items():
        ph._read(checkpoint/name,digest)
    seq=["source "+str(kit/"liberty_suppressions.tcl"),*libs,"read_db "+str(checkpoint/"4_cts.odb"),
         "read_sdc "+str(checkpoint/"4_cts.sdc"),"source "+str(kit/"setRC.tcl")]
    for i,line in enumerate(text.splitlines()):
        seq.extend([f'puts "PROBE_STEP {i}"',"flush stdout",line])
    seq.extend(['puts "PROBE_COMPLETE"',"flush stdout","exit"])
    return binary,"\n".join(seq)+"\n"


def probe(install,index,checkpoint,digests,program,*,limit=5):
    # The controller must reject the job before loading the toolchain or CTS files.
    host=socket.gethostname().lower()
    # Require a named worker. A numeric address cannot establish its role.
    ev.check(host.split(".",1)[0]!="memlab-gpu2" and not re.fullmatch(r"[0-9.]+", host),
             "controller 208 cannot run OpenROAD preflight")
    ev.check(type(limit) is int and 1<=limit<=30,"invalid diagnostic timeout")
    start=time.monotonic()
    binary,script=prepare(install,index,checkpoint,digests,program)
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/"probe.tcl"
        path.write_text(script)
        env=dict(PATH="/usr/bin:/bin",HOME=d,LANG="C.UTF-8",OMP_NUM_THREADS="4",OPENBLAS_NUM_THREADS="1")
        startup=time.monotonic()-start
        worker=subprocess.Popen([str(binary),"-no_init","-exit","-threads","4",str(path)],
                    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,cwd=d,
                    env=env,start_new_session=True)
        timeout=False
        try:
            output=worker.communicate(timeout=limit)[0]
        except BaseException as exc:
            try:
                os.killpg(worker.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            output=worker.communicate()[0]
            if not isinstance(exc,subprocess.TimeoutExpired):
                raise
            timeout=True
    seconds=time.monotonic()-start
    lines=output.decode(errors="replace").splitlines()
    reached=[int(line.split()[1]) for line in lines if re.fullmatch(r"PROBE_STEP [0-9]+",line)]
    compiled=forge.tcl(program).splitlines()
    ev.check(reached==list(range(len(reached))) and len(reached)<=len(compiled),"probe trace drift")
    ok=not timeout and worker.returncode==0 and "PROBE_COMPLETE" in lines and len(reached)==len(compiled)
    status="complete" if ok else "timeout" if timeout else "error"
    result=dict(status=status,code=worker.returncode,seconds=seconds,startup_s=startup,limit=limit,
                completed=ok,checkpoint=digests,program=ev.digest(program),kit=KIT,binary=ph.TOOLS["binary"],
                stdout_sha256=ph._sha(output),reached=len(reached),
                last=compiled[reached[-1]] if reached else None,promotion_authorized=False)
    return dict(result,receipt=ev.digest(result)),output


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    for name in ("install","index","checkpoint","control","request","output"):
        ap.add_argument("--"+name,required=True,type=Path)
    ap.add_argument("--limit",type=int,default=5)
    a=ap.parse_args()
    request=ph._json(ph._read(a.request))
    ctrl=ph._json(ph._read(a.control))
    ev.check(ctrl["id"]=="control" and ctrl["ok"] is True and ctrl["case"]==request["case"]
             and ctrl["binary"]==ph.TOOLS["binary"],"different control")
    with a.output.open("x") as f:
        result,_=probe(a.install,a.index,a.checkpoint,ctrl["checkpoint"],request["program"],limit=a.limit)
        f.write(json.dumps(result,indent=2,sort_keys=True)+"\n")


if __name__=="__main__":
    main()
