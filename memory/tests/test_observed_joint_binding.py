"""Evidence-preserving parameter reuse; synthetic tests do not become history."""
from pathlib import Path
from types import SimpleNamespace
import sys
import pytest

CODE=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(CODE/'memory'),str(CODE/'memory/scripts'),str(CODE/'memory/tests')]
from contracts import RepairContext
from tehm.activation.instantiate import instantiate_rewrite
from test_memory_harm_fixes import _store
import tehm_backend as B

NEW='observed-joint-v1'

def action(witnesses, *, cfg=None, knobs=('X',), policy=NEW):
    before={'knobs':','.join(knobs)}
    after={f'rewrite.knob.{k}.abs':f'$H{i}' for i,k in enumerate(knobs)}
    after.update({'execution.recheck':'route','execution.rerun_from':'floorplan'})
    flattened={h:[w[h] for w in witnesses if h in w] for h in {h for w in witnesses for h in w}}
    r={'before_pattern':before,'after_pattern':after,'hole_witnesses':flattened,
       'joint_hole_witnesses':witnesses,'witness_binding_policy':policy}
    return instantiate_rewrite(r,SimpleNamespace(substitutions={}),RepairContext(cfg=cfg or {'X':'20'}))['payload']

def test_never_interpolates_an_unobserved_numeric_value():
    p=action([{'$H0':17},{'$H0':14}])
    assert float(p['config_edits']['X']) in (17,14)
    assert p['witness_binding']['version']==NEW

def test_legacy_policy_and_metadata_are_unchanged():
    p=action([{'$H0':17},{'$H0':14}],policy='legacy-median-v1')
    assert p['config_edits']=={'X':'15.5'} and 'witness_binding' not in p

def test_complete_joint_action_not_independent_knob_medians():
    ws=[{'$H0':10,'$H1':3},{'$H0':12,'$H1':1},{'$H0':14,'$H1':2}]
    p=action(ws,cfg={'X':'20','Y':'4'},knobs=('X','Y'))
    assert tuple(map(float,[p['config_edits']['X'],p['config_edits']['Y']])) in [(10,3),(12,1),(14,2)]

def test_replicated_whole_action_is_preferred_over_an_unobserved_median():
    p=action([{'$H0':17},{'$H0':14},{'$H0':14}])
    assert float(p['config_edits']['X'])==14

def test_capture_order_does_not_change_binding():
    ws=[{'$H0':17},{'$H0':14},{'$H0':16}]
    assert action(ws)==action(list(reversed(ws)))

def test_no_partial_or_cross_record_completion():
    p=action([{'$H0':17},{'$H1':1}],cfg={'X':'20','Y':'3'},knobs=('X','Y'))
    assert p['config_edits']=={} and p['unresolved_knobs']==['X','Y']

def test_opposite_numeric_directions_stay_unresolved():
    p=action([{'$H0':17},{'$H0':23}])
    assert p['config_edits']=={} and p['unresolved_knobs']==['X']

@pytest.mark.parametrize('v',[float('nan'),float('inf'),True])
def test_nonfinite_and_boolean_values_are_not_numeric_witnesses(v):
    p=action([{'$H0':v}])
    assert not p['config_edits']

def test_empty_witnesses_do_not_fall_back_to_median():
    p=action([])
    assert not p['config_edits'] and p['unresolved_knobs']==['X']

def test_only_admitted_own_positive_attempts_supply_joint_substitutions():
    c=_store({'ok':'PASS','bad':'REGRESSION'}, {'r':[{'ok':{'$H0':17,'$H1':3},'bad':{'$H0':1,'$H1':9}}]})
    assert B._joint_hole_witnesses(c,'r')==[{'$H0':17,'$H1':3}]

def test_same_situation_filter_is_preserved():
    c=_store({'a':'PASS','b':'PASS'}, {'r':[{'a':{'$H0':'route','$H1':17},'b':{'$H0':'place','$H1':14}}]})
    assert B._joint_hole_witnesses(c,'r',{'$H0':'route'})==[{'$H0':'route','$H1':17}]

def test_backend_policy_is_explicit_opt_in(monkeypatch):
    monkeypatch.delenv('TEHM_WITNESS_BINDING_POLICY',raising=False)
    assert B.TehmMemoryBackend().witness_binding_policy=='legacy-median-v1'
    monkeypatch.setenv('TEHM_WITNESS_BINDING_POLICY',NEW)
    assert B.TehmMemoryBackend().witness_binding_policy==NEW
    monkeypatch.setenv('TEHM_WITNESS_BINDING_POLICY','unknown-policy')
    with pytest.raises(ValueError):B.TehmMemoryBackend()

def test_unknown_instantiation_policy_is_not_silently_accepted():
    with pytest.raises(ValueError):action([{'$H0':17}],policy='unknown-policy')

def test_concrete_rules_do_not_require_parameter_witnesses():
    r={'before_pattern':{'knobs':'X'},'after_pattern':{'rewrite.knob.X.abs':'17'},
       'witness_binding_policy':NEW}
    p=instantiate_rewrite(r,None,RepairContext(cfg={'X':'20'}))['payload']
    assert p['config_edits']=={'X':'17'} and 'unresolved_knobs' not in p

def test_bad_witness_is_not_silently_hidden_by_a_good_one():
    p=action([{'$H0':17},{'$H0':float('nan')}])
    assert not p['config_edits'] and p['witness_binding']['reason']=='invalid_witness_parameter'

def test_categorical_coordinates_stay_in_the_same_observed_tuple():
    ws=[{'$H0':17,'$H1':'metal4'},{'$H0':14,'$H1':'metal5'}]
    p=action(ws,cfg={'X':'20','LAYER':'metal4'},knobs=('X','LAYER'))
    assert (float(p['config_edits']['X']),p['config_edits']['LAYER']) in [(17,'metal4'),(14,'metal5')]

def test_unknown_current_value_does_not_authorise_a_default_precondition():
    p=action([{'$H0':17}],cfg={'OTHER':'1'})
    assert p['config_edits']=={'X':'17'}
    assert p['witness_binding']['independent_source_gate_required'] is True

def test_noop_witness_does_not_displace_an_observed_effectful_action():
    p=action([{'$H0':20},{'$H0':17}])
    assert p['config_edits']=={'X':'17'}
    assert p['witness_binding']['discarded_no_effect_rows']==1

def test_only_noop_witnesses_leave_the_action_unresolved():
    p=action([{'$H0':20}])
    assert not p['config_edits'] and p['unresolved_knobs']==['X']
