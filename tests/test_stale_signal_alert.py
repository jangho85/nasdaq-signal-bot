#!/usr/bin/env python3
"""23:30 '묵은 신호' 폐기 1줄 알림 검증 — 네트워크·텔레그램 없이 실행.

배경(2026-12-07 15년 감사): 22시봉 신호 후보 1,648건 중 847건(51.4%)이 23:30 가격 이탈로 폐기된다
(2026년 70%). 폐기 자체는 옳다(그 가격에 잡으면 15년 -6,681만·MDD 1.9배).
문제는 봇이 콘솔에만 찍고 알림을 보내지 않아 '신호 없음'과 '신호 폐기'를 구분할 수 없다는 것 —
22:30 브리핑은 "23:30 진입 알림"을 약속한다. 폐기 시 1줄만 알린다(봉당 1회).

  python3 tests/test_stale_signal_alert.py
"""
import os
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else "  " + str(detail)))


def B(dt, o, h, l, c):
    return {"dt": dt, "open": o, "high": h, "low": l, "close": c, "volume": 100.0}


def down_bars(last_dt, n=120):
    """완만한 하락 1H 봉(EMA20<EMA60) — 돌파는 마지막 봉에서만."""
    bars, p = [], 21200.0
    start = last_dt - timedelta(hours=n - 1)
    for i in range(n):
        bars.append(B(start + timedelta(hours=i), p, p + 5.0, p - 5.0, p - 2.0))
        p -= 2.0
    return bars


class Patch:
    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def run_entry(price_fn, bars, state=None, now=None):
    """23:30 진입 판정 1회 — (상태, 발송 메시지)."""
    state = state or {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "",
                      "last_1h_bar": "", "basis_offset": 0.0, "manual_offset": True}
    msgs = []
    p = Patch()
    try:
        p("H1_RULES", frozenset({"donchian_55"}))
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", price_fn)
        p("send_reliable", lambda m, s, reply_markup=None: (msgs.append(m), True)[1])
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 0.0)
        p("h1_bottom_short_levels", lambda *a, **k: None)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda *a, **k: None)
        bot.process_1h_dayswing(now or (bars[-1]["dt"] + timedelta(minutes=90)), state)
    finally:
        p.restore()
    return state, msgs


def main() -> int:
    last_dt = datetime(2026, 3, 5, 22, 0, tzinfo=KST)      # 22시봉 (23:30 판정 대상)
    bars = down_bars(last_dt)
    hh = max(b["high"] for b in bars[-56:-1])
    bars[-1].update({"high": hh + 15.0, "close": hh + 12.0, "low": min(bars[-1]["low"], hh - 5.0)})
    chk(bot.donchian55_signal(bars) == "LONG", "전제: 22시봉이 55봉 고가 돌파(LONG 신호)", bot.donchian55_signal(bars))
    close = float(bars[-1]["close"])

    # (a) 문구 — 방향·이탈폭·임계값
    m_long = bot.build_1h_stale_skip_message("LONG", last_dt, close, close + 40.0, 20.0,
                                             {"basis_offset": 0.0})
    print(m_long)
    chk("23:30 진입 폐기" in m_long and "묵은 신호" in m_long, "제목에 폐기·묵은 신호")
    chk("정방향(추격)" in m_long, "신호 방향으로 벌어지면 '정방향(추격)'", m_long)
    chk("+40pt" in m_long, "이탈폭 표시(+40pt)", m_long)
    chk("22:00봉" in m_long and "15pt" in m_long, "기준 봉 시각·임계값(15pt)", m_long)
    m_short = bot.build_1h_stale_skip_message("SHORT", last_dt, close, close + 40.0, 20.0,
                                              {"basis_offset": 0.0})
    chk("역방향(실패)" in m_short, "숏 신호가 위로 벌어지면 '역방향(실패)'", m_short)
    m_big = bot.build_1h_stale_skip_message("LONG", last_dt, close, close + 40.0, 200.0,
                                            {"basis_offset": 0.0})
    chk("60pt" in m_big, "ATR 이 크면 0.3×ATR(60pt) 임계값 사용", m_big)

    # (b) 정상 가격이면 폐기하지 않고 진입(대조군)
    st_ok, msgs_ok = run_entry(lambda prefer_source=None: close, bars)
    chk(not any("묵은 신호" in m for m in msgs_ok), "가격이 붙어 있으면 폐기 알림 없음", msgs_ok[:1])
    chk((st_ok.get("active_1h_signal") or {}).get("rule") == "donchian_55", "대조군: 진입 기록",
        st_ok.get("active_1h_signal"))

    # (c) 40pt 벗어나면 폐기 + 1줄 알림, 진입 없음
    st, msgs = run_entry(lambda prefer_source=None: close + 40.0, bars)
    stale = [m for m in msgs if "묵은 신호" in m]
    chk(len(stale) == 1, "이탈 → 폐기 알림 1건", msgs)
    chk(not st.get("active_1h_signal"), "이탈 → 진입 없음", st.get("active_1h_signal"))
    chk(st.get("last_1h_bar") == bars[-1]["dt"].isoformat(), "폐기 봉 소비(재판정 없음)")
    chk(st.get("last_1h_stale_bar") == bars[-1]["dt"].isoformat(), "폐기 봉 기록(중복 방지)")
    chk(stale and "+40pt" in stale[0] and "정방향" in stale[0], "알림에 이탈폭·방향", stale)

    # (d) 같은 봉으로 다시 돌아도 두 번 보내지 않는다
    st2, msgs2 = run_entry(lambda prefer_source=None: close + 40.0, bars, state=st)
    chk(not [m for m in msgs2 if "묵은 신호" in m], "같은 봉 재실행 → 추가 알림 없음", msgs2)

    # (e) 임계값 경계: 14pt 는 폐기하지 않는다(15pt/0.3ATR 미만)
    st3, msgs3 = run_entry(lambda prefer_source=None: close + 14.0, bars)
    chk(not [m for m in msgs3 if "묵은 신호" in m], "14pt 이탈은 폐기 아님", msgs3)

    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
