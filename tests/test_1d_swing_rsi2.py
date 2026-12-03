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


if __name__ == "__main__":
    test_rsi2_sl_cap_vs_low_atr()
    test_atr_filter_on_exact_same_bars()
    test_check_and_notify_blocks_consecutive_days()
    print("결과: 3 PASS / 0 FAIL")
