#!/usr/bin/env python3
"""지표 엔진 결과 일치 + 속도 비교 (순수 파이썬 vs NumPy 가속).

사용법:
    cd nasdaq-signal-bot && python3 tests/check_indicator_parity.py [봉수]

- 봇 자체 시세(fetch_tv_bars)로 봉을 받아 두 엔진을 같은 입력에 돌린다.
- ema20/ema60/vwap/adx/avg_vol/atr14/supertrend_dir/rsi2 값을 봉마다 비교한다.
- numpy 가 없으면 "NumPy 없음 → 자동 폴백" 만 출력하고 끝난다(봇은 정상 동작).
"""
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nasdaq_smart_signal as bot  # noqa: E402

KEYS = ("ema20", "ema60", "vwap", "adx", "avg_vol", "atr14", "supertrend_dir", "rsi2")


def _clone(bars):
    return [dict(b) for b in bars]


def _run(fn, bars, repeat=5):
    times = []
    out = None
    for _ in range(repeat):
        work = _clone(bars)
        t0 = time.perf_counter()
        fn(work)
        times.append((time.perf_counter() - t0) * 1000.0)
        out = work
    return out, statistics.median(times)


def main() -> int:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 500
    bars = bot.fetch_tv_bars("5", count)
    if not bars or len(bars) < 70:
        print("시세를 받지 못했습니다. 네트워크/TradingView 상태를 확인하세요.")
        return 2
    print(f"봉 {len(bars)}개 · {bars[0]['dt']} ~ {bars[-1]['dt']}")
    if bot.np is None:
        print("NumPy 없음 → 봇은 순수 파이썬으로 자동 폴백합니다 (결과 동일, 속도만 느림).")
        return 0

    py_bars, py_ms = _run(bot._compute_indicators_py, bars)
    np_bars, np_ms = _run(bot._compute_indicators_np, bars)
    worst = 0.0
    bad = 0
    for i in range(len(bars)):
        for k in KEYS:
            d = abs(float(py_bars[i][k]) - float(np_bars[i][k]))
            worst = max(worst, d)
            if d > 1e-9:
                bad += 1
                if bad <= 5:
                    print(f"  불일치: 봉{i} {k} py={py_bars[i][k]} np={np_bars[i][k]}")
    print(f"순수 파이썬 {py_ms:.2f}ms / NumPy {np_ms:.2f}ms → {py_ms / np_ms:.2f}배")
    print(f"최대 오차 {worst:.3e} · 불일치 {bad}건", "✅ 일치" if bad == 0 else "❌ 확인 필요")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
