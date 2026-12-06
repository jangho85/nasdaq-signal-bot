#!/usr/bin/env python3
"""정각 시그널 지연 제거 검증 (2026-12-06 · perf/1h-signal-latency).

23:30·00:00 1H 봉 마감 순간에 몰리던 네트워크 대기를 없애는 3가지 변경만 검증한다.
  ① 사전 워밍업 — 23:25~23:29 / 23:55~23:59 에 일봉 지지·저항(180봉)과
     60분봉 1,600봉(바닥 숏 차단용 20세션 저가)을 미리 받아 캐시 → 정각 판정 네트워크 0회
  ② 텔레그램 getUpdates 전용 스레드 + 큐 — 메인 루프는 queue.get_nowait() 로 블로킹 0ms
  ③ 정각 창구(23:29~23:31 · 23:59~00:01) 비필수 동기 호출(오프셋 갱신 등) 스킵

전략(G1 진입·청산 수식)은 건드리지 않았다 — 워밍업 값이 나중에 계산한 값과 100% 같음을 봉으로 대조한다.

실행: python3 tests/test_latency_perf.py
"""
import json
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta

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
    """bot 모듈 속성 임시 교체 (다른 테스트와 같은 방식)."""

    def __init__(self):
        self.saved = {}

    def __call__(self, name, val):
        if name not in self.saved:
            self.saved[name] = getattr(bot, name)
        setattr(bot, name, val)

    def restore(self):
        for k, v in self.saved.items():
            setattr(bot, k, v)


def B(dt, o, h, l, c, v=100.0):
    return {"dt": dt, "open": o, "high": h, "low": l, "close": c, "volume": v}


def clear_caches():
    bot._DAILY_SR_CACHE.clear()
    bot._DAILY_SR_FAIL_TS.clear()
    bot._H1_CTX_CACHE.clear()
    bot._WARMUP_ATTEMPT_TS.clear()


def daily_bars(n=200, end=date(2026, 12, 4)):
    """end 이전 n일치 일봉 — 2-2 스윙 고·저가 섞이도록 파형으로 만든다."""
    out = []
    start = end - timedelta(days=n)
    for i in range(n):
        d = start + timedelta(days=i)
        if d >= end:
            break
        base = 20000.0 + 40.0 * ((i * 7) % 11) - 200.0 * (i % 3)
        hi = base + (25.0 if i % 5 == 0 else 5.0)
        lo = base - (25.0 if i % 7 == 0 else 5.0)
        out.append(B(datetime(d.year, d.month, d.day, tzinfo=KST), base, hi, lo, base + 1.0))
    return out


def hourly_bars(n=1600, end=datetime(2026, 12, 4, 23, tzinfo=KST)):
    """end(마지막 봉 시작 시각)까지 1시간봉 n개 — 마지막 23:00봉은 00:00 에 닫힌다."""
    start = end - timedelta(hours=n - 1)
    out = []
    for i in range(n):
        dt = start + timedelta(hours=i)
        base = 20000.0 + 3.0 * (i % 97) - 1.5 * (i % 13)
        out.append(B(dt, base, base + 6.0, base - (10.0 if i % 17 == 0 else 4.0), base + 1.0))
    return out


# ─────────────────────────────────────────── ① 일봉 지지·저항 캐시 워밍업
def test_warmup_daily_sr():
    print("\n[① 사전 워밍업 — 일봉 지지·저항(get_past_daily_sr_levels)]")
    clear_caches()
    calls = {"n": 0}
    bars = daily_bars()
    p = Patch()
    try:
        def fake_yahoo(interval="5m", days=5):
            calls["n"] += 1
            return [dict(b) for b in bars]
        p("fetch_yahoo_bars", fake_yahoo)

        monday = datetime(2026, 11, 30, 23, 26, tzinfo=KST)   # 평일 23:25~23:29 창구
        chk(monday.weekday() == 0, "테스트 기준일이 평일", str(monday.weekday()))
        warmed = bot.warm_1h_signal_caches(monday, {"active_1h_signal": None})
        chk("daily_sr" in warmed, "23:26 워밍업에서 daily_sr 캐시 준비", str(warmed))
        chk(calls["n"] == 1, "일봉 조회가 워밍업에서 1회만 발생", str(calls))

        s_date = bot.session_date_kst(monday)
        lv_warm = bot.get_past_daily_sr_levels(date.fromisoformat(s_date))
        chk(calls["n"] == 1, "정각 판정(캐시 적중)에서는 일봉 재조회 0회", str(calls))
        chk(bool(lv_warm[0]) and bool(lv_warm[1]), "지지·저항 레벨이 비어 있지 않음", str(lv_warm))

        # 캐시 없이 그 시점에 처음 계산한 값과 100% 같아야 한다(판정 불변)
        bot._DAILY_SR_CACHE.clear()
        lv_cold = bot.get_past_daily_sr_levels(date.fromisoformat(s_date))
        chk(lv_warm == lv_cold, "워밍업 값 == 캐시 없이 계산한 값", f"{lv_warm} vs {lv_cold}")
        chk(calls["n"] == 2, "대조용 콜드 계산은 1회 추가 조회", str(calls))
    finally:
        p.restore()


def test_warmup_h1_ctx():
    print("\n[① 사전 워밍업 — 60분봉 1,600봉(바닥 숏 차단 20세션 저가)]")
    clear_caches()
    calls = {"n": 0}
    bars = hourly_bars()
    p = Patch()
    try:
        def fake_tv(timeframe="5", count=150, symbol=bot.TV_SYMBOL):
            calls["n"] += 1
            return ([dict(b) for b in bars], "OANDA:NAS100USD")
        p("_tv_fetch_timed", fake_tv)

        mon = datetime(2026, 11, 30, 23, 26, tzinfo=KST)
        warmed = bot.warm_1h_signal_caches(mon, {"active_1h_signal": None})
        chk("h1_ctx" in warmed, "23:26 워밍업에서 1H 문맥 캐시 준비", str(warmed))
        chk(calls["n"] == 1, "60분봉 1,600봉 조회가 워밍업에서 1회", str(calls))

        s_date = bot.session_date_kst(mon)
        v_warm = bot.h1_bottom_short_levels(mon, s_date)
        chk(calls["n"] == 1, "정각 판정(23:30)에서 60분봉 재조회 0회", str(calls))
        chk(isinstance(v_warm, list) and len(v_warm) == bot.BOTTOM_SHORT_SESSIONS,
            f"20세션 저가 {bot.BOTTOM_SHORT_SESSIONS}개 확보", str(v_warm))

        # 00:00 정각에 새로 계산해도(23시봉까지 포함) 값이 같아야 한다 — 세션 저가는 08:00 경계 기준
        t_2300 = datetime(2026, 12, 1, 0, 0, 10, tzinfo=KST)
        sel = [b for b in bars if b["dt"] + timedelta(hours=1, seconds=3) <= t_2300]
        v_fresh = bot.h1_session_lows(sel)
        chk(v_warm == v_fresh, "워밍업 값 == 00:00 에 새로 계산한 20세션 저가", f"{v_warm} vs {v_fresh}")

        # 23:26 에는 23시봉이 아직 안 닫혀 22시봉까지만 쓰인다 → 워밍업이 본 봉 집합 확인
        sel_2326 = [b for b in bars if b["dt"] + timedelta(hours=1, seconds=3) <= mon]
        chk(len(sel) - len(sel_2326) == 1, "23:26 기준 22시봉까지 / 00:00 기준 23시봉까지(1봉 차)",
            f"{len(sel_2326)} vs {len(sel)}")
        chk(sel_2326[-1]["dt"].hour == 22 and sel[-1]["dt"].hour == 23,
            "워밍업 시점 마지막 마감봉은 22시봉, 00:00 판정은 23시봉",
            f"{sel_2326[-1]['dt']} / {sel[-1]['dt']}")
    finally:
        p.restore()


def test_warmup_skips():
    print("\n[① 워밍업 생략 조건]")
    clear_caches()
    calls = {"n": 0}
    p = Patch()
    try:
        def fake_yahoo(interval="5m", days=5):
            calls["n"] += 1
            return daily_bars()

        def fake_tv(timeframe="5", count=150, symbol=bot.TV_SYMBOL):
            calls["n"] += 1
            return (hourly_bars(), "OANDA:NAS100USD")
        p("fetch_yahoo_bars", fake_yahoo)
        p("_tv_fetch_timed", fake_tv)

        out = bot.warm_1h_signal_caches(datetime(2026, 11, 30, 23, 20, tzinfo=KST), {})
        chk(out == [] and calls["n"] == 0, "23:20(창구 밖)에는 아무 조회도 안 함", str((out, calls)))

        out = bot.warm_1h_signal_caches(datetime(2026, 12, 5, 23, 26, tzinfo=KST), {})
        chk(out == [] and calls["n"] == 0, "토요일(주말)에는 워밍업 안 함", str((out, calls)))

        out = bot.warm_1h_signal_caches(datetime(2026, 11, 30, 23, 26, tzinfo=KST),
                                        {"active_1h_signal": {"dir": "LONG"}})
        chk(out == [] and calls["n"] == 0, "1H 포지션 보유 중이면 워밍업 안 함", str((out, calls)))

        out1 = bot.warm_1h_signal_caches(datetime(2026, 11, 30, 23, 26, tzinfo=KST), {})
        n_after_first = calls["n"]
        out2 = bot.warm_1h_signal_caches(datetime(2026, 11, 30, 23, 27, tzinfo=KST), {})
        chk(out1 and out2 == [] and calls["n"] == n_after_first,
            "같은 세션 5분 내 재시도는 조회하지 않음", str((out1, out2, n_after_first, calls)))
        chk(n_after_first == 2, "첫 워밍업은 일봉·60분봉 각 1회", str(calls))
    finally:
        p.restore()


# ─────────────────────────────────────────── ② 텔레그램 수신 스레드 + 큐
def test_queue_processed_without_network():
    print("\n[② 큐 소비 — 메인 루프 블로킹 0ms·네트워크 0회]")
    bot._TG_UPDATE_QUEUE.queue.clear()
    sent = []
    state = {"last_update_id": 0, "risk_lock_day": "2026-12-04", "risk_lock_week": "",
             "circuit_day": "", "circuit_week": ""}
    p = Patch()
    import urllib.request as _urlreq
    real_urlopen = _urlreq.urlopen

    def boom(*a, **k):
        raise AssertionError("메인 루프가 getUpdates 를 직접 호출했습니다(스레드 분리 실패)")
    try:
        p("TELEGRAM_BOT_TOKEN", "123:testtoken")
        p("TELEGRAM_CHAT_ID", "4242")
        p("send_telegram", lambda m, reply_markup=None: sent.append(m) or True)
        p("save_bot_state", lambda s: None)
        _urlreq.urlopen = boom

        bot._TG_UPDATE_QUEUE.put_nowait(
            {"update_id": 77, "message": {"chat": {"id": "4242"}, "text": "/잠금해제"}})
        bot.poll_telegram_commands(state, ("중립", 0, ""))
        chk(state["last_update_id"] == 77, "큐에서 꺼낸 update 로 last_update_id 갱신", str(state.get("last_update_id")))
        chk(state["risk_lock_day"] == "", "/잠금해제 명령이 실제로 처리됨", str(state))
        chk(any("손실한도 잠금 해제" in m for m in sent), "처리 결과 안내 전송", str(sent)[:200])
        chk(True, "처리 경로에서 getUpdates 직접 호출 없음(예외 없이 통과)", "")

        t0 = time.perf_counter()
        for _ in range(3000):
            bot.poll_telegram_commands(state, ("중립", 0, ""))
        dt = time.perf_counter() - t0
        chk(dt < 0.5, f"빈 큐 3,000회 처리 {dt * 1000:.1f}ms (블로킹 0ms)", f"{dt:.3f}s")
    finally:
        _urlreq.urlopen = real_urlopen
        p.restore()
        bot._TG_UPDATE_QUEUE.queue.clear()


def test_poller_thread_isolated():
    print("\n[② 수신 스레드 — state 무접촉·offset 전진·재시작 시 이어받기]")
    bot._TG_UPDATE_QUEUE.queue.clear()
    calls = {"n": 0}
    p = Patch()
    try:
        p("TELEGRAM_BOT_TOKEN", "123:testtoken")
        p("TELEGRAM_CHAT_ID", "4242")
        p("TG_POLL_GAP_SEC", 0.05)

        def fake_fetch():
            calls["n"] += 1
            if calls["n"] == 1:
                return [{"update_id": 501, "message": {"chat": {"id": "4242"}, "text": "/상태"}},
                        {"update_id": 502, "message": {"chat": {"id": "4242"}, "text": "/도움"}}]
            return []
        p("_tg_fetch_updates", fake_fetch)

        state = {"last_update_id": 500}
        snapshot = json.dumps(state, sort_keys=True)
        chk(bot.start_telegram_poller(state) is True, "수신 스레드 시작", "")
        deadline = time.time() + 3.0
        while time.time() < deadline and bot._TG_UPDATE_QUEUE.qsize() < 2:
            time.sleep(0.02)
        got = []
        while not bot._TG_UPDATE_QUEUE.empty():
            got.append(bot._TG_UPDATE_QUEUE.get_nowait())
        chk([g["update_id"] for g in got] == [501, 502], "수신 update 2건이 큐에 들어감", str(got))
        chk(json.dumps(state, sort_keys=True) == snapshot, "수신 스레드가 state 를 건드리지 않음", str(state))
        chk(bot._TG_NEXT_OFFSET == 503, "큐 적재 후 offset 전진(502 다음)", str(bot._TG_NEXT_OFFSET))
        chk(bot.start_telegram_poller(state) is False, "이미 살아 있으면 중복 시작 안 함", "")
        bot.stop_telegram_poller()
        chk(bot._TG_POLL_THREAD is None, "정지 후 스레드 핸들 해제", "")

        # 재시작 시 offset 은 state 의 last_update_id 다음부터
        st2 = {"last_update_id": 900}
        p("_tg_fetch_updates", lambda: [])
        bot.start_telegram_poller(st2)
        chk(bot._TG_NEXT_OFFSET == 901, "재시작 offset = last_update_id + 1(과거 명령 재처리 없음)",
            str(bot._TG_NEXT_OFFSET))
        bot.stop_telegram_poller()
    finally:
        try:
            bot.stop_telegram_poller()
        except Exception:
            pass
        p.restore()
        bot._TG_UPDATE_QUEUE.queue.clear()


def test_net_abort_logic():
    print("\n[② 5회 연속 수신 실패 — 기존 자가 재시작 규칙 유지]")
    p = Patch()
    try:
        bot._TG_ABORT_REQUESTED = True
        bot._POLL_NET_ERR_COUNT = 5
        bot._handle_tg_net_abort({"active_1h_signal": {"dir": "LONG"}})
        chk(bot._TG_ABORT_REQUESTED is False, "포지션 보유 중이면 재시작 보류(플래그 해제)", "")

        bot._TG_ABORT_REQUESTED = True
        raised = False
        try:
            bot._handle_tg_net_abort({"active_1h_signal": None, "active_signal": None})
        except SystemExit:
            raised = True
        chk(raised, "포지션 없으면 기존처럼 즉시 종료(run.sh 재시작)", "")
    finally:
        bot._TG_ABORT_REQUESTED = False
        bot._POLL_NET_ERR_COUNT = 0
        p.restore()


# ─────────────────────────────────────────── ③ 정각 창구 비필수 호출 스킵
def test_pinch_window():
    print("\n[③ 정각 창구(23:29~23:31 · 23:59~00:01) 판정]")
    inside = [(23, 29), (23, 30), (23, 31), (23, 59), (0, 0), (0, 1)]
    outside = [(23, 28), (23, 32), (23, 58), (0, 2), (12, 0), (22, 30), (1, 0)]
    bad_in = [t for t in inside if not bot.in_signal_pinch(datetime(2026, 11, 30, t[0], t[1], tzinfo=KST))]
    bad_out = [t for t in outside if bot.in_signal_pinch(datetime(2026, 11, 30, t[0], t[1], tzinfo=KST))]
    chk(bad_in == [], "23:29·23:30·23:31·23:59·00:00·00:01 은 창구 안", str(bad_in))
    chk(bad_out == [], "23:28·23:32·23:58·00:02·12:00·22:30·01:00 은 창구 밖", str(bad_out))
    # 자정 경계: 23:59 → 00:00 이 하나의 연속 창구
    chk(bot.in_signal_pinch(datetime(2026, 12, 1, 23, 59, tzinfo=KST))
        and bot.in_signal_pinch(datetime(2026, 12, 2, 0, 0, tzinfo=KST)),
        "자정을 걸친 창구가 이어짐", "")


def test_strategy_untouched_after_warmup():
    print("\n[③ 워밍업 후 G1 판정 경로 — 네트워크 0회로 daily_sr·바닥 숏 판정]")
    clear_caches()
    net = {"n": 0}
    bars = hourly_bars(n=1600)
    p = Patch()
    try:
        def fake_yahoo(interval="5m", days=5):
            net["n"] += 1
            return daily_bars()

        def fake_tv(timeframe="5", count=150, symbol=bot.TV_SYMBOL):
            net["n"] += 1
            return ([dict(b) for b in bars], "OANDA:NAS100USD")
        p("fetch_yahoo_bars", fake_yahoo)
        p("_tv_fetch_timed", fake_tv)

        mon = datetime(2026, 11, 30, 23, 26, tzinfo=KST)
        bot.warm_1h_signal_caches(mon, {})
        base = net["n"]
        s_date = bot.session_date_kst(mon)
        bot.get_past_daily_sr_levels(date.fromisoformat(s_date))
        bot.h1_bottom_short_levels(mon, s_date)
        chk(net["n"] == base, "정각 판정에서 일봉·60분봉 재조회 0회(캐시만 사용)", f"{base} → {net['n']}")
    finally:
        p.restore()


def main():
    print("=== 정각 시그널 지연 제거 검증 (2026-12-06) ===")
    test_warmup_daily_sr()
    test_warmup_h1_ctx()
    test_warmup_skips()
    test_queue_processed_without_network()
    test_poller_thread_isolated()
    test_net_abort_logic()
    test_pinch_window()
    test_strategy_untouched_after_warmup()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
