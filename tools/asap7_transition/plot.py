"""Diagnostic table of maximum signed safety excess in percentage points."""
from extract import csvread, HERE
from html import escape


def run():
    rows=[r for r in csvread(HERE/'envelope.csv') if r['regression']=='1' and r['view']=='all']
    fig=['<svg xmlns="http://www.w3.org/2000/svg" width="950" height="630" viewBox="0 0 950 630">',
         '<title>ASAP7 S 首步回归的实测与留源预测</title>',
         '<rect width="950" height="630" fill="#ffffff"/>',
         '<g font-family="Noto Sans CJK SC,Microsoft YaHei,sans-serif" fill="#183041">']
    def txt(x,y,s,size=15,color='#183041',anchor='start'):
        fig.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" text-anchor="{anchor}">{escape(s)}</text>')
    def line(x,y,a,b,color,w=1):
        fig.append(f'<line x1="{x}" y1="{y}" x2="{a}" y2="{b}" stroke="{color}" stroke-width="{w}"/>')
    def pt(a,b,c):
        fig.append(f'<circle cx="{a}" cy="{b}" r="5" fill="{c}"/>')
    def x(q):
        return 386+q*5.8
    txt(24,35,'首步 S 的 11 次回归中，点预测错判了 5 次',22)
    txt(24,63,'离补偿边界的距离（百分点）　正值表示超限，负值表示仍有余量。',15)
    a='#007c72'; b='#bb510d'
    pt(633,56,a); txt(645,62,'实测',14,a); pt(709,56,b); txt(721,62,'留源预测',14,b)
    for tick in [-40,-20,0,20,40,60]:
        line(x(tick),109,x(tick),549,'#98a6b0' if not tick else '#e3e9eb',2 if not tick else 1)
        txt(x(tick),99,str(tick),13,anchor='middle')
    txt(24,99,'起点',14); txt(840,99,'预测判断',14)
    for i,r in enumerate(sorted(rows,key=lambda r:-float(r['observed_excess']))):
        y=130+i*40
        v=100*float(r['observed_excess']); w=100*float(r['score'])
        txt(24,y+5,'  '.join(r['key'].split('/')[1:3]),14)
        line(x(v),y-5,x(w),y+5,'#b3c3cd',2)
        pt(x(v),y-5,a); pt(x(w),y+5,b)
        for v0,y0,left,c in [(v,y,v<w,a),(w,y+10,v>=w,b)]:
            txt(x(v0)+(-10 if left else 10),y0,f'{v0:+.2f}',13,c,'end' if left else 'start')
        problem=(v>0)!=(w>0)
        txt(840,y+5,('漏拒' if v>0 else '误拒') if problem else '一致',14,'#a82129' if problem else '#536678')
    line(24,559,928,559,'#d9e3e7')
    txt(24,586,'分值取 WNS 负裕量幅度、TNS 幅度、违规端点数相对增幅减 5%，以及面积增长减可用预算中的最大值。',14)
    txt(24,610,'全特征，按来源整组留出。11 次区间全部跨过边界。X008 只判首步许可，后续补偿终态未知。',14)
    fig+=['</g></svg>']
    with (HERE/'guard.svg').open('x') as f:
        f.write('\n'.join(fig))
