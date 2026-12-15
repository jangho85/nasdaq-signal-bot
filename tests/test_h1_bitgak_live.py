#!/usr/bin/env python3
"""[실전 반영] 1H 상태형 앵커 빗각(K=3, W=48, R=12) + 빗각 전용 청산(150,70,50) 검증.
네트워크·텔레그램 없이 실행한다.

검증 항목
  (a) 기본값 — 빗각이 1H 5번째(마지막) 규칙, 판정 순서·config 파싱·한글 이름
  (b) 무리페인팅 없음 — 확정 피벗 j ≤ i-K, 뒤 봉을 붙여도 과거 판정 불변(실전·백테스트 동일)
  (c) R=12 신선도 — 12봉 안 돌파만 유효, 13봉 지난 돌파는 신호 없음
  (d) 4종 우선 — daily_sr 신호가 있으면 빗각 신호가 있어도 daily_sr 로 진입
  (e) 진입 알림 — 진입가 + 1·2차 목표(빗각 50/150) · 필요 여유폭 (손절·본절·추적 문구 없음)
  (f) 빗각 전용 청산 — 23시·00시 봉에서만 손절선 이동(창구 밖 고정), 01:00 정리 없음(오버나잇 유지)
  (g) 기존 4종 불변 — TR90/40(+35 본절 · +90∓40 추적) · 01:00 미보호 정리 그대로

실행: python3 tests/test_h1_bitgak_live.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(ROOT, "tests")
sys.path.insert(0, ROOT)
sys.path.insert(0, TESTS)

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


# ─────────────────────────────────────────────── 합성 1H 봉 (지그재그 하락 → 돌파)
# 7번 고점 21010 → 15번 고점 20900 으로 그은 하락 빗각(기울기 -13.75/봉).
# 25번 봉 종가가 선 위로 돌파하고 이후 계속 선 위 → 25~36번 봉까지 LONG, 37번(13봉 뒤)은 신선도 만료.
_ROWS = [
    (20800, 20820, 20780, 20810), (20810, 20835, 20790, 20820), (20820, 20850, 20800, 20835),
    (20835, 20865, 20815, 20850), (20850, 20880, 20830, 20865), (20865, 20895, 20845, 20880),
    (20880, 20910, 20860, 20895), (20895, 21010, 20890, 20980), (20980, 20990, 20900, 20910),
    (20910, 20970, 20880, 20890), (20890, 20950, 20860, 20870), (20870, 20800, 20780, 20800),
    (20800, 20820, 20760, 20800), (20800, 20850, 20790, 20830), (20830, 20880, 20820, 20860),
    (20860, 20900, 20850, 20870), (20870, 20870, 20750, 20760), (20760, 20850, 20730, 20740),
    (20740, 20830, 20710, 20720), (20720, 20790, 20700, 20770), (20770, 20800, 20750, 20790),
    (20790, 20810, 20760, 20800), (20800, 20820, 20770, 20810), (20810, 20830, 20780, 20820),
    (20820, 20840, 20690, 20700), (20700, 20790, 20695, 20780),
]


def _bars(rows=None, n=41, start=datetime(2026, 3, 2, 10, tzinfo=KST), mirror=False):
    """rows(시가·고가·저가·종가) + 이후 단조 상승 봉 n개까지. mirror=True 면 위아래 뒤집은 상승장."""
    rows = rows or _ROWS
    m = 42000.0
    out = []
    for i, (o, h, l, c) in enumerate(rows):
        if mirror:
            o, h, l, c = m - o, m - l, m - h, m - c
        out.append({"dt": start + timedelta(hours=i), "open": o, "high": h, "low": l, "close": c, "volume": 100.0})
    for j in range(len(rows), n):
        if mirror:
            h = (m - 20850) - (j - 26) * 10
            c = h + 10
            o = c + 10
            l = o + 15
        else:
            h = 20850 + (j - 26) * 10
            c = h - 10
            o = c - 10
            l = o - 15
        out.append({"dt": start + timedelta(hours=j), "open": o, "high": h, "low": l, "close": c, "volume": 100.0})
    return out


# ─────────────────────────────────────────────────────────────── (a)
def test_defaults():
    print("\n[(a) 기본값 — 5번째 규칙]")
    chk("bitgak" in bot.H1_RULE_ORDER and bot.H1_RULE_ORDER[-2] == "bitgak" and bot.H1_RULE_ORDER[-1] == "donchian_55",
        "판정 순서 5번째 = bitgak (G1에서 6번째 donchian_55 추가)", str(bot.H1_RULE_ORDER))
    chk(bot.H1_RULE_ORDER[:5] == ("prevday_break", "ema20_pullback", "daily_sr", "larry", "bitgak"),
        "앞 5종 순서 불변", str(bot.H1_RULE_ORDER))
    chk("bitgak" in bot.H1_RULES and len(bot.H1_RULES) == 5, "기본 H1_RULES에 빗각 포함(5종)",
        str(bot.H1_RULES))
    chk((bot.BITGAK_K, bot.BITGAK_W, bot.BITGAK_R) == (3, 48, 12), "파라미터 K=3·W=48·R=12",
        f"{bot.BITGAK_K},{bot.BITGAK_W},{bot.BITGAK_R}")
    chk((bot.BITGAK_BE_TRIGGER_PTS, bot.BITGAK_TRAIL_START_PTS, bot.BITGAK_TRAIL_GAP_PTS,
         bot.BITGAK_BE_LOCK_PTS) == (50.0, 150.0, 70.0, 5.0),
        "빗각 전용 청산 150/70/50(본절 잠금 5pt)", "")
    chk(bot.H1_BE_TRIGGER_PTS == 35.0 and bot.H1_TRAIL_START_PTS == 90.0 and bot.H1_TRAIL_GAP_PTS == 70.0,
        "daily_sr 보호 수치 = +35 / +90∓70 (③안 2026-12-15)", "")
    chk(bot.rule_kr("bitgak") == "빗각 돌파", "알림용 한글 이름", bot.rule_kr("bitgak"))

    saved = dict(bot._CFG)
    try:
        bot._CFG["H1_RULES_T5"] = "bitgak"
        got = bot._cfg_rules("H1_RULES_T5", bot.H1_DEFAULT_RULES, allowed=bot.H1_RULE_ORDER)
        chk(got == frozenset({"bitgak"}), "config로 빗각 단독 지정", str(got))
        bot._CFG["H1_RULES_T5"] = "prevday_break,ema20_pullback,daily_sr,larry"
        got = bot._cfg_rules("H1_RULES_T5", bot.H1_DEFAULT_RULES, allowed=bot.H1_RULE_ORDER)
        chk("bitgak" not in got and len(got) == 4, "config로 4종만 지정하면 빗각 OFF", str(got))
    finally:
        bot._CFG.clear()
        bot._CFG.update(saved)


# ─────────────────────────────────────────────────────────────── (b)
def test_no_repaint():
    print("\n[(b) 무리페인팅 없음]")
    bars = _bars()
    lows, highs = bot.bitgak_pivots(bars, 3, 36)
    chk(all(j <= 36 - 3 for j in lows + highs), "확정 피벗 j ≤ i-K(오른쪽 K봉 마감 필요)",
        str([j for j in lows + highs if j > 33]))
    for i in (30, 36, 40):
        chk(bot.bitgak_signal(bars, i) == bot.bitgak_signal(bars[:i + 1], i),
            f"i={i} 판정이 뒤 봉을 붙여도 동일(접두 안정성)",
            f"{bot.bitgak_signal(bars, i)} != {bot.bitgak_signal(bars[:i + 1], i)}")
    mut = [dict(b) for b in bars]
    for k in range(37, len(mut)):
        for key in ("open", "high", "low", "close"):
            mut[k][key] += 400.0 if k % 2 else -400.0
        mut[k]["high"] = max(mut[k]["high"], mut[k]["open"], mut[k]["close"])
        mut[k]["low"] = min(mut[k]["low"], mut[k]["open"], mut[k]["close"])
    chk(bot.bitgak_signal(mut, 36) == "LONG", "36번 판정은 미래 봉을 흔들어도 그대로", str(bot.bitgak_signal(mut, 36)))

    bt.configure_bitgak("3,48,12")
    try:
        ctx = bt.prepare([dict(b) for b in bars])
        same = all(bt.bitgak_signal(bars, ctx, i) == bot.bitgak_signal(bars, i) for i in range(20, 41))
        chk(same, "백테스트·실전이 같은 함수(단일 소스)로 같은 판정", "불일치")
    finally:
        bt.configure_bitgak(None)


# ─────────────────────────────────────────────────────────────── (c)
def test_r_limit():
    print("\n[(c) R=12 신선도 제한]")
    bars = _bars()
    chk(bot.bitgak_signal(bars, 25) == "LONG", "돌파 봉(25)에서 LONG", str(bot.bitgak_signal(bars, 25)))
    chk(bot.bitgak_signal(bars, 36) == "LONG", "돌파 11봉 뒤(36)까지 유효 = 12봉 안",
        str(bot.bitgak_signal(bars, 36)))
    chk(bot.bitgak_signal(bars, 37) is None, "돌파 12봉 지난 뒤(37)는 신호 없음",
        str(bot.bitgak_signal(bars, 37)))
    chk(bot.bitgak_signal(bars, 40) is None, "더 지나도 계속 없음", str(bot.bitgak_signal(bars, 40)))
    # 선 아래로 다시 내려가면(상태 소실) 진입하지 않는다
    back = [dict(b) for b in bars[:37]]
    back[36].update({"open": 20880.0, "high": 20890.0, "low": 20500.0, "close": 20520.0})
    chk(bot.bitgak_signal(back, 36) is None, "종가가 다시 선 아래면 LONG 아님", str(bot.bitgak_signal(back, 36)))
    # 숏 대칭
    mb = _bars(mirror=True)
    chk(bot.bitgak_signal(mb, 25) == "SHORT" and bot.bitgak_signal(mb, 36) == "SHORT",
        "상승 빗각 이탈 + 선 아래 유지 = SHORT", str(bot.bitgak_signal(mb, 25)))
    chk(bot.bitgak_signal(mb, 37) is None, "숏도 R=12 이후 만료", str(bot.bitgak_signal(mb, 37)))


# ─────────────────────────────────────────────────────────────── (d)
def _entry(bars, now, rules, levels=None, state_extra=None):
    """process_1h_dayswing 1회 — (state, 보낸 알림, 1H_ENTRY 기록)."""
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": 0.0, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    state.update(state_extra or {})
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
        p("get_past_daily_sr_levels", lambda d: (levels or ([], [])))
        p("h1_bottom_short_levels", lambda *a, **k: None)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, **k}))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, msgs, [l for l in logs if l["ev"] == "1H_ENTRY"]


def _entry_bars():
    """25번 봉이 빗각 돌파 봉이고 마지막 봉(25) 종가가 22:00 마감(23:00)이 되도록 시각 맞춤.

    실전 판정은 1H 봉 70개 이상을 요구하므로 앞에 단조 상승 50봉(피벗 없음)을 붙인다.
    """
    start = datetime(2026, 2, 27, 19, tzinfo=KST)
    pad = []
    for i in range(50):
        h = 20200.0 + i * 12.0
        pad.append({"dt": start + timedelta(hours=i), "open": h - 32.0, "high": h, "low": h - 40.0,
                    "close": h - 12.0, "volume": 100.0})
    return pad + _bars(_ROWS, n=26, start=start + timedelta(hours=50))


def test_priority():
    print("\n[(d) 4종 우선 — 빗각은 마지막]")
    bars = _entry_bars()
    now = datetime(2026, 3, 3, 0, 0, tzinfo=KST)      # 22시봉(22:00~23:00) 마감 뒤, 1H 창구 안
    chk(bars[-1]["dt"] == datetime(2026, 3, 2, 22, 0, tzinfo=KST), "마지막 봉 = 22시봉", str(bars[-1]["dt"]))

    # 같은 봉에서 daily_sr(3번째)과 빗각(5번째)이 동시에 서면 daily_sr 이 이긴다
    st, msgs, ent = _entry(bars, now, {"daily_sr", "bitgak"}, levels=([], [20690.0]))
    chk(st.get("active_1h_signal", {}).get("rule") == "daily_sr", "daily_sr 우선(빗각보다 먼저)",
        str(st.get("active_1h_signal")))
    chk(len(ent) == 1 and ent[0]["note"].startswith("rule=daily_sr"), "매매일지 note=rule=daily_sr", str(ent))

    # 앞 4종이 모두 꺼져 있으면 빗각이 진입한다
    st2, msgs2, ent2 = _entry(bars, now, {"bitgak"}, levels=([], [20690.0]))
    sig2 = st2.get("active_1h_signal") or {}
    chk(sig2.get("rule") == "bitgak" and sig2.get("dir") == "LONG", "4종 OFF → 빗각 롱 진입", str(sig2))
    chk(len(ent2) == 1 and ent2[0]["note"].startswith("rule=bitgak"), "매매일지 note=rule=bitgak", str(ent2))
    chk(bool(msgs2) and "빗각 돌파" in msgs2[0], "알림에 규칙 이름 표시", (msgs2[0][:80] if msgs2 else ""))

    # stub 으로 빗각을 항상 켜 두어도 앞 규칙(prevday_break)이 먼저면 그쪽이 채택된다
    def _always_long(*a, **k):
        return "LONG"

    saved = bot.bitgak_signal
    p = Patch()
    try:
        p("bitgak_signal", _always_long)
        st3, _, ent3 = _entry(bars, now, {"daily_sr", "bitgak"}, levels=([], [20690.0]))
        chk(st3.get("active_1h_signal", {}).get("rule") == "daily_sr", "빗각 신호가 있어도 daily_sr 먼저",
            str(st3.get("active_1h_signal")))
    finally:
        p.restore()
    chk(bot.bitgak_signal is saved, "패치 원복", "")


# ─────────────────────────────────────────────────────────────── (e)
def test_alert_text():
    print("\n[(e) 진입 알림 문구]")
    bars = _entry_bars()
    now = datetime(2026, 3, 3, 0, 0, tzinfo=KST)
    st, msgs, _ = _entry(bars, now, {"bitgak"}, levels=([], [20690.0]))
    msg = msgs[0] if msgs else ""
    chk("빗각 돌파" in msg, "기법명 표시", msg)
    chk("🎯 1차 목표: " in msg and "(+50pt)" in msg, "1차 목표 +50pt 표시", msg)
    chk("🎯 2차 목표: " in msg and "(+150pt)" in msg, "빗각 2차 목표 +150pt 표시", msg)
    chk("필요 여유폭" in msg, "필요 여유폭 안내", msg)
    chk("손절" not in msg and "본절" not in msg and "추적" not in msg, "손절·본절·추적 문구 없음", msg)
    chk("+90pt" not in msg and "+200pt" not in msg, "다른 규칙 목표(90/200)가 섞이지 않음", msg)

    st4 = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
           "basis_offset": 0.0, "manual_offset": True}
    m4 = bot.build_1h_entry_message("🟢 롱", "💎 추세일치(길게 추천)", 21000.0, 20945.0, 55.0, st4, rule="daily_sr")
    chk("🎯 2차 목표: 21,090 (+90pt)" in m4 and "+150pt" not in m4, "daily_sr 알림은 50/90 목표", m4)


# ─────────────────────────────────────────────────────────────── (f)
def _sig(rule="bitgak", direction="LONG", entry=21000.0, sl=20945.0, peak=None, session="2026-03-05"):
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


def test_bitgak_exit():
    print("\n[(f) 빗각 전용 청산 — 창구 이동 · 01:00 정리 없음]")
    # 창구 밖(01:30) +60pt: 손절선 고정 (4종은 +35에서 본절로 옮겼을 자리)
    st, msgs, _ = _track(_sig(), datetime(2026, 3, 6, 2, 30, tzinfo=KST), 21060.0)
    chk(abs(st["active_1h_signal"]["sl"] - 20945.0) < 1e-9, "02:30(01시봉 마감, 창구 밖) +60pt → 손절선 그대로",
        str(st.get("active_1h_signal")))
    chk(not any("01:00 마감 정리" in m for m in msgs), "02:30에 01:00 정리 알림 없음", str(msgs))
    chk(st["active_1h_signal"]["peak"] == 21060.0, "고점(peak)은 계속 추적", str(st["active_1h_signal"]["peak"]))

    # 23시 창구 +50pt: 본절(진입+5)
    st, msgs, _ = _track(_sig(), datetime(2026, 3, 6, 0, 0, 20, tzinfo=KST), 21050.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21005.0) < 1e-9, "23시봉 마감(00:00) +50pt → 본절 21005(진입+5)",
        str(st.get("active_1h_signal")))
    chk(any("본절 이동" in m and "+50pt" in m for m in msgs), "본절 알림에 +50pt 표시", str(msgs))

    # +49pt 는 아직 본절 아님
    st, _, _ = _track(_sig(), datetime(2026, 3, 6, 0, 0, 20, tzinfo=KST), 21049.0)
    chk(abs(st["active_1h_signal"]["sl"] - 20945.0) < 1e-9, "+49pt → 본절 아직", str(st.get("active_1h_signal")))

    # 00시 창구 +150pt: peak-70 추적
    st, msgs, _ = _track(_sig(), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 21150.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21080.0) < 1e-9, "00시봉 마감(01:00) +150pt → 추적 21080(고점-70)",
        str(st.get("active_1h_signal")))
    chk(any("추적 손절" in m for m in msgs), "추적 손절 알림", str(msgs))

    # +149pt 는 본절까지만
    st, _, _ = _track(_sig(), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 21149.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21005.0) < 1e-9, "+149pt → 본절 유지(추적 아직)",
        str(st.get("active_1h_signal")))

    # 01:00~07:59 미보호여도 정리하지 않고 유지 (오버나잇)
    st, msgs, _ = _track(_sig(), datetime(2026, 3, 6, 2, 0, tzinfo=KST), 21000.0)
    chk(st.get("active_1h_signal") is not None, "02:00 미보호 빗각 포지션 유지(01:00 정리 제외)",
        str(st.get("active_1h_signal")))
    chk(not any("01:00 마감 정리" in m for m in msgs), "정리 알림 없음", str(msgs))

    # 손절선에 닿으면 청산 (창구 밖에서도 손절 예약은 살아 있다)
    st, msgs, logs = _track(_sig(), datetime(2026, 3, 6, 3, 0, tzinfo=KST), 20940.0)
    chk(st.get("active_1h_signal") is None, "손절선 이탈 → 청산", str(st.get("active_1h_signal")))
    chk(any(l["ev"] == "1H_EXIT" for l in logs), "청산 기록", str(logs))

    # 숏 대칭: 00시 +160pt → 저점+70
    st, _, _ = _track(_sig(direction="SHORT", sl=21055.0), datetime(2026, 3, 5, 1, 0, 20, tzinfo=KST), 20840.0)
    chk(abs(st["active_1h_signal"]["sl"] - 20910.0) < 1e-9, "숏 +160pt → 20910(저점+70)",
        str(st.get("active_1h_signal")))

    # 백테스트 청산과 같은 보호선 계산(단일 소스)
    chk(bot.bitgak_protect_sl("LONG", 21000.0, 21060.0) == 21005.0, "+60 → 본절+5", str(bot.bitgak_protect_sl("LONG", 21000.0, 21060.0)))
    chk(bot.bitgak_protect_sl("LONG", 21000.0, 21180.0) == 21110.0, "+180 → 고점-70", str(bot.bitgak_protect_sl("LONG", 21000.0, 21180.0)))
    chk(bot.bitgak_protect_sl("SHORT", 21000.0, 20890.0) == 20995.0, "숏 +110 → 본절(진입-5)", str(bot.bitgak_protect_sl("SHORT", 21000.0, 20890.0)))
    chk(bot.bitgak_protect_sl("SHORT", 21000.0, 20820.0) == 20890.0, "숏 +180 → 저점+70", str(bot.bitgak_protect_sl("SHORT", 21000.0, 20820.0)))
    chk(bot.bitgak_protect_sl("LONG", 21000.0, 21040.0) is None, "+40 → 이동 없음", "")


# ─────────────────────────────────────────────────────────────── (g)
def test_four_rules_unchanged():
    print("\n[(g) daily_sr 청산 — ③안(+90∓70) · 01:00 정리]")
    st, msgs, _ = _track(_sig(rule="daily_sr"), datetime(2026, 3, 6, 1, 30, tzinfo=KST), 21040.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21005.0) < 1e-9, "daily_sr: +40pt → 본절 21005(변경 없음)",
        str(st.get("active_1h_signal")))
    st, _, _ = _track(_sig(rule="daily_sr"), datetime(2026, 3, 6, 1, 30, tzinfo=KST), 21095.0)
    chk(abs(st["active_1h_signal"]["sl"] - 21025.0) < 1e-9, "daily_sr: +95pt → 고점-70 추적(③안)", str(st.get("active_1h_signal")))
    st, msgs, logs = _track(_sig(rule="daily_sr"), datetime(2026, 3, 6, 2, 0, tzinfo=KST), 21000.0)
    chk(st.get("active_1h_signal") is None, "daily_sr: 02:00 미보호 → 01:00 정리로 종료", str(st.get("active_1h_signal")))
    chk(any("01:00 마감 정리" in m for m in msgs), "daily_sr 정리 알림 유지", str(msgs))
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("h1_at01_cleanup_due" in src and "close_unprotected_1h_at01" in src, "1H C안(01:00 정리) 코드 유지", "")


if __name__ == "__main__":
    test_defaults()
    test_no_repaint()
    test_r_limit()
    test_priority()
    test_alert_text()
    test_bitgak_exit()
    test_four_rules_unchanged()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    sys.exit(1 if FAIL else 0)
