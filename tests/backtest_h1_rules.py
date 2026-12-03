#!/usr/bin/env python3
"""[가설 H2] 1H 진입 규칙별 성적 비교표 생성기 (Kkomi 실차트 Holdout 용 · 네트워크 불필요).

실행:
    python3 tests/backtest_h1_rules.py nq_1h.csv [--lower nq_5m.csv] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
CSV 형식(헤더 필수, KST 봉 시작 시각): time,open,high,low,close[,volume]

실전(nasdaq_smart_signal.process_1h_dayswing) 판정 순서: prevday_break -> ema20_pullback -> daily_sr -> larry.
조합(표의 행): 1) 4개 모두(기준)  2~5) 각 규칙 하나씩 뺀 4개 조합  6) larry 단독.

공통 조건 (COLLABORATION.md 3장): NQ 1계약, 1pt = 26,800원, 왕복 수수료 6,700원, 세션(-8h)당 1회,
손절 min(90, max(45, round(ATR14x1.1))) · +35pt 본절(entry±5) · +80pt 부터 peak∓35 추적 · 목표가 청산 없음,
같은 1H 봉 안에서는 손절 먼저(보수적).

판정 시각: 22시봉 마감 = 23:30(창구 오픈, 현재가는 --lower price_at 필요), 23시봉 = 00:00, 00시봉 = 01:00.
--lower 가 없으면 22시봉 판정은 뺀다(낙관 편향 방지).

[근사 주의] daily_sr 는 실전(Yahoo 일봉 - basis_offset)과 달리, 같은 CSV(CFD 가격 공간)의 1H 봉을
세션(dt-8h) 일봉으로 묶어 계산한 근사다. 규칙은 get_past_daily_sr_levels 와 동일(현재 세션 이전 일봉 중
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


def run_exit(bars, i0, side, entry, sl, first_bar_partial):
    """i0 봉부터 청산까지 1H 봉으로 추적. (청산 봉 index, 손익 pt). 같은 봉 안에서는 손절 먼저."""
    peak = entry
    be_done = False
    for i in range(i0, len(bars)):
        b = bars[i]
        adverse = b["low"] if side == "LONG" else b["high"]
        fav = (b["close"] if first_bar_partial and i == i0 else (b["high"] if side == "LONG" else b["low"]))
        if (side == "LONG" and adverse <= sl) or (side == "SHORT" and adverse >= sl):
            return i, (sl - entry) if side == "LONG" else (entry - sl)
        peak = max(peak, fav) if side == "LONG" else min(peak, fav)
        gain = (peak - entry) if side == "LONG" else (entry - peak)
        if gain >= 80.0:
            sl = max(sl, bot.round_tick(peak - 35.0)) if side == "LONG" else min(sl, bot.round_tick(peak + 35.0))
        elif gain >= 35.0 and not be_done:
            be = bot.round_tick(entry + 5.0) if side == "LONG" else bot.round_tick(entry - 5.0)
            sl = max(sl, be) if side == "LONG" else min(sl, be)
            be_done = True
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


def judge(bars, ctx, i):
    """i 번 봉 마감 시점의 규칙 판정 (과거·현재 봉만 사용). 켜진 규칙 필터는 호출 측. -> {rule: side} 판정 순서대로."""
    b, p = bars[i], bars[i - 1]
    c = b["close"]
    s = sess_of(b["dt"])
    ds = ctx["sessions"]
    out = {}
    idx = ctx.setdefault("_idx", {})
    if not idx:
        idx.update({d: n for n, d in enumerate(ds)})
    k = idx[s]
    if k >= 1:
        prev_hi, prev_lo = ctx["day_hl"][ds[k - 1]]
        pc = p["close"]
        if pc <= prev_hi and c > prev_hi and b["h_e20"] > b["h_e60"]:
            out["prevday_break"] = "LONG"
        elif pc >= prev_lo and c < prev_lo and b["h_e20"] < b["h_e60"]:
            out["prevday_break"] = "SHORT"
    if b["h_e20"] > b["h_e60"] and b["low"] <= b["h_e20"] + 15.0 and c > b["h_e20"] and c > b["open"]:
        out["ema20_pullback"] = "LONG"
    elif b["h_e20"] < b["h_e60"] and b["high"] >= b["h_e20"] - 15.0 and c < b["h_e20"] and c < b["open"]:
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
        if h in (22, 23, 0) and sess not in used and not (h == 22 and lower is None) and i + 1 < len(bars):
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
                entry = bot.round_tick(b["close"])
                sl_pts = sl_pts_of(atr)
                sl = bot.round_tick(entry - sl_pts) if side == "LONG" else bot.round_tick(entry + sl_pts)
                j, pnl = run_exit(bars, i + 1, side, entry, sl, h == 22)
                trades.append({"dt": close_at, "side": side, "pnl": pnl, "rule": rule, "bar_i": i})
                used.add(sess)
                i = j + 1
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
    lines += [table(results), "", "[① 조합 규칙별 기여]", rule_breakdown(base)]
    return "\n".join(lines), results, base


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--lower", help="같은 기간 1분/5분봉 CSV. 있으면 22시봉의 23:30 판정과 00:00·01:00 현재가를 재현")
    args = ap.parse_args(argv)
    bars = load_csv(args.csv)
    lower = Lower(load_csv(args.lower)) if args.lower else None
    lo = datetime.strptime(args.d_from, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_from else bars[0]["dt"]
    hi = datetime.strptime(args.d_to, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_to else bars[-1]["dt"] + timedelta(hours=1)
    text, _, _ = run(bars, lower, lo, hi)
    print(text)
    return text


if __name__ == "__main__":
    main()
