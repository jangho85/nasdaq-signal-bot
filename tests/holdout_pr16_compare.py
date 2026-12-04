#!/usr/bin/env python3
"""[PR #16] Holdout 3조합 비교표 생성기 — 1년 1H(전체·전반·후반) + 최근 60일(`--lower` 5m).

실행:
    python3 tests/holdout_pr16_compare.py nq_1h_1y.csv --lower nq_5m_60d.csv [--from60 YYYY-MM-DD]

CSV 형식은 tests/backtest_h1_rules.py와 같습니다(KST 봉 시작 시각: time,open,high,low,close[,volume]).

비교 조합(모두 `--at01 protect_or_close` 동일 조건 — 바뀌는 것은 규칙 집합과 추적 수치뿐):
  ① 기준선 main(a7fc461): 3종(prevday_break · ema20_pullback · larry) + TR80/35
  ② 4종(+daily_sr) + TR80/35          → daily_sr 만의 효과
  ③ 신규 PR #16: 4종(+daily_sr) + TR90/40 → TR90/40 만의 효과(② 대비)

1년 구간에는 5m 하위 봉이 없으므로 22시봉(23:30 판정)은 제외됩니다(스크립트 기본 동작과 같음).
최근 60일은 `--lower`로 22시봉까지 재현합니다. 두 구간은 거래 집합이 달라 직접 비교하지 않습니다.
"""
import argparse
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot                  # noqa: E402
import backtest_h1_rules as bt                      # noqa: E402

PT_KRW = bt.PT_KRW
RULES3 = frozenset(("prevday_break", "ema20_pullback", "larry"))
RULES4 = RULES3 | {"daily_sr"}
ROWS = [
    ("① 기준선 main(a7fc461) 3종 · TR80/35", RULES3, (80.0, 35.0)),
    ("② 4종(+daily_sr) · TR80/35", RULES4, (80.0, 35.0)),
    ("③ 신규 PR #16 4종(+daily_sr) · TR90/40", RULES4, (90.0, 40.0)),
]


def _table(rows, title):
    out = [f"### {title}", "",
           "| 조합 | 거래 | 승률 | PF | 순손익(pt) | 순손익(원, 수수료 차감) | MDD(pt / 원) | 월평균(pt) | 최악 월 |",
           "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for label, s in rows:
        if not s.get("n"):
            out.append(f"| {label} | 0회 | - | - | - | - | - | - | - |")
            continue
        pf = "inf" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
        out.append(f"| {label} | {s['n']}회 | {s['win']:.1f}% | {pf} | {s['net_pt']:+.1f} | "
                   f"{s['net_krw']:+,}원 | {s['mdd']:.1f} / {int(s['mdd'] * PT_KRW):+,}원 | "
                   f"{s['month_avg']:+.1f} | {s['worst'][0]} {s['worst'][1]:+.1f}pt |")
    return "\n".join(out)


def _sim(bars, i_from, i_to, rules, lower, ctx, trail):
    bot.H1_TRAIL_START_PTS, bot.H1_TRAIL_GAP_PTS = trail
    return bt.simulate(bars, i_from, i_to, rules, lower, ctx, at01="protect_or_close")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("h1", help="1년 1H CSV")
    ap.add_argument("--lower", help="같은 기간 5분봉 CSV(최근 60일) — 22시봉 23:30 판정 재현")
    ap.add_argument("--from60", default=None, help="60일 구간 시작(YYYY-MM-DD). 기본 = 마지막 봉 60일 전")
    args = ap.parse_args(argv)

    bars = bt.load_csv(args.h1)
    lower = bt.Lower(bt.load_csv(args.lower)) if args.lower else None
    ctx = bt.prepare(bars)
    mid = bars[len(bars) // 2]["dt"]
    lo60 = (datetime.strptime(args.from60, "%Y-%m-%d").replace(tzinfo=bot.KST) if args.from60
            else bars[-1]["dt"].replace(hour=0, minute=0, second=0, microsecond=0))
    if args.from60 is None:
        from datetime import timedelta
        lo60 = lo60 - timedelta(days=60)
    i60 = next(i for i, b in enumerate(bars) if b["dt"] >= lo60)

    blocks = [f"※ 데이터: {args.h1} {len(bars)}봉 {bars[0]['dt']:%Y-%m-%d}~{bars[-1]['dt']:%Y-%m-%d}"
              + (f" · 하위 봉 {args.lower}" if args.lower else " · 하위 봉 없음(22시봉 제외)")]
    full = {label: _sim(bars, 0, len(bars), rules, None, ctx, trail) for label, rules, trail in ROWS}
    blocks.append(_table([(l, bt.stats(full[l])) for l, *_ in ROWS], "1년 전체"))
    blocks.append(_table([(l, bt.stats([t for t in full[l] if t["dt"] < mid])) for l, *_ in ROWS],
                         f"1년 전반 (~{mid:%Y-%m-%d})"))
    blocks.append(_table([(l, bt.stats([t for t in full[l] if t["dt"] >= mid])) for l, *_ in ROWS],
                         f"1년 후반 ({mid:%Y-%m-%d}~)"))
    d60 = {label: _sim(bars, i60, len(bars), rules, lower, ctx, trail) for label, rules, trail in ROWS}
    blocks.append(_table([(l, bt.stats(d60[l])) for l, *_ in ROWS],
                         f"최근 60일 ({bars[i60]['dt']:%Y-%m-%d}~, {'--lower 적용' if lower else '하위 봉 없음'})"))
    blocks.append("[③ 신규 조합 규칙별 기여 — 1년]\n" + bt.rule_breakdown(full[ROWS[2][0]]))
    blocks.append("[① 기준선 규칙별 기여 — 1년]\n" + bt.rule_breakdown(full[ROWS[0][0]]))
    print("\n\n".join(blocks))


if __name__ == "__main__":
    main()
