#!/usr/bin/env python3
"""1H C안 실전 구현 검증 (네트워크·텔레그램 없이 실행).

C안 = ① 01:00 KST 1H 신규 진입 금지(00시봉 마감 판정 제외 → 창구 23:30~00:59)
      ② 01:00까지 본절·추적 보호에 닿지 못한 1H 포지션은 정리 알림 + 상태 정리(세션당 1회)

검증 항목
  (a) 01:00 신규 진입 차단 — 같은 봉이 23:30에는 진입, 01:00에는 진입 없음
  (b) 01:00 미보호 포지션 → "지금 청산하세요" 알림 + trade_log(1H_EXIT, 01시미보호청산) + 포지션 정리
  (c) 01:00 보호 포지션(본절·추적) → 청산하지 않고 유지
  (d) 중복 정리 없음 — 같은 세션 2회 알림 없음, 다음 날 소급 청산 없음, 옛 상태(session_date fallback)
  (f) 23:30 진입 → 23:31·23:45·23:59·00:30 체크에서 정리 없음 → 01:00에 정확히 1회
  (g) h1_at01_cleanup_due 시간대 경계(23:30~08:00)
  (h) 봇이 01:00~07:59 내내 꺼져 08:00 이후 복귀 → HTS 확인 경고 1회(소급 청산·기록 없음)

실행: python3 tests/test_h1_c_plan.py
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
    """bot 모듈 속성 임시 교체 (test_runtime_fixes.Patch 와 동일 방식)."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def _bars(last_dt, n=80):
    """last_dt 봉이 마지막이 되도록 1시간 간격 합성 봉(완만한 상승 · test_issue11 과 같은 모양)."""
    bars, px = [], 21000.0
    start = last_dt - timedelta(hours=n - 1)
    for i in range(n):
        dt = start + timedelta(hours=i)
        o, c = px, px + 5.0
        bars.append({"dt": dt, "open": o, "high": c + 5.0, "low": o - 5.0, "close": c, "volume": 100.0})
        px = c
    return bars


def _signal_bar(last_dt):
    """daily_sr 롱이 걸리는 봉 모양 — 01:00 정리(C안)는 daily_sr 에만 남아 있다(G1)."""
    bars = _bars(last_dt)
    last = bars[-1]
    last["low"] = last["open"] - 25.0
    last["close"] = last["open"] + 20.0      # 양봉 15pt 이상
    last["high"] = last["close"] + 2.0
    return bars


def _try_entry(now, last_dt):
    """(now, 마지막 봉 시각)으로 process_1h_dayswing 1회 실행 → (state, 1H_ENTRY 기록 목록)."""
    bars = _signal_bar(last_dt)
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": 40.0, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    logs, msgs = [], []
    p = Patch()
    try:
        p("H1_RULES", frozenset({"daily_sr"}))   # G1: 01:00 정리 대상은 daily_sr 만
        p("get_past_daily_sr_levels", lambda d: ([], [bars[-1]["open"]]))
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"] + 3.0)
        p("send_reliable", lambda m, s, reply_markup=None: (msgs.append(m), True)[1])
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 40.0)
        p("h1_bottom_short_levels", lambda *a, **k: None)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, "dir": d, "px": px, **k}))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, [l for l in logs if l["ev"] == "1H_ENTRY"]


# ─────────────────────────────────────────────────────────────── (a)
def test_a_no_entry_at_01():
    print("\n[(a) 01:00 신규 진입 차단]")
    night = datetime(2026, 3, 6, 0, 0, tzinfo=KST)          # 00시봉(00:00~01:00)
    st, ent = _try_entry(datetime(2026, 3, 6, 1, 0, 5, tzinfo=KST), night)
    chk(not ent and st.get("active_1h_signal") is None, "01:00: 00시봉(01:00 마감) 판정 진입 없음",
        f"{ent} {st.get('active_1h_signal')}")
    chk(st.get("last_1h_bar", "") == "", "01:00: 봉을 처리 완료로 기록하지 않음(창구 밖 그냥 통과)",
        str(st.get("last_1h_bar")))

    # 같은 봉 모양이 23:30(22시봉)에는 진입 → 차단은 '시각' 때문임을 대조로 확인
    st23, ent23 = _try_entry(datetime(2026, 3, 5, 23, 30, 5, tzinfo=KST),
                             datetime(2026, 3, 5, 22, 0, tzinfo=KST))
    chk(len(ent23) == 1 and st23.get("active_1h_signal") is not None,
        "23:30: 같은 봉 모양은 정상 진입(대조군)", str(ent23))
    chk((st23.get("active_1h_signal") or {}).get("session_date") == "2026-03-05",
        "진입 상태에 세션 키(session_date) 저장", str((st23.get("active_1h_signal") or {}).get("session_date")))

    # 23시봉(00:00 마감)은 창구 안 → 진입 유지 (01:00만 막는다)
    st00, ent00 = _try_entry(datetime(2026, 3, 5, 0, 0, 5, tzinfo=KST),
                             datetime(2026, 3, 4, 23, 0, tzinfo=KST))
    chk(len(ent00) == 1, "00:00: 23시봉 마감 판정은 여전히 진입(창구 23:30~00:59)", str(ent00))

    # 창구 경계 단위 검사
    cases = [((23, 29), False), ((23, 30), True), ((23, 59), True), ((0, 0), True),
             ((0, 59), True), ((1, 0), False), ((1, 1), False), ((1, 30), False), ((5, 0), False)]
    bad = [(f"{h:02d}:{m:02d}", bot.in_1h_entry_window(datetime(2026, 3, 6, h, m, 5, tzinfo=KST)))
           for (h, m), want in cases
           if bot.in_1h_entry_window(datetime(2026, 3, 6, h, m, 5, tzinfo=KST)) != want]
    chk(not bad, "창구 경계 23:30~00:59 (01:00·01:xx 차단)", str(bad))
    chk(bot.H1_ENTRY_WINDOW == (2330, 59) and bot.h1_window_text() == "23:30~00:59",
        f"창구 상수·표기 = 23:30~00:59 ({bot.H1_ENTRY_WINDOW} / {bot.h1_window_text()})")


# ─────────────────────────────────────────────────────────────── (b)·(c)
def _sig(direction="LONG", entry=21000.0, sl=20950.0, peak=None, be=False, session="2026-03-05"):
    return {"signal_id": "1", "dir": direction, "entry": entry, "sl": sl, "last_notified_sl": sl,
            "peak": entry if peak is None else peak, "be_notified": be, "source": "oanda",
            "is_switch": False, "last_chk": 0.0, "rule": "daily_sr", "session_date": session}


def _bar_at_close(now, cur):
    """직전 마감 1H 봉의 마지막 1분봉(고저=cur) — '그 봉에서 cur 까지 갔다'를 재현(봉 마감 때 손절선 이동)."""
    return {"dt": bot.h1_closed_bar_start(now) + timedelta(minutes=59), "open": cur, "high": cur, "low": cur, "close": cur}


def _track(sig, now, cur, state=None):
    """보유 1H 포지션 추적 1회 — (state, 보낸 알림, 매매일지 기록). state 를 넘기면 이어 쓴다."""
    if state is None:
        state = {"active_signal": None, "active_1h_signal": dict(sig), "basis_offset": 40.0, "manual_offset": True,
                 "last_1h_trade_date": sig.get("session_date", ""), "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    msgs, logs = [], []
    p = Patch()
    try:
        p("_live_price_and_bars", lambda since: (cur, [_bar_at_close(now, cur)]))
        p("send_reliable", lambda m, s, reply_markup=None: (msgs.append(m), True)[1])
        p("save_bot_state", lambda s: None)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, "dir": d, "px": px, **k}))
        bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return state, msgs, logs


def test_b_unprotected_cleanup():
    print("\n[(b) 01:00 미보호 포지션 정리 알림 + 기록]")
    now = datetime(2026, 3, 6, 1, 0, 20, tzinfo=KST)
    st, msgs, logs = _track(_sig(), now, 21030.0)          # +30pt(본절 +35 미도달)
    hits = [m for m in msgs if "01:00 마감 정리" in m]
    chk(len(hits) == 1, "정리 알림 1건 발송", str(msgs))
    m = hits[0] if hits else ""
    chk("지금 청산하세요" in m and "본절/추적 미도달" in m, "문구: 본절/추적 미도달 → 지금 청산하세요", m)
    chk("진입가" in m and "현재가" in m and "예상 손익" in m, "문구: 진입가·현재가·예상 손익 포함", m)
    chk("+30pt" in m and "+797,300원" in m, "예상 손익 pt·원화 표기(+30pt = 804,000원 - 수수료 6,700원)", m)
    chk("이유" in m, "문구: 이유(01:00까지 보호 없음) 포함", m)
    ex = [l for l in logs if l["ev"] == "1H_EXIT"]
    chk(len(ex) == 1, "trade_log 1H_EXIT 1건", str(logs))
    chk(ex and ex[0]["note"].startswith("01시미보호청산"), f"reason = 01시미보호청산 ({ex[0]['note'] if ex else ''})")
    chk(ex and ex[0]["px"] == 21030.0 and ex[0]["pnl_pts"] == 30.0, "기록 가격·손익 = 현재가 기준", str(ex))
    chk(st.get("active_1h_signal") is None, "pos_1h(active_1h_signal) 정리", str(st.get("active_1h_signal")))
    chk(st.get("last_1h_at01_close_date") == "2026-03-05", "정리 세션 기록", str(st.get("last_1h_at01_close_date")))

    # 숏 미보호(+10pt)도 같은 방식으로 정리
    st_s, msgs_s, logs_s = _track(_sig("SHORT", 21000.0, 21050.0), now, 20990.0)
    chk(any("01:00 마감 정리" in x for x in msgs_s) and st_s.get("active_1h_signal") is None,
        "숏 미보호 포지션도 정리", str(msgs_s))
    ex_s = [l for l in logs_s if l["ev"] == "1H_EXIT"]
    chk(ex_s and ex_s[0]["pnl_pts"] == 10.0, f"숏 손익 +10pt ({(ex_s or [{}])[0].get('pnl_pts')})", str(ex_s))

    # 손절선을 이미 맞았으면 정리 알림 대신 기존 손절 청산 알림
    st_h, msgs_h, logs_h = _track(_sig(), now, 20940.0)
    chk(any("🔔 청산 · 1시간봉" in x for x in msgs_h) and not any("01:00 마감 정리" in x for x in msgs_h),
        "손절 먼저 맞은 경우 = 기존 손절 청산 알림(정리 알림 아님)", str(msgs_h))


def test_c_protected_kept():
    print("\n[(c) 01:00 보호 포지션(본절·추적) 유지]")
    now = datetime(2026, 3, 6, 1, 0, 20, tzinfo=KST)
    # 본절 이동 완료 (진입 21000 → 손절 21005)
    st, msgs, logs = _track(_sig(sl=21005.0, be=True), now, 21030.0)
    chk(not any("01:00 마감 정리" in x for x in msgs), "본절 포지션: 정리 알림 없음", str(msgs))
    chk(st.get("active_1h_signal") is not None, "본절 포지션: 유지", str(st.get("active_1h_signal")))
    chk(not [l for l in logs if l["ev"] == "1H_EXIT"], "본절 포지션: 청산 기록 없음", str(logs))
    # 추적 이동 완료 (고점 21100 → 손절 21065)
    st2, msgs2, logs2 = _track(_sig(sl=21065.0, peak=21100.0, be=True), now, 21070.0)
    chk(not any("01:00 마감 정리" in x for x in msgs2) and st2.get("active_1h_signal") is not None,
        "추적 포지션: 정리 알림 없음·유지", f"{msgs2} {st2.get('active_1h_signal')}")
    chk(bot.h1_is_protected(_sig(sl=21005.0)) and bot.h1_is_protected(_sig(sl=21065.0, peak=21100.0)),
        "h1_is_protected: 본절·추적 = 보호")
    chk(not bot.h1_is_protected(_sig()), "h1_is_protected: 원 손절 = 미보호")

    # 01:00 이전(00:59)에는 미보호여도 정리하지 않는다
    st3, msgs3, logs3 = _track(_sig(), datetime(2026, 3, 6, 0, 59, 20, tzinfo=KST), 21030.0)
    chk(not any("01:00 마감 정리" in x for x in msgs3) and st3.get("active_1h_signal") is not None,
        "00:59: 미보호여도 정리 전(유지)", str(msgs3))


# ─────────────────────────────────────────────────────────────── (d)
def test_d_no_duplicate():
    print("\n[(d) 중복 정리 없음]")
    now = datetime(2026, 3, 6, 1, 0, 20, tzinfo=KST)
    st, msgs, logs = _track(_sig(), now, 21030.0)
    # 같은 세션에서 상태가 되살아나도(수동 복구·재시작) 두 번째 알림 없음
    st["active_1h_signal"] = _sig()
    st2, msgs2, logs2 = _track(st["active_1h_signal"], now + timedelta(minutes=10), 21030.0, state=st)
    chk(not any("01:00 마감 정리" in x for x in msgs2), "같은 세션 두 번째 정리 알림 없음", str(msgs2))

    # 봇이 01:00을 넘겨 08:00 이후에 돌아오면 과거 포지션 소급 청산 없음
    chk(not bot.h1_at01_cleanup_due(datetime(2026, 3, 6, 8, 0, 5, tzinfo=KST), _sig(), {}),
        "다음 세션(08:00 이후): 미보호라도 소급 청산 없음")
    # 옛 상태 파일(포지션에 session_date 없음): state["last_1h_trade_date"]로 세션을 채워 정리한다.
    # 그날 밤 진입이면 날짜가 같으므로 실제 상태에서도 정상 정리가 맞다(코드 = 설명 일치).
    chk(bot.h1_at01_cleanup_due(now, _sig(session=""), {"last_1h_trade_date": "2026-03-05"}) is True,
        "옛 상태(session_date 없음 + last_1h_trade_date 있음): 세션을 채워 정리")
    chk(not bot.h1_at01_cleanup_due(now, _sig(session=""), {}),
        "옛 상태(둘 다 비어 있음): 세션을 알 수 없어 스킵")
    # 위 fallback 이 실제 추적 경로에서도 같은 결과인지(가격·기록·세션 키까지)
    _old_state = {"active_signal": None, "active_1h_signal": _sig(session=""), "basis_offset": 40.0,
                  "manual_offset": True, "last_1h_trade_date": "2026-03-05",
                  "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    st_o, msgs_o, logs_o = _track(_old_state["active_1h_signal"], now, 21030.0, state=_old_state)
    chk(any("01:00 마감 정리" in x for x in msgs_o) and st_o.get("active_1h_signal") is None,
        "옛 상태 실전 경로: 정리 알림·포지션 정리", str(msgs_o))
    chk(st_o.get("last_1h_at01_close_date") == "2026-03-05",
        "옛 상태 실전 경로: 정리 세션은 last_1h_trade_date로 기록", str(st_o.get("last_1h_at01_close_date")))

    # 다음 날 같은 시각: 어제 포지션(이미 지난 세션)은 대상 아님
    chk(not bot.h1_at01_cleanup_due(datetime(2026, 3, 7, 1, 0, 20, tzinfo=KST), _sig(), {}),
        "다음 날 01:00: 전날 세션 포지션은 대상 아님")

    # 새 세션의 새 포지션은 정상적으로 정리(가드가 과하게 막지 않는지)
    st4, msgs4, logs4 = _track(_sig(session="2026-03-06"), datetime(2026, 3, 7, 1, 0, 20, tzinfo=KST), 20990.0)
    chk(any("01:00 마감 정리" in x for x in msgs4), "새 세션 포지션은 정상 정리", str(msgs4))


def test_f_2330_entry_kept_until_01():
    print("\n[(f) 23:30 진입 → 01:00까지 정리 없음 → 01:00에 1회]")
    # 실제 진입 경로로 23:30 포지션을 만든다(진입 상태·세션 키까지 실전과 동일)
    st, ent = _try_entry(datetime(2026, 3, 5, 23, 30, 5, tzinfo=KST),
                         datetime(2026, 3, 5, 22, 0, tzinfo=KST))
    sig0 = st.get("active_1h_signal") or {}
    chk(len(ent) == 1 and sig0 and sig0.get("session_date") == "2026-03-05",
        "23:30 진입 성공(전제) · 세션 키 2026-03-05", f"{ent} {sig0}")
    entry = float(sig0["entry"])
    cur = entry + 3.0        # +3pt — 본절(+35pt) 미도달 = 미보호

    # 23:31·23:45·23:59·00:30: 어떤 알림도 없고 포지션·기록 그대로 (23:30~23:59 조기 정리 버그 회귀)
    for label, now in (
        ("23:31", datetime(2026, 3, 5, 23, 31, 5, tzinfo=KST)),
        ("23:45", datetime(2026, 3, 5, 23, 45, 10, tzinfo=KST)),
        ("23:59", datetime(2026, 3, 5, 23, 59, 30, tzinfo=KST)),
        ("00:30", datetime(2026, 3, 6, 0, 30, 0, tzinfo=KST)),
    ):
        st, msgs, logs = _track(st["active_1h_signal"], now, cur, state=st)
        chk(not msgs and st.get("active_1h_signal") is not None
            and not [l for l in logs if l["ev"] == "1H_EXIT"],
            f"{label}: 알림 0건·포지션 유지·청산 기록 없음", f"{msgs} {logs}")
        chk(st.get("last_1h_at01_close_date", "") == "", f"{label}: 정리 세션 기록 없음",
            str(st.get("last_1h_at01_close_date")))

    # 01:00: 정확히 1회 정리 알림 + 1H_EXIT 기록
    st, msgs, logs = _track(st["active_1h_signal"], datetime(2026, 3, 6, 1, 0, 20, tzinfo=KST), cur, state=st)
    hits = [m for m in msgs if "01:00 마감 정리" in m]
    chk(len(hits) == 1, "01:00: 정리 알림 정확히 1건", str(msgs))
    ex = [l for l in logs if l["ev"] == "1H_EXIT"]
    chk(len(ex) == 1 and ex[0]["note"].startswith("01시미보호청산"),
        f"01:00: 1H_EXIT/01시미보호청산 1건 ({ex[0]['note'] if ex else ''})")
    chk(ex and ex[0]["pnl_pts"] == 3.0, "01:00: 기록 손익 +3pt(현재가 기준)", str(ex))
    chk(st.get("active_1h_signal") is None and st.get("last_1h_at01_close_date") == "2026-03-05",
        "01:00: 포지션 정리·세션 기록", f"{st.get('active_1h_signal')} {st.get('last_1h_at01_close_date')}")


def test_g_cleanup_due_bounds():
    print("\n[(g) h1_at01_cleanup_due 시간대 경계]")
    sig = _sig(session="2026-03-05")
    cases = [
        ("23:30", datetime(2026, 3, 5, 23, 30, tzinfo=KST), False),
        ("23:45", datetime(2026, 3, 5, 23, 45, tzinfo=KST), False),
        ("23:59", datetime(2026, 3, 5, 23, 59, tzinfo=KST), False),
        ("00:00", datetime(2026, 3, 6, 0, 0, tzinfo=KST), False),
        ("00:59", datetime(2026, 3, 6, 0, 59, tzinfo=KST), False),
        ("01:00", datetime(2026, 3, 6, 1, 0, tzinfo=KST), True),
        ("07:59", datetime(2026, 3, 6, 7, 59, tzinfo=KST), True),
        ("08:00", datetime(2026, 3, 6, 8, 0, tzinfo=KST), False),
    ]
    bad = [(label, bot.h1_at01_cleanup_due(now, sig, {}))
           for label, now, want in cases if bot.h1_at01_cleanup_due(now, sig, {}) != want]
    chk(not bad, "경계 23:30~00:59 False · 01:00~07:59 True · 08:00 False", str(bad))
    chk(bot.h1_at01_cleanup_due(datetime(2026, 3, 6, 3, 0, tzinfo=KST), _sig(session="2026-03-05"), {}) is True,
        "새벽 03:00(늦은 복구): 정리는 그대로 발동(기존 동작 유지)")
    chk(not bot.h1_at01_cleanup_due(datetime(2026, 3, 6, 3, 0, tzinfo=KST), sig, {"last_1h_at01_close_date": "2026-03-05"}),
        "이미 정리한 세션: 03:00에도 재정리 없음")


def test_h_missed_at01_warn():
    print("\n[(h) 08:00 이후 복귀 시 01:00 정리 누락 경고 1회]")
    sig = _sig(session="2026-03-05")

    def _st(s=sig):
        return {"active_signal": None, "active_1h_signal": dict(s), "basis_offset": 40.0,
                "manual_offset": True, "last_1h_trade_date": "2026-03-05",
                "weekly_pnl": 0.0, "weekly_pnl_week": ""}

    now08 = datetime(2026, 3, 6, 8, 0, 20, tzinfo=KST)
    st = _st()
    st, msgs, logs = _track(st["active_1h_signal"], now08, 21030.0, state=st)
    hits = [m for m in msgs if "01:00 정리 누락" in m]
    chk(len(hits) == 1, "08:00 복귀: 경고 1건", str(msgs))
    m = hits[0] if hits else ""
    chk("미보호 1H 포지션이 남아 있습니다" in m and "HTS 포지션을 확인해 주세요" in m,
        "문구: HTS 포지션 확인 요청", m)
    chk("진입가" in m and "손절선" in m and "2026-03-05" in m, "문구: 진입가·손절선·세션 포함", m)
    chk(not [l for l in logs if l["ev"] == "1H_EXIT"], "소급 청산 기록 없음", str(logs))
    chk(st.get("active_1h_signal") is not None, "포지션 추적 유지", str(st.get("active_1h_signal")))
    chk(st.get("last_1h_missed_at01_warn_date") == "2026-03-05", "세션당 1회 기록",
        str(st.get("last_1h_missed_at01_warn_date")))

    # 같은 세션 재체크(08:05) → 추가 경고 없음
    st, msgs2, logs2 = _track(st["active_1h_signal"], datetime(2026, 3, 6, 8, 5, tzinfo=KST), 21030.0, state=st)
    chk(not [x for x in msgs2 if "01:00 정리 누락" in x], "같은 세션 두 번째 경고 없음", str(msgs2))

    # 보호된 포지션(본절 도달) → 경고 대상 아님
    st_p = _st(_sig(sl=21005.0, be=True, session="2026-03-05"))
    st_p, msgs_p, logs_p = _track(st_p["active_1h_signal"], now08, 21030.0, state=st_p)
    chk(not [x for x in msgs_p if "01:00 정리 누락" in x], "본절 도달 포지션: 경고 없음", str(msgs_p))
    chk("last_1h_missed_at01_warn_date" not in st_p, "본절 도달 포지션: 경고 기록도 없음", str(st_p.keys()))

    # 정리 창구 안(07:59) 복귀는 경고가 아니라 기존 정리 알림
    st_c = _st()
    st_c, msgs_c, logs_c = _track(st_c["active_1h_signal"], datetime(2026, 3, 6, 7, 59, tzinfo=KST), 21030.0, state=st_c)
    chk(any("01:00 마감 정리" in x for x in msgs_c) and not [x for x in msgs_c if "01:00 정리 누락" in x],
        "07:59 복귀: 경고 대신 정리 알림", str(msgs_c))

    # 이미 정리한 세션의 옛 포지션이 되살아나도 경고 없음
    chk(not bot.h1_missed_at01_warn_due(now08, sig, {"last_1h_at01_close_date": "2026-03-05",
                                                    "last_1h_trade_date": "2026-03-05"}),
        "이미 정리한 세션: 경고 없음")


def test_e_others_untouched():
    print("\n[(e) 다른 청산 로직 불변 확인]")
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("22:30" in src and "last_2230_brief_date" in src, "22:30 낮장 예약 로직 유지")
    import nasdaq_swing_long as swl  # noqa: E402  1D 스윙·1W 장기 신호 모듈
    chk(callable(getattr(swl, "evaluate_swing_signal", None)), "1D 스윙 신호 모듈 유지")
    chk(callable(getattr(swl, "evaluate_long_signal", None)), "1W 장기 신호 모듈 유지")
    chk(bot._sess_date_str(datetime(2026, 3, 6, 5, 0, tzinfo=KST)) == "2026-03-05",
        "손익 세션 집계는 06:00 경계 그대로")
    chk("swing_notified_date" in src and "process_1h_dayswing" in src, "스윙 알림 진입점 유지")


if __name__ == "__main__":
    test_a_no_entry_at_01()
    test_b_unprotected_cleanup()
    test_c_protected_kept()
    test_d_no_duplicate()
    test_f_2330_entry_kept_until_01()
    test_g_cleanup_due_bounds()
    test_h_missed_at01_warn()
    test_e_others_untouched()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    sys.exit(1 if FAIL else 0)
