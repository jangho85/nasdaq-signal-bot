"""1D 스윙 추적 알림 · 1W 보유 중 재신호 차단 · 12주선 문구 단위 테스트 (네트워크·텔레그램 없이 실행)."""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_swing_long as nsl  # noqa: E402
from test_1d_swing_rsi2 import _make_uptrend_bars  # noqa: E402

PASS = [0]


def ok(name, cond, info=""):
    assert cond, f"{name} {info}"
    PASS[0] += 1
    print(f"  ✅ {name}")


def _run(dbars, sent, st_path, lg=None, wbars=None):
    orig = (nsl.SWING_STATE_FILE, nsl.fetch_yahoo_bars, nsl.send_telegram, nsl.evaluate_long_signal)
    try:
        nsl.SWING_STATE_FILE = st_path
        nsl.send_telegram = lambda m: (sent.append(m), True)[1]
        nsl.fetch_yahoo_bars = lambda itv, rng: dbars if itv == "1d" else (wbars or [])
        if lg is not None:
            nsl.evaluate_long_signal = lambda w: lg
        return nsl.check_and_notify()
    finally:
        nsl.SWING_STATE_FILE, nsl.fetch_yahoo_bars, nsl.send_telegram, nsl.evaluate_long_signal = orig


def test_swing_exit_alert():
    print("\n[1] 1D 스윙 청산·만료 알림")
    bars = _make_uptrend_bars(80, step=45.0, range_pt=120.0)
    sig_time = bars[-4]["time"].strftime("%Y-%m-%d")
    entry = 23000.0
    b = [dict(x) for x in bars]
    b[-3].update(l=entry - 10, h=entry + 50, c=entry + 20)
    b[-2].update(l=entry - 250, h=entry + 10, c=entry - 50)   # 손절(entry-200) 터치
    b[-1].update(l=entry, h=entry + 100, c=entry + 50)
    with tempfile.TemporaryDirectory() as td:
        st = os.path.join(td, "s.json")
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"swing_pos": {"side": "LONG", "time": sig_time, "last_checked": sig_time, "entry": entry,
                                     "sl": entry - 200.0, "atr": 100.0, "filled": False},
                       "last_swing": "x"}, f)
        sent = []
        _run(b, sent, st)
        exits = [m for m in sent if "🔔 청산 · 일봉 스윙" in m]
        ok("손절 청산 시 텔레그램 발송", len(exits) == 1, str(sent))
        ok("청산 알림에 pt·원화 손익", "-200pt" in exits[0] and "-5,366,700원" in exits[0], exits[0])
        state = json.load(open(st, encoding="utf-8"))
        ok("청산 후 swing_pos 해제", state.get("swing_pos") is None)
        sent2 = []
        _run(b, sent2, st)
        ok("같은 청산을 다시 보내지 않음", not any("🔔 청산 · 일봉 스윙" in m for m in sent2), str(sent2))

    # 미체결 만료
    b2 = [dict(x) for x in bars]
    for k in (-3, -2):
        b2[k].update(l=entry + 100, h=entry + 200)
    with tempfile.TemporaryDirectory() as td:
        st = os.path.join(td, "s.json")
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"swing_pos": {"side": "LONG", "time": sig_time, "last_checked": sig_time, "entry": entry,
                                     "sl": entry - 200.0, "atr": 100.0, "filled": False}, "last_swing": "x"}, f)
        sent = []
        _run(b2, sent, st)
        ok("2거래일 미체결 만료 시 지정가 취소 안내", any("지정가 주문을 취소" in m for m in sent), str(sent))


def test_swing_pending_retry():
    print("\n[2] 추적 알림 전송 실패 시 다음 점검에 재전송")
    sp = {"side": "SHORT", "entry": 20000.0, "exit_reason": "ema60", "exit_px": 20100.0}
    msg = nsl.build_swing_track_message(sp, None, "2026-03-02", True, 20200.0)
    ok("숏 EMA60 이탈 청산 문구(HTS 예약 불가 안내)", msg and "60일선" in msg and "-100pt" in msg, str(msg))
    bars = _make_uptrend_bars(80, step=45.0, range_pt=120.0)
    with tempfile.TemporaryDirectory() as td:
        st = os.path.join(td, "s.json")
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"swing_pending_msgs": ["대기 알림"], "last_swing": "x"}, f)
        orig = (nsl.SWING_STATE_FILE, nsl.fetch_yahoo_bars, nsl.send_telegram)
        try:
            nsl.SWING_STATE_FILE = st
            nsl.fetch_yahoo_bars = lambda itv, rng: bars if itv == "1d" else []
            nsl.send_telegram = lambda m: False
            r = nsl.check_and_notify()
        finally:
            nsl.SWING_STATE_FILE, nsl.fetch_yahoo_bars, nsl.send_telegram = orig
        state = json.load(open(st, encoding="utf-8"))
        ok("실패 시 대기열 유지 + False 반환", state.get("swing_pending_msgs") == ["대기 알림"] and r is False)
        sent = []
        _run(bars, sent, st)
        state = json.load(open(st, encoding="utf-8"))
        ok("다음 점검에 재전송 후 대기열 비움", "대기 알림" in sent and not state.get("swing_pending_msgs"))


def test_weekly_block_and_text():
    print("\n[3] 1W 보유 중 재신호 차단 · 12주선 문구")
    bars = _make_uptrend_bars(80, step=45.0, range_pt=120.0)
    lg = {"horizon": "장기", "side": "LONG", "close": 21000.0, "limit_entry": 21000.0, "sl_ref": 20500.0,
          "exit_rule": "x", "time": "2026-03-02"}
    ok("1W 알림 문구가 12주선", "12주선 2주 연속" in nsl.build_long_message(lg) and "10주선" not in nsl.build_long_message(lg))
    with tempfile.TemporaryDirectory() as td:
        st = os.path.join(td, "s.json")
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"long_pos": {"side": "LONG", "time": "2026-02-02", "entry": 20000.0}, "last_swing": "x"}, f)
        sent = []
        _run(bars, sent, st, lg=lg)
        state = json.load(open(st, encoding="utf-8"))
        ok("같은 방향 보유 중 재신호 차단", not any("주봉 장기" in m for m in sent), str(sent))
        ok("보유 기록 덮어쓰지 않음", state["long_pos"]["time"] == "2026-02-02")
        lg_s = dict(lg, side="SHORT", time="2026-03-09", sl_ref=21500.0)
        sent = []
        _run(bars, sent, st, lg=lg_s)
        state = json.load(open(st, encoding="utf-8"))
        ok("반대 방향 신호는 기존 포지션 정리 안내와 함께 발송", any("먼저 정리" in m for m in sent), str(sent))
        ok("반대 신호 후 long_pos 교체(sl_ref 저장)", state["long_pos"]["side"] == "SHORT" and state["long_pos"]["sl_ref"] == 21500.0)


def _weekly_bars(n=70, last_two_below=True):
    from datetime import datetime, timedelta
    base = datetime(2025, 1, 6, 9, 0, tzinfo=nsl.ET)
    out, p = [], 20000.0
    for i in range(n):
        c = p + 50.0
        if last_two_below and i >= n - 2:
            c = p - 900.0
        out.append({"time": base + timedelta(weeks=i), "o": p, "h": max(p, c) + 20, "l": min(p, c) - 20, "c": c, "v": 1.0})
        p = c
    return out


def test_weekly_exit_guards():
    print("\n[4] 1W 청산·손절 가드")
    bars = _make_uptrend_bars(80, step=45.0, range_pt=120.0)
    wb = _weekly_bars()
    last_key = wb[-1]["time"].strftime("%Y-%m-%d")
    with tempfile.TemporaryDirectory() as td:
        st = os.path.join(td, "s.json")
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"long_pos": {"side": "LONG", "time": last_key, "entry": 20000.0, "sl_ref": 1.0}, "last_swing": "x"}, f)
        sent = []
        _run(bars, sent, st, lg=None, wbars=wb)
        ok("신호 주봉 자체로는 12주선 청산 안 함", not any("청산 알림" in m for m in sent), str(sent))
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"long_pos": {"side": "LONG", "time": "2024-01-01", "entry": 30000.0}, "last_swing": "x"}, f)
        sent = []
        _run(bars, sent, st, lg=None, wbars=wb)
        ok("예전 long_pos(sl_ref 없음)도 12주선 2주 이탈 청산", any("청산 알림" in m for m in sent), str(sent))
        with open(st, "w", encoding="utf-8") as f:
            json.dump({"long_pos": {"side": "LONG", "time": "2024-01-01", "entry": wb[-2]["c"] + 100, "sl_ref": wb[-1]["l"] + 10}, "last_swing": "x"}, f)
        sent = []
        _run(bars, sent, st, lg=None, wbars=wb)
        stop = [m for m in sent if "방어선 도달 · 주봉 장기" in m]
        ok("주봉 방어선 터치 알림에 pt·원화 손익", len(stop) == 1 and "pt" in stop[0] and "원" in stop[0], str(sent))


if __name__ == "__main__":
    test_swing_exit_alert()
    test_swing_pending_retry()
    test_weekly_block_and_text()
    test_weekly_exit_guards()
    print(f"\n결과: {PASS[0]} PASS / 0 FAIL")
