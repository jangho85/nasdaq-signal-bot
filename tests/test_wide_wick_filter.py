#!/usr/bin/env python3
"""넓은 꼬리봉 차단 필터 검증 (2026-12-16 · 재호님 승인 · 근거 filter_bt_work/RESULT.md).

필터 = G1(1H 하이브리드 A 진입 5~6종) 진입 **직전**에만 적용.
  신호봉(방금 마감된 22시·23시 1H 봉)의 rng = high-low, body = |close-open|, 같은 봉 atr14 에 대해
  atr14>0 and rng>0 and rng >= 1.5×atr14 and body <= 0.4×rng  →  그 봉의 G1 진입을 건너뛴다.
  MIT22(23:00 예약·23:30~00:59 체결) · 보조 2종 · 손절/익절/본절/추적 청산은 절대 건드리지 않는다.

검증 항목
  (a) 필터식·경계값 — 1.5×ATR / 0.4×폭 경계의 포함(<=·>=) 판정, 방어값(ATR 0·폭 0·키 없음)
  (b) filter_bt_work 엔진과 로직 일치 — fbt.py 의 rangeATR·body 식을 그대로 옮긴 참조 구현과 전 격자 일치
  (c) 넓은 꼬리봉 G1 차단 — 22시봉(23:30 진입)·23시봉(00:00 진입) 둘 다 진입 0건 · 봉 소비 · 알림 없음
  (d) 좁은 도지·큰 몸통 비차단 — 같은 돌파라도 좁은 봉/몸통 큰 봉은 그대로 진입
  (e) MIT22 비차단 — 넓은 꼬리봉이어도 MIT22 체결은 그대로, G1 차단이 예약을 지우지 않는다
  (f) paper_trader 동기화 — 같은 식·같은 상수·같은 판정(격자 전수 대조) + 모의 수집에서도 차단
  (g) 터미널 '대기 중' 로그 쓰로틀 — 30초 폴링 유지, 출력만 5분/상태변경 시
  (h) 적용 범위 — 차단 호출은 G1 진입 지점 1곳뿐(MIT22·보조 2종·청산 경로에 없음)

실행: python3 tests/test_wide_wick_filter.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402
import paper_trader as pt          # noqa: E402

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


# ─────────────────────────────────────────────── (a) 필터식·경계값
def test_formula():
    print("\n[(a) 필터식·경계값]")
    chk((bot.WIDE_WICK_RANGE_ATR, bot.WIDE_WICK_BODY_RATIO) == (1.5, 0.4),
        "상수 = 1.5×ATR14 / 0.4×폭", f"{bot.WIDE_WICK_RANGE_ATR}/{bot.WIDE_WICK_BODY_RATIO}")
    atr = 20.0
    # rng 30 = 1.5×ATR → 차단(>=)
    chk(bot.wide_wick_block({"high": 21030.0, "low": 21000.0, "open": 21015.0, "close": 21015.0}, atr),
        "폭 30 = 1.5×ATR20 → 차단(>= 경계 포함)")
    chk(not bot.wide_wick_block({"high": 21029.75, "low": 21000.0, "open": 21015.0, "close": 21015.0}, atr),
        "폭 29.75 < 1.5×ATR20 → 통과")
    # body 12 = 0.4×rng30 → 차단(<=)
    chk(bot.wide_wick_block({"high": 21030.0, "low": 21000.0, "open": 21000.0, "close": 21012.0}, atr),
        "몸통 12 = 0.4×폭30 → 차단(<= 경계 포함)")
    chk(not bot.wide_wick_block({"high": 21030.0, "low": 21000.0, "open": 21000.0, "close": 21012.25}, atr),
        "몸통 12.25 > 0.4×폭30 → 통과")
    # 좁은 봉은 몸통이 0이어도 차단하지 않는다(좁은 도지 = 오히려 좋은 자리)
    chk(not bot.wide_wick_block({"high": 21010.0, "low": 21000.0, "open": 21005.0, "close": 21005.0}, atr),
        "좁은 봉(폭 10 < 1.5×ATR20) + 몸통 0 → 통과")
    # 넓은 봉이라도 몸통이 크면 통과(추세 봉)
    chk(not bot.wide_wick_block({"high": 21030.0, "low": 21000.0, "open": 21000.0, "close": 21028.0}, atr),
        "넓은 봉 + 몸통 28 → 통과")
    # 방어: 값이 없거나 비정상이면 차단하지 않는다(기본 허용)
    chk(not bot.wide_wick_block({"high": 21030.0, "low": 21000.0, "open": 21015.0, "close": 21015.0}, 0.0),
        "ATR 0 → 차단하지 않음")
    chk(not bot.wide_wick_block({"high": 21000.0, "low": 21000.0, "open": 21000.0, "close": 21000.0}, atr),
        "폭 0 → 차단하지 않음")
    chk(not bot.wide_wick_block({}, atr), "키 없음 → 차단하지 않음")
    chk(not bot.wide_wick_block({"high": None, "low": 21000.0, "open": 1.0, "close": 1.0}, atr),
        "값 None → 차단하지 않음")

    # bar 안의 atr14 를 그대로 쓰는 경로(라이브 호출과 같은 형태)
    bar = {"high": 21030.0, "low": 21000.0, "open": 21015.0, "close": 21015.0, "atr14": 20.0}
    chk(bot.wide_wick_block(bar), "atr14 인자 없으면 봉의 atr14 사용 → 차단")
    chk(not bot.wide_wick_block({k: v for k, v in bar.items() if k != "atr14"}),
        "봉에 atr14 없고 인자도 없으면 차단하지 않음")


# ─────────────────────────────────────────────── (b) filter_bt_work 로직 일치
def fbt_ref(bar, atr14):
    """filter_bt_work/fbt.py 의 rangeATR·body 식을 그대로 옮긴 참조 구현.

    fbt.py: rng = max(high-low, 1e-9) · rangeATR = rng / max(atr14, 1e-9) · body = |C-O| / rng
            widewick.py: 차단 = (rangeATR >= 1.5) & (body <= 0.4)
    (RESULT.md 7절 의사코드도 atr14 > 0 · rng > 0 을 전제로 같은 식을 쓴다)
    """
    rng = max(float(bar["high"]) - float(bar["low"]), 1e-9)
    range_atr = rng / max(float(atr14), 1e-9)
    body = abs(float(bar["close"]) - float(bar["open"])) / rng
    return bool(range_atr >= 1.5 and body <= 0.4)


def test_fbt_parity():
    print("\n[(b) filter_bt_work(fbt.py·widewick.py) 로직 일치]")
    bad = []
    for atr in (2.0, 10.0, 20.0, 55.0, 123.75):
        for r_mult in (0.3, 1.0, 1.2, 1.45, 1.49, 1.5, 1.51, 1.8, 2.5, 4.0):
            rng = atr * r_mult
            for b_ratio in (0.0, 0.1, 0.3, 0.39, 0.399, 0.4, 0.401, 0.41, 0.6, 1.0):
                lo = 20000.0
                hi = lo + rng
                body = b_ratio * rng
                bar = {"high": hi, "low": lo, "open": lo, "close": lo + body}
                if bot.wide_wick_block(bar, atr) != fbt_ref(bar, atr):
                    bad.append((atr, r_mult, b_ratio, bot.wide_wick_block(bar, atr), fbt_ref(bar, atr)))
    chk(not bad, "격자 500칸 전부 fbt.py 식과 일치", f"불일치 {bad[:5]}")

    # ATR·폭이 0인 극단(참조식은 1e-9 로 나눠 차단 쪽으로 기운다) — 실전은 '허용'으로 방어한다.
    # 실사용 경로(70봉 이상 · atr14 는 TR 평균)에서는 atr14 가 0이 될 수 없어 판정 차이가 없다.
    bad2 = []
    for atr in (1.0, 10.0, 20.0):
        for rng in (0.25, 1.0, 5.0, 15.0, 30.0):
            lo = 20000.0
            for bratio in (0.0, 0.2, 0.5):
                bar = {"high": lo + rng, "low": lo, "open": lo, "close": lo + bratio * rng}
                if bot.wide_wick_block(bar, atr) != fbt_ref(bar, atr):
                    bad2.append((atr, rng, bratio))
    chk(not bad2, "ATR>0·폭>0 구간에서는 전부 일치(경계 반올림 포함)", f"불일치 {bad2[:5]}")


# ─────────────────────────────────────────────── 진입 판정 하네스
def _flat_bars(last_dt, n=120, base=21000.0):
    """거의 평평한 1H 봉(봉폭 20 · 몸통 0.5) — 마지막 봉만 돌파/휩쏘로 바꿔 쓴다."""
    bars = []
    start = last_dt - timedelta(hours=n - 1)
    for i in range(n):
        bars.append(B(start + timedelta(hours=i), base, base + 10.0, base - 10.0, base + 0.5))
    return bars


def _entry(rules, bars, now=None, extra_state=None, mit22=None, live_bars=None):
    now = now or (bars[-1]["dt"] + timedelta(minutes=90))
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": 0.0, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    if mit22 is not None:
        state["mit22_target"] = mit22
    if extra_state:
        state.update(extra_state)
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
        p("get_past_daily_sr_levels", lambda d: ([], []))
        p("h1_bottom_short_levels", lambda *a, **k: None)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, "dir": d, "px": px, **k}))
        if live_bars is not None:
            p("_live_price_and_bars", lambda since_ts: (live_bars[0], live_bars[1]))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, msgs, [l for l in logs if l["ev"] == "1H_ENTRY"]


def _breakout_bar(dt, kind):
    """평평한 봉 위에 얹는 마지막 봉 — kind 별로 폭·몸통만 다르게."""
    hh = 21010.0          # 평평 구간의 고가
    if kind == "wide_wick":       # 폭 35 · 몸통 0 → 넓은 꼬리봉(차단 대상)
        return B(dt, 21030.0, 21035.0, 21000.0, 21030.0)
    if kind == "narrow_doji":     # 폭 5 · 몸통 0 → 좁은 도지(통과)
        return B(dt, 21015.0, 21018.0, 21013.0, 21015.0)
    if kind == "wide_body":       # 폭 35 · 몸통 30 → 추세 봉(통과)
        return B(dt, 21000.0, 21035.0, 21000.0, 21030.0)
    raise ValueError(kind)


# ─────────────────────────────────────────────── (c) 넓은 꼬리봉 G1 차단
def test_g1_blocked():
    print("\n[(c) 넓은 꼬리봉 → G1 진입 차단]")
    for hour, mins in ((22, 90), (23, 62)):      # 22시봉→23:30 진입 / 23시봉→00:02(00:00:03 이후 마감 반영) 진입
        last_dt = datetime(2026, 3, 5, hour, 0, tzinfo=KST)
        bars = _flat_bars(last_dt)
        bars[-1] = _breakout_bar(last_dt, "wide_wick")
        chk(bot.donchian55_signal(bars) == "LONG", f"전제({hour}시봉): 55봉 고가 돌파 LONG",
            str(bot.donchian55_signal(bars)))
        atr14 = (13 * 20.0 + 35.0) / 14.0
        chk(bot.wide_wick_block(bars[-1], atr14), f"전제({hour}시봉): 필터가 차단으로 판정", f"atr {atr14}")
        st, msgs, ent = _entry({"donchian_55"}, bars, now=last_dt + timedelta(minutes=mins))
        chk(not ent and st.get("active_1h_signal") is None, f"{hour}시봉 넓은 꼬리봉 → 진입 0건", str(ent))
        chk(not msgs, f"{hour}시봉 차단 시 텔레그램 알림 없음(조용히 skip)", str(msgs[:1]))
        chk(st.get("last_1h_bar") == last_dt.isoformat(), f"{hour}시봉 차단 봉 소비(다음 루프 재판정 없음)",
            str(st.get("last_1h_bar")))
        chk(st.get("last_1h_trade_date") == "", f"{hour}시봉 차단은 거래일 사용으로 치지 않음",
            str(st.get("last_1h_trade_date")))


# ─────────────────────────────────────────────── (d) 비차단 대조
def test_not_blocked():
    print("\n[(d) 좁은 도지·큰 몸통은 그대로 진입]")
    for kind, label in (("narrow_doji", "좁은 도지(폭 5)"), ("wide_body", "큰 몸통(폭 35·몸통 30)")):
        last_dt = datetime(2026, 3, 5, 22, 0, tzinfo=KST)
        bars = _flat_bars(last_dt)
        bars[-1] = _breakout_bar(last_dt, kind)
        chk(bot.donchian55_signal(bars) == "LONG", f"전제({label}): 55봉 고가 돌파 LONG", "")
        st, msgs, ent = _entry({"donchian_55"}, bars)
        chk(len(ent) == 1 and (st.get("active_1h_signal") or {}).get("rule") == "donchian_55",
            f"{label} → G1 진입 그대로", str(ent))
        chk(any("돈치안 55 돌파" in m for m in msgs), f"{label} → 진입 알림 발송", str(msgs[:1]))


# ─────────────────────────────────────────────── (e) MIT22 비차단
def test_mit22_untouched():
    print("\n[(e) MIT22 는 건드리지 않는다]")
    last_dt = datetime(2026, 3, 5, 22, 0, tzinfo=KST)
    now = datetime(2026, 3, 5, 23, 35, tzinfo=KST)
    bars = _flat_bars(last_dt)
    bars[-1] = _breakout_bar(last_dt, "wide_wick")
    s_date = bot.session_date_kst(now)

    # (e-1) 넓은 꼬리봉 + MIT22 예약이 아직 미체결 → G1 만 차단되고 예약은 살아 있어야 한다
    tgt = {"session_date": s_date, "target": 21050.0, "sl_pts": 40.0, "sl": 21010.0,
           "bar_dt": last_dt.isoformat(), "created": now.isoformat(), "last_chk": 0.0}
    st, msgs, ent = _entry({"donchian_55"}, bars, now=now, mit22=dict(tgt),
                           live_bars=(21020.0, []))     # 예약가(21050) 미달 → 미체결
    chk(not ent and st.get("active_1h_signal") is None, "G1 은 차단(진입 0건)", str(ent))
    chk(isinstance(st.get("mit22_target"), dict) and float(st["mit22_target"]["target"]) == 21050.0,
        "G1 차단이 MIT22 예약을 지우지 않음", str(st.get("mit22_target")))

    # (e-2) 같은 넓은 꼬리봉에서 MIT22 예약가를 뚫으면 체결은 그대로 (G1 판정보다 먼저 본다)
    tgt2 = dict(tgt)
    tgt2["target"] = 21050.0
    st2, msgs2, ent2 = _entry({"donchian_55"}, bars, now=now, mit22=tgt2,
                              live_bars=(21060.0, [B(now - timedelta(minutes=2), 21040.0, 21060.0, 21039.0, 21055.0)]))
    sig = st2.get("active_1h_signal") or {}
    chk(sig.get("rule") == "mit22" and sig.get("dir") == "LONG", "넓은 꼬리봉이어도 MIT22 체결 → rule=mit22 진입",
        str(sig))
    chk(len(ent2) == 1 and "rule=mit22" in ent2[0]["note"], "MIT22 진입 기록 그대로", str(ent2))
    chk(st2.get("mit22_target") is None, "체결 후 예약 정리(기존 동작)", str(st2.get("mit22_target")))

    # (e-3) 보조 2종·1H 청산 경로는 필터 함수를 쓰지 않는다
    for fn in (bot.check_mit22_fill, bot.enter_mit22, bot.expire_mit22_target, bot.process_supp_signals,
               bot.h1_track_update):
        src = __import__("inspect").getsource(fn)
        chk("wide_wick_block" not in src, f"{fn.__name__}: 필터 미적용(기존 로직 그대로)", "")


# ─────────────────────────────────────────────── (f) paper_trader 동기화
def test_paper_sync():
    print("\n[(f) paper_trader 동기화]")
    chk((pt.WIDE_WICK_RANGE_ATR, pt.WIDE_WICK_BODY_RATIO) == (bot.WIDE_WICK_RANGE_ATR, bot.WIDE_WICK_BODY_RATIO),
        "상수 동일(1.5 / 0.4)", f"{pt.WIDE_WICK_RANGE_ATR}/{pt.WIDE_WICK_BODY_RATIO}")
    diff = []
    for atr in (2.0, 10.0, 20.0, 55.0, 123.75):
        for r_mult in (0.5, 1.2, 1.49, 1.5, 1.51, 2.0, 3.0):
            rng = atr * r_mult
            for br in (0.0, 0.2, 0.4, 0.41, 0.8):
                bar = {"high": 20000.0 + rng, "low": 20000.0, "open": 20000.0, "close": 20000.0 + br * rng}
                if pt.wide_wick_block(bar, atr) != bot.wide_wick_block(bar, atr):
                    diff.append((atr, r_mult, br))
    chk(not diff, "격자 전수에서 실전·모의 판정 일치", f"불일치 {diff[:5]}")
    chk(pt.wide_wick_block({"high": 20000.0, "low": 20000.0, "open": 1.0, "close": 1.0}, 10.0) is False,
        "모의도 폭 0 → 허용(같은 방어)", "")

    # 모의 수집 경로: 넓은 꼬리봉 신호는 진입 없이 SKIP 기록만 남긴다
    last_dt = datetime(2026, 3, 5, 22, 0, tzinfo=KST)
    bars = _flat_bars(last_dt)
    bars[-1] = _breakout_bar(last_dt, "wide_wick")
    now = last_dt + timedelta(minutes=90)
    saved = pt.judge_h1_rules
    saved_cfg = pt._live_cfg
    with tempfile.TemporaryDirectory() as td:
        try:
            pt.judge_h1_rules = lambda *a, **k: ("LONG", "larry")
            pt._live_cfg = lambda: {"rules": ("larry",), "window": pt.H1_ENTRY_WINDOW, "compute": None,
                                    "round_tick": pt.round_tick, "daily_sr": None, "sync_ok": True}
            st = pt.step([], bars, 0.0, log_dir=td, now=now, live_price=float(bars[-1]["close"]))
            evs = st.get("events", [])
            chk(st.get("pos_1h") is None, "모의: 넓은 꼬리봉 신호 → 1H 포지션 없음", str(st.get("pos_1h")))
            chk(any(e.get("type") == "SKIP" and "넓은 꼬리봉" in str(e.get("reason", "")) for e in evs),
                "모의: SKIP(넓은 꼬리봉 차단) 이벤트 기록", str(evs))
            chk(st.get("last_1h_signal_bar") == last_dt.isoformat(), "모의: 차단 봉 소비(재판정 없음)",
                str(st.get("last_1h_signal_bar")))

            # 대조: 큰 몸통 봉이면 모의도 진입한다
            bars2 = _flat_bars(last_dt)
            bars2[-1] = _breakout_bar(last_dt, "wide_body")
            with tempfile.TemporaryDirectory() as td2:
                st2 = pt.step([], bars2, 0.0, log_dir=td2, now=now, live_price=float(bars2[-1]["close"]))
                chk((st2.get("pos_1h") or {}).get("rule") == "larry", "모의 대조: 큰 몸통 봉 → 1H 진입",
                    str(st2.get("pos_1h")))
        finally:
            pt.judge_h1_rules = saved
            pt._live_cfg = saved_cfg


# ─────────────────────────────────────────────── (g) 터미널 대기 로그 쓰로틀
def test_idle_log_throttle():
    print("\n[(g) 터미널 '대기 중' 로그 — 30초 폴링 유지, 출력만 5분/상태변경]")
    chk(bot.CHECK_INTERVAL_SEC == 30, "30초 폴링 주기는 그대로", str(bot.CHECK_INTERVAL_SEC))
    chk(bot.IDLE_LOG_INTERVAL_SEC == 300, "대기 로그 간격 300초(5분)", str(bot.IDLE_LOG_INTERVAL_SEC))
    st = {"key": None, "ts": 0.0}
    k = ("NEUTRAL", 0, 1000000, 0, False, False)
    chk(bot.idle_log_due(st, 1000.0, k), "첫 판정은 찍는다", "")
    chk(not bot.idle_log_due(st, 1030.0, k), "30초 뒤 같은 상태 → 안 찍음(기존 스팸 제거)", "")
    chk(not bot.idle_log_due(st, 1299.9, k), "299.9초 → 안 찍음", "")
    chk(bot.idle_log_due(st, 1300.0, k), "300초 경과 → 1회 찍음", "")
    chk(not bot.idle_log_due(st, 1310.0, k), "그 뒤 다시 안 찍음", "")
    k2 = ("NEUTRAL", 0, 1000000, 0, False, True)     # 잠금 상태로 바뀜
    chk(bot.idle_log_due(st, 1320.0, k2), "상태(잠금) 변경 → 즉시 찍음", "")
    k3 = ("BULL", 2, 1000000, 0, False, True)       # 글로벌 흐름 변경
    chk(bot.idle_log_due(st, 1330.0, k3), "상태(글로벌 흐름) 변경 → 즉시 찍음", "")
    chk(bot.idle_log_due({"key": k3, "ts": "bad"}, 1400.0, k3), "깨진 ts 는 찍는 쪽으로 방어", "")

    # 실제 호출부: print 가 쓰로틀 조건 안에 있고, 다른 중요 로그는 그대로
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("if idle_log_due(idle_log, time.time(), _idle_key):\n                print(" in src,
        "main 루프: '대기 중' print 가 쓰로틀 안에 있음", "")
    chk(src.count("대기 중 (") == 1, "'대기 중' 출력은 한 곳뿐", str(src.count("대기 중 (")))
    chk("[넓은 꼬리봉 차단]" in src and "print(f\"[오류] {exc}\")" in src,
        "중요 로그(오류·차단 진단)는 즉시 출력 유지", "")


# ─────────────────────────────────────────────── (h) 적용 범위
def test_scope():
    print("\n[(h) 적용 범위 — G1 진입 지점 한 곳]")
    import inspect
    src = inspect.getsource(bot.process_1h_dayswing)
    chk(src.count("wide_wick_block(") == 1, "process_1h_dayswing 안 호출 1회", str(src.count("wide_wick_block(")))
    i_block = src.index("wide_wick_block(")
    i_rules = src.index("for _rule in H1_RULE_ORDER:")
    chk(i_block < i_rules, "규칙 루프(G1)보다 앞에서 판정", "")
    chk("mit22_target" not in src[i_block:i_block + 400] or "state[\"mit22_target\"] = None" not in src[i_block:i_block + 400],
        "차단 분기에서 MIT22 예약을 조작하지 않음", "")
    chk(src.index("check_mit22_fill(now_kst, state)") < src.index("wide_wick_block("),
        "MIT22 체결 판정이 필터보다 앞(체결은 그대로 본다)", "")
    # 청산·보조 파라미터는 값이 바뀌지 않았다(③안 유지)
    chk(bot.h1_exit_params("larry") == {"be": 50.0, "lock": 20.0, "start": 200.0, "gap": 200.0,
                                        "move_hours": (23, 0), "at01": False},
        "③안 추세형 청산(50/20·200/200) 그대로", str(bot.h1_exit_params("larry")))
    chk(bot.h1_exit_params("mit22")["be"] == 30.0 and bot.h1_exit_params("mit22")["start"] == 150.0,
        "MIT22 청산(30/10·150/70) 그대로", str(bot.h1_exit_params("mit22")))


if __name__ == "__main__":
    test_formula()
    test_fbt_parity()
    test_g1_blocked()
    test_not_blocked()
    test_mit22_untouched()
    test_paper_sync()
    test_idle_log_throttle()
    test_scope()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    sys.exit(1 if FAIL else 0)
