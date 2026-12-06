import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_grid'), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
import numpy as np, all_lib as A, fast2 as F2
part=int(sys.argv[1]); K=int(sys.argv[2]); rows=[]
W=np.nonzero(F2.WIN)[0]
for seed in range(part,2000,K):
    rng=np.random.default_rng(1000+seed)
    p=float(np.exp(rng.uniform(np.log(0.005),np.log(0.4))))
    side=['롱숏','롱만','숏만'][rng.integers(3)]
    sig=np.zeros(A.N,np.int8); pick=W[rng.random(len(W))<p]
    sd=rng.choice([1,-1],len(pick))
    if side=='롱만': sd[:]=1
    if side=='숏만': sd[:]=-1
    sig[pick]=sd
    for x,ex in A.EXITS.items():
        idx,pn,s=F2.run(sig,ex); rows.append((seed,p,side,x)+A.evaluate(idx,pn))
pickle.dump(rows,open(W+f'/all/rand_{part}.pkl','wb')); print('DONE')
