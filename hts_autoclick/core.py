"""HTS 마우스 자동주문 도구 — 순수 판단 로직 (화면·마우스·네트워크 없음, 리눅스에서도 테스트 가능).

여기 함수들은 '무엇을 할지'만 정한다. 실제 화면 읽기·휠은 screen.py / mouse.py가 맡고,
그 둘도 이 모듈의 판정이 OK일 때만 움직인다.

중요: 이 도구(1·2단계)에는 '주문 클릭(더블클릭)' 기능 자체가 없다. 주문은 항상 재호님이 직접 한다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, timezone

KST = timezone(timedelta(hours=9))
TICK = 0.25
CFD_SOURCES = ("oanda", "capitalcom")   # 봇과 동일: 이 시세면 HTS 보정(basis_offset)을 더한다


# ----------------------------------------------------------------------------- 가격 유틸
def round_tick(p: float) -> float:
    return round(round(float(p) / TICK) * TICK, 2)


_PRICE_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{4,6})\.(\d{2})")


def parse_price(text: str) -> float | None:
    """OCR 문자열에서 첫 가격(예: '27,065.00', '27065.00-2.14%')을 읽는다. 틱 단위가 아니면 None."""
    if not text:
        return None
    t = text.replace(" ", "").replace("O", "0").replace("o", "0")
    m = _PRICE_RE.search(t)
    if not m:
        return None
    val = float(m.group(1).replace(",", "") + "." + m.group(2))
    if abs(val / TICK - round(val / TICK)) > 1e-9:
        return None
    return val


_INT_RE = re.compile(r"-?\d[\d,]*")


def parse_int(text: str) -> int | None:
    if not text:
        return None
    m = _INT_RE.search(text.replace(" ", "").replace("O", "0").replace("o", "0"))
    if not m:
        return None
    try:
        return int(m.group(0).replace(",", ""))
    except ValueError:
        return None


# ----------------------------------------------------------------------------- 신호
@dataclass(frozen=True)
class Signal:
    signal_id: str
    direction: str          # "LONG" | "SHORT"
    entry_hts: float        # HTS 가격 공간으로 바꾼 진입가
    sl_hts: float           # HTS 가격 공간으로 바꾼 손절가
    rule: str
    created_at: datetime    # 신호 발생 시각(KST)
    updated_at: datetime    # live_position.json 갱신 시각(KST)


def to_hts(price: float, source: str, basis_offset: float) -> float:
    """봇 가격 → HTS 가격. 봇과 같은 규칙: CFD 시세(oanda·capitalcom)일 때만 보정폭을 더한다."""
    off = float(basis_offset) if (source or "oanda") in CFD_SOURCES else 0.0
    return round_tick(float(price) + off)


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=KST)


def parse_live_position(doc: dict) -> Signal | None:
    """logs/live_position.json → 1H 보유 신호. 없거나 형식이 이상하면 None."""
    if not isinstance(doc, dict):
        return None
    pos = doc.get("active_1h")
    if not isinstance(pos, dict):
        return None
    try:
        sid = str(pos["signal_id"])
        direction = str(pos["dir"]).upper()
        if direction not in ("LONG", "SHORT"):
            return None
        basis = float(doc.get("basis_offset", 0.0))
        src = str(pos.get("source", "oanda"))
        entry = to_hts(float(pos["entry"]), src, basis)
        sl = to_hts(float(pos["sl"]), src, basis)
        created = datetime.fromtimestamp(int(float(sid)), KST)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None
    # 손절이 진입가의 반대편이 아니면 데이터 이상으로 본다
    if direction == "LONG" and not sl < entry:
        return None
    if direction == "SHORT" and not sl > entry:
        return None
    upd = _parse_dt(doc.get("updated_at")) or created
    return Signal(sid, direction, entry, sl, str(pos.get("rule", "")), created, upd)


# ----------------------------------------------------------------------------- 설정·상태
@dataclass
class Limits:
    max_signal_age_sec: int = 90          # 신호 발생 후 이 시간이 지나면 건너뜀
    max_price_gap_pts: float = 10.0       # HTS 현재가가 진입가에서 이만큼 벗어나면 건너뜀
    max_position: int = 1                 # 보유 상한(계약)
    max_entries_per_day: int = 2
    max_consecutive_losses: int = 2
    daily_loss_limit_usd: float = 300.0   # HTS '실현손익' 기준(마이크로 1pt = $2)
    active_from: str = "22:00"            # 작동 시간대(KST). 밖이면 기록만
    active_to: str = "02:00"


@dataclass
class DayState:
    day: str = ""
    entries: int = 0
    consecutive_losses: int = 0
    halted_reason: str = ""
    seen_ids: list[str] = field(default_factory=list)


def trading_day(now: datetime) -> str:
    """KST 07:00을 날짜 경계로 쓴다(미국 선물 거래일과 맞춤)."""
    return (now - timedelta(hours=7)).strftime("%Y-%m-%d")


def roll_day(st: DayState, now: datetime) -> DayState:
    d = trading_day(now)
    if st.day != d:
        return DayState(day=d, seen_ids=st.seen_ids[-200:])
    return st


def _hm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


def in_active_window(now: datetime, start: str, end: str) -> bool:
    t = now.astimezone(KST).time()
    a, b = _hm(start), _hm(end)
    return a <= t < b if a <= b else (t >= a or t < b)


# ----------------------------------------------------------------------------- 진입 전 판정
@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str
    halt: bool = False      # True면 도구 전체를 멈춘다(재시작은 수동)


def check_entry(sig: Signal, now: datetime, st: DayState, lim: Limits, *,
                hts_price: float | None, position_qty: int | None,
                realized_usd: float | None, screen_ok: bool, screen_reason: str = "") -> Verdict:
    """새 신호에 대해 '진입 준비를 해도 되는가'. 하나라도 걸리면 거기서 끝."""
    if st.halted_reason:
        return Verdict(False, f"정지 상태: {st.halted_reason}", halt=True)
    if sig.signal_id in st.seen_ids:
        return Verdict(False, "이미 처리한 신호")
    if not screen_ok:
        return Verdict(False, f"화면 불일치: {screen_reason}", halt=True)
    age = (now - sig.created_at).total_seconds()
    if age > lim.max_signal_age_sec:
        return Verdict(False, f"신호 오래됨({age:.0f}초 > {lim.max_signal_age_sec}초)")
    if age < -30:
        return Verdict(False, "신호 시각이 미래(시계 이상)", halt=True)
    if not in_active_window(now, lim.active_from, lim.active_to):
        return Verdict(False, f"작동 시간대 밖({lim.active_from}~{lim.active_to})")
    if position_qty is None:
        return Verdict(False, "보유잔고를 읽지 못함", halt=True)
    if position_qty >= lim.max_position:
        return Verdict(False, f"이미 보유 {position_qty}계약(상한 {lim.max_position})")
    if st.entries >= lim.max_entries_per_day:
        return Verdict(False, f"오늘 진입 {st.entries}회(상한 {lim.max_entries_per_day})")
    if st.consecutive_losses >= lim.max_consecutive_losses:
        return Verdict(False, f"연속 손실 {st.consecutive_losses}회 — 오늘 종료", halt=True)
    if realized_usd is not None and realized_usd <= -abs(lim.daily_loss_limit_usd):
        return Verdict(False, f"일일 손실 한도 도달(실현 {realized_usd:,.2f}$)", halt=True)
    if hts_price is None:
        return Verdict(False, "HTS 현재가를 읽지 못함", halt=True)
    gap = abs(hts_price - sig.entry_hts)
    if gap > lim.max_price_gap_pts:
        return Verdict(False, f"현재가 {hts_price:,.2f}가 진입가 {sig.entry_hts:,.2f}에서 {gap:.2f}pt 벗어남")
    return Verdict(True, "OK")


# ----------------------------------------------------------------------------- 호가창(사다리) 해석
@dataclass(frozen=True)
class Row:
    price: float
    y: int                 # 화면 y(행 가운데)


def validate_ladder(rows: list[Row]) -> tuple[bool, str]:
    """완성된 호가 열(complete_ladder 결과)이 '위→아래로 0.25씩 내려가는' 모양인지."""
    if len(rows) < 5:
        return False, f"호가를 {len(rows)}줄만 읽음(5줄 미만)"
    for a, b in zip(rows, rows[1:]):
        if b.y <= a.y:
            return False, "행 순서가 뒤섞임"
        if abs((a.price - b.price) - TICK) > 1e-9:
            return False, f"호가 간격 이상: {a.price:,.2f} 다음 {b.price:,.2f}"
    return True, "OK"


def complete_ladder(raw: list[Row], y_min: int, y_max: int, *, min_read: int = 3,
                    tol_px: float = 3.0, pitch_range: tuple[float, float] = (8.0, 80.0)
                    ) -> tuple[list[Row], bool, str]:
    """OCR이 일부 줄만 읽어도 된다: 읽힌 줄들이 '가격 ↔ 화면 높이' 한 직선 위에 정확히 놓이는지 확인한 뒤,
    그 직선으로 보이는 범위의 모든 칸(0.25 간격)을 채워 돌려준다.
    읽힌 줄이 min_read 미만이거나, 하나라도 직선에서 tol_px 넘게 벗어나면(오독·호가창 이동) 불일치."""
    pts = sorted({r.price: r for r in raw}.values(), key=lambda r: r.y)
    if len(pts) < min_read:
        return [], False, f"호가 숫자를 {len(pts)}줄만 읽음({min_read}줄 미만)"
    pitches = []
    for a, b in zip(pts, pts[1:]):
        ticks = (a.price - b.price) / TICK
        if ticks <= 0 or abs(ticks - round(ticks)) > 1e-9:
            return [], False, f"호가 순서 이상: {a.price:,.2f} 아래 {b.price:,.2f}"
        pitches.append((b.y - a.y) / ticks)
    pitches.sort()
    pitch = pitches[len(pitches) // 2]
    if not pitch_range[0] <= pitch <= pitch_range[1]:
        return [], False, f"칸 높이 이상({pitch:.1f}px)"
    p0, y0 = pts[0].price, pts[0].y
    for r in pts:
        expect = y0 + (p0 - r.price) / TICK * pitch
        if abs(r.y - expect) > tol_px:
            return [], False, f"{r.price:,.2f} 위치가 {r.y - expect:+.0f}px 어긋남(오독 의심)"
    k_lo = int((y_min - y0) // pitch) - 1
    k_hi = int((y_max - y0) // pitch) + 1
    rows = [Row(round_tick(p0 - k * TICK), int(round(y0 + k * pitch)))
            for k in range(k_lo, k_hi + 1) if y_min + pitch / 2 <= y0 + k * pitch <= y_max - pitch / 2 + 1]
    ok, why = validate_ladder(rows)
    return rows, ok, why


def find_row(rows: list[Row], price: float) -> Row | None:
    p = round_tick(price)
    for r in rows:
        if abs(r.price - p) < 1e-9:
            return r
    return None


def row_at(rows: list[Row], y: int, tol: int = 4) -> Row | None:
    """화면 y(마우스 높이)에 있는 호가 행. 없으면 None."""
    best = min(rows, key=lambda r: abs(r.y - y), default=None)
    return best if best is not None and abs(best.y - y) <= tol else None


def hover_ok(rows: list[Row], target: float, mouse_y: int, tol: int = 4) -> bool:
    """호가고정 OFF라 호가창이 스스로 움직인다 → 마우스 아래 칸이 아직 목표가인지 매번 확인."""
    r = row_at(rows, mouse_y, tol)
    return r is not None and abs(r.price - round_tick(target)) < 1e-9


def wheel_needed(rows: list[Row], price: float) -> int:
    """목표가를 보이게 하려면 휠을 몇 칸·어느 쪽으로? (+: 위로 = 더 높은 가격 쪽, -: 아래로, 0: 이미 보임)
    칸당 몇 틱인지는 모르므로 '1칸씩 움직이고 다시 읽는' 데만 쓴다(부호만 신뢰)."""
    if find_row(rows, price):
        return 0
    top, bottom = rows[0].price, rows[-1].price
    return 1 if price > top else -1 if price < bottom else 0


def order_columns(direction: str) -> dict:
    """신호 방향별로 '진입'과 '손절'에 쓸 사다리 열 이름."""
    if direction == "LONG":
        return {"entry": "buy", "stop": "sell_mit"}
    return {"entry": "sell", "stop": "buy_mit"}


def pts_to_usd_micro(pts: float) -> float:
    return pts * 2.0      # 마이크로 나스닥 1pt = $2


def stop_text(sig: Signal) -> str:
    pts = abs(sig.entry_hts - sig.sl_hts)
    return (f"⚠️ 필요 여유폭: 최소 -{pts:.0f}pt "
            f"(마이크로 1계약 약 ${pts_to_usd_micro(pts):,.0f} · 일반 NQ 1계약이면 약 {int(round(pts * 26800)):,}원)")
