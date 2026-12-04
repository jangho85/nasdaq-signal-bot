#!/usr/bin/env python3
"""2026-12-03 운영 버그 수정 검증 (네트워크/텔레그램 없이 실행).

검증 항목
  ① 자정 이후(00:00~06:00) 청산도 같은 세션 손익으로 집계 (서킷브레이커·/결산)
  ② 1H 신규 진입 창구 23:30~00:59 KST (C안: 01:00 정각 00시봉 진입 제외)
  ③ 업데이트 받은 새 코드가 문법 오류면 직전 커밋으로 즉시 복구 + 같은 불량 커밋 재수신 안 함
  ④ live_position.json 동기화: 최신 스냅샷만, 실패 시 재시도, 이후 상태 변경과 분리
  ⑤ 1H 진입·청산 매매일지에 rule= 기록

실행: python3 tests/test_runtime_fixes.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import nasdaq_smart_signal as bot  # noqa: E402

KST = bot.KST
PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


class Patch:
    """bot 모듈 속성 임시 교체."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


# ---------------------------------------------------------------- ①
def test_session_split():
    print("\n[①] 자정 넘긴 청산의 세션 집계")
    rows = [
        {"ts": datetime(2026, 12, 2, 23, 45, tzinfo=KST), "pnl": -25.0},   # 12-02 세션
        {"ts": datetime(2026, 12, 3, 0, 20, tzinfo=KST), "pnl": -30.0},    # 12-02 세션 (자정 이후)
        {"ts": datetime(2026, 12, 3, 5, 59, tzinfo=KST), "pnl": -10.0},    # 12-02 세션 (06:00 전)
        {"ts": datetime(2026, 12, 3, 6, 1, tzinfo=KST), "pnl": 40.0},      # 12-03 세션
    ]
    now = datetime(2026, 12, 3, 0, 30, tzinfo=KST)  # 12-02 세션 진행 중
    day, wk = bot._split_day_week(rows, now)
    check("00:30 기준 '오늘'에 23:45·00:20 청산 모두 포함", {-25.0, -30.0} <= {r["pnl"] for r in day} and 40.0 not in {r["pnl"] for r in day}, str(day))
    now2 = datetime(2026, 12, 3, 5, 59, 30, tzinfo=KST)
    day2, _ = bot._split_day_week(rows, now2)
    check("05:59 기준 06:00 이전 청산까지 같은 세션", len(day2) == 3, str(day2))
    now3 = datetime(2026, 12, 3, 22, 0, tzinfo=KST)
    day3, _ = bot._split_day_week(rows, now3)
    check("다음 세션(12-03 22:00)에는 06:01 청산만", [r["pnl"] for r in day3] == [40.0], str(day3))
    # 월요일 00:30 청산은 직전 주(금요일 세션 연장) 손익
    mon_rows = [{"ts": datetime(2026, 12, 7, 0, 30, tzinfo=KST), "pnl": -20.0}]  # 2026-12-07 = 월요일
    _, wk_mon = bot._split_day_week(mon_rows, datetime(2026, 12, 7, 22, 0, tzinfo=KST))
    check("월 00:30 청산은 새 주가 아니라 지난 주 집계", wk_mon == [], str(wk_mon))
    _, wk_prev = bot._split_day_week(mon_rows, datetime(2026, 12, 7, 1, 0, tzinfo=KST))
    check("월 01:00(지난 주 세션 진행 중)에는 지난 주에 포함", len(wk_prev) == 1, str(wk_prev))

    # 서킷브레이커: -25 + -30 = -55pt × 26,800 = -1,474,000원 → 한도 140만원이면 발동해야 함
    p = Patch()
    sent = []
    try:
        p("_read_exit_rows", lambda path=None: rows)
        p("DAILY_LOSS_LIMIT_KRW", 1_400_000)
        p("WEEKLY_LOSS_LIMIT_KRW", 0)
        p("send_reliable", lambda m, s, reply_markup=None: sent.append(m) or True)
        p("save_bot_state", lambda s: None)
        st = {}
        bot.check_loss_circuit(st, datetime(2026, 12, 3, 0, 30, tzinfo=KST))
    finally:
        p.restore()
    check("00:20 손절 포함 일일 손실한도 잠금 발동", st.get("risk_lock_day") == "2026-12-02" and len(sent) == 1, f"{st} {sent}")


# ---------------------------------------------------------------- ②
def test_1h_window():
    print("\n[②] 1H 신규 진입 창구 23:30~00:59 (C안: 01:00 진입 없음)")
    cases = [((23, 29), False), ((23, 30), True), ((0, 0), True), ((0, 59), True),
             ((1, 0), False), ((1, 1), False), ((1, 30), False), ((22, 30), False)]
    for (h, m), want in cases:
        got = bot.in_1h_entry_window(datetime(2026, 12, 3, h, m, 5, tzinfo=KST))
        check(f"{h:02d}:{m:02d} → {'허용' if want else '차단'}", got == want, f"got={got}")


# ---------------------------------------------------------------- ③
def _git(cwd, *args):
    return subprocess.check_output(["git", "-C", cwd, *args], text=True, stderr=subprocess.DEVNULL).strip()


def test_update_rollback():
    print("\n[③] 업데이트 문법 오류 → 직전 커밋 복구")
    if not shutil.which("git"):
        check("git 설치", False, "git 없음")
        return
    tmp = tempfile.mkdtemp(prefix="nqbot_upd_")
    p = Patch()
    sent = []
    execs = []
    real_execv = bot.os.execv
    try:
        origin = os.path.join(tmp, "origin.git")
        work = os.path.join(tmp, "work")
        dev = os.path.join(tmp, "dev")
        subprocess.check_call(["git", "init", "-q", "--bare", "-b", "main", origin])
        subprocess.check_call(["git", "clone", "-q", origin, dev], stderr=subprocess.DEVNULL)
        for c in (dev,):
            _git(c, "config", "user.email", "t@t")
            _git(c, "config", "user.name", "t")
        with open(os.path.join(dev, "nasdaq_smart_signal.py"), "w") as f:
            f.write("x = 1\n")
        _git(dev, "add", ".")
        _git(dev, "commit", "-qm", "good")
        _git(dev, "push", "-q", "origin", "HEAD:main")
        subprocess.check_call(["git", "clone", "-q", origin, work], stderr=subprocess.DEVNULL)
        good = _git(work, "rev-parse", "HEAD")
        with open(os.path.join(dev, "nasdaq_smart_signal.py"), "w") as f:
            f.write("def broken(:\n")
        _git(dev, "commit", "-qam", "broken")
        _git(dev, "push", "-q", "origin", "HEAD:main")
        bad = _git(dev, "rev-parse", "HEAD")

        p("BASE_DIR", work)
        p("BACKUP_DIR", os.path.join(work, "backups"))
        p("send_telegram", lambda m, reply_markup=None: sent.append(m) or True)
        p("backup_current_script", lambda: None)
        bot._BAD_UPDATE_REV[0] = ""
        bot.os.execv = lambda *a: execs.append(a)
        bot.check_and_auto_update(force=True)
        head = _git(work, "rev-parse", "HEAD")
        with open(os.path.join(work, "nasdaq_smart_signal.py")) as f:
            body = f.read()
        check("불량 커밋 후 HEAD가 직전 정상 커밋", head == good, f"head={head[:7]} good={good[:7]}")
        check("디스크 코드도 정상 버전", body == "x = 1\n", repr(body))
        check("재시작(execv) 안 함", not execs)
        check("업데이트 거부 알림 발송", any("업데이트 거부" in m and bad[:7] in m for m in sent), str(sent))
        check("불량 커밋 기억", bot._BAD_UPDATE_REV[0] == bad)
        sent.clear()
        bot.check_and_auto_update(force=True)
        check("같은 불량 커밋은 다시 받지 않음", _git(work, "rev-parse", "HEAD") == good and any("이미 거부" in m for m in sent), str(sent))

        # 정상 커밋이 오면 다시 업데이트(execv) 진행
        with open(os.path.join(dev, "nasdaq_smart_signal.py"), "w") as f:
            f.write("x = 2\n")
        _git(dev, "commit", "-qam", "fixed")
        _git(dev, "push", "-q", "origin", "HEAD:main")
        fixed = _git(dev, "rev-parse", "HEAD")
        bot.check_and_auto_update(force=True)
        check("수정 커밋은 정상 반영 후 재시작", _git(work, "rev-parse", "HEAD") == fixed and len(execs) == 1)
    finally:
        bot.os.execv = real_execv
        bot._BAD_UPDATE_REV[0] = ""
        p.restore()
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- ④
def test_position_sync():
    print("\n[④] live_position.json 동기화")
    p = Patch()
    uploads = []
    fail_first = [2]
    gate = threading.Event()

    def fake_put(tok, snap):
        gate.wait(5)
        if fail_first[0] > 0:
            fail_first[0] -= 1
            uploads.append(("FAIL", snap["active_5m"]))
            return False
        uploads.append(("OK", snap["active_5m"]))
        return True

    saved_cfg = dict(bot._CFG)
    try:
        bot._CFG["GITHUB_TOKEN"] = "test-token"
        p("_put_live_position", fake_put)
        p("_SYNC_RETRY_DELAYS", (0.05, 0.05, 0.05, 0.05))
        live = {"active_5m": {"dir": "LONG", "sl": 1.0}, "active_1h": None}
        bot.sync_live_position_async(live)
        live["active_5m"]["sl"] = 999.0  # 호출 이후 원본 변경 → 업로드 내용에 영향 없어야 함
        bot.sync_live_position_async({"active_5m": {"dir": "LONG", "sl": 2.0}, "active_1h": None})
        bot.sync_live_position_async({"active_5m": None, "active_1h": None})   # 최신 = 청산
        gate.set()
        deadline = time.time() + 5
        while time.time() < deadline and not any(u[0] == "OK" for u in uploads):
            time.sleep(0.02)
        time.sleep(0.2)
    finally:
        p.restore()
        bot._CFG.clear()
        bot._CFG.update(saved_cfg)
    oks = [u for u in uploads if u[0] == "OK"]
    check("실패 후 재시도로 결국 업로드 성공", len(oks) >= 1, str(uploads))
    check("마지막으로 올라간 것은 최신 스냅샷(청산 상태)", bool(oks) and oks[-1][1] is None and uploads[-1][0] == "OK", str(uploads))
    check("원본 dict 변경(sl=999)이 업로드에 섞이지 않음", all((u[1] or {}).get("sl") != 999.0 for u in uploads), str(uploads))


# ---------------------------------------------------------------- ⑤
def _bars_prevday_breakout(now_kst):
    """전일 고점 돌파(rule=prevday_break)가 나도록 만든 합성 1H 봉 (마감된 봉만)."""
    last_open = now_kst.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    n = 120
    bars = []
    for i in range(n):
        dt = last_open - timedelta(hours=n - 1 - i)
        base = 20_000.0 + i * 3.0
        bars.append({"dt": dt, "open": base - 1, "high": base + 2, "low": base - 3, "close": base, "volume": 100})
    sess = lambda b: (b["dt"] - timedelta(hours=8)).date()
    today = sess(bars[-1])
    prev_hi = max(b["high"] for b in bars if sess(b) < today and sess(b) == max(sess(x) for x in bars if sess(x) < today))
    for b in bars:
        if sess(b) == today:
            b["open"], b["high"], b["low"], b["close"] = prev_hi - 8, prev_hi - 2, prev_hi - 12, prev_hi - 5
    last = bars[-1]
    last["open"], last["low"], last["close"], last["high"] = prev_hi - 6, prev_hi - 8, prev_hi + 6, prev_hi + 8
    return bars


def test_1h_rule_logging():
    print("\n[⑤] 1H 매매일지 rule 기록")
    now = datetime(2026, 12, 3, 0, 0, 30, tzinfo=KST)  # 목 00:00 → 수요일 밤 세션
    bars = _bars_prevday_breakout(now)
    logs = []
    p = Patch()
    try:
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"])
        p("send_reliable", lambda m, s, reply_markup=None: True)
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 38.5)
        p("get_past_daily_sr_levels", lambda d: ([], []))
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append((ev, d, k.get("note", ""))))
        st = {"active_signal": None, "active_1h_signal": None, "basis_offset": 38.5, "manual_offset": True}
        bot.process_1h_dayswing(now, st)
        entry = [l for l in logs if l[0] == "1H_ENTRY"]
        check("1H 진입 발생(전일 고점 돌파)", len(entry) == 1, str(logs))
        check("1H_ENTRY note에 rule=prevday_break", bool(entry) and entry[0][2].startswith("rule=prevday_break"), str(entry))
        check("포지션에 rule 저장", (st.get("active_1h_signal") or {}).get("rule") == "prevday_break", str(st.get("active_1h_signal")))
        # 손절 터치 → 1H_EXIT note에도 rule
        pos = st["active_1h_signal"]
        p("_live_price_and_range", lambda since: (float(pos["sl"]) - 1.0, None, None))
        bot.process_1h_dayswing(now + timedelta(minutes=5), st)
        ex = [l for l in logs if l[0] == "1H_EXIT"]
        check("1H_EXIT note에 rule=prevday_break", bool(ex) and ex[0][2] == "rule=prevday_break", str(ex))
    finally:
        p.restore()


def main():
    print("=== 운영 버그 수정 검증 (2026-12-03) ===")
    test_session_split()
    test_1h_window()
    test_update_rollback()
    test_position_sync()
    test_1h_rule_logging()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
