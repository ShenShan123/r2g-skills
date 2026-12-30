import pytest
from r2g_agent import harness_io102 as io


LOG="""place_pins -hor_layers M4 -ver_layers M5
Using 2 tracks default min distance between IO pins.
[ERROR PPL-0024] Number of IO pins (8202) exceeds maximum number of available positions (2520). Increase the die perimeter from 248.00um to 787.39um.
"""
PINS="""#Edge: BOTTOM
place_pin -pin_name a -layer M5 -location {1 0.05} -force_to_die_boundary
place_pin -pin_name b -layer M7 -location {1 0.06} -force_to_die_boundary
#Edge: RIGHT
place_pin -pin_name c -layer M4 -location {61.95 1} -force_to_die_boundary
place_pin -pin_name d -layer M6 -location {61.90 2} -force_to_die_boundary
"""


def test_trigger():
    assert io.trigger(LOG,side=62)==dict(needed=8202,available=2520,side=62,ideal_ceiling=9036)


@pytest.mark.parametrize("text",[LOG*2,LOG.replace("8202","9300"),LOG.replace("2 tracks","3 tracks"),
                                 LOG.replace("M5","M7"),LOG.replace("248.00","290"),LOG.replace("8202","1")])
def test_reject(text):
    with pytest.raises(ValueError):
        io.trigger(text,side=62)


def test_unique_layer_assignments():
    r=io.verify_pins(PINS,dict(side=62,needed=4))
    assert r["total"]==4 and set(r["counts"].values())=={1}


@pytest.mark.parametrize("text",[PINS.replace("name b","name a"),PINS.replace("M7","M5"),
                                 PINS.replace("M4","M5"),PINS.replace("61.95","60.5"),
                                 PINS.replace("BOTTOM","TOP"),PINS.replace("M6","M8"),
                                 PINS+PINS,PINS.partition("#Edge: RIGHT")[0],PINS+"exec foo"])
def test_refuse(text):
    with pytest.raises(ValueError):
        io.verify_pins(text,dict(side=62,needed=4))


def test_fixed_command_not_tcl_evaluation():
    quoted=io.TRIAL.replace("{",'"').replace("}",'"')
    for command in [quoted,io.TRIAL,io.TRIAL.replace("{","").replace("}","")]:
        io.verify_command([command])
    for lines in [[],[quoted,quoted],[quoted+" -annealing"],[quoted+" "],
                  [quoted.replace("M7","M8")],[quoted.replace("M6","M6}")]]:
        with pytest.raises(ValueError):
            io.verify_command(lines)
