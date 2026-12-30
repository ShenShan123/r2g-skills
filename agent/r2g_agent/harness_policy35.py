"""Print an opt-in ASAP7 development policy. No job or promotion is started."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import harness_forge as forge
from .paths import signoff_scripts


def light_program() -> str:
    return forge.tcl(forge.build([["setup", 1, 50]]))


def trial_policy() -> dict:
    scripts = signoff_scripts()
    assets = scripts.parent / "assets/platforms/asap7/recipes"
    tech = str(assets / "asap7_tech_um_skip.lef")
    gap = str(scripts / "flow/orfs_hooks/gap_close.tcl")
    allowed = {"ABC_AREA": ["0"], "ENABLE_PLACE_REPAIR_TIMING": ["1"], "SETUP_SLACK_MARGIN": ["1"]}
    entries = []
    for xor in (False, True):
        for close in (False, True):
            rid = "asap7_mixed_um_v1" + ("_xor" if xor else "") + ("_gap" if close else "")
            lef = "asap7sc7p5t_R_side_safe_obsbloat10" + ("_xorpw" if xor else "") + ".lef"
            edits = {"TECH_LEF": tech, "SC_LEF": str(assets / lef)}
            if close:
                edits.update(POST_GLOBAL_ROUTE_TCL=gap, R2G_GAP_MODE="even")
            for key, value in edits.items():
                if key.endswith(("_TCL", "_LEF")) and not Path(value).is_file():
                    raise ValueError(f"Missing recipe material: {value}")
                if value not in allowed.setdefault(key, []):
                    allowed[key].append(value)
            entries.append(dict(policy_id="scale35-mixed-v1", check="drc", platform="asap7",
                                strategy=rid, effect_fingerprint=edits))
    return dict(schema_version="r2g-repair-action-policy-1.0", allowed_string_knobs=allowed,
                allowed_timing_hooks={"PRE_GLOBAL_ROUTE_TCL": {
                    "rsi33.tcl": hashlib.sha256(light_program().encode()).hexdigest()}},
                allowed_numeric_knobs={"CELL_PAD_IN_SITES_DETAIL_PLACEMENT": {"minimum": 0, "maximum": 1}},
                candidate_attempt_policy=dict(mode="single_preregistered_attempt", entries=entries))


def setup_policy(metrics: dict) -> dict:
    """Opt in to exact light and adaptive programs for this parent's measurements."""
    from . import harness_timing36 as timing
    policy = trial_policy()
    programs = timing.programs(metrics)
    policy["allowed_timing_hooks"]["PRE_GLOBAL_ROUTE_TCL"]["rsi36.tcl"] = [
        timing.digest(text) for arm, text in programs.items() if arm in ("light", "adaptive")]
    return policy


def closure_policy(project, parent) -> dict:
    """Explicit R37 opt-in. Keep the R36 policy and existing authorizations fixed."""
    from . import harness_closure37 as closure, harness_timing36 as timing
    rule = setup_policy(parent["metrics"])
    hooks = rule["allowed_timing_hooks"]["PRE_GLOBAL_ROUTE_TCL"]
    options = timing.programs(parent["metrics"])
    if "pin_first" in options:
        hooks["rsi36.tcl"].append(timing.digest(options["pin_first"]))
        hooks["rsi36.tcl"].extend(timing.digest(t) for t in closure.targeted(project, parent).values())
        margin = closure.measure(project, parent)["margin_ps"]
        if margin is not None:
            hooks[closure.HOOK] = timing.digest(closure.program(margin))
    return rule


def require_timing_edit(key: str, value: str, *, hook: str | None = None) -> None:
    """A fixed experiment must authorize a timing edit before any file is written.

    A generated script has a per-design path. Bind its exact name and contents,
    never authorize arbitrary hook paths or pass through a shell variable.
    """
    src = os.environ.get("R2G_REPAIR_ACTION_POLICY_FILE")
    if not src:
        return
    from .harness_physical import _json
    policy = _json(Path(src).read_bytes())
    if not isinstance(policy, dict) or policy.get("schema_version") != "r2g-repair-action-policy-1.0":
        raise ValueError("Invalid timing action policy")
    try:
        if hook is not None:
            expected = policy["allowed_timing_hooks"][key][value]
            choices = expected if value == "rsi36.tcl" and isinstance(expected, list) else [expected]
            if (key == "PRE_GLOBAL_ROUTE_TCL" and value in ("rsi33.tcl", "rsi36.tcl", "rsi37.tcl")
                    and hashlib.sha256(hook.encode()).hexdigest() in choices):
                return
        elif key not in policy.get("allowed_numeric_knobs", {}):
            choices = policy["allowed_string_knobs"][key]
            if isinstance(choices, list) and value in choices:
                return
    except (KeyError, TypeError):
        pass
    raise ValueError(f"Timing edit is not authorized by the action policy: {key}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-parent", type=Path, help="signed parent snapshot JSON for R36")
    args = parser.parse_args()
    policy = (setup_policy(json.loads(args.setup_parent.read_bytes())["metrics"])
              if args.setup_parent else trial_policy())
    print(json.dumps(policy, sort_keys=True, indent=2))
