"""Opt-in, sampled Linux process RSS breaker for a single Pipeline stage."""
from __future__ import annotations

import os
from pathlib import Path
import re

ENV = "R2G_PROCESS_RSS_MIB"


class ProcessMemoryExceeded(RuntimeError):
    pass


def loop_warnings(run):
    """Count messages, not distinct circuits. A deliberate ring may be legal."""
    if run is None:
        return None
    path=run/"logs/1_2_yosys.log"
    if not path.is_file() or path.is_symlink():
        return None
    with path.open("rb") as f:
        return sum(line.startswith(b"Warning: found logic loop in module ") for line in f)


def limit_mib(value):
    if value is None or value == "" or value == "0":
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,7}", value):
        raise ValueError(f"{ENV} must be a positive integer MiB or 0")
    if not Path("/proc/self/task").is_dir():
        raise RuntimeError(f"{ENV} requires Linux procfs")
    return int(value)


def _info(proc):
    # Parentheses in comm are legal. Kernel stat fields 22, 14 and 15
    # correspond to start time and user/system CPU.
    st = (proc/"stat").read_text(errors="replace").rsplit(")", 1)[-1].split()
    return st[19], int(st[11])+int(st[12])


def excess(pid, start, limit, *, root=Path("/proc")):
    """Poll only the active stage tree. Never signal a PID from this traversal.

    A single process' RSS is used to avoid summing shared memory mappings.
    Very short spikes and orphaned descendants can evade sampling. Cleanup
    is handled separately via Pipeline's execution marker, including setsid.
    """
    if not start:
        raise RuntimeError("cannot identify stage leader for memory accounting")
    page=os.sysconf("SC_PAGE_SIZE")
    ticks=os.sysconf("SC_CLK_TCK")
    todo=[pid]
    seen=set()
    while todo:
        current=todo.pop()
        if current in seen:continue
        seen.add(current)
        proc=root/str(current)
        try:
            token,cpu=_info(proc)
            if current==pid and token!=str(start):
                return None
            rss=int((proc/"statm").read_text().split()[1])*page
            if rss>limit*2**20:
                if token==_info(proc)[0] and _info(root/str(pid))[0]==str(start):
                    return dict(pid=current,start=token,rss_bytes=rss,cpu_s=cpu/ticks,limit_mib=limit)
            for t in (proc/"task").iterdir():
                try:
                    todo.extend(map(int,(t/"children").read_text().split()))
                except (FileNotFoundError,ProcessLookupError):
                    continue
        except (FileNotFoundError,ProcessLookupError):
            continue
        except (OSError,ValueError,IndexError) as exc:
            raise RuntimeError(f"unable to sample stage RSS for pid {current}") from exc
    return None


def interrupted_cpu(pid, start, *, root=Path("/proc")):
    """Snapshot the shell and running children before termination.

    Read parents before children. The parent's cutime/cstime already
    include children it waited for before that instant. A child exiting
    during the walk can be missed. Never add this measurement to wait4.
    """
    if not start:
        return None
    hz = os.sysconf("SC_CLK_TCK")
    todo = [(pid, None)]
    seen = set()
    total = 0
    while todo:
        current, parent = todo.pop()
        if current in seen:
            continue
        proc = root / str(current)
        try:
            fields = (proc / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
            token = fields[19]
            if parent is None:
                if token != str(start):
                    return None
            elif int(fields[1]) != parent:
                continue
            ticks = sum(max(0, int(n)) for n in fields[11:15])
            children = []
            for task in (proc / "task").iterdir():
                try:
                    children.extend(map(int, (task / "children").read_text().split()))
                except (FileNotFoundError, ProcessLookupError):
                    continue
            if _info(proc)[0] != token:
                continue
        except (OSError, ValueError, IndexError):
            continue
        seen.add(current)
        total += ticks
        todo.extend((child, current) for child in children)
    try:
        if pid in seen and _info(root / str(pid))[0] == str(start):
            return dict(ticks=total, hz=hz, n=len(seen))
    except (OSError, ValueError, IndexError):
        pass
    return None
