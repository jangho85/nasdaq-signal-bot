#!/usr/bin/env python3
"""보조 2종 독립 시그널 + ③안 청산 상수 검증 (네트워크·텔레그램 없이 실행).

검증 항목
  ① ③안 상수 — 추세형 50/20 · 200/200, daily_sr 35/5 · 90/70, MIT22 본절 30 유지, 빗각 불변
  ② 지표 — 켈트너 EMA20±3.5×ATR21 · 스토캐스틱 9/K1/D5 · 4H 리샘플(KST 00·04·08·12·16·20)
  ③ 창구 — 진입봉 시가 23:30~01:00 KST 판정
  ④ 진입 알림 — 포지션·진입 자리·청산 기준 문구 · 세션당 1회 · 같은 봉 중복 없음
  ⑤ 포지션 무관 — 다른 포지션을 보유해도 독립 발송
  ⑥ 청산 알림 — 진입 때 잡은 자리가 청산 조건에 닿으면 1회
  ⑦ 스토캐스틱 이벤트 — %K<25 상향 진입 / %K>85 하향 청산
  ⑧ 탐색 엔진 대조(있을 때만) — all_ind_work/inds.py 와 켈트너·스토캐스틱 값 동일

실행: python3 tests/test_supp_signals.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
from test_runtime_fixes import Patch, check, FAIL, PASS  # noqa: E402

KST = bot.KST
SKIP = []


def skip(name):
    SKIP.append(name)
    print(f"  ⏭️ {name}")


# ── 합성 데이터 ──────────────────────────────────────────────────────────────
def _bars30(last_dt, n=40, base=20_000.0, hi=5.0, lo=5.0):
    """30M 봉 n개 — 마지막 봉 dt = last_dt (라벨 = 봉 시작)."""
    out = []
    for i in range(n):
        dt = last_dt - timedelta(minutes=30 * (n - 1 - i))
        out.append({"dt": dt, "open": base, "high": base + hi, "low": base - lo,
                    "close": base, "volume": 100})
    return out


def _bars4h(last_dt, n=20, base=20_000.0):
    out = []
    for i in range(n):
        dt = last_dt - timedelta(hours=4 * (n - 1 - i))
        out.append({"dt": dt, "open": base, "high": base + 5, "low": base - 5,
                    "close": base, "volume": 100})
    return out


def _spike(bars, close, high=None, low=None):
    b = bars[-1]
    b["close"] = float(close)
    b["high"] = float(high if high is not None else close + 10)
    b["low"] = float(low if low is not None else b["low"])
    return bars


def _patched(sends):
    p = Patch()
    p("send_reliable", lambda m, s, reply_markup=None: sends.append(m) or True)
    p("save_bot_state", lambda s: None)
    p("fetch_latest_price", lambda prefer_source=None: 21_005.0)
    return p


# ── ① ③안 상수 ──────────────────────────────────────────────────────────────
def test_plan_constants():
    print("\n[①] ③안 청산 상수")
    tr = bot.h1_exit_params("larry")
    check("추세형 본절 잠금 5→20pt", tr["lock"] == 20.0, str(tr))
    check("추세형 추적 폭 100→200pt", tr["gap"] == 200.0, str(tr))
    check("추세형 나머지 불변(50/200·23·00시 이동·오버나잇)",
          (tr["be"], tr["start"], tr["move_hours"], tr["at01"]) == (50.0, 200.0, (23, 0), False), str(tr))
    for rule in ("prevday_break", "donchian_55"):
        got = bot.h1_exit_params(rule)
        check(f"{rule} 도 추세형과 동일", (got["be"], got["lock"], got["start"], got["gap"]) == (50.0, 20.0, 200.0, 200.0), str(got))
    base = bot.h1_exit_params("daily_sr")
    check("daily_sr 추적 폭 40→70pt(+35·+90 유지)",
          (base["be"], base["lock"], base["start"], base["gap"]) == (35.0, 5.0, 90.0, 70.0), str(base))
    check("ema20_pullback 도 base 와 동일", bot.h1_exit_params("ema20_pullback")["gap"] == 70.0, "")
    mit = bot.h1_exit_params("mit22")
    check("MIT22 본절 트리거 30pt 유지(③안 — 추세형·daily_sr만 변경)",
          (mit["be"], mit["lock"], mit["start"], mit["gap"]) == (30.0, 10.0, 150.0, 70.0), str(mit))
    bk = bot.h1_exit_params("bitgak")
    check("빗각 청산 불변(50/5 · 150/70)",
          (bk["be"], bk["lock"], bk["start"], bk["gap"]) == (50.0, 5.0, 150.0, 70.0), str(bk))
    check("손절 공식 불변 min(90,max(30,ATR×1.1))",
          (bot.h1_sl_pts(10.0), bot.h1_sl_pts(60.0), bot.h1_sl_pts(200.0)) == (30.0, 66.0, 90.0),
          str(bot.h1_sl_pts(60.0)))
    # 표시용 목표 문구도 같은 상수를 따라간다(MIT22 본절 줄)
    msg = bot.build_mit22_entry_message({"target": 26_000.0}, 26_000.0, 25_940.0, 60.0,
                                        {"basis_offset": 0.0, "manual_offset": True})
    check("MIT22 알림 문구 = +30pt 본절", "+30pt 본절(+10pt)" in msg, msg)


# ── ② 지표 ──────────────────────────────────────────────────────────────────
def test_indicators():
    print("\n[②] 지표")
    now = datetime(2026, 12, 3, 23, 0, tzinfo=KST)
    flat = _bars30(now, 40)                      # 고저 ±5 → TR 10 고정
    e, lo, up = bot.keltner_bands(flat)
    check("켈트너 = EMA20 ± 3.5×ATR21 (평탄 구간)",
          abs(e[-1] - 20_000.0) < 1e-6 and abs(up[-1] - 20_035.0) < 1e-6 and abs(lo[-1] - 19_965.0) < 1e-6,
          f"{e[-1]:.4f}/{lo[-1]:.4f}/{up[-1]:.4f}")
    st = bot.keltner_status(flat)
    check("평탄 구간 → 진입/청산 없음", st["enter"] is False and st["exit"] is False, str(st))

    spiked = _bars30(now, 40)
    _spike(spiked, 21_000.0)
    st2 = bot.keltner_status(spiked)
    check("상단밴드 상향 돌파 → enter", st2["enter"] is True and st2["exit"] is False, str(st2))
    below = _bars30(now, 40)
    _spike(below, 19_000.0, high=19_010.0)
    st3 = bot.keltner_status(below)
    check("하단밴드 하향 이탈 → exit", st3["exit"] is True and st3["enter"] is False, str(st3))

    # 스토캐스틱 손계산: 고가 18·저가 0·종가 9 → %K=50, %D=50
    # (마지막 봉 종가만 16.8 → %K = 100×16.8/18 = 93.33, %D = (50×4+93.33)/5 = 58.67)
    bars = []
    for i in range(20):
        c = 16.8 if i == 19 else 9.0
        bars.append({"dt": now - timedelta(hours=20 - i), "open": 9.0, "high": 18.0,
                     "low": 0.0, "close": c, "volume": 100})
    k, d = bot.stochastic_kd(bars)
    check("%K 손계산(마지막 봉 93.33)", abs(k[-1] - (100.0 * 16.8 / 18.0)) < 1e-6, str(k[-3:]))
    check("%D = %K 5개 평균(58.67)", abs(d[-1] - ((50.0 * 4 + 100.0 * 16.8 / 18.0) / 5.0)) < 1e-6, str(d[-3:]))
    check("평탄 구간 %K = 50", abs(k[10] - 50.0) < 1e-6, str(k[:12]))

    # 4H 리샘플 — KST 00·04·08·12·16·20 시작
    t0 = datetime(2026, 12, 3, 20, 0, tzinfo=KST)
    h1 = []
    for i in range(8):
        dt = t0 + timedelta(hours=i)
        h1.append({"dt": dt, "open": 100.0 + i, "high": 110.0 + i, "low": 90.0 - i,
                   "close": 105.0 + i, "volume": 10})
    four = bot.resample_4h(h1)
    check("1H 8개 → 4H 2개", len(four) == 2, str([b["dt"] for b in four]))
    check("4H 라벨 = 20:00 · 00:00", four[0]["dt"].hour == 20 and four[1]["dt"].hour == 0,
          str([str(b["dt"]) for b in four]))
    check("4H OHLC = 시가·최고·최저·종가", (four[0]["open"], four[0]["high"], four[0]["low"], four[0]["close"]) ==
          (100.0, 113.0, 87.0, 108.0), str(four[0]))
    check("4H 거래량 합산", four[0]["volume"] == 40.0, str(four[0]))


# ── ③ 창구 ──────────────────────────────────────────────────────────────────
def test_window():
    print("\n[③] 진입 창구 23:30~01:00")
    cases = ((23, 29, False), (23, 30, True), (23, 59, True), (0, 0, True), (0, 30, True),
             (1, 0, True), (1, 1, False), (15, 0, False), (9, 0, False))
    for h, m, want in cases:
        got = bot.supp_in_entry_window(datetime(2026, 12, 3, h, m, tzinfo=KST))
        check(f"창구 {h:02d}:{m:02d} → {want}", got is want, str(got))


# ── ④ 진입 알림 · 중복 방지 ────────────────────────────────────────────────
def test_entry_signal():
    print("\n[④] 보조 진입 알림(30M 켈트너) · 세션당 1회")
    now = datetime(2026, 12, 3, 23, 30, 5, tzinfo=KST)     # 23:00 봉 마감 직후 → 진입봉 23:30
    bars = _bars30(datetime(2026, 12, 3, 23, 0, tzinfo=KST), 40)
    _spike(bars, 21_000.0)
    sends = []
    state = {"basis_offset": 0.0, "manual_offset": True}
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: bars)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(now, state)
    finally:
        p.restore()
    check("진입 알림 1건", len(sends) == 1, str(sends))
    msg = sends[0] if sends else ""
    check("문구에 종목·방향", "30M 켈트너 롱" in msg, msg[:200])
    check("문구에 진입 자리", "진입:" in msg and "21,005" in msg, msg[:300])
    check("문구에 청산 기준(하단밴드)", "청산:" in msg and "하단밴드" in msg, msg[:300])
    check("1일 1회·독립 표시", "독립 시그널" in msg and "01:00" in msg, msg[:300])
    rec = (state.get("supp_signals") or {}).get("keltner30") or {}
    check("state 저장(날짜·봉·진입가·open)", rec.get("date") == bot.session_date_kst(now)
          and rec.get("bar") == "2026-12-03T23:00:00+09:00" and rec.get("entry") == 21_005.0
          and rec.get("open") is True, str(rec))

    # 같은 봉 재평가 → 재발송 없음
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: bars)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(now + timedelta(seconds=30), state)
    finally:
        p.restore()
    check("같은 봉 중복 발송 없음", len(sends) == 1, str(len(sends)))

    # 다음 봉(00:00 창구)에서 또 조건 성립 → 같은 세션이므로 발송 없음(1일 1회)
    bars2 = _bars30(datetime(2026, 12, 3, 23, 30, tzinfo=KST), 40)
    _spike(bars2, 21_000.0)
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: bars2)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(datetime(2026, 12, 4, 0, 0, 5, tzinfo=KST), state)
    finally:
        p.restore()
    check("같은 세션 두 번째 신호 없음(1일 1회)", len(sends) == 1, str(len(sends)))

    # 창구 밖(15:00 마감 봉) → 발송 없음
    sends2 = []
    state2 = {"basis_offset": 0.0, "manual_offset": True}
    bars3 = _bars30(datetime(2026, 12, 3, 14, 30, tzinfo=KST), 40)
    _spike(bars3, 21_000.0)
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends2)
    p("_supp_bars_30m", lambda n: bars3)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(datetime(2026, 12, 3, 15, 0, 5, tzinfo=KST), state2)
    finally:
        p.restore()
    check("창구 밖(15:00) 진입 알림 없음", sends2 == [], str(sends2))


# ── ⑤ 포지션 무관 ──────────────────────────────────────────────────────────
def test_position_independent():
    print("\n[⑤] 다른 포지션 보유 중에도 발송(포지션 무관)")
    now = datetime(2026, 12, 3, 23, 30, 5, tzinfo=KST)
    bars = _bars30(datetime(2026, 12, 3, 23, 0, tzinfo=KST), 40)
    _spike(bars, 21_000.0)
    sends = []
    state = {"basis_offset": 0.0, "manual_offset": True,
             "active_signal": {"dir": "LONG", "entry": 20_500.0, "sl": 20_400.0},
             "active_1h_signal": {"dir": "LONG", "entry": 20_600.0, "sl": 20_500.0, "rule": "prevday_break"}}
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: bars)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(now, state)
    finally:
        p.restore()
    check("1H 보유 중에도 보조 신호 발송", len(sends) == 1, str(sends))
    check("발송 문구는 포지션을 '없는 것처럼' — 보유 언급 없음",
          "보유 중" not in (sends[0] if sends else "") and "청산하세요" not in (sends[0] if sends else ""),
          (sends[0] if sends else "")[:300])


# ── ⑥ 청산 알림 ────────────────────────────────────────────────────────────
def test_exit_signal():
    print("\n[⑥] 보조 청산 알림")
    now = datetime(2026, 12, 4, 0, 0, 5, tzinfo=KST)      # 23:30 봉 마감 직후
    bars = _bars30(datetime(2026, 12, 3, 23, 30, tzinfo=KST), 40)
    _spike(bars, 19_000.0, high=19_010.0)                  # 하단밴드 아래 마감
    sends = []
    state = {"basis_offset": 0.0, "manual_offset": True,
             "supp_signals": {"keltner30": {"date": "2026-12-03", "bar": "2026-12-03T23:00:00+09:00",
                                            "entry": 21_000.0, "open": True}}}
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: bars)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(now, state)
    finally:
        p.restore()
    check("청산 알림 1건", len(sends) == 1 and "보조 청산" in sends[0], str(sends))
    check("청산 문구에 사유(하단밴드)와 손익", "하단밴드" in sends[0] and "pt" in sends[0], sends[0][:300])
    rec = state["supp_signals"]["keltner30"]
    check("청산 후 open=False", rec.get("open") is False and rec.get("exit_bar"), str(rec))

    # 같은 봉 재평가 → 재발송 없음
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: bars)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(now + timedelta(seconds=30), state)
    finally:
        p.restore()
    check("청산 중복 발송 없음", len(sends) == 1, str(len(sends)))

    # 진입 알림을 보내지 않은(open 없음) 상태에서는 청산 알림도 없다
    sends2 = []
    state2 = {"basis_offset": 0.0, "manual_offset": True, "supp_signals": {}}
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends2)
    p("_supp_bars_30m", lambda n: bars)
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(now, state2)
    finally:
        p.restore()
    check("진입 없던 자리는 청산 알림 없음", sends2 == [], str(sends2))


# ── ⑦ 스토캐스틱 이벤트 ────────────────────────────────────────────────────
def test_stoch_events():
    print("\n[⑦] 스토캐스틱(%K<25 상향 / %K>85 하향) · 4H 알림")
    bars = _bars4h(datetime(2026, 12, 3, 20, 0, tzinfo=KST), 20)
    saved = bot.stochastic_kd
    try:
        bot.stochastic_kd = lambda b: ([10.0] * 18 + [9.0, 20.0], [12.0] * 18 + [10.0, 12.0])
        st = bot.stoch_status(bars)
        check("%K가 %D를 25 아래에서 상향 → enter", st["enter"] is True and st["exit"] is False, str(st))
        bot.stochastic_kd = lambda b: ([50.0] * 18 + [12.0, 22.0], [12.0] * 18 + [25.0, 23.0])
        st = bot.stoch_status(bars)
        check("%K<25 여도 하향이면 진입 아님", st["enter"] is False, str(st))
        bot.stochastic_kd = lambda b: ([90.0] * 18 + [60.0, 86.0], [70.0] * 18 + [50.0, 88.0])
        st = bot.stoch_status(bars)
        check("%K가 %D를 85 위에서 하향 → exit", st["exit"] is True and st["enter"] is False, str(st))
    finally:
        bot.stochastic_kd = saved

    sends = []
    state = {"basis_offset": 0.0, "manual_offset": True}
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: [])
    p("_supp_bars_4h", lambda n: bars)
    p("stochastic_kd", lambda b: ([10.0] * 18 + [9.0, 20.0], [12.0] * 18 + [10.0, 12.0]))
    try:
        bot.process_supp_signals(datetime(2026, 12, 4, 0, 0, 5, tzinfo=KST), state)
    finally:
        p.restore()
    check("4H 스토캐스틱 진입 알림 1건", len(sends) == 1 and "4H 스토캐스틱 롱" in sends[0], str(sends))
    check("문구에 %K/%D 청산 기준", "%K" in (sends[0] if sends else "") and "청산:" in (sends[0] if sends else ""),
          (sends[0] if sends else "")[:300])
    check("state 저장(stoch4h)", (state.get("supp_signals") or {}).get("stoch4h", {}).get("open") is True,
          str(state.get("supp_signals")))


# ── ⑦-2 봉 마감 경계 게이트 ────────────────────────────────────────────────
def test_eval_gate():
    print("\n[⑦-2] 봉 마감 경계 — 마감 직후에만 조회(30초 폴링 부담 제한)")
    check("30M 마감봉 시작 23:00", bot._supp_closed_bar_start(datetime(2026, 12, 3, 23, 30, 5, tzinfo=KST), 30)
          == datetime(2026, 12, 3, 23, 0, tzinfo=KST), "")
    check("30M 마감봉 시작 23:30(00:00 직후)", bot._supp_closed_bar_start(datetime(2026, 12, 4, 0, 0, 5, tzinfo=KST), 30)
          == datetime(2026, 12, 3, 23, 30, tzinfo=KST), "")
    check("4H 마감봉 시작 20:00(KST 자정 경계)", bot._supp_closed_bar_start(datetime(2026, 12, 4, 0, 0, 5, tzinfo=KST), 240)
          == datetime(2026, 12, 3, 20, 0, tzinfo=KST), "")
    check("4H 마감봉 시작 04:00", bot._supp_closed_bar_start(datetime(2026, 12, 4, 4, 2, tzinfo=KST), 240)
          == datetime(2026, 12, 4, 0, 0, tzinfo=KST), "")

    calls = []
    bars = _bars30(datetime(2026, 12, 3, 23, 0, tzinfo=KST), 40)
    _spike(bars, 21_000.0)
    sends = []
    state = {"basis_offset": 0.0, "manual_offset": True}
    bot._SUPP_LAST_EVAL.clear()
    p = _patched(sends)
    p("_supp_bars_30m", lambda n: (calls.append(1), bars)[1])
    p("_supp_bars_4h", lambda n: [])
    try:
        bot.process_supp_signals(datetime(2026, 12, 3, 23, 40, 5, tzinfo=KST), state)   # 마감 10분 경과
        check("마감 10분 뒤에는 조회 안 함", calls == [] and sends == [], f"{len(calls)}회")
        bot.process_supp_signals(datetime(2026, 12, 3, 23, 30, 5, tzinfo=KST), state)   # 마감 직후
        check("마감 직후 1회 조회", len(calls) == 1 and len(sends) == 1, f"{len(calls)}회/{len(sends)}건")
        bot.process_supp_signals(datetime(2026, 12, 3, 23, 30, 35, tzinfo=KST), state)  # 같은 봉 30초 뒤
        check("같은 마감봉 재조회 없음", len(calls) == 1, f"{len(calls)}회")
    finally:
        p.restore()


# ── ⑧ 탐색 엔진 대조(있을 때만) ────────────────────────────────────────────
def test_engine_parity():
    print("\n[⑧] 탐색 엔진(all_ind_work) 대조")
    data_dir = "/workspace/ema600_work/data"
    mod = "/workspace/all_ind_work/inds.py"
    if not (os.path.exists(mod) and os.path.exists(os.path.join(data_dir, "1H.npz"))):
        skip("탐색 엔진·데이터 없음(레포 밖) — 지표 대조 생략")
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("allind_inds", mod)
    inds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inds)
    import numpy as np
    d = np.load(os.path.join(data_dir, "1H.npz"))
    ts = [datetime.fromtimestamp(int(t), tz=KST) for t in d["ts"][-1200:]]
    bars = [{"dt": ts[i], "open": float(d["O"][-1200 + i]), "high": float(d["H"][-1200 + i]),
             "low": float(d["L"][-1200 + i]), "close": float(d["C"][-1200 + i]), "volume": 1.0}
            for i in range(len(ts))]
    e, lo, up = bot.keltner_bands(bars)
    H = np.array([b["high"] for b in bars], dtype=float)
    L = np.array([b["low"] for b in bars], dtype=float)
    C = np.array([b["close"] for b in bars], dtype=float)
    ref_up = inds.ema(C, 20) + 3.5 * inds.atr(H, L, C, 21)
    check("켈트너 상단밴드 = 탐색 엔진(EMA20+3.5×ATR21)", abs(up[-1] - float(ref_up[-1])) < 1e-6,
          f"{up[-1]:.6f} vs {float(ref_up[-1]):.6f}")
    k, dd = bot.stochastic_kd(bars)
    rk, rd = inds.stoch(H, L, C, 9, 1, 5)
    check("스토캐스틱 %K/%D = 탐색 엔진", abs(k[-1] - float(rk[-1])) < 1e-6 and abs(dd[-1] - float(rd[-1])) < 1e-6,
          f"{k[-1]:.6f}/{dd[-1]:.6f} vs {float(rk[-1]):.6f}/{float(rd[-1]):.6f}")


def main():
    test_plan_constants()
    test_indicators()
    test_window()
    test_entry_signal()
    test_position_independent()
    test_exit_signal()
    test_stoch_events()
    test_eval_gate()
    test_engine_parity()
    print(f"\n결과: {len(PASS)} PASS / {len(SKIP)} SKIP / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
