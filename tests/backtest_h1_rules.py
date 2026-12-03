#!/usr/bin/env python3
"""[가설 H2] 1H 진입 규칙별 성적 비교표 생성기 (Kkomi 실차트 Holdout 용 · 네트워크 불필요).

실행:
    python3 tests/backtest_h1_rules.py nq_1h.csv [--lower nq_5m.csv] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
    python3 tests/backtest_h1_rules.py nq_1h.csv --sunday-fix [...]   # 서머타임 월요일 보정 기존·A·B 3줄 비교
CSV 형식(헤더 필수, KST 봉 시작 시각): time,open,high,low,close[,volume]

실전(nasdaq_smart_signal.process_1h_dayswing) 판정 순서: prevday_break -> ema20_pullback -> daily_sr -> larry.
조합(표의 행): 1) 4개 모두(기준)  2~5) 각 규칙 하나씩 뺀 4개 조합  6) larry 단독.

공통 조건 (COLLABORATION.md 3장): NQ 1계약, 1pt = 26,800원, 왕복 수수료 6,700원, 세션(-8h)당 1회,
손절 min(90, max(45, round(ATR14x1.1))) · +35pt 본절(entry±5) · +80pt 부터 peak∓35 추적 · 목표가 청산 없음,
같은 1H 봉 안에서는 손절 먼저(보수적).

판정 시각: 22시봉 마감 = 23:30(창구 오픈, 현재가는 --lower price_at 필요), 23시봉 = 00:00, 00시봉 = 01:00.
--lower 가 없으면 22시봉 판정은 뺀다(낙관 편향 방지).

[근사 주의] daily_sr 는 실전(Yahoo 일봉 - basis_offset)과 달리, 같은 CSV(CFD 가격 공간)의 1H 봉을
세션(dt-8h, --sunday-fix 비교 시 off/merge/skip 별 h1_day_key) 일봉으로 묶어 계산한 근사다. 규칙은 get_past_daily_sr_levels 와 동일(현재 세션 이전 일봉 중
최근 5일 최고/최저 + 최근 60일 2-2 스윙 고/저). 실전과 레벨이 수 pt 다를 수 있다.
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
    """진입 1회 제한 세션 = 실전 s_date (KST-8h)."""
    return (dt - timedelta(hours=8)).date()


SUNDAY_FIX = "off"   # 실전 PREVDAY_SUNDAY_FIX 와 같은 뜻 (off / merge / skip). --sunday-fix 로 비교


def day_of(dt):
    """전일 고저·일봉 S/R 의 '하루' = 실전 h1_day_key 와 동일."""
    return bot.h1_day_key(dt, SUNDAY_FIX)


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
        s = day_of(b["dt"])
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


def _step(b, side, entry, st, partial):
    """봉 1개 처리. st = {sl, peak, be}. 청산이면 손익 pt, 아니면 None. 봉 안에서는 손절 먼저(보수적).

    갭으로 손절선을 넘겨 시작하면 시가 체결(실전도 그 가격으로 기록)."""
    sl = st["sl"]
    if side == "LONG" and b["low"] <= sl:
        return min(b["open"], sl) - entry
    if side == "SHORT" and b["high"] >= sl:
        return entry - max(b["open"], sl)
    fav = b["close"] if partial else (b["high"] if side == "LONG" else b["low"])
    st["peak"] = max(st["peak"], fav) if side == "LONG" else min(st["peak"], fav)
    gain = (st["peak"] - entry) if side == "LONG" else (entry - st["peak"])
    if gain >= 80.0:
        st["sl"] = max(sl, bot.round_tick(st["peak"] - 35.0)) if side == "LONG" else min(sl, bot.round_tick(st["peak"] + 35.0))
    elif gain >= 35.0 and not st["be"]:
        be = bot.round_tick(entry + 5.0) if side == "LONG" else bot.round_tick(entry - 5.0)
        st["sl"] = max(sl, be) if side == "LONG" else min(sl, be)
        st["be"] = True
    return None


def run_exit(bars, i0, side, entry, sl, first_bar_partial, pre=None):
    """(pre 하위봉 →) i0 봉부터 청산까지 추적. (청산 봉 index, 손익 pt).

    pre: 진입 직후 남은 1H 구간의 하위봉(예: 22시봉 신호를 23:30 진입 → 23:30~24:00 5분봉).
         여기서 청산되면 청산 봉 index 는 i0 - 1."""
    st = {"sl": sl, "peak": entry, "be": False}
    for b in pre or []:
        r = _step(b, side, entry, st, False)
        if r is not None:
            return i0 - 1, r
    for i in range(i0, len(bars)):
        r = _step(bars[i], side, entry, st, first_bar_partial and i == i0)
        if r is not None:
            return i, r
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
        sd = day_of(b["dt"])
        if sd not in day_hl:
            day_hl[sd] = [b["high"], b["low"]]
            order.append(sd)
        else:
            day_hl[sd][0] = max(day_hl[sd][0], b["high"])
            day_hl[sd][1] = min(day_hl[sd][1], b["low"])
    return win, day_hl, order


def judge(bars, ctx, i):
    """i 번 봉 마감 시점의 규칙 판정 (과거·현재 봉만 사용). 켜진 규칙 필터는 호출 측. -> {rule: side}."""
    win, day_hl, order = _window_view(bars, i)
    b, p = win[-1], win[-2]
    c = b["close"]
    s = day_of(b["dt"])
    out = {}
    if len(order) >= 2 and not (SUNDAY_FIX == "skip" and order[-2].weekday() == 6):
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
    rng = p["high"] - p["low"]
    st = int(b.get("supertrend_dir", 1))
    if c > b["open"] + 0.5 * rng and st == 1:
        out["larry"] = "LONG"
    elif c < b["open"] - 0.5 * rng and st == -1:
        out["larry"] = "SHORT"
    return out


def simulate(bars, i_from, i_to, rules, lower=None, ctx=None):
    """-> list[{dt(진입 판정 시각), side, pnl(pt), rule, bar_i(판정 봉 index)}]. bars 는 prepare() 완료 상태.

    rules 집합 중 RULE_ORDER 순서로 첫 신호를 채택. 세션당 1회, 청산 봉 다음부터 재판정.
    """
    if ctx is None:
        ctx = prepare(bars)
    trades, used, i = [], set(), max(i_from, 70)
    while i < i_to:
        b = bars[i]
        h = b["dt"].hour
        close_at = b["dt"] + timedelta(hours=1)
        sess = sess_of(close_at)
        if h in (22, 23, 0) and sess not in used and not (h == 22 and lower is None) and i + 2 < len(bars):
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
                    j, pnl = run_exit(bars, i + 2, side, entry, sl, False, pre=pre)
                else:
                    entry = bot.round_tick(b["close"])
                    sl = bot.round_tick(entry - sl_pts) if side == "LONG" else bot.round_tick(entry + sl_pts)
                    j, pnl = run_exit(bars, i + 1, side, entry, sl, False)
                trades.append({"dt": close_at, "side": side, "pnl": pnl, "rule": rule, "bar_i": i})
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
    full = frozenset(RULE_ORDER)
    rows = [("① 4개 모두(기준)", full)]
    for n, r in enumerate(RULE_ORDER):
        rows.append((f"{'②③④⑤'[n]} {r} 제외", full - {r}))
    rows.append(("⑥ larry 단독", frozenset({"larry"})))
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


def run(bars, lower, lo, hi):
    ctx = prepare(bars)
    i_from = next((i for i, b in enumerate(bars) if b["dt"] >= lo), len(bars))
    i_to = next((i for i, b in enumerate(bars) if b["dt"] >= hi), len(bars))
    results, base = [], []
    for label, rules in combos():
        tr = simulate(bars, i_from, i_to, rules, lower, ctx)
        if not base:
            base = tr
        results.append((label, stats(tr)))
    lines = [f"구간: {lo:%Y-%m-%d} ~ {hi:%Y-%m-%d} · 봉 {i_to - i_from}개 (워밍업 포함 전체 {len(bars)}개)"]
    if lower is None:
        lines.append("※ 하위 봉(--lower) 없음: 23:30 판정이 필요한 22시봉 판정은 모든 조합에서 제외했습니다.")
    mid = bars[(i_from + i_to) // 2]["dt"] if i_to > i_from else lo
    halves = ["| 조합 | 전반 순손익(원) | 후반 순손익(원) | ①과 다른 거래 수 |", "| --- | --- | --- | --- |"]
    base_keys = {(t["dt"], t["side"]) for t in base}
    for label, rules in combos():
        tr = simulate(bars, i_from, i_to, rules, lower, ctx)
        h1 = stats([t for t in tr if t["dt"] < mid])
        h2 = stats([t for t in tr if t["dt"] >= mid])
        diff = len({(t["dt"], t["side"]) for t in tr} ^ base_keys)
        halves.append(f"| {label} | {h1.get('net_krw', 0):+,}원 | {h2.get('net_krw', 0):+,}원 | {diff}건 |")
    lines += [table(results), "", "[① 조합 규칙별 기여]", rule_breakdown(base), "",
              "[전반·후반 일관성 — 조합 6개 중 최고를 고르는 다중비교 편향 점검]", "\n".join(halves),
              "※ 채택 후보는 미리 1개만 정하고, 전반·후반 모두 ①보다 나을 때만 채택을 권장합니다."]
    return "\n".join(lines), results, base


SUNDAY_FIX_ROWS = (("기존 (off)", "off"), ("A안 월요일 합치기 (merge)", "merge"), ("B안 일요일 전일이면 쉼 (skip)", "skip"))


def run_sunday_fix(bars, lower, lo, hi, rules=None):
    """서머타임 월요일 보정 비교: 같은 규칙 조합에서 '하루' 기준만 off/merge/skip 으로 바꿔 3줄 비교표."""
    global SUNDAY_FIX
    rules = frozenset(rules or bot.H1_DEFAULT_RULES)
    saved = SUNDAY_FIX
    results, trades = [], {}
    try:
        for label, mode in SUNDAY_FIX_ROWS:
            SUNDAY_FIX = mode
            work = [dict(b) for b in bars]
            ctx = prepare(work)
            i_from = next((i for i, b in enumerate(work) if b["dt"] >= lo), len(work))
            i_to = next((i for i, b in enumerate(work) if b["dt"] >= hi), len(work))
            tr = simulate(work, i_from, i_to, rules, lower, ctx)
            trades[mode] = tr
            results.append((label, stats(tr)))
    finally:
        SUNDAY_FIX = saved
    base_keys = {(t["dt"], t["side"]) for t in trades["off"]}
    mid = lo + (hi - lo) / 2
    halves = ["| 안 | 전반 순손익(원) | 후반 순손익(원) | 기존과 다른 거래 수 | 그중 월요일 밤 |", "| --- | --- | --- | --- | --- |"]
    for label, mode in SUNDAY_FIX_ROWS:
        tr = trades[mode]
        h1 = stats([t for t in tr if t["dt"] < mid])
        h2 = stats([t for t in tr if t["dt"] >= mid])
        diff = {(t["dt"], t["side"]) for t in tr} ^ base_keys
        mon = sum(1 for d, _ in diff if bot.h1_day_key(d, "off").weekday() == 0)
        halves.append(f"| {label} | {h1.get('net_krw', 0):+,}원 | {h2.get('net_krw', 0):+,}원 | {len(diff)}건 | {mon}건 |")
    lines = [f"[서머타임 월요일 보정 비교] 규칙: {', '.join(r for r in RULE_ORDER if r in rules)}",
             f"구간: {lo:%Y-%m-%d} ~ {hi:%Y-%m-%d}"]
    if lower is None:
        lines.append("※ 하위 봉(--lower) 없음: 23:30 판정이 필요한 22시봉 판정은 모든 줄에서 제외했습니다.")
    lines += [table(results), "", "[전반·후반 일관성]", "\n".join(halves),
              "※ 사전 등록 판정: 순손익(원)이 기존보다 줄면 기각. 차이가 거래 몇 건 수준이면 켜지 않음."]
    return "\n".join(lines), results


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--lower", help="같은 기간 1분/5분봉 CSV. 있으면 22시봉의 23:30 판정과 00:00·01:00 현재가를 재현")
    ap.add_argument("--sunday-fix", action="store_true",
                    help="서머타임 월요일 보정 비교표만 출력: 현재 기본 규칙(H1_DEFAULT_RULES)으로 off(기존)·merge(A)·skip(B) 3줄")
    args = ap.parse_args(argv)
    bars = load_csv(args.csv)
    lower = Lower(load_csv(args.lower)) if args.lower else None
    lo = datetime.strptime(args.d_from, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_from else bars[0]["dt"]
    hi = datetime.strptime(args.d_to, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_to else bars[-1]["dt"] + timedelta(hours=1)
    if args.sunday_fix:
        text, _ = run_sunday_fix(bars, lower, lo, hi)
    else:
        text, _, _ = run(bars, lower, lo, hi)
    print(text)
    return text


if __name__ == "__main__":
    main()
