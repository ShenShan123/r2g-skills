"""Decision boundary for the ASAP7 slew-only DEV comparison.

No arm can edit SDC, RTL, the toolchain or a live signoff database. A
registered engineering playback and the native agent trial are separate.
"""
import json
import math
from asap7_slew_trial import KNOB, allowed_margins
from asap7_slew_render import render_action

CAP = 'R2G_ROUTE_CAP_MARGIN'
ARMS = ('R2G','RECIPE','TEHM')
POLICIES = ('agent','scratch')
LIMIT = 3


def valid_action(manifest, slew, cap):
    if type(slew) is not int or type(cap) is not int or slew not in allowed_margins(manifest):
        raise ValueError('Invalid slew action')
    rule = manifest['allowlist'][CAP]
    if (rule['type']!='enum' or CAP in manifest['initial_config']
            or CAP in manifest['immutable']['knobs'] or (cap and str(cap) not in rule['values'])):
        raise ValueError('Invalid capacitance action')
    return dict(slew=slew, cap=cap)


def patch(manifest, action, **platform):
    """Same allowlist and patch generator for catalogue, adjusted and local actions."""
    a=valid_action(manifest, **action)
    s=render_action(manifest,a['slew'],**platform)
    key='repair_design -verbose -slew_margin '+str(a['slew'])+'\n'
    if s.count(key)!=1:
        raise ValueError('Unexpected template')
    if not a['cap']:
        return s
    return s.replace(key,key.rstrip()+' -cap_margin '+str(a['cap'])+'\n')


def public_choice(manifest,native):
    tool,=native['public']
    edits=tool['set']
    if (not native['public_plan']['task_policy_gate_ok'] or tool['rerun_from']!='route'
            or tool['applicable_check']!='timing' or set(edits)!={KNOB,CAP} or tool['unset']):
        raise ValueError('Unbound public tool')
    return valid_action(manifest,int(edits[KNOB]),int(edits[CAP]))


def _unique(items):
    if len(dict(items))!=len(items):
        raise ValueError('duplicate argument')
    return dict(items)


def decode(content,manifest,public):
    x=json.loads(content,object_pairs_hook=_unique)
    if x=={'op':'stop'}:
        return None
    if x=={'op':'public'}:
        return valid_action(manifest,**public)
    if not isinstance(x,dict) or set(x)!={'op','slew','cap'} or x['op']!='repair':
        raise ValueError('invalid repair')
    return valid_action(manifest,x['slew'],x['cap'])


def view(row):
    return {k:row[k] for k in ['slew','cap','setup_ps','hold_ps']}


def messages(arm,manifest,reference,grt,public,hint,trace):
    """Numeric observations only, no design identifier, prior answers, source or file path."""
    facts={'task':'ASAP7 RVT, 80% util target, 5000ps clock',
           'DRT_extracted':{c:view(reference['metrics'][c]) for c in ['SS','FF']},
           'current_GRT_estimate_SS':view(grt),'public':public,
           'slew_options':allowed_margins(manifest),
           'cap_options':[0]+[int(v) for v in manifest['allowlist'][CAP]['values']],
           'previous_attempts':trace}
    if arm=='RECIPE':
        facts['recipe']='No remaining exact verified recipe. Select a tool from current evidence.'
    if arm=='TEHM' and hint is not None:
        facts['engineering_reference']=hint
    return [dict(role='system',content=(
        'You are the R2G repair agent. Resolve max-slew violations while preserving setup and hold '
        'slack >=0 ps, zero cap and route errors and low cell area. From a legal global route, all '
        'actions apply repair_design in SS, legalize, reroute and verify SS+FF. Slew and cap '
        'are margin percentages. 0 cap omits the cap override. Prefer the least costly sufficient '
        'action. Return one JSON object only: {"op":"public"} to use the shown public tool, '
        '{"op":"repair","slew":integer,"cap":integer} from options to adapt, or {"op":"stop"}. '
        'Do not repeat failed actions. A hint is optional.')),
        dict(role='user',content=json.dumps(facts,separators=(',',':'),allow_nan=False))]


def rerank(actions, receipts, *, state, baseline):
    """Rank bounded alternatives on a *restored* checkpoint. Evidence is local and non-authorizing.

    Successful moves on other states never override the decision gate. A failed
    composite is attributed to its own tuple. Keep distinct settings available.
    """
    def key(action):
        return (action['slew'],action['cap'])
    tried=set()
    risk=[]
    for row in receipts:
        if (row.get('state')!=state or row.get('restored') is not True
                or row.get('corner')!='SS' or row.get('before')!=baseline):
            continue
        after=row.get('after') or {}
        if not all(type(after.get(k)) in (int,float) and math.isfinite(after[k]) and
                   abs(after[k])<1e9 for k in ('slew','cap','setup_ps','hold_ps')):
            continue
        edit=key(row['action'])
        tried.add(edit)
        risk.append((edit, after['setup_ps']<0 or after['hold_ps']<0 or after['cap']>0
                     or row.get('area_ok') is False))
    def penalty(a):
        slew,cap=key(a)
        # Reconsider scope before strengthening a move with observed side effects.
        adverse=sum(bad and slew>=old[0] and cap>=old[1] for old,bad in risk)
        return adverse,slew+cap,cap
    return sorted((a for a in actions if key(a) not in tried),key=penalty)


def recommend(choice, manifest, grt, state, receipts):
    """This produces a suggestion. In agent mode explicit model selection is still required."""
    if choice.get('next_step')!='scratch_trial' or choice.get('automatic_execution') is not False:
        return None
    if choice.get('corner')!='SS' or not choice['trial_id'].startswith(state+'/SS/'):
        return None
    approved=allowed_margins(manifest)
    if choice['margin']!=min(approved):
        return None
    choices=rerank([valid_action(manifest,m,0) for m in approved],receipts,state=state,baseline=view(grt))
    if not choices:
        return None
    for event in receipts:
        if (event.get('state')==state and event.get('before')==view(grt)
                and event.get('corner')=='SS' and event.get('restored') is True
                and (event.get('action') or {}).get('cap')==0
                and event['action'].get('slew',100)<=choices[0]['slew']
                and (event.get('area_ok') is False or
                     (event.get('after') or {}).get('hold_ps',0)<0 or
                     (event.get('after') or {}).get('setup_ps',0)<0 or
                     (event.get('after') or {}).get('cap',0)>0)):
            # Do not recommend escalating a setting with observed side effects.
            # No model action is forbidden.
            return None
    return dict(suggest=choices[0],driver_load_nets=choice['drivers'],
                reason='Slew reproduced in SS. Check buffer area and FF hold after routing.',
                status='engineering_trial_only')
