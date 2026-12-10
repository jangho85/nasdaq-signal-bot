#!/usr/bin/env python3
"""MIT22 (하이브리드 A · 2026-12-10) 검증 — 네트워크·텔레그램 없이 실행.

검증 항목
  ① 1D 상승추세 판정(EMA20>EMA60 · 진행 중 일봉 제외 · 표본 부족 None)
  ② 23:00 예약 알림: 22시봉 고점 = MIT 롱 예약가 · 손절 = 예약가 - min(90,max(30,ATR×1.1))
  ③ 23:30~00:59 돌파 체결(rule=mit22, 진입가=예약가) · 미돌파 시 그대로 대기 · 01:00 이후 체결 금지
  ④ 돌파 전 G1 신호가 먼저 나오면 G1 진입 + MIT22 예약 해제
  ⑤ 청산 추적: +30pt→진입+10pt 본절 · +150pt→고점-70pt · 1H 봉 마감마다(낮 포함) · 01:00 정리 없음
  ⑥ 01:00 미체결 예약 정리 + 취소 안내 1줄

실행: python3 tests/test_mit22_hybrid_a.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
from test_runtime_fixes import Patch, _bars_prevday_breakout, check, FAIL, PASS  # noqa: E402

KST = bot.KST


# ── 합성 데이터 ──────────────────────────────────────────────────────────────
def _daily_bars(end_date, n=120, step=2.0):
    """end_date(세션 날짜) 이전에 마감된 일봉 n개 — step>0 상승 / step<0 하락."""
    bars = []
    for i in range(n):
        dt = datetime(end_date.year, end_date.month, end_date.day, 23, 30, tzinfo=KST) - timedelta(days=n - i)
        base = 20_000.0 + step * i
        bars.append({"dt": dt, "open": base - 1, "high": base + 2, "low": base - 3, "close": base, "volume": 100})
    return bars


def _h1_bars(last_dt, n=100, base0=25_000.0, step=4.0):
    bars = []
    for i in range(n):
        dt = last_dt - timedelta(hours=n - 1 - i)
        base = base0 + step * i
        bars.append({"dt": dt, "open": base - 2, "high": base + 4, "low": base - 8, "close": base + 2, "volume": 100})
    return bars


def _state(**kw):
    st = {"active_signal": None, "active_1h_signal": None, "basis_offset": 38.5, "manual_offset": True,
          "mit22_target": None, "last_mit22_date": "", "last_1h_trade_date": ""}
    st.update(kw)
    return st


def _patched(sends, logs, h1_bars=None, daily_bars=None):
    p = Patch()
    p("send_reliable", lambda m, s, reply_markup=None: sends.append(m) or True)
    p("save_bot_state", lambda s: None)
    p("log_trade_event", lambda ev, d, px, st, **k: logs.append((ev, d, px, k.get("note", ""))))
    p("queue_entry_chart", lambda *a, **k: None)
    p("_cl_active", lambda: False)
    p("_risk_locked", lambda s, n: False)
    p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 38.5)
    p("get_past_daily_sr_levels", lambda d: ([], []))
    p("h1_bottom_short_levels", lambda *a, **k: None)
    if h1_bars is not None:
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in h1_bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: h1_bars[-1]["close"])
    if daily_bars is not None:
        p("fetch_yahoo_bars", lambda interval="5m", days=5: [dict(b) for b in daily_bars])
    return p


# ── ① 1D 추세 ────────────────────────────────────────────────────────────────
def test_daily_trend():
    print("\n[①] 1D 상승추세(EMA20>EMA60)")
    up = _daily_bars(datetime(2026, 12, 3).date(), step=+2.0)
    dn = _daily_bars(datetime(2026, 12, 3).date(), step=-2.0)
    check("상승 일봉 → True", bot.mit22_daily_trend_up(up, "2026-12-03") is True)
    check("하락 일봉 → False", bot.mit22_daily_trend_up(dn, "2026-12-03") is False)
    # 진행 중 일봉(세션 당일)은 쓰지 않는다: 당일 봉을 폭락시켜도 판정이 바뀌지 않아야 한다
    up2 = [dict(b) for b in up]
    up2.append({"dt": datetime(2026, 12, 3, 9, 30, tzinfo=KST), "open": 1.0, "high": 1.0, "low": 1.0,
                "close": 1.0, "volume": 1.0})
    check("진행 중(당일) 일봉 제외 — 상승 유지", bot.mit22_daily_trend_up(up2, "2026-12-03") is True)
    check("표본 60봉 미만 → None", bot.mit22_daily_trend_up(up[-30:], "2026-12-03") is None)


# ── ② 23:00 예약 알림 ────────────────────────────────────────────────────────
def test_prealert():
    print("\n[②] 23:00 MIT 롱 예약 알림")
    now = datetime(2026, 12, 3, 23, 0, 30, tzinfo=KST)          # 목 23:00 (22시봉 마감 직후)
    h1 = _h1_bars(now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1))
    sends, logs = [], []
    st = _state()
    bot._MIT22_DAILY_CACHE.clear()
    bot._MIT22_DAILY_FAIL_TS.clear()
    p = _patched(sends, logs, h1_bars=h1, daily_bars=_daily_bars(datetime(2026, 12, 3).date(), step=+2.0))
    try:
        ok = bot.send_mit22_prealert(now, st)
    finally:
        p.restore()
    t = st.get("mit22_target") or {}
    check("23:00 예약 알림 발송", ok is True and len(sends) == 1, str(sends))
    check("예약가 = 22시봉 고점", t.get("target") == bot.round_tick(h1[-1]["high"]), str(t))
    check("손절폭 = min(90,max(30,ATR14×1.1)) · 손절 = 예약가 - 손절폭",
          t.get("sl_pts") == bot.h1_sl_pts(bot.h1_atr14_from_bars(h1))
          and t.get("sl") == bot.round_tick(t["target"] - t["sl_pts"]), str(t))
    check("세션 날짜 저장", t.get("session_date") == bot.session_date_kst(now), str(t))
    check("알림 문구에 MIT 매수 예약가·손절", "MIT 매수 예약가" in sends[0] and "손절 예약가" in sends[0], sends[0][:200])
    check("1계약 원칙 경고(낮장 지정가와 동시 진입 금지)", "1계약 원칙" in sends[0], sends[0][:400])
    check("last_mit22_date 기록", st.get("last_mit22_date") == bot.session_date_kst(now))
    # 같은 날 두 번째 호출은 알림 없음
    sends2 = []
    p = _patched(sends2, [], h1_bars=h1, daily_bars=_daily_bars(datetime(2026, 12, 3).date(), step=+2.0))
    try:
        ok2 = bot.send_mit22_prealert(now + timedelta(minutes=3), st)
    finally:
        p.restore()
    check("같은 세션 1회만 발송", ok2 is False and not sends2, str(sends2))

    # 1D 하락 → 예약 없음
    st2 = _state()
    sends3 = []
    bot._MIT22_DAILY_CACHE.clear()
    bot._MIT22_DAILY_FAIL_TS.clear()
    p = _patched(sends3, [], h1_bars=h1, daily_bars=_daily_bars(datetime(2026, 12, 3).date(), step=-2.0))
    try:
        ok3 = bot.send_mit22_prealert(now, st2)
    finally:
        p.restore()
    check("1D 하락 → 예약·알림 없음", ok3 is False and st2.get("mit22_target") is None and not sends3)
    check("1D 하락도 하루 1회로 기록", st2.get("last_mit22_date") == bot.session_date_kst(now))

    # 보유 포지션 있으면 예약 없음
    st3 = _state(active_1h_signal={"dir": "LONG", "entry": 1.0, "sl": 0.0, "peak": 1.0})
    sends4 = []
    p = _patched(sends4, [], h1_bars=h1, daily_bars=_daily_bars(datetime(2026, 12, 3).date(), step=+2.0))
    try:
        ok4 = bot.send_mit22_prealert(now, st3)
    finally:
        p.restore()
    check("1H 보유 중 → 예약 없음", ok4 is False and not sends4)


# ── ③ 돌파 체결 ──────────────────────────────────────────────────────────────
def test_fill():
    print("\n[③] 23:30~00:59 돌파 체결")
    now = datetime(2026, 12, 3, 23, 31, 0, tzinfo=KST)
    st = _state(mit22_target={"session_date": bot.session_date_kst(now), "target": 26_000.0, "sl_pts": 60.0,
                              "sl": 25_940.0, "bar_dt": "2026-12-03T22:00:00+09:00",
                              "created": now.isoformat(), "last_chk": now.timestamp()})
    sends, logs = [], []
    p = _patched(sends, logs)
    p("_live_price_and_bars", lambda since: (25_990.0, []))
    try:
        filled = bot.check_mit22_fill(now, st)
    finally:
        p.restore()
    check("예약가 미만 → 체결 없음", filled is False and st.get("active_1h_signal") is None and st.get("mit22_target"))

    # 5분봉 고가로 뚫은 경우(폴링 사이 꼬리)
    hi_bar = {"dt": now - timedelta(minutes=1), "open": 25_995.0, "high": 26_001.0, "low": 25_990.0, "close": 25_996.0}
    p = _patched(sends, logs)
    p("_live_price_and_bars", lambda since: (25_996.0, [hi_bar]))
    try:
        filled = bot.check_mit22_fill(now, st)
    finally:
        p.restore()
    sig = st.get("active_1h_signal") or {}
    check("예약가 돌파 → 체결", filled is True and len(sends) == 1, str(sends))
    check("rule=mit22 · LONG · 진입가=예약가", sig.get("rule") == "mit22" and sig.get("dir") == "LONG"
          and sig.get("entry") == 26_000.0, str(sig))
    check("손절 = 진입가 - 손절폭", sig.get("sl") == 25_940.0, str(sig))
    check("예약 해제 · 당일 1H 진입 기록", st.get("mit22_target") is None and st.get("last_1h_trade_date") == bot.session_date_kst(now))
    check("last_move_bar = 진입 중인 봉(첫 이동은 다음 봉 마감)", sig.get("last_move_bar") == now.replace(minute=0, second=0, microsecond=0).isoformat(), str(sig.get("last_move_bar")))
    check("매매일지 1H_ENTRY rule=mit22", any(l[0] == "1H_ENTRY" and l[3].startswith("rule=mit22") for l in logs), str(logs))
    check("체결 알림 문구", "MIT22 체결" in sends[0], sends[0][:200])

    # 00:30 체결: 체결 전 23시봉 고점으로 본절이 당겨지지 않는다(첫 이동은 다음 봉 마감)
    now4 = datetime(2026, 12, 4, 0, 30, 0, tzinfo=KST)
    st4 = _state(mit22_target={"session_date": bot.session_date_kst(now4), "target": 26_000.0, "sl_pts": 60.0,
                               "sl": 25_940.0, "bar_dt": "2026-12-03T22:00:00+09:00",
                               "created": now4.isoformat(), "last_chk": now4.timestamp()})
    bar_hi = {"dt": now4 - timedelta(minutes=1), "open": 26_000.0, "high": 26_100.0, "low": 25_998.0, "close": 26_050.0}
    p = _patched([], logs)
    p("_live_price_and_bars", lambda since: (26_050.0, [bar_hi]))
    try:
        bot.check_mit22_fill(now4, st4)
        bot.process_1h_dayswing(now4 + timedelta(seconds=30), st4)
    finally:
        p.restore()
    sig4 = st4.get("active_1h_signal") or {}
    check("00:30 체결 · 손절선 유지(체결 전 고점 무시)", sig4.get("rule") == "mit22" and sig4.get("sl") == 25_940.0, str(sig4))

    # 01:00 이후는 신규 체결 금지
    late = datetime(2026, 12, 4, 1, 5, 0, tzinfo=KST)
    st2 = _state(mit22_target={"session_date": bot.session_date_kst(now), "target": 26_000.0, "sl_pts": 60.0,
                               "sl": 25_940.0, "bar_dt": "2026-12-03T22:00:00+09:00",
                               "created": now.isoformat(), "last_chk": now.timestamp()})
    p = _patched([], [])
    p("_live_price_and_bars", lambda since: (26_100.0, []))
    try:
        filled2 = bot.check_mit22_fill(late, st2)
    finally:
        p.restore()
    check("01:00 이후 체결 금지", filled2 is False and st2.get("active_1h_signal") is None)


# ── ④ G1 폴백 ────────────────────────────────────────────────────────────────
def test_g1_fallback():
    print("\n[④] 돌파 전 G1 신호 선점")
    now = datetime(2026, 12, 3, 23, 30, 20, tzinfo=KST)
    bars = _bars_prevday_breakout(now)
    st = _state(mit22_target={"session_date": bot.session_date_kst(now), "target": float(bars[-1]["close"]) + 50.0,
                              "sl_pts": 60.0, "sl": float(bars[-1]["close"]) - 10.0,
                              "bar_dt": bars[-1]["dt"].isoformat(), "created": now.isoformat(),
                              "last_chk": now.timestamp()})
    sends, logs = [], []
    p = _patched(sends, logs, h1_bars=bars)
    p("_live_price_and_bars", lambda since: (float(bars[-1]["close"]), []))
    try:
        bot.process_1h_dayswing(now, st)
    finally:
        p.restore()
    sig = st.get("active_1h_signal") or {}
    check("G1 신호로 진입", sig.get("rule") == "prevday_break", str(sig))
    check("MIT22 예약 해제", st.get("mit22_target") is None)
    check("예약가보다 낮은 가격이라 MIT 체결은 없음",
          not any(l[0] == "1H_ENTRY" and l[3].startswith("rule=mit22") for l in logs), str(logs))


# ── ⑤ 청산 추적 ──────────────────────────────────────────────────────────────
def _mit22_sig(entry=26_000.0, sl=25_940.0, last_move_bar="2026-12-03T23:00:00+09:00"):
    return {"dir": "LONG", "entry": entry, "sl": sl, "peak": entry, "rule": "mit22",
            "last_move_bar": last_move_bar, "be_notified": False, "last_notified_sl": sl}


def test_tracking():
    print("\n[⑤] +30/+10 본절 · 150/70 추적 (1H 봉 마감마다)")
    p = bot.h1_exit_params("mit22")
    check("파라미터 = 30/10 · 150/70 · 매봉 · 01:00 정리 없음",
          (p["be"], p["lock"], p["start"], p["gap"], p["move_hours"], p["at01"]) == (30.0, 10.0, 150.0, 70.0, None, False),
          str(p))
    check("오버나잇 규칙(01:00 정리 없음)", bot.h1_is_overnight("mit22") is True)

    # 00:00 마감(00시봉) 까지 고점 26040 → 본절 진입가+10
    now = datetime(2026, 12, 4, 1, 0, 30, tzinfo=KST)
    sig = _mit22_sig()
    bars = [{"dt": datetime(2026, 12, 4, 0, m, tzinfo=KST), "open": 26_000.0, "high": 26_040.0, "low": 25_995.0, "close": 26_030.0}
            for m in range(0, 60, 5)]
    res = bot.h1_track_update(sig, now, 26_030.0, bars)
    check("+30pt 도달 → 본절 손절선 진입가+10", sig["sl"] == 26_010.0, str(sig))
    check("본절 이동 알림 종류 = be", res["moves"] and res["moves"][0][0] == "be", str(res))
    check("손절 미터치", res["exit_px"] is None)

    # 낮 12:00 봉 마감에도 이동(밤만 이동이 아님) + +150pt → 고점-70
    now2 = datetime(2026, 12, 4, 13, 0, 30, tzinfo=KST)
    sig2 = _mit22_sig(last_move_bar="2026-12-04T11:00:00+09:00")
    bars2 = [{"dt": datetime(2026, 12, 4, 12, m, tzinfo=KST), "open": 26_100.0, "high": 26_160.0, "low": 26_090.0, "close": 26_150.0}
             for m in range(0, 60, 5)]
    res2 = bot.h1_track_update(sig2, now2, 26_150.0, bars2)
    check("낮 1H 봉 마감에도 손절선 이동", bool(res2["moves"]), str(res2))
    check("+150pt → 고점-70pt 추적", sig2["sl"] == 26_090.0, str(sig2))
    check("추적 이동 종류 = trail", res2["moves"] and res2["moves"][0][0] == "trail", str(res2))

    # 손절선이 내려가지 않는다(고점 갱신 없으면 유지)
    sig3 = _mit22_sig(sl=26_010.0, last_move_bar="")
    bars3 = [{"dt": datetime(2026, 12, 4, 0, m, tzinfo=KST), "open": 26_050.0, "high": 26_055.0, "low": 26_020.0, "close": 26_030.0}
             for m in range(0, 30, 5)]
    bot.h1_track_update(sig3, now, 26_030.0, bars3)
    check("손절선 하향 없음", sig3["sl"] >= 26_010.0, str(sig3))

    # 01:00 정리 없음: 미보호여도 02:00 에 청산 알림/포지션 종료 없음
    st = _state(active_1h_signal=_mit22_sig(sl=25_940.0, last_move_bar=""))
    sends, logs = [], []
    p = _patched(sends, logs)
    p("_live_price_and_bars", lambda since: (26_000.0, []))
    try:
        bot.process_1h_dayswing(datetime(2026, 12, 4, 2, 0, 30, tzinfo=KST), st)
    finally:
        p.restore()
    check("01:00 정리 없음(미보호여도 보유 유지)", st.get("active_1h_signal") is not None, str(st.get("active_1h_signal")))
    check("01:00 정리 알림 없음", not any("지금 청산하세요" in m for m in sends), str(sends))


def test_move_alert_switch_off():
    print("\n[⑤-2] 손절선 이동 알림은 스위치 OFF여도 MIT22는 발송")
    now = datetime(2026, 12, 4, 1, 0, 30, tzinfo=KST)
    sig = _mit22_sig(last_move_bar="2026-12-03T23:00:00+09:00")
    st = _state(active_1h_signal=sig)
    bars = [{"dt": datetime(2026, 12, 4, 0, m, tzinfo=KST), "open": 26_000.0, "high": 26_045.0, "low": 25_998.0, "close": 26_040.0}
            for m in range(0, 60, 5)]
    sends, logs = [], []
    p = _patched(sends, logs)
    p("_live_price_and_bars", lambda since: (26_040.0, bars))
    p("ENABLE_1H_SL_MOVE_ALERTS", False)
    try:
        bot.process_1h_dayswing(now, st)
    finally:
        p.restore()
    check("MIT22 본절 이동 1줄 발송(스위치 OFF)", any("본절" in m and "HTS 손절 예약" in m for m in sends), str(sends)[:400])
    check("손절선 반영", (st.get("active_1h_signal") or {}).get("sl") == 26_010.0, str(st.get("active_1h_signal")))


# ── ⑥ 01:00 미체결 정리 ──────────────────────────────────────────────────────
def test_expire():
    print("\n[⑥] 01:00 미체결 예약 정리")
    now = datetime(2026, 12, 3, 23, 40, tzinfo=KST)
    st = _state(mit22_target={"session_date": bot.session_date_kst(now), "target": 26_000.0, "sl_pts": 60.0,
                              "sl": 25_940.0, "bar_dt": "2026-12-03T22:00:00+09:00", "created": now.isoformat()})
    sends, logs = [], []
    p = _patched(sends, logs)
    try:
        bot.send_mit22_prealert  # noqa: B018 (패치 불필요)
        got = bot.expire_mit22_target(datetime(2026, 12, 4, 0, 59, 30, tzinfo=KST), st)
        check("00:59 까지는 유지", got is False and st.get("mit22_target") is not None)
        got2 = bot.expire_mit22_target(datetime(2026, 12, 4, 1, 0, 30, tzinfo=KST), st)
    finally:
        p.restore()
    check("01:00 이후 예약 정리", got2 is True and st.get("mit22_target") is None)
    check("취소 안내 1줄", any("MIT22 미체결" in m and "취소" in m for m in sends), str(sends))

    # 이전 세션 예약은 조용히 폐기
    sends2 = []
    st2 = _state(mit22_target={"session_date": "2026-12-02", "target": 26_000.0, "sl_pts": 60.0,
                               "sl": 25_940.0, "bar_dt": "2026-12-02T22:00:00+09:00"})
    p = _patched(sends2, [])
    try:
        got3 = bot.expire_mit22_target(datetime(2026, 12, 3, 23, 0, 30, tzinfo=KST), st2)
    finally:
        p.restore()
    check("이전 세션 예약 폐기", got3 is True and st2.get("mit22_target") is None and not sends2, str(sends2))


def main():
    print("=== MIT22 (하이브리드 A) 검증 ===")
    test_daily_trend()
    test_prealert()
    test_fill()
    test_g1_fallback()
    test_tracking()
    test_move_alert_switch_off()
    test_expire()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
