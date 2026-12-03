"""1D 일봉 스윙 개선(후보 F + SL캡 500pt + ATR%<=1.8%) 단위 테스트."""
import os
import sys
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


def test_sl_cap_500():
    # range_pt가 큰 고변동성 장에서 SL 거리가 500pt를 넘지 않는지 확인
    bars = _make_uptrend_bars(80, step=50.0, range_pt=450.0, last_drop=25.0)
    # 20EMA 눌림 양봉 조건을 만들기 위해 마지막 봉 바로 앞과 마지막 봉 조정
    bars[-1]["o"] = bars[-2]["c"] - 10.0
    bars[-1]["c"] = bars[-2]["c"] + 20.0
    bars[-1]["l"] = bars[-2]["c"] - 400.0
    bars[-1]["h"] = bars[-1]["c"] + 50.0
    sig = nsl.evaluate_swing_signal(bars)
    assert sig is not None, "신호가 나와야 함"
    assert sig["sl_dist"] <= 500.0, f"SL 거리가 500pt 캡을 초과함: {sig['sl_dist']}"


def test_rsi2_long_triggers_and_atr_filter_blocks():
    # 저변동성 상승장 + 마지막 날 RSI2<=12 눌림(음봉이지만 20EMA 위 유지)
    bars = _make_uptrend_bars(80, step=45.0, range_pt=120.0, last_drop=35.0)
    sig = nsl.evaluate_swing_signal(bars)
    assert sig is not None and sig["side"] == "LONG", f"RSI2 롱 신호 기대, 실제: {sig}"
    assert "RSI2" in sig["horizon"], f"RSI2 규칙명 포함 기대, 실제: {sig['horizon']}"

    # 동일 구조에서 ATR% > 1.8% 고변동성이면 차단
    bars_high_atr = _make_uptrend_bars(80, step=45.0, range_pt=700.0, last_drop=35.0)
    sig_blocked = nsl.evaluate_swing_signal(bars_high_atr)
    assert sig_blocked is None, f"ATR% > 1.8% 일 때는 차단되어야 함, 실제: {sig_blocked}"


if __name__ == "__main__":
    test_sl_cap_500()
    test_rsi2_long_triggers_and_atr_filter_blocks()
    print("결과: 2 PASS / 0 FAIL")
