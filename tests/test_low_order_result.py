#!/usr/bin/env python3
"""낮장 지정가 사후 판정(check_low_order_result) 검증 — 네트워크·텔레그램 없이 실행.

  python3 tests/test_low_order_result.py
"""
import os
import re
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import nasdaq_smart_signal as bot  # noqa: E402

KST = bot.KST
T0 = datetime(2026, 12, 3, 22, 30, tzinfo=KST)   # 목요일


def bar(h, o, hi, lo, c):
    return {"dt": T0 + timedelta(hours=h), "open": o, "high": hi, "low": lo, "close": c}


def main() -> int:
    fails = []

    def chk(cond, msg):
        if not cond:
            fails.append(msg)
        print(("  ok   " if cond else "  FAIL ") + msg)

    # 1) 미체결 — 지정가까지 오지 않음
    w = {"created": T0.isoformat(), "side": "LONG", "limit": 100.0, "sl": 90.0, "tp": 115.0}
    r = bot.check_low_order_result([bar(1, 102, 104, 101, 103), bar(2, 103, 106, 101.5, 105)], w)
    chk(r["state"] == "unfilled", "미체결 판정")

    # 2) 체결 후 목표
    r = bot.check_low_order_result([bar(1, 102, 103, 99, 101), bar(2, 101, 116, 100, 115)], w)
    chk(r["state"] == "closed" and r["exit_kind"] == "TP" and abs(r["pnl_pts"] - 15.0) < 1e-9,
        f"체결→목표 (+15pt) — {r}")

    # 3) 체결 후 손절
    r = bot.check_low_order_result([bar(1, 102, 103, 99, 101), bar(2, 100, 101, 89, 90)], w)
    chk(r["state"] == "closed" and r["exit_kind"] == "SL" and abs(r["pnl_pts"] + 10.0) < 1e-9,
        f"체결→손절 (-10pt) — {r}")

    # 4) 같은 봉에서 손절·목표가 함께 닿으면 보수적으로 손절
    r = bot.check_low_order_result([bar(1, 102, 116, 89, 100)], w)
    chk(r["state"] == "closed" and r["exit_kind"] == "SL", f"같은 봉 손절 우선 — {r}")

    # 5) 체결 후 아직 진행 중
    r = bot.check_low_order_result([bar(1, 102, 103, 99, 101)], w)
    chk(r["state"] == "filled" and r["pnl_pts"] is None, f"체결·진행 중 — {r}")

    # 6) 숏 대칭: 위로 체결 → 아래로 목표
    ws = {"created": T0.isoformat(), "side": "SHORT", "limit": 100.0, "sl": 110.0, "tp": 85.0}
    r = bot.check_low_order_result([bar(1, 98, 101, 97, 99), bar(2, 99, 100, 84, 85)], ws)
    chk(r["state"] == "closed" and r["exit_kind"] == "TP" and abs(r["pnl_pts"] - 15.0) < 1e-9,
        f"숏 체결→목표 (+15pt) — {r}")

    # 6-1) 주문 수명(until) 뒤 터치는 체결이 아니다
    wu = {"created": T0.isoformat(), "until": (T0 + timedelta(hours=24)).isoformat(),
          "side": "LONG", "limit": 100.0, "sl": 90.0, "tp": 115.0}
    r = bot.check_low_order_result([bar(1, 102, 103, 101, 102), bar(30, 101, 102, 95, 96)], wu)
    chk(r["state"] == "unfilled", f"수명 뒤 터치 무시 — {r}")
    # 6-2) 수명 계산: 평일 23시간 30분, 금요일은 토 07:00
    chk(bot.low_order_until(T0) == T0 + timedelta(hours=23, minutes=30), "평일 수명 23h30m")
    fri = datetime(2026, 12, 4, 22, 30, tzinfo=KST)
    chk(bot.low_order_until(fri) == datetime(2026, 12, 5, 7, 0, tzinfo=KST), "금요일 수명 → 토 07:00")

    # 7) created 이전 봉은 보지 않는다
    old = bar(0, 102, 120, 80, 100)
    old["dt"] = T0 - timedelta(hours=3)
    r = bot.check_low_order_result([old, bar(1, 102, 103, 101, 102)], w)
    chk(r["state"] == "unfilled", "created 이전 봉 무시")

    # 8) 갭 손절은 시가로 기록
    r = bot.check_low_order_result([bar(1, 102, 103, 99, 101), bar(2, 85, 86, 84, 85)], w)
    chk(r["state"] == "closed" and r["exit_kind"] == "SL" and abs(r["pnl_pts"] + 15.0) < 1e-9,
        f"갭 손절 = 시가 체결 (-15pt) — {r}")

    # 9) 문구
    chk("미체결" in bot.low_order_result_line({"state": "unfilled"}), "미체결 문구")
    chk("+15.0pt" in bot.low_order_result_line({"state": "closed", "exit_kind": "TP", "pnl_pts": 15.0}),
        "청산 문구에 pt")

    # 10) 브리핑 통합(소스 확인)
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("check_low_order_result(_lv_bars or bars_a, _lw)" in src, "22:30 브리핑이 전날 낮장을 판정(5분봉→1H 폴백)")
    chk(re.search(r"state\[.low_watch.\] = \(\{", src) is not None, "브리핑 뒤 오늘 낮장을 watch 에 저장")
    chk("{_low_note}{day_head}" in src, "결과 줄이 브리핑 본문에 들어감")

    print()
    if fails:
        print(f"실패 {len(fails)}건")
        return 1
    print("전체 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
