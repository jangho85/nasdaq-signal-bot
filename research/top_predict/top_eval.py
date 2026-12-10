import os; W=os.environ.get('NQ15_WORK','/tmp/work')
import pickle,csv
from datetime import datetime,timedelta
from collections import defaultdict
D=pickle.load(open(W+'/split_cap.pkl','rb')); TR=D['tr']; CAP=D['cap']; TZ=TR[0]['dt'].tzinfo
bars=[]
with open(W+'/nq15_1h.csv') as f:
    for r in csv.DictReader(f):
        bars.append(dict(dt=datetime.strptime(r['time'][:19],'%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ),**{k:float(r[k]) for k in ('open','high','low','close')}))
e=None; trs=[]; pc=None
for b in bars:
    e=b['close'] if e is None else b['close']*2/21+e*19/21; b['ema20']=e
    tr=b['high']-b['low'] if pc is None else max(b['high']-b['low'],abs(b['high']-pc),abs(b['low']-pc)); trs.append(tr); pc=b['close']
    b['atr']=sum(trs[-14:])/len(trs[-14:])
sess=lambda dt:(dt-timedelta(hours=8)).date()
day={};order=[]
for b in bars:
    s=sess(b['dt'])
    if s not in day: day[s]=[b['high'],b['low'],b['close']]; order.append(s)
    else: d=day[s]; d[0]=max(d[0],b['high']); d[1]=min(d[1],b['low']); d[2]=b['close']
DF={}; cl=[]; gains=[]; losses=[]; dtr=[]; prevc=None; ag=al=None
for s in order:
    if len(cl)>=30 and ag is not None:
        rsi=100 if al==0 else 100-100/(1+ag/al)
        datr=sum(dtr[-14:])/14; sma20=sum(cl[-20:])/20
        DF[s]=dict(rsi=rsi,datr=datr,dev=(cl[-1]-sma20)/datr)
    h,l,c=day[s]
    if prevc is not None:
        ch=c-prevc; g=max(ch,0); lo=max(-ch,0)
        if ag is None and len(cl)>=14:
            ag=g; al=lo
        elif ag is not None: ag=(ag*13+g)/14; al=(al*13+lo)/14
        dtr.append(max(h-l,abs(h-prevc),abs(l-prevc)))
    cl.append(c); prevc=c
PT=26800;FEE=6700
def evalsig(kind,v):
    out=[]; fired=[]
    for t,c in zip(TR,CAP):
        sg=1 if c['side']=='LONG' else -1; en=c['entry']; pk=en; pn=t['pnl']; seq=list(c['pre'] or [])+bars[c['i0']:c['j']+1]
        best=max(((x['high']-en) if sg==1 else (en-x['low'])) for x in seq) if seq else 0
        for i in range(c['i0'],c['j']):   # 청산 봉 이전 봉 종가에서만
            b=bars[i]; pk=max(pk,b['high']) if sg==1 else min(pk,b['low'])
            if b['dt'].hour not in (23,0) or (pk-en)*sg<200: continue
            f=DF.get(sess(b['dt']))
            if not f: continue
            g=(b['close']-en)*sg
            if kind=='K1': hit=(f['rsi']>=v) if sg==1 else (f['rsi']<=100-v)
            elif kind=='K2': hit=(b['close']-b['ema20'])*sg>=v*b['atr']
            elif kind=='K3': hit=g>=v*f['datr']
            else: hit=f['dev']*sg>=v
            if hit:
                pn=g; rem=best-g; fired.append(dict(dt=t['dt'],rem=rem,near=rem<=0.5*f['datr'],delta=g-t['pnl'])); break
        out.append(dict(dt=t['dt'],pnl=pn))
    return out,fired
def krw(x):
    s='+' if x>=0 else '-'; x=abs(x); e_=int(x//1e8); man=int(round((x%1e8)/1e4))
    return f"{s}{e_}억 {man:,}만" if e_ else f"{s}{man:,}만"
net=lambda ts,a,b,s=0:sum((t['pnl']-s)*PT-FEE for t in ts if a<=t['dt'].year<=b)
def mdd(ts):
    eq=pk=md=0
    for t in ts: eq+=t['pnl']*PT-FEE; pk=max(pk,eq); md=min(md,eq-pk)
    return md
END=max(t['dt'] for t in TR)
print("| 설정 | 신호로 정리 | 2010~19 (학습, 1pt) | 2020~26 (0pt) | 2020~26 (2pt) | 15년 (2pt) | 최근 1년 | 15년 MDD | 신호 뒤 더 간 거리(중앙값) | 정점 근처 맞춤 | 정리로 번 돈/놓친 돈 |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
G=[dict(dt=t['dt'],pnl=t['pnl']) for t in TR]
print(f"| G1 | - | {krw(net(G,2010,2019,1))} | {krw(net(G,2020,2026))} | {krw(net(G,2020,2026,2))} | {krw(net(G,2010,2026,2))} | {krw(sum(t['pnl']*PT-FEE for t in G if t['dt']>=END-timedelta(days=365)))} | {krw(mdd(G))} | - | - | - |")
for kind,vals,nm in (('K1',(70,80),'일봉 RSI'),('K2',(3,5),'1H EMA20 이격 ATR배'),('K3',(2,4),'수익 일봉ATR배'),('K4',(2,3),'일봉 SMA20 이격 ATR배')):
    for v in vals:
        ts,fr=evalsig(kind,v)
        rems=sorted(x['rem'] for x in fr); med=rems[len(rems)//2] if rems else 0
        near=sum(x['near'] for x in fr)/len(fr)*100 if fr else 0
        gain=sum(x['delta'] for x in fr if x['delta']>0)*PT; lost=sum(x['delta'] for x in fr if x['delta']<0)*PT
        print(f"| {kind} {nm} {v} | {len(fr)}회 | {krw(net(ts,2010,2019,1))} | {krw(net(ts,2020,2026))} | {krw(net(ts,2020,2026,2))} | {krw(net(ts,2010,2026,2))} | {krw(sum(t['pnl']*PT-FEE for t in ts if t['dt']>=END-timedelta(days=365)))} | {krw(mdd(ts))} | {med:.0f}pt | {near:.0f}% | {krw(gain)} / {krw(lost)} |")
