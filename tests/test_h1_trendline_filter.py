#!/usr/bin/env python3
"""1H 빗각(추세선) 역추세 차단 필터 검증 (네트워크·텔레그램 없이 실행).

2026-12-05 사용자 선택 2번: 현행 1H 4종 + '빗각 역추세 차단' — 마감 완료 1H 봉의 스윙 피벗(4/4)으로
그린 빗각과 반대로 가는 daily_sr 신호만 버린다.

검증 항목
  (a) 헬퍼: 스윙 피벗(4/4) 확정 · 상승 빗각 아래 / 하락 빗각 위 판정 · 방향별 차단 짝
  (b) 실전: 상승 빗각 아래 daily_sr 롱 차단(로그·진입 없음) / 같은 피벗에서 빗각 위 종가는 통과
  (c) 실전: 하락 빗각 위 daily_sr 숏 차단 / 빗각 아래 종가는 통과
  (d) 빗각이 없으면 차단하지 않는다(과차단 방지)
  (e) 무리페인팅 없음: 미래 봉을 붙여도 과거 i 시점의 확정 피벗·차단 판정 불변
  (f) 백테스트 하네스(tests/backtest_h1_rules.py)도 같은 필터를 쓴다 + 끄면 차단 전 4종 그대로,
      필터는 daily_sr 만 건드리고 prevday_break·ema20_pullback·larry 는 그대로

실행: python3 tests/test_h1_trendline_filter.py
"""
import io
import os
import sys
from contextlib import redirect_stdout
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


# ─────────────────────────────────────────────────────────── 봉 생성기
# 제어점을 시간 순으로 선형 보간해 1H 봉을 만든다(시가=종가=보간값, 고·저 = ±1pt).
# 고·저가 종가 경로를 그대로 따라가므로 '제어점 = 스윙 피벗'이 되고, 마지막 4봉은
# 피벗으로 확정될 수 없다(오른쪽 4봉 필요) → 마지막 봉 모양을 자유롭게 정할 수 있다.
def _mk_bars(control, pad=60, half_range=1.0, end=(2026, 3, 5, 22, 0)):
    pts = sorted((i + pad, p) for i, p in control)
    n = pts[-1][0] + 1
    close = [float(pts[0][1])] * pad
    for i in range(pad, n):
        for (i0, p0), (i1, p1) in zip(pts, pts[1:]):
            if i0 <= i <= i1:
                close.append(p0 + (p1 - p0) * (i - i0) / (i1 - i0))
                break
    last_dt = datetime(*end, tzinfo=KST)
    return [{"dt": last_dt - timedelta(hours=len(close) - 1 - i), "open": c,
             "high": c + half_range, "low": c - half_range, "close": c, "volume": 100.0}
            for i, c in enumerate(close)]


# 상승 빗각(오름 저점 20899 → 20979) 뒤 마지막 4봉이 급락 — 새 저점 피벗은 아직 미확정
UP_CTRL = [(0, 21050), (7, 21150), (16, 20900), (25, 21200), (34, 20980),
           (40, 21200), (41, 21050), (42, 20950), (43, 20850), (44, 20820)]
# 하락 빗각(내림 고점 21401 → 21201) 뒤 마지막 4봉이 반등
DN_CTRL = [(0, 21100), (7, 21400), (16, 21200), (25, 21300), (30, 21200), (34, 21400),
           (35, 21100), (36, 21000), (37, 20900), (38, 20850), (39, 20800),
           (40, 21200), (41, 21050), (42, 21090), (43, 21120), (44, 21160)]


def _up_bars(last):
    bars = _mk_bars(UP_CTRL)
    bars[-1].update(last)
    return bars


def _dn_bars(last):
    bars = _mk_bars(DN_CTRL)
    bars[-1].update(last)
    return bars


# ─────────────────────────────────────────────────────────── (a)
def test_helper():
    print("\n[(a) 빗각 헬퍼 — 피벗 4/4 · 상승/하락 빗각 판정]")
    bars = _up_bars({"open": 20790.0, "high": 20815.0, "low": 20785.0, "close": 20810.0})
    i = len(bars) - 1
    lo = bot._swing_pivots(bars, i, "low")
    hi = bot._swing_pivots(bars, i, "high")
    chk([p for p, _ in lo] == [i - 28, i - 10], "상승 빗각 저점 피벗 = 마지막 확정 저점 2개", str(lo))
    chk(max(p for p, _ in lo) <= i - 4 and max(p for p, _ in hi) <= i - 4,
        "확정 피벗은 모두 현재 봉 -4 이전(오른쪽 4봉 마감 후 확정)", str(hi))

    tl = bot.h1_trendline_state(bars)
    chk(tl["uptl"] is not None and tl["uptl"]["slope"] > 0, "상승 빗각 기울기 > 0", str(tl["uptl"]))
    chk(abs(tl["uptl"]["cur"] - (20979.0 + (20979.0 - 20899.0) / 18 * 10)) < 1e-6,
        "상승 빗각 현재 연장값 = y2 + 기울기×(i-x2)", str(tl["uptl"]))
    chk(tl["below_uptl"] is True and tl["above_dntl"] is False,
        "종가가 상승 빗각 아래 → below_uptl만 True", f"below={tl['below_uptl']} above={tl['above_dntl']}")
    chk(bot.h1_trendline_blocks("LONG", tl) and not bot.h1_trendline_blocks("SHORT", tl),
        "차단 짝: 롱은 상승 빗각 아래일 때만", str(tl))

    bars2 = _dn_bars({"open": 21190.0, "high": 21195.0, "low": 21130.0, "close": 21140.0})
    tl2 = bot.h1_trendline_state(bars2)
    chk(tl2["dntl"] is not None and tl2["dntl"]["slope"] < 0, "하락 빗각 기울기 < 0", str(tl2["dntl"]))
    chk(tl2["above_dntl"] is True and tl2["below_uptl"] is False,
        "종가가 하락 빗각 위 → above_dntl만 True", f"above={tl2['above_dntl']} below={tl2['below_uptl']}")
    chk(bot.h1_trendline_blocks("SHORT", tl2) and not bot.h1_trendline_blocks("LONG", tl2),
        "차단 짝: 숏은 하락 빗각 위일 때만", str(tl2))
    chk(set(tl) >= {"above_dntl", "below_uptl", "dntl", "uptl", "i", "close"},
        "판정 결과 키(디버깅용 빗각 정보 포함)", str(sorted(tl)))


# ─────────────────────────────────────────────────────────── 실전 판정 헬퍼
def _scenario(levels, last, rules, bars):
    """daily_sr (또는 규칙 집합) 로 process_1h_dayswing 1회 — (1H_ENTRY 목록, state, stdout)."""
    bars = [dict(b) for b in bars]
    bars[-1].update(last)
    now = bars[-1]["dt"] + timedelta(minutes=90)      # 22시봉 마감(23:00) → 23:30 창구 판정
    state = {"active_signal": None, "active_1h_signal": None, "last_1h_trade_date": "", "last_1h_bar": "",
             "basis_offset": 0.0, "manual_offset": True, "weekly_pnl": 0.0, "weekly_pnl_week": ""}
    logs = []
    p = Patch()
    buf = io.StringIO()
    try:
        p("H1_RULES", frozenset(rules))
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"])
        p("send_reliable", lambda m, s, reply_markup=None: True)
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 0.0)
        p("get_past_daily_sr_levels", lambda d: levels)
        p("h1_bottom_short_levels", lambda *a, **k: None)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append({"ev": ev, "dir": d, "note": k.get("note")}))
        with redirect_stdout(buf):
            bot.process_1h_dayswing(now, state)
    finally:
        p.restore()
    return [l for l in logs if l["ev"] == "1H_ENTRY"], state, buf.getvalue()


# ─────────────────────────────────────────────────────────── (b)
def test_long_block():
    print("\n[(b) 상승 빗각 아래 daily_sr 롱 → 차단]")
    block_bar = {"open": 20790.0, "high": 20815.0, "low": 20785.0, "close": 20810.0}   # 지지 20800 반등 양봉
    ent, st, out = _scenario(([], [20800.0]), block_bar, {"daily_sr"}, _mk_bars(UP_CTRL))
    chk(ent == [], "차단되면 1H 진입 없음", str(ent))
    chk(st.get("active_1h_signal") is None, "보유 포지션도 생기지 않음", str(st.get("active_1h_signal")))
    chk("[daily_sr 차단]" in out and "상승 빗각" in out, "차단 사실을 stdout 로그에 남긴다", out.strip()[:200])

    # 같은 피벗·같은 지지선, 종가만 빗각(21023) 위로 → 통과
    pass_bar = {"open": 20820.0, "high": 21045.0, "low": 20815.0, "close": 21040.0}
    ent, st, out = _scenario(([], [20800.0]), pass_bar, {"daily_sr"}, _mk_bars(UP_CTRL))
    chk(len(ent) == 1 and ent[0]["note"].startswith("rule=daily_sr") and ent[0]["dir"] == "LONG",
        "빗각 위로 회복한 같은 셋업은 daily_sr 롱 통과", str(ent))
    chk("[daily_sr 차단]" not in out, "통과 시 차단 로그 없음", out.strip()[:200])


# ─────────────────────────────────────────────────────────── (c)
def test_short_block():
    print("\n[(c) 하락 빗각 위 daily_sr 숏 → 차단]")
    block_bar = {"open": 21190.0, "high": 21195.0, "low": 21130.0, "close": 21140.0}   # 저항 21150 반락 음봉
    ent, st, out = _scenario(([21150.0], []), block_bar, {"daily_sr"}, _mk_bars(DN_CTRL))
    chk(ent == [], "차단되면 1H 진입 없음", str(ent))
    chk("[daily_sr 차단]" in out and "하락 빗각" in out, "차단 사실을 stdout 로그에 남긴다", out.strip()[:200])

    # 같은 피벗, 종가만 빗각(21068) 아래로 → 통과
    pass_bar = {"open": 21130.0, "high": 21135.0, "low": 21055.0, "close": 21060.0}
    ent, st, out = _scenario(([21150.0], []), pass_bar, {"daily_sr"}, _mk_bars(DN_CTRL))
    chk(len(ent) == 1 and ent[0]["note"].startswith("rule=daily_sr") and ent[0]["dir"] == "SHORT",
        "빗각 아래로 내려온 같은 셋업은 daily_sr 숏 통과", str(ent))


# ─────────────────────────────────────────────────────────── (d)
def test_no_trendline_no_block():
    print("\n[(d) 빗각이 없으면 차단하지 않는다]")
    flat = [{"dt": datetime(2026, 3, 5, 22, 0, tzinfo=KST) - timedelta(hours=104 - i), "open": 20900.0,
             "high": 20901.0, "low": 20899.0, "close": 20900.0, "volume": 100.0} for i in range(105)]
    tl = bot.h1_trendline_state(flat)
    chk(tl["dntl"] is None and tl["uptl"] is None and not tl["above_dntl"] and not tl["below_uptl"],
        "평평한 봉 = 빗각 없음(차단 없음)", str(tl))
    ent, st, out = _scenario(([], [20900.0]),
                             {"open": 20895.0, "high": 20925.0, "low": 20885.0, "close": 20915.0},
                             {"daily_sr"}, flat)
    chk(len(ent) == 1 and ent[0]["dir"] == "LONG", "빗각이 없으면 daily_sr 롱 그대로 진입", str(ent))
    chk("[daily_sr 차단]" not in out, "차단 로그 없음", out.strip()[:200])


# ─────────────────────────────────────────────────────────── (e)
def test_causal_no_repaint():
    print("\n[(e) 무리페인팅 — 미래 봉을 붙여도 과거 판정 불변]")
    bars = _mk_bars(UP_CTRL)
    i = len(bars) - 1
    before = bot.h1_trendline_state(bars, i)
    before_hi = bot._swing_pivots(bars, i, "high")
    before_lo = bot._swing_pivots(bars, i, "low")

    ext = [dict(b) for b in bars]
    px = float(ext[-1]["close"])
    for k in range(30):                       # 미래에 큰 스파이크·급락을 넣어 미래를 완전히 바꾼다
        nxt = px + (400.0 if k == 3 else (-350.0 if k == 7 else 8.0))
        ext.append({"dt": ext[-1]["dt"] + timedelta(hours=1), "open": px, "high": max(px, nxt) + 1,
                    "low": min(px, nxt) - 1, "close": nxt, "volume": 1.0})
        px = nxt
    after = bot.h1_trendline_state(ext, i)     # 같은 i(과거 마감 봉)로 다시 판정
    chk(before == after, "i 시점 빗각 상태(피벗·기울기·연장값·차단 판정)가 그대로", f"{before} != {after}")
    chk(bot._swing_pivots(ext, i, "high") == before_hi and bot._swing_pivots(ext, i, "low") == before_lo,
        "i 시점 확정 피벗 목록도 그대로", "미래 봉이 과거 피벗을 바꿈")
    chk(bot.h1_trendline_blocks("LONG", after) == bot.h1_trendline_blocks("LONG", before),
        "차단 판정도 그대로(리페인팅 없음)")
    chk(all(p <= i - 4 for p, _ in bot._swing_pivots(ext, i, "high") + bot._swing_pivots(ext, i, "low")),
        "확정 피벗 index ≤ i-4 (미래 봉 미참조)",
        str([p for p, _ in bot._swing_pivots(ext, i, "low")]))

    # 접두 안정성: 긴 시계열에서 잘라낸 같은 구간의 판정 = 짧은 시계열의 판정
    for cut in (i - 1, i - 5, i - 12):
        if cut >= 2 * bot.TL_PIVOT_LEFT:
            chk(bot.h1_trendline_state(ext[:cut + 1], cut) == bot.h1_trendline_state(ext, cut),
                f"i={cut} 판정이 뒤에 봉을 붙여도 동일", "접두 안정성 위반")


# ─────────────────────────────────────────────────────────── (f)
def test_backtest_harness():
    print("\n[(f) 백테스트 하네스 — 같은 필터 · daily_sr 외 규칙 불변]")
    chk(bt.TRENDLINE_FILTER is True, "하네스 기본 = 차단 ON", str(bt.TRENDLINE_FILTER))
    chk(bt.bot is bot, "하네스가 실전 모듈의 헬퍼를 그대로 쓴다(단일 소스)", "다른 모듈")

    bars = _up_bars({"open": 20790.0, "high": 20815.0, "low": 20785.0, "close": 20810.0})
    ctx = {"day_hl": {}, "sessions": [], "sr": {}}
    i = len(bars) - 1
    orig_levels = bt.daily_sr_levels
    try:
        bt.daily_sr_levels = lambda ctx_, s: ([], [20800.0])
        bt.TRENDLINE_FILTER = False
        off = bt.judge(bars, ctx, i)
        bt.TRENDLINE_FILTER = True
        on = bt.judge(bars, ctx, i)
    finally:
        bt.daily_sr_levels = orig_levels
        bt.TRENDLINE_FILTER = True
    chk(off.get("daily_sr") == "LONG", "필터 OFF → daily_sr 롱 그대로(차단 전 재현)", str(off))
    chk("daily_sr" not in on, "필터 ON → 빗각 역추세 daily_sr 차단", str(on))

    # 필터는 daily_sr 만 건드린다: 전 구간에서 daily_sr 제외한 판정이 ON/OFF 동일
    bt.daily_sr_levels_saved = bt.daily_sr_levels
    try:
        bt.daily_sr_levels = lambda ctx_, s: ([], [20800.0])
        diff = []
        for k in range(70, len(bars)):
            bt.TRENDLINE_FILTER = False
            a = bt.judge(bars, ctx, k)
            bt.TRENDLINE_FILTER = True
            b = bt.judge(bars, ctx, k)
            if {r: v for r, v in a.items() if r != "daily_sr"} != {r: v for r, v in b.items() if r != "daily_sr"}:
                diff.append(k)
    finally:
        bt.daily_sr_levels = bt.daily_sr_levels_saved
        bt.TRENDLINE_FILTER = True
    chk(diff == [], "다른 규칙(prevday_break·ema20_pullback·larry) 판정 불변", f"바뀐 봉 {diff}")
    chk((bot.H1_BE_TRIGGER_PTS, bot.H1_TRAIL_START_PTS, bot.H1_TRAIL_GAP_PTS) == (35.0, 90.0, 70.0),
        "daily_sr 보호 수치 = +35 / +90∓70 (③안)", "")
    chk(bot.H1_RULE_ORDER == ("prevday_break", "ema20_pullback", "daily_sr", "larry", "bitgak", "donchian_55"),
        "1H 판정 순서 불변(빗각 5번째 · G1 돈치안 6번째)", str(bot.H1_RULE_ORDER))


# ─────────────────────────────────────────────────────────── 실행
def main():
    test_helper()
    test_long_block()
    test_short_block()
    test_no_trendline_no_block()
    test_causal_no_repaint()
    test_backtest_harness()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
