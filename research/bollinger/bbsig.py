import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'technique_scan'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import numpy as np, pandas as pd
import fast as F
C=F.C;S=pd.Series
def boll(n,s,mode):
    m=S(C).rolling(n).mean().values; sd=S(C).rolling(n).std().values; u=m+s*sd; lw=m-s*sd
    pc=np.r_[C[0],C[:-1]]; pu=np.r_[u[0],u[:-1]]; pl=np.r_[lw[0],lw[:-1]]
    if mode=='돌파': return np.where((C>u)&(pc<=pu),1,np.where((C<lw)&(pc>=pl),-1,0)).astype(np.int8)
    return np.where((pc<pl)&(C>=lw),1,np.where((pc>pu)&(C<=u),-1,0)).astype(np.int8)
