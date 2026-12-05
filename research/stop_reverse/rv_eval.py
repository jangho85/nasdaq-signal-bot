import os; W=os.environ.get('NQ15_WORK','/tmp/work')
import sys,pickle,csv
from datetime import datetime,timedelta
from collections import defaultdict
D=pickle.load(open(W+'/split_cap.pkl','rb')); TR=D['tr']; CAP=D['cap']; TZ=TR[0]['dt'].tzinfo
bars=[]
with open(W+'/nq15_1h.csv') as f:
    for r in csv.DictReader(f):
        bars.append(dict(dt=datetime.strptime(r['time'][:19],'%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ),**{k:float(r[k]) for k in ('open','high','low','close')}))
# 일봉 SMA200 (세션 = dt-8h)
sess=lambda dt:(dt-timedelta(hours=8)).date()
closes,order={},[]
for b in bars:
    s=sess(b['dt'])
    if s not in closes: order.append(s)
    closes[s]=b['close']
sma={};cl=[]
for s in order:
    if len(cl)>=200: sma[s]=(cl[-1],sum(cl[-200:])/200)
    cl.append(closes[s])
PT=26800;FEE=6700
import bisect
class Five:
    def __init__(self,path):
        self.b=[]
        with open(path) as f:
            for r in csv.DictReader(f):
                self.b.append(dict(dt=datetime.strptime(r['time'][:19],'%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ),high=float(r['high']),low=float(r['low'])))
        self.t=[x['dt'] for x in self.b]
    def between(self,a,b): return self.b[bisect.bisect_left(self.t,a):bisect.bisect_left(self.t,b)]
FIVE=Five(W+'/nq15_5m.csv')
def trail_exit(i0,side,entry,R0,iend):
    sg=1 if side=='LONG' else -1; sl=entry-sg*R0; pk=entry
    for i in range(i0,min(iend,len(bars))):
        b=bars[i]
        if sg==1 and b['low']<=sl: return i,min(b['open'],sl)-entry
        if sg==-1 and b['high']>=sl: return i,entry-max(b['open'],sl)
        pk=max(pk,b['high']) if sg==1 else min(pk,b['low'])
        if b['dt'].hour in (23,0):
            g=(pk-entry)*sg; ns=None
            if g>=200: ns=pk-sg*100
            elif g>=50: ns=entry+sg*5
            if ns is not None: sl=max(sl,ns) if sg==1 else min(sl,ns)
    i=min(iend,len(bars)-1); return i,(bars[i]['close']-entry)*sg
nxt=[t['bar_i'] for t in TR[1:]]+[len(bars)-1]
stops=[]
for k,(t,c) in enumerate(zip(TR,CAP)):
    R0=abs(c['entry']-c['sl'])
    if t['pnl']<=-(R0-1e-6): stops.append((k,t,c,R0))
def extra(mode,p):
    ex=[]
    for k,t,c,R0 in stops:
        sg=1 if c['side']=='LONG' else -1; j=c['j']; iend=nxt[k]
        if j+1>=iend: continue
        if mode=='R1':
            if p=='b':
                v=sma.get(sess(bars[t['bar_i']]['dt']+timedelta(hours=1)))
                if not v or ((v[0]>v[1])==(c['side']=='LONG')): continue
            side='SHORT' if sg==1 else 'LONG'; e=c['entry']+sg*t['pnl']   # 실제 손절 체결가에서 반대 진입
            bj=bars[j]; nst=e+sg*R0                                        # 반대 포지션 손절선
            # 손절 봉 안은 5분봉으로: 원래 손절에 처음 닿은 5분봉부터 새 손절선 확인(같은 5분봉이면 손절로 봄)
            fb=FIVE.between(bj['dt'],bj['dt']+timedelta(hours=1)); k0=None
            for q,x in enumerate(fb):
                if (sg==1 and x['low']<=c['sl']) or (sg==-1 and x['high']>=c['sl']): k0=q; break
            stopped=False
            for x in (fb[k0:] if k0 is not None else fb):
                if (sg==1 and x['high']>=nst) or (sg==-1 and x['low']<=nst): stopped=True; break
            if stopped: ex.append(dict(dt=bj['dt'],pnl=-R0)); continue
            jj,pn=trail_exit(j+1,side,e,R0,iend); ex.append(dict(dt=bj['dt'],pnl=pn))
        else:
            for i in range(j+1,min(j+1+p,iend)):
                b=bars[i]
                if b['dt'].hour in (23,0) and (b['close']-c['entry'])*sg>0:
                    jj,pn=trail_exit(i+1,c['side'],b['close'],R0,iend); ex.append(dict(dt=b['dt'],pnl=pn)); break
    return ex
def krw(x):
    s='+' if x>=0 else '-'; x=abs(x); e=int(x//1e8); man=int(round((x%1e8)/1e4))
    return f"{s}{e}억 {man:,}만" if e else f"{s}{man:,}만"
def net(ts,a,b,slip=0): return sum((t['pnl']-slip)*PT-FEE for t in ts if a<=t['dt'].year<=b)
def series(ts):
    ts=sorted(ts,key=lambda t:t['dt']); eq=pk=md=0; st=bs=0
    for t in ts:
        x=t['pnl']*PT-FEE; eq+=x; pk=max(pk,eq); md=min(md,eq-pk); st=st+1 if x<=0 else 0; bs=max(bs,st)
    return md,bs
END=max(t['dt'] for t in TR)
print(f"G1 처음 손절에 걸린 거래: {len(stops)}/{len(TR)}")
# 분석 3
rec=defaultdict(lambda:[0,0,0])
for k,t,c,R0 in stops:
    sg=1 if c['side']=='LONG' else -1; e=c['entry']; j=c['j']; era='2010~19' if t['dt'].year<2020 else '2020~26'
    rec[era][0]+=1; back=False; r3=False
    for b in bars[j+1:j+73]:
        if (b['high']-e)*sg>=0 if sg==1 else (e-b['low'])>=0: back=True
        if ((b['high']-e) if sg==1 else (e-b['low']))>=3*R0: r3=True; break
    rec[era][1]+=back; rec[era][2]+=r3
for e,v in rec.items(): print(f"{e}: 손절 {v[0]}회, 72봉 안 원래 진입가 회복 {v[1]/v[0]*100:.0f}%, 원래 방향 +3R 도달 {v[2]/v[0]*100:.0f}%")
# 분석 4: 연속 손실 뒤
st=0; d=defaultdict(lambda:[0,0.0])
for t in TR:
    key=('3연패+ 뒤' if st>=3 else '그 외', '2010~19' if t['dt'].year<2020 else '2020~26')
    d[key][0]+=1; d[key][1]+=t['pnl']*PT-FEE
    st=st+1 if t['pnl']*PT-FEE<=0 else 0
for k,v in sorted(d.items()): print(k, f"{v[0]}회, 1회 평균 {v[1]/v[0]/1e4:+.0f}만")
print()
print("| 설정 | 추가 거래 수 | 2010~19 (학습, 1pt) | 2020~26 (0pt) | 2020~26 (2pt) | 15년 (2pt) | 최근 1년 | 15년 MDD | 최장 연속 손실 | 추가 거래만 15년 |")
print("|---|---|---|---|---|---|---|---|---|---|")
for name,mode,p in [('G1',None,None),('R1a 반대 진입·전체','R1','a'),('R1b 반대 진입·200일선 방향만','R1','b'),('R2 재진입 24봉','R2',24),('R2 재진입 48봉','R2',48)]:
    ex=extra(mode,p) if mode else []; al=TR+ex; md,bs=series(al)
    r1=sum(t['pnl']*PT-FEE for t in al if t['dt']>=END-timedelta(days=365))
    print(f"| {name} | {len(ex)} | {krw(net(al,2010,2019,1))} | {krw(net(al,2020,2026))} | {krw(net(al,2020,2026,2))} | {krw(net(al,2010,2026,2))} | {krw(r1)} | {krw(md)} | {bs}회 | {krw(net(ex,2010,2026)) if ex else '-'} |")
