#!/usr/bin/env python3
"""알림 가독성 개선 — 표시 문구 검증 (네트워크·텔레그램 없이 실행).

검증 항목
  (a) 표시 도우미: 가격 쉼표·0.25틱, pt 부호, 원화 축약, 수수료 차감 순손익
  (b) 1H 진입: 첫 줄 방향+할 일, 본절·추적·목표가 HTS 실가격(롱·숏 대칭), 규칙 한글명, 여유폭 줄 유지
  (c) 1H 본절·추적 알림: 'HTS 손절 예약: 이전 → 새' + 확보 원화, 본절 알림 후 추적은 본절가에서 출발
  (d) 1H 청산: 진입→청산 가격 + 원화 순손익(수수료 차감)
  (e) 1D 스윙·1W 장기 진입/이동 문구
  (f) /상태 맨 위 보유 포지션 블록 (없음 / 1H 보유 + 현재 손익)
  (g) 매매 판정 불변: 같은 가격 경로에서 손절선·청산 여부가 문구 변경과 무관

실행: python3 tests/test_alert_format.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402
import nasdaq_swing_long as swl  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def _sig(direction="LONG", entry=21000.0, sl=20950.0, peak=None, be=False, last_notified=None):
    return {"signal_id": "1", "dir": direction, "entry": entry, "sl": sl,
            "last_notified_sl": sl if last_notified is None else last_notified,
            "peak": entry if peak is None else peak, "be_notified": be, "source": "oanda",
            "is_switch": False, "last_chk": 0.0, "rule": "daily_sr", "session_date": "2026-03-05"}


def _track(sig, cur):
    state = {"active_signal": None, "active_1h_signal": dict(sig), "basis_offset": 0.0, "manual_offset": True,
             "last_1h_trade_date": "2026-03-05", "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    msgs = []
    saved = {k: getattr(bot, k) for k in ("_live_price_and_bars", "send_reliable", "save_bot_state", "log_trade_event")}
    now = datetime(2026, 3, 6, 0, 0, 20, tzinfo=KST)   # 23시봉 마감 직후 — 그 봉 고저(=cur)로 손절 먼저 → 이동
    bar = {"dt": bot.h1_closed_bar_start(now) + timedelta(minutes=59), "open": cur, "high": cur, "low": cur, "close": cur}
    bot._live_price_and_bars = lambda since: (cur, [bar])
    bot.send_reliable = lambda m, s, reply_markup=None: (msgs.append(m), True)[1]
    bot.save_bot_state = lambda s: None
    bot.log_trade_event = lambda *a, **k: None
    try:
        bot.process_1h_dayswing(now, state)
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
    return state, msgs


def test_helpers():
    print("\n[(a) 표시 도우미]")
    chk(bot.fmt_px(21544) == "21,544", "가격 쉼표", bot.fmt_px(21544))
    chk(bot.fmt_px(21380.25) == "21,380.25", "0.25틱 소수 유지", bot.fmt_px(21380.25))
    chk(bot.fmt_px(21380.5) == "21,380.5", "0.5틱 표기", bot.fmt_px(21380.5))
    chk(bot.fmt_pts(56.0) == "+56" and bot.fmt_pts(-12.25) == "-12.25", "pt 부호·소수 정리")
    chk(bot.krw_approx(1_494_100) == "약 +149만 원", "원화 축약(만 원)", bot.krw_approx(1_494_100))
    chk(bot.krw_approx(-6_700) == "-6,700원", "1만 원 미만은 그대로", bot.krw_approx(-6_700))
    chk("+1,494,100원" in bot.pnl_net_line(56.0), "순손익 = 56pt × 26,800 - 6,700", bot.pnl_net_line(56.0))
    chk(swl.fmt_px(21380.25) == bot.fmt_px(21380.25) and swl.pnl_net_line(56.0) == bot.pnl_net_line(56.0),
        "스윙 모듈 도우미와 표기 일치")


def test_entry():
    print("\n[(b) 1H 진입]")
    st = {"basis_offset": 43.5}
    m = bot.build_1h_entry_message("🟢 롱", "💎 추세일치(길게 추천)", 21500.0, 21438.0, 62.0, st, rule="daily_sr")
    print("    " + m.replace("\n", "\n    "))
    lines = m.split("\n")
    chk(lines[0] == "🟢 롱 진입 · 1시간봉 (NQ 1계약)", "첫 줄 = 방향 + 할 일", lines[0])
    chk("일봉 지지·저항" in m and "daily_sr" not in m, "규칙 한글명(코드명 노출 없음)")
    chk("▶ 진입 21,544" in m and "✖ 손절 21,482 (-62pt)" in m, "진입·손절 HTS 가격")
    chk("본절(+35pt): 21,579 닿으면 봉 마감 때 손절 → 21,549" in m, "본절 실가격")
    chk("추적(+90pt): 21,634부터 고점 -40pt" in m, "추적 실가격")
    chk("🎯 목표: 21,594 (짧게) · 21,694 (길게)" in m, "목표 실가격")
    chk("⚠️ 필요 여유폭: 최소 -62pt (1계약 약 1,661,600원)" in m, "여유폭 줄 유지(규칙 4)")
    chk(m.endswith("❓ 진입하셨나요?"), "진입 확인 질문 유지")
    ms = bot.build_1h_entry_message("🔴 숏", "⚡ 역추세(짧게 추천)", 21500.0, 21562.0, 62.0, st)
    chk("본절(+35pt): 21,509 닿으면 봉 마감 때 손절 → 21,539" in ms and "21,454부터 저점 +40pt" in ms and "21,494 (짧게)" in ms,
        "숏 대칭(가격 아래로)", ms)


def test_sl_move_and_exit():
    print("\n[(c) 본절·추적 / (d) 청산]")
    _, msgs = _track(_sig(), 21035.0)
    be = [m for m in msgs if "본절 이동" in m]
    chk(len(be) == 1 and "HTS 손절 예약: 20,950 → 21,005" in be[0] and "+5pt" in be[0], "본절: 원 손절 → 본절가", str(msgs))
    if be:
        print("    " + be[0].replace("\n", "\n    "))
    _, msgs = _track(_sig(sl=21005.0, be=True, last_notified=20950.0, peak=21040.0), 21100.0)
    tr = [m for m in msgs if "추적 손절 올림" in m]
    chk(len(tr) == 1 and "HTS 손절 예약: 21,005 → 21,060" in tr[0], "본절 알림 뒤 추적은 본절가에서 출발", str(msgs))
    chk(tr and "고점 21,100 (+100pt)" in tr[0] and "약 +161만 원 (+60pt" in tr[0], "고점·확보 원화", str(tr))
    _, msgs = _track(_sig("SHORT", 21000.0, 20995.0, peak=20960.0, be=True, last_notified=21050.0), 20900.0)
    trs = [m for m in msgs if "추적 손절 내림" in m]
    chk(len(trs) == 1 and "HTS 손절 예약: 20,995 → 20,940" in trs[0] and "🔴 숏" in trs[0], "숏 추적 내림", str(msgs))
    st, msgs = _track(_sig(), 20940.0)
    ex = [m for m in msgs if m.startswith("🔔 청산 · 1시간봉")]
    chk(len(ex) == 1 and "진입 21,000 → 청산 20,940" in ex[0] and "-1,614,700원" in ex[0], "청산: 가격 + 원화 순손익", str(msgs))
    if ex:
        print("    " + ex[0].replace("\n", "\n    "))


def test_swing_long():
    print("\n[(e) 1D 스윙 · 1W 장기]")
    sw = {"side": "LONG", "limit_entry": 21380.25, "sl": 21200.0, "be_trigger": 21780.0,
          "trail_trigger": 21980.0, "sl_dist": 180.25}
    m = swl.build_swing_message(sw)
    print("    " + m.replace("\n", "\n    "))
    chk(m.startswith("🟢 롱 지정가 · 일봉 스윙") and "▶ 지정가 21,380.25" in m and "🔒 본절: 21,780" in m, "스윙 진입 틀")
    lg = swl.build_long_message({"side": "SHORT", "limit_entry": 21400.0, "sl_ref": 21900.0})
    chk(lg.startswith("🔴 숏 진입 · 주봉 장기") and "✖ 방어선 21,900 (-500pt)" in lg, "장기 진입 틀", lg)
    mv = swl.build_swing_track_message({"side": "LONG", "entry": 21000.0, "filled": True, "sl": 20800.0},
                                       {"filled": True, "sl": 21010.0}, None, True, 20800.0)
    chk(mv and "HTS 손절 예약: 20,800 → 21,010" in mv and "+10pt" in mv, "스윙 손절 이동 = 이전 → 새", str(mv))


def test_status_block():
    print("\n[(f) /상태 보유 포지션]")
    orig = swl.SWING_STATE_FILE
    swl.SWING_STATE_FILE = os.path.join(ROOT, "__no_such_swing_state__.json")
    try:
        empty = bot.build_position_block({"basis_offset": 0.0})
        chk(empty == ["📍 보유 포지션", "없음 (신규 신호 대기)"], "보유 없음", str(empty))
        st = {"basis_offset": 0.0, "active_1h_signal": _sig(sl=21005.0, be=True)}
        blk = bot.build_position_block(st, cur_p=21022.0)
        print("    " + "\n    ".join(blk))
        chk("🟢 롱 · 1시간봉 · 일봉 지지·저항 · 진입 21,000" in blk[1], "1H 보유 줄", str(blk))
        chk("✖ 손절 21,005 (본절 완료) · 현재 +22pt 약 +59만 원" in blk[2], "보호 상태 + 현재 손익", str(blk))
    finally:
        swl.SWING_STATE_FILE = orig


def test_logic_unchanged():
    print("\n[(g) 판정 불변]")
    st, _ = _track(_sig(), 21035.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21005.0) < 1e-9, "+35pt 본절 = 진입+5")
    st, _ = _track(_sig(sl=21005.0, be=True, peak=21040.0), 21100.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21060.0) < 1e-9, "+100pt 추적 = 고점-40")
    st, _ = _track(_sig(), 20940.0)
    chk(st["active_1h_signal"] is None, "손절선 도달 시 청산")


def main():
    print("=== 알림 가독성 개선 문구 검증 ===")
    test_helpers()
    test_entry()
    test_sl_move_and_exit()
    test_swing_long()
    test_status_block()
    test_logic_unchanged()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    for f in FAIL:
        print("  - FAIL:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
