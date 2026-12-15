#!/usr/bin/env python3
"""G1 실전 반영 검증 (2026-12-06 · 재호님 승인 · 백테스트는 holdout_g1/REPORT.md).

G1 = 진입(E) + 추세형 3종 오버나잇 청산
  진입: prevday_break · daily_sr · larry · bitgak(3,48,12) · donchian_55(맨 뒤), ema20_pullback OFF,
        바닥 숏 차단(20세션 저가 위 3×ATR14 이내 SHORT 금지), 손절 min(90, max(30, ATR14×1.1))
  청산: 추세형 3종(larry·prevday_break·donchian_55) = 200/200/50 오버나잇 (③안 2026-12-15)
        (본절 +50 → 진입±5, +200부터 peak∓100, 손절선은 23·00시 봉에서만 이동, 01:00 정리 없음)
        bitgak = 150/70/50 오버나잇, daily_sr = +90∓70 + 01:00 정리

검증 항목
  (a) donchian_55 — 55봉 신고가/신저가 신선 돌파만, 수식·경계·무리페인팅 없음
  (b) 바닥 숏 차단 — 20세션 저가 위 3×ATR 이내, 세션 정의·60세션 조건·대상(모든 규칙의 숏)
  (c) ema20_pullback OFF — 기본 제외, config 로 되살리기, OFF 면 신호 없음
  (d) 손절 하한 30pt — h1_sl_pts 경계와 진입 손절폭
  (e) 추세 3종 200/200/50 오버나잇 청산 — 본절(+20 잠금)·추적·창구 이동·01:00 정리 없음 (bitgak·daily_sr 대조)
  (f) 진입 경로 — donchian_55 진입(순서·알림 문구) · 바닥 숏 차단 시 다음 규칙으로
  (g) 미래참조 없음 — 꼬리 봉을 흔들어도 과거 판정 불변

실행: python3 tests/test_g1_live.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_h1_rules as bt  # noqa: E402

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
    """bot 모듈 속성 임시 교체 (다른 1H 테스트와 같은 방식)."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def B(dt, o, h, l, c):
    return {"dt": dt, "open": o, "high": h, "low": l, "close": c, "volume": 100.0}


# ─────────────────────────────────────────────────────────────── (a) donchian_55
def test_donchian():
    print("\n[(a) donchian_55 — 55봉 신고가/신저가 신선 돌파]")
    start = datetime(2026, 3, 1, 0, tzinfo=KST)
    bars = []
    for i in range(60):
        p = 21000.0 - i * 2.0                    # 완만한 하락
        bars.append(B(start + timedelta(hours=i), p, p + 5.0, p - 5.0, p - 0.5))
    hh = max(b["high"] for b in bars[-55:])
    ll = min(b["low"] for b in bars[-55:])
    up = [dict(b) for b in bars] + [B(start + timedelta(hours=60), bars[-1]["close"], hh + 12.0, bars[-1]["low"], hh + 10.0)]
    chk(bot.donchian55_signal(up) == "LONG", "55봉 최고가 돌파 → LONG", str(bot.donchian55_signal(up)))
    chk(bot.donchian55_signal(up, 58) is None, "돌파 전 봉(58)에서는 신호 없음", str(bot.donchian55_signal(up, 58)))

    # 이미 채널 밖에서 시작한 봉(이전 봉 종가가 이미 위)은 '신선 돌파'가 아니다
    keep = [dict(b) for b in bars] + [B(start + timedelta(hours=60), bars[-1]["close"], hh + 25.0, bars[-1]["low"], hh + 20.0)]
    keep.append(B(start + timedelta(hours=61), hh + 20.0, hh + 22.0, hh + 18.0, hh + 21.0))
    chk(bot.donchian55_signal(keep) is None, "채널 위에서 머무는 봉은 재신호 없음(신선도)", str(bot.donchian55_signal(keep)))

    dn = [dict(b) for b in bars] + [B(start + timedelta(hours=60), bars[-1]["close"], bars[-1]["high"], ll - 12.0, ll - 10.0)]
    chk(bot.donchian55_signal(dn) == "SHORT", "55봉 최저가 이탈 → SHORT", str(bot.donchian55_signal(dn)))

    # 채널은 '직전 55봉'(현재 봉 제외) — 56봉 미만이면 판정하지 않는다
    chk(bot.donchian55_signal(bars) is None and bot.donchian55_signal(bars[:55]) is None,
        "봉이 56개 미만이면 None", f"{len(bars)}")
    # 하한 경계: 56번째 봉(index 55)부터 55봉 채널을 쓸 수 있다
    chk(bot.donchian55_signal(bars[:56], 55) in (None, "LONG", "SHORT"),
        "index 55에서 판정 가능(예외 없음)", "")

    # 무리페인팅·미래참조 없음: 뒤 봉을 붙이거나 흔들어도 앞 판정 불변
    base = bot.donchian55_signal(up, 60)
    chk(bot.donchian55_signal(up[:61], 60) == base, "접두 안정성(뒤 봉 미참조)", "")
    mut = [dict(b) for b in up[:61]]
    for k in range(61, 70):
        mut.append(B(start + timedelta(hours=k), 1.0, 99999.0, 0.0, 50000.0))
    chk(bot.donchian55_signal(mut, 60) == base, "미래 봉을 붙여도 60번 판정 그대로", str(bot.donchian55_signal(mut, 60)))
    mut2 = [dict(b) for b in up]
    for b in mut2[61:]:
        b.update({"open": 1.0, "high": 99999.0, "low": 0.0, "close": 50000.0})
    chk(bot.donchian55_signal(mut2, 60) == base, "미래 봉을 바꿔도 60번 판정 그대로", "")

    # run_lib.py 의 donchian 과 같은 수식인지 직접 대조(같은 봉 → 같은 신호)
    def ref(bars_, i, n=55):
        if i < n + 1:
            return None
        c = bars_[i]["close"]
        hh_ = max(b["high"] for b in bars_[i - n:i])
        ll_ = min(b["low"] for b in bars_[i - n:i])
        if c > hh_ and bars_[i - 1]["close"] <= hh_:
            return "LONG"
        if c < ll_ and bars_[i - 1]["close"] >= ll_:
            return "SHORT"
        return None

    diff = [i for i in range(len(up)) if bot.donchian55_signal(up, i) != ref(up, i)]
    chk(not diff, "run_lib.donchian 과 전 봉 일치(수식 동일)", f"불일치 봉 {diff}")


# ─────────────────────────────────────────────────────────────── (b) 바닥 숏 차단
def test_bottom_short_block():
    print("\n[(b) 바닥 숏 차단 — 20세션 저가 위 3×ATR]")
    chk(not bot.h1_bottom_short_blocked("LONG", 20000.0, 19990.0, 10.0, [20010.0]), "롱은 차단 대상 아님")
    chk(not bot.h1_bottom_short_blocked("SHORT", 20000.0, 19990.0, 10.0, None), "세션 데이터 없으면 차단하지 않음")
    chk(not bot.h1_bottom_short_blocked("SHORT", 20000.0, 19990.0, 0.0, [20010.0]), "ATR 0 이면 차단하지 않음")
    # close - min(lo20, low) = 20000 - 19990 = 10 <= 30 → 차단
    chk(bot.h1_bottom_short_blocked("SHORT", 20000.0, 19990.0, 10.0, [20010.0]), "저가 위 3×ATR(30) 이내 → 차단")
    # 경계: 정확히 3×ATR(=30) 이면 차단(<=)
    chk(bot.h1_bottom_short_blocked("SHORT", 20020.0, 19990.0, 10.0, [20010.0]), "경계 30 = 3×ATR → 차단(<=)")
    chk(not bot.h1_bottom_short_blocked("SHORT", 20021.0, 19990.0, 10.0, [20010.0]), "30 초과면 통과")
    # min(lo20, 봉 저가) 중 더 낮은 쪽을 쓴다 → 20세션 저가(19950) 기준 20000-19950=50 > 30 이므로 통과
    chk(not bot.h1_bottom_short_blocked("SHORT", 20000.0, 19999.0, 10.0, [19950.0]),
        "20세션 저가가 봉 저가보다 아래면 20세션 저가 기준(50>30 → 통과)")

    # 세션 집계: KST 08:00 경계 · 현재(진행 중) 세션 제외 · 직전 60세션 미만이면 None
    start = datetime(2026, 1, 1, 8, tzinfo=KST)
    bars = []
    for s in range(70):                                   # 70세션 × 4봉(편의상 4봉/세션)
        for h in range(4):
            bars.append(B(start + timedelta(days=s, hours=h), 21000.0, 21010.0, 21000.0 - s, 21005.0))
    # 현재 세션(s=69) 저가를 아주 낮게 만든다 → 세션 저가 목록에 들어가면 안 된다
    bars[-1]["low"] = 1.0
    lows = bot.h1_session_lows(bars)
    chk(lows is not None and len(lows) == 20, "직전 20세션 저가 20개", str(None if lows is None else len(lows)))
    chk(lows is not None and min(lows) >= 21000.0 - 68.0, "현재 세션 저가(1.0)는 제외", str(lows and min(lows)))
    chk(lows is not None and lows[-1] == 21000.0 - 68.0 and lows[-2] == 21000.0 - 67.0,
        "정렬 = 오래된→최근(최근 세션이 마지막)", str(lows and lows[-3:]))
    chk(bot.h1_session_lows(bars[:4 * 59]) is None, "직전 세션 60개 미만이면 None(판단 불가)", "")

    # 세션당 1회 캐시 · 실패는 None (네트워크 대체)
    bot._H1_CTX_CACHE.clear()
    calls = []
    p = Patch()
    try:
        def fake(spec, count, symbol):
            calls.append(count)
            return ([dict(b) for b in bars], symbol)
        p("_tv_fetch_timed", fake)
        a = bot.h1_bottom_short_levels(datetime(2026, 3, 20, 23, 30, tzinfo=KST), "2026-03-20")
        b = bot.h1_bottom_short_levels(datetime(2026, 3, 20, 23, 40, tzinfo=KST), "2026-03-20")
        chk(a == b and len(calls) == 1, "같은 세션은 1회만 조회(캐시)", f"호출 {len(calls)}회")
        chk(calls and calls[0] >= 1000, "60세션 확보용으로 1H 봉을 넓게 받는다", str(calls))
        p("_tv_fetch_timed", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
        chk(bot.h1_bottom_short_levels(datetime(2026, 3, 21, 23, 30, tzinfo=KST), "2026-03-21") is None,
            "조회 실패 → None(차단 생략)")
    finally:
        p.restore()
        bot._H1_CTX_CACHE.clear()


# ─────────────────────────────────────────────────────────────── (c) ema20 OFF
def test_ema20_off():
    print("\n[(c) ema20_pullback 기본 OFF]")
    chk("ema20_pullback" not in bot.H1_RULES, "기본 H1_RULES 에서 제외", str(bot.H1_RULES))
    chk("ema20_pullback" in bot.H1_RULE_ORDER, "코드는 남아 있고 config 로 켤 수 있다", str(bot.H1_RULE_ORDER))
    saved = dict(bot._CFG)
    try:
        bot._CFG["H1_RULES_G1"] = "prevday_break,ema20_pullback,daily_sr,larry,bitgak,donchian_55"
        got = bot._cfg_rules("H1_RULES_G1", bot.H1_DEFAULT_RULES, allowed=bot.H1_RULE_ORDER)
        chk("ema20_pullback" in got and len(got) == 6, "config 로 6종(ema20 포함) 복원 가능", str(got))
    finally:
        bot._CFG.clear()
        bot._CFG.update(saved)
    chk(bot.rule_kr("donchian_55") == "돈치안 55 돌파", "알림용 한글 이름", bot.rule_kr("donchian_55"))


# ─────────────────────────────────────────────────────────────── (d) 손절 하한 30pt
def test_sl_floor():
    print("\n[(d) 손절 하한 30pt]")
    chk(bot.h1_sl_pts(10.0) == 30.0, "ATR 10 → 30pt(하한)", str(bot.h1_sl_pts(10.0)))
    chk(bot.h1_sl_pts(27.27) == 30.0, "ATR 27.27×1.1=30 → 30pt", str(bot.h1_sl_pts(27.27)))
    chk(bot.h1_sl_pts(40.0) == 44.0, "ATR 40 → 44pt(반올림)", str(bot.h1_sl_pts(40.0)))
    chk(bot.h1_sl_pts(100.0) == 90.0, "ATR 100 → 90pt(상한)", str(bot.h1_sl_pts(100.0)))
    chk((bot.H1_SL_MIN_PTS, bot.H1_SL_MAX_PTS) == (30.0, 90.0), "상수 30/90", "")


# ─────────────────────────────────────────────────────────────── (e) 추세 청산
def test_exit_params():
    print("\n[(e) 규칙별 보호 수치]")
    for r in ("larry", "prevday_break", "donchian_55"):
        ex = bot.h1_exit_params(r)
        chk((ex["be"], ex["lock"], ex["start"], ex["gap"], ex["move_hours"], ex["at01"]) ==
            (50.0, 20.0, 200.0, 200.0, (23, 0), False), f"{r} = 200/200/50 오버나잇(③안)", str(ex))
    ex = bot.h1_exit_params("bitgak")
    chk((ex["be"], ex["start"], ex["gap"], ex["at01"]) == (50.0, 150.0, 70.0, False),
        "bitgak = 150/70/50 오버나잇", str(ex))
    ex = bot.h1_exit_params("daily_sr")
    chk((ex["be"], ex["start"], ex["gap"], ex["move_hours"], ex["at01"]) == (35.0, 90.0, 70.0, None, True),
        "daily_sr = +90∓70 + 01:00 정리(③안)", str(ex))
    chk(bot.h1_exit_params(None)["at01"] is True, "규칙 미상(옛 상태)은 현행 청산(안전)", "")
    chk(bot.h1_is_overnight("larry") and bot.h1_is_overnight("bitgak") and not bot.h1_is_overnight("daily_sr"),
        "오버나잇 규칙 구분(추세 3종·빗각)", "")


def _sig(rule="larry", direction="LONG", entry=21000.0, sl=20950.0, peak=None, session="2026-03-05"):
    return {"signal_id": "1", "dir": direction, "entry": entry, "sl": sl, "last_notified_sl": sl,
            "peak": entry if peak is None else peak, "be_notified": False, "source": "oanda",
            "is_switch": False, "last_chk": 0.0, "rule": rule, "session_date": session}


def _bar_at_close(now, cur):
    """직전 마감 1H 봉의 마지막 1분봉(고저=cur) — '그 봉에서 cur 까지 갔다'를 재현(봉 마감 때 손절선 이동)."""
    return {"dt": bot.h1_closed_bar_start(now) + timedelta(minutes=59), "open": cur, "high": cur, "low": cur, "close": cur}


def _track(sig, now, cur, sl_move_alerts=True):
    # 이 파일은 본절·추적 알림 문구를 확인하므로 기본 True로 켜서 본다(실전 기본값 False).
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


def test_trend_overnight_exit():
    print("\n[(e2) 추세 3종 200/200/50 오버나잇 — 실전 추적 경로]")
    for rule in ("larry", "prevday_break", "donchian_55"):
        st, _, _ = _track(_sig(rule), datetime(2026, 3, 6, 0, 0, 20, tzinfo=KST), 21049.0)
        chk(st["active_1h_signal"]["sl"] == 20950.0, f"{rule}: +49pt → 본절 아직(원 손절)", str(st["active_1h_signal"]["sl"]))
        st, msgs, _ = _track(_sig(rule), datetime(2026, 3, 6, 0, 0, 20, tzinfo=KST), 21050.0)
        chk(st["active_1h_signal"]["sl"] == 21020.0 and any("+50pt" in m for m in msgs),
            f"{rule}: 23시봉 마감(00:00) +50pt → 본절 21020(진입+20) 알림", str(msgs))
        st, _, _ = _track(_sig(rule), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 21199.0)
        chk(st["active_1h_signal"]["sl"] == 21020.0, f"{rule}: +199pt → 추적 아직(본절 유지)", str(st["active_1h_signal"]["sl"]))
        st, msgs, _ = _track(_sig(rule), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 21200.0)
        chk(st["active_1h_signal"]["sl"] == 21000.0, f"{rule}: 00시봉 마감(01:00) +200pt → peak-200 = 21000",
            str(st["active_1h_signal"]["sl"]))
        st, _, _ = _track(_sig(rule), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 21300.0)
        chk(st["active_1h_signal"]["sl"] == 21100.0, f"{rule}: +300pt → peak-200 = 21100", str(st["active_1h_signal"]["sl"]))

    # 창구(23·00시) 밖에서는 손절선을 옮기지 않는다(peak 는 계속 추적)
    st, msgs, _ = _track(_sig("donchian_55"), datetime(2026, 3, 6, 2, 30, tzinfo=KST), 21500.0)
    chk(st["active_1h_signal"]["sl"] == 20950.0 and st["active_1h_signal"]["peak"] == 21500.0,
        "02:30(+500pt, 01시봉 마감 뒤): 손절선 고정 · peak만 갱신", str(st["active_1h_signal"]))
    chk(not any("01:00 마감 정리" in m for m in msgs), "02:30에 01:00 정리 알림 없음", str(msgs))
    st, _, _ = _track(_sig("donchian_55", peak=21500.0), datetime(2026, 3, 7, 0, 0, 20, tzinfo=KST), 21500.0)
    chk(st["active_1h_signal"]["sl"] == 21300.0, "다음 날 23시봉 마감(00:00)에 peak-200 로 이동(21500-200)", str(st["active_1h_signal"]["sl"]))

    # 01:00~07:59 미보호여도 정리하지 않는다(오버나잇)
    st, msgs, _ = _track(_sig("larry"), datetime(2026, 3, 6, 2, 0, tzinfo=KST), 21000.0)
    chk(st.get("active_1h_signal") is not None and not any("01:00 마감 정리" in m for m in msgs),
        "02:00 미보호 추세 포지션 유지(01:00 정리 제외)", str(msgs))
    # 08:00 이후 복귀 경고도 오버나잇 규칙에는 보내지 않는다
    st, msgs, _ = _track(_sig("donchian_55"), datetime(2026, 3, 6, 8, 0, 20, tzinfo=KST), 21000.0)
    chk(not any("01:00 정리 누락" in m for m in msgs), "08:00 복귀: 미보호 경고 없음(오버나잇 정상)", str(msgs))

    # 숏 대칭
    st, _, _ = _track(_sig("larry", direction="SHORT", sl=21050.0), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 20800.0)
    chk(st["active_1h_signal"]["sl"] == 21000.0, "숏 +200pt → 저점+200 = 21000(본절선이 더 위)", str(st["active_1h_signal"]["sl"]))

    # daily_sr 은 ③안(+90∓70 + 01:00 정리)
    st, _, _ = _track(_sig("daily_sr"), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 21090.0)
    chk(st["active_1h_signal"]["sl"] == 21020.0, "daily_sr: +90pt → 고점-70", str(st["active_1h_signal"]["sl"]))
    st, msgs, _ = _track(_sig("daily_sr"), datetime(2026, 3, 6, 2, 0, tzinfo=KST), 21000.0)
    chk(any("01:00 마감 정리" in m for m in msgs), "daily_sr: 02:00 미보호 → 01:00 정리", str(msgs))


# ─────────────────────────────────────────────────────────────── (f) 진입 경로
def _down_bars(last_dt, n=120):
    """완만한 하락 1H 봉(EMA20<EMA60) — 요란한 돌파는 마지막 봉에서만."""
    bars = []
    start = last_dt - timedelta(hours=n - 1)
    p = 21200.0
    for i in range(n):
        bars.append(B(start + timedelta(hours=i), p, p + 5.0, p - 5.0, p - 2.0))
        p -= 2.0
    return bars


def _entry(rules, bars, lo20=None, levels=([], []), now=None):
    now = now or (bars[-1]["dt"] + timedelta(minutes=90))
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": 0.0, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    msgs, logs = [], []
    p = Patch()
    try:
        p("H1_RULES", frozenset(rules))
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"])
        p("send_reliable", lambda m, s, reply_markup=None: (msgs.append(m), True)[1])
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 0.0)
        p("get_past_daily_sr_levels", lambda d: levels)
        p("h1_bottom_short_levels", lambda *a, **k: lo20)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, "dir": d, "px": px, **k}))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, msgs, [l for l in logs if l["ev"] == "1H_ENTRY"]


def test_entry_path():
    print("\n[(f) 진입 경로 — donchian_55 · 바닥 숏 차단]")
    last_dt = datetime(2026, 3, 5, 22, 0, tzinfo=KST)
    bars = _down_bars(last_dt)
    hh = max(b["high"] for b in bars[-56:-1])
    bars[-1].update({"high": hh + 15.0, "close": hh + 12.0, "low": min(bars[-1]["low"], hh - 5.0)})
    chk(bot.donchian55_signal(bars) == "LONG", "전제: 마지막 봉이 55봉 고가 돌파", str(bot.donchian55_signal(bars)))

    st, msgs, ent = _entry({"donchian_55"}, bars)
    sig = st.get("active_1h_signal") or {}
    chk(len(ent) == 1 and ent[0]["note"].startswith("rule=donchian_55"),
        "donchian_55 단독 → rule=donchian_55 진입", str(ent))
    chk(sig.get("rule") == "donchian_55" and sig.get("dir") == "LONG", "포지션 rule·방향 저장", str(sig))
    chk(abs(float(sig.get("entry", 0.0)) - float(sig.get("sl", 0.0))) == 30.0,
        "손절폭 30pt(손절 하한 · ATR 10~20)", f"{sig.get('entry')} / {sig.get('sl')}")
    m = msgs[0] if msgs else ""
    chk("돈치안 55 돌파" in m and "🎯 1차 목표: " in m and "(+50pt)" in m and "🎯 2차 목표: " in m and "(+200pt)" in m,
        "진입 알림 = 진입가 + 1·2차 목표(50/200)", m)
    chk("손절" not in m and "본절" not in m and "추적" not in m, "손절·본절·추적 문구 없음", m)

    # 순서: 앞 규칙(빗각)이 서면 donchian 은 보지 않는다
    saved = bot.bitgak_signal
    p = Patch()
    try:
        p("bitgak_signal", lambda *a, **k: "LONG")
        st2, _, _ = _entry({"bitgak", "donchian_55"}, bars)
        chk((st2.get("active_1h_signal") or {}).get("rule") == "bitgak", "빗각(5번째)이 돈치안(6번째)보다 먼저",
            str(st2.get("active_1h_signal")))
    finally:
        p.restore()
    chk(bot.bitgak_signal is saved, "패치 원복", "")

    # 바닥 숏 차단: 55봉 저가 이탈이어도 20세션 저가 위 3×ATR 이내면 진입하지 않는다
    bars2 = _down_bars(last_dt)
    ll = min(b["low"] for b in bars2[-56:-1])
    bars2[-1].update({"low": ll - 15.0, "close": ll - 12.0, "high": max(bars2[-1]["high"], ll + 5.0)})
    chk(bot.donchian55_signal(bars2) == "SHORT", "전제: 마지막 봉이 55봉 저가 이탈", str(bot.donchian55_signal(bars2)))
    close2 = bars2[-1]["close"]
    st3, _, ent3 = _entry({"donchian_55"}, bars2, lo20=[close2 + 5.0])
    chk(not ent3 and st3.get("active_1h_signal") is None, "20세션 저가 위 3×ATR 이내 SHORT → 진입 없음", str(ent3))
    st4, _, ent4 = _entry({"donchian_55"}, bars2, lo20=[close2 - 500.0])
    chk(len(ent4) == 1 and (st4.get("active_1h_signal") or {}).get("dir") == "SHORT",
        "저가에서 충분히 위면 SHORT 진입", str(ent4))

    # 차단됐을 때 다음 후보 규칙으로 넘어간다(백테스트 pick 과 같은 동작): daily_sr 숏 차단 → 빗각 롱
    bars3 = _down_bars(last_dt)
    o3 = bars3[-1]["open"]
    bars3[-1].update({"open": o3, "close": o3 - 30.0, "high": o3 + 10.0, "low": o3 - 40.0})
    lv = o3 + 10.0                       # 저항선: high >= lv-20 · 종가 < lv · 음봉 15pt 이상
    p = Patch()
    try:
        p("h1_trendline_blocks", lambda *a, **k: False)
        p("bitgak_signal", lambda *a, **k: "LONG")
        st5, _, ent5 = _entry({"daily_sr", "bitgak"}, bars3, levels=([lv], []), lo20=[o3 - 5.0])
        chk(len(ent5) == 1 and (st5.get("active_1h_signal") or {}).get("rule") == "bitgak",
            "daily_sr SHORT 차단 → 다음 규칙(빗각) 롱 진입", f"{ent5} {st5.get('active_1h_signal')}")
        p("bitgak_signal", lambda *a, **k: None)
        st6, _, ent6 = _entry({"daily_sr", "bitgak"}, bars3, levels=([lv], []), lo20=[o3 - 5.0])
        chk(not ent6 and st6.get("active_1h_signal") is None,
            "차단된 SHORT 는 다른 후보가 없으면 진입 없음", str(ent6))
    finally:
        p.restore()


# ─────────────────────────────────────────────────────────────── (g) 미래참조
def test_no_lookahead():
    print("\n[(g) 미래참조 없음]")
    last_dt = datetime(2026, 3, 5, 22, 0, tzinfo=KST)
    bars = _down_bars(last_dt, n=200)
    i = 150
    base_d = bot.donchian55_signal(bars, i)
    base_l = bot.h1_session_lows(bars[:i + 1])
    mut = [dict(b) for b in bars]
    for k in range(i + 1, len(mut)):
        mut[k].update({"open": 99999.0, "high": 99999.0, "low": 1.0, "close": 50000.0})
    chk(bot.donchian55_signal(mut, i) == base_d, "뒤 봉을 난수로 바꿔도 donchian 판정 불변", "")
    chk(bot.h1_session_lows(mut[:i + 1]) == base_l, "세션 저가도 앞 봉만으로 계산", "")
    chk(bt.bot is bot, "백테스트 하네스와 실전이 같은 모듈(단일 소스)", "")


if __name__ == "__main__":
    test_donchian()
    test_bottom_short_block()
    test_ema20_off()
    test_sl_floor()
    test_exit_params()
    test_trend_overnight_exit()
    test_entry_path()
    test_no_lookahead()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    sys.exit(1 if FAIL else 0)
