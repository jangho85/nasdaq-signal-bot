import os; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
import sys, pickle
sys.path.insert(0,__import__('os').path.dirname(__import__('os').path.abspath(__file__)))
import regime_lib as R
m=R.m
bars = m.load_csv('' + W + '/nq15_1h.csv'); lower = m.Lower(m.load_csv('' + W + '/nq15_5m_win.csv'))
ctx = m.prepare(bars); R.CFG["feat"] = R.build_daily(bars)
B=R.BASE_ORDER
out={}
out['no_ema20']=R.run(bars,lower,ctx,[r for r in B if r!='ema20_pullback'])
out['bottom']=R.run(bars,lower,ctx,B,bottom_short=True)
out['sl30']=R.run(bars,lower,ctx,B,sl_floor=30.0)
pickle.dump(out,open('' + W + '/stage3.pkl','wb')); print('done')
