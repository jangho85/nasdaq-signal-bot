#!/usr/bin/env python3
"""밤 손절선 1줄 알림 검증 (네트워크·텔레그램 없이 실행).

배경: 2026-12-06부터 1H 손절선 이동 알림(본절·추적)이 기본 OFF다(`ENABLE_1H_SL_MOVE_ALERTS=false`).
백테스트 G1은 손절선을 23시·00시봉 마감(=00:00·01:00)에만 옮기므로, 그 두 시각에 HTS 예약가만
맞추면 백테스트와 같은 손절 경로가 된다. OFF 상태에서도 00:00·01:00에 '밤 손절선 1줄'을 보내고,
값이 그대로면 다시 보내지 않는지 확인한다.

  python3 tests/test_nightly_stop.py
"""
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else "  " + str(detail)))


def main() -> int:
    state = {"basis_offset": 40.0}
    sig = {"signal_id": "1", "dir": "LONG", "entry": 21000.0, "sl": 20960.0, "peak": 21400.0,
           "be_notified": False, "rule": "larry", "session_date": "2026-12-06",
           "last_move_bar": "2026-12-07T00:00:00+09:00", "last_chk": 0.0, "last_notified_sl": 20960.0}

    print("[(a) 문구]")
    msg = bot.build_1h_night_stop_message("LONG", 21000.0, 21300.0, sig, state)
    print(msg)
    chk("밤 손절선" in msg, "제목에 밤 손절선")
    chk("21,340" in msg, "HTS 가격(진입 21,000 + 오프셋 40 = 21,040 / 손절 21,340)", msg)
    chk("HTS 손절 예약을 21,340" in msg, "HTS 손절 예약가 안내", msg)
    chk("+300pt" in msg and "약 +804만 원" in msg, "확보 pt·원화(1pt 26,800원)", msg)
    short = bot.build_1h_night_stop_message("SHORT", 21000.0, 20700.0, dict(sig, rule="bitgak"), state)
    chk("20,740" in short and "+300pt" in short, "숏 방향·빗각 규칙", short)

    print("\n[(b) 발송 조건 — 00:00·01:00, 값이 바뀔 때만]")
    chk(bot.ENABLE_1H_SL_MOVE_ALERTS is False, "기본값 = 이동 알림 OFF(이 경로를 타는 조건)")
    sent = []
    saved = {k: getattr(bot, k) for k in ("send_reliable", "save_bot_state", "_live_price_and_bars",
                                          "h1_track_update", "log_trade_event")}
    saved_flag = bot.ENABLE_1H_SL_MOVE_ALERTS
    track = {}

    def fake_track(sg, now, cur, bars):
        out = track.get("moves", [])
        for kind, old, new in out:
            sg["sl"] = new
        return {"exit_px": None, "moves": out}

    bot.send_reliable = lambda m, s, reply_markup=None: (sent.append(m), True)[1]
    bot.save_bot_state = lambda s: None
    bot.log_trade_event = lambda *a, **k: None
    bot._live_price_and_bars = lambda ts: (21300.0, [])
    bot.h1_track_update = fake_track
    bot.ENABLE_1H_SL_MOVE_ALERTS = False
    try:
        s = {"basis_offset": 40.0, "active_1h_signal": dict(sig),
             "last_1h_stop_sent": float(sig["sl"])}      # 23:30 진입 시 걸어 둔 손절
        track["moves"] = [("trail", 20960.0, 21300.0)]
        bot.process_1h_dayswing(datetime(2026, 12, 7, 0, 0, tzinfo=KST), s)
        chk(len(sent) == 1 and "밤 손절선" in sent[-1], "00:00 손절선 이동 → 1줄 발송", sent)
        n = len(sent)
        bot.process_1h_dayswing(datetime(2026, 12, 7, 0, 5, tzinfo=KST), s)
        chk(len(sent) == n, "같은 값이면 다시 보내지 않음", sent[n:])
        track["moves"] = [("trail", 21300.0, 21380.0)]
        bot.process_1h_dayswing(datetime(2026, 12, 7, 1, 0, tzinfo=KST), s)
        chk(len(sent) == n + 1 and "21,420" in sent[-1], "01:00 추가 이동 → 1줄 더", sent[-1:])
        chk(s.get("last_1h_stop_sent") == 21380.0, "마지막 발송 손절선 저장", s.get("last_1h_stop_sent"))
        # 낮 시간(장중)에는 이 1줄이 나가지 않는다
        track["moves"] = [("trail", 21380.0, 21420.0)]
        n = len(sent)
        bot.process_1h_dayswing(datetime(2026, 12, 7, 15, 0, tzinfo=KST), s)
        chk(len(sent) == n, "00:00·01:00 창구 밖에서는 발송 없음", sent[n:])

        # 01:00 정리 대상(미보호 daily_sr)이면 밤 손절선 대신 '지금 청산하세요'만 보낸다
        sent.clear()
        sg2 = dict(sig, rule="daily_sr", sl=20960.0, be_notified=False, session_date="2026-12-06",
                   last_notified_sl=20960.0)
        s2 = {"basis_offset": 40.0, "active_1h_signal": sg2, "last_1h_stop_sent": 20960.0,
              "last_1h_trade_date": "2026-12-06", "last_1h_bar": "2026-12-07T00:00:00+09:00"}
        track["moves"] = [("trail", 20960.0, 20990.0)]
        bot.process_1h_dayswing(datetime(2026, 12, 7, 1, 0, 30, tzinfo=KST), s2)
        chk(any("지금 청산하세요" in m for m in sent), "daily_sr 01:00 → 정리 알림", sent)
        chk(not [m for m in sent if "밤 손절선" in m], "정리 대상에는 밤 손절선 1줄 미발송(모순 방지)", sent)
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
        bot.ENABLE_1H_SL_MOVE_ALERTS = saved_flag

    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
