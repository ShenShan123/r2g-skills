"""Anonymous pre-intervention features for the R32 paired adviser."""
from __future__ import annotations
def features(t):
    x=t["item"]
    m=x["baseline_metrics"]
    return [x['synth_cells'],t['nets'],m['drc_violations'],m['setup_violating_endpoints'],
            round(m['period'],1),round(m['setup_wns'],2),*[round(t['stages'][s]['tns'],1) for s in ['place','cts','grt','finish']]]
def prompt(panel,feedback=None):
    text="""Choose whether to try speed-oriented ABC resynthesis on ASAP7 after the original area-oriented synthesis. Only return a JSON object with a single string key choices, one uppercase character S to try or K to skip per test row in order, no separators. Do not use any tools.
We will measure the early candidate against the area flow at the same floorplan stage. Success requires better setup TNS, no loss of negative setup WNS or hold TNS, unchanged die/core/constraints and <=5% increase in standard cell area. Save compute by skipping likely failures, but a missed improvement costs roughly three wasted attempts. Both outcomes occur. Each row describes only the original area flow. Values in ps. More negative slack is worse.
Features: cells,clock nets,DRCs,violating endpoints,period,final setup WNS,setup TNS at detailed placement,CTS,global route,finish.
"""
    if feedback is not None:
        if (set(feedback)!={i for i in range(len(panel)) if i%4<2}
                or not all(type(v) is bool for v in feedback.values())):
            raise ValueError("feedback outside discovery group")
        text+="Previous independent designs. Each row is followed by whether trying speed met the early criteria (Y/N).\n"
        text+="".join(str(features(panel[i]))+" "+("Y" if feedback[i] else "N")+"\n" for i in sorted(feedback))
    rows=[features(t) for i,t in enumerate(panel) if feedback is None or i%4>=2]
    return text+f"Test rows, return exactly {len(rows)} letters in choices.\n"+"\n".join(map(str,rows))+"\n"

def keyed(panel,feedback=None):
    raw=prompt(panel,feedback)
    front,tail=raw.split("Test rows, return exactly ")
    front=front.replace("Only return a JSON object with a single string key choices, one uppercase character S to try or K to skip per test row in order, no separators.",
          'Only return a flat JSON object mapping every test key to a single uppercase letter "S" to try or "K" to skip, e.g. {"r01":"S","r02":"K"}.')
    rows=tail.splitlines()[1:]
    return front+"Test rows. Include every key exactly once.\n"+"\n".join(f'r{i+1:02d} {r}' for i,r in enumerate(rows))+"\n"
