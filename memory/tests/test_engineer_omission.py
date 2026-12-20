import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from experience_audit import Round, current, watch, summarize
from engineer_portfolio_review import omission_table


def card(name, value):
    return dict(id=name,authority='optional_reference',proposed_operation=dict(
        arguments=dict(rerun_from='synth',set=dict(X=value))))


def executed(**changes):
    x=dict(flow_launched=True,flow_rc=0,status='RETAINED',rolled_back=False,
           rerun_from='synth',effective_delta=dict(X=2),
           verdict=dict(accepted=True,judged_run='b'),
           attempt_observation=dict(status='MEASURED_SIGNOFF',run='b'))
    return dict(x,**changes)


def offer():
    step=Round(1,'a')
    a,b=card('a',1),card('b',2)
    step.inventory([a,b],[a],set(),set())
    step.inventory([a,b],[],set(),set())
    step.offer(a,'first')
    step.offer(b,'second')
    step.consumed=True
    return step


def receipt(*rows):
    return dict(status='ACCEPTED',agent_run=dict(decisions=list(rows)),
                final=dict(accepted=True,judged_run='b'),
                final_observation=dict(status='MEASURED_SIGNOFF',run='b'))


def test_local_rebind_veto_and_public_tools():
    s=Round(1,'a')
    winner=dict(id='a',source='tehm_rule',config_edits=dict(X=2),rerun_from='synth')
    plan=dict(strategies=[winner, dict(winner,id='b'),dict(winner,source='catalogue',id='c')],
              tehm_v2=dict(decisions=[dict(memory=True,id='d',decision='rejected',mechanism='typed_match')]))
    for _ in range(2):
        s.native_plan(plan)
    s.native_result(dict(reason='replicated_verified_procedure_trial',candidate=winner,
                         examined=[dict(id='b',reason='insufficient_support')]))
    obs=s.outcome(dict(native_memory=winner,execution=executed()))
    assert obs['filters']==dict(typed_match=1,insufficient_support=1)
    c=obs['counts']
    assert c['retrieved']==3 and c['local_eligible']==c['executed']==c['improved']==1
    assert c['shown']==c['reference_candidates']==0


def test_tail_inspection_never_changes_the_winner_or_rechecks_prefix(monkeypatch):
    import t2_tehm_flexible_policy as policy
    import repair_context, t2a_envelope
    calls=[]
    def check(d,inputs,*,inspect_only):
        assert inspect_only
        calls.append(d['candidate']['id'])
        return 'risk' if calls[-1]=='bad' else None
    monkeypatch.setattr(policy,'choose',lambda **kw:dict(candidate=kw['plan']['strategies'][0]))
    monkeypatch.setattr(repair_context,'local_block',lambda *a:None)
    monkeypatch.setattr(t2a_envelope,'check_config',lambda *a,**kw:dict(ok=True))
    m=SimpleNamespace(base=SimpleNamespace(blocked_families=set(),repair_context={},project='p',env={}),
                      manifest={},local_deferral=check)
    options=[dict(id=i,source='tehm_rule',config_edits=dict(X=i)) for i in ('prefix','top','bad','ok')]
    s=Round(1,'a')
    s.remaining_local(m,dict(plan={},cfg={}),options,'top')
    assert calls==['bad','ok']
    event=s.outcome()
    assert event['counts']['local_eligible']==1
    assert event['filters']==dict(risk=1,lower_native_priority=1)


def test_one_model_tool_against_two_slots_and_only_same_run_final():
    row=dict(sequence=1,status='RETAINED',decision=dict(arguments=dict(tool_id='second')),
             execution=executed())
    event=dict(type='experience_omission',**offer().outcome(row))
    c=event['counts']
    assert c['retrieved']==c['shown']==2 and c['executed']==c['not_selected']==1
    assert c['local_eligible']==0
    r=receipt(row)
    summary=summarize([event],r)
    assert summary['complete'] and summary['counts']['final_accepted']==1
    assert '|X|1|2|0|2|' in '\n'.join(omission_table({'X':{'新 TEHM':dict(experience_omission=summary)}}))
    r['final_observation']['run']='other'
    assert summarize([event],r)['counts']['final_accepted']=='UNKNOWN'
    r['final']['judged_run']='other'
    assert summarize([event],r)['counts']['final_accepted']==0
    assert not summarize([event,event],r)['complete']
    assert summarize([],r) is None


@pytest.mark.parametrize('change,executions',[
    (dict(flow_launched=False),0),(dict(rolled_back=True),1),
    (dict(flow_rc=75),1),(dict(attempt_observation={}),1),
    (dict(attempt_observation=dict(run='b',status='MEASURED_SIGNOFF',area_violations=['area'])),1)])
def test_no_improvement_for_failed_unbound_or_rolled_back(change,executions):
    e=offer().outcome(dict(decision=dict(arguments=dict(tool_id='first',overrides=dict(X=2))),
                           execution=executed(**change)))
    assert e['counts']['executed']==executions
    assert e['counts']['improved']==0
    if executions:
        assert e['candidates'][0]['relation']=='adapted'


def test_independent_same_edit_and_explicit_decline():
    e=offer().outcome(dict(declined_tool_id='first',decision=dict(arguments=dict(set=dict(X=2))),
                           execution=executed()))
    c=e['counts']
    assert c['declined']==c['matching_edit_only']==1
    assert c['not_selected']==c['executed']==c['improved']==0


def test_delegation_no_repeated_display_and_bound_partial_only():
    for post in ('b','other'):
        s=offer()
        s.consumed=False
        x=executed(verdict=dict(accepted=False,judged_run='b'),
                   partial_continuation=dict(pre_run='a',post_run=post,retained=True,drc_advanced=True))
        e=s.outcome(dict(delegated_by=1,decision=dict(arguments=dict(tool_id='second')),execution=x))
        c=e['counts']
        assert c['shown']==c['step_accepted']==0 and c['executed']==1
        assert c['improved']==int(post=='b')


def test_history_coverage_with_no_authority():
    s=Round(1,'a')
    u=dict(unit_id='u',shared_label=dict(signature='setup',admitted=True),source_eligible=True)
    s.signature_support(dict(plan=dict(tehm_v2=dict(state=dict(signature='setup'))),
                             units=[u,u,dict(u,unit_id='v',source_eligible=False)]))
    assert s.history==dict(signature='setup',matching_units=1,admitted=1,whole_task_witnesses=0)
    assert s.outcome()['counts']['local_eligible']==0


def test_interruption_and_post_quota_scan_are_separate():
    events=[]
    with pytest.raises(RuntimeError,match='disconnected'):
        with watch(lambda t,d:events.append(dict(type=t,**d))) as audit:
            audit.begin(1,{})
            audit.abort_scan()
            audit.begin(1,{})
            raise RuntimeError('disconnected')
    assert current() is None
    s=summarize(events,dict(status='TECHNICAL_STOP'))
    assert len(s['rounds'])==1 and s['counts']['uncertain_execution']==1
    assert not s['complete'] and s['counts']['final_accepted']=='UNKNOWN'


def test_runtime_writes_once_per_rejected_turn_without_changing_request(tmp_path,monkeypatch):
    from test_t2_agent_runtime import fake_runtime,R
    h,env,calls,events=fake_runtime(tmp_path,monkeypatch,['{}'])
    mem=SimpleNamespace(portfolio_policy='portfolio-v8',agent_context=lambda *a:'',
                        consume=lambda *a:None)
    result=R.run(h,tmp_path,'TM0',env,'unused',dict(accepted=False),lambda p:None,mem)
    rows=[v for k,v in events if k=='experience_omission']
    assert len(rows)==len(result['decisions'])==len(calls)==3
    assert [r['sequence'] for r in rows]==[1,2,3]
    assert all(r['status']=='REJECTED_DECISION' for r in rows)
    assert 'tehm-omissions' not in json.dumps(calls)


def test_ledger_roundtrip_and_missing_receipt_event(tmp_path,monkeypatch):
    import subprocess
    from experience_audit import VERSION
    script=Path(__file__).resolve().parents[2]/'r2g-skills/signoff-loop/scripts/flow/resource_ledger.py'
    monkeypatch.delenv('R2G_LEDGER_PATH',raising=False)
    monkeypatch.delenv('R2G_BUDGET_FILE',raising=False)
    row=dict(sequence=1,status='RETAINED',decision=dict(arguments=dict(tool_id='second')),
             execution=executed())
    r=receipt(row)
    r['agent_run']['experience_audit']=VERSION
    assert summarize([],r)['reason']=='missing_decision_events'
    subprocess.run([sys.executable,'-B',str(script),'event',str(tmp_path),'--type','experience_omission',
                    '--json',json.dumps(offer().outcome(row))],check=True)
    event=json.loads((tmp_path/'reports/resource_ledger.jsonl').read_bytes())
    assert summarize([event],r)['counts']['final_accepted']==1


def test_menu_rebinding_is_not_a_second_retrieval_or_rejection():
    import short_card
    s=SimpleNamespace(declined={'same'},reference_friction={},presentation_key=lambda key:'same')
    with watch(lambda *args:None) as audit:
        audit.begin(1,{})
        a=card('one',1)
        current().inventory([a],[],set(),set())
        current().offer(a,'first')
        assert not list(short_card.ShortCard.presentations(s,[a]))
        assert current().outcome()['filters']=={}
        current().collecting=True
        assert not list(short_card.ShortCard.presentations(s,[a]))
        assert current().outcome()['filters']=={'previously_declined':1}


def test_runtime_local_success_bound_to_final_signoff_without_online_call(tmp_path,monkeypatch):
    from test_t2_agent_runtime import fake_runtime,R
    h,env,calls,events=fake_runtime(tmp_path,monkeypatch,[])
    winner=dict(id='local',source='tehm_rule',config_edits=dict(X=2),rerun_from='synth')
    def choose():
        current().native_plan(dict(strategies=[winner]))
        current().native_result(dict(reason='replicated_verified_procedure_trial',candidate=winner))
        return winner
    mem=SimpleNamespace(portfolio_policy='portfolio-v8',native_action=choose,
                        native_outcome=lambda *a:None,apply_native=lambda a:a)
    monkeypatch.setattr(R,'execute_candidate',lambda *a,**kw:executed())
    result=R.run(h,tmp_path,'TM0',env,'unused',dict(accepted=False,judged_run='a'),lambda p:None,mem)
    r=receipt(*result['decisions'])
    counts=summarize([dict(v,type=k) for k,v in events],r)['counts']
    assert not calls
    assert counts['executed']==counts['improved']==counts['final_accepted']==1


def test_later_independent_win_does_not_convert_earlier_partial_to_final():
    s=offer()
    row=dict(sequence=1,status='RETAINED',decision=dict(arguments=dict(tool_id='second')),
             execution=executed(verdict=dict(accepted=False,judged_run='b'),
                partial_continuation=dict(pre_run='a',post_run='b',retained=True,setup_advanced=True)))
    last=dict(sequence=2,status='RETAINED',execution=executed())
    events=[dict(type='experience_omission',**e) for e in [s.outcome(row),Round(2,'b').outcome(last)]]
    totals=summarize(events,receipt(row,last))['counts']
    assert totals['improved']==1 and totals['final_accepted']==0
