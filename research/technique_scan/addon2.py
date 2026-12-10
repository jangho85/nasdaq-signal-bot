import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B_ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B_, 'hold_longer'), os.path.join(B_, 'loss_reduction'), os.path.join(B_, 'regime_router')]
import sys,pickle
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),'addon.py')).read().split("out={};t0=time.time()")[0])
FIN['MACD12_26_9']=G.macd(12,26,9); FIN['MACD8_21_5']=G.macd(8,21,5)
out=pickle.load(open(W+'/addon.pkl','rb'))
for n in ('MACD12_26_9','MACD8_21_5'):
    out[n]=run_with([n]); print(n,len(out[n]),flush=True)
pickle.dump(out,open(W+'/addon.pkl','wb'))
