#!/usr/bin/env python3
"""역할별 시그널 대시보드 생성기 — 표시 전용(주문·텔레그램·시그널 로직 호출 없음).

사용:
  python3 dashboard/build_dashboard.py --demo --data-dir <nq16y 폴더> -o dashboard/index.html
  python3 dashboard/build_dashboard.py --data-dir <CSV 폴더>            # 라이브: bot_state.json·swing_state.json·logs/ 읽기

라이브 모드는 파일을 '읽기만' 한다(bot_state.json, swing_state.json, logs/trade_log.csv).
--demo 는 최근 실제 봉 위에 가상의 롱 1건(래리, 200/200/50 청산 단순화)을 얹어 화면 구성만 보여준다.
"""
import argparse, csv, json, os, datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PT_KRW = 26800
FEE_KRW = 6700


def load_bars(path, n):
    rows = []
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append([r["time"], float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])])
    return rows[-n:]


def ema(vals, n):
    k, out, e = 2 / (n + 1), [], None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
        out.append(round(e, 2))
    return out


def atr(bars, n):
    trs, prev = [], None
    for b in bars:
        tr = b[2] - b[3] if prev is None else max(b[2] - b[3], abs(b[2] - prev), abs(b[3] - prev))
        trs.append(tr); prev = b[4]
    out, a = [], None
    for t in trs:
        a = t if a is None else (a * (n - 1) + t) / n
        out.append(a)
    return out


def keltner(bars, n=20, an=21, m=3.5):
    mid = ema([b[4] for b in bars], n); a = atr(bars, an)
    return [round(x + m * y, 2) for x, y in zip(mid, a)], [round(x - m * y, 2) for x, y in zip(mid, a)]


def stoch(bars, n=9, k=1, d=5):
    raw = []
    for i in range(len(bars)):
        w = bars[max(0, i - n + 1): i + 1]
        hh, ll = max(x[2] for x in w), min(x[3] for x in w)
        raw.append(100 * (bars[i][4] - ll) / (hh - ll) if hh > ll else 50)
    sd = [sum(raw[max(0, i - d + 1): i + 1]) / len(raw[max(0, i - d + 1): i + 1]) for i in range(len(raw))]
    return [round(x, 1) for x in raw], [round(x, 1) for x in sd]


def demo_trade(bars, i0=None):
    """가상 롱: i0봉 시가 진입, 손절 -90 → +50 도달 시 본절잠금 +20 → +200 이후 peak-200 추적."""
    if i0 is None:  # 화면 시연용: 최근 70봉 중 손절 이동이 가장 많이 보이는 진입 봉
        i0 = max(range(len(bars) - 70, len(bars) - 5), key=lambda i: (len(demo_trade(bars, i)["path"]), -i))
    entry = bars[i0][1]; sl0 = entry - 90; sl = sl0; peak = entry
    path = [(i0, sl)]; exit_i = None; exit_px = None; events = []
    events.append((i0, "진입", f"래리 1H 롱 진입 {entry:,.2f} · 손절 {sl0:,.2f} (-90pt)"))
    be = False
    for i in range(i0, len(bars)):
        b = bars[i]
        if b[3] <= sl and i > i0:
            exit_i, exit_px = i, sl; break
        peak = max(peak, b[2])
        new = sl
        if not be and peak - entry >= 50:
            new = entry + 20; be = True
            events.append((i, "손절 이동", f"+50pt 도달 → 본절 잠금 {new:,.2f} (+20pt)"))
        if peak - entry >= 200 and peak - 200 > new:
            new = peak - 200
            events.append((i, "손절 이동", f"+200pt 이후 추적 → {new:,.2f} (peak-200)"))
        if new != sl:
            sl = new; path.append((i, sl))
    return dict(i0=i0, entry=entry, sl0=sl0, sl=sl, peak=peak, path=path, exit_i=exit_i, exit_px=exit_px, events=events)


def tail_panel(pid, role, title, tf, bars):
    return dict(id=pid, role=role, title=title, tf=tf, bars=bars, lines=[], marks=[], bands=None, sub=None)


def read_json(p):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def build(args):
    d = args.data_dir
    p1h = os.path.join(d, "nq_16y_1h.csv"); p30 = os.path.join(d, "nq_60d_30m.csv")
    p4h = os.path.join(d, "nq_16y_4h.csv"); p1d = os.path.join(d, "nq_16y_1d.csv")
    b1h, b30, b4h, b1d = load_bars(p1h, 90), load_bars(p30, 90), load_bars(p4h, 80), load_bars(p1d, 120)
    last1h = b1h[-1][0]
    log, positions, agents = [], [], []
    panels = []
    T = lambda i: b1h[i][0]

    if args.demo:
        tr = demo_trade(b1h)
        i0, entry = tr["i0"], tr["entry"]
        pe = tail_panel("entry", "진입", "진입 에이전트 · 1H 래리 돌파", "1H", b1h)
        pe["lines"] = [dict(name="진입가", y=entry, color="#4ade80", from_i=i0)]
        pe["marks"] = [dict(i=i0, y=entry, kind="entry", label="진입")]
        pr = tail_panel("risk", "리스크", "리스크 에이전트 · 손절 이동 추적", "1H", b1h)
        pr["lines"] = [dict(name="진입가", y=entry, color="#4ade80", from_i=i0, dash=True),
                       dict(name="손절선(계단)", steps=tr["path"], color="#f87171", end_i=tr["exit_i"])]
        px_ = tr["exit_px"]
        px_exit = tail_panel("exit", "청산", "청산 에이전트 · 고점 대비 추적", "1H", b1h)
        px_exit["lines"] = [dict(name="peak", y=tr["peak"], color="#fbbf24", dash=True, from_i=i0),
                            dict(name="청산 기준(손절선)", steps=tr["path"], color="#f87171", end_i=tr["exit_i"])]
        if tr["exit_i"] is not None:
            px_exit["marks"] = [dict(i=tr["exit_i"], y=px_, kind="exit", label="청산")]
        panels += [pe, pr, px_exit]
        for i, ag, txt in tr["events"]:
            log.append(dict(t=T(i), agent={"진입": "진입", "손절 이동": "리스크"}[ag], text=txt))
        if tr["exit_i"] is not None:
            g = tr["exit_px"] - entry
            log.append(dict(t=T(tr["exit_i"]), agent="청산", text=f"손절선 이탈 청산 {tr['exit_px']:,.2f} · {g:+.1f}pt ({round(g*PT_KRW-FEE_KRW):,}원, 수수료 반영)"))
            positions.append(dict(side="LONG", tf="1H", rule="래리 돌파", entry=entry, sl=tr["sl"], now=tr["exit_px"], status="청산 완료 (시연)", pts=g))
        else:
            g = b1h[-1][4] - entry
            positions.append(dict(side="LONG", tf="1H", rule="래리 돌파", entry=entry, sl=tr["sl"], now=b1h[-1][4], status="보유 중 (시연)", pts=g))
        mode = "DEMO"
    else:
        st = read_json(os.path.join(ROOT, "bot_state.json")); sw = read_json(os.path.join(ROOT, "swing_state.json"))
        sig = st.get("active_1h_signal")
        pe = tail_panel("entry", "진입", "진입 에이전트 · 1H", "1H", b1h)
        pr = tail_panel("risk", "리스크", "리스크 에이전트 · 손절선", "1H", b1h)
        px_exit = tail_panel("exit", "청산", "청산 에이전트", "1H", b1h)
        if sig:
            e, s = float(sig["entry"]), float(sig["sl"]); long_ = sig.get("dir") == "LONG"
            pe["lines"] = [dict(name="진입가", y=e, color="#4ade80")]
            pr["lines"] = [dict(name="진입가", y=e, color="#4ade80", dash=True), dict(name="손절선", y=s, color="#f87171")]
            px_exit["lines"] = [dict(name="peak", y=float(sig.get("peak", e)), color="#fbbf24", dash=True), dict(name="손절선", y=s, color="#f87171")]
            g = (b1h[-1][4] - e) * (1 if long_ else -1)
            positions.append(dict(side=sig.get("dir"), tf="1H", rule=sig.get("rule", ""), entry=e, sl=s, now=b1h[-1][4], status="보유 중", pts=g))
        panels += [pe, pr, px_exit]
        sp = sw.get("swing_pos")
        if sp:
            positions.append(dict(side=sp.get("side"), tf="1D", rule="스윙", entry=sp.get("entry"), sl=sp.get("sl"), now=b1d[-1][4], status="보유" if sp.get("filled") else "지정가 대기", pts=0))
        lp = sw.get("long_pos")
        if lp:
            positions.append(dict(side=lp.get("side"), tf="1W", rule="장기", entry=lp.get("entry"), sl=lp.get("sl_ref"), now=b1d[-1][4], status="보유", pts=0))
        tl = os.path.join(ROOT, "logs", "trade_log.csv")
        if os.path.exists(tl):
            with open(tl, encoding="utf-8-sig") as f:
                for r in list(csv.DictReader(f))[-30:]:
                    ev = r["event"]
                    ag = "진입" if "ENTRY" in ev else "청산" if "EXIT" in ev else "리스크"
                    log.append(dict(t=r["timestamp_kst"][:16], agent=ag, text=f"{ev} {r['direction']} {r['oanda_price']} · {r['note'][:50]} · {r['pnl_pts']}pt"))
        mode = "LIVE"

    # 보조 2종 (롱 전용 · 읽기용 지표)
    p30_ = tail_panel("kel", "보조", "보조 에이전트 · 30M 켈트너 (EMA20/ATR21×3.5)", "30M", b30)
    up, lo = keltner(b30); p30_["bands"] = dict(up=up, lo=lo)
    p4_ = tail_panel("sto", "보조", "보조 에이전트 · 4H 스토캐스틱 9/1/5", "4H", b4h)
    k, dd = stoch(b4h); p4_["sub"] = dict(k=k, d=dd, lo=25, hi=85)
    pd_ = tail_panel("swing", "스윙·장기", "스윙 에이전트 · 1D (EMA60)", "1D", b1d)
    pd_["lines"] = [dict(name="EMA60", series=ema([b[4] for b in b1d], 60), color="#a78bfa")]
    panels += [p30_, p4_, pd_]

    names = [("진입", "진입 에이전트", "prevday_break · daily_sr · larry · bitgak · donchian_55 · 넓은꼬리봉 차단"),
             ("리스크", "리스크 에이전트", "손절 하한 30pt · 본절 잠금 · 추적 이동(23·00시 봉)"),
             ("청산", "청산 에이전트", "추세형 200/200/50 · bitgak 150/70/50 · daily_sr +90/-70"),
             ("보조", "보조 에이전트", "30M 켈트너 · 4H 스토캐스틱 (롱 전용 · 23:30~01:00)"),
             ("스윙·장기", "스윙 에이전트", "1D 스윙 · 1W 장기")]
    cnt = {}
    for e in log: cnt[e["agent"]] = cnt.get(e["agent"], 0) + 1
    for k_, n_, desc in names:
        agents.append(dict(role=k_, name=n_, desc=desc, events=cnt.get(k_, 0)))
    log.sort(key=lambda e: e["t"])
    return dict(mode=mode, built=dt.datetime.now().strftime("%Y-%m-%d %H:%M"), last_bar=last1h, panels=panels,
                agents=agents, log=log[-40:], positions=positions, pt_krw=PT_KRW)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("-o", "--out", default=os.path.join(ROOT, "dashboard", "index.html"))
    a = ap.parse_args()
    data = build(a)
    tpl = open(os.path.join(ROOT, "dashboard", "template.html"), encoding="utf-8").read()
    html = tpl.replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False))
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[dashboard] {data['mode']} · 패널 {len(data['panels'])} · 로그 {len(data['log'])} → {a.out}")


if __name__ == "__main__":
    main()
