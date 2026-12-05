#!/usr/bin/env python3
"""[백테스트 전용] 상태형 앵커 빗각 + 빗각 전용 청산 검증 (네트워크·텔레그램 없이 실행).

  (a) --bitgak 를 안 주면(BITGAK=None) judge 에 bitgak 이 없고 RULE_ORDER 도 4종 그대로 → 기존 결과 불변
  (b) 하락 빗각을 종가로 돌파한 뒤에도 선 위에 있으면 LONG, 다시 선 아래면 신호 없음(상태형)
  (c) 무리페인팅: 미래 봉을 붙여도 과거 i 시점 신호 불변
  (d) 전용 청산: 창구 밖(02~22시) 봉에서는 손절선을 옮기지 않고, 23시·00시봉에서만 본절·추적 이동
실행: python3 tests/test_bitgak_backtest.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_h1_rules as bt  # noqa: E402

FAIL = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAIL.append(name)


def mk(prices, start=datetime(2026, 11, 2, 0, tzinfo=bot.KST)):
    """(high, low, close) 목록 -> 1H 봉."""
    out = []
    for n, (h, l, c) in enumerate(prices):
        out.append({"dt": start + timedelta(hours=n), "open": c, "high": h, "low": l, "close": c, "volume": 1.0})
    return out


def zigzag_down(n0=1000.0):
    """고점이 낮아지는 하락 지그재그(고점 피벗 3개 이상) 후 반등."""
    ps, p = [], n0
    for leg in range(4):
        for _ in range(7):
            p -= 10
            ps.append((p + 3, p - 3, p))
        for _ in range(5):
            p += 6
            ps.append((p + 3, p - 3, p))
    return ps


# (a)
bt.configure_bitgak(None)
check("(a) 끄면 RULE_ORDER 4종", bt.RULE_ORDER == ("prevday_break", "ema20_pullback", "daily_sr", "larry"))
bars = mk(zigzag_down() + [(1000, 900, 950)] * 3)
ctx = bt.prepare(bars)
check("(a) 끄면 judge 에 bitgak 없음", all("bitgak" not in bt.judge(bars, ctx, i) for i in range(80, len(bars))))

# (b)
bt.configure_bitgak("3,48,24")
check("(b) 켜면 RULE_ORDER 마지막이 bitgak", bt.RULE_ORDER[-1] == "bitgak")
base = zigzag_down()
i_last = len(base) - 1
f = bt._bitgak_line(mk(base), bt.prepare(mk(base)), i_last, "down")
check("(b) 하락 빗각 생성", f is not None)
lv = f(i_last + 1)
up = base + [(lv + 40, lv - 5, lv + 30), (lv + 45, lv + 20, lv + 35)]
b2 = mk(up)
c2 = bt.prepare(b2)
check("(b) 돌파 후 선 위 유지 = LONG", bt.bitgak_signal(b2, c2, len(b2) - 1) == "LONG")
back = up + [(lv, lv - 60, lv - 50)]
b3 = mk(back)
check("(b) 다시 선 아래면 LONG 아님", bt.bitgak_signal(b3, bt.prepare(b3), len(b3) - 1) != "LONG")

# (c)
i = len(b2) - 1
fut = mk(up + [(lv + 300, lv + 200, lv + 250)] * 10)
check("(c) 미래 봉 붙여도 과거 신호 불변", bt.bitgak_signal(fut, bt.prepare(fut), i) == bt.bitgak_signal(b2, c2, i))

# (d) 진입 02시 LONG 1000, 손절 910. 03~05시 +200 까지 오르고(창구 밖) 06시 940 까지 밀림 → 손절 910 그대로, 미청산
bt.configure_bitgak("3,48,24", "150,70,50")
seq = [(1000, 1000, 1000), (1200, 990, 1190), (1195, 1100, 1150), (1150, 940, 950)]
bx = mk(seq, start=datetime(2026, 11, 3, 2, tzinfo=bot.KST))
j, pnl = bt.run_exit_bitgak(bx + mk([(960, 905, 930)], start=datetime(2026, 11, 3, 6, tzinfo=bot.KST)), 1, "LONG", 1000.0, 910.0)
check("(d) 창구 밖 고점에도 손절 고정 → 910 손절(-90)", pnl == -90.0)
# 23시봉에 +200 고점 → peak-70 = 1130 으로 이동, 이후 1120 터치 시 +130
by = mk([(1000, 1000, 1000), (1200, 995, 1190)], start=datetime(2026, 11, 3, 22, tzinfo=bot.KST)) + \
    mk([(1190, 1120, 1135)], start=datetime(2026, 11, 4, 0, tzinfo=bot.KST))
j, pnl = bt.run_exit_bitgak(by, 1, "LONG", 1000.0, 910.0)
check("(d) 23시봉에서 추적 이동 → 1130 청산(+130)", pnl == 130.0)
bt.configure_bitgak(None)

print(f"\n{'ALL PASS' if not FAIL else str(len(FAIL)) + ' FAIL'}")
sys.exit(1 if FAIL else 0)
