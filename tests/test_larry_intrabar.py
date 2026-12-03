#!/usr/bin/env python3
"""[가설 H1] 1H 래리 스톱 예약 모드 검증 (네트워크/텔레그램 없이 실행).

  ① 래리 스톱 가격 계산 (당봉 시가 ± 0.5×직전봉 레인지, 손절 ATR×1.1 · 45~90pt)
  ② 플래그 OFF(기본)면 기존 동작 그대로 (예약 함수 호출 안 함)
  ③ 플래그 ON: 23시봉 시작 후 예약 알림(여유폭 포함) + PENDING 추적
  ④ PENDING → 체결 시 OPEN / 봉 마감까지 미체결이면 취소
  ⑤ 이미 스톱을 지난 경우 추격 금지, 23·00시봉 외에는 예약 안 함
  ⑥ 비교표 생성기(backtest_larry_intrabar.py)가 CSV 로 기존안·신규안 표를 낸다

실행: python3 tests/test_larry_intrabar.py
"""
import csv
import io
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_larry_intrabar as bt  # noqa: E402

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
    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def uptrend_bars(forming_open_dt, n=120, step=3.0):
    """forming_open_dt 직전까지 마감봉 n개(완만한 상승) + 진행 중 봉 1개."""
    bars = []
    for i in range(n):
        dt = forming_open_dt - timedelta(hours=n - i)
        base = 20_000.0 + i * step
        bars.append({"dt": dt, "open": base - 2, "high": base + 6, "low": base - 6, "close": base, "volume": 100})
    last_c = bars[-1]["close"]
    bars.append({"dt": forming_open_dt, "open": last_c + 1, "high": last_c + 3, "low": last_c - 1, "close": last_c + 2, "volume": 50})
    return bars


def test_levels():
    print("\n[①] 래리 스톱 가격 계산")
    lv = bot.larry_stop_levels(20_000.0, 20_050.0, 20_010.0, 1, 50.0)
    check("롱 스톱 = 시가 + 0.5×40 = 20,020", lv and lv["dir"] == "LONG" and lv["stop"] == 20_020.0, str(lv))
    check("롱 손절 = 스톱 - 55pt (ATR 50×1.1)", lv and lv["sl"] == 19_965.0 and lv["sl_pts"] == 55.0, str(lv))
    lv2 = bot.larry_stop_levels(20_000.0, 20_050.0, 20_010.0, -1, 20.0)
    check("숏 스톱 = 시가 - 20, 손절 최소 45pt", lv2 and lv2["dir"] == "SHORT" and lv2["stop"] == 19_980.0 and lv2["sl"] == 20_025.0, str(lv2))
    check("손절 상한 90pt", bot.h1_sl_pts(200.0) == 90.0)
    check("레인지 0 이면 신호 없음", bot.larry_stop_levels(1.0, 5.0, 5.0, 1, 50.0) is None)


def common_patches(p, bars, live, sent, logs):
    p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
    p("fetch_latest_price", lambda prefer_source=None: live)
    p("send_reliable", lambda m, s, reply_markup=None: sent.append(m) or True)
    p("save_bot_state", lambda s: None)
    p("queue_entry_chart", lambda *a, **k: None)
    p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 38.5)
    p("get_past_daily_sr_levels", lambda d: ([], []))
    p("_cl_active", lambda: False)
    p("_risk_locked", lambda s, n: False)
    p("log_trade_event", lambda ev, d, px, st, **k: logs.append((ev, d, px, k.get("note", ""))))


def base_state():
    return {"active_signal": None, "active_1h_signal": None, "basis_offset": 38.5, "manual_offset": True}


def test_flag_off():
    print("\n[②] 플래그 OFF(기본) → 기존 동작")
    check("UPG['larry_intrabar'] 기본값 False", bot.UPG.get("larry_intrabar") is False)
    now = datetime(2026, 12, 2, 23, 31, 0, tzinfo=KST)
    bars = uptrend_bars(now.replace(minute=0, second=0))
    p, sent, logs, called = Patch(), [], [], []
    try:
        common_patches(p, bars, bars[-1]["close"], sent, logs)
        p("_arm_larry_stop", lambda n, s: called.append(1) or False)
        bot.process_1h_dayswing(now, base_state())
    finally:
        p.restore()
    check("OFF 에서는 스톱 예약 함수 호출 없음", not called)
    check("OFF 에서는 1H_STOP_ORDER 기록 없음", not any(l[0] == "1H_STOP_ORDER" for l in logs), str(logs))


def arm(now, live, bars=None):
    bars = bars or uptrend_bars(now.replace(minute=0, second=0))
    p, sent, logs = Patch(), [], []
    st = base_state()
    saved_flag = bot.UPG["larry_intrabar"]
    try:
        bot.UPG["larry_intrabar"] = True
        common_patches(p, bars, live, sent, logs)
        bot.process_1h_dayswing(now, st)
    finally:
        bot.UPG["larry_intrabar"] = saved_flag
        p.restore()
    return st, sent, logs, bars


def test_arm_and_track():
    print("\n[③④] 플래그 ON: 예약 → 체결 / 미체결 취소")
    now = datetime(2026, 12, 2, 23, 30, 20, tzinfo=KST)  # 수요일 밤
    bars = uptrend_bars(now.replace(minute=0, second=0))
    prev, forming = bars[-2], bars[-1]
    want_stop = bot.round_tick(forming["open"] + 0.5 * (prev["high"] - prev["low"]))
    st, sent, logs, _ = arm(now, forming["close"], bars)
    pos = st.get("active_1h_signal") or {}
    check("PENDING 포지션 생성", pos.get("status") == "PENDING" and pos.get("rule") == "larry_stop", str(pos))
    check("스톱 = 당봉 시가 + 0.5×직전봉 레인지", pos.get("entry") == want_stop, f"{pos.get('entry')} vs {want_stop}")
    check("유효시각 = 봉 마감 00:00", pos.get("expires_at") == datetime(2026, 12, 3, 0, 0, tzinfo=KST).timestamp())
    msg = next((m for m in sent if "래리 스톱 예약" in m), "")
    check("예약 알림 발송 + 여유폭 문구", "⚠️ 필요 여유폭: 최소 -" in msg and "00:00까지" in msg, msg)
    check("매매일지 1H_STOP_ORDER rule=larry_stop", any(l[0] == "1H_STOP_ORDER" and l[3].startswith("rule=larry_stop") for l in logs), str(logs))
    check("같은 봉 재예약 방지 키 기록", st.get("last_larry_arm_bar") == now.replace(minute=0, second=0).isoformat())
    if msg:
        print("    ---- 예약 알림 ----\n    " + msg.replace("\n", "\n    "))

    # ---- 이하 PENDING 추적: 1분봉(_tv_fetch_timed)을 합성해 넣는다
    def m1(t0, n, fn):
        base = t0 - (t0 % 60)
        return [{"dt": datetime.fromtimestamp(base + 60 * k, KST), "open": fn(k), "high": fn(k) + 1, "low": fn(k) - 1, "close": fn(k), "volume": 1}
                for k in range(n)]

    def track(pend, bars_1m, live_rng=None):
        p, sent_t, logs_t = Patch(), [], []
        st_t = {**st, "active_1h_signal": dict(pend), "last_1h_trade_date": ""}
        try:
            common_patches(p, bars, forming["close"], sent_t, logs_t)
            p("_tv_fetch_timed", lambda tf, cnt, sym=None: (bars_1m, "OANDA:NAS100USD"))
            if live_rng:
                p("_live_price_and_range", live_rng)
            bot.process_1h_dayswing(now + timedelta(minutes=10), st_t)
        finally:
            p.restore()
        return st_t, sent_t, logs_t

    t_now = time.time()
    live_pend = dict(pos, created_at=t_now - 600, expires_at=t_now + 1800)
    # 예약 5분 뒤 스톱 터치 → 체결
    st_fill, sent2, logs2 = track(live_pend, m1(t_now - 600, 11, lambda k: want_stop - 20 + (25 if k == 5 else 0)))
    pf = st_fill.get("active_1h_signal") or {}
    check("스톱 터치 → OPEN 전환", pf.get("status") == "OPEN" and pf.get("peak") == want_stop, str(pf))
    check("체결 시 오늘 1H 1회 소진 기록", st_fill.get("last_1h_trade_date") == "2026-12-02", st_fill.get("last_1h_trade_date"))
    check("1H_FILLED 기록 (확인 요청 없음)", any(l[0] == "1H_FILLED" and "arm_minute" not in l[3] for l in logs2), str(logs2))
    check("체결 분봉부터 손절 판정(last_chk = 체결 분)", pf.get("last_chk") == pf.get("filled_at"), str(pf))

    # 예약 분봉에서만 닿음 → 체결로 보되 HTS 확인 요청 + 버튼
    st_arm, sent_arm, logs_arm = track(live_pend, m1(t_now - 600, 11, lambda k: want_stop - 20 + (25 if k == 0 else 0)))
    check("예약 직후 같은 분 터치 → OPEN + HTS 확인 요청",
          (st_arm.get("active_1h_signal") or {}).get("status") == "OPEN" and any("HTS 체결 여부를 확인" in m for m in sent_arm), str(sent_arm))

    # 체결 후엔 기존 1H 추적 로직(손절)으로 넘어간다
    p, sent3, logs3 = Patch(), [], []
    try:
        common_patches(p, bars, forming["close"], sent3, logs3)
        p("_live_price_and_range", lambda since: (float(pf["sl"]) - 1.0, None, None))
        bot.process_1h_dayswing(now + timedelta(minutes=20), st_fill)
    finally:
        p.restore()
    check("OPEN 이후 손절 → 1H_EXIT rule=larry_stop", any(l[0] == "1H_EXIT" and l[3] == "rule=larry_stop" for l in logs3), str(logs3))

    # 미체결 취소 (유효시각 경과 · 1분봉으로 미도달 확인됨)
    exp_pend = dict(pos, created_at=t_now - 4000, expires_at=t_now - 2200)
    st_exp, sent4, logs4 = track(exp_pend, m1(t_now - 4000, 66, lambda k: want_stop - 20))
    check("봉 마감까지 미체결 → 취소", st_exp.get("active_1h_signal") is None and any(l[0] == "1H_EXPIRED" and "unverified" not in l[3] for l in logs4), str(logs4))
    check("미체결이면 오늘 1H 기회 유지(다음 봉 재예약 가능)", st_exp.get("last_1h_trade_date") in (None, ""), str(st_exp.get("last_1h_trade_date")))

    # 유효시각 '이후'의 터치는 체결이 아니다
    st_late, _, logs_late = track(exp_pend, m1(t_now - 4000, 66, lambda k: want_stop - 20 + (25 if k >= 35 else 0)))
    check("봉 마감 후 터치는 체결 아님 → 취소", st_late.get("active_1h_signal") is None and not any(l[0] == "1H_FILLED" for l in logs_late), str(logs_late))

    # 시세 끊김으로 확인 불가 → 만료하되 오늘 1H 잠금 + 확인 요청
    st_unk, sent_unk, logs_unk = track(exp_pend, [])
    check("시세 없이 만료 → 확인 요청 + 오늘 1H 잠금(2계약 방지)",
          st_unk.get("active_1h_signal") is None and st_unk.get("last_1h_trade_date") == "2026-12-02"
          and any("확인 필요" in m for m in sent_unk), str(sent_unk))


def test_guards():
    print("\n[⑤] 추격 금지 · 예약 시간대")
    now = datetime(2026, 12, 2, 23, 30, 20, tzinfo=KST)
    bars = uptrend_bars(now.replace(minute=0, second=0))
    st, sent, logs, _ = arm(now, bars[-1]["open"] + 500.0, bars)
    check("현재가가 이미 스톱 위 → 예약 안 함", st.get("active_1h_signal") is None and not any(l[0] == "1H_STOP_ORDER" for l in logs), str(logs))
    now0 = datetime(2026, 12, 3, 0, 0, 20, tzinfo=KST)
    st0, _, logs0, _ = arm(now0, None or uptrend_bars(now0.replace(minute=0, second=0))[-1]["close"])
    check("00시봉 00:00 예약", (st0.get("active_1h_signal") or {}).get("status") == "PENDING", str(logs0))
    st_none, _, logs_none, _ = arm(now, None, bars)
    check("시세 일시 실패 → 키 미기록(다음 주기 재시도)", st_none.get("last_larry_arm_bar") in (None, "") and st_none.get("active_1h_signal") is None, str(st_none))
    # 종가 규칙(전일 고점 돌파)이 같은 주기에 먼저 판정되고, 진입했으면 래리 예약은 하지 않는다
    import test_runtime_fixes as rf
    now_pb = datetime(2026, 12, 3, 0, 0, 30, tzinfo=KST)
    pb_done = rf._bars_prevday_breakout(now_pb)
    pb_forming = dict(pb_done[-1], dt=now_pb.replace(minute=0, second=0), open=pb_done[-1]["close"])
    st_pb, _, logs_pb, _ = arm(now_pb, pb_done[-1]["close"], pb_done + [pb_forming])
    check("ON 에서도 종가 규칙(전일 고저) 먼저 판정 · 래리 예약 생략",
          (st_pb.get("active_1h_signal") or {}).get("rule") == "prevday_break" and not any(l[0] == "1H_STOP_ORDER" for l in logs_pb), str(logs_pb))
    now1 = datetime(2026, 12, 3, 1, 0, 20, tzinfo=KST)
    st1, _, logs1, _ = arm(now1, uptrend_bars(now1.replace(minute=0, second=0))[-1]["close"])
    check("01시봉은 예약 안 함(창구 01:00 마감)", not any(l[0] == "1H_STOP_ORDER" for l in logs1), str(logs1))


def _synth_csvs(days=60):
    """1분봉을 먼저 만들고 1시간봉으로 묶는다(두 CSV가 서로 일치)."""
    import math
    start = datetime(2026, 9, 1, 0, 0, tzinfo=KST)
    m_rows, h_rows, price = [], [], 20_000.0
    for hi in range(24 * days):
        h0 = start + timedelta(hours=hi)
        drift = 4.0 * math.sin(hi / 37.0) + 1.5 + (30.0 if h0.hour in (23, 0) else 0.0)
        o = price
        hh, ll = -1e9, 1e9
        for k in range(60):
            a = o + drift * k / 60.0
            b = o + drift * (k + 1) / 60.0
            wig = 9.0 * math.sin((hi * 60 + k) / 3.0)
            mh, ml = max(a, b) + abs(wig), min(a, b) - abs(wig) * 0.8
            hh, ll = max(hh, mh), min(ll, ml)
            m_rows.append([(h0 + timedelta(minutes=k)).strftime("%Y-%m-%d %H:%M:%S"), a, mh, ml, b, 1])
        c = o + drift
        h_rows.append([h0.strftime("%Y-%m-%d %H:%M:%S"), o, hh, ll, c, 60])
        price = c
    paths = []
    for rows in (h_rows, m_rows):
        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "open", "high", "low", "close", "volume"])
            w.writerows(rows)
        paths.append(path)
    return paths


def test_backtest_tool():
    print("\n[⑥] 비교표 생성기")
    h_path, m_path = _synth_csvs()
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            a0, b0 = bt.main([h_path, "--from", "2026-10-01"])
        out0 = buf.getvalue()
        buf = io.StringIO()
        with redirect_stdout(buf):
            a1, b1 = bt.main([h_path, "--from", "2026-10-01", "--lower", m_path])
        out1 = buf.getvalue()
        bars = bt.load_csv(h_path)
        bt.prepare(bars)
        b_no_lower = bt.strat_b(bars, 0, len(bars), None)
    finally:
        os.remove(h_path)
        os.remove(m_path)
    check("하위 봉 없이도 기존·신규 모두 거래 발생", a0.get("n", 0) > 0 and b0.get("n", 0) > 0, f"A={a0.get('n')} B={b0.get('n')}")
    check("하위 봉 없으면 23:30 판정 봉 제외 안내", "판정에서 뺐습니다" in out0, out0)
    check("하위 봉 없으면 B 에 23시봉 거래 없음", all(t["dt"].hour != 23 for t in b_no_lower), str([t["dt"] for t in b_no_lower][:5]))
    check("하위 봉(--lower) 사용 시 표 생성", a1.get("n", 0) > 0 and b1.get("n", 0) > 0 and "판정에서 뺐습니다" not in out1, out1)
    check("표에 원화 순손익(수수료 차감)", "원 |" in out1 and "순손익" in out1, out1)
    check("세션당 1회 원칙", all(v <= 1 for v in _per_session(bt.strat_b)), "")
    print("    " + out1.replace("\n", "\n    "))


def _per_session(fn, path=None):
    # 합성 데이터에서 세션별 거래 수 (1 이하여야 함)
    start = datetime(2026, 9, 1, 0, 0, tzinfo=KST)
    bars, price = [], 20_000.0
    for i in range(24 * 40):
        dt = start + timedelta(hours=i)
        o = price
        c = price + (25.0 if dt.hour in (23, 0) else 1.0)
        bars.append({"dt": dt, "open": o, "high": c + 30.0, "low": o - 5.0, "close": c, "volume": 1.0})
        price = c
    bt.prepare(bars)
    cnt = {}
    for t in fn(bars, 0, len(bars)):
        k = bt.sess_of(t["dt"])
        cnt[k] = cnt.get(k, 0) + 1
    return cnt.values() or [0]


def main():
    print("=== [가설 H1] 1H 래리 스톱 예약 모드 검증 ===")
    test_levels()
    test_flag_off()
    test_arm_and_track()
    test_guards()
    test_backtest_tool()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
