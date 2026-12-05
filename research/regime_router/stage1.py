import os; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
import sys, pickle, time
sys.path.insert(0,__import__('os').path.dirname(__import__('os').path.abspath(__file__)))
import regime_lib as R
m = R.m
t0=time.time()
bars = m.load_csv('' + W + '/nq15_1h.csv'); lower = m.Lower(m.load_csv('' + W + '/nq15_5m_win.csv'))
ctx = m.prepare(bars); R.CFG["feat"] = R.build_daily(bars)
print('loaded', time.time()-t0, flush=True)
out = {}
out['base'] = R.run(bars, lower, ctx, R.BASE_ORDER); print('base', len(out['base']), time.time()-t0, flush=True)
for r in R.ALL_ORDER:
    out['solo_'+r] = R.run(bars, lower, ctx, [r]); print(r, len(out['solo_'+r]), time.time()-t0, flush=True)
out['all6'] = R.run(bars, lower, ctx, R.ALL_ORDER); print('all6', len(out['all6']), flush=True)
pickle.dump(out, open('' + W + '/stage1.pkl','wb'))
