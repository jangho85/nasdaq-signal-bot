import os, sys; W = os.environ.get('NQ15_WORK', '/tmp/work')  # 15년 CSV·중간 결과 폴더(커밋 안 함)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'regime_router')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sys
import regime_lib as R
from datetime import timedelta
m=R.m; bot=m.bot
BASE = dict(be=35.0, lock=5.0, ts=90.0, tg=40.0, bg=(150.0,70.0,50.0))
P = {"scale":False, "ma":None, "atr_exit":None}
_inner = R.judge
def sma_feat(bars):
    days, order = {}, []
    for b in bars:
        s = m.sess_of(b["dt"])
        if s not in days: order.append(s)
        days[s] = b["close"]
    out, cl = {}, []
    for s in order:
        if len(cl) >= 200:
            out[s] = {n: (cl[-1], sum(cl[-n:]) / n) for n in (50, 100, 200)}
        cl.append(days[s])
    return out
SMA = {}
def judge(bars, ctx, i):
    out = _inner(bars, ctx, i)
    b = bars[i]
    f = min(1.0, b["close"] / 20000.0) if P["scale"] else 1.0
    atr = b["atr14"]
    if P["atr_exit"]:
        a, g = P["atr_exit"]
        bot.H1_TRAIL_START_PTS = a * atr; bot.H1_TRAIL_GAP_PTS = g * atr
        bot.H1_BE_TRIGGER_PTS = 0.4 * a * atr; bot.H1_BE_LOCK_PTS = 5.0 * f
    else:
        bot.H1_TRAIL_START_PTS = BASE["ts"] * f; bot.H1_TRAIL_GAP_PTS = BASE["tg"] * f
        bot.H1_BE_TRIGGER_PTS = BASE["be"] * f; bot.H1_BE_LOCK_PTS = BASE["lock"] * f
    m.BITGAK["exit"] = tuple(x * f for x in BASE["bg"])
    P["f"] = f
    if P["ma"]:
        s = m.sess_of(b["dt"] + timedelta(hours=1))
        v = SMA.get(s)
        if v:
            c, ma = v[P["ma"]]
            for r in list(out):
                if (out[r] == "LONG" and c <= ma) or (out[r] == "SHORT" and c >= ma):
                    out.pop(r)
    return out
m.judge = judge
m.sl_pts_of = lambda atr: min(90.0 * P.get("f", 1.0), max(30.0 * P.get("f", 1.0), float(round(atr * 1.1))))
PK = tuple(r for r in R.BASE_ORDER if r != 'ema20_pullback') + ('donchian_55',)
def run(bars, lower, ctx, scale=False, ma=None, atr_exit=None):
    P.update(scale=scale, ma=ma, atr_exit=atr_exit, f=1.0)
    R.CFG.update(rules=set(PK), allow=None, bottom_short=True)
    return m.simulate(bars, 0, len(bars), set(PK), lower, ctx, at01="protect_or_close")
