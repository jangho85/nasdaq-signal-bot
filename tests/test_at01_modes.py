#!/usr/bin/env python3
"""01:00 이후 운용 후보(백테스트 모드) + 1H 현재가 조회 실패 시 진입 보류 테스트 (네트워크 없이 실행)."""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_h1_rules as bt  # noqa: E402
import test_issue11_m1_m3 as m13  # noqa: E402
import test_h1_rules as th  # noqa: E402

PASS = FAIL = 0


def chk(cond, name):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}")


def B(dt, o, h, l, c):
    return {"dt": dt, "open": o, "high": h, "low": l, "close": c}


D = datetime(2026, 3, 6, 0, 0, tzinfo=bot.KST)   # 00시봉(00:00~01:00)


def test_freeze_peak_overnight():
    print("\n[1] freeze: 창구 밖에서도 peak 갱신 → 다음 창구에서 peak-70로 이동")
    bars = [B(D, 21000, 21010, 20990, 21005),                        # 00시봉: 아무 일 없음
            B(D + timedelta(hours=3), 21005, 21200, 21000, 21150),   # 03시봉: +200 (창구 밖, 이동 불가)
            B(D + timedelta(hours=23), 21150, 21160, 21140, 21150),  # 다음 날 23시봉: 창구 → sl=21200-70=21130
            B(D + timedelta(hours=24), 21150, 21155, 21100, 21120)]  # 다음 봉: 시가 21150 < sl → 시가 체결
    _, pnl = bt.run_exit(bars, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True)
    chk(pnl == 130.0, f"밤새 고점 21200 반영, 다음 창구 이동(21200-70=21130) 후 21130 청산 +130.0pt ({pnl})")


def test_at01_modes():
    print("\n[2] --exit-at-01 · --at01 protect_or_close")
    up = [B(D, 21000, 21050, 20995, 21030), B(D + timedelta(hours=1), 21030, 21300, 21020, 21250),
          B(D + timedelta(hours=2), 21250, 21260, 20900, 20900)]
    _, p_exit = bt.run_exit(up, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True, at01="exit")
    chk(p_exit == 30.0, f"exit: 00시봉 종가 21030에서 청산 +30.0pt ({p_exit})")
    _, p_keep = bt.run_exit(up, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True, at01="protect_or_close")
    chk(p_keep == 5.0, f"protect_or_close: +50 도달(본절 21005) → 유지, 이후 본절 청산 +5.0pt ({p_keep})")
    flat = [B(D, 21000, 21020, 20980, 20990), B(D + timedelta(hours=1), 20990, 21300, 20985, 21250)]
    _, p_cut = bt.run_exit(flat, 0, "SHORT", 21000.0, 21050.0, False, freeze_after_01=True, at01="protect_or_close")
    chk(p_cut == 10.0, f"protect_or_close: 미보호(숏 +20) → 00시봉 종가 청산 +10.0pt ({p_cut})")
    # 진입 당일 01:00 만 적용(다음 날 00시봉에서는 다시 청산하지 않음)
    later = [B(D - timedelta(hours=1), 21000, 21100, 20995, 21090), B(D, 21090, 21095, 21080, 21085),
             B(D + timedelta(hours=24), 21085, 21090, 21080, 21085), B(D + timedelta(hours=25), 21085, 21086, 21000, 21000)]
    _, p_l = bt.run_exit(later, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True, at01="protect_or_close")
    chk(p_l == 30.0, f"보호된 포지션은 다음 날 00시봉에도 유지, 추적 손절 21030(고점-70) 청산 +30.0pt ({p_l})")


def test_trail():
    print("\n[3] --trail ACT,DIST (증권사 서버 측 1단계)")
    bars = [B(D + timedelta(hours=2), 21000, 21120, 20990, 21110),   # 창구 밖이어도 서버가 추적: sl=21120-40=21080
            B(D + timedelta(hours=3), 21110, 21115, 21070, 21075)]
    _, p = bt.run_exit(bars, 0, "LONG", 21000.0, 20950.0, False, freeze_after_01=True, trail=(80.0, 40.0))
    chk(p == 80.0, f"+120 후 40pt 추적 → 21080 청산 +80.0pt ({p})")
    bars2 = [B(D + timedelta(hours=2), 21000, 21060, 20990, 21050), B(D + timedelta(hours=3), 21050, 21055, 20940, 20945)]
    _, p2 = bt.run_exit(bars2, 0, "LONG", 21000.0, 20950.0, False, trail=(80.0, 40.0))
    chk(p2 == -50.0, f"act 미도달이면 본절 없이 원 손절 -50.0pt ({p2})")


def test_simulate_and_cli():
    print("\n[4] simulate·CLI: 01시 모드는 00시봉(01:00 진입) 판정 제외, 진단 표 출력")
    b5 = th._synth_5m()
    b1 = th._to_1h(b5)
    with tempfile.TemporaryDirectory() as d:
        c1, c5 = os.path.join(d, "h1.csv"), os.path.join(d, "m5.csv")
        th._write(c1, b1)
        th._write(c5, b5)
        bars, lower = bt.load_csv(c1), bt.Lower(bt.load_csv(c5))
        ctx = bt.prepare(bars)
        rules = bt.combos()[0][1]
        base = bt.simulate(bars, 0, len(bars), rules, lower, ctx, freeze_after_01=True)
        a = bt.simulate(bars, 0, len(bars), rules, lower, ctx, freeze_after_01=True, at01="protect_or_close")
        chk(not any(t["dt"].hour == 1 for t in a), "protect_or_close: 01:00 진입 없음")
        chk(len(base) > 0 and len(a) > 0, f"거래 발생 (기준 {len(base)} · C {len(a)})")
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            txt = bt.main([c1, "--lower", c5, "--freeze-after-01", "--split-at01", "--pre-g1"])  # TR90/40 전용 진단
            txt2 = bt.main([c1, "--lower", c5, "--exit-at-01"])
            txt3 = bt.main([c1, "--lower", c5, "--trail", "80,35"])
        chk("01:00 보호됨" in txt and "01:00 미보호" in txt and "00시봉 진입" in txt, "진단 3그룹 표 출력")
        rows = [ln for ln in txt.split("[진단")[1].splitlines() if ln.startswith("| 0")]
        n_diag = sum(int(r.split("|")[2].strip().rstrip("회")) for r in rows)
        chk(n_diag == len(base), f"진단 그룹 건수 합 = freeze 기준 거래 수 ({n_diag} / {len(base)})")
        chk("at01=exit" in txt2 and "trail=(80.0, 35.0)" in txt3, "CLI 옵션이 모드 안내에 반영")


def test_live_none_skips():
    print("\n[5] 실전: 현재가 조회 실패(None)면 진입하지 않고 봉도 처리 완료로 기록하지 않음")
    bars = m13.make_1h_bars(80, datetime(2026, 3, 2, 15, 0, tzinfo=bot.KST))
    last = bars[-1]
    last["dt"] = datetime(2026, 3, 5, 22, 0, tzinfo=bot.KST)
    # 2026-12-16: 예전 꼬리(low=open-25)는 넓은 꼬리봉 차단 필터(폭≥1.5×ATR & 몸통≤0.4×폭)에
    #   걸려 진입 자체가 없어진다 → 이 테스트의 관심사(진입가·재판정)만 남기고 일반 봉(폭 17·몸통 10)으로 둔다.
    last["low"] = last["open"] - 5.0
    last["close"] = last["open"] + 10.0
    last["high"] = last["close"] + 2.0
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": 40.0, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    now = datetime(2026, 3, 5, 23, 30, tzinfo=bot.KST)
    with patch.object(bot, "fetch_1h_bars", return_value=(bars, "OANDA:NAS100USD")), \
         patch.object(bot, "send_reliable", return_value=True), \
         patch.object(bot, "save_bot_state"), patch.object(bot, "log_trade_event"), \
         patch.object(bot, "queue_entry_chart"), \
         patch.object(bot, "h1_bottom_short_levels", return_value=None):
        with patch.object(bot, "fetch_latest_price", return_value=None):
            bot.process_1h_dayswing(now, state)
        chk(state.get("active_1h_signal") is None, "None이면 진입 신호 없음")
        chk(state.get("last_1h_bar", "") == "", "봉을 처리 완료로 기록하지 않음(다음 루프 재판정)")
        with patch.object(bot, "fetch_latest_price", return_value=last["close"] + 3.0):
            bot.process_1h_dayswing(now, state)
        sig = state.get("active_1h_signal")
        chk(sig is not None and sig["entry"] == bot.round_tick(last["close"] + 3.0), "시세 복구 후 같은 봉으로 진입(현재가 기준)")


if __name__ == "__main__":
    test_freeze_peak_overnight()
    test_at01_modes()
    test_trail()
    test_simulate_and_cli()
    test_live_none_skips()
    print(f"\n결과: {PASS} PASS / {FAIL} FAIL")
    sys.exit(1 if FAIL else 0)
