"""Bounded compatibility repairs for diagnosed ORFS tool failures.

These do not edit RTL, clocks, DRC decks, or LVS acceptance. Every retry still
has to complete the real flow and normal signoff. Historical case IDs are not
part of selection.
"""
import os
import re
from pathlib import Path

from .paths import signoff_scripts


def _negative_spef_index(project: Path, platform: str, run: Path | None) -> bool:
    """Bind the parse error and its evidence to one failed finish, never a sibling."""
    import json

    try:
        legacy = run is None
        if legacy:
            # Older direct callers pass just a log and a standalone SPEF.
            # With multiple RUNs the log's owner cannot be inferred.
            run, = (project / "backend").glob("RUN_*")
        if (run.parent != project / "backend" or not run.name.startswith("RUN_")
                or run.is_symlink()):
            return False
        meta = run / "run-meta.json"
        if legacy and not meta.exists():
            path = run / "results/6_final.spef"
        else:
            state = json.loads(meta.read_text())
            last = json.loads((run / "stage_log.jsonl").read_text().splitlines()[-1])
            if (state["run_tag"] != run.name or state["platform"] != platform
                    or state["finish_completed"] is not False or not state["make_status"]
                    or last["stage"] != "finish" or last["status"] != state["make_status"]):
                return False
            path = run / "diagnostics/spef-index.txt"
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        with path.open(errors="replace") as lines:
            return any(re.search(r'(?<!\\)\[\\?-\d+\]', line) for line in lines)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return False


def _cts_capacity(project: Path, run: Path | None, log: str) -> dict | None:
    """One opt-in retry, only on an authenticated failed hold repair at CTS."""
    import json

    token = '[ERROR RSZ-0060] Max buffer count reached.'
    if (not run or run.parent != project/'backend' or run.is_symlink()
            or not run.name.startswith('RUN_') or token not in log
            or any(os.environ.get(k) for k in ('R2G_REPAIR_ACTION_POLICY_FILE',
                  'PRE_CTS_TCL', 'POST_CTS_TCL', 'SKIP_CTS_REPAIR_TIMING'))):
        return None
    try:
        files = [run/k for k in ('run-meta.json', 'stage_log.jsonl', 'flow.log')]
        cfg = project/'constraints/config.mk'
        if any(f.is_symlink() or not f.is_file() for f in [*files,cfg]):
            return None
        meta = json.loads(files[0].read_bytes())
        step = json.loads(files[1].read_bytes().splitlines()[-1])
        lines = files[2].read_text(errors="replace")
        if (meta['platform'] != 'asap7' or meta['run_tag'] != run.name
                or meta['finish_completed'] is not False or meta['config_mk'] != str(cfg)
                or step['stage'] != 'cts' or step['status'] != meta['make_status']
                or step['status'] != 2 or token not in lines
                or not re.search(r'\[INFO RSZ-0032\] Inserted [1-9]\d* hold buffers\.',lines)
                or re.search(r'\b(?:PRE_CTS_TCL|POST_CTS_TCL|SKIP_CTS_REPAIR_TIMING)\b',cfg.read_text())):
            return None
        hook = signoff_scripts()/'flow/orfs_hooks/cts_hold_capacity.tcl'
        if not hook.is_file() or hook.resolve()!=hook or not re.fullmatch(r'/[\w/.-]+',str(hook)):
            return None
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return None
    return {'recipe':'cts_hold_capacity', 'from_stage':'cts', 'config_edits':{'PRE_CTS_TCL':str(hook)},
            'detail':'CTS 修复保持时间时缓冲器达到上限，保留时钟和时序余量，将插入上限调整至 40% 后重试一次'}


def candidate(project: Path, platform: str, log: str, *, run: Path | None = None) -> dict | None:
    if platform == "asap7" and os.environ.get("R2G_CTS_HOLD_RECOVERY") == "1":
        return _cts_capacity(project, run, log)
    if platform not in ('sky130hd', 'nangate45', 'gf180'):
        return None
    config = (project / 'constraints/config.mk').read_text()
    if '[ERROR RSZ-0074]' in log and 'Failed to build tree from global routes' in log:
        if re.search(r'^\s*(?:export\s+)?SKIP_INCREMENTAL_REPAIR\s*=', config, re.M):
            return None
        return {'recipe': 'skip_incremental_repair', 'from_stage': 'route',
                'config_edits': {'SKIP_INCREMENTAL_REPAIR': '1'},
                'detail': '增量全局布线树重建失败；跳过该可选优化，重新布线并正常签核'}
    if re.search(r'\[ERROR STA-1670\].*6_final\.spef.*syntax error', log):
        if re.search(r'^\s*(?:export\s+)?PRE_FINAL_REPORT_TCL\s*=', config, re.M):
            return None
        if not _negative_spef_index(project, platform, run):
            return None
        hook = signoff_scripts() / 'flow/orfs_hooks/spef_name_encoding.tcl'
        return {'recipe': 'spef_name_encoding', 'from_stage': 'finish',
                'config_edits': {'PRE_FINAL_REPORT_TCL': str(hook)},
                'detail': 'SPEF 负下标名称编码不兼容；仅规范转义，保留全部连接和RC值'}
    return None


def apply(project: Path, repair: dict) -> None:
    path = project / 'constraints/config.mk'
    text = path.read_text()
    for name, value in repair['config_edits'].items():
        if re.search(r'^\s*(?:override\s+)?(?:export\s+)?' + re.escape(name) + r'\s*[:?+]?=', text, re.M):
            raise ValueError('refuse to replace an existing backend hook: ' + name)
        text += '\nexport ' + name + ' = ' + value + '\n'
    path.write_text(text)


def macro_spread(project: Path, run: Path, *, remaining: float) -> dict | None:
    """One bounded placement retry for a macro-bound, sparse SKY130 layout.

    A low average utilization does not prevent a dense local standard-cell
    cluster. Only spend the retry after the router, not synthesis or GRT,
    actually timed out. An existing floorplan, SDC or user density wins.
    """
    import json
    import math
    import os
    if (not math.isfinite(remaining) or os.environ.get("R2G_REPAIR_ACTION_POLICY_FILE")
            or not run or run.parent != project / "backend" or not run.name.startswith("RUN_")
            or run.is_symlink()):
        return None
    try:
        meta = json.loads((project / "metadata.json").read_text())
        cfg = (project / "constraints/config.mk").read_text()
        if (meta["platform"] != "sky130hd" or meta["sizing"]["binding"] != "macros"
                or meta["sizing"]["macros"]["count"] < 1
                or meta.get("flow_profile", {}).get("place_density_lb_addon") is not None
                or any(x.get("recipe") == "macro_spread" for x in meta.get("flow_fixes", []))
                or not re.search(r"(?m)^export DIE_AREA\s*=", cfg)
                or re.search(r"\bPLACE_DENSITY(?:_LB_ADDON)?\b", cfg)
                or os.environ.get("PLACE_DENSITY") or os.environ.get("PLACE_DENSITY_LB_ADDON")):
            return None
        state = json.loads((run / "run-meta.json").read_text())
        rows = [json.loads(x) for x in (run / "stage_log.jsonl").read_text().splitlines()]
        if (state["run_tag"] != run.name or state["make_status"] != 124 or state["finish_completed"] is not False
                or state["design_name"] != meta["top"] or state["platform"] != meta["platform"]
                or not rows or rows[-1]["stage"] != "route" or rows[-1]["status"] != 124):
            return None
        times = {r["stage"]:r["elapsed_s"] for r in rows}
        if not all(0 < times[k] < 86400 for k in ("place", "cts", "route")):
            return None
        minimum = 1.1 * sum(times[k] for k in ("place", "cts", "route")) + 60
        if remaining < minimum:
            return None
        text = (run / "flow.log").read_text(errors="replace")
        lower = re.findall(r"Minimum Feasible Density\s+([0-9.]+)", text)
        target = re.findall(r"Placement target density:\s+([0-9.]+)", text)
        drt = re.findall(r"\[INFO DRT-0199\]\s+Number of violations = (\d+)", text)
        if (not lower or not target or not drt or int(drt[-1]) == 0
                or not 0 < float(lower[-1]) <= .20 or not .50 <= float(target[-1]) <= 1):
            return None
        return dict(recipe="macro_spread", from_stage="place", parent=run.name,
                    minimum_seconds=round(minimum, 2), density_floor=float(lower[-1]),
                    previous_target=float(target[-1]), config_edits={"PLACE_DENSITY_LB_ADDON": "0.20"},
                    detail="宏已确定芯片面积，详细布线超时。在原版图边界内分散标准单元并重布线")
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        return None
