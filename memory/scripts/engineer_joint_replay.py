"""Read-only DEV menu and delegation replay on a restored, measured state.

Uses the real card selector with a lightweight host. No native memory or live
model is simulated. The grant is counterfactual, never a real authorization.
"""
import argparse
from pathlib import Path
from types import SimpleNamespace

from engineer_component_dev import read, require, digest, read_transition
from effective_actions import ExecutionBook
from portfolio_card import GoalDelegation, PortfolioCard, VERSION, CROSS_GOAL
from repair_context import capture
import t2_tehm_effective_state as effective


def replay(root, design, turn, *, cross=False):
    require(turn>=1 and (not cross or turn>=3),'Invalid replay window')
    reg=read(root/'registration.json')
    require(digest(root/'registration.json')==(root/'registration.sha256').read_text().strip(),'Registration drift')
    effective.REGISTRY=Path(reg['history'])/'effective-defaults.json'
    require(design in {j['id'] for j in reg['jobs']},'Unregistered design')
    path=root/'receipts'/(design+'--SHORT_CARD.json')
    d=read(path)
    p=Path(d['project'])
    require(p==root/'episodes'/path.stem and d['accounting']['passed']
            and digest(Path(d['ledger']))==d['ledger_sha256'],'Source drift')
    snap=p/'reports/t2a-rollback'/f'turn-{turn}'
    t=d['final']
    live,proof=read_transition(p,t,verify_drc=True)
    old,before=read_transition(p,None,snapshot=snap,verify_drc=True)
    require(live['status']==old['status']=='MEASURED_SIGNOFF'
            and proof['config_sha256']==before['config_sha256']
            and dict(live,run=old['run'])==old,'Restored state mismatch')
    layout=[digest(p/'backend'/o['run']/'results/6_final.def') for o in (old,live)]
    require(layout[0]==layout[1],'Layout mismatch')
    ctx=capture(p,t)
    base=SimpleNamespace(project=p,env={'R2G_TASK_MANIFEST':str(p/'manifest.json')},
            repair_context=ctx,experience_disabled=False,procedure_route_blocked=lambda:False,
            last_native_decision=None)
    events=[]
    m=PortfolioCard.__new__(PortfolioCard)
    b=GoalDelegation(m)
    vars(m).update(base=base,manifest=read(p/'manifest.json'),last=t,adder_evidence=reg['evidence'],
        reference_attempted=set(),engineering_delegation=b,area_trials=[],kept_steps={},retained_runs=set(),
        selection=None,declined=set(),advice_shown=set(),reference_friction={},state_warnings=[],
        execution_book=ExecutionBook(p,base.env),
        event=lambda kind,data:events.append(dict(kind=kind,data=data)))
    m.execution_book.bind(ctx)
    if cross:
        decision,trial=d['agent_run']['decisions'][turn-3:turn-1]
        require(decision['sequence']==turn-2 and trial['sequence']==turn-1
                and trial['delegated_by']==decision['sequence'],'Not a delegated pair')
        m.area_trials=[trial['execution']]
        parent=decision['execution']
        m.kept_steps[parent['attempt_observation']['run']]=parent
        b.observe_online(dict(decision,local_goal=CROSS_GOAL),2,None)
        require(b.pending==2 and b.goal=='setup_progress','No setup grant')
        b.pending-=1
        b.charge(trial['sequence'],'delegated_local')
        b.advance(dict(trial))
        require(b.pending==1 and b.goal=='area_recovery','No area transition')
        offer=b.prepare(p,t,ctx,turn)
        require(offer and b.used==2 and b.pending==0,'No remaining grant or candidate')
        require(m.rebound_option()==offer['card'],'Cannot rebind delegated edit')
    else:
        m.next_option(record=True)
    obs={'available_repair_actions':[]}
    require(m.menu,'No menu')
    size=len(m.present_menu(obs))
    for offer in m.offers.values():
        m.offer=offer
        require(m.rebound_option()==offer['card'],'Changed menu binding')
    first=next(iter(m.offers.values()))
    # Independent refusal check, without the preceding synthetic consumption.
    b.goal=b.parent=None
    m.declined.add(first['state_key'])
    alternative=m.next_option()
    require(not alternative or m.bind_offer(alternative)['identity']!=first['identity'],'Refusal ignored')
    return dict(policy=VERSION,design=design,receipt_sha256=digest(path),snapshot=old['run'],
                restored=live['run'],def_sha256=layout[0],config_sha256=proof['config_sha256'],
                scope='restored-state selector only',hypothetical_grant=CROSS_GOAL if cross else None,
                cards=obs['available_repair_actions'],serialized_bytes=size,bindings_checked=True,
                after_refusal=alternative and alternative['id'],events=events,
                extra_requests=0,extra_flows=0,write_back=False,paper_data=False)


if __name__=='__main__':
    import json
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root',type=Path)
    cli.add_argument('design')
    cli.add_argument('turn',type=int)
    cli.add_argument('--cross',action='store_true')
    arg=cli.parse_args()
    print(json.dumps(replay(arg.root.resolve(),arg.design,arg.turn,cross=arg.cross),indent=2,allow_nan=False))
