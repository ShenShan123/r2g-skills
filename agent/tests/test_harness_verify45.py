"""Offline tests for isolating measured probes from signed R36 results."""
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def audit():
    source = Path(__file__).resolve().parents[2]/"experiments/rsi39_46/verify45.py"
    if not source.is_file():
        pytest.skip("private development evaluator not packaged")
    spec = spec_from_file_location("verify45_test",source)
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_prefer_shorter_only_on_estimated_tie(audit):
    p = audit.cross.PREFIX
    plan = dict(selection=p+"BA", eligible={p+"BA":.1,p+"A":.1}, gain=.1)
    assert audit.revised.tie_break(plan)["selection"] == p+"A"
    assert plan["selection"] == p+"BA"
    plan["eligible"][p+"A"] = .099999
    assert audit.revised.tie_break(plan) == plan


def test_eligibility_requires_no_incumbent_and_no_existing_choice(audit):
    record = dict(plan=dict(reason="no_safe_estimated_gain",selection=None),
                  trials={"light":dict(rc=0,before=dict(setup_tns=-10,hold_tns=0,hold_wns=1))})
    assert audit.revised.request_extra(record)
    assert not audit.revised.request_extra(record, incumbent="light")
    record["plan"]["selection"] = "adaptive"
    assert not audit.revised.request_extra(record)


def _trial(audit, root):
    # A synthetic single receipt, with both before and after observations.
    path = root/"probe"
    path.mkdir()
    base = "/tmp/yangao-rsi46.Example/orfs/flow/platforms/asap7/"
    libs = [line.split("  ")[1] for line in audit.probe.KIT.splitlines()]
    hook = 'puts "R2G_ECO_BEGIN"\nputs "R2G_ECO_END"\n'
    code = "\n".join(["source "+base+"liberty_suppressions.tcl",
        *["read_liberty "+base+lib for lib in libs if lib.startswith("lib/")],
        "read_db db/4_cts.odb","read_sdc db/4_cts.sdc","source "+base+"setRC.tcl",
        "estimate_parasitics -placement",'puts "BEFORE"',*audit.probe.QUERY,
        hook,'puts "AFTER"',*audit.probe.QUERY,'puts "FINISH"', "exit",""])
    timing = "tns max -4\nworst slack max -2\ntns min 0\nworst slack min 1\n"
    log = "BEFORE\n"+timing+"R2G_ECO_BEGIN\nR2G_ECO_END\nAFTER\n"+timing+"FINISH\n"
    (path/"probe.tcl").write_text(code)
    (path/"log").write_text(log)
    manifest = dict(stage="4_cts")
    trial = dict(rc=0, seconds=2., cpu=3., worker_maxrss=400, start=9., end=11.,
                 source=audit.cache.digest(manifest), program=audit.timing.digest(hook),
                 log=sha256(log.encode()).hexdigest(),script=sha256(code.encode()).hexdigest(),
                 **audit.timing.measure(log))
    receipt = dict(manifest=manifest,tag=root.name,host="memlab-gpu",started=8.,end=12.,
                   trials={"probe":trial})
    return receipt,{"probe":hook},manifest


@pytest.mark.parametrize("change",["wrong_source","wrong_program","changed_log","changed_script",
                                    "rehashed_script","wrong_measurement","bad_cost","overlap"])
def test_probe_checks_bind_inputs_commands_and_measures(audit,tmp_path,change):
    receipt,hooks,manifest = _trial(audit,tmp_path)
    def validate():
        return audit._check_trials(tmp_path,receipt,hooks,manifest,workspace="rsi46")
    trial = validate()["probe"]
    if change == "wrong_source":
        trial["source"] = "wrong"
    elif change == "wrong_program":
        trial["program"] = "wrong"
    elif change == "changed_log":
        (tmp_path/"probe/log").write_text("interrupted")
    elif change in ("changed_script","rehashed_script"):
        script = tmp_path/"probe/probe.tcl"
        script.write_text(script.read_text().replace("db/4_cts.sdc","db/other.sdc"))
        if change == "rehashed_script":
            trial["script"] = sha256(script.read_bytes()).hexdigest()
    elif change == "wrong_measurement":
        trial["after"]["setup_tns"] = 0
    elif change == "bad_cost":
        trial["cpu"] = float("nan")
    else:
        receipt["started"] = 10
    with pytest.raises(ValueError):
        validate()


def test_full_pinned_development_replay_if_archived(audit):
    root = Path.home()/"R2G-RSI39-46-20261228"
    archive = Path.home()/"R2G-Scale36-20261227/bundle"
    if not archive.is_dir() or not (root/"proof/scale/P17/result.json").is_file():
        pytest.skip("requires private scale receipts")
    report = audit.verify(root, archive)
    assert report["costs"]["added_probes"]["n"] == 8
    assert report["costs"]["added_probes"]["seconds"] == pytest.approx(127.83838582)
    fir,dds = [report["cases"][k] for k in ("P17","P30")]
    assert fir["baseline"]["selection"] == "adaptive" and fir["historical_signed"]["signed"]
    assert fir["experimental_plan"]["selection"].endswith("_BA")
    assert fir["simplified"]["selection"].endswith("_A")
    assert fir["compatibility"]["delta"] == {"AB":0.,"BA":0.}
    assert dds["incumbent"] == "light" and dds["fallback_action"] is None
    assert dds["actions"]["path_v42_A"]["setup_gain_pct"] == pytest.approx(.14824744)
    assert dds["actions"]["adaptive"]["setup_wns_loss"]
    for case in (fir, dds):
        assert case["fresh_tns_ps"] is None and not case["fresh_signoffs"]
        assert not case["fallback_would_request_extra"] and not case["promotion_authorized"]
