"""1D 일봉 스윙 개선(후보 F + ATR%<=1.8% + RSI2 SL 500pt 캡 + 보유 중 중복 차단) 단위 테스트."""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import nasdaq_swing_long as nsl

KST = timezone(timedelta(hours=9))


def _make_uptrend_bars(n: int = 80, step: float = 40.0, range_pt: float = 120.0, last_drop: float = 0.0) -> list[dict]:
    base_dt = datetime(2026, 1, 1, 9, 0, tzinfo=KST)
    bars = []
    p = 20000.0
    for i in range(n):
        if i >= n - 2 and last_drop:
            o = p
            c = p - last_drop
            h = o + range_pt * 0.3
            l = c - range_pt * 0.3
            p = c
        else:
            o = p
            c = p + step
            h = max(o, c) + range_pt * 0.4
            l = min(o, c) - range_pt * 0.4
            p = c
        bars.append({"time": base_dt + timedelta(days=i), "o": o, "h": h, "l": l, "c": c, "v": 1000.0})
    return bars


def test_rsi2_sl_cap_vs_low_atr():
    # 1) 고변동성(2*ATR > 500pt)이지만 ATR% <= 1.8% 구간: RSI2 신호에서 SL이 500pt로 캡되는지 확인
    bars = _make_uptrend_bars(80, step=45.0, range_pt=380.0, last_drop=35.0)
    old_cap = nsl.SWING_MAX_ATR_PCT
    try:
        nsl.SWING_MAX_ATR_PCT = 5.0
        sig = nsl.evaluate_swing_signal(bars)
        assert sig is not None and "RSI2" in sig["horizon"], f"RSI2 신호 기대, 실제: {sig}"
        assert sig["sl_dist"] == 500.0, f"RSI2 SL이 500pt 캡이어야 함: {sig['sl_dist']}"
        assert sig["sl"] == round(sig["limit_entry"] - 500.0, 2)
    finally:
        nsl.SWING_MAX_ATR_PCT = old_cap

    # 2) 저변동성(2*ATR < 500pt): 2*ATR 유지 확인
    bars_low = _make_uptrend_bars(80, step=45.0, range_pt=120.0, last_drop=35.0)
    sig_low = nsl.evaluate_swing_signal(bars_low)
    assert sig_low is not None and "RSI2" in sig_low["horizon"]
    assert 0 < sig_low["sl_dist"] < 500.0, f"저변동성에서는 2*ATR(<500) 유지 기대: {sig_low['sl_dist']}"


def test_atr_filter_on_exact_same_bars():
    bars = _make_uptrend_bars(80, step=45.0, range_pt=380.0, last_drop=35.0)
    old_max = nsl.SWING_MAX_ATR_PCT
    try:
        nsl.SWING_MAX_ATR_PCT = 2.5
        assert nsl.evaluate_swing_signal(bars) is not None
        nsl.SWING_MAX_ATR_PCT = 1.0
        assert nsl.evaluate_swing_signal(bars) is None
    finally:
        nsl.SWING_MAX_ATR_PCT = old_max


def test_check_and_notify_blocks_consecutive_days():
    bars1 = _make_uptrend_bars(80, step=45.0, range_pt=120.0, last_drop=35.0)
    bars2 = _make_uptrend_bars(81, step=45.0, range_pt=120.0, last_drop=35.0)
    sent = []
    with tempfile.TemporaryDirectory() as td:
        st_path = os.path.join(td, "swing_state.json")
        orig_file = nsl.SWING_STATE_FILE
        orig_fetch = nsl.fetch_yahoo_bars
        orig_send = nsl.send_telegram
        try:
            nsl.SWING_STATE_FILE = st_path
            nsl.send_telegram = lambda m: (sent.append(m), True)[1]
            # 1일차: 알림 발송 & swing_pos 기록
            nsl.fetch_yahoo_bars = lambda itv, rng: bars1 if itv == "1d" else []
            assert nsl.check_and_notify() is True
            assert len(sent) == 1
            with open(st_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            assert st.get("swing_pos") is not None

            # 2일차 연속 하락: 날짜 키는 다르지만 swing_pos 보유/대기 중이라 차단되어야 함
            nsl.fetch_yahoo_bars = lambda itv, rng: bars2 if itv == "1d" else []
            assert nsl.check_and_notify() is True
            assert len(sent) == 1, f"보유 중 연속일 알림이 차단되어야 함: {len(sent)}"
        finally:
            nsl.SWING_STATE_FILE = orig_file
            nsl.fetch_yahoo_bars = orig_fetch
            nsl.send_telegram = orig_send


def test_advance_swing_pos_trailing_missed_bars_and_expiry():
    bars = _make_uptrend_bars(80, step=45.0, range_pt=120.0, last_drop=0.0)
    sig_time = bars[-4]["time"].strftime("%Y-%m-%d")
    ema60 = [19000.0] * len(bars)
    atr14 = [100.0] * len(bars)

    # 1) 2거래일 내 체결 후 +3ATR 상승 → 추적 손절(peak - 1.5*ATR)로 청산 해제 확인
    b_trail = [dict(x) for x in bars]
    entry = 23000.0
    b_trail[-3]["l"] = entry - 10; b_trail[-3]["h"] = entry + 50; b_trail[-3]["c"] = entry + 20
    b_trail[-2]["h"] = entry + 400; b_trail[-2]["l"] = entry + 300; b_trail[-2]["c"] = entry + 350  # peak=23400 -> trail sl=23250
    b_trail[-1]["l"] = 23240.0; b_trail[-1]["h"] = 23380.0; b_trail[-1]["c"] = 23300.0  # 추적 손절 히트
    sp = {"side": "LONG", "time": sig_time, "last_checked": sig_time, "entry": entry, "sl": entry - 200.0, "atr": 100.0, "filled": False}
    new_sp, exit_key = nsl.advance_swing_pos(sp, b_trail, ema60, atr14)
    assert new_sp is None and exit_key == b_trail[-1]["time"].strftime("%Y-%m-%d"), "추적 손절 시 보유 해제되어야 함"

    # 2) 봇이 꺼져 있던 중간 봉(-2)에서 손절 후 마지막 봉(-1)에서 반등해도 누락 없이 해제
    b_mid = [dict(x) for x in bars]
    b_mid[-3]["l"] = entry - 10; b_mid[-3]["h"] = entry + 50; b_mid[-3]["c"] = entry + 20
    b_mid[-2]["l"] = entry - 250.0; b_mid[-2]["h"] = entry + 10; b_mid[-2]["c"] = entry - 50
    b_mid[-1]["l"] = entry; b_mid[-1]["h"] = entry + 200; b_mid[-1]["c"] = entry + 180
    sp2 = {"side": "LONG", "time": sig_time, "last_checked": sig_time, "entry": entry, "sl": entry - 200.0, "atr": 100.0, "filled": False}
    new_sp2, exit_key2 = nsl.advance_swing_pos(sp2, b_mid, ema60, atr14)
    assert new_sp2 is None and exit_key2 == b_mid[-2]["time"].strftime("%Y-%m-%d"), "중간 봉 손절도 놓치지 말아야 함"

    # 3) 첫 2거래일 미체결 시 3일째 터치 여부와 무관하게 만료 해제
    b_exp = [dict(x) for x in bars]
    b_exp[-3]["l"] = entry + 100; b_exp[-3]["h"] = entry + 200
    b_exp[-2]["l"] = entry + 100; b_exp[-2]["h"] = entry + 200
    b_exp[-1]["l"] = entry - 50; b_exp[-1]["h"] = entry + 50  # 3일째 터치
    sp3 = {"side": "LONG", "time": sig_time, "last_checked": sig_time, "entry": entry, "sl": entry - 200.0, "atr": 100.0, "filled": False}
    new_sp3, exit_key3 = nsl.advance_swing_pos(sp3, b_exp, ema60, atr14)
    assert new_sp3 is None and exit_key3 is None, "2거래일 미체결 시 만료 해제되어야 함"


if __name__ == "__main__":
    test_rsi2_sl_cap_vs_low_atr()
    test_atr_filter_on_exact_same_bars()
    test_check_and_notify_blocks_consecutive_days()
    test_advance_swing_pos_trailing_missed_bars_and_expiry()
    print("결과: 4 PASS / 0 FAIL")
