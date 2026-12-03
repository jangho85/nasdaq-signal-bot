#!/usr/bin/env python3
"""서머타임 월요일 '전일 고저' 오류 수정 검증 (네트워크/텔레그램 없이 실행).

  ① 겨울(EST)에는 CME 거래일 = 기존 KST-8h 와 완전히 같다 (지금 실전 동작 불변)
  ② 서머타임 월요일 07시(KST) 봉이 '일요일 1봉 세션'이 아니라 월요일로 묶인다
  ③ 실전 1H: 서머타임 월요일 밤, 1봉짜리 일요일 범위 돌파로 prevday_break 가짜 진입이 나지 않는다
  ④ 비교표 도구(backtest_h1_rules)도 같은 '하루' 기준을 쓴다

실행: python3 tests/test_cme_session.py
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
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def old_key(dt):
    return (dt - timedelta(hours=8)).date()


def test_winter_identical():
    print("\n[①] 겨울에는 기존과 완전히 동일")
    start = datetime(2026, 11, 2, 0, 0, tzinfo=KST)   # 미국 서머타임 종료(11/1) 직후 ~ 2027-03-13
    bad = []
    t = start
    while t < datetime(2027, 3, 13, 0, 0, tzinfo=KST):
        if bot.cme_session_date(t) != old_key(t):
            bad.append(t)
        t += timedelta(hours=1)
    check("2026-11-02 ~ 2027-03-12 매시간 CME 거래일 == KST-8h", not bad, str(bad[:3]))


def test_summer_monday():
    print("\n[②] 서머타임 월요일 07시 봉")
    mon7 = datetime(2026, 6, 8, 7, 0, tzinfo=KST)   # 일 18:00 EDT = 주간 개장 첫 봉
    check("기존 키는 '일요일'(버그 재현)", old_key(mon7).isoformat() == "2026-06-07")
    check("CME 키는 월요일", bot.cme_session_date(mon7).isoformat() == "2026-06-08")
    fri = datetime(2026, 6, 6, 5, 0, tzinfo=KST)    # 금 16:00 EDT = 주간 마지막 봉
    check("금요일 마지막 봉은 금요일", bot.cme_session_date(fri).isoformat() == "2026-06-05")
    tue7 = datetime(2026, 6, 9, 7, 0, tzinfo=KST)   # 월 18:00 EDT = 화요일 거래일 시작
    check("평일 07시 봉은 다음 거래일 시작", bot.cme_session_date(tue7).isoformat() == "2026-06-09")


def summer_monday_bars():
    """수~금 상승 추세(금요일 고점 20,300) → 주말 → 월 07시 좁은 1봉 → 월요일 밤 20,110 살짝 돌파."""
    bars = []
    t = datetime(2026, 6, 3, 8, 0, tzinfo=KST)
    end_week = datetime(2026, 6, 6, 6, 0, tzinfo=KST)
    price = 19_800.0
    while t < end_week:
        if t.hour != 6:  # 일일 정비 시간(17~18시 EDT = 06~07시 KST) 봉 없음
            price += 4.0
            hi = price + 6.0
            if t == datetime(2026, 6, 5, 23, 0, tzinfo=KST):
                hi = 20_300.0   # 금요일 밤 고점(꼬리)
            bars.append({"dt": t, "open": price - 2, "high": hi, "low": price - 8, "close": price, "volume": 100})
        t += timedelta(hours=1)
    base = 20_100.0
    t = datetime(2026, 6, 8, 7, 0, tzinfo=KST)
    bars.append({"dt": t, "open": base, "high": base + 10, "low": base, "close": base + 5, "volume": 100})  # 1봉 '일요일'
    t += timedelta(hours=1)
    last = datetime(2026, 6, 8, 23, 0, tzinfo=KST)
    while t < last:
        bars.append({"dt": t, "open": base + 2, "high": base + 8, "low": base - 2, "close": base + 4, "volume": 100})
        t += timedelta(hours=1)
    bars.append({"dt": last, "open": base + 4, "high": base + 22, "low": base + 2, "close": base + 20, "volume": 100})
    return bars


class Patch:
    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def test_live_no_fake_break():
    print("\n[③] 실전 1H: 서머타임 월요일 가짜 전일 고점 돌파 차단")
    bars = summer_monday_bars()
    # 시나리오 유효성: 기존 키로는 '전일' = 1봉 일요일(고가 20,110)이라 돌파가 성립해야 한다
    days_old = sorted({old_key(b["dt"]) for b in bars})
    sun_hi = max(b["high"] for b in bars if old_key(b["dt"]) == days_old[-2])
    check("기존 방식이면 전일 고가 = 1봉 일요일 20,110 (가짜 돌파 조건 성립)",
          days_old[-2].isoformat() == "2026-06-07" and sun_hi == 20_110.0 and bars[-1]["close"] > sun_hi >= bars[-2]["close"], f"{days_old[-2]} {sun_hi}")
    now = datetime(2026, 6, 9, 0, 0, 30, tzinfo=KST)
    logs = []
    p = Patch()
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
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append((ev, d, k.get("note", ""))))
        st = {"active_signal": None, "active_1h_signal": None, "basis_offset": 38.5, "manual_offset": True}
        bot.process_1h_dayswing(now, st)
    finally:
        p.restore()
    check("CME 기준: 전일 = 금요일(고가 20,300) → 돌파 아님, 진입 없음",
          not any(l[0] == "1H_ENTRY" for l in logs), str(logs))


def test_backtest_same_day_key():
    print("\n[④] 비교표 도구도 같은 '하루' 기준")
    bars = summer_monday_bars()
    ctx = bt.prepare([dict(b) for b in bars])
    check("비교표 세션 목록에 '일요일 1봉 세션' 없음", all(d.isoformat() != "2026-06-07" for d in ctx["sessions"]), str(ctx["sessions"]))
    b2 = [dict(b) for b in bars]
    bt.prepare(b2)
    sig = bt.judge(b2, bt.prepare([dict(b) for b in bars]), len(b2) - 1)
    check("비교표 판정에서도 prevday_break 가짜 돌파 없음", "prevday_break" not in sig, str(sig))
    check("진입 1회 제한 세션은 실전 s_date(KST-8h) 그대로", bt.sess_of(datetime(2026, 6, 9, 0, 0, tzinfo=KST)).isoformat() == "2026-06-08")


def main():
    print("=== 서머타임 월요일 '전일 고저' 수정 검증 ===")
    test_winter_identical()
    test_summer_monday()
    test_live_no_fake_break()
    test_backtest_same_day_key()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
