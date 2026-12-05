import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'big_trend2'), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle,time
import sl_lib as S
B=S.B; m=B.m;R=B.R;O=B.O
bars=m.load_csv(W+'/nq15_1h.csv'); lower=m.Lower(m.load_csv(W+'/nq15_5m_win.csv'))
ctx=m.prepare(bars); R.CFG["feat"]=R.build_daily(bars); O.SMA.update(O.sma_feat(bars)); B.build_chan(bars)
out=pickle.load(open(W+'/opt5.pkl','rb'))
res={'G1':out['G1']}
cfg={'C0':None,'M1_구조3':("struct",3),'M1_구조6':("struct",6),'M2_시간2':("time",2),'M2_시간4':("time",4),
     'M3_본절0.5R':("be",0.5),'M3_본절1R':("be",1.0),'M4_종가':("close",)}
t0=time.time()
for k,M in cfg.items():
    res[k]=S.run(bars,lower,ctx,M); print(k,len(res[k]),round(time.time()-t0),flush=True)
    pickle.dump(res,open(W+'/opt6.pkl','wb'))
