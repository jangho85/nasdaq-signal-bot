import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'all_combos'), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
import numpy as np, pandas as pd
import all_lib as A, fast2 as F2, sigs2 as G
EX=('X1',400.,200.,50.)
LA=A.compose(G.volspike(2.5,50),'MACD선부호','전부','둘다','롱만')
LB=A.compose(np.ones(A.N,np.int8),'MACD선부호','전부','둘다','롱만')
def res(sig):
    idx,pn,sd=F2.run(sig,EX); return idx,pn
def summ(idx,pn):
    y=A.YR[idx]; k=lambda s,m:float(((pn[m]-s)*A.PT-A.FEE).sum())
    a=(y<=2024); b=(y>=2025)
    eq=np.cumsum(pn*A.PT-A.FEE); md=(eq-np.maximum.accumulate(eq)).min()
    yrs={int(yy):round(k(0,y==yy)/1e4) for yy in range(2010,2027)}
    return dict(n=len(pn),e0=k(0,a),e2=k(2,a),l0=k(0,b),l2=k(2,b),tr1=k(1,y<=2019),mdd=md,yrs=yrs)
out={}
W=np.nonzero(F2.WIN)[0]
for nm,sig in (('L-A',LA),('L-B',LB)):
    idx,pn=res(sig); s=summ(idx,pn)
    rng=np.random.default_rng(7); perm=[]
    for k in range(1000):
        ps=np.zeros(A.N,np.int8)
        for hh in (22,23):
            w=W[A.HR[W]==hh]; ps[w]=rng.permutation(sig[w])
        i2,p2=res(ps); y=A.YR[i2]; perm.append(float((p2[y>=2025]*A.PT-A.FEE).sum()))
    perm=np.array(perm); s['p']=float((perm>=s['l0']).mean()); s['perm_med']=float(np.median(perm))
    out[nm]=s; print(nm,{k:(round(v/1e4) if isinstance(v,float) and abs(v)>100 else v) for k,v in s.items()},flush=True)
pickle.dump(out,open(W+'/all/lw.pkl','wb'))
