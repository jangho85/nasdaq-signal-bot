#!/usr/bin/env python3
"""모의투자 엔진 — 24시간 데이터 수집 유지 + 실전 1H 동기화 검증 (네트워크/텔레그램 없이 실행).

검증 항목
  ① 실전 1H 정예 규칙 4종(daily_sr 포함) · 창구 23:30~00:59 · 동적 손절 45~90pt · TR90/40 동기화
  ② 5분봉 24시간 수집 유지 (본장 창구 밖에서도 진입·기록)
  ③ 1H 24시간 수집 + in_main_window(True/False) 라벨
  ④ 규칙별 판정: prevday_break · ema20_pullback · daily_sr · larry 각각 진입
  ⑤ opened_at(YYYY-MM-DD HH:MM:SS) · in_main_window 기록 (진입·청산 모두)
  ⑥ 청산 규칙: +35pt 본절(진입+5pt), +90pt부터 고점-40pt 추적(TR90/40), 손절 청산 — 롱·숏 모두
  ⑦ 기존 9컬럼 CSV 마이그레이션(기존 값 보존 + 새 컬럼 빈 값) 및 이어쓰기
  ⑧ 텔레그램 미발송 (check.sh에 전송 호출 없음 · sys.exit(1)로 조용히 종료) — check.sh 없으면 SKIP
  ⑨ check.sh 호출 호환: step(bars, b1h, offset, log_dir="state") 시그니처 · 요약 집계
  ⑩ 1H 숏 청산(미청산·본절·추적·손절) — 부등호 회귀 방지
  ⑪ CSV 방어 — BOM·cp949·헤더 없음/모르는 포맷(.bak 보존)·빈 줄·11값 혼합 행
  ⑫ _live_cfg import 실패 → WARN 이벤트·state warnings(stderr)
  ⑬ _as_kst — aware(UTC) 시각 astimezone 변환(UTC 15:00 → KST 00:00 → 창구 안)

실행: python3 tests/test_paper_sync.py
"""
import csv
import inspect
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import paper_trader as pt          # noqa: E402
import nasdaq_smart_signal as bot  # noqa: E402

KST = pt.KST
PASS, FAIL, SKIP = [], [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def skip(name):
    SKIP.append(name)
    print(f"  ⏭  SKIP: {name}")


class Patch:
    """paper_trader 모듈 속성 임시 교체(_live_cfg 등)."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(pt, name)
        setattr(pt, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(pt, k, v)
        self.saved.clear()


def _tmp():
    return tempfile.mkdtemp(prefix="paper_sync_")


def _cfg_with(rules):
    c = dict(_ORIG_LIVE_CFG())   # 패치 전 원본 함수로 실전 설정을 읽는다
    c["rules"] = rules
    return c


_ORIG_LIVE_CFG = pt._live_cfg


# ── 합성 봉 ────────────────────────────────────────────────────────────────
def _bars_5m(now, n, last=None, ind=None):
    end = now.replace(second=0, microsecond=0)
    out = []
    for i in range(n):
        out.append({"dt": end - timedelta(minutes=5 * (n - 1 - i)),
                    "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 10})
    if last:
        out[-1].update(last)
    if ind:
        out[-1].update(ind)
    return out


def _bars_1h(now, n=120):
    """상승 추세 합성 1H 봉 (마지막 봉 = now 시각에 마감된 봉)."""
    last_open = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    out = []
    for i in range(n):
        base = 20000.0 + i * 3.0
        out.append({"dt": last_open - timedelta(hours=n - 1 - i),
                    "open": base - 1, "high": base + 2, "low": base - 3, "close": base, "volume": 100})
    return out


def _bars_prevday_break(now, n=120):
    """전일 고점 돌파(prevday_break)가 나도록 만든 합성 1H 봉."""
    bars = _bars_1h(now, n)
    sess = lambda b: (b["dt"] - timedelta(hours=8)).date()  # noqa: E731
    today = sess(bars[-1])
    prev_hi = max(b["high"] for b in bars if sess(b) == max(sess(x) for x in bars if sess(x) < today))
    for b in bars:
        if sess(b) == today:
            b["open"], b["high"], b["low"], b["close"] = prev_hi - 8, prev_hi - 2, prev_hi - 12, prev_hi - 5
    last = bars[-1]
    last["open"], last["low"], last["close"], last["high"] = prev_hi - 6, prev_hi - 8, prev_hi + 6, prev_hi + 8
    return bars, prev_hi


def _bars_ema20_pullback(now, n=120):
    """EMA20 눌림 반등(ema20_pullback)이 나도록 마지막 봉을 다듬은 합성 1H 봉."""
    bars = _bars_1h(now, n)
    e20, _e60, _atr = pt._h1_indicators(bars)
    last = bars[-1]
    last["open"], last["low"], last["close"], last["high"] = e20 + 5, e20 + 10, e20 + 20, e20 + 25
    return bars


def _rows(ldir):
    path = os.path.join(ldir, "paper_trades.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ── ① 동기화 값 ────────────────────────────────────────────────────────────
def test_live_sync():
    print("\n[①] 실전 1H 설정 동기화")
    cfg = pt._live_cfg()
    check("실전 G1 기본 규칙 중 모의가 판정하는 3종(prevday_break·daily_sr·larry, ema20 OFF)",
          cfg["rules"] == ("prevday_break", "daily_sr", "larry"), str(cfg["rules"]))
    check("실전 H1_RULES 중 모의 판정 규칙과 동일", set(cfg["rules"]) == set(bot.H1_RULES) & set(pt.H1_RULE_ORDER),
          str(bot.H1_RULES))
    check("daily_sr이 기본 규칙에 포함", "daily_sr" in cfg["rules"] and "daily_sr" in bot.H1_DEFAULT_RULES,
          f"{cfg['rules']} / {bot.H1_DEFAULT_RULES}")
    check("daily_sr 레벨 함수 동기화(실전 get_past_daily_sr_levels)",
          cfg.get("daily_sr") is bot.get_past_daily_sr_levels)
    check("진입 창구 23:30~00:59 (실전 H1_ENTRY_WINDOW)", tuple(cfg["window"]) == tuple(bot.H1_ENTRY_WINDOW),
          str(cfg["window"]))
    for h, m, want in ((23, 29, False), (23, 30, True), (0, 15, True), (0, 59, True), (1, 0, False), (1, 1, False), (15, 0, False)):
        got = pt.in_entry_window(datetime(2026, 12, 3, h, m, tzinfo=KST), cfg["window"])
        check(f"창구 판정 {h:02d}:{m:02d} → {want}", got == want, str(got))
    check("동적 손절 하한 45pt", pt.sl_pts_of(10.0) == 45.0, str(pt.sl_pts_of(10.0)))
    check("동적 손절 상한 90pt", pt.sl_pts_of(200.0) == 90.0, str(pt.sl_pts_of(200.0)))
    live_formula = lambda a: min(90.0, max(45.0, float(round(float(a) * 1.1))))  # noqa: E731
    check("동적 손절 = 실전 공식 min(90,max(45,round(ATR×1.1)))",
          all(pt.sl_pts_of(a) == live_formula(a) for a in (10, 30, 45, 50, 55, 70, 90, 200)),
          f"{pt.sl_pts_of(55.0)} vs {live_formula(55)}")
    # TR90/40 → ③안(2026-12-15): daily_sr = +35pt 본절(진입±5pt) · +90pt부터 고점∓70pt.
    # 모의 추적 상수가 실전 모듈과 같아야 한다(한쪽만 바뀌면 수집 데이터가 어긍난다)
    check("본절 +35pt 동기화", (pt.H1_BE_TRIGGER_PTS, pt.H1_BE_LOCK_PTS) ==
          (bot.H1_BE_TRIGGER_PTS, bot.H1_BE_LOCK_PTS), f"{pt.H1_BE_TRIGGER_PTS}/{pt.H1_BE_LOCK_PTS}")
    check("추적 +90pt∓70pt 동기화(③안)", (pt.H1_TRAIL_START_PTS, pt.H1_TRAIL_GAP_PTS) ==
          (bot.H1_TRAIL_START_PTS, bot.H1_TRAIL_GAP_PTS) == (90.0, 70.0),
          f"{pt.H1_TRAIL_START_PTS}/{pt.H1_TRAIL_GAP_PTS}")
    # 추세형 3종도 모의가 실전과 같은 청산 수치를 써야 한다(③안: 본절 잔금 20 · 200부터 ∓200)
    for rule in ("prevday_break", "larry", "donchian_55", "daily_sr", "ema20_pullback"):
        want = bot.h1_exit_params(rule)
        got = pt.h1_exit_of(rule)
        check(f"규칙별 청산 동기화({rule})",
              (got["be"], got["lock"], got["start"], got["gap"]) ==
              (want["be"], want["lock"], want["start"], want["gap"]), f"{got} vs {want}")
    check("추세형 ③안 값 = 50/20 · 200/200",
          (pt.H1_TREND_BE_TRIGGER_PTS, pt.H1_TREND_BE_LOCK_PTS, pt.H1_TREND_TRAIL_START_PTS,
           pt.H1_TREND_TRAIL_GAP_PTS) == (50.0, 20.0, 200.0, 200.0),
          str(pt.h1_exit_of("larry")))


# ── ② 5분봉 24시간 수집 ────────────────────────────────────────────────────
def test_5m_24h_collection():
    print("\n[②] 5분봉 24시간 수집 유지 (창구 밖 15:00 진입)")
    ldir = _tmp()
    now = datetime(2026, 12, 3, 15, 0, 5, tzinfo=KST)   # 본장 창구 밖
    sig_bar = {"open": 100.0, "high": 105.5, "low": 99.5, "close": 105.0}
    ind = {"ema20": 110.0, "ema60": 90.0, "vwap": 104.0, "adx": 25.0, "supertrend_dir": 1, "rsi2": 50.0}
    st = pt.step(_bars_5m(now, 31, sig_bar, ind), [], 43.5, log_dir=ldir, now=now)
    pend = [e for e in st["events"] if e["type"] == "PENDING"]
    check("5분봉 신호 수집(안전눌림 지정가 대기)", len(pend) == 1 and pend[0]["style"] == "안전눌림", str(st["events"]))
    check("지정가 = 종가 -10pt", st.get("pend_5m", {}).get("lim") == 95.0, str(st.get("pend_5m")))

    now2 = now + timedelta(minutes=5)
    st = pt.step(_bars_5m(now2, 32, {"open": 100.0, "high": 101.0, "low": 94.0, "close": 95.0}), [], 43.5,
                 log_dir=ldir, now=now2)
    open_ev = [e for e in st["events"] if e["type"] == "OPEN"]
    check("지정가 체결 → 5분봉 포지션 진입", len(open_ev) == 1 and st["pos_5m"] is not None, str(st["events"]))
    check("진입 기록에 opened_at", st["pos_5m"]["opened_at"] == "2026-12-03 15:05:05", str(st.get("pos_5m")))
    check("창구 밖 진입은 in_main_window False", open_ev and open_ev[0]["in_main_window"] == "False", str(open_ev))

    now3 = now2 + timedelta(minutes=5)
    st = pt.step(_bars_5m(now3, 33, {"open": 95.0, "high": 96.0, "low": 60.0, "close": 62.0}), [], 43.5,
                 log_dir=ldir, now=now3)
    rows = _rows(ldir)
    check("5분봉 손절 청산 기록", len(rows) == 1 and rows[0]["horizon"] == "5m" and rows[0]["pnl_pt"] == "-25.25", str(rows))
    check("청산 행에 opened_at 보존", rows and rows[0]["opened_at"] == "2026-12-03 15:05:05", str(rows))
    check("청산 행에 in_main_window 보존", rows and rows[0]["in_main_window"] == "False", str(rows))


# ── ③ 1H 24시간 수집 + 창구 라벨 ──────────────────────────────────────────
def test_1h_24h_and_window_label():
    print("\n[③] 1H 24시간 수집 + in_main_window 라벨")
    for now, want in ((datetime(2026, 12, 3, 15, 0, 5, tzinfo=KST), "False"),
                      (datetime(2026, 12, 3, 23, 35, 5, tzinfo=KST), "True"),
                      # 00시봉(01:00 마감) 진입은 C안으로 실전 창구 밖 → 수집은 하되 라벨 False
                      (datetime(2026, 12, 4, 1, 3, 5, tzinfo=KST), "False")):
        ldir = _tmp()
        bars, prev_hi = _bars_prevday_break(now)
        st = pt.step([], bars, 43.5, log_dir=ldir, now=now)
        ev = [e for e in st["events"] if e["type"] == "OPEN"]
        check(f"{now:%H:%M} 1H 진입 수집(창구 밖이어도 수집)", len(ev) == 1, str(st["events"]))
        check(f"{now:%H:%M} in_main_window = {want}", bool(ev) and ev[0]["in_main_window"] == want, str(ev))
        check(f"{now:%H:%M} 진입가 = 봉 종가(0.25틱)", bool(ev) and abs(st["pos_1h"]["ep"] - round(prev_hi + 6)) < 0.26,
              str(st.get("pos_1h")))
    # 01:00 창구 마감 뒤 6분(폴링 2주기) 지난 폴링은 창구 밖으로 본다
    check("01:06 폴링은 창구 밖 라벨",
          pt.in_main_window(datetime(2026, 12, 4, 1, 6, tzinfo=KST), datetime(2026, 12, 4, 1, 0, 3, tzinfo=KST)) == "False",
          "grace 초과")


# ── ④ 규칙별 판정 ──────────────────────────────────────────────────────────
def test_rules():
    print("\n[④] 1H 4종 정예 규칙별 판정")
    now = datetime(2026, 12, 3, 23, 35, 5, tzinfo=KST)
    cases = []
    p = Patch()
    try:
        # prevday_break
        p("_live_cfg", lambda: _cfg_with(("prevday_break",)))
        ldir = _tmp()
        bars, _ = _bars_prevday_break(now)
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now)
        cases.append(("prevday_break", st))
        # ema20_pullback
        p("_live_cfg", lambda: _cfg_with(("ema20_pullback",)))
        ldir = _tmp()
        st = pt.step([], _bars_ema20_pullback(now), 0.0, log_dir=ldir, now=now)
        cases.append(("ema20_pullback", st))
        # larry
        p("_live_cfg", lambda: _cfg_with(("larry",)))
        ldir = _tmp()
        bars = _bars_1h(now)
        last = bars[-1]
        last["open"], last["close"] = last["close"] - 50, last["close"] + 10
        last["high"], last["low"] = last["close"] + 3, last["open"] - 3
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now)
        cases.append(("larry", st))
        # daily_sr — 일봉 주요 지지선 반등(봉 저가가 지지선을 스치고 양봉 15pt↑)
        ldir = _tmp()
        bars = _bars_1h(now)
        last = bars[-1]
        lvl = float(last["close"]) - 10.0                    # 지지선을 봉이 닿고 반등하는 자리
        last["low"], last["open"], last["close"] = lvl - 2.0, lvl + 2.0, lvl + 20.0
        last["high"] = last["close"] + 2.0
        p("_live_cfg", lambda: {**_cfg_with(("daily_sr",)), "daily_sr": lambda d: ([], [lvl])})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now)
        cases.append(("daily_sr", st))
    finally:
        p.restore()
    for rule, st in cases:
        ev = [e for e in st["events"] if e["type"] == "OPEN"]
        check(f"{rule} → 진입(style={pt.H1_STYLE[rule]})",
              len(ev) == 1 and ev[0]["style"] == pt.H1_STYLE[rule] and ev[0]["rule"] == rule, str(st["events"]))
        check(f"{rule} 손절 45~90pt", 45.0 <= abs(st["pos_1h"]["ep"] - st["pos_1h"]["sl"]) <= 90.0,
              str(st.get("pos_1h")))


# ── ⑤⑥ 진입 시각·청산 규칙 ───────────────────────────────────────────────
def test_open_time_and_exit_rules():
    print("\n[⑤⑥] opened_at 기록 · 본절/추적/손절 청산")
    now = datetime(2026, 12, 3, 23, 35, 5, tzinfo=KST)
    ldir = _tmp()
    bars, prev_hi = _bars_prevday_break(now)
    st = pt.step([], bars, 0.0, log_dir=ldir, now=now)
    pos = st.get("pos_1h") or {}
    ep, sl0 = pos.get("ep"), pos.get("sl")
    check("opened_at 형식 YYYY-MM-DD HH:MM:SS", pos.get("opened_at") == "2026-12-03 23:35:05", str(pos))
    check("in_main_window True(23:35 진입)", pos.get("in_main_window") == "True", str(pos))

    p = Patch()
    try:
        p("_live_cfg", lambda: _cfg_with(()))   # 청산 추적만 (신규 진입 없음)
        # ③안 추세형: +50pt 본절(잔금 20pt) — +60pt 도달 → 손절선 ep+20 (봉 지지선 ep+22 는 미접촉)
        bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ep + 22, "high": ep + 60,
                     "low": ep + 22, "close": ep + 45, "volume": 100})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now + timedelta(hours=1))
        check("추세형 +50pt 도달 → 본절 이동(진입+20pt)", abs(st["pos_1h"]["sl"] - (ep + 20.0)) < 1e-9, str(st.get("pos_1h")))
        check("본절 플래그 기록", st["pos_1h"].get("be") is True, str(st.get("pos_1h")))
        # ③안 추세형: +200pt부터 고점-200pt 추적 — 고점 +300pt → 손절선 ep+100
        bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ep + 120, "high": ep + 300,
                     "low": ep + 110, "close": ep + 250, "volume": 100})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now + timedelta(hours=2))
        check("추세형 +200pt 이후 고점-200pt 추적", abs(st["pos_1h"]["sl"] - (ep + 100.0)) < 1e-9, str(st.get("pos_1h")))
        # 추적 손절선 이탈 → 청산
        trail_sl = st["pos_1h"]["sl"]
        bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ep + 150, "high": ep + 160,
                     "low": trail_sl - 5, "close": ep + 140, "volume": 100})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now + timedelta(hours=3))
        rows = _rows(ldir)
        check("추적 손절선 청산", st["pos_1h"] is None and len(rows) == 1, str(rows))
        check("청산가 = 추적 손절선", rows and abs(float(rows[0]["exit"]) - trail_sl) < 1e-9, str(rows))
        check("1H 청산 행 opened_at/in_main_window", rows and rows[0]["opened_at"] == "2026-12-03 23:35:05"
              and rows[0]["in_main_window"] == "True", str(rows))
        check("1H 순손익 = +100pt - 0.5pt 수수료", rows and abs(float(rows[0]["pnl_pt"]) - 99.5) < 1e-9, str(rows))
    finally:
        p.restore()


# ── ⑦ CSV 마이그레이션 ────────────────────────────────────────────────────
def test_csv_migration():
    print("\n[⑦] 기존 9컬럼 CSV 마이그레이션")
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    legacy = ("closed_at,horizon,style,dir,entry,exit,pnl_pt,pnl_krw,reason\r\n"
              "2026-12-02 23:38:34,1H,1H추세눌림,LONG,27377.45,27474.05,96.1,2575480,1H본절/추적\r\n")
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(legacy)
    changed = pt._migrate_csv(path)
    with open(path, newline="", encoding="utf-8") as f:
        head = f.readline().strip()
    check("마이그레이션 실행", changed is True, str(changed))
    check("헤더에 opened_at·in_main_window 추가", head == ",".join(pt.COLS), head)
    rows = _rows(ldir)
    check("기존 행 값 보존", len(rows) == 1 and rows[0]["entry"] == "27377.45" and rows[0]["reason"] == "1H본절/추적", str(rows))
    check("기존 행 새 컬럼은 빈 값", rows[0]["opened_at"] == "" and rows[0]["in_main_window"] == "", str(rows))
    check("이미 마이그레이션된 파일은 재작성 안 함", pt._migrate_csv(path) is False, "재실행")
    pt._append_trade({"closed_at": "2026-12-04 00:10:00", "horizon": "1H", "style": "1H래리돌파", "dir": "LONG",
                      "entry": 1.0, "exit": 2.0, "pnl_pt": 1.0, "pnl_krw": 26800, "reason": "1H본절/추적",
                      "opened_at": "2026-12-03 23:35:05", "in_main_window": "True"}, ldir, path)
    rows = _rows(ldir)
    check("새 기록 이어쓰기(컬럼 정렬)", len(rows) == 2 and rows[1]["opened_at"] == "2026-12-03 23:35:05"
          and rows[1]["in_main_window"] == "True", str(rows))


# ── ⑧ 텔레그램 미발송 ─────────────────────────────────────────────────────
def test_no_telegram():
    print("\n[⑧] 텔레그램 미발송(데이터 전용)")
    src = open(os.path.join(ROOT, "paper_trader.py"), encoding="utf-8").read()
    for token in ("telegram", "send_reliable", "sendMessage", "urllib", "requests"):
        check(f"paper_trader에 '{token}' 없음", token not in src.lower() if token != "sendMessage" else "sendmessage" not in src.lower(),
              token)
    csh = os.path.join(os.path.dirname(ROOT), "scheduled-actions", "⚡-나스닥-본장-실시간-어시스트", "check.sh")
    if not os.path.exists(csh):
        # 레포 밖(CI 등)에는 스케줄 액션이 없다 → 스위트를 중단시키지 않고 SKIP
        skip("check.sh 없음(레포 밖 환경) — 텔레그램 미발송·호출 형태 검사 생략")
        return
    text = open(csh, encoding="utf-8").read()
    check("check.sh에 텔레그램 전송 호출 없음", "sendMessage" not in text and "send_reliable" not in text, "전송 호출 발견")
    check("check.sh는 기록 후 sys.exit(1)로 조용히 종료", "sys.exit(1)" in text, "exit(1) 없음")
    check("check.sh가 paper_trader.step 호출", "paper_trader.step(bars, b1h, offset, log_dir=\"state\"" in text, "호출 형태 변경")


# ── ⑨ 호환성 ──────────────────────────────────────────────────────────────
def test_compat():
    print("\n[⑨] check.sh 호출 호환 · 요약 집계")
    sig = inspect.signature(pt.step)
    names = list(sig.parameters)
    check("step(bars_5m, bars_1h, offset, log_dir) 시그니처 유지",
          names[:4] == ["bars_5m", "bars_1h", "offset", "log_dir"] and sig.parameters["log_dir"].default is None, str(names))
    ldir = _tmp()
    now = datetime(2026, 12, 3, 23, 35, 5, tzinfo=KST)
    bars, _ = _bars_prevday_break(now)
    st = pt.step(_bars_5m(now, 31), bars, 43.5, log_dir=ldir, now=now)
    check("step 반환에 events·pos_1h 포함", "events" in st and "pos_1h" in st, str(list(st)))
    check("state 파일 생성", os.path.exists(os.path.join(ldir, "paper_state.json")))
    saved = pt._save_state
    try:
        # check.sh의 요약 집계(pnl_pt 합산)가 깨지지 않는지
        rows = _rows(ldir)
        tot = sum(float(r.get("pnl_pt", 0) or 0) for r in rows)
        check("요약 집계(pnl_pt) 호환", isinstance(tot, (int, float)) and isinstance(int(round(tot * 26800)), int))
    finally:
        pt._save_state = saved
    # 구 상태 파일(신규 키 없음)도 그대로 읽힌다
    legacy_state = os.path.join(ldir, "legacy_state.json")
    with open(legacy_state, "w", encoding="utf-8") as f:
        f.write('{"pos_5m": null, "pend_5m": null, "pos_1h": null, "last_5m_ts": "", "last_1h_ts": ""}')
    st = pt._load_state(legacy_state)
    check("구 paper_state.json 하위 호환", st.get("last_1h_signal_bar") == "" and st.get("pos_1h") is None, str(st))


# ── ⑩ 1H 숏 청산 (부등호 회귀 방지) ─────────────────────────────────────
def _short_state(ldir, ep=20000.0, sl=20060.0):
    """숏 포지션을 보유한 상태 파일을 직접 심는다(진입 판정과 분리해 청산 로직만 검증)."""
    st = {"pos_5m": None, "pend_5m": None,
          "pos_1h": {"dir": "SHORT", "style": "1H래리돌파", "rule": "larry", "ep": ep, "sl": sl,
                     "pk": ep, "be": False, "opened_at": "2026-12-03 15:05:05",
                     "in_main_window": "False", "entry_bar": "old"},
          "last_5m_ts": "", "last_1h_ts": "old", "last_1h_signal_bar": ""}
    pt._save_state(st, ldir, os.path.join(ldir, "paper_state.json"))


def _step_1h(ldir, bars, ohlc, now):
    """1H 봉을 하나 붙이고 step — 보유 추적만(신규 진입 규칙 없음)으로 호출한다."""
    bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ohlc[0], "high": ohlc[1],
                 "low": ohlc[2], "close": ohlc[3], "volume": 100})
    p = Patch()
    try:
        p("_live_cfg", lambda: _cfg_with(()))
        return pt.step([], bars, 0.0, log_dir=ldir, now=now)
    finally:
        p.restore()


def test_h1_short_exits():
    print("\n[⑩] 1H 숏 청산 — 미청산(회귀)·본절·추적·손절")
    base = datetime(2026, 12, 3, 15, 5, 5, tzinfo=KST)
    ep, sl0 = 20000.0, 20060.0

    # (a) 회귀: 손절가를 안 건드린 봉은 청산되면 안 된다(예전 버그: h1 <= sl → 무조건 청산)
    ldir = _tmp()
    _short_state(ldir, ep, sl0)
    bars = _bars_1h(base)
    st = _step_1h(ldir, bars, (20010, 20020, 20000, 20010), base + timedelta(hours=1))
    check("숏: 손절 미접촉 봉은 청산 안 함", st["pos_1h"] is not None and _rows(ldir) == [],
          str(st.get("pos_1h")))
    check("숏: 손절선 유지(20060)", st["pos_1h"] and st["pos_1h"]["sl"] == sl0, str(st.get("pos_1h")))

    # (b) ③안 추세형: +50pt(잔금 20pt) — 저점 19950 → 본절 이동(진입-20pt = 19980), 같은 봉 고가 19975는 아직 미접촉
    st = _step_1h(ldir, bars, (19970, 19975, 19950, 19960), base + timedelta(hours=2))
    pos = st.get("pos_1h") or {}
    check("숏 +50pt 도달 → 본절 이동(진입-20pt)", abs(pos.get("sl", 0) - 19980.0) < 1e-9, str(pos))
    check("숏 본절 플래그 기록", pos.get("be") is True, str(pos))
    check("숏 본절 단계에서는 청산 없음", pos and _rows(ldir) == [], str(_rows(ldir)))

    # (c) 고점 19700(gain 300pt) → ③안 추세형은 +200pt부터 저점+200pt 추적 = 19900
    st = _step_1h(ldir, bars, (19720, 19730, 19700, 19720), base + timedelta(hours=3))
    pos = st.get("pos_1h") or {}
    check("숏 +200pt 이후 저점+200pt 추적", abs(pos.get("sl", 0) - 19900.0) < 1e-9, str(pos))
    check("숏 추적 단계에서는 청산 없음", pos and _rows(ldir) == [], str(_rows(ldir)))

    # (d) 추적 손절선(19900) 접촉 → 청산, 순손익 = +100pt - 0.5pt
    st = _step_1h(ldir, bars, (19905, 19935, 19900, 19930), base + timedelta(hours=4))
    rows = _rows(ldir)
    check("숏 추적 손절선 청산", st["pos_1h"] is None and len(rows) == 1, str(rows))
    check("숏 청산가 = 추적 손절선(19900)", rows and abs(float(rows[0]["exit"]) - 19900.0) < 1e-9, str(rows))
    check("숏 청산 reason = 1H손절/추적(이미 추적선이 손절가)", rows and rows[0]["reason"] == "1H손절/추적", str(rows))
    check("숏 순손익 = +100pt - 0.5pt 수수료", rows and abs(float(rows[0]["pnl_pt"]) - 99.5) < 1e-9, str(rows))
    check("숏 청산 행 opened_at/in_main_window 보존", rows and rows[0]["opened_at"] == "2026-12-03 15:05:05"
          and rows[0]["in_main_window"] == "False", str(rows))

    # (e) 손절 시나리오 — 진입 20000·손절 20060 숏, 다음 봉 고가 20070 → 20060 청산(-60.5pt)
    ldir2 = _tmp()
    _short_state(ldir2, ep, sl0)
    bars2 = _bars_1h(base)
    st = _step_1h(ldir2, bars2, (20005, 20070, 20000, 20060), base + timedelta(hours=1))
    rows2 = _rows(ldir2)
    check("숏 손절 청산", st["pos_1h"] is None and len(rows2) == 1 and rows2[0]["reason"] == "1H손절/추적", str(rows2))
    check("숏 손절가 = 20060", rows2 and abs(float(rows2[0]["exit"]) - 20060.0) < 1e-9, str(rows2))
    check("숏 손절 손익 = -60.5pt(≈ -1,621,400원)", rows2 and abs(float(rows2[0]["pnl_pt"]) + 60.5) < 1e-9
          and int(rows2[0]["pnl_krw"]) == int(round(-60.5 * pt.PT_VAL_KRW)), str(rows2))

    # (f) 같은 봉에서 추적선 이동 후 즉시 이탈 — else 분기 두 번째 검사(h1 >= sl) 경로
    ldir3 = _tmp()
    _short_state(ldir3, ep, sl0)
    bars3 = _bars_1h(base)
    st = _step_1h(ldir3, bars3, (19950, 19960, 19700, 19900), base + timedelta(hours=1))
    rows3 = _rows(ldir3)
    check("숏 같은 봉 추적 이동 → 1H본절/추적으로 청산", st["pos_1h"] is None and rows3
          and rows3[0]["reason"] == "1H본절/추적", str(rows3))
    check("숏 같은 봉 추적 청산가 = 저점+200pt(19900)", rows3 and abs(float(rows3[0]["exit"]) - 19900.0) < 1e-9, str(rows3))


# ── ⑪ CSV 방어 ────────────────────────────────────────────────────────────
def _write_raw(path, text, encoding="utf-8"):
    with open(path, "w", encoding=encoding, newline="") as f:
        f.write(text)


def _baks(ldir):
    return sorted(f for f in os.listdir(ldir) if f.startswith("paper_trades.csv") and f.endswith(".bak"))


def test_csv_defense():
    print("\n[⑪] CSV 방어 — BOM·cp949·헤더 없음/모르는 포맷·빈 줄·혼합 행")
    legacy_head = ",".join(pt.LEGACY_COLS)

    # BOM(엑셀 "CSV UTF-8") — closed_at이 빈 값으로 밀리면 안 된다
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    _write_raw(path, legacy_head + "\r\n"
                     "2026-12-02 23:38:34,1H,1H추세눌림,LONG,27377.45,27474.05,96.1,2575480,1H본절/추적\r\n",
               encoding="utf-8-sig")
    check("BOM 파일 마이그레이션 실행", pt._migrate_csv(path) is True, "False")
    rows = _rows(ldir)
    check("BOM: closed_at 보존", rows and rows[0]["closed_at"] == "2026-12-02 23:38:34", str(rows))
    check("BOM: pnl_pt·reason 보존", rows and rows[0]["pnl_pt"] == "96.1" and rows[0]["reason"] == "1H본절/추적", str(rows))
    check("BOM: 새 컬럼은 빈 값", rows and rows[0]["opened_at"] == "" and rows[0]["in_main_window"] == "", str(rows))

    # cp949(엑셀 한글 기본) — UnicodeDecodeError로 step이 반복 크래시하지 않는다
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    _write_raw(path, legacy_head + "\r\n"
                     "2026-12-02 23:38:34,1H,1H래리돌파,SHORT,27377.45,27281.35,95.6,2562080,1H본절/추적\r\n",
               encoding="cp949")
    check("cp949 파일 마이그레이션(크래시 없음)", pt._migrate_csv(path) is True, "False/예외")
    rows = _rows(ldir)
    check("cp949: 한글 style 보존", rows and rows[0]["style"] == "1H래리돌파" and rows[0]["dir"] == "SHORT", str(rows))
    check("cp949: 기록 이어쓰기 가능", rows and pt._append_trade(
        {"closed_at": "2026-12-04 00:10:00", "horizon": "1H", "style": "1H래리돌파", "dir": "SHORT",
         "entry": 1.0, "exit": 0.5, "pnl_pt": 0.5, "pnl_krw": 13400, "reason": "1H손절/추적"}, ldir, path) is None
        and len(_rows(ldir)) == 2, str(_rows(ldir)))

    # 헤더 없는 파일 — 첫 데이터 행을 헤더로 삼켜 값 전부 소실하면 안 된다
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    raw = "2026-12-02 23:38:34,1H,1H래리돌파,LONG,27377.45,27474.05,96.1,2575480,1H본절/추적\r\n"
    _write_raw(path, raw)
    check("헤더 없음 → 마이그레이션 실행(중단 대신 새 CSV)", pt._migrate_csv(path) is True, "False")
    baks = _baks(ldir)
    check("헤더 없음: 원본 .bak 보존", len(baks) == 1
          and open(os.path.join(ldir, baks[0]), encoding="utf-8").read() == raw.replace("\r\n", "\n"), str(baks))
    with open(path, newline="", encoding="utf-8") as f:
        head = f.readline().strip()
    check("헤더 없음: 새 CSV는 COLS 헤더만", head == ",".join(pt.COLS) and _rows(ldir) == [], head)

    # 모르는 포맷 — 기존 값 덮어쓰기 금지
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    _write_raw(path, "a,b,c\r\n1,2,3\r\n")
    check("모르는 헤더 → 마이그레이션 중단 대신 .bak 보존", pt._migrate_csv(path) is True and len(_baks(ldir)) == 1,
          str(_baks(ldir)))
    with open(os.path.join(ldir, _baks(ldir)[0]), encoding="utf-8") as f:
        check("모르는 헤더: 원본 내용 그대로 백업", f.read() == "a,b,c\n1,2,3\n")

    # 빈 줄 섞인 파일 — 전부 빈 값인 행을 만들지 않는다
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    _write_raw(path, legacy_head + "\r\n\r\n,\r\n"
                     "2026-12-02 23:38:34,1H,1H래리돌파,LONG,1,2,1,26800,1H본절/추적\r\n\r\n")
    pt._migrate_csv(path)
    rows = _rows(ldir)
    check("빈 줄 스킵(빈 행 생성 없음)", len(rows) == 1, str(rows))

    # 구 9컬럼 헤더 아래 11값 혼합 행 — opened_at을 조용히 버리지 않는다
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    _write_raw(path, legacy_head + "\r\n"
                     "2026-12-04 00:10:00,1H,1H래리돌파,LONG,1,2,1,26800,1H본절/추적,2026-12-03 23:35:05,True\r\n")
    pt._migrate_csv(path)
    rows = _rows(ldir)
    check("혼합 11값 행: opened_at 보존", rows and rows[0]["opened_at"] == "2026-12-03 23:35:05"
          and rows[0]["in_main_window"] == "True", str(rows))

    # 변환 후 원본 백업 확인(정상 9컬럼 파일도 변환 전 .bak)
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    _write_raw(path, legacy_head + "\r\n2026-12-02 23:38:34,1H,1H래리돌파,LONG,1,2,1,26800,1H본절/추적\r\n")
    pt._migrate_csv(path)
    check("정상 변환도 원본 .bak 보존", len(_baks(ldir)) == 1, str(_baks(ldir)))
    check("재실행은 파일을 건드리지 않음(멱등)", pt._migrate_csv(path) is False and len(_baks(ldir)) == 1, str(_baks(ldir)))

    # 디코딩 불가(바이너리) — 크래시 대신 .bak 보존 + 새 CSV
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    with open(path, "wb") as f:
        f.write(b"\xff\xfe\x00\x01closed_at,horizon\x00\xff")
    check("디코딩 불가 파일 → 크래시 없이 .bak 보존", pt._migrate_csv(path) is True and len(_baks(ldir)) == 1,
          str(_baks(ldir)))


# ── ⑫ _live_cfg import 실패 ──────────────────────────────────────────────
def test_live_cfg_failure():
    print("\n[⑫] _live_cfg import 실패 → WARN 기록")
    p = Patch()

    def _boom():
        raise ImportError("No module named 'nasdaq_smart_signal'")

    pt.WARNINGS.clear()
    try:
        p("_import_live", _boom)
        cfg = pt._live_cfg()
        check("실패 시 기본 규칙으로 폴백", cfg["rules"] == pt.H1_DEFAULT_RULES and cfg["compute"] is None, str(cfg))
        check("sync_ok=False 표시", cfg.get("sync_ok") is False, str(cfg))
        check("경고 보관(WARNINGS)", any("동기화 실패" in w or "import" in w for w in pt.WARNINGS), str(pt.WARNINGS))
        ldir = _tmp()
        now = datetime(2026, 12, 3, 23, 35, 5, tzinfo=KST)
        bars, _ = _bars_prevday_break(now)
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now)
        warn_ev = [e for e in st["events"] if e["type"] == "WARN"]
        check("step events에 WARN 기록", len(warn_ev) == 1, str(st["events"]))
        check("state['warnings']로 노출", bool(st.get("warnings")), str(st.get("warnings")))
        saved = json.load(open(os.path.join(ldir, "paper_state.json"), encoding="utf-8"))
        check("state 파일에도 warning 기록", bool(saved.get("warnings")), str(saved.get("warnings")))
        check("실패해도 수집은 계속(prevday_break 진입)",
              any(e["type"] == "OPEN" for e in st["events"]), str(st["events"]))
    finally:
        p.restore()
        pt.WARNINGS.clear()


# ── ⑬ _as_kst aware 변환 ────────────────
def test_as_kst_aware():
    print("\n[⑬] _as_kst — aware(UTC) 시각 변환")
    k = pt._as_kst(datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc))
    check("UTC 15:00 → KST 00:00", (k.hour, k.minute) == (0, 0) and k.utcoffset() == timedelta(hours=9), str(k))
    check("UTC 15:00 → in_main_window=True(창구 안)", pt.in_main_window(k) == "True", pt.in_main_window(k))
    naive = datetime(2026, 12, 3, 23, 35, 0)
    check("naive는 KST로 간주(replace)", pt._as_kst(naive).tzinfo == KST and pt._as_kst(naive).hour == 23,
          str(pt._as_kst(naive)))
    check("_none은 현재 KST", pt._as_kst(None).utcoffset() == timedelta(hours=9))
    # step에 UTC now를 넘겨도 창구 판정은 KST 기준
    ldir = _tmp()
    bars, _ = _bars_prevday_break(datetime(2026, 12, 3, 23, 35, 5, tzinfo=KST))
    st = pt.step([], bars, 0.0, log_dir=ldir, now=datetime(2026, 12, 3, 14, 35, 5, tzinfo=timezone.utc))
    ev = [e for e in st["events"] if e["type"] == "OPEN"]
    check("step에 UTC now를 넘겨도 in_main_window True", bool(ev) and ev[0]["in_main_window"] == "True",
          str(st["events"]))


def main():
    print("=== 모의투자 24시간 수집 · 실전 1H 동기화 검증 ===")
    test_live_sync()
    test_5m_24h_collection()
    test_1h_24h_and_window_label()
    test_rules()
    test_open_time_and_exit_rules()
    test_h1_short_exits()
    test_csv_migration()
    test_csv_defense()
    test_no_telegram()
    test_compat()
    test_live_cfg_failure()
    test_as_kst_aware()
    print(f"\n결과: {len(PASS)} PASS / {len(SKIP)} SKIP / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
