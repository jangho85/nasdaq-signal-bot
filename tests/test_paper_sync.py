#!/usr/bin/env python3
"""모의투자 엔진 — 24시간 데이터 수집 유지 + 실전 1H 동기화 검증 (네트워크/텔레그램 없이 실행).

검증 항목
  ① 실전 1H 정예 규칙 3종 · 창구 23:30~01:00 · 동적 손절 45~90pt 동기화
  ② 5분봉 24시간 수집 유지 (본장 창구 밖에서도 진입·기록)
  ③ 1H 24시간 수집 + in_main_window(True/False) 라벨
  ④ 규칙별 판정: prevday_break · ema20_pullback · larry 각각 진입 / daily_sr 미진입
  ⑤ opened_at(YYYY-MM-DD HH:MM:SS) · in_main_window 기록 (진입·청산 모두)
  ⑥ 청산 규칙: +35pt 본절(진입+5pt), +80pt부터 고점-35pt 추적, 손절 청산
  ⑦ 기존 9컬럼 CSV 마이그레이션(기존 값 보존 + 새 컬럼 빈 값) 및 이어쓰기
  ⑧ 텔레그램 미발송 (check.sh에 전송 호출 없음 · sys.exit(1)로 조용히 종료)
  ⑨ check.sh 호출 호환: step(bars, b1h, offset, log_dir="state") 시그니처 · 요약 집계

실행: python3 tests/test_paper_sync.py
"""
import csv
import inspect
import os
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import paper_trader as pt          # noqa: E402
import nasdaq_smart_signal as bot  # noqa: E402

KST = pt.KST
PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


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
    check("정예 규칙 3종(prevday_break·ema20_pullback·larry)",
          cfg["rules"] == ("prevday_break", "ema20_pullback", "larry"), str(cfg["rules"]))
    check("실전 H1_RULES와 동일", set(cfg["rules"]) == set(bot.H1_RULES), str(bot.H1_RULES))
    check("진입 창구 23:30~01:00 (실전 H1_ENTRY_WINDOW)", tuple(cfg["window"]) == tuple(bot.H1_ENTRY_WINDOW),
          str(cfg["window"]))
    for h, m, want in ((23, 29, False), (23, 30, True), (0, 15, True), (1, 0, True), (1, 1, False), (15, 0, False)):
        got = pt.in_entry_window(datetime(2026, 12, 3, h, m, tzinfo=KST), cfg["window"])
        check(f"창구 판정 {h:02d}:{m:02d} → {want}", got == want, str(got))
    check("동적 손절 하한 45pt", pt.sl_pts_of(10.0) == 45.0, str(pt.sl_pts_of(10.0)))
    check("동적 손절 상한 90pt", pt.sl_pts_of(200.0) == 90.0, str(pt.sl_pts_of(200.0)))
    live_formula = lambda a: min(90.0, max(45.0, float(round(float(a) * 1.1))))  # noqa: E731
    check("동적 손절 = 실전 공식 min(90,max(45,round(ATR×1.1)))",
          all(pt.sl_pts_of(a) == live_formula(a) for a in (10, 30, 45, 50, 55, 70, 90, 200)),
          f"{pt.sl_pts_of(55.0)} vs {live_formula(55)}")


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
                      (datetime(2026, 12, 4, 1, 3, 5, tzinfo=KST), "True")):   # 01:00 봉 마감 3분 뒤 폴링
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
    print("\n[④] 1H 3종 정예 규칙별 판정 · daily_sr 미진입")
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
        # daily_sr 은 정예에서 제외 → 같은 봉이어도 미진입
        p("_live_cfg", lambda: _cfg_with(("daily_sr",)))
        ldir = _tmp()
        st = pt.step([], _bars_ema20_pullback(now), 0.0, log_dir=ldir, now=now)
        cases.append(("daily_sr", st))
    finally:
        p.restore()
    for rule, st in cases:
        ev = [e for e in st["events"] if e["type"] == "OPEN"]
        if rule == "daily_sr":
            check("daily_sr 단독 ON → 미진입(정예 아님)", len(ev) == 0, str(st["events"]))
        else:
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
        # +40pt 도달 → 본절 이동(진입 +5pt)
        bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ep + 10, "high": ep + 40,
                     "low": ep + 8, "close": ep + 30, "volume": 100})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now + timedelta(hours=1))
        check("+35pt 도달 → 본절 이동(진입+5pt)", abs(st["pos_1h"]["sl"] - (ep + 5.0)) < 1e-9, str(st.get("pos_1h")))
        check("본절 플래그 기록", st["pos_1h"].get("be") is True, str(st.get("pos_1h")))
        # +100pt 도달 → 고점 -35pt 추적
        bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ep + 72, "high": ep + 100,
                     "low": ep + 70, "close": ep + 95, "volume": 100})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now + timedelta(hours=2))
        check("+80pt 이후 고점-35pt 추적", abs(st["pos_1h"]["sl"] - (ep + 65.0)) < 1e-9, str(st.get("pos_1h")))
        # 추적 손절선 이탈 → 청산
        trail_sl = st["pos_1h"]["sl"]
        bars.append({"dt": bars[-1]["dt"] + timedelta(hours=1), "open": ep + 80, "high": ep + 82,
                     "low": trail_sl - 5, "close": ep + 70, "volume": 100})
        st = pt.step([], bars, 0.0, log_dir=ldir, now=now + timedelta(hours=3))
        rows = _rows(ldir)
        check("추적 손절선 청산", st["pos_1h"] is None and len(rows) == 1, str(rows))
        check("청산가 = 추적 손절선", rows and abs(float(rows[0]["exit"]) - trail_sl) < 1e-9, str(rows))
        check("1H 청산 행 opened_at/in_main_window", rows and rows[0]["opened_at"] == "2026-12-03 23:35:05"
              and rows[0]["in_main_window"] == "True", str(rows))
        check("1H 순손익 = +65pt - 0.5pt 수수료", rows and abs(float(rows[0]["pnl_pt"]) - 64.5) < 1e-9, str(rows))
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


def main():
    print("=== 모의투자 24시간 수집 · 실전 1H 동기화 검증 ===")
    test_live_sync()
    test_5m_24h_collection()
    test_1h_24h_and_window_label()
    test_rules()
    test_open_time_and_exit_rules()
    test_csv_migration()
    test_no_telegram()
    test_compat()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
