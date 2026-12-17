import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
src=open(os.path.join(B_, 'technique_scan', 'addon.py')).read().split("out={};t0=time.time()")[0]
exec(src)
import numpy as np, sigs2 as G2
def run2(name,arr,trend):
    FIN[name]=arr; EXTRA["sig"]={name:arr}
    m.RULE_ORDER=base_order+(name,); O.PK=base_pk+(name,)
    L.TREND.clear(); L.TREND.update({"larry","prevday_break","donchian_55"}|({name} if trend else set()))
    return L.run(bars,lower,ctx,g1=(200.,100.,50.))
C_=G2.C; dr,_,_=G2.supertrend_dir(10,3); MC=G2.ema(C_,12)-G2.ema(C_,26)
def flt(sig,lo,sh): return np.where((sig==1)&lo,1,np.where((sig==-1)&sh,-1,0)).astype(np.int8)
FN={nm:fn for _,nm,fn,_,_,_ in G2.GRID}
def make(job):
    kind=job[0]
    if kind=='A': _,nm,c,ex=job; return FN[nm](*c), ex=='X1'
    _,f,ent,ep,ex=job
    s={'볼린저':lambda p:G2.boll(*p),'슈퍼트렌드':lambda p:G2.supertrend(*p),'MACD':lambda p:G2.macd(*p),'돈치안':lambda p:G2.donchian(*p)}[ent](ep)
    lo,sh={'슈퍼트렌드방향':(dr==1,dr==-1),'MACD선부호':(MC>0,MC<0)}[f]
    return flt(s,lo,sh), ex=='X1'
jobs=pickle.load(open(sys.argv[1],'rb')); part=int(sys.argv[2]); K=int(sys.argv[3]); out={}; t0=time.time()
for i,job in enumerate(jobs):
    if i%K!=part: continue
    arr,tr=make(job); out[job]=run2(str(job),arr,tr); print(job,len(out[job]),round(time.time()-t0),flush=True)
    pickle.dump(out,open(sys.argv[1].replace('.pkl',f'_out{part}.pkl'),'wb'))
