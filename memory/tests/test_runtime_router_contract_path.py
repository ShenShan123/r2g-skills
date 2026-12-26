"""A standalone memory caller must use the executor in its own checkout."""
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("preloaded", [False, True])
def test_composition_first_resolves_sibling_contract_only(tmp_path, preloaded):
    # Run from an unrelated cwd without any implicit knowledge/ import paths.
    memory = Path(__file__).resolve().parents[1]
    code = """
import sys
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
if sys.argv[2] == "True":
    sys.modules['candidate_contract'] = SimpleNamespace(
        recheck_from_evidence=lambda check: "other_worktree")
import runtime_router as router
import tehm.retrieval.compose as compose
import tehm.retrieval.vetoes as vetoes
compose.compositions = lambda *args: [
    dict(id="trial", reason="test", predicted_severity=0.1, dims=["UTIL"],
         edits={"CORE_UTILIZATION": "50"}, tested=True, components=[])]
vetoes.verified_outcomes = lambda conn: []
backend = SimpleNamespace(_open=lambda: (None, None))
paths = list(sys.path)
row, = router._composition_strategies(backend, "orfs_stage", {}, {}, None)
assert row["recheck"] == "route", row
assert router.recheck_for_rule("orfs_stage", "route") == ("route", None)
assert router.recheck_for_rule("unknown", "route")[0] is None
assert sys.path == paths
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", code, str(memory), str(preloaded)],
                   check=True, cwd=tmp_path)
