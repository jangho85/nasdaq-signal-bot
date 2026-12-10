import os; W=os.environ.get('NQ15_WORK','/tmp/work')
import sys,pickle,csv
from datetime import datetime, timedelta
D=pickle.load(open(W+'/split_cap.pkl','rb')); TR=D['tr']; CAP=D['cap']
assert all(abs(t['pnl']-c['pnl'])<1e-9 for t,c in zip(TR,CAP))
bars=[]
with open(W+'/nq15_1h.csv') as f:
    for r in csv.DictReader(f): bars.append({k:float(r[k]) for k in ('open','high','low','close')})
PT=26800;FEE=6700
def legs(mode,p):
    out=[]
    for t,c in zip(TR,CAP):
        sg=1 if c['side']=='LONG' else -1; e=c['entry']; R0=abs(e-c['sl']); xp=e+sg*c['pnl']
        pre=list(c['pre'] or []); seq=pre+bars[c['i0']:c['j']+1]
        w1,l2=(1.0,None)
        if mode=='G1': pass
        elif mode=='A':
            w1=0.5; lv=e-sg*p*R0; win=pre+bars[c['i0']:min(c['j'],c['i0']+1)+1]
            for b in win:
                if (sg==1 and b['low']<=lv) or (sg==-1 and b['high']>=lv): l2=(0.5,min(b['open'],lv) if sg==1 else max(b['open'],lv)); break
        else:
            w1=0.5 if mode=='B' else 1.0; w2=0.5 if mode=='B' else 1.0; lv=e+sg*p*R0
            for b in seq:
                if (sg==1 and b['high']>=lv) or (sg==-1 and b['low']<=lv): l2=(w2,max(b['open'],lv) if sg==1 else min(b['open'],lv)); break
        legsl=[(w1,e)]+([l2] if l2 else [])
        out.append(dict(dt=t['dt'],legs=[(w,(xp-en)*sg) for w,en in legsl]))
    return out
def krw_of(x,slip): return sum(w*((p-slip)*PT-FEE) for w,p in x['legs'])
def krw(x):
    s='+' if x>=0 else '-'; x=abs(x); e=int(x//1e8); man=int(round((x%1e8)/1e4))
    return f"{s}{e}억 {man:,}만" if e else f"{s}{man:,}만"
END=max(t['dt'] for t in TR)
def stats(rows,a,b,slip=0): return sum(krw_of(x,slip) for x in rows if a<=x['dt'].year<=b)
def mdd(rows):
    eq=pk=md=0
    for x in rows: eq+=krw_of(x,0); pk=max(pk,eq); md=min(md,eq-pk)
    return md
cfg=[('G1 (1계약)','G1',0),('A 반반·되돌림 0.3','A',0.3),('A 반반·되돌림 0.6','A',0.6),('B 반반·추세확인 0.5','B',0.5),('B 반반·추세확인 1.0','B',1.0),
     ('C 불타기 1+1 (1R)','C',1.0),('C 불타기 1+1 (2R)','C',2.0)]
print("| 설정 | 최대 계약 | 2010~19 (학습, 1pt) | 2020~26 (0pt) | 2020~26 (2pt) | 15년 (2pt) | 최근 1년 | 15년 MDD | 평균 손실(원) | 추가 체결 비율 |")
print("|---|---|---|---|---|---|---|---|---|---|")
for name,mo,p in cfg:
    rows=legs(mo,p); loss=[krw_of(x,0) for x in rows if krw_of(x,0)<0]
    rec=sum(krw_of(x,0) for x in rows if x['dt']>=END-timedelta(days=365))
    fill=sum(len(x['legs'])>1 for x in rows)/len(rows)*100
    mx='2' if mo=='C' else '1'
    print(f"| {name} | {mx} | {krw(stats(rows,2010,2019,1))} | {krw(stats(rows,2020,2026))} | {krw(stats(rows,2020,2026,2))} | {krw(stats(rows,2010,2026,2))} | {krw(rec)} | {krw(mdd(rows))} | {krw(sum(loss)/len(loss))} | {fill:.0f}% |")
