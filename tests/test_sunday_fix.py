#!/usr/bin/env python3
"""서머타임 월요일 '일요일 1봉 세션' 보정 스위치(PREVDAY_SUNDAY_FIX) 검증 (네트워크/텔레그램 없이 실행).

  ① 기본값 off = 기존 동작 그대로
  ② 겨울에는 일요일 키가 생기지 않아 off/merge/skip 이 같다
  ③ 서머타임 화~금 키는 merge 에서도 기존과 같다 (PR #6 기각 원인 재발 방지)
  ④ 실전 1H: off 는 가짜 prevday_break 진입(버그 재현), merge·skip 은 차단
  ⑤ 비교표 도구 --sunday-fix 가 기존·A·B 3줄을 만들고 같은 판정을 한다

실행: python3 tests/test_sunday_fix.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_h1_rules as bt  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'✅' if cond else '❌'} {name}" + ("" if cond else f"  {detail}"))


def old_key(dt):
    return (dt - timedelta(hours=8)).date()


def trading_hours(start, end, open_kst_hour):
    """주간 개장(월 open_kst_hour시 KST) ~ 금요일 마감까지, 일일 정비 1시간을 뺀 1H 봉 시각."""
    out, t = [], start
    brk = (open_kst_hour - 1) % 24
    while t < end:
        wd = t.weekday()  # 0=월
        weekend = (wd == 5 and t.hour >= brk) or wd == 6 or (wd == 0 and t.hour < open_kst_hour)
        if not weekend and t.hour != brk:
            out.append(t)
        t += timedelta(hours=1)
    return out


def test_default_off():
    print("\n[①] 기본값")
    check("PREVDAY_SUNDAY_FIX 기본 = off", bot.PREVDAY_SUNDAY_FIX == "off", bot.PREVDAY_SUNDAY_FIX)
    t = datetime(2026, 6, 8, 7, 0, tzinfo=KST)
    check("off 키 = 기존 KST-8h (서머타임 월 07시도 그대로 '일요일')", bot.h1_day_key(t) == old_key(t))


def test_winter_identical():
    print("\n[②] 겨울(EST)에는 세 값 모두 동일")
    hrs = trading_hours(datetime(2026, 11, 2, 8, 0, tzinfo=KST), datetime(2027, 3, 13, 0, 0, tzinfo=KST), 8)
    bad = [t for t in hrs if bot.h1_day_key(t, "merge") != old_key(t) or old_key(t).weekday() == 6]
    check(f"겨울 거래 시간 {len(hrs)}봉: 일요일 키 없음 · merge == 기존", not bad, str(bad[:3]))


def test_summer_weekdays_unchanged():
    print("\n[③] 서머타임 화~금은 merge 에서도 기존과 같다")
    hrs = trading_hours(datetime(2026, 3, 16, 7, 0, tzinfo=KST), datetime(2026, 10, 31, 0, 0, tzinfo=KST), 7)
    changed = [t for t in hrs if bot.h1_day_key(t, "merge") != old_key(t)]
    check("바뀌는 봉은 월요일 07시 봉뿐", changed and all(t.weekday() == 0 and t.hour == 7 for t in changed), str(changed[:3]))
    mon7 = datetime(2026, 6, 8, 7, 0, tzinfo=KST)
    check("merge: 월 07시 봉 → 월요일", bot.h1_day_key(mon7, "merge").isoformat() == "2026-06-08")
    tue7 = datetime(2026, 6, 9, 7, 0, tzinfo=KST)
    check("merge: 화 07시 봉은 기존처럼 월요일 (PR #6 과 다름)", bot.h1_day_key(tue7, "merge").isoformat() == "2026-06-08")


def summer_monday_bars():
    """수~금 상승(금요일 고점 20,300) → 월 07시 좁은 1봉 → 월요일 밤 20,110 살짝 돌파."""
    bars, t = [], datetime(2026, 6, 3, 8, 0, tzinfo=KST)
    price = 19_800.0
    while t < datetime(2026, 6, 6, 6, 0, tzinfo=KST):
        if t.hour != 6:
            price += 4.0
            hi = 20_300.0 if t == datetime(2026, 6, 5, 23, 0, tzinfo=KST) else price + 6.0
            bars.append({"dt": t, "open": price - 2, "high": hi, "low": price - 8, "close": price, "volume": 100})
        t += timedelta(hours=1)
    base = 20_100.0
    t = datetime(2026, 6, 8, 7, 0, tzinfo=KST)
    bars.append({"dt": t, "open": base, "high": base + 10, "low": base, "close": base + 5, "volume": 100})
    t += timedelta(hours=1)
    last = datetime(2026, 6, 8, 23, 0, tzinfo=KST)
    while t < last:
        bars.append({"dt": t, "open": base + 2, "high": base + 8, "low": base - 2, "close": base + 4, "volume": 100})
        t += timedelta(hours=1)
    bars.append({"dt": last, "open": base + 4, "high": base + 22, "low": base + 2, "close": base + 20, "volume": 100})
    return bars


def run_live(mode):
    bars = summer_monday_bars()
    saved = {}

    def p(name, val):
        saved.setdefault(name, getattr(bot, name))
        setattr(bot, name, val)

    logs = []
    try:
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"])
        p("send_reliable", lambda m, s, reply_markup=None: True)
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 38.5)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("H1_RULES", frozenset({"prevday_break"}))
        p("PREVDAY_SUNDAY_FIX", mode)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append((ev, d, k.get("note", ""))))
        st = {"active_signal": None, "active_1h_signal": None, "basis_offset": 38.5, "manual_offset": True}
        bot.process_1h_dayswing(datetime(2026, 6, 9, 0, 0, 30, tzinfo=KST), st)
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
    return [l for l in logs if l[0] == "1H_ENTRY"]


def test_live():
    print("\n[④] 실전 1H 서머타임 월요일 밤")
    off = run_live("off")
    check("off: 1봉 일요일 범위 돌파로 가짜 진입 (버그 재현)", any("prevday_break" in l[2] for l in off), str(off))
    check("merge(A): 전일 = 금요일 → 진입 없음", not run_live("merge"))
    check("skip(B): 전일 돌파 쉼 → 진입 없음", not run_live("skip"))


def test_backtest():
    print("\n[⑤] 비교표 도구")
    bars = summer_monday_bars()
    got = {}
    for mode in ("off", "merge", "skip"):
        bt.SUNDAY_FIX = mode
        b2 = [dict(b) for b in bars]
        got[mode] = bt.judge(b2, bt.prepare(b2), len(b2) - 1).get("prevday_break")
    bt.SUNDAY_FIX = "off"
    check("비교표 판정: off=LONG · merge/skip=없음 (실전과 같음)",
          got == {"off": "LONG", "merge": None, "skip": None}, str(got))
    lo, hi = bars[0]["dt"], bars[-1]["dt"] + timedelta(hours=1)
    text, results = bt.run_sunday_fix(bars, None, lo, hi)
    check("--sunday-fix 비교표 3줄 (기존·A·B)", [r[0][:2] for r in results] == ["기존", "A안", "B안"], str([r[0] for r in results]))
    check("비교 후 SUNDAY_FIX 원복", bt.SUNDAY_FIX == "off")
    print(text)


def main():
    print("=== 서머타임 월요일 보정 스위치 검증 ===")
    test_default_off()
    test_winter_identical()
    test_summer_weekdays_unchanged()
    test_live()
    test_backtest()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    for f in FAIL:
        print("  - FAIL:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
