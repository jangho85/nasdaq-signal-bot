"""레짐 라우터 검증 하네스 — tests/backtest_h1_rules.py 를 그대로 쓰고, judge 만 감싼다."""
import sys, math, pickle, bisect
from datetime import timedelta
from collections import defaultdict
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.dirname(__import__('os').path.dirname(__import__('os').path.abspath(__file__))))); sys.path.insert(0, __import__('os').path.join(__import__('os').path.dirname(__import__('os').path.dirname(__import__('os').path.dirname(__import__('os').path.abspath(__file__)))),'tests'))
import backtest_h1_rules as m
bot = m.bot

m.configure_bitgak("3,48,12", "150,70,50")
BASE_ORDER = tuple(m.RULE_ORDER)               # prevday_break, ema20_pullback, daily_sr, larry, bitgak
ALL_ORDER = BASE_ORDER + ("donchian_55",)
m.RULE_ORDER = ALL_ORDER
_orig_judge = m.judge
_orig_sl = m.sl_pts_of

# ---------- 레짐 특성 (인과적: 현재 세션 이전에 끝난 세션 일봉만 사용) ----------
def build_daily(bars):
    days, order = {}, []
    for b in bars:
        s = m.sess_of(b["dt"])
        if s not in days:
            days[s] = [b["open"], b["high"], b["low"], b["close"]]; order.append(s)
        else:
            d = days[s]; d[1] = max(d[1], b["high"]); d[2] = min(d[2], b["low"]); d[3] = b["close"]
    feat = {}
    trs, atr, pdm, ndm = [], None, None, None
    tr14 = pd14 = nd14 = adx = None
    closes, atrp_hist, hi_hist, lo_hist = [], [], [], []
    prev = None
    for s in order:
        o, h, l, c = days[s]
        # 특성은 '이 세션 시작 시점'(= 직전 세션까지) 값으로 기록
        if prev is not None and len(closes) >= 60 and atr:
            atrp = atr / closes[-1] * 100
            win = atrp_hist[-250:]
            pct = sum(1 for x in win if x <= atrp) / len(win) if len(win) >= 60 else None
            hh52, ll52 = max(hi_hist[-250:]), min(lo_hist[-250:])
            pos52 = (closes[-1] - ll52) / (hh52 - ll52) if hh52 > ll52 else 0.5
            sma50 = sum(closes[-50:]) / 50
            feat[s] = {"atrp": atrp, "atrp_pct": pct, "adx": adx, "pos52": pos52,
                       "up": closes[-1] > sma50, "hi20": max(hi_hist[-20:]), "lo20": min(lo_hist[-20:])}
        if prev is not None:
            ph, pl, pc = prev
            tr = max(h - l, abs(h - pc), abs(l - pc))
            up, dn = h - ph, pl - l
            p = up if (up > dn and up > 0) else 0.0
            n = dn if (dn > up and dn > 0) else 0.0
            trs.append(tr)
            if len(trs) == 14:
                tr14 = sum(trs); pd14 = p; nd14 = n  # 간단 시작
            if tr14 is not None and len(trs) > 14:
                tr14 = tr14 - tr14 / 14 + tr; pd14 = pd14 - pd14 / 14 + p; nd14 = nd14 - nd14 / 14 + n
                pdi, ndi = 100 * pd14 / tr14, 100 * nd14 / tr14
                dx = 100 * abs(pdi - ndi) / (pdi + ndi) if pdi + ndi > 0 else 0
                adx = dx if adx is None else (adx * 13 + dx) / 14
            atr = (sum(trs[-14:]) / 14) if len(trs) >= 14 else None
            if atr: atrp_hist.append(atr / c * 100)
        closes.append(c); hi_hist.append(h); lo_hist.append(l)
        prev = (h, l, c)
    return feat

def regime_of(f):
    """사전 등록 레짐: 변동성 3단(최근 250세션 ATR% 백분위 <1/3, <2/3, 나머지) × 추세 2단(일봉 ADX14 ≥ 25)."""
    if f is None or f["atrp_pct"] is None or f["adx"] is None:
        return None
    v = "저변동" if f["atrp_pct"] < 1 / 3 else ("중변동" if f["atrp_pct"] < 2 / 3 else "고변동")
    t = "추세" if f["adx"] >= 25 else "횡보"
    return v + "·" + t

# ---------- 판정 래퍼 ----------
CFG = {"rules": set(ALL_ORDER), "allow": None, "bottom_short": False, "feat": None}

def donchian(bars, i, n=55):
    if i < n + 1: return None
    c = bars[i]["close"]
    hh = max(b["high"] for b in bars[i - n:i]); ll = min(b["low"] for b in bars[i - n:i])
    if c > hh and bars[i - 1]["close"] <= hh: return "LONG"
    if c < ll and bars[i - 1]["close"] >= ll: return "SHORT"
    return None

def judge(bars, ctx, i):
    out = _orig_judge(bars, ctx, i)
    d = donchian(bars, i)
    if d: out["donchian_55"] = d
    s = m.sess_of(bars[i]["dt"] + timedelta(hours=1))
    f = CFG["feat"].get(s)
    reg = regime_of(f)
    for b in bars[i:i+1]:
        b["_reg"] = reg
    if CFG["bottom_short"] and f is not None:
        atr = bars[i]["atr14"]
        for r in list(out):
            if out[r] == "SHORT" and bars[i]["close"] - min(f["lo20"], bars[i]["low"]) <= 3 * atr:
                out.pop(r)
    al = CFG["allow"]
    if al is not None:
        yr = (bars[i]["dt"] + timedelta(hours=1)).year
        for r in list(out):
            if not al(yr, r, out[r], reg):
                out.pop(r)
    return out
m.judge = judge

def run(bars, lower, ctx, rules, allow=None, bottom_short=False, sl_floor=None):
    CFG.update(rules=set(rules), allow=allow, bottom_short=bottom_short)
    m.sl_pts_of = (lambda atr: min(90.0, max(sl_floor, float(round(atr * 1.1))))) if sl_floor else _orig_sl
    tr = m.simulate(bars, 0, len(bars), set(rules), lower, ctx, at01="protect_or_close")
    for t in tr:
        t["reg"] = bars[t["bar_i"]].get("_reg")
    m.sl_pts_of = _orig_sl
    return tr
