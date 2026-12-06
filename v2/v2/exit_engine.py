"""봉 마감 기준 청산 엔진.

핵심 원칙: **손절선은 1H 봉이 마감될 때만 옮긴다.** 봉 중간 고점으로 본절을 올리면
백테스트에는 없는 청산이 생긴다(2026-12-04 00:20 -12pt 사례). 이 엔진은
PR #31(`origin/claude/project-thread-68nzhh`)의 `h1_track_update` /
`h1_entry_move_key` 를 그대로 옮겨, 백테스트(run_exit_bitgak · run_exit)와 실전이
같은 순서로 판정하게 한다.

판정 순서 (1회 추적)
  ① 직전 확인 이후의 1분봉을 시간순으로 보며 '현재' 손절선에 닿았는지 먼저 본다
     (봉 안에서는 손절 먼저, 갭이면 시가 체결).
  ② 기록(last_move_bar)보다 새로 마감된 1H 봉이 있으면 그 봉까지의 peak 로
     본절·추적선을 옮긴다. 추세형 3종·빗각은 마감 봉이 23시봉·00시봉일 때만
     (= 00:00·01:00 처리), daily_sr 등은 매 봉 마감마다.
  ③ 마감 이후(현재 봉)의 1분봉·현재가는 새 손절선으로 다시 본다.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Iterable, Sequence

from . import config
from .models import Bar, ExitResult, Move, PositionState, Side, Signal, TrackResult
from .strategies_g1 import round_tick, session_of

# ── 시간 helpers ─────────────────────────────────────────────────────────────
def closed_bar_start(now: datetime) -> datetime:
    """now 시점에 가장 최근 마감된 1H 봉의 시작 시각(KST 정시)."""
    return now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


def session_date_kst(now: datetime) -> str:
    """1H 거래일(세션) 키 — KST 08:00 경계."""
    return session_of(now).isoformat()


def entry_move_key(now: datetime, signal_bar_dt: datetime, rule: str | None) -> datetime:
    """진입 때 기록할 last_move_bar — 첫 손절선 이동 시점을 백테스트와 맞춘다.

    00:00 진입(23시봉 신호): 신호 봉(23시봉)을 기록 → 첫 이동은 00시봉 마감(01:00).
    23:30 진입(22시봉 신호): 진행 중인 23시봉을 기록 → 00:00 에는 옮기지 않고 첫 이동은 01:00.
    daily_sr 등 01:00 정리 규칙은 신호 봉을 기록해 00:00(23시봉 마감)에 첫 이동을 한다.
    """
    if not config.is_overnight(rule):
        return signal_bar_dt
    if now.hour == 23:
        return now.replace(minute=0, second=0, microsecond=0)
    return signal_bar_dt


# ── 보호 손절선 ───────────────────────────────────────────────────────────────
def protect_level(side: Side | str, entry: float, peak: float,
                  p: config.ExitParams) -> float | None:
    """수익(peak 기준)에 따른 보호 손절선 — 추적 구간이면 peak∓gap, 본절 구간이면 진입±lock.

    아직 본절 발동 전이면 None(원 손절 유지).
    """
    sd = Side.parse(side)
    sgn = sd.sign
    gain = (float(peak) - float(entry)) * sgn
    if gain >= p.trail_start:
        return round_tick(float(peak) - p.trail_gap * sgn)
    if gain >= p.be_trigger:
        return round_tick(float(entry) + p.be_lock * sgn)
    return None


def tighten(side: Side | str, current: float, level: float) -> float:
    """손절선은 한 방향으로만 조인다(롱은 올리고 숏은 내린다)."""
    sd = Side.parse(side)
    return max(current, level) if sd is Side.LONG else min(current, level)


def pnl_pts(side: Side | str, entry: float, exit_price: float) -> float:
    return round_tick((float(exit_price) - float(entry)) * Side.parse(side).sign)


def init_position(signal: Signal, now: datetime) -> PositionState:
    """신호로 포지션 추적 상태를 만든다(진입 직후)."""
    return PositionState(
        signal=signal,
        stop=signal.stop,
        peak=signal.entry,
        last_move_bar=entry_move_key(now, signal.bar_dt, signal.rule),
        be_moved=False,
        opened_at=now,
    )


# ── 1분봉·현재가 추적 ────────────────────────────────────────────────────────
def _scan(pos: PositionState, bars: Sequence[Bar]) -> float | None:
    """봉들을 시간순으로 보며 손절 터치를 먼저 확인한다. 터치가 없으면 peak 만 갱신."""
    sd = pos.side
    sl = float(pos.stop)
    for b in bars:
        if sd is Side.LONG and b.low <= sl:
            return min(b.open, sl)
        if sd is Side.SHORT and b.high >= sl:
            return max(b.open, sl)
        fav = b.high if sd is Side.LONG else b.low
        pos.peak = max(pos.peak, fav) if sd is Side.LONG else min(pos.peak, fav)
    return None


def _move_after_close(pos: PositionState, closed: datetime) -> list[Move]:
    """마감된 1H 봉(들) 기준으로 본절·추적선을 옮긴다. 이동 창구가 아니면 기록만 갱신.

    봇이 꺼져 있던 사이 여러 봉이 마감됐어도, 그중 하나라도 이동 창구 봉이면 옮긴다
    (peak 는 1분봉·현재가로 계속 누적된 값).
    """
    p = pos.signal.exit_params
    last = pos.last_move_bar
    hours: list[int] = []
    if last is None:
        hours = [closed.hour]
    else:
        span = int((closed - last).total_seconds() // 3600)
        hours = [(last + timedelta(hours=k)).hour for k in range(1, min(span, 48) + 1)]
    moves: list[Move] = []
    if p.move_hours is None or any(h in p.move_hours for h in hours):
        sgn = pos.side.sign
        gain = (pos.peak - pos.entry) * sgn
        level = protect_level(pos.side, pos.entry, pos.peak, p)
        if level is not None:
            old = float(pos.stop)
            new = tighten(pos.side, old, level)
            if new != old:
                k = "trail" if gain >= p.trail_start else "be"
                pos.stop = new
                pos.be_moved = True
                moves.append(Move(k, old, new))
                pos._move_log.append((k, old, new))
    pos.last_move_bar = closed
    return moves


def track_position(pos: PositionState, now: datetime, price: float,
                   bars_1m: Iterable[Bar] = ()) -> TrackResult:
    """보유 포지션 1회 추적 — 위 모듈 설명의 ①②③ 순서.

    pos 의 stop·peak·last_move_bar 를 갱신하고, 청산이면 exit_price 를 돌려준다.
    """
    closed = closed_bar_start(now)
    cur_start = closed + timedelta(hours=1)
    pending = pos.last_move_bar is None or closed > pos.last_move_bar
    seq = sorted(bars_1m or (), key=lambda b: b.dt)
    pre = [b for b in seq if b.dt < cur_start] if pending else []
    post = [b for b in seq if b.dt >= cur_start] if pending else list(seq)

    px = _scan(pos, pre)
    if px is not None:
        return TrackResult(round_tick(px), (), pos.peak, pos.last_move_bar)
    moves: tuple[Move, ...] = ()
    if pending:
        moves = tuple(_move_after_close(pos, closed))
    px = _scan(pos, post)
    if px is None:
        if (pos.side is Side.LONG and price <= pos.stop) or (pos.side is Side.SHORT and price >= pos.stop):
            px = float(price)   # 1분봉이 비어 꼬리를 못 본 경우: 현재가로 기록
        else:
            pos.peak = max(pos.peak, price) if pos.side is Side.LONG else min(pos.peak, price)
    return TrackResult(None if px is None else round_tick(px), moves, pos.peak, pos.last_move_bar)


def at01_cleanup_due(now: datetime, pos: PositionState, closed_sessions: Iterable[str] = ()) -> bool:
    """01:00 마감 정리(C안)가 필요한 시점인지 — daily_sr 등 01:00 정리 규칙만.

    조건: ① 01:00~07:59 ② 진입한 세션의 밤 안 ③ 본절·추적 미도달 ④ 이 세션에서 아직 정리 안 함.
    오버나잇 규칙(추세형 3종·빗각)은 대상이 아니다.
    """
    if pos.signal.exit_params.at01 is False:
        return False
    if not (config.CLEANUP_HOURS[0] <= now.hour < config.CLEANUP_HOURS[1]):
        return False
    if pos.signal.session_date != session_date_kst(now):
        return False
    if pos.signal.session_date in set(closed_sessions):
        return False
    return not pos.protected


# ── 봉 단위 청산 시뮬레이션(백테스트 동일) ───────────────────────────────────
def simulate_exit(bars: Sequence[Bar], i0: int, side: Side | str, entry: float, stop: float,
                  p: config.ExitParams, pre: Sequence[Bar] = ()) -> ExitResult:
    """i0 봉부터 청산까지 봉 마감 기준으로 추적한다 (백테스트 run_exit · run_exit_bitgak 동일).

    - 같은 봉 안에서는 손절 먼저, 갭으로 손절선을 넘겨 시작하면 시가 체결.
    - peak 는 봉 고점(롱)/저점(숏)으로 갱신(진입 직후 남은 구간은 pre 봉으로).
    - 손절선 이동은 p.move_hours 창구 봉의 '마감 처리'에서만(peak ∓ gap / 진입 ± lock).
    - p.at01 이면 진입 당일 00시봉(01:00 마감) 종가에서, 아직 본절·추적 전이면 청산.
    """
    sd = Side.parse(side)
    sgn = sd.sign
    entry = float(entry)
    sl = float(stop)
    peak = entry
    be = False

    def hit(b: Bar) -> float | None:
        nonlocal peak
        if sd is Side.LONG and b.low <= sl:
            return min(b.open, sl)
        if sd is Side.SHORT and b.high >= sl:
            return max(b.open, sl)
        peak = max(peak, b.high) if sd is Side.LONG else min(peak, b.low)
        return None

    for b in pre or ():
        px = hit(b)
        if px is not None:
            return ExitResult(i0 - 1, round_tick(px), pnl_pts(sd, entry, px), "stop")
        # 백테스트 run_exit 과 같게: 매 봉 마감마다 옮기는 규칙(daily_sr 등)은 진입 직후
        # 남은 5분봉 구간(23:30~24:00)에서도 peak 기준으로 손절선을 옮긴다.
        if p.move_hours is None:
            level = protect_level(sd, entry, peak, p)
            if level is not None:
                sl = tighten(sd, sl, level)
                be = True

    t0 = bars[i0].dt if 0 <= i0 < len(bars) else None
    moves: list[Move] = []
    for i in range(i0, len(bars)):
        b = bars[i]
        px = hit(b)
        if px is not None:
            return ExitResult(i, round_tick(px), pnl_pts(sd, entry, px), "stop", tuple(moves))
        if p.move_hours is None or b.dt.hour in p.move_hours:
            level = protect_level(sd, entry, peak, p)
            if level is not None:
                new = tighten(sd, sl, level)
                if new != sl:
                    moves.append(Move("trail" if (peak - entry) * sgn >= p.trail_start else "be", sl, new, b.dt))
                    sl = new
                    be = True
        if p.at01 and b.dt.hour == 0 and t0 is not None and b.dt - t0 <= timedelta(hours=2) and not be:
            return ExitResult(i, round_tick(b.close), pnl_pts(sd, entry, b.close), "at01", tuple(moves))

    if not bars:
        return ExitResult(i0, round_tick(entry), 0.0, "end")
    last = bars[-1].close
    return ExitResult(len(bars) - 1, round_tick(last), pnl_pts(sd, entry, last), "end", tuple(moves))


def describe_exit(side: Side | str, entry: float, stop: float, p: config.ExitParams) -> str:
    """청산 규칙 안내 문구(알림·로그용)."""
    sd = Side.parse(side)
    sgn = sd.sign
    ext = "고점" if sd is Side.LONG else "저점"
    gap = f"-{p.trail_gap:.0f}pt" if sd is Side.LONG else f"+{p.trail_gap:.0f}pt"
    move = ("23시·00시 봉 마감 때만 이동" if p.move_hours else "매 봉 마감 때 이동")
    at01 = "01:00 정리" if p.at01 else "오버나잇(01:00 정리 없음)"
    return (f"본절 +{p.be_trigger:.0f}pt → 진입{sgn * p.be_lock:+.0f}pt · "
            f"추적 +{p.trail_start:.0f}pt부터 {ext} {gap} · {move} · {at01}")
