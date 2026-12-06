"""v2 데이터 모델 — 봉·신호·포지션·체결·계좌 상태를 명확한 타입으로 다룬다."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Any, Mapping

from . import config


class Side(str, Enum):
    """포지션 방향. 값은 실전 봇과 같은 문자열("LONG"/"SHORT")이다."""

    LONG = "LONG"
    SHORT = "SHORT"

    @property
    def sign(self) -> float:
        """가격 진행 방향 부호 — LONG +1 / SHORT -1."""
        return 1.0 if self is Side.LONG else -1.0

    @property
    def badge(self) -> str:
        """알림용 표시."""
        return "🟢 롱" if self is Side.LONG else "🔴 숏"

    @classmethod
    def parse(cls, value: "str | Side") -> "Side":
        if isinstance(value, Side):
            return value
        v = str(value).strip().upper()
        if v in ("LONG", "L", "BUY"):
            return cls.LONG
        if v in ("SHORT", "S", "SELL"):
            return cls.SHORT
        raise ValueError(f"알 수 없는 방향: {value!r}")


@dataclass(frozen=True, slots=True)
class Bar:
    """시세 봉 하나(마감된 봉만 전략에 넣는다).

    dt 는 봉 시작 시각(KST). volume 은 0 이어도 된다(1H 전략은 거래량을 쓰지 않는다).
    """
    dt: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def __post_init__(self) -> None:
        vals = (self.open, self.high, self.low, self.close)
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals):
            raise ValueError(f"봉 가격이 유한한 수가 아님: {self!r}")
        if self.high < self.low:
            raise ValueError(f"고가 < 저가: {self.dt} {self.high} < {self.low}")

    # ── 변환 ──
    @classmethod
    def from_mapping(cls, m: Mapping[str, Any]) -> "Bar":
        """실전 봇·CSV 로더의 dict({dt, open, high, low, close[, volume]})에서 만든다."""
        return cls(
            dt=m["dt"],
            open=float(m["open"]),
            high=float(m["high"]),
            low=float(m["low"]),
            close=float(m["close"]),
            volume=float(m.get("volume") or 0.0),
        )

    @classmethod
    def from_values(cls, dt: datetime, o: float, h: float, l: float, c: float, v: float = 0.0) -> "Bar":
        return cls(dt=dt, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v))

    def as_mapping(self) -> dict[str, Any]:
        """기존 봇 함수(bitgak_signal 등)에 넘길 dict."""
        return {"dt": self.dt, "open": self.open, "high": self.high, "low": self.low,
                "close": self.close, "volume": self.volume}

    # ── 성질 ──
    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def body(self) -> float:
        return self.close - self.open

    @property
    def session(self) -> date:
        """세션 날짜(KST 08:00 경계)."""
        return (self.dt - timedelta(hours=config.SESSION_SHIFT_HOURS)).date()

    @property
    def hour(self) -> int:
        return self.dt.hour

    @property
    def is_bull(self) -> bool:
        return self.close > self.open

    @property
    def is_bear(self) -> bool:
        return self.close < self.open

    def with_close(self, close: float) -> "Bar":
        """종가만 바꾼 사본(선배치 계산용)."""
        return Bar(self.dt, self.open, max(self.high, close), min(self.low, close), close, self.volume)


# ── 신호 ──────────────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class Candidate:
    """규칙 판정 결과(아직 진입가·손절가가 붙기 전)."""
    rule: str
    side: Side
    reason: str
    bar_dt: datetime

    @property
    def rule_kr(self) -> str:
        return config.RULE_KR.get(self.rule, self.rule)


@dataclass(frozen=True, slots=True)
class Signal:
    """실행 가능한 1H 신호 — 진입가·손절가·손절폭과 규칙·세션을 함께 갖는다."""
    rule: str
    side: Side
    entry: float
    stop: float
    stop_pts: float
    atr: float
    bar_dt: datetime
    session_date: str
    reason: str = ""
    aligned: bool = False
    signal_id: str = ""
    window: str = ""

    @property
    def rule_kr(self) -> str:
        return config.RULE_KR.get(self.rule, self.rule)

    @property
    def grade(self) -> str:
        return "💎 추세일치(길게 추천)" if self.aligned else "⚡ 역추세(짧게 추천)"

    @property
    def overnight(self) -> bool:
        return config.is_overnight(self.rule)

    @property
    def exit_params(self) -> config.ExitParams:
        return config.exit_params(self.rule)

    @property
    def risk_krw(self) -> float:
        """1 NQ 1계약 기준 손절 금액."""
        return self.stop_pts * config.NQ_POINT_KRW


# ── 포지션 ────────────────────────────────────────────────────────────────────
@dataclass(slots=True)
class PositionState:
    """보유 포지션의 추적 상태(봇 상태 파일의 active_1h_signal 과 같은 정보).

    stop        : 현재 손절선(본절·추적 반영)
    peak        : 진입 후 최고(롱)/최저(숏) — 봉 중간에도 1분봉으로 갱신
    last_move_bar: 마지막으로 손절선 이동을 처리한 마감 1H 봉 시작 시각
    be_moved    : 본절·추적선으로 옮겨진 적이 있는지(01:00 정리 대상 판별)
    """
    signal: Signal
    stop: float
    peak: float
    last_move_bar: datetime | None = None
    be_moved: bool = False
    opened_at: datetime | None = None
    cleaned: bool = False
    _move_log: list[tuple[str, float, float]] = field(default_factory=list)

    @property
    def side(self) -> Side:
        return self.signal.side

    @property
    def entry(self) -> float:
        return self.signal.entry

    @property
    def rule(self) -> str:
        return self.signal.rule

    @property
    def protected(self) -> bool:
        """손절선이 진입가 너머(롱 +, 숏 -)로 옮겨졌는지 = 본절·추적 도달."""
        return self.stop >= self.entry if self.side is Side.LONG else self.stop <= self.entry

    @property
    def moves(self) -> list[tuple[str, float, float]]:
        return list(self._move_log)

    def open_pts(self, price: float) -> float:
        return (price - self.entry) * self.side.sign

    def stop_distance_pts(self, price: float) -> float:
        """현재가에서 손절선까지 남은 거리(pt, 항상 0 이상)."""
        return abs(price - self.stop)


@dataclass(frozen=True, slots=True)
class Move:
    """손절선 이동 1건."""
    kind: str          # "be" | "trail"
    old: float
    new: float
    at: datetime | None = None


@dataclass(frozen=True, slots=True)
class TrackResult:
    """1회 추적 결과 — exit_price 가 있으면 청산이다."""
    exit_price: float | None
    moves: tuple[Move, ...] = ()
    peak: float = 0.0
    last_move_bar: datetime | None = None

    @property
    def exited(self) -> bool:
        return self.exit_price is not None


@dataclass(frozen=True, slots=True)
class ExitResult:
    """봉 마감 기준 청산 시뮬레이션 결과."""
    exit_index: int
    exit_price: float
    pnl_pts: float
    reason: str               # "stop" | "at01" | "end"
    moves: tuple[Move, ...] = ()

    @property
    def pnl_krw(self) -> float:
        return self.pnl_pts * config.NQ_POINT_KRW - config.FEE_KRW


# ── 체결·계좌 ─────────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """신호가 대비 실제 체결 기록 — 슬리피지 집계 단위.

    slippage_pts 는 '불리한 방향'을 + 로 둔다(롱은 더 비싸게, 숏은 더 싸게 체결되면 +).
    """
    signal_id: str
    rule: str
    side: Side
    signal_price: float
    fill_price: float
    ts: datetime
    session_date: str = ""
    note: str = ""

    @property
    def slippage_pts(self) -> float:
        return (self.fill_price - self.signal_price) * self.side.sign

    @property
    def slippage_krw(self) -> float:
        return self.slippage_pts * config.NQ_POINT_KRW

    def as_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id, "rule": self.rule, "side": self.side.value,
            "signal_price": self.signal_price, "fill_price": self.fill_price,
            "slippage_pts": self.slippage_pts, "slippage_krw": self.slippage_krw,
            "ts": self.ts.isoformat(), "session_date": self.session_date, "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ExecutionRecord":
        return cls(
            signal_id=str(d.get("signal_id", "")), rule=str(d.get("rule", "")),
            side=Side.parse(d["side"]), signal_price=float(d["signal_price"]),
            fill_price=float(d["fill_price"]), ts=datetime.fromisoformat(d["ts"]),
            session_date=str(d.get("session_date", "")), note=str(d.get("note", "")),
        )


@dataclass(slots=True)
class AccountState:
    """계좌 상태 — 동적 사이징의 입력.

    high_water_krw 는 '확정 손익 기준' 계좌 고점이다. 평가손익으로 매번 갱신하지 않고
    청산이 끝난 뒤에만 올린다(장중 흔들림으로 감량·복귀가 오가지 않게).
    """
    equity_krw: float
    high_water_krw: float | None = None
    realized_today_krw: float = 0.0
    realized_week_krw: float = 0.0
    trades_today: int = 0
    day: date | None = None

    def __post_init__(self) -> None:
        if self.high_water_krw is None:
            self.high_water_krw = self.equity_krw

    @property
    def drawdown_pct(self) -> float:
        hw = float(self.high_water_krw or 0.0)
        if hw <= 0:
            return 0.0
        return max(0.0, (hw - self.equity_krw) / hw)

    def apply_result(self, pnl_krw: float) -> None:
        """청산 손익 반영 — 고점은 손익 확정 뒤에만 올린다."""
        self.equity_krw += pnl_krw
        self.realized_today_krw += pnl_krw
        self.realized_week_krw += pnl_krw
        self.trades_today += 1
        self.high_water_krw = max(float(self.high_water_krw or self.equity_krw), self.equity_krw)

    def roll_day(self, today: date) -> None:
        if self.day != today:
            self.day = today
            self.realized_today_krw = 0.0
            self.trades_today = 0
