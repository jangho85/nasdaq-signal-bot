import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
B = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.join(B, 'loss_reduction'), os.path.join(B, 'regime_router')]
import sys
import opt_lib as O
m=O.m; R=O.R; bot=m.bot
Q={"g1":None,"gap":40.0,"pick":None}
_j=O.judge; _re=m.run_exit; _rb=m.run_exit_bitgak
TREND={"larry","prevday_break","donchian_55"}
def judge(bars,ctx,i):
    out=_j(bars,ctx,i)
    bot.H1_TRAIL_GAP_PTS=Q["gap"]
    Q["pick"]=next((r for r in m.RULE_ORDER if r in R.CFG["rules"] and r in out),None)
    return out
def run_exit(bars,i0,side,entry,sl,fbp,pre=None,**kw):
    if Q["g1"] and Q["pick"] in TREND:
        m.BITGAK["exit"]=Q["g1"]
        r=_rb(bars,i0,side,entry,sl,pre=pre)
        m.BITGAK["exit"]=(150.0,70.0,50.0)
        return r
    return _re(bars,i0,side,entry,sl,fbp,pre=pre,**kw)
m.judge=judge; m.run_exit=run_exit
def run(bars,lower,ctx,g1=None,gap=40.0):
    Q.update(g1=g1,gap=gap)
    return O.run(bars,lower,ctx)
