#!/usr/bin/env python3
"""[PR #16] 1H 4종 정예(daily_sr 포함) + TR90/40 추적 손절 검증 (네트워크·텔레그램 없이 실행).

검증 항목
  (a) 기본값 = 4종 정예 (prevday_break · ema20_pullback · larry · daily_sr), config.json 오버라이드 유지
  (b) ③안 — +35pt 본절(진입±5pt) / +90pt부터 고점∓70pt (롱·숏), +89pt에서는 아직 추적 아님
  (c) 진입·정리 알림 문구가 새 수치(+90pt / -40pt)를 쓴다
  (d) daily_sr 규칙 — 일봉 지지선 반등 롱 · 저항선 반락 숏 · basis_offset 반영
  (e) 일봉 조회 실패 → daily_sr만 건너뛰고 판정은 계속(예외 전파 없음, 10분 재시도 제한)
  (f) 1H C안·1D·1W·22:30 낮장 동작 불변, 창구 23:30~00:59 유지

실행: python3 tests/test_h1_4rules_tr90.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


class Patch:
    """bot 모듈 속성 임시 교체 (test_h1_c_plan.Patch 와 동일 방식)."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


# ─────────────────────────────────────────────────────────────── (a)
def test_defaults():
    print("\n[(a) 기본값 · 4종 정예]")
    chk(set(bot.H1_RULES) == {"prevday_break", "daily_sr", "larry", "bitgak", "donchian_55"},
        "기본 H1_RULES = G1 5종(ema20_pullback OFF)", str(bot.H1_RULES))
    chk(tuple(bot.H1_DEFAULT_RULES) == ("prevday_break", "daily_sr", "larry", "bitgak", "donchian_55"),
        "H1_DEFAULT_RULES 순서(G1)", str(bot.H1_DEFAULT_RULES))
    chk((bot.H1_BE_TRIGGER_PTS, bot.H1_BE_LOCK_PTS, bot.H1_TRAIL_START_PTS, bot.H1_TRAIL_GAP_PTS) ==
        (35.0, 5.0, 90.0, 70.0), "본절 +35 · 추적 +90∓70 (③안)", f"{bot.H1_BE_TRIGGER_PTS}/{bot.H1_TRAIL_START_PTS}/{bot.H1_TRAIL_GAP_PTS}")
    chk(bot.H1_ENTRY_WINDOW == (2330, 59), "1H 창구 23:30~00:59 유지", str(bot.H1_ENTRY_WINDOW))

    # config.json 오버라이드 구조 유지 — 3종으로 되돌리는 설정이 그대로 먹는다
    saved = dict(bot._CFG)
    try:
        bot._CFG["H1_RULES_4T"] = "prevday_break,ema20_pullback,larry"
        got = bot._cfg_rules("H1_RULES_4T", bot.H1_DEFAULT_RULES, allowed=bot.H1_RULE_ORDER)
        chk(got == frozenset({"prevday_break", "ema20_pullback", "larry"}),
            "config 문자열로 daily_sr 끄기(3종 복귀)", str(got))
        bot._CFG["H1_RULES_4T"] = "prevday_break,ema20_pullback,larry,daily_sr"
        chk(bot._cfg_rules("H1_RULES_4T", bot.H1_DEFAULT_RULES, allowed=bot.H1_RULE_ORDER) ==
            frozenset({"prevday_break", "ema20_pullback", "daily_sr", "larry"}),
            "config 문자열로 4종만 지정(빗각 끔)", str(bot._CFG["H1_RULES_4T"]))
        bot._CFG["H1_RULES_4T"] = "prevday_break,ema20_pullback,daily_sr,larry,bitgak,donchian_55"
        chk(bot._cfg_rules("H1_RULES_4T", bot.H1_DEFAULT_RULES, allowed=bot.H1_RULE_ORDER) ==
            frozenset(bot.H1_RULE_ORDER),
            "config 문자열로 6종(빗각·돈치안 포함) 지정", str(bot._CFG["H1_RULES_4T"]))
    finally:
        bot._CFG.clear()
        bot._CFG.update(saved)
    chk(dict(bot._CFG) == saved, "_CFG 복원")


# ─────────────────────────────────────────────────────────────── (b)·(c)
def _sig(direction="LONG", entry=21000.0, sl=20950.0, peak=None, be=False, session="2026-03-05"):
    # TR90/40 은 daily_sr 규칙에만 남아 있다(추세형 3종·빗각은 G1 200/100/50 오버나잇).
    return {"signal_id": "1", "dir": direction, "entry": entry, "sl": sl, "last_notified_sl": sl,
            "peak": entry if peak is None else peak, "be_notified": be, "source": "oanda",
            "is_switch": False, "last_chk": 0.0, "rule": "daily_sr", "session_date": session}


def _bar_at_close(now, cur):
    """직전 마감 1H 봉의 마지막 1분봉(고저=cur) — '그 봉에서 cur 까지 갔다'를 재현(봉 마감 때 손절선 이동)."""
    return {"dt": bot.h1_closed_bar_start(now) + timedelta(minutes=59), "open": cur, "high": cur, "low": cur, "close": cur}


def _track(sig, now, cur, sl_move_alerts=True):
    """보유 1H 포지션 추적 1회 — (state, 보낸 알림, 매매일지 기록).

    sl_move_alerts: 이 파일은 본절·추적 알림 문구를 검증하므로 기본 True로 켜고 본다
    (실전 기본값은 False — 진입가+목표만 보고 청산 알림만 받는 설정).
    """
    state = {"active_signal": None, "active_1h_signal": dict(sig), "basis_offset": 0.0, "manual_offset": True,
             "last_1h_trade_date": sig.get("session_date", ""), "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    msgs, logs = [], []
    p = Patch()
    try:
        p("ENABLE_1H_SL_MOVE_ALERTS", sl_move_alerts)
        p("_live_price_and_bars", lambda since: (cur, [_bar_at_close(now, cur)]))
        p("send_reliable", lambda m, s, reply_markup=None: (msgs.append(m), True)[1])
        p("save_bot_state", lambda s: None)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, "dir": d, "px": px, **k}))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, msgs, logs


def test_trail_tr90():
    print("\n[(b) ③안 — 본절 +35 / 추적 +90∓70]")
    now = datetime(2026, 3, 6, 0, 20, tzinfo=KST)     # 창구 안(정리 전)
    st, msgs, logs = _track(_sig(), now, 21000.0 + 34.0)
    chk(abs(st["active_1h_signal"]["sl"] - 20950.0) < 1e-9, "+34pt: 손절선 그대로(원 손절 20950)",
        str(st.get("active_1h_signal")))
    st, msgs, logs = _track(_sig(), now, 21000.0 + 35.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21005.0) < 1e-9, "+35pt: 본절 이동(진입+5pt = 21005)",
        str(st.get("active_1h_signal")))
    chk(any("본절 이동" in m for m in msgs), "본절 이동 알림 문구", str(msgs))

    st, msgs, logs = _track(_sig(), now, 21000.0 + 89.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21005.0) < 1e-9, "+89pt: 아직 추적 아님(본절 21005 유지)",
        str(st.get("active_1h_signal")))
    st, msgs, logs = _track(_sig(), now, 21000.0 + 90.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21020.0) < 1e-9, "+90pt: 추적 시작(고점-70 = 21020)",
        str(st.get("active_1h_signal")))
    chk(any("추적 손절 올림" in m and "HTS 손절 예약: 20,950 → 21,020" in m for m in msgs), "추적 이동 알림 문구(이전 손절 → 새 손절)", str(msgs))

    # 숏 대칭: 저점이 진입-90pt → 저점+40pt
    st_s, msgs_s, _ = _track(_sig("SHORT", 21000.0, 21050.0), now, 21000.0 - 90.0)
    chk(abs(st_s["active_1h_signal"]["sl"] - 20980.0) < 1e-9, "숏 +90pt: 저점+70 = 20980",
        str(st_s.get("active_1h_signal")))
    st_s2, _, _ = _track(_sig("SHORT", 21000.0, 21050.0), now, 21000.0 - 35.0)
    chk(abs(st_s2["active_1h_signal"]["sl"] - 20995.0) < 1e-9, "숏 +35pt: 본절 이동(진입-5 = 20995)",
        str(st_s2.get("active_1h_signal")))

    # 01:00 마감 정리(C안)는 그대로 — 추적에 닿은 포지션은 유지
    st_c, msgs_c, _ = _track(_sig(sl=21050.0, peak=21090.0, be=True), datetime(2026, 3, 6, 1, 0, 20, tzinfo=KST), 21080.0)
    chk(st_c.get("active_1h_signal") is not None and not any("01:00 마감 정리" in m for m in msgs_c),
        "C안 유지: 추적 포지션은 01:00에 정리하지 않음", str(msgs_c))


def test_message_text():
    print("\n[(c) 알림 문구 — 진입은 진입가+목표만]")
    st = {"basis_offset": 0.0}
    msg = bot.build_1h_entry_message("🟢 롱", "💎 추세일치(길게 추천)", 21000.0, 20950.0, 50.0, st)
    chk("▶ 진입: 21,000" in msg, "진입 HTS 가격", msg)
    chk("🎯 1차 목표: 21,050 (+50pt)" in msg and "🎯 2차 목표: 21,090 (+90pt)" in msg,
        "목표 1·2차 실가격(daily_sr 기본 50/90)", msg)
    chk("손절" not in msg and "본절" not in msg and "추적" not in msg, "손절·본절·추적 문구 없음", msg)
    msg_t = bot.build_1h_entry_message("🟢 롱", "💎 추세일치(길게 추천)", 21000.0, 20950.0, 50.0, st, rule="larry")
    chk("🎯 2차 목표: 21,200 (+200pt)" in msg_t, "추세형 3종 2차 목표 +200pt", msg_t)
    chk("⚠️ 필요 여유폭: 최소 -50pt" in msg, "여유폭 줄 유지", msg)


# ─────────────────────────────────────────────────────────────── (d)
def _bars(n=120, last=None):
    """완만한 상승 합성 1H 봉 (마지막 봉만 last 로 덮어쓴다)."""
    bars, px = [], 20900.0
    start = datetime(2026, 3, 5, 22, 0, tzinfo=KST) - timedelta(hours=n - 1)
    for i in range(n):
        dt = start + timedelta(hours=i)
        o, c = px, px + 0.5
        bars.append({"dt": dt, "open": o, "high": c + 2.0, "low": o - 2.0, "close": c, "volume": 100.0})
        px = c
    if last:
        bars[-1].update(last)
    return bars


def _entry_scenario(levels, last, offset=0.0, rules=None):
    """daily_sr 단독으로 process_1h_dayswing 1회 — (state, 1H_ENTRY 기록)."""
    bars = _bars(last=last)
    now = bars[-1]["dt"] + timedelta(minutes=90)   # 22시봉 마감(23:00) → 창구 23:30 판정
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": offset, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    logs = []
    p = Patch()
    try:
        p("H1_RULES", frozenset(rules or {"daily_sr"}))
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"])
        p("send_reliable", lambda m, s, reply_markup=None: True)
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: offset)
        p("get_past_daily_sr_levels", lambda d: levels)
        p("h1_bottom_short_levels", lambda *a, **k: None)   # 바닥 숏 차단 문맥은 네트워크 없이 None
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, **k}))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, [l for l in logs if l["ev"] == "1H_ENTRY"]


def test_daily_sr_rule():
    print("\n[(d) daily_sr 규칙 — 지지 반등 롱 · 저항 반락 숏]")
    # 지지선 21000: 저가가 닿고(low 20998 ≤ 21020) 종가가 위로 15pt+ 양봉
    long_bar = {"open": 21002.0, "low": 20998.0, "close": 21030.0, "high": 21033.0}
    st, ent = _entry_scenario(([], [21000.0]), long_bar)
    chk(len(ent) == 1 and ent[0]["note"].startswith("rule=daily_sr"), "지지선 반등 → daily_sr 롱 진입",
        str(ent))
    chk(st.get("active_1h_signal", {}).get("rule") == "daily_sr", "포지션 rule=daily_sr",
        str(st.get("active_1h_signal")))
    chk(st.get("active_1h_signal", {}).get("dir") == "LONG", "방향 LONG", str(st.get("active_1h_signal")))

    # 저항선 21000: 고가가 닿고(21002 ≥ 20980) 종가가 아래로 15pt+ 음봉
    short_bar = {"open": 21030.0, "high": 21032.0, "low": 20990.0, "close": 20995.0}
    st, ent = _entry_scenario(([21000.0], []), short_bar)
    chk(len(ent) == 1 and ent[0]["note"].startswith("rule=daily_sr") and
        st["active_1h_signal"]["dir"] == "SHORT", "저항선 반락 → daily_sr 숏 진입", str(ent))

    # basis_offset 40 → 일봉 레벨에서 40pt를 빼 현재 시세 공간으로 옮긴다(21040 → 21000)
    st, ent = _entry_scenario(([], [21040.0]), long_bar, offset=40.0)
    chk(len(ent) == 1 and st["active_1h_signal"]["dir"] == "LONG", "basis_offset 반영(레벨 -40pt)",
        str(ent))
    st, ent = _entry_scenario(([], [21000.0]), long_bar, offset=-40.0)
    chk(len(ent) == 0, "offset 반대면 레벨이 빗나가 진입 없음", str(ent))

    # 조건 미달(종가가 레벨 아래) → 진입 없음
    st, ent = _entry_scenario(([], [21000.0]), {"open": 21002.0, "low": 20998.0, "close": 20999.0, "high": 21033.0})
    chk(len(ent) == 0, "종가가 지지선 아래면 진입 없음", str(ent))


# ─────────────────────────────────────────────────────────────── (e)
def test_daily_sr_failure():
    print("\n[(e) 일봉 조회 실패 — daily_sr만 건너뛰고 계속]")
    calls = []
    saved_cache, saved_fail = dict(bot._DAILY_SR_CACHE), dict(bot._DAILY_SR_FAIL_TS)
    p = Patch()
    try:
        def boom(*a, **k):
            calls.append(1)
            raise OSError("network down")
        p("fetch_yahoo_bars", boom)
        bot._DAILY_SR_CACHE.clear()
        bot._DAILY_SR_FAIL_TS.clear()
        try:
            got = bot.get_past_daily_sr_levels(datetime(2026, 3, 5).date())
            ok = got == ([], [])
        except Exception as exc:      # 예전 코드는 여기서 예외가 그대로 올라와 1H 판정이 멈췄다
            ok = False
            print(f"    예외 전파: {type(exc).__name__}: {exc}")
        chk(ok, "실패 시 ([], []) 반환(예외 없음)")
        bot.get_past_daily_sr_levels(datetime(2026, 3, 5).date())
        chk(len(calls) == 1, "같은 날 10분 내 재조회 없음(판정 지연 방지)", f"호출 {len(calls)}회")
    finally:
        p.restore()
        bot._DAILY_SR_CACHE.clear()
        bot._DAILY_SR_CACHE.update(saved_cache)
        bot._DAILY_SR_FAIL_TS.clear()
        bot._DAILY_SR_FAIL_TS.update(saved_fail)


# ─────────────────────────────────────────────────────────────── (f)
def test_others_untouched():
    print("\n[(f) 다른 청산 로직 불변]")
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("22:30" in src and "last_2230_brief_date" in src, "22:30 낮장 예약 로직 유지")
    chk("h1_at01_cleanup_due" in src and "close_unprotected_1h_at01" in src, "1H C안(01:00 정리) 유지")
    import nasdaq_swing_long as swl  # noqa: E402
    chk(callable(getattr(swl, "evaluate_swing_signal", None)), "1D 스윙 모듈 유지")
    chk(callable(getattr(swl, "evaluate_long_signal", None)), "1W 장기 모듈 유지")
    chk(bot.H1_RULE_ORDER == ("prevday_break", "ema20_pullback", "daily_sr", "larry", "bitgak", "donchian_55"),
        "판정 순서 고정(prevday → ema20 → daily_sr → larry → 빗각 → 돈치안)", str(bot.H1_RULE_ORDER))


if __name__ == "__main__":
    test_defaults()
    test_trail_tr90()
    test_message_text()
    test_daily_sr_rule()
    test_daily_sr_failure()
    test_others_untouched()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    sys.exit(1 if FAIL else 0)
