#!/usr/bin/env python3
"""[가설 H1] 1H 래리 — 기존(봉 마감 종가 진입) vs 신규(봉 시작 스톱 예약) 비교표 생성기.

Kkomi 실차트 Holdout 용. 네트워크 없이 1시간봉 CSV 하나로 두 안을 같은 조건으로 돌린다.

CSV 형식 (헤더 필수, 시각은 KST 봉 시작 시각):
    time,open,high,low,close[,volume]
    2025-12-01 23:00:00,21000.25,21040.5,20990.0,21030.75,1234

실행:
    python3 tests/backtest_larry_intrabar.py nq_1h.csv --from 2026-06-01 --to 2026-12-01
    (--from/--to 로 Holdout 구간만 판정 · 지표 워밍업에는 그 이전 봉도 사용)

공통 조건 (COLLABORATION.md 3장):
  · NQ 1계약, 1pt = 26,800원, 왕복 수수료 6,700원
  · 세션(-8h 기준)당 1회, 실전 창구 23:30~01:00 KST
  · 손절 ATR14×1.1 (45~90pt) · +35pt 본절(+5) · +80pt 부터 -35pt 추적 · 목표가 청산 없음(봇 추적과 동일)
  · 같은 1H 봉 안에서 손절과 유리한 움직임이 겹치면 '손절 먼저'(보수적 순서)
  · 진입 봉: 체결 이후의 불리한 극값으로 손절 판정, 유리한 극값은 종가까지만 인정

기존안(A): 23:30(22시봉), 00:00(23시봉), 01:00(00시봉) 마감 시 종가 > 시가 + 0.5×직전봉 레인지 & ST=1 → 종가 진입 (숏 대칭)
신규안(B): 23시봉·00시봉 시작 시 시가 ± 0.5×직전봉 레인지 스톱, 방향 = 직전 마감봉 ST.
          23시봉은 23:30 예약 → 그때 이미 스톱을 지났으면 스킵(실전과 동일), 23:30~24:00 터치만 체결.
  ※ 23:30 판정(A의 22시봉, B의 23시봉)은 1H 봉만으로 재현할 수 없어 --lower(1분/5분봉 CSV)가 필요하다.
    없으면 그 봉들은 양쪽 모두 판정에서 뺀다(어느 쪽도 낙관적으로 부풀리지 않도록).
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


def load_csv(path):
    bars = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            dt = datetime.strptime(r["time"][:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=bot.KST)
            bars.append({"dt": dt, "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                         "close": float(r["close"]), "volume": float(r.get("volume") or 1.0)})
    bars.sort(key=lambda b: b["dt"])
    return bars


def prepare(bars):
    bot.compute_indicators(bars)
    trs = []
    for i, b in enumerate(bars):
        pc = bars[i - 1]["close"] if i else b["close"]
        trs.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
        b["atr14"] = sum(trs[-14:]) / min(len(trs), 14)


def sess_of(dt):
    return (dt - timedelta(hours=8)).date()


def run_exit(bars, i0, side, entry, sl, first_bar_partial):
    """i0 봉부터 청산까지 1H 봉으로 추적. (청산 봉 index, 손익 pt)."""
    peak = entry
    be_done = False
    for i in range(i0, len(bars)):
        b = bars[i]
        adverse = b["low"] if side == "LONG" else b["high"]
        fav = (b["close"] if first_bar_partial and i == i0 else (b["high"] if side == "LONG" else b["low"]))
        # 1) 보수적: 이 봉의 불리한 극값이 현재 손절을 먼저 친다고 본다
        if (side == "LONG" and adverse <= sl) or (side == "SHORT" and adverse >= sl):
            return i, (sl - entry) if side == "LONG" else (entry - sl)
        # 2) 그 다음 유리한 극값으로 고점·손절 갱신 (다음 봉부터 적용)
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
    """하위 봉(1분·5분) — 23:30 시점 가격과 구간 터치를 재현한다(없으면 해당 봉은 판정에서 뺀다)."""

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

    def touched(self, t_from, t_to, level, side):
        lo, hi = bisect.bisect_left(self.ts, t_from), bisect.bisect_left(self.ts, t_to)
        seg = self.bars[lo:hi]
        if not seg:
            return None
        return any((b["high"] >= level) if side == "LONG" else (b["low"] <= level) for b in seg)


def strat_a(bars, i_from, i_to, lower=None):
    """기존: 마감 확인 후 종가 진입. 판정 = 봉 마감 시각(22시봉만 창구가 열리는 23:30).

    22시봉: 실전은 23:30 현재가로 진입하고, 마감가에서 max(15, 0.3×ATR) 넘게 벗어나면 스킵한다.
    하위 봉이 있으면 그대로 재현하고, 없으면 22시봉은 판정에서 뺀다(낙관 편향 방지).
    """
    trades, used, i = [], set(), max(i_from, 70)
    while i < i_to:
        b, p = bars[i], bars[i - 1]
        close_at = b["dt"] + timedelta(hours=1)
        if b["dt"].hour in (22, 23, 0) and sess_of(close_at) not in used and not (b["dt"].hour == 22 and lower is None):
            rng = p["high"] - p["low"]
            st = int(b.get("supertrend_dir", 0))
            side = None
            if b["close"] > b["open"] + 0.5 * rng and st == 1:
                side = "LONG"
            elif b["close"] < b["open"] - 0.5 * rng and st == -1:
                side = "SHORT"
            if side and i + 1 < len(bars):
                sl_pts = bot.h1_sl_pts(b["atr14"])
                entry, partial = bot.round_tick(b["close"]), False
                if b["dt"].hour == 22:
                    px = lower.price_at(close_at + timedelta(minutes=30))
                    if px is None or abs(px - b["close"]) > max(15.0, 0.3 * b["atr14"]):
                        i += 1
                        continue   # 실전과 같은 '묵은 신호' 스킵
                    entry, partial = bot.round_tick(px), True
                sl = entry - sl_pts if side == "LONG" else entry + sl_pts
                j, pnl = run_exit(bars, i + 1, side, entry, sl, partial)
                trades.append({"dt": close_at, "side": side, "pnl": pnl})
                used.add(sess_of(close_at))
                i = j + 1
                continue
        i += 1
    return trades


def strat_b(bars, i_from, i_to, lower=None):
    """신규: 23시봉(23:30 예약)·00시봉(00:00 예약) 스톱, 그 봉 안에서만 유효.

    23시봉: 23:30 현재가가 이미 스톱을 지났으면 실전처럼 스킵, 아니면 23:30~24:00 터치만 체결.
    하위 봉이 없으면 23:00~23:30 경로를 알 수 없으므로 23시봉은 판정에서 뺀다(낙관 편향 방지).
    """
    trades, used, i = [], set(), max(i_from, 70)
    while i < i_to:
        b, p = bars[i], bars[i - 1]
        h = b["dt"].hour
        if h in bot.LARRY_ARM_HOURS and sess_of(b["dt"]) not in used and p["dt"] == b["dt"] - timedelta(hours=1) \
                and not (h == 23 and lower is None):
            lv = bot.larry_stop_levels(b["open"], p["high"], p["low"], int(p.get("supertrend_dir", 0)), p["atr14"])
            if lv:
                if h == 23:
                    arm_t = b["dt"] + timedelta(minutes=30)
                    px = lower.price_at(arm_t)
                    crossed = px is None or (px >= lv["stop"] if lv["dir"] == "LONG" else px <= lv["stop"])
                    hit = (not crossed) and bool(lower.touched(arm_t, b["dt"] + timedelta(hours=1), lv["stop"], lv["dir"]))
                else:
                    hit = b["high"] >= lv["stop"] if lv["dir"] == "LONG" else b["low"] <= lv["stop"]
                if hit:
                    entry = lv["stop"]
                    sl = entry - lv["sl_pts"] if lv["dir"] == "LONG" else entry + lv["sl_pts"]
                    j, pnl = run_exit(bars, i, lv["dir"], entry, sl, True)
                    trades.append({"dt": b["dt"], "side": lv["dir"], "pnl": pnl})
                    used.add(sess_of(b["dt"]))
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
        "worst": min(months.items(), key=lambda kv: kv[1]) if months else ("-", 0.0),
    }


def table(a, b):
    def f(s, k):
        if not s.get("n"):
            return "-"
        v = s.get(k)
        if k == "n":
            return f"{v}회"
        if k == "win":
            return f"{v:.1f}%"
        if k == "pf":
            return f"{v:.2f}"
        if k == "net":
            return f"{s['net_pt']:+.1f}pt / {s['net_krw']:+,}원"
        if k == "mdd":
            return f"{v:.1f}pt"
        if k == "month_avg":
            return f"{v:+.1f}pt"
        return f"{v[0]} {v[1]:+.1f}pt"   # worst
    rows = [("거래 횟수", "n"), ("승률", "win"), ("평균 손익비(PF)", "pf"), ("순손익(pt / 원, 수수료 차감)", "net"),
            ("최대낙폭(MDD)", "mdd"), ("월평균 손익(pt)", "month_avg"), ("최악 월", "worst")]
    out = ["| 항목 | 기존안(종가 진입) | 신규안(스톱 예약) |", "| --- | --- | --- |"]
    for label, k in rows:
        out.append(f"| {label} | {f(a, k)} | {f(b, k)} |")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--lower", help="같은 기간 1분/5분봉 CSV(같은 형식). 있으면 22시봉(A)·23시봉(B)의 23:30 판정을 재현")
    args = ap.parse_args(argv)
    bars = load_csv(args.csv)
    prepare(bars)
    lower = Lower(load_csv(args.lower)) if args.lower else None
    lo = datetime.strptime(args.d_from, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_from else bars[0]["dt"]
    hi = datetime.strptime(args.d_to, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.d_to else bars[-1]["dt"] + timedelta(hours=1)
    i_from = next((i for i, b in enumerate(bars) if b["dt"] >= lo), len(bars))
    i_to = next((i for i, b in enumerate(bars) if b["dt"] >= hi), len(bars))
    a, b = stats(strat_a(bars, i_from, i_to, lower)), stats(strat_b(bars, i_from, i_to, lower))
    print(f"구간: {lo:%Y-%m-%d} ~ {hi:%Y-%m-%d} · 봉 {i_to - i_from}개 (워밍업 포함 전체 {len(bars)}개)")
    if lower is None:
        print("※ 하위 봉(--lower) 없음: 23:30 판정이 필요한 A의 22시봉·B의 23시봉은 양쪽 모두 판정에서 뺐습니다.")
    print(table(a, b))
    return a, b


if __name__ == "__main__":
    main()
