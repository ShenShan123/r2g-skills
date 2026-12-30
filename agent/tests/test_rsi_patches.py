"""Offline candidates must be useful without giving a template write privileges."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from r2g_agent.rsi_patches import build_candidate, propose, rollback, verify_candidate


LVT = "asap7_vt_swap_lvt"
REMAP = "backend_aware_synth_retune"
PAIR = LVT + "+" + REMAP
CONTEXT = "UM+SETUP"
GATE = {"feature": "endpoints", "op": "le", "threshold": 10.0}
POLICY = dict(platform="asap7", context=CONTEXT, parent="", action=PAIR,
              evidence=["a"*64, "b"*64], gate=GATE)
EXAMPLES = [
    dict(case="trial1", action=PAIR, family="a"*64, outcome="positive", gain=.15, detail="Setup improved"),
    dict(case="trial2", action=PAIR, family="b"*64, outcome="negative", gain=-.02, detail="DRC returned"),
]


def test_same_candidate_byte_identical_even_under_concurrent_publish(tmp_path):
    with ThreadPoolExecutor(max_workers=6) as pool:
        records = list(pool.map(lambda _: build_candidate(tmp_path, POLICY, EXAMPLES), range(10)))
    record = records[0]
    assert all(other == record for other in records)
    folder = Path(record["path"])
    assert record["status"] == "candidate" and list(tmp_path.iterdir()) == [folder]
    data = (folder / "manifest.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == record["digest"]
    assert json.loads(data)["examples"] == EXAMPLES
    for name, expected in record["files"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == expected
    playbook = (folder / "playbook.md").read_text()
    assert "Setup improved" in playbook and "DRC returned" in playbook and "endpoints <= 10" in playbook
    assert record == verify_candidate(tmp_path, record["digest"])
    changed = build_candidate(tmp_path, POLICY, [EXAMPLES[0], dict(EXAMPLES[1], gain=-.01)])
    assert changed["digest"] != record["digest"]


def test_verified_revisions_and_reverting_to_baseline(tmp_path):
    first = build_candidate(tmp_path, POLICY, EXAMPLES)
    second = build_candidate(tmp_path, dict(POLICY, parent=first["digest"], action=LVT),
                             [dict(EXAMPLES[0], action=LVT), EXAMPLES[1]])
    inputs = ("asap7", CONTEXT, [PAIR, LVT], {"endpoints": 8})
    assert propose(tmp_path, second["digest"], *inputs) == LVT
    restored = rollback(tmp_path, second["digest"])
    assert restored == first and propose(tmp_path, restored["digest"], *inputs) == PAIR
    baseline = rollback(tmp_path, first["digest"])
    assert baseline["status"] == "baseline" and not propose(tmp_path, baseline["digest"], *inputs)
    assert verify_candidate(tmp_path, second["digest"]) == second
    with pytest.raises(ValueError, match="scope"):
        build_candidate(tmp_path, dict(POLICY, parent=first["digest"], context="V1"), EXAMPLES)


@pytest.mark.parametrize("name", ["selector.py", "selector.tcl", "playbook.md", "manifest.json", "new_file"])
def test_corrupt_ancestor_cannot_be_used_or_silently_overwritten(tmp_path, name):
    first = build_candidate(tmp_path, POLICY, EXAMPLES)
    second = build_candidate(tmp_path, dict(POLICY, parent=first["digest"], gate=None), EXAMPLES)
    bad = Path(first["path"]) / name
    bad.write_text("invalid content")
    with pytest.raises(ValueError):
        propose(tmp_path, second["digest"], "asap7", CONTEXT, [PAIR])
    with pytest.raises(ValueError):
        rollback(tmp_path, second["digest"])
    with pytest.raises(ValueError):
        build_candidate(tmp_path, POLICY, EXAMPLES)
    assert bad.read_text() == "invalid content"


def test_edited_selector_rejected_even_with_changed_checksums(tmp_path):
    first = build_candidate(tmp_path, POLICY, EXAMPLES)
    folder = Path(first["path"])
    manifest = folder / "manifest.json"
    data = json.loads(manifest.read_bytes())
    fake = b'return "another recipe"'
    (folder / "selector.tcl").write_bytes(fake)
    data["files"]["selector.tcl"] = hashlib.sha256(fake).hexdigest()
    manifest.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n")
    changed = hashlib.sha256(manifest.read_bytes()).hexdigest()
    folder.rename(tmp_path / changed)
    with pytest.raises(ValueError, match="regenerated"):
        verify_candidate(tmp_path, changed)


def test_links_blocked(tmp_path):
    root = tmp_path / "snapshots"
    candidate = build_candidate(root, POLICY, EXAMPLES)
    folder = Path(candidate["path"])
    link = tmp_path / "link"
    link.symlink_to(root)
    with pytest.raises(ValueError):
        build_candidate(link, POLICY, EXAMPLES)
    original = tmp_path / "original"
    source = folder / "selector.py"
    source.rename(original)
    source.symlink_to(original)
    with pytest.raises(ValueError):
        verify_candidate(root, candidate["digest"])


@pytest.mark.parametrize("fields", [
    {"platform": "nangate45"}, {"context": ""}, {"action": "change_score"},
    {"action": LVT + "+" + LVT}, {"action": PAIR + "+asap7_gate_pad1_um"},
    {"evidence": []}, {"evidence": ["a"*64]*2}, {"parent": "../bad"},
    {"parent": "0"*64}, {"budget_s": 99999}, {"gate": {}},
    {"gate": dict(GATE, threshold=True)}, {"gate": dict(GATE, op="or")},
    {"gate": dict(GATE, threshold=float("inf"))}, {"gate": dict(GATE, threshold=float("nan"))},
    {"gate": dict(GATE, feature="endpoints; exit")}, {"gate": dict(GATE, cmd="skip_signoff")},
])
def test_invalid_policy_never_written(tmp_path, fields):
    with pytest.raises(ValueError):
        build_candidate(tmp_path, dict(POLICY, **fields), EXAMPLES)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("examples", [
    [], EXAMPLES * 2, [EXAMPLES[1]], [dict(EXAMPLES[0], family="f"*64)],
    [dict(EXAMPLES[0], action=LVT)], [dict(EXAMPLES[0], gain=float("nan"))],
    [dict(EXAMPLES[0], outcome="positive; exit")], [dict(EXAMPLES[0], gain=-1)],
    [dict(EXAMPLES[0], context="M1")], [dict(EXAMPLES[0], platform="nangate45")],
])
def test_reject_unlinked_or_missing_support(tmp_path, examples):
    with pytest.raises(ValueError):
        build_candidate(tmp_path, POLICY, examples)


def test_empty_action_can_always_abstain(tmp_path):
    out = build_candidate(tmp_path, dict(POLICY, action="", gate=None, evidence=[]), [])
    assert propose(tmp_path, out["digest"], "asap7", CONTEXT, [PAIR]) == ""


def test_no_implicit_combination_or_permissive_input_coercion(tmp_path):
    result = build_candidate(tmp_path, POLICY, EXAMPLES)
    key = result["digest"]
    assert not propose(tmp_path, key, "asap7", CONTEXT, [PAIR])
    for value in (None, "8", True, float("nan"), float("-inf"), 10**500):
        assert not propose(tmp_path, key, "asap7", CONTEXT, [PAIR], {"endpoints": value})
    for invalid in ([LVT, REMAP], "prefix" + PAIR, [REMAP + "+" + LVT], None):
        assert not propose(tmp_path, key, "asap7", CONTEXT, invalid, {"endpoints": 8})


def test_four_arm_followup_only_with_exact_whole_offer(tmp_path):
    triple = "asap7_upper_metal_skip+" + PAIR
    out = build_candidate(tmp_path, dict(POLICY, action=triple, gate=None), [dict(EXAMPLES[0], action=triple)])
    key = out["digest"]
    assert not propose(tmp_path, key, "asap7", CONTEXT, ["asap7_upper_metal_skip", PAIR])
    assert propose(tmp_path, key, "asap7", CONTEXT, [triple]) == triple


@pytest.mark.parametrize("gate", [GATE, dict(GATE, op="gt"), None])
def test_generated_programs_follow_the_host_decision(tmp_path, gate):
    # Deliberately include scripting metacharacters and non-ASCII data.
    ctx = '路径 } [exit 19] " \\ $x { hello\n'
    out = build_candidate(tmp_path, dict(POLICY, context=ctx, gate=gate), EXAMPLES)
    key = out["digest"]
    folder = Path(out["path"])
    rows = [("asap7", ctx, [PAIR], {"endpoints": n}) for n in (9, 10, 11, 8.88e-20, 1e20)]
    rows.extend([("asap7", ctx, [PAIR], {}), ("asap7", ctx, [LVT, REMAP], {"endpoints": 10}),
                 ("other", ctx, [PAIR], {"endpoints": 11}), ("asap7", "foo", [PAIR], {})])
    expected = [propose(tmp_path, key, *r) for r in rows]
    assert expected[:3] == ([PAIR, PAIR, ""] if gate == GATE else ["", "", PAIR] if gate else [PAIR]*3)
    # Test generated bytes only in isolated interpreters. The host uses data only.
    test = ('\nimport json, sys\nfor row in json.load(sys.stdin):\n    print(propose(*row))\n')
    python = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", (folder / "selector.py").read_text() + test],
                            input=json.dumps(rows), text=True, capture_output=True, check=True, timeout=5)
    assert python.stdout.splitlines() == expected
    if not shutil.which("tclsh"):
        pytest.skip("Tcl interpreter unavailable")
    lines = [(folder / "selector.tcl").read_text()]
    for platform, context, offers, features in rows:
        decoded = f"[encoding convertfrom utf-8 [binary decode hex {context.encode().hex()}]]"
        numbers = " ".join(f"{k} {v}" for k, v in features.items())
        lines.append(f"puts [r2g_rsi_propose {platform} {decoded} {{{' '.join(offers)}}} {{{numbers}}}]")
    if gate:
        for bad in ("true", "NaN", "-Inf", "Inf", "010", "1e900", "[exit 77]"):
            lines.append(f"puts [r2g_rsi_propose asap7 [encoding convertfrom utf-8 [binary decode hex {ctx.encode().hex()}]] {PAIR} [dict create endpoints {{{bad}}}]]")
            expected.append("")
    tcl = subprocess.run(["tclsh"], input="\n".join(lines) + "\n", text=True, capture_output=True,
                         check=True, timeout=5)
    assert not tcl.stderr and tcl.stdout.splitlines() == expected
    assert out == verify_candidate(tmp_path, key)
