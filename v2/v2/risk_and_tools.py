"""실행 보조 도구 — 선배치 계산기 · 동적 사이징 · 슬리피지 감사 · 진행률 바.

여기 있는 것들은 매매 판정(전략·청산)과 분리된 '사람이 쓰는 도구'다.
 - compute_pre_order_levels : 23:25·23:55 에 미리 지정가를 걸 수 있게 돌파 예정가를 계산
 - DynamicSizer             : 계좌 고점 대비 손실 시 1 NQ → 5 MNQ → 3 MNQ 자동 감량
 - ExecutionAuditor         : `/체결 가격` 기록과 신호가 대비 슬리피지 누적
 - format_progress_bar      : 원화 평가손익 대신 본절·추적선까지 남은 pt 진행률
"""
from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

from . import config
from .models import Bar, ExecutionRecord, Side, Signal
from .strategies_g1 import (Series, bitgak_line, bitgak_pivots, evaluate_g1,
                            make_signal, prev_session_levels, round_tick, sl_points)


# ── 정각 5분 전 선배치 계산기 ────────────────────────────────────────────────
@dataclass(frozen=True)
class PreOrderLevel:
    """한 규칙의 선배치 후보 한 줄."""
    rule: str
    side: Side
    trigger: float          # 이 가격을 넘으면(롱)/깨면(숏) 신호 조건
    order_price: float      # 실제로 걸 지정가(스톱) — trigger 에서 1틱 바깥
    stop: float             # 신호가 났을 때의 손절가
    sl_pts: float
    exact: bool             # 마감 봉으로 계산한 확정 레벨인지(False = 잠정)
    note: str = ""

    def line(self) -> str:
        tag = "" if self.exact else " (잠정)"
        arrow = "▲" if self.side is Side.LONG else "▼"
        return (f"{arrow} {config.RULE_KR.get(self.rule, self.rule)} "
                f"{self.side.badge} 지정가 {self.order_price:,.2f} · 손절 {self.stop:,.2f} "
                f"(-{self.sl_pts:.0f}pt){tag}")


@dataclass(frozen=True)
class PreOrderPlan:
    """한 창구(23:30 또는 00:00) 직전의 선배치 계획."""
    window: str
    at: datetime
    signal_bar: datetime | None
    bar_closed: bool                  # 신호 봉이 이미 마감됐는지(23:30 창구만 True)
    ready: tuple[PreOrderLevel, ...] = ()   # 조건 이미 충족 — 창구가 열리면 신호
    watch: tuple[PreOrderLevel, ...] = ()   # 조건 미충족 — 이 가격에 미리 걸어 둔다
    notes: tuple[str, ...] = ()

    def has_any(self) -> bool:
        return bool(self.ready or self.watch)

    def text(self) -> str:
        head = f"⏰ {self.window} 창구 선배치 ({self.at:%m-%d %H:%M} 기준)"
        lines = [head]
        if self.ready:
            lines.append("✅ 이미 조건 충족 — 창구 열리면 시그널(지정가 체결 확인)")
            lines += ["  " + x.line() for x in self.ready]
        if self.watch:
            lines.append("🎯 돌파 예정가 — 슬리피지 제로 선배치")
            lines += ["  " + x.line() for x in self.watch]
        if not self.has_any():
            lines.append("· 오늘 밤 이 창구에서 걸 규칙 신호 없음(관망)")
        lines += ["  · " + n for n in self.notes]
        return "\n".join(lines)


def _next_window(now: datetime) -> tuple[str, datetime, int]:
    """now 다음에 오는 진입 창구의 (이름, 시각, 신호 봉 시작 시각) — 23:30 / 00:00."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    w2330 = today.replace(hour=23, minute=30)
    w0000 = today.replace(hour=0, minute=0) + timedelta(days=1)
    if now < w2330:
        return "23:30", w2330, 22
    if now < w0000:
        return "00:00", w0000, 23
    return "23:30", w2330 + timedelta(days=1), 22


def compute_pre_order_levels(series: Series, now: datetime,
                             levels: tuple[Sequence[float], Sequence[float]] | None = None,
                             lo20: Sequence[float] | None = None,
                             rules: Sequence[str] = config.G1_RULES,
                             partial_bar: Bar | None = None) -> PreOrderPlan:
    """정각 5분 전(23:25·23:55)에 쓸 '돌파 예정가' 계산.

    series 는 마감된 1H 봉. partial_bar 는 23:55 시점의 진행 중인 23시봉(있으면 잠정 계산).
    - 23:30 창구: 신호 봉(22시봉)이 이미 마감 → evaluate_g1 으로 '확정' 판정과
      미충족 규칙의 돌파 예정가를 함께 준다.
    - 00:00 창구: 신호 봉(23시봉)이 아직 진행 중 → 돌파 예정가만 잠정으로 준다.
      (래리 문턱은 23시봉 시가·직전 봉 범위로 확정, 추세 조건은 마감 때 확정)
    """
    name, at, sig_hour = _next_window(now)
    bars = series.bars
    if not bars:
        return PreOrderPlan(name, at, None, name == "23:30", (), (), ("봉이 없습니다 — 데이터 대기",))
    sig_bar_dt = None
    if bars:
        sig_bar_dt = at - timedelta(hours=1) if sig_hour == 23 else at.replace(hour=sig_hour, minute=0)
    closed = name == "23:30"
    notes: list[str] = []
    atr = series.atr14[-1] if series.atr14 else 55.0
    pts = sl_points(atr)

    ready: list[PreOrderLevel] = []
    if closed:
        cand = evaluate_g1(series, levels=levels, lo20=lo20, rules=rules)
        if cand is not None:
            sig = make_signal(cand, series.last.close, series, window=name)
            ready.append(PreOrderLevel(cand.rule, cand.side, series.last.close, series.last.close,
                                       sig.stop, sig.stop_pts, True, "마감 봉 조건 충족"))
        if cand is not None:
            notes.append("이미 신호가 선 상태 — 23:30 개장가가 마감가에서 15pt(또는 0.3×ATR) 넘게 "
                         "벌어지면 '묵은 신호'로 버려진다.")
    else:
        notes.append("00:00 창구는 23시봉이 아직 진행 중 — 아래는 마감 때 확정될 돌파 예정가(잠정).")

    # ── 규칙별 돌파 예정가 ──
    watch: list[PreOrderLevel] = []
    anchor = partial_bar if (partial_bar is not None and not closed) else (series.last if bars else None)
    prev = bars[-1] if (partial_bar is not None and not closed) else (bars[-2] if len(bars) > 1 else None)

    def add(rule: str, side: Side, trigger: float, exact: bool, note: str = "") -> None:
        stop = round_tick(trigger - pts) if side is Side.LONG else round_tick(trigger + pts)
        order = round_tick(trigger + config.TICK * side.sign)
        watch.append(PreOrderLevel(rule, side, round_tick(trigger), order, stop, pts, exact, note))

    if anchor is not None and prev is not None:
        if "larry" in rules:
            th_long = anchor.open + 0.5 * prev.range
            th_short = anchor.open - 0.5 * prev.range
            exact = closed   # 00:00 창구는 슈퍼트렌드가 마감 때 확정
            add("larry", Side.LONG, th_long, exact, "슈퍼트렌드 롱 + 종가가 이 위")
            add("larry", Side.SHORT, th_short, exact, "슈퍼트렌드 숏 + 종가가 이 아래")
        if "donchian_55" in rules and len(bars) >= config.DONCHIAN_N + 1:
            hh = max(b.high for b in bars[-config.DONCHIAN_N:])
            ll = min(b.low for b in bars[-config.DONCHIAN_N:])
            add("donchian_55", Side.LONG, hh, True, "55봉 신고가(직전 55봉 기준)")
            add("donchian_55", Side.SHORT, ll, True, "55봉 신저가(직전 55봉 기준)")
    if "prevday_break" in rules:
        pv = prev_session_levels(bars)
        if pv:
            prior_close = bars[-1].close
            add("prevday_break", Side.LONG, pv[0], True,
                "전일 고가 · 종가가 위로 마감 + EMA20>60" if prior_close <= pv[0] else "전일 고가(이미 위)")
            add("prevday_break", Side.SHORT, pv[1], True,
                "전일 저가 · 종가가 아래로 마감 + EMA20<60" if prior_close >= pv[1] else "전일 저가(이미 아래)")
    if "daily_sr" in rules and levels:
        resist, support = levels
        for lv in list(support)[-3:]:
            side = Side.LONG
            watch.append(PreOrderLevel("daily_sr", side, round_tick(float(lv)), round_tick(float(lv)),
                                       round_tick(float(lv) - pts), pts, True,
                                       "지지선 반등 — 지지선 위에서 양봉 15pt↑ 마감"))
        for lv in list(resist)[-3:]:
            watch.append(PreOrderLevel("daily_sr", Side.SHORT, round_tick(float(lv)), round_tick(float(lv)),
                                       round_tick(float(lv) + pts), pts, True,
                                       "저항선 반락 — 저항선 아래에서 음봉 15pt↑ 마감"))
    if "bitgak" in rules and bars:
        idx = len(bars) - 1 if closed else len(bars)
        piv = bitgak_pivots(series, min(idx, len(bars) - 1), config.BITGAK.k)
        for kind, side in (("down", Side.LONG), ("up", Side.SHORT)):
            f = bitgak_line(series, min(idx, len(bars) - 1), kind, config.BITGAK, piv)
            if f is None:
                continue
            lvl = float(f(idx))
            watch.append(PreOrderLevel("bitgak", side, round_tick(lvl), round_tick(lvl),
                                       round_tick(lvl - pts) if side is Side.LONG else round_tick(lvl + pts),
                                       pts, closed, "빗각 연장선 — 선 밖 유지"))

    # 이미 조건 충족 규칙은 watch 에서 뺀다(중복 방지)
    ready_rules = {x.rule for x in ready}
    watch = [x for x in watch if not (x.rule in ready_rules and closed)]
    return PreOrderPlan(name, at, sig_bar_dt, closed, tuple(ready), tuple(watch), tuple(notes))


# ── 동적 사이징 ───────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class SizingDecision:
    label: str
    mnq_units: int
    tier: int
    macro_factor: float
    reason: str

    @property
    def nq_equiv(self) -> float:
        return self.mnq_units / config.MNQ_PER_NQ

    @property
    def point_krw(self) -> float:
        """이 사이즈에서 1pt 당 원화."""
        return self.mnq_units * config.MNQ_POINT_KRW

    def risk_krw(self, stop_pts: float) -> float:
        return self.point_krw * float(stop_pts)


class DynamicSizer:
    """계좌 고점 대비 손실 시 자동 감량 · 회복 시 복귀 · 매크로 당일 0.5x.

    1 NQ(10 MNQ) → 5 MNQ → 3 MNQ. 감량은 즉시, 복귀는 여유(recover_band)를 두고
    한 단계씩만 한다(고점 근처에서 오르내림 방지).
    """

    def __init__(self, params: config.SizingParams = config.SIZING,
                 macro_days: Iterable[str] = config.MACRO_EVENT_DAYS):
        self.params = params
        self.macro_days = set(macro_days)

    def _units(self, tier: int) -> int:
        p = self.params
        return (p.full_mnq_units, p.tier1_mnq_units, p.tier2_mnq_units)[tier]

    def _raw_tier(self, dd: float) -> int:
        p = self.params
        if dd >= p.tier2_dd_pct:
            return 2
        if dd >= p.tier1_dd_pct:
            return 1
        return 0

    def decide(self, high_water_krw: float, equity_krw: float, *,
               day: date | str | None = None, prev_tier: int | None = None) -> SizingDecision:
        p = self.params
        hw = float(high_water_krw)
        eq = float(equity_krw)
        dd = 0.0 if hw <= 0 else max(0.0, (hw - eq) / hw)
        raw = self._raw_tier(dd)
        tier = raw
        if prev_tier is not None and raw < prev_tier:
            # 복귀는 한 단계씩, 임계값보다 recover_band 만큼 더 회복해야
            limit = p.tier2_dd_pct if prev_tier == 2 else p.tier1_dd_pct
            tier = prev_tier - 1 if dd <= max(0.0, limit - p.recover_band_pct) else prev_tier
        units = self._units(tier)
        macro = False
        key = day.isoformat() if isinstance(day, date) else (str(day) if day else None)
        if key and key in self.macro_days:
            macro = True
            units = max(p.min_mnq_units, int(math.floor(units * p.macro_factor + 1e-9)))
        label = "1 NQ" if units == config.MNQ_PER_NQ else f"{units} MNQ"
        reason = f"고점 대비 -{dd * 100:.1f}%"
        if tier:
            reason += f" → {tier}단계 감량"
        if macro:
            reason += f" · 매크로 당일 ×{p.macro_factor:g}"
        return SizingDecision(label, units, tier, p.macro_factor if macro else 1.0, reason)


# ── 체결 슬리피지 감사 ────────────────────────────────────────────────────────
class ExecutionAuditor:
    """`/체결 가격` 기록으로 신호가 대비 실제 슬리피지를 누적한다.

    신호를 먼저 register_signal 로 등록해 두고, 체결이 확인되면 log_fill 로 기록한다.
    신호가보다 불리하게 체결된 폭을 + 로 센다(롱은 더 비싸게, 숏은 더 싸게).
    """

    def __init__(self, records: Iterable[ExecutionRecord] = ()):
        self.records: list[ExecutionRecord] = list(records)
        self._pending: dict[str, Signal] = {}

    # 신호 등록
    def register_signal(self, signal: Signal, key: str | None = None) -> str:
        k = key or signal.signal_id or f"{signal.session_date}:{signal.rule}"
        self._pending[k] = signal
        return k

    def pending_keys(self) -> list[str]:
        return list(self._pending)

    # 체결 기록
    def log_fill(self, fill_price: float, *, signal: Signal | None = None, key: str | None = None,
                 ts: datetime | None = None, note: str = "") -> ExecutionRecord:
        sig = signal
        if sig is None:
            k = key or (next(reversed(self._pending), None) if self._pending else None)
            if k is None:
                raise KeyError("등록된 신호가 없습니다 — 신호를 먼저 register_signal 하세요")
            sig = self._pending[k]
            self._pending.pop(k, None)
            sid = sig.signal_id or k
        else:
            sid = sig.signal_id or (key or "")
            if key:
                self._pending.pop(key, None)
        rec = ExecutionRecord(
            signal_id=sid,
            rule=sig.rule, side=sig.side, signal_price=sig.entry,
            fill_price=round_tick(float(fill_price)), ts=ts or datetime.now(),
            session_date=sig.session_date, note=note,
        )
        self.records.append(rec)
        return rec

    # 집계
    def summary(self) -> dict:
        if not self.records:
            return {"count": 0, "avg_pts": 0.0, "avg_krw": 0.0, "median_pts": 0.0,
                    "worst_pts": 0.0, "best_pts": 0.0, "total_krw": 0.0, "adverse_ratio": 0.0}
        pts = [r.slippage_pts for r in self.records]
        return {
            "count": len(pts),
            "avg_pts": sum(pts) / len(pts),
            "avg_krw": sum(pts) / len(pts) * config.NQ_POINT_KRW,
            "median_pts": statistics.median(pts),
            "worst_pts": max(pts),
            "best_pts": min(pts),
            "total_krw": sum(pts) * config.NQ_POINT_KRW,
            "adverse_ratio": sum(1 for x in pts if x > 0) / len(pts),
        }

    def by_rule(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.records:
            d = out.setdefault(r.rule, {"count": 0, "sum_pts": 0.0, "worst_pts": 0.0})
            d["count"] += 1
            d["sum_pts"] += r.slippage_pts
            d["worst_pts"] = max(d["worst_pts"], r.slippage_pts)
        for d in out.values():
            d["avg_pts"] = d["sum_pts"] / d["count"]
            d["avg_krw"] = d["avg_pts"] * config.NQ_POINT_KRW
        return out

    def report(self) -> str:
        s = self.summary()
        if not s["count"]:
            return "체결 기록 없음 — `/체결 가격` 으로 기록하면 슬리피지가 집계됩니다."
        lines = [
            f"📉 체결 슬리피지 {s['count']}건",
            f"평균 {s['avg_pts']:+.2f}pt ({s['avg_krw']:+,.0f}원) · 중앙 {s['median_pts']:+.2f}pt",
            f"최악 {s['worst_pts']:+.2f}pt · 최선 {s['best_pts']:+.2f}pt · 누적 {s['total_krw']:+,.0f}원",
            f"불리 체결 비율 {s['adverse_ratio'] * 100:.0f}%",
        ]
        for rule, d in sorted(self.by_rule().items()):
            lines.append(f"  · {config.RULE_KR.get(rule, rule)}: {d['count']}건 평균 {d['avg_pts']:+.2f}pt")
        return "\n".join(lines)

    # 저장
    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps([r.as_dict() for r in self.records], ensure_ascii=False, indent=1),
                              encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "ExecutionAuditor":
        p = Path(path)
        if not p.exists():
            return cls()
        return cls(ExecutionRecord.from_dict(d) for d in json.loads(p.read_text(encoding="utf-8")))


# ── 진행률 바 ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Progress:
    fraction: float          # 0.0 ~ 1.0 (다음 목표까지)
    filled: int
    width: int
    bar: str
    label: str
    stage: str               # "risk" | "to_be" | "to_trail" | "trail"

    def line(self) -> str:
        return f"[{self.bar}] {self.fraction * 100:3.0f}% · {self.label}"


def progress_of(side: Side | str, entry: float, current: float, stop: float,
                p: config.ExitParams, width: int = 16) -> Progress:
    """본절·추적선까지 남은 pt 진행률 — 원화 평가손익은 쓰지 않는다."""
    sd = Side.parse(side)
    gain = (float(current) - float(entry)) * sd.sign
    width = max(4, int(width))
    if gain < 0:
        risk = (float(entry) - float(stop)) * sd.sign   # 0 보다 큼
        frac = 0.0 if risk <= 0 else max(0.0, min(1.0, 1.0 + gain / risk))
        stage, label = "risk", f"손절까지 {-gain:.2f}pt (손절선 {abs(current - stop):.2f}pt 앞)"
    elif gain < p.be_trigger:
        frac = gain / p.be_trigger if p.be_trigger > 0 else 1.0
        stage, label = "to_be", f"본절 +{p.be_trigger:.0f}pt까지 {p.be_trigger - gain:.2f}pt"
    elif gain < p.trail_start:
        span = max(1e-9, p.trail_start - p.be_trigger)
        frac = (gain - p.be_trigger) / span
        stage, label = "to_trail", f"추적 +{p.trail_start:.0f}pt까지 {p.trail_start - gain:.2f}pt (본절 확보)"
    else:
        frac = 1.0
        stage, label = "trail", "추적 중 — 봉 마감 때 손절선 이동"
    filled = max(0, min(width, int(round(frac * width))))
    return Progress(frac, filled, width, "█" * filled + "░" * (width - filled), label, stage)


def format_progress_bar(side: Side | str, entry: float, current: float, stop: float,
                        p: config.ExitParams, width: int = 16) -> str:
    """두 줄 진행률 — 손익 pt 진행 바 + 손절선 위치. (원화 표기 없음)"""
    sd = Side.parse(side)
    pr = progress_of(sd, entry, current, stop, p, width)
    gain = (float(current) - float(entry)) * sd.sign
    head = f"{sd.badge} {gain:+.2f}pt  "
    sl_line = f"🛡️ 손절선 {float(stop):,.2f} · 현재가에서 {abs(float(current) - float(stop)):.2f}pt"
    return f"{head}{pr.line()}\n{sl_line}"
