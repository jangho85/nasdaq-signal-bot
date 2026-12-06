"""섀도우 러너 — 실전 봇과 완전히 분리된 '로그만 남기는' 실행기.

텔레그램을 보내지 않고, 주문도 내지 않는다. 하는 일은 셋뿐이다.
  1) 마감된 1H 봉으로 G1 신호를 판정해 로그에 남긴다
  2) 보유 가상 포지션을 봉 마감 기준으로 추적해 본절·추적·청산을 로그에 남긴다
  3) 끝나면 승률·순손익·MDD 요약을 남긴다

쓰는 법
    # CSV 재생(네트워크 없음) — 과거 데이터로 v2 동작을 눈으로 확인
    python3 -m v2.shadow_runner --csv /workspace/holdout_pkg4/nq_1h_1y.csv \\
        --lower /workspace/holdout_pkg4/nq_5m_60d.csv --out /workspace/nasdaq-bot-v2/logs

    # 실전 데이터 소스(기존 봇의 조회 함수를 읽기 전용으로 빌려 씀)
    python3 -m v2.shadow_runner --source legacy --interval 30 --out .../logs
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, Sequence

from . import config
from .exit_engine import (at01_cleanup_due, closed_bar_start, entry_move_key, init_position,
                          pnl_pts, simulate_exit, track_position)
from .models import Bar, PositionState
from .risk_and_tools import DynamicSizer, ExecutionAuditor
from .strategies_g1 import (Series, daily_sr_levels, evaluate_g1, is_stale, make_signal, prepare,
                            round_tick, session_lows, session_of, shift_levels)


# ── 로그 ──────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class ShadowEvent:
    ts: datetime
    kind: str
    text: str
    data: dict = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps({"ts": self.ts.isoformat(), "kind": self.kind, "text": self.text,
                           "data": self.data}, ensure_ascii=False)


# ── 데이터 소스 ───────────────────────────────────────────────────────────────
def load_csv(path: str | Path) -> list[Bar]:
    """time,open,high,low,close[,volume] CSV (시각은 KST 봉 시작)."""
    out: list[Bar] = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            dt = datetime.strptime(r["time"][:19], "%Y-%m-%d %H:%M:%S")
            out.append(Bar.from_values(dt, float(r["open"]), float(r["high"]), float(r["low"]),
                                       float(r["close"]), float(r.get("volume") or 0.0)))
    out.sort(key=lambda b: b.dt)
    return out


def daily_from_1h(bars: Sequence[Bar]) -> list[Bar]:
    """1H 봉을 세션(08:00 경계) 일봉으로 묶는다 — 백테스트 CSV 근사와 같은 방식.

    실전은 Yahoo 일봉을 쓰지만, 재생에서는 같은 데이터로 daily_sr 을 재현한다.
    """
    agg: dict[date, list] = {}
    for b in bars:
        s = session_of(b.dt)
        if s not in agg:
            agg[s] = [b.open, b.high, b.low, b.close, b.volume]
        else:
            a = agg[s]
            a[1] = max(a[1], b.high)
            a[2] = min(a[2], b.low)
            a[3] = b.close
            a[4] += b.volume
    return [Bar.from_values(datetime(s.year, s.month, s.day), o, h, l, c, v)
            for s, (o, h, l, c, v) in sorted(agg.items())]


# ── 러너 ──────────────────────────────────────────────────────────────────────
class ShadowRunner:
    """가상 포지션으로 G1 을 따라가는 섀도우 실행기(로그만)."""

    def __init__(self, out_dir: str | Path = "logs", *, rules: Sequence[str] = config.G1_RULES,
                 window: int = config.LIVE_WINDOW, context_bars: int = config.CONTEXT_BARS,
                 basis_offset: float = 0.0, macro_days: Iterable[str] = (),
                 equity_krw: float = 10_000_000.0, tag: str = "shadow"):
        self.out_dir = Path(out_dir)
        self.rules = tuple(rules)
        self.window = int(window)
        self.context_bars = int(context_bars)
        self.basis_offset = float(basis_offset)
        self.sizer = DynamicSizer(macro_days=macro_days)
        self.auditor = ExecutionAuditor()
        self.equity_krw = float(equity_krw)
        self.high_water_krw = float(equity_krw)
        self.tag = tag

        self.bars: list[Bar] = []
        self.daily: list[Bar] = []
        self.position: PositionState | None = None
        self.trades: list[dict] = []
        self.events: list[ShadowEvent] = []
        self.traded_sessions: set[str] = set()
        self.cleaned_sessions: set[str] = set()
        self.last_eval_bar: datetime | None = None
        self._log_path = self.out_dir / f"{tag}-{datetime.now():%Y%m%d}.jsonl"
        self.out_dir.mkdir(parents=True, exist_ok=True)

    # ── 입력 ──
    def set_daily(self, bars: Sequence[Bar]) -> None:
        self.daily = list(bars)

    def _levels(self, session: date):
        if not self.daily:
            return None
        resist, support = daily_sr_levels(self.daily, session)
        if not resist and not support:
            return None
        return (shift_levels(resist, self.basis_offset), shift_levels(support, self.basis_offset))

    def _lo20(self) -> list[float] | None:
        return session_lows(self.bars[-self.context_bars:])

    # ── 로그 ──
    def _emit(self, ts: datetime, kind: str, text: str, **data) -> ShadowEvent:
        ev = ShadowEvent(ts, kind, text, data)
        self.events.append(ev)
        with open(self._log_path, "a", encoding="utf-8") as f:
            f.write(ev.to_json() + "\n")
        return ev

    # ── 신호 ──
    def maybe_signal(self, now: datetime, price: float) -> ShadowEvent | None:
        """마감된 1H 봉으로 신호를 판정한다(창구 23:30·00:00 및 그 사이 재판정 포함)."""
        closed = closed_bar_start(now)
        if self.last_eval_bar is not None and closed <= self.last_eval_bar:
            return None
        self.last_eval_bar = closed
        if closed.hour not in (22, 23):
            return None
        if self.position is not None:
            return None
        bars = [b for b in self.bars if b.dt == closed]
        if not bars:
            return None
        sess = session_of(closed).isoformat()
        if sess in self.traded_sessions:
            return None
        series = self._series()
        cand = evaluate_g1(series, levels=self._levels(session_of(closed)), lo20=self._lo20(),
                           rules=self.rules)
        if cand is None:
            return None
        if closed.hour == 22 and is_stale(price, series.last.close, series.atr14[-1]):
            return self._emit(now, "SKIP", f"묵은 신호 — 마감가 {series.last.close:.2f} 대비 현재가 {price:.2f}",
                              rule=cand.rule)
        window = "23:30" if closed.hour == 22 else "00:00"
        sig = make_signal(cand, price if closed.hour == 22 else series.last.close, series, window=window,
                          signal_id=f"{sess}-{cand.rule}")
        self.position = init_position(sig, now)
        self.position.last_move_bar = entry_move_key(now, sig.bar_dt, sig.rule)
        self.traded_sessions.add(sess)
        self.auditor.register_signal(sig, key=sig.signal_id)
        line = (f"{sig.side.badge} 진입 {sig.entry:,.2f} · 손절 {sig.stop:,.2f} (-{sig.stop_pts:.0f}pt) · "
                f"{sig.rule_kr} · {window}")
        return self._emit(now, "SIGNAL", line, rule=sig.rule, side=sig.side.value, entry=sig.entry,
                          stop=sig.stop, session=sess)

    def _close(self, pos: PositionState, ts: datetime, price: float, kind: str) -> ShadowEvent:
        pnl = pnl_pts(pos.side, pos.entry, price)
        krw = pnl * config.NQ_POINT_KRW - config.FEE_KRW
        self.equity_krw += krw
        self.high_water_krw = max(self.high_water_krw, self.equity_krw)
        self.trades.append({"session": pos.signal.session_date, "rule": pos.rule, "side": pos.side.value,
                            "entry": pos.entry, "exit": round_tick(price), "pnl_pts": pnl, "pnl_krw": krw,
                            "kind": kind, "entry_ts": pos.opened_at.isoformat() if pos.opened_at else None,
                            "exit_ts": ts.isoformat()})
        self.position = None
        return self._emit(ts, "EXIT", f"{pos.side.badge} 청산 {round_tick(price):,.2f} · {pnl:+.2f}pt "
                                     f"({krw:+,.0f}원) · {kind}", rule=pos.rule, pnl_pts=pnl, pnl_krw=krw)

    # ── 실시간 추적(1분봉·현재가) ──
    def on_price(self, now: datetime, price: float, bars_1m: Iterable[Bar] = ()) -> list[ShadowEvent]:
        out: list[ShadowEvent] = []
        if self.position is not None:
            pos = self.position
            res = track_position(pos, now, price, bars_1m)
            for m in res.moves:
                out.append(self._emit(now, "MOVE", f"손절선 {m.old:,.2f} → {m.new:,.2f} ({m.kind})",
                                      rule=pos.rule))
            if res.exit_price is not None:
                out.append(self._close(pos, now, res.exit_price, "stop"))
                return out
            if at01_cleanup_due(now, pos, self.cleaned_sessions):
                self.cleaned_sessions.add(pos.signal.session_date)
                out.append(self._emit(now, "CLEANUP", f"01:00 정리 — {pos.side.badge} 현재가 {price:,.2f}",
                                      rule=pos.rule))
                out.append(self._close(pos, now, price, "at01"))
                return out
        ev = self.maybe_signal(now, price)
        if ev:
            out.append(ev)
        return out

    # ── CSV 재생(봉 단위, 백테스트와 같은 순서) ──
    def replay(self, bars: Sequence[Bar], lower: Sequence[Bar] | None = None,
               start: int | None = None) -> list[dict]:
        self.bars = list(bars)
        if not self.daily:
            self.set_daily(daily_from_1h(self.bars))
        low = _LowerIndex(lower) if lower else None
        n = len(self.bars)
        i = max(int(start if start is not None else 70), 70)
        while i < n:
            b = self.bars[i]
            if self.position is None and b.hour in (22, 23):
                sess = session_of(b.dt).isoformat()
                if sess not in self.traded_sessions:
                    series = prepare(self.bars[max(0, i - self.window + 1):i + 1])
                    levels = self._levels(session_of(b.dt))
                    cand = evaluate_g1(series, levels=levels,
                                       lo20=session_lows(self.bars[max(0, i - self.context_bars + 1):i + 1]),
                                       rules=self.rules)
                    if cand is not None:
                        close_at = b.dt + timedelta(hours=1)
                        px_chk = low.price_at(close_at + timedelta(minutes=30) if b.hour == 22 else close_at) \
                            if low else None
                        if low is not None and (px_chk is None or is_stale(px_chk, b.close, series.atr14[-1])):
                            i += 1
                            continue   # 실전·백테스트와 같은 '묵은 신호' 스킵
                        px = (px_chk if b.hour == 22 else b.close) if low else b.close
                        if px is not None:
                            window = "23:30" if b.hour == 22 else "00:00"
                            sig = make_signal(cand, round_tick(px), series, window=window,
                                              signal_id=f"{sess}-{cand.rule}")
                            pos = init_position(sig, close_at)
                            self.traded_sessions.add(sess)
                            self._emit(close_at, "SIGNAL", f"{sig.side.badge} 진입 {sig.entry:,.2f} · "
                                                            f"손절 {sig.stop:,.2f} · {sig.rule_kr} · {window}",
                                       rule=sig.rule, side=sig.side.value, entry=sig.entry, stop=sig.stop)
                            self.auditor.register_signal(sig, key=sig.signal_id)
                            if b.hour == 22:
                                i0 = i + 2
                                pre = low.between(close_at + timedelta(minutes=30), close_at + timedelta(hours=1)) if low else ()
                            else:
                                i0 = i + 1
                                pre = ()
                            res = simulate_exit(self.bars, i0, sig.side, sig.entry, sig.stop,
                                               sig.exit_params, pre=pre)
                            exit_ts = self.bars[min(res.exit_index, n - 1)].dt
                            for m in res.moves:
                                self._emit(m.at or exit_ts, "MOVE",
                                           f"손절선 {m.old:,.2f} → {m.new:,.2f} ({m.kind})", rule=sig.rule)
                            self._close(pos, exit_ts, res.exit_price, res.reason)
                            i = max(res.exit_index, i + 1)
                            continue
            i += 1
        return self.trades

    # ── 요약 ──
    def summary(self) -> dict:
        t = self.trades
        if not t:
            return {"n": 0, "win_pct": 0.0, "net_pt": 0.0, "net_krw": 0.0, "mdd_krw": 0.0,
                    "avg_pt": 0.0, "rules": {}}
        pts = [x["pnl_pts"] for x in t]
        eq = peak = mdd = 0.0
        for x in t:
            eq += x["pnl_krw"]
            peak = max(peak, eq)
            mdd = min(mdd, eq - peak)
        rules: dict[str, dict] = {}
        for x in t:
            d = rules.setdefault(x["rule"], {"n": 0, "pt": 0.0, "win": 0})
            d["n"] += 1
            d["pt"] += x["pnl_pts"]
            d["win"] += 1 if x["pnl_pts"] > 0 else 0
        for d in rules.values():
            d["win_pct"] = d["win"] / d["n"] * 100
        return {"n": len(t), "win_pct": sum(1 for x in pts if x > 0) / len(t) * 100,
                "net_pt": sum(pts), "net_krw": sum(x["pnl_krw"] for x in t),
                "mdd_krw": mdd, "avg_pt": sum(pts) / len(pts), "rules": rules}

    def summary_text(self) -> str:
        s = self.summary()
        if not s["n"]:
            return "섀도우 거래 없음"
        lines = [f"🌗 v2 섀도우 — {s['n']}건 · 승률 {s['win_pct']:.1f}% · 평균 {s['avg_pt']:+.2f}pt",
                 f"순손익 {s['net_krw']:+,.0f}원 ({s['net_pt']:+.2f}pt) · MDD {s['mdd_krw']:+,.0f}원"]
        for rule, d in sorted(s["rules"].items()):
            lines.append(f"  · {config.RULE_KR.get(rule, rule)}: {d['n']}건 {d['pt']:+.1f}pt 승률 {d['win_pct']:.0f}%")
        return "\n".join(lines)


class _LowerIndex:
    """하위 봉(1분·5분) — 23:30 시점 가격 재현용."""

    def __init__(self, bars: Sequence[Bar]):
        import bisect
        self.bars = list(bars)
        self.ts = [b.dt for b in self.bars]
        self.tf = (self.bars[1].dt - self.bars[0].dt) if len(self.bars) > 1 else timedelta(minutes=1)
        self._bisect = bisect

    def price_at(self, t: datetime) -> float | None:
        k = self._bisect.bisect_right(self.ts, t - self.tf) - 1
        if k < 0:
            return None
        last = self.bars[k]
        return last.close if (t - (last.dt + self.tf)) <= timedelta(minutes=10) else None

    def between(self, a: datetime, b: datetime) -> list[Bar]:
        return self.bars[self._bisect.bisect_left(self.ts, a):self._bisect.bisect_left(self.ts, b)]


# ── CLI ──────────────────────────────────────────────────────────────────────
def _legacy_fetch():
    """기존 봇의 조회 함수를 읽기 전용으로 빌려 온다(v2 는 기존 코드를 수정하지 않는다)."""
    legacy = str(Path(__file__).resolve().parents[2] / "nasdaq-signal-bot")
    if legacy not in sys.path:
        sys.path.insert(0, legacy)
    import nasdaq_smart_signal as bot  # noqa: WPS433
    return bot


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="v2 섀도우 러너 (로그만 — 주문·텔레그램 없음)")
    ap.add_argument("--csv", help="1H 봉 CSV (time,open,high,low,close[,volume], KST)")
    ap.add_argument("--lower", help="5분봉 CSV (23:30 개장가 재현용, 선택)")
    ap.add_argument("--daily", help="일봉 CSV (없으면 1H 봉에서 세션 일봉 생성)")
    ap.add_argument("--source", choices=("csv", "legacy"), default=None)
    ap.add_argument("--interval", type=float, default=30.0, help="실시간 소스 조회 간격(초)")
    ap.add_argument("--once", action="store_true", help="실시간 소스 1회만")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1] / "logs"))
    ap.add_argument("--start", help="재생 시작일 YYYY-MM-DD")
    args = ap.parse_args(argv)

    src = args.source or ("csv" if args.csv else "legacy")
    if src == "csv":
        if not args.csv:
            ap.error("--csv 가 필요합니다")
        bars = load_csv(args.csv)
        lower = load_csv(args.lower) if args.lower else None
        runner = ShadowRunner(args.out)
        if args.daily:
            runner.set_daily(load_csv(args.daily))
        start = None
        if args.start:
            d = datetime.strptime(args.start, "%Y-%m-%d")
            start = next((i for i, b in enumerate(bars) if b.dt >= d), None)
        runner.replay(bars, lower, start=start)
        print(runner.summary_text())
        print(f"로그: {runner._log_path}")
        return 0

    # legacy 실시간(읽기 전용) — 1H 봉을 주기적으로 받아 새로 마감된 봉만 처리
    bot = _legacy_fetch()
    runner = ShadowRunner(args.out)
    seen: set[datetime] = set()
    daily_day = None
    print(f"섀도우 시작 (source=legacy, {args.interval:.0f}s) — 주문·텔레그램 없음")
    try:
        while True:
            raw, _ = bot.fetch_1h_bars()
            bars = [Bar.from_mapping(b) for b in raw]
            now = datetime.now(bot.KST)
            runner.bars = bars
            if daily_day != now.date():   # daily_sr 용 일봉은 하루 1회만(읽기 전용 조회)
                try:
                    runner.set_daily([Bar.from_mapping(b) for b in bot.fetch_yahoo_bars("1d", 180)])
                    daily_day = now.date()
                except Exception:
                    pass
            price = bot.fetch_latest_price()
            if price is not None:
                for ev in runner.on_price(now, float(price)):
                    print(ev.text)
            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    print(runner.summary_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
