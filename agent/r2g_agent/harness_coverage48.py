"""Development-only, bounded acquisition of labels from unseen symptoms."""
from . import harness_entry48 as model
from .rsi_evidence import check


def nominate(tickets,history,*,training):
    """Only use paid receipts and visible initial tickets. No extra slots or authority."""
    check(type(training) is bool,'explicit phase required')
    cards=[model.predict(x,history,'calibrated') for x in tickets]
    order=model.choose(cards,slots=len(cards))
    if not training or len(order)<2:
        return order[:2]
    symptom={x['case']:x['symptom'] for x in tickets}
    represented={a['input']['symptom'] for a in history}
    represented.add(symptom[order[0]])
    alternative=next((k for k in order[1:] if symptom[k] not in represented),order[1])
    return [order[0],alternative]
