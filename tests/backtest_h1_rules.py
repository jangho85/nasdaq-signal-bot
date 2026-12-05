#!/usr/bin/env python3
"""[가설 H2] 1H 진입 규칙별 성적 비교표 생성기 (Kkomi 실차트 Holdout 용 · 네트워크 불필요).

실행:
    python3 tests/backtest_h1_rules.py nq_1h.csv [--lower nq_5m.csv] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
CSV 형식(헤더 필수, KST 봉 시작 시각): time,open,high,low,close[,volume]

실전(nasdaq_smart_signal.process_1h_dayswing) 판정 순서: prevday_break -> ema20_pullback -> daily_sr -> larry.
조합(표의 행): ① 실전 기본 규칙(bot.H1_RULES, 기준)  ②~ 기준에서 규칙 하나씩 뺀 조합
               + 기준에 없는 규칙을 하나씩 더한 조합(참고)  마지막) larry 단독.

공통 조건 (COLLABORATION.md 3장): NQ 1계약, 1pt = 26,800원, 왕복 수수료 6,700원, 세션(-8h)당 1회,
손절 min(90, max(45, round(ATR14x1.1))) · +35pt 본절(entry±5) · +90pt 부터 peak∓40 추적(TR90/40) · 목표가 청산 없음,
같은 1H 봉 안에서는 손절 먼저(보수적).

판정 시각: 22시봉 마감 = 23:30(창구 오픈, 현재가는 --lower price_at 필요), 23시봉 = 00:00, 00시봉 = 01:00.
--lower 가 없으면 22시봉 판정은 뺀다(낙관 편향 방지).

[실전 기본 모드] 2026-12-04부터 실전 1H는 C안 = `--at01 protect_or_close`(01:00 신규 진입 없음 +
01:00 미보호 포지션 청산)이다. 이 스크립트의 **기본 모드는 비교 기준선(구 동작: 00시봉 진입 포함)**이므로,
실전과 같은 조건으로 비교하려면 `--at01 protect_or_close`를 붙인다.

[근사 주의] daily_sr 는 실전(Yahoo 일봉 - basis_offset)과 달리, 같은 CSV(CFD 가격 공간)의 1H 봉을
세션(dt-8h) 일봉으로 묶어 계산한 근사다. 규칙은 get_past_daily_sr_levels 와 동일(현재 세션 이전 일봉 중
최근 5일 최고/최저 + 최근 60일 2-2 스윙 고/저). 실전과 레벨이 수 pt 다를 수 있다.

[빗각 역추세 차단] 2026-12-05 사용자 선택 2번 — 마감 1H 봉의 스윙 피벗(4/4)으로 그린 하락 빗각 위·
상승 빗각 아래에서 daily_sr 신호를 버린다. 판정 함수는 실전과 같은 bot.h1_trendline_state /
bot.h1_trendline_blocks 이고, 차단 전 성적을 보려면 TRENDLINE_FILTER=False 로 둔다.
"""
import argparse
import bisect
import csv
import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

PT_KRW = 26_800
FEE_KRW = 6_700
RULE_ORDER = ("prevday_break", "ema20_pullback", "daily_sr", "larry")
# 1H 빗각 역추세 차단 필터 (실전 bot.h1_trendline_state 와 같은 함수를 그대로 쓴다).
# False 로 두면 차단 전(현행 4종) 성적을 그대로 재현할 수 있다.
TRENDLINE_FILTER = True
# [빗각 추세 — 백테스트 전용, 실전 미반영] `--bitgak` 를 줄 때만 켠다. None 이면 기존과 완전히 같다.
#   k: 스윙 피벗 좌우 봉 수(확정은 j+k 봉 이후), w: 앵커를 찾는 최근 봉 수, r: 돌파·이탈 후 유효 봉 수
#   exit: 빗각 거래 전용 청산 (시작pt, 간격pt, 본절트리거pt) 또는 None(= 4종과 같은 TR90/40·C안)
BITGAK = None
BITGAK_DEFAULT = {"k": 3, "w": 48, "r": 24, "exit": (150.0, 70.0, 50.0)}


def load_csv(path):
    bars = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            dt = datetime.strptime(r["time"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=bot.KST)
            bars.append({"dt": dt, "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                         "close": float(r["close"]), "volume": float(r.get("volume") or 1.0)})
    bars.sort(key=lambda b: b["dt"])
    return bars


def sess_of(dt):
    return (dt - timedelta(hours=8)).date()


def prepare(bars):
    """슈퍼트렌드(봇 엔진) + 실전과 같은 EMA20/60(k=2/21, 2/61, 첫 값=종가)·ATR14(TR 단순평균)·세션 고저."""
    bot.compute_indicators(bars)
    e20 = e60 = None
    k20, k60 = 2.0 / 21.0, 2.0 / 61.0
    trs = []
    for i, b in enumerate(bars):
        c = b["close"]
        e20 = c if e20 is None else c * k20 + e20 * (1.0 - k20)
        e60 = c if e60 is None else c * k60 + e60 * (1.0 - k60)
        b["h_e20"], b["h_e60"] = e20, e60
        pc = bars[i - 1]["close"] if i else c
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
        b["atr14"] = sum(trs[-14:]) / min(len(trs), 14)
    day_hl, order = {}, []
    for b in bars:
        s = sess_of(b["dt"])
        if s not in day_hl:
            day_hl[s] = [b["high"], b["low"]]
            order.append(s)
        else:
            day_hl[s][0] = max(day_hl[s][0], b["high"])
            day_hl[s][1] = min(day_hl[s][1], b["low"])
    ctx = {"day_hl": day_hl, "sessions": order, "sr": {}}
    return ctx


def sl_pts_of(atr):
    return min(90.0, max(45.0, float(round(atr * 1.1))))


def daily_sr_levels(ctx, s):
    """get_past_daily_sr_levels 와 같은 방식 (CSV 세션 일봉 근사). s = 현재 세션(제외)."""
    if s in ctx["sr"]:
        return ctx["sr"][s]
    past = [d for d in ctx["sessions"] if d < s]
    if len(past) < 10:
        ctx["sr"][s] = ([], [])
        return ctx["sr"][s]
    hl = ctx["day_hl"]
    hs = [hl[d][0] for d in past]
    ls = [hl[d][1] for d in past]
    hh, ll = [max(hs[-5:])], [min(ls[-5:])]
    sh, sl_ = hs[-60:], ls[-60:]
    for m in range(2, len(sh) - 2):
        if sh[m] > sh[m - 1] and sh[m] > sh[m - 2] and sh[m] > sh[m + 1] and sh[m] > sh[m + 2]:
            hh.append(sh[m])
        if sl_[m] < sl_[m - 1] and sl_[m] < sl_[m - 2] and sl_[m] < sl_[m + 1] and sl_[m] < sl_[m + 2]:
            ll.append(sl_[m])
    ctx["sr"][s] = (hh, ll)
    return ctx["sr"][s]


def _step(b, side, entry, st, partial, allow_move=True, tp_pts=None, trail=None):
    """봉 1개 처리. st = {sl, peak, be}. 청산이면 손익 pt, 아니면 None. 봉 안에서는 손절 먼저(보수적).

    갭으로 손절선을 넘겨 시작하면 시가 체결(실전도 그 가격으로 기록).
    allow_move=False면 본절/추적 손절선 이동을 하지 않는다(01:00 창구 밖 실전 재현).
      peak 는 창구 밖에서도 갱신한다(실전 봇이 밤새 peak 를 추적해 다음 창구에서 peak-40 를 안내하므로).
    trail=(act, dist): 증권사 서버 측 1단계 트레일링 스탑. 수익이 act 이상이면 peak-dist 로 상시 추적
      (창구와 무관, 본절·TR90/40 규칙 대신 사용).
    """
    sl = st["sl"]
    if side == "LONG":
        if b["low"] <= sl:
            return min(b["open"], sl) - entry
        if tp_pts is not None:
            tp = bot.round_tick(entry + tp_pts)
            if b["high"] >= tp:
                return max(b["open"], tp) - entry
    else:
        if b["high"] >= sl:
            return entry - max(b["open"], sl)
        if tp_pts is not None:
            tp = bot.round_tick(entry - tp_pts)
            if b["low"] <= tp:
                return entry - min(b["open"], tp)
    fav = b["close"] if partial else (b["high"] if side == "LONG" else b["low"])
    st["peak"] = max(st["peak"], fav) if side == "LONG" else min(st["peak"], fav)
    gain = (st["peak"] - entry) if side == "LONG" else (entry - st["peak"])
    if trail is not None:
        act, dist = trail
        if gain >= act:
            st["sl"] = max(sl, bot.round_tick(st["peak"] - dist)) if side == "LONG" else min(sl, bot.round_tick(st["peak"] + dist))
            st["be"] = True
        return None
    if allow_move:
        if gain >= bot.H1_TRAIL_START_PTS:
            st["sl"] = (max(sl, bot.round_tick(st["peak"] - bot.H1_TRAIL_GAP_PTS)) if side == "LONG"
                        else min(sl, bot.round_tick(st["peak"] + bot.H1_TRAIL_GAP_PTS)))
            st["be"] = True
        elif gain >= bot.H1_BE_TRIGGER_PTS and not st["be"]:
            be = bot.round_tick(entry + bot.H1_BE_LOCK_PTS) if side == "LONG" else bot.round_tick(entry - bot.H1_BE_LOCK_PTS)
            st["sl"] = max(sl, be) if side == "LONG" else min(sl, be)
            st["be"] = True
    return None


def run_exit(bars, i0, side, entry, sl, first_bar_partial, pre=None, freeze_after_01=False, tp_pts=None,
             at01=None, trail=None):
    """(pre 하위봉 →) i0 봉부터 청산까지 추적. (청산 봉 index, 손익 pt).

    pre: 진입 직후 남은 1H 구간의 하위봉(예: 22시봉 신호를 23:30 진입 → 23:30~24:00 5분봉).
         여기서 청산되면 청산 봉 index 는 i0 - 1.
    freeze_after_01: True면 KST 23시봉·00시봉(01:00 마감)까지만 본절/추적 이동, 이후 손절선 고정.
      (다음 날 23시봉·00시봉에서는 다시 이동 — 다음 창구에서 손절을 옮길 수 있으므로)
    at01: 진입 당일 00시봉(01:00 마감) 종가 시점 처리.
      "exit"             → 무조건 그 종가로 청산
      "protect_or_close" → 본절·추적에 도달(be)했으면 유지, 아니면 그 종가로 청산
    trail: _step 참고(증권사 서버 측 1단계 트레일링).
    """
    st = {"sl": sl, "peak": entry, "be": False}
    for b in pre or []:
        r = _step(b, side, entry, st, False, True, tp_pts, trail)
        if r is not None:
            return i0 - 1, r
    t0 = bars[i0]["dt"] if i0 < len(bars) else None
    for i in range(i0, len(bars)):
        allow_move = True if not freeze_after_01 else (bars[i]["dt"].hour in (23, 0))
        r = _step(bars[i], side, entry, st, first_bar_partial and i == i0, allow_move, tp_pts, trail)
        if r is not None:
            return i, r
        if at01 and bars[i]["dt"].hour == 0 and bars[i]["dt"] - t0 <= timedelta(hours=2):
            if at01 == "exit" or (at01 == "protect_or_close" and not st["be"]):
                c = bars[i]["close"]
                return i, (c - entry) if side == "LONG" else (entry - c)
    last = bars[-1]["close"]
    return len(bars) - 1, (last - entry) if side == "LONG" else (entry - last)


class Lower:
    """하위 봉(1분·5분) — 23:30 시점 가격 재현."""

    def __init__(self, bars):
        self.bars = bars
        self.ts = [b["dt"] for b in bars]
        self.tf = (bars[1]["dt"] - bars[0]["dt"]) if len(bars) > 1 else timedelta(minutes=1)

    def price_at(self, t):
        """t 시점 직전에 마감된 하위 봉 종가 (10분 넘게 비어 있으면 None)."""
        k = bisect.bisect_right(self.ts, t - self.tf) - 1
        if k < 0:
            return None
        last = self.bars[k]
        return last["close"] if (t - (last["dt"] + self.tf)) <= timedelta(minutes=10) else None

    def between(self, t_from, t_to):
        return self.bars[bisect.bisect_left(self.ts, t_from):bisect.bisect_left(self.ts, t_to)]


LIVE_WINDOW = 150   # 실전 fetch_1h_bars 가 받는 1H 봉 수


def _window_view(bars, i):
    """실전과 같게: i 번 봉까지 최근 150봉만으로 EMA20/60·슈퍼트렌드·세션 고저를 다시 계산."""
    win = [dict(b) for b in bars[max(0, i - LIVE_WINDOW + 1):i + 1]]
    e20 = e60 = None
    k20, k60 = 2.0 / 21.0, 2.0 / 61.0
    for b in win:
        c = b["close"]
        e20 = c if e20 is None else c * k20 + e20 * (1.0 - k20)
        e60 = c if e60 is None else c * k60 + e60 * (1.0 - k60)
        b["w_e20"], b["w_e60"] = e20, e60
    bot.compute_indicators(win)
    day_hl, order = {}, []
    for b in win:
        sd = sess_of(b["dt"])
        if sd not in day_hl:
            day_hl[sd] = [b["high"], b["low"]]
            order.append(sd)
        else:
            day_hl[sd][0] = max(day_hl[sd][0], b["high"])
            day_hl[sd][1] = min(day_hl[sd][1], b["low"])
    return win, day_hl, order


def _bitgak_pivots(bars, ctx, k):
    """스윙 저점·고점 index. 피벗 j 는 j+k 봉이 마감돼야 확정되므로 호출 측은 j <= i-k 만 쓴다."""
    key = ("bitgak_piv", k)
    if key not in ctx:
        lo = [b["low"] for b in bars]
        hi = [b["high"] for b in bars]
        n = len(bars)
        ctx[key] = ([j for j in range(k, n - k) if lo[j] == min(lo[j - k:j + k + 1])],
                    [j for j in range(k, n - k) if hi[j] == max(hi[j - k:j + k + 1])])
    return ctx[key]


def _bitgak_line(bars, ctx, i, kind):
    """i 봉 시점의 앵커 빗각 -> f(m) 또는 None.

    kind="down": 최근 w봉의 확정 스윙 고점 중 가장 높은 A 에서, A+6봉 이후 고점 B 중 기울기가 가장 완만한(위쪽) 점으로
    그은 하락선(모든 고점 위). kind="up": 가장 낮은 저점 A 에서 같은 방식으로 그은 상승선(모든 저점 아래).
    """
    k, w = BITGAK["k"], BITGAK["w"]
    pl, ph = _bitgak_pivots(bars, ctx, k)
    pivs, key = (ph, "high") if kind == "down" else (pl, "low")
    ps = pivs[bisect.bisect_left(pivs, i - w):bisect.bisect_right(pivs, i - k)]
    if len(ps) < 2:
        return None
    arr = lambda j: bars[j][key]  # noqa: E731
    a = max(ps, key=arr) if kind == "down" else min(ps, key=arr)
    after = [j for j in ps if j >= a + 6]
    if not after:
        return None
    slope_of = lambda j: (arr(j) - arr(a)) / (j - a)  # noqa: E731
    b = max(after, key=slope_of) if kind == "down" else min(after, key=slope_of)
    sl = slope_of(b)
    if (kind == "down" and sl >= 0) or (kind == "up" and sl <= 0):
        return None
    return lambda m: arr(a) + sl * (m - a)


def bitgak_signal(bars, ctx, i):
    """상태형 빗각: 최근 r봉 안에 종가가 하락선을 돌파(상승선을 이탈)했고, i 봉 종가도 아직 선 밖이면 LONG(SHORT)."""
    c = bars[i]["close"]
    for kind, side in (("down", "LONG"), ("up", "SHORT")):
        for m in range(i, max(i - BITGAK["r"], 1), -1):
            f = _bitgak_line(bars, ctx, m, kind)
            if f is None:
                continue
            cm, cp = bars[m]["close"], bars[m - 1]["close"]
            crossed = (cm > f(m) and cp <= f(m - 1)) if side == "LONG" else (cm < f(m) and cp >= f(m - 1))
            if crossed:
                if (c > f(i)) if side == "LONG" else (c < f(i)):
                    return side
                break
    return None


def run_exit_bitgak(bars, i0, side, entry, sl, pre=None):
    """빗각 거래 전용 청산: 손절선은 창구 봉(23시·00시봉)에서만 옮긴다(창구 밖 고정 = 실전 조건).

    수익(peak 기준)이 be 이상이면 본절(entry±5), act 이상이면 peak∓dist. 01:00 정리(at01)는 적용하지 않는다
    (손절 예약을 걸어 둔 채 오버나잇 보유). 같은 봉 안에서는 손절 먼저.
    """
    act, dist, be = BITGAK["exit"]
    sgn = 1 if side == "LONG" else -1
    st = {"sl": sl, "peak": entry}

    def hit(b):
        if side == "LONG" and b["low"] <= st["sl"]:
            return min(b["open"], st["sl"]) - entry
        if side == "SHORT" and b["high"] >= st["sl"]:
            return entry - max(b["open"], st["sl"])
        st["peak"] = max(st["peak"], b["high"]) if side == "LONG" else min(st["peak"], b["low"])
        return None

    for b in pre or []:
        r = hit(b)
        if r is not None:
            return i0 - 1, r
    for i in range(i0, len(bars)):
        r = hit(bars[i])
        if r is not None:
            return i, r
        if bars[i]["dt"].hour not in (23, 0):
            continue
        gain = (st["peak"] - entry) * sgn
        ns = (st["peak"] - dist * sgn) if gain >= act else (entry + 5 * sgn if gain >= be else None)
        if ns is not None:
            ns = bot.round_tick(ns)
            st["sl"] = max(st["sl"], ns) if side == "LONG" else min(st["sl"], ns)
    last = bars[-1]["close"]
    return len(bars) - 1, (last - entry) * sgn


def judge(bars, ctx, i):
    """i 번 봉 마감 시점의 규칙 판정 (과거·현재 봉만 사용). 켜진 규칙 필터는 호출 측. -> {rule: side}."""
    win, day_hl, order = _window_view(bars, i)
    b, p = win[-1], win[-2]
    c = b["close"]
    s = sess_of(b["dt"])
    out = {}
    if len(order) >= 2:
        prev_hi, prev_lo = day_hl[order[-2]]
        pc = p["close"]
        if pc <= prev_hi and c > prev_hi and b["w_e20"] > b["w_e60"]:
            out["prevday_break"] = "LONG"
        elif pc >= prev_lo and c < prev_lo and b["w_e20"] < b["w_e60"]:
            out["prevday_break"] = "SHORT"
    if b["w_e20"] > b["w_e60"] and b["low"] <= b["w_e20"] + 15.0 and c > b["w_e20"] and c > b["open"]:
        out["ema20_pullback"] = "LONG"
    elif b["w_e20"] < b["w_e60"] and b["high"] >= b["w_e20"] - 15.0 and c < b["w_e20"] and c < b["open"]:
        out["ema20_pullback"] = "SHORT"
    hh, ll = daily_sr_levels(ctx, s)
    if ll and any(b["low"] <= lv + 20 and c > lv and c > b["open"] and (c - b["open"]) >= 15 for lv in ll):
        out["daily_sr"] = "LONG"
    elif hh and any(b["high"] >= lv - 20 and c < lv and c < b["open"] and (b["open"] - c) >= 15 for lv in hh):
        out["daily_sr"] = "SHORT"
    if out.get("daily_sr") and TRENDLINE_FILTER:
        # 빗각 역추세(상승 빗각 아래 롱·하락 빗각 위 숏)면 daily_sr 만 버리고 다음 규칙으로 넘긴다
        if bot.h1_trendline_blocks(out["daily_sr"], bot.h1_trendline_state(win)):
            out.pop("daily_sr")
    rng = p["high"] - p["low"]
    st = int(b.get("supertrend_dir", 1))
    if c > b["open"] + 0.5 * rng and st == 1:
        out["larry"] = "LONG"
    elif c < b["open"] - 0.5 * rng and st == -1:
        out["larry"] = "SHORT"
    if BITGAK is not None:
        sd = bitgak_signal(bars, ctx, i)
        if sd:
            out["bitgak"] = sd
    return out


def simulate(bars, i_from, i_to, rules, lower=None, ctx=None, freeze_after_01=False, tp_pts=None, weekly_limit=False,
             at01=None, trail=None):
    """-> list[{dt(진입 판정 시각), side, pnl(pt), rule, bar_i(판정 봉 index)}]. bars 는 prepare() 완료 상태.

    rules 집합 중 RULE_ORDER 순서로 첫 신호를 채택. 세션당 1회, 청산 봉 다음부터 재판정.
    """
    if ctx is None:
        ctx = prepare(bars)
    trades, used, i = [], set(), max(i_from, 70)
    week_pnl = {}
    while i < i_to:
        b = bars[i]
        h = b["dt"].hour
        close_at = b["dt"] + timedelta(hours=1)
        sess = sess_of(close_at)
        wk = sess.isocalendar()[:2]
        if weekly_limit and week_pnl.get(wk, 0.0) <= -3_000_000 / PT_KRW:
            i += 1
            continue
        hours = (22, 23) if at01 else (22, 23, 0)   # 01시 청산 모드에서는 00시봉(01:00 진입) 판정 제외
        if h in hours and sess not in used and not (h == 22 and lower is None) and i + 2 < len(bars):
            sig = judge(bars, ctx, i)
            pick = next(((r, sig[r]) for r in RULE_ORDER if r in rules and r in sig), None)
            if pick:
                rule, side = pick
                atr = b["atr14"]
                if lower is not None:
                    px = lower.price_at(close_at + timedelta(minutes=30) if h == 22 else close_at)
                    if px is None or abs(px - b["close"]) > max(15.0, 0.3 * atr):
                        i += 1
                        continue   # 실전과 같은 '묵은 신호' 스킵
                sl_pts = sl_pts_of(atr)
                if h == 22:
                    # 실제 주문은 23:30 → 그 가격으로 진입하고, 23:30~24:00 은 하위봉으로 추적
                    entry = bot.round_tick(px)
                    sl = bot.round_tick(entry - sl_pts) if side == "LONG" else bot.round_tick(entry + sl_pts)
                    pre = lower.between(close_at + timedelta(minutes=30), close_at + timedelta(hours=1))
                    if rule == "bitgak" and BITGAK["exit"]:
                        j, pnl = run_exit_bitgak(bars, i + 2, side, entry, sl, pre=pre)
                    else:
                        j, pnl = run_exit(bars, i + 2, side, entry, sl, False, pre=pre, freeze_after_01=freeze_after_01,
                                         tp_pts=tp_pts, at01=at01, trail=trail)
                else:
                    entry = bot.round_tick(b["close"])
                    sl = bot.round_tick(entry - sl_pts) if side == "LONG" else bot.round_tick(entry + sl_pts)
                    if rule == "bitgak" and BITGAK["exit"]:
                        j, pnl = run_exit_bitgak(bars, i + 1, side, entry, sl)
                    else:
                        j, pnl = run_exit(bars, i + 1, side, entry, sl, False, freeze_after_01=freeze_after_01,
                                          tp_pts=tp_pts, at01=at01, trail=trail)
                trades.append({"dt": close_at, "side": side, "pnl": pnl, "rule": rule, "bar_i": i})
                week_pnl[wk] = week_pnl.get(wk, 0.0) + (pnl - 0.25)
                used.add(sess)
                i = max(j, i + 1)   # 청산 봉 마감 시점도 실전처럼 다시 판정
                continue
        i += 1
    return trades


def stats(trades):
    n = len(trades)
    if not n:
        return {"n": 0}
    pnl = [t["pnl"] for t in trades]
    wins = [x for x in pnl if x > 0]
    loss = [x for x in pnl if x <= 0]
    eq = peak = mdd = 0.0
    for x in pnl:
        eq += x
        peak = max(peak, eq)
        mdd = min(mdd, eq - peak)
    months = defaultdict(float)
    for t in trades:
        months[t["dt"].strftime("%Y-%m")] += t["pnl"]
    net_pt = sum(pnl)
    return {
        "n": n, "win": len(wins) / n * 100.0,
        "pf": (sum(wins) / -sum(loss)) if loss and sum(loss) < 0 else float("inf"),
        "net_pt": net_pt, "net_krw": int(round(net_pt * PT_KRW - n * FEE_KRW)),
        "mdd": mdd, "month_avg": net_pt / max(1, len(months)),
        "worst": min(months.items(), key=lambda kv: kv[1]),
    }


def combos():
    """기준 = 실전 기본 규칙(bot.H1_RULES, config.json 반영). 빼기·더하기 조합은 기준 기준으로 만든다."""
    base = frozenset(bot.H1_RULES)
    num = iter("②③④⑤⑥⑦⑧")
    names = " · ".join(r for r in RULE_ORDER if r in base)
    rows = [(f"① 실전 기본 {len(base)}종(기준: {names})", base)]
    for r in RULE_ORDER:
        if r in base and len(base) > 1:
            rows.append((f"{next(num)} {r} 제외", base - {r}))
    for r in RULE_ORDER:
        if r not in base:
            rows.append((f"{next(num)} {r} 추가(참고)", base | {r}))
    if base != {"larry"}:
        rows.append((f"{next(num)} larry 단독", frozenset({"larry"})))
    return rows


def _fmt(s):
    if not s.get("n"):
        return ["0회", "-", "-", "-", "-", "-", "-"]
    pf = "inf" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
    return [f"{s['n']}회", f"{s['win']:.1f}%", pf, f"{s['net_pt']:+.1f}pt / {s['net_krw']:+,}원",
            f"{s['mdd']:.1f}pt", f"{s['month_avg']:+.1f}pt", f"{s['worst'][0]} {s['worst'][1]:+.1f}pt"]


def table(results):
    """results: [(label, stats)] -> markdown (COLLABORATION.md 3장 항목, 조합이 행)."""
    out = ["| 조합 | 거래 횟수 | 승률 | PF | 순손익(pt / 원, 수수료 차감) | MDD | 월평균 | 최악 월 |",
           "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for label, s in results:
        out.append("| " + label + " | " + " | ".join(_fmt(s)) + " |")
    return "\n".join(out)


def rule_breakdown(trades):
    out = ["| 규칙 | 거래 수 | 승률 | 순손익(원, 수수료 차감) |", "| --- | --- | --- | --- |"]
    for r in RULE_ORDER:
        ts = [t for t in trades if t["rule"] == r]
        if not ts:
            out.append(f"| {r} | 0회 | - | - |")
            continue
        w = sum(1 for t in ts if t["pnl"] > 0) / len(ts) * 100.0
        krw = int(round(sum(t["pnl"] for t in ts) * PT_KRW - len(ts) * FEE_KRW))
        out.append(f"| {r} | {len(ts)}회 | {w:.1f}% | {krw:+,}원 |")
    return "\n".join(out)


def run(bars, lower, lo, hi, freeze_after_01=False, tp_pts=None, weekly_limit=False, at01=None, trail=None):
    ctx = prepare(bars)
    i_from = next((i for i, b in enumerate(bars) if b["dt"] >= lo), len(bars))
    i_to = next((i for i, b in enumerate(bars) if b["dt"] >= hi), len(bars))
    results, base = [], []
    for label, rules in combos():
        tr = simulate(bars, i_from, i_to, rules, lower, ctx, freeze_after_01=freeze_after_01, tp_pts=tp_pts, weekly_limit=weekly_limit,
                      at01=at01, trail=trail)
        if not base:
            base = tr
        results.append((label, stats(tr)))
    lines = [f"구간: {lo:%Y-%m-%d} ~ {hi:%Y-%m-%d} · 봉 {i_to - i_from}개 (워밍업 포함 전체 {len(bars)}개)"]
    if lower is None:
        lines.append("※ 하위 봉(--lower) 없음: 23:30 판정이 필요한 22시봉 판정은 모든 조합에서 제외했습니다.")
    if freeze_after_01 or tp_pts is not None or weekly_limit or at01 or trail:
        lines.append(f"※ 현실 제약 모드: freeze_after_01={freeze_after_01}, tp_pts={tp_pts}, weekly_limit={weekly_limit}, "
                     f"at01={at01}, trail={trail}")
    mid = bars[(i_from + i_to) // 2]["dt"] if i_to > i_from else lo
    halves = ["| 조합 | 전반 순손익(원) | 후반 순손익(원) | ①과 다른 거래 수 |", "| --- | --- | --- | --- |"]
    base_keys = {(t["dt"], t["side"]) for t in base}
    for label, rules in combos():
        tr = simulate(bars, i_from, i_to, rules, lower, ctx, freeze_after_01=freeze_after_01, tp_pts=tp_pts, weekly_limit=weekly_limit,
                      at01=at01, trail=trail)
        h1 = stats([t for t in tr if t["dt"] < mid])
        h2 = stats([t for t in tr if t["dt"] >= mid])
        diff = len({(t["dt"], t["side"]) for t in tr} ^ base_keys)
        halves.append(f"| {label} | {h1.get('net_krw', 0):+,}원 | {h2.get('net_krw', 0):+,}원 | {diff}건 |")
    lines += [table(results), "", "[① 조합 규칙별 기여]", rule_breakdown(base), "",
              "[① 조합 규칙별 기여 — 전반 구간만 (채택 후보는 이 표로 1개만 미리 정함)]",
              rule_breakdown([t for t in base if t["dt"] < mid]), "",
              f"[전반·후반 일관성 — 조합 {len(combos())}개 중 최고를 고르는 다중비교 편향 점검]", "\n".join(halves),
              "※ 채택 후보는 미리 1개만 정하고, 전반·후반 모두 ①보다 나을 때만 채택을 권장합니다."]
    return "\n".join(lines), results, base


def split_at01_report(bars, lower, lo, hi):
    """진단: 실전 기본 규칙 + freeze_after_01 거래를 01:00 시점 상태로 3그룹 분류해 01:00 이후 손익을 본다."""
    ctx = prepare(bars)
    i_from = next((i for i, b in enumerate(bars) if b["dt"] >= lo), len(bars))
    i_to = next((i for i, b in enumerate(bars) if b["dt"] >= hi), len(bars))
    rules = combos()[0][1]
    full = simulate(bars, i_from, i_to, rules, lower, ctx, freeze_after_01=True)
    # 같은 거래를 01:00 종가에 끊었을 때의 손익(= 01:00 까지 손익)과 보호 여부를 다시 계산
    cut = {(t["dt"], t["side"]): t for t in simulate(bars, i_from, i_to, rules, lower, ctx, freeze_after_01=True, at01="exit")}
    groups = {"00시봉 진입(01:00)": [], "01:00 보호됨(본절·추적)": [], "01:00 미보호": [], "01:00 전 청산": []}
    for t in full:
        if t["dt"].hour == 1:
            groups["00시봉 진입(01:00)"].append((t, None))
            continue
        c = cut.get((t["dt"], t["side"]))
        if c is None:
            continue
        st_be = _be_at01(bars, t, lower)
        key = "01:00 전 청산" if st_be is None else ("01:00 보호됨(본절·추적)" if st_be else "01:00 미보호")
        groups[key].append((t, c))
    out = ["[진단: 01:00 시점 상태별 손익 — freeze_after_01, 실전 기본 규칙]",
           "| 그룹 | 건수 | 최종 순손익(원) | 01:00까지 손익(pt) | 01:00 이후 손익(pt) |", "| --- | --- | --- | --- | --- |"]
    for k, rows in groups.items():
        fin = sum(t["pnl"] for t, _ in rows)
        krw = int(round(fin * PT_KRW - len(rows) * FEE_KRW))
        upto = sum(c["pnl"] for _, c in rows if c is not None) if k != "00시봉 진입(01:00)" else 0.0
        after = fin - upto
        out.append(f"| {k} | {len(rows)}회 | {krw:+,}원 | {upto:+.1f}pt | {after:+.1f}pt |")
    return "\n".join(out)


def _be_at01(bars, t, lower):
    """거래 t 의 01:00 시점 보호(be) 여부. 01:00 전에 끝났으면 None."""
    i = t["bar_i"]
    h = bars[i]["dt"].hour
    side = t["side"]
    if h == 22:
        close_at = bars[i]["dt"] + timedelta(hours=1)
        entry = bot.round_tick(lower.price_at(close_at + timedelta(minutes=30)))
        pre = lower.between(close_at + timedelta(minutes=30), close_at + timedelta(hours=1))
        i0 = i + 2
    else:
        entry = bot.round_tick(bars[i]["close"])
        pre, i0 = [], i + 1
    sl_pts = sl_pts_of(bars[i]["atr14"])
    st = {"sl": bot.round_tick(entry - sl_pts) if side == "LONG" else bot.round_tick(entry + sl_pts), "peak": entry, "be": False}
    for b in pre:
        if _step(b, side, entry, st, False) is not None:
            return None
    t0 = bars[i0]["dt"]
    for k in range(i0, len(bars)):
        if _step(bars[k], side, entry, st, False) is not None:
            return None
        if bars[k]["dt"].hour == 0 and bars[k]["dt"] - t0 <= timedelta(hours=2):
            return st["be"]
    return None


def configure_bitgak(spec, exit_spec="150,70,50"):
    """--bitgak 설정. spec=None 이면 끈다(기존 동작)."""
    global BITGAK, RULE_ORDER
    if spec is None:
        BITGAK = None
        RULE_ORDER = tuple(r for r in RULE_ORDER if r != "bitgak")
        return
    k, w, r = (int(x) for x in spec.split(","))
    ex = None if exit_spec == "base" else tuple(float(x) for x in exit_spec.split(","))
    BITGAK = {"k": k, "w": w, "r": r, "exit": ex}
    if "bitgak" not in RULE_ORDER:
        RULE_ORDER = RULE_ORDER + ("bitgak",)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--lower", help="같은 기간 1분/5분봉 CSV. 있으면 22시봉의 23:30 판정과 00:00·01:00 현재가를 재현")
    ap.add_argument("--freeze-after-01", action="store_true", help="01:00 이후(창구 밖) 본절·추적 손절선 이동 중단")
    ap.add_argument("--tp", type=float, default=None, help="고정 익절 목표가(pt)")
    ap.add_argument("--weekly-limit", action="store_true", help="주간 -300만 원 손실 한도 잠금 반영")
    ap.add_argument("--at01", choices=("protect_or_close",), help="01:00(00시봉 종가) 시점: 본절 미도달이면 청산, 도달이면 유지. 00시봉 판정 제외 (= 실전 C안 기본값)")
    ap.add_argument("--exit-at-01", action="store_true", help="01:00(00시봉 종가)에 무조건 청산. 00시봉 판정 제외")
    ap.add_argument("--trail", help="증권사 서버 측 1단계 트레일링 'ACT,DIST'(pt). 예: 90,40")
    ap.add_argument("--split-at01", action="store_true", help="진단: --freeze-after-01 거래를 01:00 시점 보호/미보호/00시봉 진입 3그룹으로 나눠 출력")
    ap.add_argument("--bitgak", nargs="?", const="3,48,24", metavar="K,W,R",
                    help="[백테스트 전용] 상태형 앵커 빗각 규칙을 마지막 순위로 추가한 조합을 표에 넣는다. 기본 3,48,24")
    ap.add_argument("--bitgak-exit", default="150,70,50", metavar="ACT,DIST,BE",
                    help="빗각 거래 전용 청산(창구 봉에서만 이동). 'base' 면 4종과 같은 TR90/40·C안. 기본 150,70,50")
    args = ap.parse_args(argv)
    configure_bitgak(args.bitgak, args.bitgak_exit)
    bars = load_csv(args.csv)
    lower = Lower(load_csv(args.lower)) if args.lower else None
    lo = datetime.strptime(args.d_from, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_from else bars[0]["dt"]
    hi = datetime.strptime(args.d_to, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_to else bars[-1]["dt"] + timedelta(hours=1)
    at01 = "exit" if args.exit_at_01 else args.at01
    trail = tuple(float(x) for x in args.trail.split(",")) if args.trail else None
    text, _, _ = run(bars, lower, lo, hi, freeze_after_01=args.freeze_after_01, tp_pts=args.tp, weekly_limit=args.weekly_limit,
                     at01=at01, trail=trail)
    if args.split_at01:
        text += "\n\n" + split_at01_report(bars, lower, lo, hi)
    print(text)
    return text


if __name__ == "__main__":
    main()
