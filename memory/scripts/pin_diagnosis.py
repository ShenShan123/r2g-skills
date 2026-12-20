"""Localize SKY130HD m3.2 markers. Unknown geometry never becomes a pin claim."""
import math
import re
from xml.etree import ElementTree as ET

# Full-deck revision with met3.space(0.30.um). Other decks need independent validation.
DECK = '029722ea1fc2cf8c48f09fc670c0b72efb295f799c4eb236b7e9767930ecf772'
POINT = r'\( (-?\d+) (-?\d+) \)'


def inside(rect, point):
    x, y, u, v = rect
    return x-.01 <= point[0] <= u+.01 and y-.01 <= point[1] <= v+.01


def conflicts(text):
    if 'UNITS DISTANCE MICRONS 1000 ;' not in text:
        return
    die = re.search('DIEAREA '+POINT+' '+POINT+' ;', text)
    if not die:
        return
    left, _, right, _ = map(int, die.groups())
    pins = []
    for line in text.partition('\nPINS ')[2].partition('END PINS')[0].split(' ;'):
        if '+ USE SIGNAL' not in line:
            continue
        if '+ FIXED' in line:
            return
        if '+ LAYER met3 ' not in line:
            continue
        m = re.search(r'- (\S+) \+ NET .*?\+ LAYER met3 '+POINT+' '+POINT+
                      r'\s+\+ PLACED '+POINT+' N$', line, re.S)
        if not m or line.count('+ LAYER') != 1:
            return
        a,b,c,d,x,y = map(int,m.groups()[1:])
        if (a,b,c,d) != (-400,-150,400,150) or (x+a != left and x+c != right):
            return
        pins.append((m[1], (x+a,y+b,x+c,y+d)))
    power = text.partition('\nSPECIALNETS ')[2].partition('END SPECIALNETS')[0]
    for net in power.split(' ;'):
        supply = re.search(r'\s- (\S+) .*?\+ USE (?:POWER|GROUND)',net)
        if not supply:
            continue
        for row in re.findall(r'met3 (\d+) \+ SHAPE DRCFILL '+POINT+' '+POINT, net):
            w,a,b,c,d = map(int,row)
            if b!=d or w<=0:
                continue
            a,c = sorted((a,c))
            b,d = b-w/2,d+w/2
            for name,(x,y,u,v) in pins:
                gap = math.hypot(max(a-u,x-c,0),max(b-v,y-d,0))
                if 0 < gap < 300:
                    yield name,supply[1],(x,y,u,v),(a,b,c,d),gap


def diagnose(read, observed, proof):
    count = observed.get('drc_counts',{}).get('m3.2',0)
    if not count or proof['hashes'].get('drc_deck') != DECK:
        return
    try:
        root = ET.fromstring(read('drc/6_drc.lyrdb'))
    except ET.ParseError:
        return
    edges = [it.findtext('values/value','') for it in root.iter('item')
             if it.findtext('category','').strip("'") == 'm3.2']
    if len(edges) != count:
        return
    risks = list(conflicts(read('results/6_final.def')))
    matched = set()
    for edge in edges:
        if not edge.startswith('edge-pair:'):
            return
        pts = [(float(x)*1000,float(y)*1000) for x,y in
               re.findall(r'(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)',edge)]
        if len(pts)!=4:
            return
        hits = [r for r in risks if any(all(inside(r[2],p) for p in a) and
                all(inside(r[3],p) for p in b) for a,b in
                ((pts[:2],pts[2:]),(pts[2:],pts[:2])))]
        if len(hits)!=1:
            return
        matched.add(hits[0])
    # Coordinates, signal and supply identities stay in the audit, off the prompt.
    proof['pin_pairs'] = [dict(pin=p,supply=s,signal_box_dbu=list(a),power_box_dbu=list(b),
                               gap_um=round(d/1000,5)) for p,s,a,b,d in sorted(matched)]
    return dict(rule='m3.2',cause='met3 boundary pin vs supply DRCFILL',
                markers=count,pairs=len(matched),min_gap_um=round(min(r[-1] for r in matched)/1000,5),
                required_um=.30)
