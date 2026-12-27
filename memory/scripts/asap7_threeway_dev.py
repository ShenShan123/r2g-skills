"""Frozen, stage-only comparison. Never a Table 2 launch.

Run prepare once, then run scratch and run agent on the same immutable plan.
Only 'run agent' may send paid, numeric-only repair requests. No retries.
"""
import concurrent.futures as cf
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback

import asap7_threeway_backend as E
from asap7_threeway import ARMS, POLICIES, LIMIT, public_choice, messages, decode, recommend, view
from asap7_sta_audit import save, sha, read, check
from t2_agent_dispatch import episode_budget, OnlineGateway
import r2g_memory_eval as H

R=E.root
BOUND=R/'registration.json'
H.SKILL=E.code/'r2g-skills/signoff-loop'
HOST='api.deepseek.com'


def validate():
    check(R.parent.name=='runs' and E.code==R/'code','use a separate frozen batch')
    snap=read(R/'snapshot.json')
    check(str(R)==snap['destination'] and all(sha(E.code/f)==h for f,h in snap['files'].items()),'runtime drift')
    check(H.LLM_ENDPOINT=='https://'+HOST+'/chat/completions' and H.LLM_API_MODEL=='deepseek-flash'
          and (H.SKILL/'scripts/flow/resource_ledger.py').is_file(),'provider or accounting drift')
    return sha(R/'snapshot.json')


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False).encode()).hexdigest()


def load_case(n):
    ctx=E.bound(n)
    reg=read(BOUND)
    check(sha(BOUND)==(R/'registration.sha256').read_text().strip() and
          reg['snapshot']==sha(R/'snapshot.json') and reg['contexts'][n]==digest(ctx),'stale context')
    for k,h in reg['budgets'].items():
        check(sha(R/k)==h,'budget changed')
    return ctx


def hint(ctx,history):
    b=ctx['binding']
    choice=E.propose(ctx['manifest'],ctx['probe'],ctx['baseline'],scratch=True,live_corner='SS',binding=b)
    return recommend(choice,ctx['manifest'],ctx['baseline'],b['input_sha256'],history)


def prepare():
    snap=validate()
    E.group_probes()
    for key in ['episodes','phase','locks','preview']:
        (R/key).mkdir()
    config={'phase/budget.json':dict(caps={},reserve={},halt_on_unknown_usage=True),
            'agent-budget.json':episode_budget()}
    for file,obj in config.items():
        save(R/file,obj)
    hashes={}
    for n in E.designs:
        ctx=E.bound(n)
        hashes[n]=digest(ctx)
        pub=public_choice(ctx['manifest'],ctx['public'])
        check(E.assess_verified(ctx['reference'],ctx['reference'],controls_matched=True)['reason']
              =='benefit_did_not_survive_routing','invalid preconditions')
        card=hint(ctx,[])
        for arm in ARMS:
            msg=messages(arm,ctx['manifest'],ctx['reference'],ctx['baseline'],pub,card,[])
            save(R/'preview'/f'{n}-{arm}.json',msg)
        print(n,'slew',ctx['reference']['metrics']['SS']['slew'],'public',pub,'hint',card)
    save(BOUND,dict(snapshot=snap,contexts=hashes,arms=ARMS,policies=POLICIES,
        budgets={k:sha(R/k) for k in config},model=H.LLM_API_MODEL,opportunities=3,
        endpoints='SS slew, SS/FF setup, hold, cap, route and no-load annotations. Full signoff UNKNOWN.',
        comparison='All start at same GRT. No admitted ASAP7 recipe. No write-back. Current diagnosis shared.',
        agent='Select public, custom or stop. TEHM suggestion only. All attempts charged. Up to 3 online.',
        scratch='Separate no-model experiment. Public catalogue first on native miss, TEHM gated engineering trial if available. One action per arm.',
        failure='Unverified stops stay UNKNOWN. Keep prior state on rejection. No automatic budget expansion.',
        physical_cost='One GRT job per attempted action. Share downstream only by equal post-GRT ODB and bound inputs. Attribute stand-alone and physical work separately.',
        paper_data=False,formal_launch_allowed=False,write_back=False))
    (R/'registration.sha256').write_text(sha(BOUND)+'\n')
    for path in [BOUND,R/'registration.sha256',*[R/k for k in config]]:
        path.chmod(0o400)


def gateway(folder):
    os.environ.update(R2G_PHASE_LEDGER=str(R/'phase/resource_ledger.jsonl'),
        R2G_PHASE_BUDGET_FILE=str(R/'phase/budget.json'),R2G_BUDGET_FILE=str(R/'agent-budget.json'),
        R2G_LEDGER_PATH=str(folder/'reports/resource_ledger.jsonl'),R2G_REQUIRE_LLM_BUDGET='1',
        no_proxy=HOST,NO_PROXY=HOST)
    return OnlineGateway(H,folder,H.llm_key(Path.home()/'.llm_env'))


def post(ctx,folder):
    """No sharing of a model response, control decision, feedback or prior trial."""
    h=sha(folder/'trial.odb')
    key=digest([h,ctx['inputs'],sha(R/'snapshot.json')])
    tag=R/'locks'/key
    with tag.with_suffix('.lock').open('a') as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        pointer=tag.with_suffix('.json')
        if pointer.exists():
            rec=read(pointer)
            source=R/rec['source']
            check(source.resolve().is_relative_to(R/'episodes') and sha(source/'trial.odb')==h
                  and sha(source/'measured.json')==rec['proof']
                  and sha(source/'constraint.sdc')==sha(folder/'constraint.sdc'),'cache mismatch')
            obj=read(source/'measured.json')
            check(all(sha(source/k)==v for k,v in obj['observation']['routing']['sha'].items()),
                  'cached physical state changed')
            for label in ['route','SS','FF','loads']:
                receipt=read(source/(label+'.receipt.json'))
                check(receipt['inputs_verified'] and receipt['rc']==0 and
                      sha(source/(label+'.log'))==receipt['log_sha256'] and
                      sha(source/(label+'.tcl'))==receipt['script_sha256'],'changed receipt')
            save(folder/'paired-verification.json',rec)
            return obj['assessment'],obj['observation'],rec['source']
        decision,obs=E.finish(ctx,folder)
        rec=dict(source=str(folder.relative_to(R)),proof=sha(folder/'measured.json'),odb=h,key=key)
        save(pointer,rec)
        return decision,obs,rec['source']


def evaluate(ctx,folder,arm,mode,events):
    online=mode=='agent'
    g=gateway(folder) if online else None
    ref=ctx['reference']
    state=ctx['binding']['input_sha256']
    public=public_choice(ctx['manifest'],ctx['public'])
    manifest=ctx['manifest']
    before=ctx['baseline']
    accepted=None
    history=[]
    for idx in range(1,(LIMIT if online else 1)+1):
        card=hint(ctx,events) if arm=='TEHM' else None
        entry=dict(sequence=idx,state=state,corner='SS',before=view(before),
                   recipe_hit=False,offer=card,authority='isolated trial only')
        events.append(entry)
        if online:
            msg=messages(arm,manifest,ref,before,public,card,history)
            if idx==1:
                check(msg==read(R/'preview'/f'{manifest["task"]}-{arm}.json'),'request differed from plan')
            reply,usage=g.call(msg,folder/'reports'/f'turn-{idx}',purpose='repair',
                               candidate_generating=True,sampling_override=dict(temperature=0,max_tokens=800))
            entry['usage']=usage
            check(usage.get('repair_turn_id') and g.remaining()==LIMIT-idx,'allowance mismatch')
            try:
                action=decode(reply,manifest,public)
            except (ValueError,TypeError):
                entry['outcome']='invalid_response'
                history.append({'outcome':'invalid_response'})
                continue
            if action is None:
                entry['outcome']='model_stop'
                break
        else:
            action=card['suggest'] if card else public
        entry.update(action=action,from_public=action==public,agrees_with_card=bool(card and card['suggest']==action))
        if any(e.get('action')==action and 'after' in e for e in events[:-1]):
            entry['outcome']='repeated_exact_action_not_launched'
            history.append(dict(outcome=entry['outcome'],action=action))
            continue
        out=folder/f'trial-{idx}'
        result=E.grt(ctx,action,out)
        entry.update(after=result['after'],area_ok=result['area_ok'],progress=result['follow'])
        outcome=result['follow']['reason']
        if result['follow']['next_step']=='verify_route_rcx_both_views':
            dec,obs,source=post(ctx,out)
            entry.update(verification=source,check=dec,measured=obs)
            check(dec['reason'] not in ('incomplete_extraction_or_coverage','interface_or_path_groups_changed',
                                       'unmatched_control'),'incomplete measurement')
            outcome=dec['reason']
            if dec['next_step']=='stop_slew_trials':
                accepted=obs
                entry.update(outcome=outcome,restored=False)
                break
        # Trial is isolated. No live configuration or route was changed.
        check(all(sha(Path(k))==v for k,v in ctx['inputs'].items()),'source drift')
        entry.update(outcome=outcome,restored=True)
        history.append(dict(action=action,trial_grt={k:entry['after'][k] for k in entry['before']},
                            result=outcome,restored_initial=True))
        if entry.get('measured'):
            history[-1]['trial_extracted']={c:{k:entry['measured']['metrics'][c][k] for k in entry['before']}
                                            for c in ['SS','FF']}
    final=accepted or ref
    return dict(status='SLEW_CLEARED' if accepted else 'RESIDUAL',strict='UNKNOWN',
                residual=final['metrics']['SS']['slew']/ref['metrics']['SS']['slew'],
                start=ref['metrics']['SS']['slew'],remaining=final['metrics']['SS']['slew'],
                area=final['routing']['rounded_area_um2'],original_area=ref['routing']['rounded_area_um2'])


def cell(mode,n,arm):
    folder=R/'episodes'/f'{mode}-{n}-{arm}'
    folder.mkdir()
    (folder/'reports').mkdir()
    events=[]
    row=dict(name=n,arm=arm,policy=mode,formal_launch_allowed=False,write_back=False,paper_data=False,
             strict='UNKNOWN',status='TECHNICAL',events=events)
    start=time.monotonic()
    try:
        ctx=load_case(n)
        row.update(input=digest(ctx),result=evaluate(ctx,folder,arm,mode,events))
        row['status']=row['result']['status']
    except Exception as exc:
        row['exception']=type(exc).__name__
        traceback.print_exc()
    finally:
        row['wall_s']=time.monotonic()-start
        save(folder/'result.json',row)
        print(folder.name,row['status'],flush=True)
    return int(row['status']=='TECHNICAL')


def run(mode):
    validate()
    E.group_probes()
    for n in E.designs:load_case(n)
    jobs=[(n,a) for n in E.designs for a in ARMS]
    check(not any((R/'episodes'/f'{mode}-{n}-{a}').exists() for n,a in jobs),'once only')
    def work(job):
        n,a=job
        with (R/f'{mode}-{n}-{a}.log').open('x') as f:
            rc=subprocess.run([sys.executable,'-B',__file__,'_cell',mode,n,a],
                              stdout=f,stderr=subprocess.STDOUT,cwd=R).returncode
        print(mode,n,a,rc,flush=True)
        return rc
    with cf.ThreadPoolExecutor(max_workers=9) as pool:
        check(not any(list(pool.map(work,jobs))),'review technical stops')


if __name__=='__main__':
    os.umask(0o077)
    cmd,*args=sys.argv[1:]
    if cmd=='prepare' and not args:
        prepare()
    elif cmd=='run' and len(args)==1 and args[0] in POLICIES:
        run(args[0])
    elif cmd=='_cell' and len(args)==3 and args[0] in POLICIES and args[1] in E.designs and args[2] in ARMS:
        sys.exit(cell(*args))
    else:
        raise SystemExit('prepare | run {scratch,agent}')
