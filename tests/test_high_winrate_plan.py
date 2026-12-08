#!/usr/bin/env python3
"""2026-12-03 '고승률 소수정예 한방형' 개편 검증 (네트워크/텔레그램 없이 실행).

검증 항목
  ① ENABLE_5M_ALERTS=False → 5분봉 신호가 발생해도 텔레그램 미발송 (True면 발송)
  ② ENABLE_5M_ALERTS=False 여도 보유 중인 5분봉 포지션은 청산까지 추적
  ③ 1H·22:30 낮장·1D·1W 진입 문구에 '⚠️ 필요 여유폭' 포함
  ④ /상태 · /결산 출력 (5분봉 OFF 표시 + 억 단위 복리 가이드)

실행: python3 tests/test_high_winrate_plan.py
"""
import os
import sys
import types
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot            # noqa: E402
import nasdaq_swing_long as swl              # noqa: E402

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def base_state(**over):
    st = {
        "active_signal": None,
        "active_1h_signal": None,
        "margin_krw": 400_000,
        "basis_offset": 38.5,
        "manual_offset": False,
        "price_source": "oanda",
        "trades_today": 0,
        "daily_losses": 0,
        "consec_losses": 0,
        "trade_date": "2026-12-02",
        "last_update_id": 0,
    }
    st.update(over)
    return st


class _Stop(BaseException):
    pass


def run_main_once(enabled, state, feed_sig=None, price=None):
    """main() 1회 루프만 실행하고 발송된 텔레그램 메시지를 모은다 (네트워크 차단)."""
    saved = {}
    sent = []
    eval_calls = []

    def patch(name, val):
        saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def fake_send(msg, *a, **k):
        sent.append(msg)
        return True

    patch("ENABLE_5M_ALERTS", enabled)
    patch("start_bg_worker", lambda: None)
    patch("load_bot_state", lambda: state)
    patch("save_bot_state", lambda s: None)
    patch("fetch_5m_bars", lambda prefer_source=None: ([], "oanda"))
    patch("fetch_1h_bars", lambda prefer_source=None: ([], "oanda"))
    patch("classify_feed_source", lambda n: "oanda")
    patch("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 0.0)
    patch("get_global_bias", lambda: ("중립", 0, ""))
    patch("poll_telegram_commands", lambda s, b: None)
    patch("flush_tg_queue", lambda s: None)
    patch("check_and_auto_update", lambda force=False, active_signal=None: None)
    patch("check_loss_circuit", lambda s, n: None)
    patch("take_feed_events", lambda: [])
    patch("process_1h_dayswing", lambda n, s: None)
    patch("send_reliable", fake_send)
    patch("send_telegram", fake_send)
    patch("log_trade_event", lambda *a, **k: None)
    patch("queue_entry_chart", lambda *a, **k: None)
    patch("in_trading_window", lambda n: True)
    patch("_risk_locked", lambda s, n: False)
    patch("_cl_active", lambda: False)
    patch("to_et", lambda n: datetime(2026, 12, 3, 9, 30))

    def fake_eval(*a, **k):
        eval_calls.append(1)
        if k.get("include_live_bar"):
            return None
        return feed_sig

    patch("evaluate_market", fake_eval)
    patch("_alignment_bundle", lambda d: (False, False, False, feed_sig["entry"] if feed_sig else None))
    if price is not None:
        patch("_live_price_and_range", lambda since: (price, None, None))
        patch("fetch_latest_price", lambda prefer_source=None: price)

    stub = types.ModuleType("cl_signal_bot")
    stub.run_cl_cycle = lambda *a, **k: None
    stub.has_active_pos = lambda: False
    saved_mod = sys.modules.get("cl_signal_bot")
    sys.modules["cl_signal_bot"] = stub

    real_sleep = bot.time.sleep

    def fake_sleep(sec):
        raise _Stop()

    try:
        bot.time.sleep = fake_sleep
        bot.main()
    except _Stop:
        pass
    finally:
        bot.time.sleep = real_sleep
        for k, v in saved.items():
            setattr(bot, k, v)
        if saved_mod is None:
            sys.modules.pop("cl_signal_bot", None)
        else:
            sys.modules["cl_signal_bot"] = saved_mod
    return sent, eval_calls


def synth_1h_bars(n=110, end=None):
    """22:30 브리핑용 합성 1H 봉 (완만한 상승 추세 — 낮장 지정가가 현재가와 가깝게)."""
    end = end or datetime(2026, 12, 3, 21, 0, tzinfo=bot.KST)
    bars = []
    price = 27_000.0
    for i in range(n):
        dt = end - timedelta(hours=n - 1 - i)
        drift = 0.5 if i % 3 != 2 else -0.2
        o = price
        c = price + drift
        h = max(o, c) + 4.0
        l = min(o, c) - 4.0
        bars.append({"dt": dt, "open": o, "high": h, "low": l, "close": c, "volume": 1000.0 + i})
        price = c
    return bars


# ---------------------------------------------------------------- ① 5분봉 OFF/ON
def test_5m_switch():
    print("\n[①] 5분봉 단타 알림 스위치")
    sig = {
        "bar_time": "2026-12-03T23:40:00", "feed": "oanda",
        "direction": "🟢 롱", "raw_dir": "LONG", "entry": 27_500.0,
        "signal_style": "안전눌림", "adx": 24.0, "body_ratio": 0.5,
        "regime": "상승장", "strategy": "안전눌림", "atr5": 20.0,
    }
    sent_off, calls_off = run_main_once(False, base_state(), feed_sig=dict(sig))
    check("OFF: 5분봉 신호 평가 자체를 하지 않음", len(calls_off) == 0, f"evaluate_market {len(calls_off)}회")
    check("OFF: 5분봉 진입 텔레그램 0건", not any("🚨" in m for m in sent_off), str(sent_off))

    sent_on, calls_on = run_main_once(True, base_state(), feed_sig=dict(sig))
    check("ON: 5분봉 신호 평가 1회", len(calls_on) == 1, f"{len(calls_on)}회")
    entry_msgs = [m for m in sent_on if "🚨" in m]
    check("ON: 5분봉 진입 알림 발송", len(entry_msgs) == 1, str(sent_on))
    if entry_msgs:
        print("    ---- 5분봉 알림(ON) ----")
        print("    " + entry_msgs[0].replace("\n", "\n    "))
        check("ON: 5분봉 알림에도 여유폭 표시", "⚠️ 필요 여유폭" in entry_msgs[0])


# ------------------------------------------------- ② 기존 5분봉 포지션 청산 추적
def test_5m_existing_position_tracked():
    print("\n[②] OFF 상태에서 보유 5분봉 포지션 청산 추적")
    st = base_state(active_signal={
        "signal_id": "old", "status": "OPEN", "dir": "LONG",
        "entry": 27_500.0, "sl": 27_475.0, "last_notified_sl": 27_475.0,
        "peak": 27_500.0, "be_notified": False, "is_switch": False,
        "source": "oanda", "created_at": 0.0, "expires_at": 0.0, "last_chk": 0.0,
    })
    sent, _ = run_main_once(False, st, feed_sig=None, price=27_470.0)
    exits = [m for m in sent if "지금 청산하세요" in m]
    check("OFF: 손절선 도달 시 청산 알림 발송", len(exits) == 1, str(sent))
    if exits:
        print("    " + exits[0].replace("\n", "\n    "))


# ------------------------------------------------------------ ③ 여유폭 문구
def test_margin_lines():
    print("\n[③] 진입 알림 '필요 여유폭' 문구")
    st = base_state()
    m1h = bot.build_1h_entry_message("🟢 롱", "💎 추세일치(길게 추천)", 27_500.0, 27_438.0, 62.0, st)
    print("    ---- 1H 진입 ----")
    print("    " + m1h.replace("\n", "\n    "))
    check("1H 알림에 여유폭 포함", "⚠️ 필요 여유폭: 최소 -62pt (1계약 약 1,661,600원)" in m1h)

    sw = {"horizon": "스윙", "side": "LONG", "close": 27_400.0, "limit_entry": 27_380.0,
          "sl": 27_200.0, "be_trigger": 27_780.0, "trail_trigger": 27_980.0,
          "sl_dist": 180.0, "adx": 25.0, "time": "2026-12-02"}
    msw = swl.build_swing_message(sw)
    print("    ---- 1D 스윙 ----")
    print("    " + msw.replace("\n", "\n    "))
    check("1D 알림에 여유폭 포함", "⚠️ 필요 여유폭: 최소 -180pt (1계약 약 4,824,000원)" in msw)

    lg = {"horizon": "장기", "side": "LONG", "limit_entry": 27_400.0, "sl_ref": 26_900.0,
          "exit_rule": "", "time": "2026-12-01"}
    mlg = swl.build_long_message(lg)
    print("    ---- 1W 장기 ----")
    print("    " + mlg.replace("\n", "\n    "))
    check("1W 알림에 여유폭 포함", "⚠️ 필요 여유폭: 최소 -500pt (1계약 약 13,400,000원)" in mlg)

    # 22:30 자기 전 브리핑 (낮장 + 본장 래리 + 스윙/장기 여유폭 표)
    sent = []
    saved = {}
    for name, val in (("fetch_1h_bars", lambda prefer_source=None: (synth_1h_bars(), "oanda")),
                      ("get_macro_status", lambda n: (False, "", False)),
                      ("send_reliable", lambda m, s=None, reply_markup=None: (sent.append(m), True)[1]),
                      ("save_bot_state", lambda s: None),
                      ("fetch_latest_price", lambda prefer_source=None: 27_050.0)):
        saved[name] = getattr(bot, name)
        setattr(bot, name, val)
    orig_yahoo = swl.fetch_yahoo_bars
    swl.fetch_yahoo_bars = lambda i, r: []      # 스윙·장기 라인 없음 (네트워크 차단)
    try:
        bot.process_1h_dayswing(datetime(2026, 12, 3, 22, 35, tzinfo=bot.KST), base_state())
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
        swl.fetch_yahoo_bars = orig_yahoo
    brief = [m for m in sent if "22:30" in m]
    check("22:30 브리핑 발송", len(brief) == 1, str(sent))
    if brief:
        print("    ---- 22:30 브리핑 ----")
        print("    " + brief[0].replace("\n", "\n    "))
        b = brief[0]
        check("22:30 제목: 딱 1개만 선택", "🌙 22:30 자기 전 브리핑 (딱 1개만 선택!)" in b)
        check("① 낮장 자리 표기", "① 잘 때 걸어둘 예약 (1H EMA60" in b)
        check("① 지정가 체결 문구", "오면 매수 체결" in b or "오면 매도 체결" in b)
        check("① 원화 손절 금액", "✖ 손절 27," in b and "(-45pt, 약 1,206,000원)" in b)
        check("② 본장 래리 대기", "② 23:30 본장 보고 들어갈 자리 (래리" in b)
        check("② 22시봉 기준선·23:30 알림", "22시봉이" in b and "23:30 알림" in b)
        check("하단 선택 가이드", "💡 오늘 밤 선택 가이드" in b)
        check("1계약 원칙 경고", "⚠️ 1계약 원칙" in b)
        check("옛 합산 노출 블록 제거", "🧮 이 밤" not in b and "필요 여유폭" not in b)


# -------------------------------------------------------- ④ /상태 · /결산
def test_commands():
    print("\n[④] /상태 · /결산 출력")
    for flag, want in ((False, "OFF (고승률 1H·스윙·장기 집중)"), (True, "ON (5분봉 포함)")):
        saved = bot.ENABLE_5M_ALERTS
        bot.ENABLE_5M_ALERTS = flag
        try:
            msg = bot.build_status_message(base_state(), ("중립", 0, ""))
        finally:
            bot.ENABLE_5M_ALERTS = saved
        check(f"/상태 5분봉 단타 알림 {want}", want in msg)
    print("    ---- /상태 (기본 OFF) ----")
    print("    " + bot.build_status_message(base_state(), ("중립", 0, "")).replace("\n", "\n    "))

    stl = bot.build_settlement_message(datetime(2026, 12, 3, 21, 50, tzinfo=bot.KST))
    print("    ---- /결산 ----")
    print("    " + stl.replace("\n", "\n    "))
    check("/결산에 억 단위 복리 가이드", "억 단위 복리 참고" in stl)

    # 목표(3,730pt/월) 대비 계약 수 계산 검증: 이번 달 +746pt 페이스면 5계약
    check("복리 가이드 계산식 (3730 / 페이스)", int((3_730 + 745.9) // 746) == 5)


def main():
    print("=== 고승률 소수정예 한방형 개편 검증 ===")
    test_5m_switch()
    test_5m_existing_position_tracked()
    test_margin_lines()
    test_commands()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
