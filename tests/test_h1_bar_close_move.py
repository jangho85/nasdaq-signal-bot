#!/usr/bin/env python3
"""1H 손절선 이동 = 1시간봉 마감 때만 (실전·백테스트 일치화, 2026-12-06) 검증. 네트워크 없이 실행.

    python3 tests/test_h1_bar_close_move.py

백테스트(run_exit · run_exit_bitgak)는 '그 봉 안에서는 손절 먼저 → 봉 마감 고점으로 본절·추적 이동' 이다.
예전 실전은 1분봉 고점으로 봉 중간에 본절을 올리고, 같은 봉의 되돌림에 걸려 청산됐다(12/4 00:20 -12pt 사례).
"""
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

KST = timezone(timedelta(hours=9))
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def m1(dt, o, h, l, c):
    return {"dt": dt, "open": o, "high": h, "low": l, "close": c}


def sig(rule="larry", direction="LONG", entry=27451.5, sl=27401.5, last_move_bar="2026-12-03T23:00:00+09:00"):
    return {"signal_id": "1", "dir": direction, "entry": entry, "sl": sl, "last_notified_sl": sl,
            "peak": entry, "be_notified": False, "source": "oanda", "is_switch": False, "last_chk": 0.0,
            "rule": rule, "session_date": "2026-12-03", "last_move_bar": last_move_bar}


def test_no_mid_bar_move():
    print("\n[(a) 봉 중간에는 손절선을 옮기지 않는다 — 12/4 사례]")
    s = sig()   # 00:00 진입(23시봉 신호) · 손절 -50
    t = datetime(2026, 12, 4, 0, 15, 30, tzinfo=KST)
    r = bot.h1_track_update(s, t, 27515.0, [m1(t.replace(second=0), 27485.0, 27515.5, 27480.0, 27515.0)])
    chk(r["exit_px"] is None and not r["moves"] and s["sl"] == 27401.5, "00:15 +64pt → 손절선 그대로(원 손절)", str(r) + str(s))
    chk(s["peak"] == 27515.5, "peak 는 1분봉 고점으로 계속 갱신", str(s["peak"]))
    t2 = datetime(2026, 12, 4, 0, 20, 30, tzinfo=KST)
    r = bot.h1_track_update(s, t2, 27439.0, [m1(t2.replace(second=0), 27470.0, 27470.0, 27438.0, 27439.0)])
    chk(r["exit_px"] is None and s["sl"] == 27401.5, "00:20 되돌림(-13pt) → 청산 없음(예전: 본절 청산 -12pt)", str(r))


def test_move_at_close_then_check():
    print("\n[(b) 봉 마감 처리 순서 — 마감 봉은 옛 손절로 먼저 보고, 이동 뒤 현재 봉은 새 손절로]")
    s = sig()
    s["peak"] = 27515.5
    t = datetime(2026, 12, 4, 1, 0, 30, tzinfo=KST)   # 00시봉 마감 직후 (추세 3종 이동 창구 봉)
    bars = [m1(datetime(2026, 12, 4, 0, 59, tzinfo=KST), 27600.0, 27635.0, 27598.0, 27613.0),
            m1(datetime(2026, 12, 4, 1, 0, tzinfo=KST), 27612.5, 27620.0, 27610.0, 27615.0)]
    r = bot.h1_track_update(s, t, 27615.0, bars)
    chk(r["moves"] == [("be", 27401.5, 27471.5)] and s["sl"] == 27471.5, "00시봉 고점 +183.5pt → 본절(+20) 1회 이동", str(r))
    chk(s["last_move_bar"] == "2026-12-04T00:00:00+09:00", "마감 봉 기록(같은 봉 두 번 이동 없음)", s["last_move_bar"])
    r2 = bot.h1_track_update(s, t + timedelta(seconds=40), 27615.0, [])
    chk(not r2["moves"], "같은 봉 재처리 없음", str(r2))

    # 마감 봉 안에서 옛 손절에 먼저 닿으면 이동 없이 옛 손절가로 청산 (백테스트 '손절 먼저')
    s = sig()
    s["peak"] = 27560.0
    bars = [m1(datetime(2026, 12, 4, 0, 59, tzinfo=KST), 27420.0, 27425.0, 27400.0, 27405.0)]
    r = bot.h1_track_update(s, t, 27405.0, bars)
    chk(r["exit_px"] == 27401.5 and not r["moves"], "마감 봉에서 원 손절 터치 → 원 손절가 청산(이동 전)", str(r))

    # 이동 뒤 현재 봉에서 새 손절에 닿으면 새 손절가로 청산
    s = sig()
    s["peak"] = 27515.5
    bars = [m1(datetime(2026, 12, 4, 0, 59, tzinfo=KST), 27500.0, 27510.0, 27490.0, 27495.0),
            m1(datetime(2026, 12, 4, 1, 0, tzinfo=KST), 27470.0, 27472.0, 27440.0, 27445.0)]
    r = bot.h1_track_update(s, t, 27445.0, bars)
    chk(s["sl"] == 27471.5 and r["exit_px"] == 27470.0, "01:00 본절 이동 → 본절선 아래에서 시작한 1분봉 시가 청산(27470, +18.5pt)", str(r))


def test_window_and_gap():
    print("\n[(c) 이동 창구 · 갭 · 청산 기록가]")
    s = sig()
    s["peak"] = 27700.0
    t = datetime(2026, 12, 4, 2, 0, 30, tzinfo=KST)   # 01시봉 마감 = 창구 밖
    s["last_move_bar"] = "2026-12-04T00:00:00+09:00"
    r = bot.h1_track_update(s, t, 27690.0, [m1(datetime(2026, 12, 4, 1, 59, tzinfo=KST), 27690.0, 27700.0, 27680.0, 27690.0)])
    chk(not r["moves"] and s["sl"] == 27401.5, "추세 3종: 01시봉 마감은 이동 없음(창구 23·00시봉만)", str(r))
    ds = sig(rule="daily_sr")
    ds["peak"] = 27560.0
    ds["last_move_bar"] = "2026-12-04T00:00:00+09:00"
    r = bot.h1_track_update(ds, t, 27550.0, [m1(datetime(2026, 12, 4, 1, 59, tzinfo=KST), 27550.0, 27560.0, 27545.0, 27550.0)])
    chk(r["moves"] and ds["sl"] == 27490.0, "daily_sr: 매 봉 마감 이동(+108.5pt → 고점-70)", str(r) + str(ds["sl"]))

    s = sig(sl=27456.5)
    t3 = datetime(2026, 12, 4, 3, 5, 30, tzinfo=KST)
    s["last_move_bar"] = "2026-12-04T02:00:00+09:00"
    r = bot.h1_track_update(s, t3, 27430.0, [m1(datetime(2026, 12, 4, 3, 5, tzinfo=KST), 27440.0, 27445.0, 27425.0, 27430.0)])
    chk(r["exit_px"] == 27440.0, "1분봉이 손절선 너머에서 시작(갭) → 그 시가로 기록", str(r))
    s = sig(sl=27456.5)
    s["last_move_bar"] = "2026-12-04T02:00:00+09:00"
    r = bot.h1_track_update(s, t3, 27439.4, [m1(datetime(2026, 12, 4, 3, 5, tzinfo=KST), 27470.0, 27472.0, 27439.0, 27439.4)])
    chk(r["exit_px"] == 27456.5, "꼬리로 손절선 통과 → 현재가(-12pt)가 아니라 손절 예약가(+5pt)로 기록", str(r))

    sh = sig(direction="SHORT", entry=27000.0, sl=27050.0)
    sh["peak"] = 26930.0
    sh["last_move_bar"] = "2026-12-03T22:00:00+09:00"   # 23:30 진입(22시봉 신호)
    r = bot.h1_track_update(sh, datetime(2026, 12, 4, 0, 0, 30, tzinfo=KST), 26960.0,
                            [m1(datetime(2026, 12, 3, 23, 59, tzinfo=KST), 26950.0, 26955.0, 26940.0, 26950.0)])
    chk(sh["sl"] == 26980.0 and r["moves"], "숏 대칭: 23시봉 마감 +70pt → 본절(진입-20)", str(r) + str(sh["sl"]))


def test_entry_key():
    print("\n[(e) 첫 이동 시점 = 백테스트와 같게]")
    d22 = datetime(2026, 12, 3, 22, 0, tzinfo=KST)
    d23 = datetime(2026, 12, 3, 23, 0, tzinfo=KST)
    k = bot.h1_entry_move_key(datetime(2026, 12, 3, 23, 30, 5, tzinfo=KST), d22, "bitgak")
    chk(k == d23.isoformat(), "23:30 진입(오버나잇 규칙) → 23시봉 기록(00:00 이동 없음, 첫 이동 01:00)", k)
    k = bot.h1_entry_move_key(datetime(2026, 12, 4, 0, 0, 26, tzinfo=KST), d23, "larry")
    chk(k == d23.isoformat(), "00:00 진입 → 신호 봉(23시봉) 기록 → 첫 이동 01:00", k)
    k = bot.h1_entry_move_key(datetime(2026, 12, 3, 23, 30, 5, tzinfo=KST), d22, "daily_sr")
    chk(k == d22.isoformat(), "daily_sr 23:30 진입 → 신호 봉 기록(00:00 첫 이동, 백테스트 run_exit 와 같은 쪽)", k)
    k = bot.h1_entry_move_key(datetime(2026, 12, 4, 0, 10, 0, tzinfo=KST), d23, "larry")
    chk(k == d23.isoformat(), "00:10 늦은 진입(23시봉 신호) → 신호 봉 기록 → 01:00 이동 유지", k)
    g = sig(last_move_bar=d23.isoformat())
    g["peak"] = 27560.0
    r = bot.h1_track_update(g, datetime(2026, 12, 4, 2, 10, 0, tzinfo=KST), 27550.0, [])
    chk(r["moves"] and g["sl"] == 27471.5, "봇 00:50~02:10 꺼짐 → 놓친 00시봉 마감 이동을 복귀 때 반영", str(r))
    s = sig(rule="bitgak", direction="SHORT", entry=30476.75, sl=30566.75, last_move_bar=d23.isoformat())
    s["peak"] = 30417.75
    r = bot.h1_track_update(s, datetime(2026, 12, 3, 23, 55, 20, tzinfo=KST), 30440.0, [])
    chk(not r["moves"] and s["last_move_bar"] == d23.isoformat(), "23:55: 더 오래된 22시봉 마감으로 기록을 되돌리지 않음", str(s))
    r = bot.h1_track_update(s, datetime(2026, 12, 4, 0, 0, 20, tzinfo=KST), 30488.5, [])
    chk(not r["moves"] and s["sl"] == 30566.75, "00:00(23시봉 마감): 23:30 진입 빗각은 이동 없음(10/14 사례: 예전 방식은 본절 청산)", str(r))


def test_process_integration():
    print("\n[(d) 실전 경로 — 진입 시 마감 봉 기록 · 청산 기록가]")
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk('"last_move_bar": h1_entry_move_key(now_kst, last["dt"], rule_1h)' in src, "1H 진입 때 첫 이동 기준 봉(last_move_bar) 저장")
    logs, msgs = [], []
    s = sig(sl=27456.5)
    s["last_move_bar"] = "2026-12-04T00:00:00+09:00"
    state = {"active_signal": None, "active_1h_signal": dict(s), "basis_offset": 40.5, "manual_offset": True,
             "last_1h_trade_date": "2026-12-03", "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    saved = {k: getattr(bot, k) for k in ("_live_price_and_bars", "send_reliable", "save_bot_state", "log_trade_event")}
    bot._live_price_and_bars = lambda since: (27439.4, [m1(datetime(2026, 12, 4, 0, 21, tzinfo=KST), 27470.0, 27472.0, 27439.0, 27439.4)])
    bot.send_reliable = lambda m, st, reply_markup=None: (msgs.append(m), True)[1]
    bot.save_bot_state = lambda st: None
    bot.log_trade_event = lambda ev, d, px, st, **k: logs.append((ev, px, k.get("pnl_pts")))
    try:
        bot.process_1h_dayswing(datetime(2026, 12, 4, 0, 21, 38, tzinfo=KST), state)
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
    chk(logs == [("1H_EXIT", 27456.5, 5.0)], "매매일지: 손절 예약가 27456.5(+5pt)로 기록", str(logs))
    chk(any("청산 27,497" in m for m in msgs), "청산 알림도 HTS 손절가(27,497) 표시", str(msgs))


if __name__ == "__main__":
    print("=== 1H 손절선 봉 마감 이동 검증 ===")
    test_no_mid_bar_move()
    test_move_at_close_then_check()
    test_window_and_gap()
    test_entry_key()
    test_process_integration()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    sys.exit(1 if FAIL else 0)
