import hashlib
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import shared_toolchain as shared


def pins(root,tools):
    names=[root/'orfs/flow/Makefile',root/'orfs/flow/scripts/cts.tcl',
           root/'orfs/flow/platforms/asap7/config.mk',root/'episodes/case/rtl/top.v']
    names.extend(tools/'tehm-toolchain'/p for p in ('openroad-matched/bin/openroad',
                 'yosys/bin/yosys','yosys/bin/yosys-abc','sta/bin/sta','klayout/bin/klayout.bin'))
    for f in names:
        f.parent.mkdir(exist_ok=True,parents=True)
        f.write_text(f.name)
    return {str(f):hashlib.sha256(f.read_bytes()).hexdigest() for f in names}


def test_independent_of_design_and_run_dir_but_sensitive_to_tool_changes(tmp_path):
    first,second,tools=tmp_path/'a',tmp_path/'b',tmp_path/'tools'
    a,b=pins(first,tools),pins(second,tools)
    b[str(second/'episodes/case/rtl/top.v')]='a'*64
    b[str(tools/'OpenROAD-flow-scripts-clean/flow/designs/src/gcd/gcd.v')]='c'*64
    key=shared.identity(a,first,tools,'asap7',recheck=True)
    assert key==shared.identity(b,second,tools,'asap7',recheck=True)
    binary=tools/'tehm-toolchain/openroad-matched/bin/openroad'
    binary.write_text('patched')
    with pytest.raises(ValueError,match='drift'):
        shared.identity(a,first,tools,'asap7',recheck=True)
    b[str(binary)]=hashlib.sha256(binary.read_bytes()).hexdigest()
    changed=shared.identity(b,second,tools,'asap7',recheck=True)
    assert key!=changed
    assert not shared.matched(key,dict(toolchain_before=key,toolchain_after=changed))
    assert not shared.matched(None,{})
    del b[str(binary)]
    with pytest.raises(ValueError,match='Missing'):
        shared.identity(b,second,tools,'asap7')
