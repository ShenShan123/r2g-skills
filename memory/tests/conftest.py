"""Live tests for the TEHM modules changed by the R2G memory redesign (2026-10-01).

The historical memory/tests tree was retired (f2a0882); these cover only current,
live code. Run: python3 -m pytest -q memory/tests
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

MEMORY = Path(__file__).resolve().parents[1]
if str(MEMORY) not in sys.path:
    sys.path.insert(0, str(MEMORY))


@pytest.fixture(autouse=True)
def _isolated_process_backend_lock():
    """Each unit test models a new process; do not unlock inside a test/run."""
    for name in ('factory', 'memory.factory'):
        if name in sys.modules: sys.modules[name].reset()
    yield
    for name in ('factory', 'memory.factory'):
        if name in sys.modules: sys.modules[name].reset()


@pytest.fixture(scope="session")
def historical_inputs():
    """Opt in only for tests that request authenticated retired inputs."""
    location = os.environ.get("TEHM_TEST_FIXTURES_DIR")
    if location is None:
        return None
    root = Path(location).resolve(strict=True)
    raw = (root / "manifest.json").read_bytes()
    # Bind the provenance record itself, not hashes supplied by an arbitrary directory.
    expected = "08df1117ac6bb95e6680a28afcaf58725bd228e32d1228fc02873125922c1af8"
    if hashlib.sha256(raw).hexdigest() != expected:
        pytest.fail("Unexpected historical fixture manifest")
    for rel, record in json.loads(raw)["files"].items():
        path = root / rel
        if path.resolve(strict=True) != path or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]:
            pytest.fail(f"Historical fixture identity mismatch: {rel}")
    return root


@pytest.fixture
def historical_construction(monkeypatch, historical_inputs):
    if historical_inputs is not None:
        import t2a_adapters as A
        import t2a_construct as C
        monkeypatch.setattr(A, "REFERENCES", historical_inputs / "external-methods")
        monkeypatch.setattr(C, "SOURCE", historical_inputs / "p1c-export/SOURCE-v1/source_export.jsonl")


@pytest.fixture
def historical_r6(historical_inputs):
    if historical_inputs is not None:
        return historical_inputs / "t2-nb-memory-followup-20261020-r6"


@pytest.fixture
def historical_grt(historical_inputs, monkeypatch):
    """Redirect only the archived contract's input locations during offline tests.

    CT.validate still reads real bytes and checks the original contract hashes.
    The runner, the registered contract and its authorization never change.
    """
    if historical_inputs is None:
        return
    import t2_component_trials as CT
    root = historical_inputs / "grt"
    raw = (root / "inputs.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != "ee34b54bdf839bb6868826992b131a533b6a686bb8400cb86064c2870f22ca9f":
        pytest.fail("Historical GRT location manifest changed")
    files = {}
    for name, entry in json.loads(raw).items():
        path = root / entry["rel"]
        if not path.resolve(strict=True).is_relative_to(root):
            pytest.fail("GRT input outside its archive")
        files[name] = path
    monkeypatch.setattr(CT, "Path", lambda logical: files.get(str(logical), Path(logical)))
