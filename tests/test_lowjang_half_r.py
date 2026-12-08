#!/usr/bin/env python3
"""22:30 낮장(1H EMA60) 목표 1.5R → 0.5R 검증 — 네트워크·텔레그램 없이 실행.

15년 검증(2026-12-07): 같은 진입에서 목표만 1.5R → 0.5R 로 줄이면
순손익 +1,548만 → +6,519만, MDD -3,911만 → -1,200만, 승률 43.2% → 68.9%.
손절폭(sl_d)·진입가 규칙은 그대로다 — 목표 거리만 0.5×sl_d.

  python3 tests/test_lowjang_half_r.py
"""
import os
import re
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402
import nasdaq_swing_long as swl  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def chk(cond, name, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + ("" if cond else "  " + str(detail)))


def synth_1h_bars(n=110, end=None):
    """22:30 브리핑용 합성 1H 봉 (완만한 상승 추세 — 낮장 지정가가 현재가와 가깝게)."""
    end = end or datetime(2026, 12, 3, 21, 0, tzinfo=KST)
    bars, price = [], 27_000.0
    for i in range(n):
        dt = end - timedelta(hours=n - 1 - i)
        drift = 0.5 if i % 3 != 2 else -0.2
        o, c = price, price + drift
        bars.append({"dt": dt, "open": o, "high": max(o, c) + 4.0, "low": min(o, c) - 4.0,
                     "close": c, "volume": 1000.0 + i})
        price = c
    return bars


def run_brief():
    """22:30 브리핑 1회 실행 → (발송 메시지, 실행 후 상태)."""
    sent = []
    state = {"active_signal": None, "active_1h_signal": None, "basis_offset": 0.0, "manual_offset": True,
             "last_1h_trade_date": "", "last_1h_bar": "", "last_2230_brief_date": ""}
    saved = {}
    for name, val in (("fetch_1h_bars", lambda prefer_source=None: (synth_1h_bars(), "oanda")),
                      ("get_macro_status", lambda n: (False, "", False)),
                      ("send_reliable", lambda m, s=None, reply_markup=None: (sent.append(m), True)[1]),
                      ("save_bot_state", lambda s: None),
                      ("fetch_latest_price", lambda prefer_source=None: 27_050.0),
                      ("_tv_fetch_timed", lambda tf, n, sym: ([], None))):
        saved[name] = getattr(bot, name)
        setattr(bot, name, val)
    orig_yahoo = swl.fetch_yahoo_bars
    swl.fetch_yahoo_bars = lambda i, r: []      # 스윙·장기 라인 없음 (네트워크 차단)
    try:
        bot.process_1h_dayswing(datetime(2026, 12, 3, 22, 35, tzinfo=KST), state)
    finally:
        for k, v in saved.items():
            setattr(bot, k, v)
        swl.fetch_yahoo_bars = orig_yahoo
    brief = [m for m in sent if "22:30" in m]
    return (brief[0] if brief else ""), state


def main() -> int:
    brief, state = run_brief()
    print(brief)
    chk(bool(brief), "22:30 브리핑 발송")
    if not brief:
        print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
        return 1

    # 2026-12-08 문구 개편: '▶ X 오면 매수/매도 체결', '🎯 익절 X (+Npt) · ✖ 손절 Y (-Npt, 약 …원)'
    m_lim = re.search(r"▶ ([\d,]+) 오면 (?:매수|매도) 체결", brief)
    m_sl = re.search(r"손절 ([\d,]+) \(-(?P<sl>\d+)pt", brief)
    m_tp = re.search(r"익절 ([\d,]+) \(\+(?P<tp>\d+)pt\)", brief)
    chk(bool(m_lim and m_sl and m_tp), "낮장 지정가·손절·목표 줄 파싱", brief)
    if m_lim and m_sl and m_tp:
        sl_pt, tp_pt = int(m_sl.group("sl")), int(m_tp.group("tp"))
        chk(abs(tp_pt - sl_pt / 2) <= 1, f"목표 = 0.5R (손절 {sl_pt}pt → 목표 {tp_pt}pt, 1.5R이면 {sl_pt * 1.5:.0f}pt)")
        chk(tp_pt < sl_pt, "목표 거리 < 손절 거리(1.5R이면 반대)", f"{tp_pt} vs {sl_pt}")
        limit = int(m_lim.group(1).replace(",", ""))
        tp_px = int(m_tp.group(1).replace(",", ""))
        sl_px = int(m_sl.group(1).replace(",", ""))
        chk(abs((tp_px - limit) - tp_pt) <= 1, "목표가 = 지정가 + 0.5×sl_d(가격·pt 일치)", f"{limit}/{tp_px}")
        chk(abs((limit - sl_px) - sl_pt) <= 1, "손절가 = 지정가 − sl_d", f"{limit}/{sl_px}")

    # 저녁 8시 낮장 결과 판정용으로 저장되는 watch 도 같은 0.5R 이어야 한다
    lw = state.get("low_watch")
    if lw:
        chk(abs(abs(float(lw["tp"]) - float(lw["limit"])) - abs(float(lw["limit"]) - float(lw["sl"])) / 2) <= 1.5,
            "low_watch 목표도 0.5R", lw)
        chk(m_sl is not None and abs(abs(float(lw["sl"]) - float(lw["limit"])) - int(m_sl.group("sl"))) <= 1,
            "low_watch 손절폭 = 브리핑 표기", lw)
    else:
        print("  (낮장 자리 없음 — 합성 봉 조건 확인 필요)")

    # 소스: 낮장 목표에 1.5배가 남아 있지 않다(다른 규칙의 1.5는 무관)
    src = open(os.path.join(ROOT, "nasdaq_smart_signal.py"), encoding="utf-8").read()
    chk("day_tp = (e60a + 0.5 * sl_d) if want_dir == 1 else (e60a - 0.5 * sl_d)" in src,
        "day_tp = 0.5 * sl_d (LONG/SHORT)")
    chk("1.5 * sl_d" not in src, "낮장 목표 1.5 * sl_d 제거")
    chk("(+{0.5 * sl_d:.0f}pt)" in src, "알림 문구도 0.5배로 일치")

    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
