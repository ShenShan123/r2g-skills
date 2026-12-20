from pathlib import Path
import importlib.util
import pytest
import subprocess


ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("freeze_runtime", ROOT/"tools/freeze_runtime.py")
freeze=importlib.util.module_from_spec(spec)
spec.loader.exec_module(freeze)


def test_gate_dependency(tmp_path):
    freeze.check_signoff(ROOT)
    with pytest.raises(ValueError,match='signoff_gate'):
        freeze.check_signoff(tmp_path)


def test_missing_gate_is_a_technical_stop(tmp_path):
    shell=Path("r2g-skills/signoff-loop/scripts/flow/run_strict_signoff.sh")
    target=tmp_path/shell
    target.parent.mkdir(parents=True)
    target.write_bytes((ROOT/shell).read_bytes())
    p=subprocess.run(['bash',target,tmp_path],capture_output=True,text=True)
    assert p.returncode==76 and 'missing strict gate' in p.stderr
    assert not (tmp_path/'reports').exists()
