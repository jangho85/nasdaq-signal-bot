#!/usr/bin/env python3
"""[H2] 1H 진입 규칙 ON/OFF + 규칙별 백테스트 검증 (네트워크/텔레그램 없이 실행).

실행: python3 tests/test_h1_rules.py
"""
import copy
import io
import os
import random
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import nasdaq_smart_signal as bot  # noqa: E402
import backtest_h1_rules as bt  # noqa: E402
from test_runtime_fixes import Patch, _bars_prevday_breakout, check, FAIL, PASS  # noqa: E402

KST = bot.KST


def test_cfg_rules():
    print("\n[1] H1_RULES 기본값 · _cfg_rules 파싱")
    check("기본 H1_RULES = G1 5종(prevday_break·daily_sr·larry·bitgak·donchian_55, ema20_pullback OFF)",
          set(bot.H1_RULES) == {"prevday_break", "daily_sr", "larry", "bitgak", "donchian_55"} and len(bot.H1_RULES) == 5,
          str(bot.H1_RULES))
    check("H1_DEFAULT_RULES 순서 = prevday → daily_sr → larry → bitgak → donchian_55",
          tuple(bot.H1_DEFAULT_RULES) == ("prevday_break", "daily_sr", "larry", "bitgak", "donchian_55"),
          str(bot.H1_DEFAULT_RULES))
    saved = dict(bot._CFG)
    env_saved = os.environ.pop("H1_RULES_T", None)
    try:
        def run(v):
            bot._CFG.clear()
            bot._CFG.update(saved)
            if v is None:
                bot._CFG.pop("H1_RULES_T", None)
            else:
                bot._CFG["H1_RULES_T"] = v
            return bot._cfg_rules("H1_RULES_T", bot.H1_RULE_ORDER)
        check("리스트 입력", run(["larry", "daily_sr"]) == frozenset({"larry", "daily_sr"}))
        check("콤마 문자열(공백 허용)", run("prevday_break, larry") == frozenset({"prevday_break", "larry"}))
        check("모르는 이름은 버림", run("larry,foo") == frozenset({"larry"}))
        check("대소문자 무시(\"Larry\" → larry)", run("Larry, EMA20_PULLBACK") == frozenset({"larry", "ema20_pullback"}))
        check("전부 모르는 이름이면 기본값", run("foo,bar") == frozenset(bot.H1_RULE_ORDER))
        check("빈 문자열 = 기본값", run("") == frozenset(bot.H1_RULE_ORDER))
        check("빈 리스트 = 기본값", run([]) == frozenset(bot.H1_RULE_ORDER))
        check("미설정 = 기본값", run(None) == frozenset(bot.H1_RULE_ORDER))
    finally:
        bot._CFG.clear()
        bot._CFG.update(saved)
        if env_saved is not None:
            os.environ["H1_RULES_T"] = env_saved
    check("_CFG 복원", dict(bot._CFG) == saved)


def _run_scenario(rules):
    now = datetime(2026, 12, 3, 0, 0, 30, tzinfo=KST)
    bars = _bars_prevday_breakout(now)
    logs = []
    p = Patch()
    try:
        p("H1_RULES", rules)
        p("fetch_1h_bars", lambda prefer_source=None: ([dict(b) for b in bars], "OANDA:NAS100USD"))
        p("fetch_latest_price", lambda prefer_source=None: bars[-1]["close"])
        p("send_reliable", lambda m, s, reply_markup=None: True)
        p("save_bot_state", lambda s: None)
        p("queue_entry_chart", lambda *a, **k: None)
        p("fetch_nq_basis_offset", lambda fallback=38.5, price_source=None: 38.5)
        p("get_past_daily_sr_levels", lambda d: ([], []))
        p("h1_bottom_short_levels", lambda *a, **k: None)
        p("_cl_active", lambda: False)
        p("_risk_locked", lambda s, n: False)
        p("log_trade_event", lambda ev, d, px, st, **k: logs.append((ev, d, k.get("note", ""))))
        st = {"active_signal": None, "active_1h_signal": None, "basis_offset": 38.5, "manual_offset": True}
        bot.process_1h_dayswing(now, st)
    finally:
        p.restore()
    return [l for l in logs if l[0] == "1H_ENTRY"]


def test_rule_switch():
    print("\n[2] 규칙 ON/OFF 동작")
    e = _run_scenario(frozenset(bot.H1_RULES))
    check("기본 설정: rule=prevday_break (기존과 동일)", len(e) == 1 and e[0][2].startswith("rule=prevday_break"), str(e))
    e2 = _run_scenario(frozenset(bot.H1_RULE_ORDER) - {"prevday_break"})
    check("prevday_break OFF: prevday_break 진입 없음", not any(x[2].startswith("rule=prevday_break") for x in e2), str(e2))
    # daily_sr을 끄면 일봉 레벨를 써야 하는 규칙이 아예 평가되지 않는다(기본 4종과 대조)
    e3 = _run_scenario(frozenset({"daily_sr"}))
    check("daily_sr 단독 ON: 레벨이 없으면(테스트 stub) 진입 없음", e3 == [], str(e3))
    e4 = _run_scenario(frozenset({"larry"}))
    check("larry 단독 ON: 다른 규칙 진입 없음", all(x[2].startswith("rule=larry") for x in e4), str(e4))


def test_status_line():
    print("\n[3] /상태 1H 진입 규칙 줄")
    state = {"margin_krw": 10_000_000, "consec_losses": 0, "active_signal": None, "active_1h_signal": None, "basis_offset": 38.5}
    p = Patch()
    try:
        def msg():
            try:
                return bot.build_status_message(state, (None, None, None))
            except Exception as exc:  # 상태 조립 중 다른 의존성 실패 → 테스트 환경 문제로 표시
                return f"ERR {exc!r}"
        p("H1_RULES", frozenset(bot.H1_RULE_ORDER))
        m1 = msg()
        check("전부 ON: '1H 진입 규칙' 줄 있고 '(일부 OFF)' 없음", "1H 진입 규칙" in m1 and "(일부 OFF)" not in m1, m1[:300])
        p("H1_RULES", frozenset({"larry"}))
        m2 = msg()
        check("일부 OFF: '(일부 OFF)' 표시", "1H 진입 규칙" in m2 and "(일부 OFF)" in m2, m2[:300])
    finally:
        p.restore()


def _synth_5m(days=110, seed=11):
    rnd = random.Random(seed)
    t = datetime(2026, 1, 5, 0, 0, tzinfo=KST)
    px, drift, out = 20_000.0, 0.0, []
    for n in range(days * 288):
        if n % 400 == 0:
            drift = rnd.uniform(-1.2, 1.2)
        o = px
        path = [o]
        for _ in range(4):
            path.append(path[-1] + drift + rnd.gauss(0, 4.5))
        c = path[-1]
        out.append({"dt": t, "open": o, "high": max(path) + rnd.random() * 2, "low": min(path) - rnd.random() * 2, "close": c, "volume": 100.0})
        px = c
        t += timedelta(minutes=5)
    return out


def _to_1h(b5):
    out = []
    for k in range(0, len(b5) - 11, 12):
        g = b5[k:k + 12]
        out.append({"dt": g[0]["dt"], "open": g[0]["open"], "high": max(x["high"] for x in g),
                    "low": min(x["low"] for x in g), "close": g[-1]["close"], "volume": 1200.0})
    return out


def _write(path, bars):
    with open(path, "w", encoding="utf-8") as f:
        f.write("time,open,high,low,close,volume\n")
        for b in bars:
            f.write(f"{b['dt']:%Y-%m-%d %H:%M:%S},{b['open']:.2f},{b['high']:.2f},{b['low']:.2f},{b['close']:.2f},{b['volume']}\n")


def test_backtest():
    print("\n[4] 백테스트(합성 데이터)")
    b5 = _synth_5m()
    b1 = _to_1h(b5)
    with tempfile.TemporaryDirectory() as d:
        c1, c5 = os.path.join(d, "h1.csv"), os.path.join(d, "m5.csv")
        _write(c1, b1)
        _write(c5, b5)
        buf = io.StringIO()
        with redirect_stdout(buf):
            text = bt.main([c1, "--lower", c5])
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            text2 = bt.main([c1])
        bars = bt.load_csv(c1)
        lower = bt.Lower(bt.load_csv(c5))
    out = buf.getvalue()
    main_tbl = out.split("[① 조합 규칙별 기여]")[0]
    rows = [l for l in main_tbl.splitlines() if l.startswith("| ") and ("제외" in l or "기준" in l or "단독" in l or "추가" in l)]
    n_combo = len(bt.combos())
    check("조합 표 행 수 = combos() 수", len(rows) == n_combo, f"{len(rows)}행 / {n_combo}")
    check("기준(①) = 실전 기본 규칙 중 하네스가 지원하는 규칙",
          bt.combos()[0][1] == frozenset(bt.bot.H1_RULES) & frozenset(bt.RULE_ORDER), str(bt.combos()[0]))
    check("전반 구간 규칙별 기여 표 출력", "전반 구간만" in out)
    half_tbl = out.split("[전반·후반 일관성")[-1] if "[전반·후반 일관성" in out else ""
    check("전반·후반 일관성 표 행 수 = combos() 수", sum(1 for l in half_tbl.splitlines() if l.startswith("| ") and "원 |" in l) == n_combo, half_tbl[:300])
    ctx = bt.prepare(bars)
    full = frozenset(bt.RULE_ORDER)
    base = bt.simulate(bars, 0, len(bars), full, lower, ctx)
    check("(합성 데이터에서 거래가 충분함)", len(base) >= 10, f"{len(base)}회")
    by_rule = {r: [t for t in base if t["rule"] == r] for r in bt.RULE_ORDER}
    check("① 규칙별 거래 수 합 = 거래 수", sum(len(v) for v in by_rule.values()) == len(base), str({k: len(v) for k, v in by_rule.items()}))
    check("합성 데이터에서 2개 이상 규칙이 거래를 냄", sum(1 for v in by_rule.values() if v) >= 2, str({k: len(v) for k, v in by_rule.items()}))
    solo = bt.simulate(bars, 0, len(bars), frozenset({"larry"}), lower, ctx)
    check("larry 단독: rule 전부 larry", len(solo) > 0 and all(t["rule"] == "larry" for t in solo), str(len(solo)))
    sess = [bt.sess_of(t["dt"]) for t in base]
    check("세션당 1회", len(sess) == len(set(sess)))
    check("진입은 창구 시각(23:30~01:00)만", all((t["dt"].hour, t["dt"].minute) in ((23, 0), (0, 0), (1, 0)) for t in base))
    check("--lower 없으면 22시봉 판정 제외 안내", "22시봉 판정" in text2 and "22시봉 판정" not in text)
    nolow = bt.simulate(bars, 0, len(bars), full, None, ctx)
    check("--lower 없으면 23:00(22시봉) 진입 없음", all(not (t["dt"].hour == 23) for t in nolow))
    # 미래 봉 비참조: 첫 3개 거래 판정 봉 이후를 크게 바꿔도 첫 거래의 진입 dt/side/rule 동일
    k = min(2, len(base) - 1)
    i_cut = base[k]["bar_i"]
    mut = copy.deepcopy(bars)
    for n in range(i_cut + 1, len(mut)):
        for key in ("open", "high", "low", "close"):
            mut[n][key] += 500.0 if n % 2 else -300.0
        mut[n]["high"] = max(mut[n]["high"], mut[n]["open"], mut[n]["close"])
        mut[n]["low"] = min(mut[n]["low"], mut[n]["open"], mut[n]["close"])
    mt = bt.simulate(mut, 0, len(mut), full, None, None)
    ref = bt.simulate(bars, 0, len(bars), full, None, ctx)
    same = True
    cnt = 0
    for a in ref:
        if a["bar_i"] > i_cut:
            break
        cnt += 1
        m = next((x for x in mt if x["bar_i"] == a["bar_i"]), None)
        same = same and m is not None and (m["dt"], m["side"], m["rule"]) == (a["dt"], a["side"], a["rule"])
    check("미래 봉을 바꿔도 이전 진입(dt·side·rule) 동일", same and cnt >= 1, f"비교 {cnt}건")


def test_notice_gating():
    print("\n[5] 꺼진 규칙은 안내 알림도 끈다 · 손절 갭 체결")
    import nasdaq_swing_long as swl
    import test_high_winrate_plan as hw

    def brief_with(rules):
        sent, saved = [], {}
        for name, val in (("fetch_1h_bars", lambda prefer_source=None: (hw.synth_1h_bars(), "oanda")),
                          ("get_macro_status", lambda n: (False, "", False)),
                          ("send_reliable", lambda m, s=None, reply_markup=None: (sent.append(m), True)[1]),
                          ("save_bot_state", lambda s: None),
                          ("fetch_latest_price", lambda prefer_source=None: 27_050.0),
                          ("H1_RULES", rules)):
            saved[name] = getattr(bot, name)
            setattr(bot, name, val)
        orig = swl.fetch_yahoo_bars
        swl.fetch_yahoo_bars = lambda i, r: []
        try:
            bot.process_1h_dayswing(datetime(2026, 12, 3, 22, 35, tzinfo=bot.KST), hw.base_state())
        finally:
            for k, v in saved.items():
                setattr(bot, k, v)
            swl.fetch_yahoo_bars = orig
        return next((m for m in sent if "22:30" in m), "")

    on = brief_with(frozenset(bot.H1_RULE_ORDER))
    off = brief_with(frozenset(bot.H1_RULE_ORDER) - {"larry"})
    check("래리 ON: 브리핑에 래리 대기 자리·기준선", "② 23:30 본장 보고 들어갈 자리 (래리 🟢" in on
          and "22시봉이" in on and "래리 규칙 OFF" not in on, on)
    check("래리 OFF: 브리핑에 래리 진입가 없고 OFF 안내", "래리 규칙 OFF" in off
          and "본장 보고 들어갈 자리 (래리 🟢" not in off and "본장 보고 들어갈 자리 (래리 🔴" not in off, off)

    # 갭 손절: 롱 손절 100, 다음 봉 시가 90 → 손익은 -10 이 아니라 시가 기준
    st = {"sl": 100.0, "peak": 110.0, "be": False}
    r = bt._step({"open": 90.0, "high": 95.0, "low": 85.0, "close": 92.0}, "LONG", 110.0, st, False)
    check("갭 하락 손절은 시가 체결(낙관 방지)", r == -20.0, str(r))
    st = {"sl": 100.0, "peak": 90.0, "be": False}
    r = bt._step({"open": 108.0, "high": 112.0, "low": 104.0, "close": 109.0}, "SHORT", 90.0, st, False)
    check("갭 상승 손절(숏)은 시가 체결", r == -18.0, str(r))


def main():
    print("=== 1H 진입 규칙 ON/OFF · 규칙별 백테스트 검증 ===")
    test_cfg_rules()
    test_rule_switch()
    test_status_line()
    test_backtest()
    test_notice_gating()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
