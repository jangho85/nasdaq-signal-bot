"""G1 진입 전략 — 마감된 1H 봉만 입력받는 순수 함수.

G1(2026-12-06 재호님 승인) = 진입(E) + 추세형 3종 오버나잇 청산.

진입 규칙 5종 (판정 순서 고정, 앞 규칙이 서면 뒤는 보지 않는다)
  1. prevday_break   전일(세션) 고·저 돌파 + 1H EMA20/60 추세 일치
  2. daily_sr        과거 일봉 지지선 반등(양봉 15pt↑) / 저항선 반락(음봉 15pt↑)
                     + 1H 빗각 역추세면 이 규칙만 버린다
  3. larry           래리 윌리엄스 변동성 돌파(직전 봉 범위 ×0.5) + 슈퍼트렌드 방향
  4. bitgak(3,48,12) 상태형 앵커 빗각 돌파·이탈 후 유지
  5. donchian_55     55봉 신고가/신저가 신선 돌파
  (ema20_pullback 은 코드에 남아 있지만 G1 기본값에서는 OFF)

공통 필터
  - 바닥 숏 차단: 20세션 저가 위 3×ATR14 이내에서는 SHORT 금지(차단되면 다음 규칙으로)
  - 손절폭: min(90pt, max(30pt, round(ATR14×1.1)))

미래참조 방지: 모든 함수는 '마감된 봉'만 볼 수 있게 인덱스 i 를 명시적으로 받고,
i 이후 봉은 읽지 않는다. `evaluate_g1` 은 실전처럼 마지막 150봉 창(window)에서 지표를
다시 계산한다(실전 fetch_1h_bars 와 같은 조건).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Sequence

from . import config
from .models import Bar, Candidate, Side, Signal

# ── 지표 시계열 ───────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Series:
    """봉 + 봉별 지표(EMA20/60·ATR14·슈퍼트렌드 방향) 묶음. 모두 '마감 봉' 기준."""
    bars: tuple[Bar, ...]
    ema20: tuple[float, ...]
    ema60: tuple[float, ...]
    atr14: tuple[float, ...]
    supertrend: tuple[int, ...]

    def __len__(self) -> int:
        return len(self.bars)

    def __getitem__(self, i):
        return self.bars[i]

    @property
    def last(self) -> Bar:
        return self.bars[-1]

    @property
    def last_index(self) -> int:
        return len(self.bars) - 1

    def window(self, n: int = config.LIVE_WINDOW) -> "Series":
        """마지막 n봉만 남기고 지표를 다시 계산한 사본(실전 창과 같은 조건)."""
        return prepare(self.bars[-n:])


def prepare(bars: Sequence[Bar]) -> Series:
    """봉 마감 순서 그대로 EMA20/60·ATR14·슈퍼트렌드(10, 3.0)를 계산한다.

    실전 봇과 같은 수식이다.
      - EMA: 첫 봉 종가로 시작, k=2/21·2/61
      - ATR14: TR(직전 종가 기준) 단순평균, 최근 14개(초반은 있는 만큼)
      - 슈퍼트렌드: ATR10(직전 종가 기준) 단순평균, 배수 3.0, 1=LONG / -1=SHORT
    """
    bs = tuple(bars)
    n = len(bs)
    ema20 = [0.0] * n
    ema60 = [0.0] * n
    atr14 = [0.0] * n
    trs: list[float] = []
    e20: float | None = None
    e60 = 0.0
    for i, b in enumerate(bs):
        c = b.close
        if e20 is None:
            e20 = e60 = c
        else:
            e20 = c * config.EMA_K20 + e20 * (1.0 - config.EMA_K20)
            e60 = c * config.EMA_K60 + e60 * (1.0 - config.EMA_K60)
        ema20[i], ema60[i] = e20, e60
        pc = bs[i - 1].close if i else c
        trs.append(max(b.high - b.low, abs(b.high - pc), abs(b.low - pc)))
        atr14[i] = sum(trs[-14:]) / min(len(trs), 14)

    st = [1] * n
    f_up = [0.0] * n
    f_dn = [0.0] * n
    trs_st: list[float] = []
    for i, b in enumerate(bs):
        pc = bs[i - 1].close if i else b.open
        trs_st.append(max(b.high - b.low, abs(b.high - pc), abs(b.low - pc)))
        atr10 = sum(trs_st[-config.SUPERTREND_ATR_N:]) / min(len(trs_st), config.SUPERTREND_ATR_N)
        hl2 = (b.high + b.low) / 2.0
        b_up = hl2 + config.SUPERTREND_MULT * atr10
        b_dn = hl2 - config.SUPERTREND_MULT * atr10
        if i == 0:
            f_up[i], f_dn[i], st[i] = b_up, b_dn, 1
        else:
            f_up[i] = b_up if (b_up < f_up[i - 1] or bs[i - 1].close > f_up[i - 1]) else f_up[i - 1]
            f_dn[i] = b_dn if (b_dn > f_dn[i - 1] or bs[i - 1].close < f_dn[i - 1]) else f_dn[i - 1]
            if st[i - 1] == 1:
                st[i] = -1 if b.close < f_dn[i] else 1
            else:
                st[i] = 1 if b.close > f_up[i] else -1
    return Series(bs, tuple(ema20), tuple(ema60), tuple(atr14), tuple(st))


# ── 세션(08:00 경계) ──────────────────────────────────────────────────────────
def session_of(dt: datetime) -> date:
    return (dt - timedelta(hours=config.SESSION_SHIFT_HOURS)).date()


def session_ranges(bars: Sequence[Bar]) -> list[tuple[date, float, float]]:
    """(세션 날짜, 고가, 저가) 를 오래된→최근 순서로 돌려준다."""
    out: list[list] = []
    cur: date | None = None
    for b in bars:
        s = session_of(b.dt)
        if s != cur:
            cur = s
            out.append([s, b.high, b.low])
        else:
            if b.high > out[-1][1]:
                out[-1][1] = b.high
            if b.low < out[-1][2]:
                out[-1][2] = b.low
    return [(s, hi, lo) for s, hi, lo in out]


def prev_session_levels(bars: Sequence[Bar]) -> tuple[float, float] | None:
    """직전 세션의 (고가, 저가). 세션이 2개 미만이면 None."""
    rs = session_ranges(bars)
    if len(rs) < 2:
        return None
    _, hi, lo = rs[-2]
    return hi, lo


def session_lows(bars: Sequence[Bar], n: int = config.BOTTOM_SHORT_SESSIONS,
                 min_sessions: int = config.BOTTOM_SHORT_MIN_SESSIONS) -> list[float] | None:
    """현재 세션 이전 n세션의 세션 저가(오래된→최근). 직전 세션이 min_sessions 미만이면 None.

    현재(진행 중) 세션은 제외한다. 실전 h1_session_lows 와 같은 정의.
    """
    if not bars:
        return None
    s_cur = session_ranges(bars)[-1][0]
    lows: dict[date, float] = {}
    for b in bars:
        s = session_of(b.dt)
        lows[s] = b.low if s not in lows else min(lows[s], b.low)
    prior = [lows[s] for s in sorted(lows) if s < s_cur]
    if len(prior) < min_sessions:
        return None
    return prior[-n:]


def bottom_short_blocked(side: Side | str, close: float, low: float, atr: float,
                         lo20: Sequence[float] | None,
                         mult: float = config.BOTTOM_SHORT_ATR_MULT) -> bool:
    """바닥 숏 차단 — 20세션 저가 위 3×ATR14 이내면 SHORT 금지.

    수식: close - min(20세션 저가, 판정 봉 저가) <= 3 × ATR14.
    롱·데이터 없음·ATR 0 이하는 통과.
    """
    sd = Side.parse(side)
    if sd is not Side.SHORT or not lo20 or not atr or float(atr) <= 0:
        return False
    return float(close) - min(min(float(x) for x in lo20), float(low)) <= mult * float(atr)


def sl_points(atr: float) -> float:
    """손절폭 = min(90, max(30, round(ATR14×1.1)))."""
    v = float(round(float(atr) * config.SL_ATR_MULT))
    return min(config.SL_MAX_PTS, max(config.SL_MIN_PTS, v))


def round_tick(price: float, tick: float = config.TICK) -> float:
    return round(round(price / tick) * tick, 2)


# ── 일봉 지지·저항 ────────────────────────────────────────────────────────────
def _day_of(b: Bar) -> date:
    return b.dt.date() if isinstance(b.dt, datetime) else b.dt


def daily_sr_levels(daily_bars: Sequence[Bar], target_session: date,
                    recent: int = config.DAILY_SR_RECENT_DAYS,
                    scan: int = config.DAILY_SR_SCAN_DAYS,
                    min_history: int = config.DAILY_SR_MIN_HISTORY,
                    min_bars: int = config.DAILY_SR_MIN_BARS) -> tuple[list[float], list[float]]:
    """현재 세션 이전 일봉의 주요 지지·저항 — (저항 목록, 지지 목록).

    - 최근 5일 고가 최고 / 저가 최저
    - 최근 60일 2-2 스윙 고·저(좌우 2일보다 엄격히 높/낮은 날)
    실전 get_past_daily_sr_levels 와 같은 식. 일봉이 부족하면 빈 목록.
    """
    if len(daily_bars) < min_bars:
        return [], []
    past = [b for b in daily_bars if _day_of(b) < target_session]
    if len(past) < min_history:
        return [], []
    hist_h = [max(b.high for b in past[-recent:])]
    hist_l = [min(b.low for b in past[-recent:])]
    sub = past[-scan:]
    for m in range(2, len(sub) - 2):
        h = sub[m].high
        if h > sub[m - 1].high and h > sub[m - 2].high and h > sub[m + 1].high and h > sub[m + 2].high:
            hist_h.append(h)
        lo = sub[m].low
        if lo < sub[m - 1].low and lo < sub[m - 2].low and lo < sub[m + 1].low and lo < sub[m + 2].low:
            hist_l.append(lo)
    return hist_h, hist_l


def shift_levels(levels: Sequence[float], offset: float) -> list[float]:
    """Yahoo(CME) 가격 공간 → OANDA 가격 공간 이동(실전 basis_offset 과 같은 의미)."""
    return [float(x) - float(offset) for x in levels]


# ── 1H 빗각 역추세 차단 (daily_sr 전용) ──────────────────────────────────────
@dataclass(frozen=True)
class TrendlineState:
    i: int
    close: float
    above_dntl: bool
    below_uptl: bool
    dntl: dict | None = None
    uptl: dict | None = None


def swing_pivots(series: Series, i: int, kind: str,
                 p: config.TrendlineParams = config.TRENDLINE) -> list[tuple[int, float]]:
    """i 봉까지 확정된 스윙 피벗 [(index, price)] — kind "high"/"low".

    왼쪽 left봉·오른쪽 right봉보다 엄격히 높/낮아야 하고, 오른쪽 봉이 마감돼야
    (p + right <= i) 확정이다 → 미래참조 없음.
    """
    out: list[tuple[int, float]] = []
    bars = series.bars
    for j in range(p.left, i - p.right + 1):
        v = bars[j].high if kind == "high" else bars[j].low
        near = [bars[j - k].high if kind == "high" else bars[j - k].low for k in range(1, p.left + 1)]
        near += [bars[j + k].high if kind == "high" else bars[j + k].low
                 for k in range(1, p.right + 1)]
        if (kind == "high" and all(v > x for x in near)) or (kind == "low" and all(v < x for x in near)):
            out.append((j, v))
    return out


def trendline_state(series: Series, i: int | None = None,
                    p: config.TrendlineParams = config.TRENDLINE) -> TrendlineState:
    """마감 완료 1H 봉 기준 빗각 상태(실전 h1_trendline_state 와 같은 식)."""
    n = len(series)
    if i is None:
        i = n - 1
    out = TrendlineState(int(i), float("nan"), False, False)
    if i >= n or i < 2 * p.left:
        return out
    close = series.bars[i].close
    out = TrendlineState(i, close, False, False)

    hi = swing_pivots(series, i, "high", p)
    if len(hi) >= 2:
        (x1, y1), (x2, y2) = hi[-2], hi[-1]
        if x2 > x1 and (i - x2) <= p.max_age:
            slope = (y2 - y1) / float(x2 - x1)
            if slope < 0:
                cur = y2 + slope * float(i - x2)
                out = TrendlineState(i, close, close > cur, out.below_uptl,
                                     {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "slope": slope, "cur": cur},
                                     out.uptl)
    lo = swing_pivots(series, i, "low", p)
    if len(lo) >= 2:
        (a1, b1), (a2, b2) = lo[-2], lo[-1]
        if a2 > a1 and (i - a2) <= p.max_age:
            slope = (b2 - b1) / float(a2 - a1)
            if slope > 0:
                cur = b2 + slope * float(i - a2)
                out = TrendlineState(i, close, out.above_dntl, close < cur, out.dntl,
                                     {"x1": a1, "y1": b1, "x2": a2, "y2": b2, "slope": slope, "cur": cur})
    return out


def trendline_blocks(side: Side | str, tl: TrendlineState) -> bool:
    """daily_sr 역추세 차단 — LONG 은 상승 빗각 아래, SHORT 은 하락 빗각 위일 때."""
    sd = Side.parse(side)
    return (sd is Side.LONG and tl.below_uptl) or (sd is Side.SHORT and tl.above_dntl)


# ── 상태형 앵커 빗각 (bitgak) ────────────────────────────────────────────────
def bitgak_pivots(series: Series, i: int | None = None,
                  k: int = config.BITGAK.k) -> tuple[list[int], list[int]]:
    """(저점 피벗 index, 고점 피벗 index) — i 봉 시점에 확정된 것만(동률 인정)."""
    n = len(series)
    if i is None:
        i = n - 1
    if k < 1 or i < 2 * k:
        return [], []
    lo = [b.low for b in series.bars]
    hi = [b.high for b in series.bars]
    lows = [j for j in range(k, i - k + 1) if lo[j] == min(lo[j - k:j + k + 1])]
    highs = [j for j in range(k, i - k + 1) if hi[j] == max(hi[j - k:j + k + 1])]
    return lows, highs


def bitgak_line(series: Series, i: int, kind: str,
                prm: config.BitgakParams = config.BITGAK,
                pivots: tuple[list[int], list[int]] | None = None):
    """i 봉 시점의 앵커 빗각 연장함수 f(m) 또는 None.

    kind="down": 최근 w봉 확정 고점 중 가장 높은 A 에서, A+anchor_gap 이후 고점 B 중
    기울기가 가장 완만한(위쪽) 점으로 그은 하락선. kind="up" 은 저점으로 같은 방식의 상승선.
    """
    lows, highs = pivots if pivots is not None else bitgak_pivots(series, i, prm.k)
    pivs = highs if kind == "down" else lows
    ps = [j for j in pivs if i - prm.w <= j <= i - prm.k]
    if len(ps) < 2:
        return None
    bars = series.bars
    arr = (lambda j: bars[j].high) if kind == "down" else (lambda j: bars[j].low)
    a = max(ps, key=arr) if kind == "down" else min(ps, key=arr)
    after = [j for j in ps if j >= a + prm.anchor_gap]
    if not after:
        return None
    slope_of = lambda j: (arr(j) - arr(a)) / float(j - a)  # noqa: E731
    b = max(after, key=slope_of) if kind == "down" else min(after, key=slope_of)
    slope = slope_of(b)
    if (kind == "down" and slope >= 0) or (kind == "up" and slope <= 0):
        return None
    return lambda m: arr(a) + slope * float(m - a)


def bitgak_signal(series: Series, i: int | None = None,
                  prm: config.BitgakParams = config.BITGAK,
                  pivots: tuple[list[int], list[int]] | None = None) -> Side | None:
    """상태형 앵커 빗각 진입 — 최근 r봉 안 돌파 후 판정 봉도 선 밖이면 LONG(SHORT)."""
    n = len(series)
    if i is None:
        i = n - 1
    if i < 2 * prm.k + 1:
        return None
    c = series.bars[i].close
    if pivots is None:
        pivots = bitgak_pivots(series, i, prm.k)
    for kind, side in (("down", Side.LONG), ("up", Side.SHORT)):
        for m in range(i, max(i - prm.r, 1), -1):
            f = bitgak_line(series, m, kind, prm, pivots)
            if f is None:
                continue
            cm, cp = series.bars[m].close, series.bars[m - 1].close
            crossed = (cm > f(m) and cp <= f(m - 1)) if side is Side.LONG else (cm < f(m) and cp >= f(m - 1))
            if crossed:
                if (c > f(i)) if side is Side.LONG else (c < f(i)):
                    return side
                break
    return None


# ── 나머지 규칙 ───────────────────────────────────────────────────────────────
def prevday_break_signal(series: Series, prev_hl: tuple[float, float] | None) -> tuple[Side, str] | None:
    if prev_hl is None:
        return None
    prev_hi, prev_lo = prev_hl
    b, p = series.bars[-1], series.bars[-2]
    e20, e60 = series.ema20[-1], series.ema60[-1]
    if p.close <= prev_hi and b.close > prev_hi and e20 > e60:
        return Side.LONG, "전일 고·저점 돌파 + 1시간봉 20/60EMA 추세"
    if p.close >= prev_lo and b.close < prev_lo and e20 < e60:
        return Side.SHORT, "전일 고·저점 돌파 + 1시간봉 20/60EMA 추세"
    return None


def ema20_pullback_signal(series: Series) -> tuple[Side, str] | None:
    b = series.bars[-1]
    e20, e60 = series.ema20[-1], series.ema60[-1]
    if e20 > e60 and b.low <= e20 + 15.0 and b.close > e20 and b.close > b.open:
        return Side.LONG, "🧬 EMA20 지지 반등 (EMA20>60 추세 눌림)"
    if e20 < e60 and b.high >= e20 - 15.0 and b.close < e20 and b.close < b.open:
        return Side.SHORT, "🧬 EMA20 저항 반락 (EMA20<60 추세 반락)"
    return None


def daily_sr_signal(series: Series, levels: tuple[Sequence[float], Sequence[float]] | None,
                    trendline_filter: bool = True) -> tuple[Side, str] | None:
    """일봉 지지·저항 반등/반락. levels = (저항 목록, 지지 목록) — 이미 가격 공간 보정된 값."""
    if not levels:
        return None
    resist, support = levels
    b = series.bars[-1]
    got: tuple[Side, str] | None = None
    if support and any(b.low <= lv + 20 and b.close > lv and b.close > b.open
                       and (b.close - b.open) >= 15 for lv in support):
        got = Side.LONG, "과거 일봉 주요 지지선 반등 + 1시간봉 양봉"
    elif resist and any(b.high >= lv - 20 and b.close < lv and b.close < b.open
                        and (b.open - b.close) >= 15 for lv in resist):
        got = Side.SHORT, "과거 일봉 주요 저항선 반락 + 1시간봉 음봉"
    if got is not None and trendline_filter and trendline_blocks(got[0], trendline_state(series)):
        return None   # 빗각 역추세 — daily_sr 만 버리고 다음 규칙으로
    return got


def larry_signal(series: Series) -> tuple[Side, str] | None:
    b, p = series.bars[-1], series.bars[-2]
    st = series.supertrend[-1]
    rng = p.high - p.low
    if b.close > b.open + 0.5 * rng and st == 1:
        return Side.LONG, "⚡ 래리 윌리엄스 1H 변동성 돌파 + 슈퍼트렌드 롱"
    if b.close < b.open - 0.5 * rng and st == -1:
        return Side.SHORT, "⚡ 래리 윌리엄스 1H 변동성 돌파 + 슈퍼트렌드 숏"
    return None


def donchian55_signal(series: Series, i: int | None = None,
                      n: int = config.DONCHIAN_N) -> Side | None:
    """돈치안 55봉 돌파 — 직전 n봉(현재 봉 제외) 신고가/신저가를 이번 봉에서 새로 돌파."""
    if i is None:
        i = len(series) - 1
    if i < n + 1:
        return None
    bars = series.bars
    c = bars[i].close
    hh = max(b.high for b in bars[i - n:i])
    ll = min(b.low for b in bars[i - n:i])
    if c > hh and bars[i - 1].close <= hh:
        return Side.LONG
    if c < ll and bars[i - 1].close >= ll:
        return Side.SHORT
    return None


# ── 종합 판정 ─────────────────────────────────────────────────────────────────
def rule_signals(series: Series, levels=None, trendline_filter: bool = True,
                 rules: Sequence[str] = config.RULE_ORDER) -> dict[str, tuple[Side, str]]:
    """켜진 규칙 전부를 판정해 {rule: (side, reason)} 로 돌려준다(순서 무관, 테스트·선배치용)."""
    active = set(rules)
    out: dict[str, tuple[Side, str]] = {}
    if len(series) < 2:
        return out
    if "prevday_break" in active:
        got = prevday_break_signal(series, prev_session_levels(series.bars))
        if got:
            out["prevday_break"] = got
    if "ema20_pullback" in active:
        got = ema20_pullback_signal(series)
        if got:
            out["ema20_pullback"] = got
    if "daily_sr" in active and levels:
        got = daily_sr_signal(series, levels, trendline_filter)
        if got:
            out["daily_sr"] = got
    if "larry" in active:
        got = larry_signal(series)
        if got:
            out["larry"] = got
    if "bitgak" in active:
        sd = bitgak_signal(series)
        if sd:
            out["bitgak"] = (sd, "📐 상태형 앵커 빗각 — 하락 빗각 돌파 후 선 위 유지"
                             if sd is Side.LONG else "📐 상태형 앵커 빗각 — 상승 빗각 이탈 후 선 아래 유지")
    if "donchian_55" in active:
        sd = donchian55_signal(series)
        if sd:
            out["donchian_55"] = (sd, "📈 돈치안 55봉 신고가 돌파" if sd is Side.LONG else "📉 돈치안 55봉 신저가 이탈")
    return out


def evaluate_g1(series: Series, levels=None, lo20: Sequence[float] | None = None,
                rules: Sequence[str] = config.G1_RULES, trendline_filter: bool = True) -> Candidate | None:
    """G1 진입 판정 — 규칙 순서대로 첫 신호를 채택한다.

    시리즈는 '마감된 1H 봉'의 실전 창(마지막 150봉 권장, Series.window)이어야 한다.
    levels 는 daily_sr 용 (저항, 지지) 목록(가격 공간 보정 후), lo20 은 바닥 숏 차단용
    20세션 저가(없으면 차단하지 않는다 — 백테스트·실전과 같은 '판단 불가 = 통과').
    바닥 숏 차단에 걸린 SHORT 는 버리고 다음 규칙으로 넘어간다.
    """
    if len(series) < 2:
        return None
    active = set(rules)
    b = series.bars[-1]
    for rule in config.RULE_ORDER:
        if rule not in active:
            continue
        got: tuple[Side, str] | None = None
        if rule == "prevday_break":
            got = prevday_break_signal(series, prev_session_levels(series.bars))
        elif rule == "ema20_pullback":
            got = ema20_pullback_signal(series)
        elif rule == "daily_sr":
            got = daily_sr_signal(series, levels, trendline_filter) if levels else None
        elif rule == "larry":
            got = larry_signal(series)
        elif rule == "bitgak":
            sd = bitgak_signal(series)
            if sd:
                got = (sd, "📐 상태형 앵커 빗각 — 하락 빗각 돌파 후 선 위 유지"
                       if sd is Side.LONG else "📐 상태형 앵커 빗각 — 상승 빗각 이탈 후 선 아래 유지")
        elif rule == "donchian_55":
            sd = donchian55_signal(series)
            if sd:
                got = (sd, "📈 돈치안 55봉 신고가 돌파" if sd is Side.LONG else "📉 돈치안 55봉 신저가 이탈")
        if not got:
            continue
        side, reason = got
        if bottom_short_blocked(side, b.close, b.low, series.atr14[-1], lo20):
            continue
        return Candidate(rule=rule, side=side, reason=reason, bar_dt=b.dt)
    return None


def make_signal(cand: Candidate, entry: float, series: Series,
                window: str = "", signal_id: str = "") -> Signal:
    """판정 결과에 진입가·손절가를 붙여 실행 가능한 신호로 만든다.

    손절폭은 판정 봉의 ATR14 기준 min(90, max(30, round(ATR×1.1)).
    """
    atr = series.atr14[-1]
    pts = sl_points(atr)
    entry = round_tick(entry)
    stop = round_tick(entry - pts) if cand.side is Side.LONG else round_tick(entry + pts)
    e20, e60 = series.ema20[-1], series.ema60[-1]
    aligned = (cand.side is Side.LONG and e20 > e60) or (cand.side is Side.SHORT and e20 < e60)
    return Signal(rule=cand.rule, side=cand.side, entry=entry, stop=stop, stop_pts=pts, atr=atr,
                  bar_dt=cand.bar_dt, session_date=session_of(cand.bar_dt).isoformat(),
                  reason=cand.reason, aligned=aligned, signal_id=signal_id, window=window)


def is_stale(price: float, bar_close: float, atr: float) -> bool:
    """묵은 신호 — 23:30 개장가가 마감가에서 max(15pt, 0.3×ATR) 넘게 벗어났는지."""
    return abs(float(price) - float(bar_close)) > max(config.STALE_PTS_FLOOR,
                                                      config.STALE_ATR_MULT * float(atr))


def in_entry_window(now: datetime) -> bool:
    """1H 신규 진입 창구(23:30~00:59) 여부."""
    hhmm = now.hour * 100 + now.minute
    return hhmm >= 2330 or hhmm <= config.ENTRY_END_HHMM
