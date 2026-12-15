#!/usr/bin/env python3
"""이슈 #11 M1·M2·M3 (실전↔백테스트 정합성 및 현실 제약 모드) 단위 테스트."""
import os
import sys
from datetime import datetime, timedelta
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_h1_rules as bt  # noqa: E402

PASS = FAIL = 0


def chk(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}")


def make_1h_bars(n=90, start=None):
    if start is None:
        start = datetime(2026, 3, 2, 0, 0, tzinfo=bot.KST)
    bars = []
    px = 21000.0
    for i in range(n):
        dt = start + timedelta(hours=i)
        o = px
        c = px + 5.0
        bars.append({"dt": dt, "open": o, "high": c + 5.0, "low": o - 5.0, "close": c, "volume": 100.0})
        px = c
    return bars


def test_m1_live_entry_price():
    print("\n[1] M1: 22시봉 23:30 판정 시 현재가(_live_g) 기준 진입가·손절선")
    bars = make_1h_bars(80, datetime(2026, 3, 2, 15, 0, tzinfo=bot.KST))
    # 마지막 봉을 22시봉으로 맞추고, 전일 고점 돌파 또는 ema20 눌림 조건 생성
    last = bars[-1]
    last["dt"] = datetime(2026, 3, 5, 22, 0, tzinfo=bot.KST)
    # 2026-12-16: 예전 꼬리(low=open-25)는 넓은 꼬리봉 차단 필터(폭≥1.5×ATR & 몸통≤0.4×폭)에
    #   걸려 진입 자체가 없어진다 → 이 테스트의 관심사(진입가·재판정)만 남기고 일반 봉(폭 17·몸통 10)으로 둔다.
    last["low"] = last["open"] - 5.0
    last["close"] = last["open"] + 10.0
    last["high"] = last["close"] + 2.0
    bar_close = last["close"]
    live_now = bar_close + 8.0  # 묵은 신호 허용폭(max(15, 0.3*atr)) 이내

    state = {
        "active_signal": None, "active_1h_signal": None,
        "last_1h_trade_date": "", "last_1h_bar": "",
        "basis_offset": 40.0, "manual_offset": True,
        "weekly_pnl": 0.0, "weekly_pnl_week": "",
    }
    now_2330 = datetime(2026, 3, 5, 23, 30, tzinfo=bot.KST)
    with patch.object(bot, "fetch_1h_bars", return_value=(bars, "OANDA:NAS100USD")), \
         patch.object(bot, "fetch_latest_price", return_value=live_now), \
         patch.object(bot, "send_reliable", return_value=True), \
         patch.object(bot, "save_bot_state"), \
         patch.object(bot, "log_trade_event"), \
         patch.object(bot, "queue_entry_chart"), \
         patch.object(bot, "h1_bottom_short_levels", return_value=None):
        bot.process_1h_dayswing(now_2330, state)

    sig = state.get("active_1h_signal")
    chk(sig is not None, "1H 진입 신호 생성됨")
    if sig:
        chk(sig["entry"] == bot.round_tick(live_now), f"진입가가 봉 종가({bar_close}) 아닌 23:30 현재가({live_now})")


def test_m2_freeze_after_01_and_tp():
    print("\n[2] M2: 01:00 이후 손절선 이동 중단 + TP 예약 청산")
    t0 = datetime(2026, 3, 6, 1, 0, tzinfo=bot.KST)  # 01시봉(창구 밖)
    bars = [
        {"dt": t0, "open": 21000.0, "high": 21090.0, "low": 20990.0, "close": 21080.0},  # +90pt 찍지만 창구 밖이라 추적 이동 불가
        {"dt": t0 + timedelta(hours=1), "open": 21075.0, "high": 21080.0, "low": 20940.0, "close": 20950.0},  # 원 손절 20950 터치
    ]
    _, pnl_freeze = bt.run_exit(bars, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True, tp_pts=None)
    chk(pnl_freeze == -50.0, f"창구 밖 본절/추적 미이동 → 원 손절 -50.0pt ({pnl_freeze})")

    _, pnl_auto = bt.run_exit(bars, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=False, tp_pts=None)
    chk(pnl_auto == 20.0, f"자동추적 가정 → 21090-70=21020 (+20.0pt, ③안 daily_sr) ({pnl_auto})")

    bars_tp = [
        {"dt": t0, "open": 21000.0, "high": 21130.0, "low": 20990.0, "close": 21110.0},
    ]
    _, pnl_tp = bt.run_exit(bars_tp, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True, tp_pts=120.0)
    chk(pnl_tp == 120.0, f"TP +120pt 예약 체결 ({pnl_tp})")


def test_m3_weekly_limit_flag():
    print("\n[3] M3: backtest_h1_rules.simulate weekly_limit 플래그 동작")
    bars = make_1h_bars(100)
    ctx = bt.prepare(bars)
    res = bt.simulate(bars, 70, len(bars), {"ema20_pullback"}, None, ctx, weekly_limit=True)
    chk(isinstance(res, list), "weekly_limit=True 시뮬레이션 정상 반환")


if __name__ == "__main__":
    test_m1_live_entry_price()
    test_m2_freeze_after_01_and_tp()
    test_m3_weekly_limit_flag()
    print(f"\n결과: {PASS} PASS / {FAIL} FAIL")
    sys.exit(1 if FAIL else 0)
