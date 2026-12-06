"""v2 설정 — 나스닥 시그널 봇 G1(2026-12-06) 파라미터 단일 출처.

기존 실전 봇(`/workspace/nasdaq-signal-bot/nasdaq_smart_signal.py`)의 상수를 그대로 옮겨 적었다.
v2 는 이 파일만 고치면 되고, 실전 봇 코드는 한 줄도 건드리지 않는다.

값의 근거
- G1 진입: prevday_break · daily_sr · larry · bitgak(3,48,12) · donchian_55, ema20_pullback OFF,
  바닥 숏 차단(20세션 저가 위 3×ATR14 이내 SHORT 금지), 손절 min(90, max(30, ATR14×1.1)).
- G1 청산: 추세형 3종(larry·prevday_break·donchian_55) 200/100/50 오버나잇,
  bitgak 150/70/50 오버나잇, daily_sr 90/40 + 01:00 정리.
  본절 잠금은 모든 규칙 5pt, 손절선 이동은 KST 23시·00시 봉 마감 때만(추세·빗각).
- 검증: holdout_g1/REPORT.md (15년·야후 1년, PR #27 G1) · tests/test_g1_live.py
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import Final

# ── 계약·손익 단가 ────────────────────────────────────────────────────────────
NQ_POINT_KRW: Final[float] = 26_800.0    # NQ 1계약 1pt = 26,800원
MNQ_POINT_KRW: Final[float] = 2_680.0    # MNQ 1계약 1pt = 2,680원 (NQ 의 1/10)
FEE_KRW: Final[float] = 6_700.0          # NQ 1계약 왕복 수수료
TICK: Final[float] = 0.25                # NQ 호가 단위

# 계약 단위: 1 NQ = 10 MNQ (포인트 가치가 10배)
MNQ_PER_NQ: Final[int] = 10

# ── 창구 시간 (KST) ───────────────────────────────────────────────────────────
@dataclass(frozen=True)
class EntryWindow:
    """1H 신규 진입 창구 하나.

    label        : 사람이 읽는 창구 이름
    at           : 창구가 열리는 시각(정각)
    signal_bar_hour : 이 창구에서 판정하는 '마지막으로 마감된 1H 봉'의 시작 시각(KST)
    price_from_open : True 면 창구 시점의 현재가로 진입(23:30 = 미국장 개장), False 면 봉 종가로 진입
    """
    label: str
    at: time
    signal_bar_hour: int
    price_from_open: bool


# 22시봉(23:00 마감) → 23:30 개장가 진입 · 23시봉(00:00 마감) → 00:00 종가 진입.
# 00시봉(01:00 마감)은 진입하지 않는다(C안) — 자는 사이 보호선까지 못 가기 때문.
ENTRY_WINDOWS: Final[tuple[EntryWindow, ...]] = (
    EntryWindow("23:30", time(23, 30), 22, True),
    EntryWindow("00:00", time(0, 0), 23, False),
)
ENTRY_WINDOW_TEXT: Final[str] = "23:30~00:59"
ENTRY_END_HHMM: Final[int] = 59           # 00:59 까지 (01:00 정각 진입 없음)
PREORDER_LEAD_MIN: Final[int] = 5         # 정각 5분 전(23:25·23:55) 선배치 계산
CLEANUP_AT: Final[time] = time(1, 0)      # 00시봉 마감 = 01:00 (daily_sr 정리 시점)
CLEANUP_HOURS: Final[tuple[int, int]] = (1, 8)      # 01:00~07:59 정리 창구
SL_MOVE_HOURS: Final[tuple[int, ...]] = (23, 0)     # 손절선을 옮길 수 있는 봉(23시·00시봉)
SESSION_SHIFT_HOURS: Final[int] = 8       # 세션 경계 = KST 08:00 (dt - 8h)

# ── G1 진입 규칙 ──────────────────────────────────────────────────────────────
# 판정 순서 고정. 앞 규칙이 서면 뒤 규칙은 보지 않는다(실전과 동일).
RULE_ORDER: Final[tuple[str, ...]] = (
    "prevday_break", "ema20_pullback", "daily_sr", "larry", "bitgak", "donchian_55",
)
G1_RULES: Final[tuple[str, ...]] = ("prevday_break", "daily_sr", "larry", "bitgak", "donchian_55")
RULE_KR: Final[dict[str, str]] = {
    "prevday_break": "전일 고·저 돌파",
    "ema20_pullback": "EMA20 눌림",
    "daily_sr": "일봉 지지·저항",
    "larry": "래리 돌파",
    "bitgak": "빗각",
    "donchian_55": "돈치안 55 돌파",
}

TREND_RULES: Final[frozenset[str]] = frozenset({"larry", "prevday_break", "donchian_55"})
OVERNIGHT_RULES: Final[frozenset[str]] = frozenset(TREND_RULES | {"bitgak"})

SL_MIN_PTS: Final[float] = 30.0
SL_MAX_PTS: Final[float] = 90.0
SL_ATR_MULT: Final[float] = 1.1
SL_ROUND_PTS: Final[int] = 1              # round(ATR×1.1) — 정수 pt

BOTTOM_SHORT_SESSIONS: Final[int] = 20          # 직전 20세션 저가
BOTTOM_SHORT_MIN_SESSIONS: Final[int] = 60      # 세션 특징을 쓰려면 직전 60세션 필요
BOTTOM_SHORT_ATR_MULT: Final[float] = 3.0

DONCHIAN_N: Final[int] = 55
DAILY_SR_RECENT_DAYS: Final[int] = 5
DAILY_SR_SCAN_DAYS: Final[int] = 60
DAILY_SR_MIN_HISTORY: Final[int] = 10
DAILY_SR_MIN_BARS: Final[int] = 15

STALE_PTS_FLOOR: Final[float] = 15.0      # 묵은 신호 판정: |현재가-마감가| > max(15, 0.3×ATR)
STALE_ATR_MULT: Final[float] = 0.3

LIVE_WINDOW: Final[int] = 150             # 실전 fetch_1h_bars 와 같은 1H 봉 수(EMA·슈퍼트렌드 창)
CONTEXT_BARS: Final[int] = 1600           # 60세션 확보용 1H 문맥(바닥 숏 차단)
EMA_K20: Final[float] = 2.0 / 21.0
EMA_K60: Final[float] = 2.0 / 61.0
SUPERTREND_ATR_N: Final[int] = 10
SUPERTREND_MULT: Final[float] = 3.0

# ── 규칙 파라미터 ─────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class BitgakParams:
    k: int = 3          # 스윙 피벗 확정 좌우 봉 수
    w: int = 48         # 앵커를 찾는 최근 봉 수
    r: int = 12         # 돌파·이탈 후 유효 봉 수(신선도)
    anchor_gap: int = 6  # 첫 앵커에서 이만큼 지난 피벗만 두 번째 앵커 후보


@dataclass(frozen=True)
class TrendlineParams:
    left: int = 4       # 피벗 확정 왼쪽 봉 수
    right: int = 4      # 피벗 확정 오른쪽 봉 수
    max_age: int = 80   # 최근 확정 피벗이 현재 봉에서 이만큼 안쪽이어야 인정


BITGAK: Final[BitgakParams] = BitgakParams()
TRENDLINE: Final[TrendlineParams] = TrendlineParams()

# ── 규칙별 청산 파라미터 ──────────────────────────────────────────────────────
@dataclass(frozen=True)
class ExitParams:
    """본절·추적 손절 규칙.

    be_trigger : 본절로 옮기는 수익폭(pt)
    be_lock    : 본절 손절선 = 진입가 ± be_lock
    trail_start: 추적 손절 발동 수익폭(pt)
    trail_gap  : 추적 손절 거리 = peak ∓ trail_gap
    move_hours : 손절선을 옮길 수 있는 봉의 KST 시각. None 이면 매 봉 마감마다
    at01       : True 면 01:00(00시봉 마감)에 미보호 포지션 정리
    """
    be_trigger: float
    be_lock: float
    trail_start: float
    trail_gap: float
    move_hours: tuple[int, ...] | None
    at01: bool


EXIT_TREND: Final[ExitParams] = ExitParams(50.0, 5.0, 200.0, 100.0, SL_MOVE_HOURS, False)
EXIT_BITGAK: Final[ExitParams] = ExitParams(50.0, 5.0, 150.0, 70.0, SL_MOVE_HOURS, False)
EXIT_DEFAULT: Final[ExitParams] = ExitParams(35.0, 5.0, 90.0, 40.0, None, True)


def exit_params(rule: str | None) -> ExitParams:
    """규칙별 청산 파라미터 — 추세형 3종 / 빗각 / 그 밖(daily_sr·ema20_pullback·미상)."""
    if rule in TREND_RULES:
        return EXIT_TREND
    if rule == "bitgak":
        return EXIT_BITGAK
    return EXIT_DEFAULT


def is_overnight(rule: str | None) -> bool:
    """01:00 정리 없이 밤새 보유하는 규칙인지(추세형 3종·빗각)."""
    return rule in OVERNIGHT_RULES


# ── 동적 사이징 ───────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class SizingParams:
    """계좌 고점 대비 손실에 따른 자동 감량(1 NQ → 5 MNQ → 3 MNQ)과 회복 복귀.

    tier1_dd_pct : 고점 대비 이만큼 하락하면 5 MNQ
    tier2_dd_pct : 이만큼 하락하면 3 MNQ
    recover_band_pct : 회복 판정 여유(고점에 이만큼 가까워져야 한 단계 복귀 — 오르내림 방지)
    macro_factor : 확정 매크로(FOMC·CPI 등) 당일 계약 수 배율
    """
    tier1_dd_pct: float = 0.05
    tier2_dd_pct: float = 0.10
    recover_band_pct: float = 0.01
    macro_factor: float = 0.5
    full_mnq_units: int = 10      # 1 NQ
    tier1_mnq_units: int = 5
    tier2_mnq_units: int = 3
    min_mnq_units: int = 1


SIZING: Final[SizingParams] = SizingParams()

# 확정 매크로 일정(FOMC·CPI·고용보고서 등) — 재호님이 주는 날짜를 여기에 적는다.
# 값은 "YYYY-MM-DD" 목록이며, shadow runner 는 이 날짜에 0.5x 감량을 적용한다.
MACRO_EVENT_DAYS: Final[frozenset[str]] = frozenset()
