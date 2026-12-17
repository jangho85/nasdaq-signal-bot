"""
나스닥100(NAS100) 실시간 매매신호 봇 (최종 완전체 · Windows / Termux / 텔레그램 전용)
- 추가 설치(pip install) 불필요: 기본 Python 3만 있으면 바로 실행
- 시세: TradingView 무료 0초 실시간 (OANDA:NAS100USD) + Yahoo(백업)
- 전략(50세션 검증): 승률 75.0%, 누적 +718.2pt, Profit Factor 3.61, MDD -121.0pt
  · 마감된 5분봉만 평가(미완성 봉 가짜신호 차단) + 동일 봉 중복 알림 방지 + 재시작 상태 복구
  · 골든타임(23:35~02:30 KST) + 지표발표 돌파(22:45~23:30) + 거래량 1.1배 필터
  · 손절 -25pt / +20pt 본절 이동 / +40pt 이후 -15pt 추적(5pt 단위 알림) / 손절 시 즉시 스위칭
  · 텔레그램 증거금 입력('증거금 40', '500만원') 연동 + 3연패 시 계약 수 절반 자동 방어
"""

import base64
import concurrent.futures
import csv
import http.cookiejar
import json
import math
try:
    import nasdaq_swing_long
except Exception:
    nasdaq_swing_long = None
import os
import queue
import random
import re
import shutil
import subprocess
import socket

# Termux/일부 Wi-Fi에서 IPv6 우선 접속 시 Errno 101(Network is unreachable) 방지: IPv4 강제
_ORIG_GETADDRINFO = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    try:
        res = _ORIG_GETADDRINFO(host, port, socket.AF_INET, type, proto, flags)
        if res:
            return res
    except Exception:
        pass
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo
import ssl
import string
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

# NumPy 가속은 "있으면 쓰고 없으면 순수 파이썬" 원칙 (Termux에 numpy가 없어도 임포트 에러 없음)
try:
    import numpy as np
except Exception:  # pragma: no cover - 태블릿 미설치 환경
    np = None

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ==================== 사용자 설정 (config.json 또는 환경변수) ====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
TRADE_LOG_FILE = os.path.join(BASE_DIR, "trade_log.csv")

def log_trade_event(event: str, direction: str, oanda_price: float, state: dict, sl_oanda: float = 0.0, pnl_pts: float = 0.0, telegram_ok: bool = True, note: str = "") -> None:
    try:
        offset = float(state.get("basis_offset", 0.0))
        hts_p = to_hts(oanda_price, state)
        sl_hts = to_hts(sl_oanda, state) if sl_oanda else ""
        is_new = not os.path.exists(TRADE_LOG_FILE)
        with open(TRADE_LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if is_new:
                writer.writerow(["timestamp_kst", "event", "direction", "oanda_price", "basis_offset", "hts_price", "sl_hts", "pnl_pts", "telegram_ok", "note"])
            writer.writerow([
                datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
                event,
                direction,
                round(float(oanda_price), 2),
                round(offset, 2),
                hts_p,
                sl_hts,
                round(float(pnl_pts), 2) if pnl_pts else 0.0,
                telegram_ok,
                note,
            ])
    except Exception:
        pass

def _load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def _save_config(cfg: dict) -> None:
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_FILE)

_CFG = _load_config()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", _CFG.get("TELEGRAM_BOT_TOKEN") or "")
TELEGRAM_CHAT_ID = str(os.getenv("TELEGRAM_CHAT_ID", _CFG.get("TELEGRAM_CHAT_ID") or "")).strip()
DEFAULT_MARGIN_KRW = int(os.getenv("DEFAULT_MARGIN_KRW") or _CFG.get("DEFAULT_MARGIN_KRW") or 400000)
# 실차트 5,000봉 검증으로 이긴 momentum_short_limit(-3pt)만 기본 ON, 나머지는 OFF
UPG = {"chase_filter": False, "macro_day_skip": False, "momentum_short_limit": True, "time_stop_alert": False, "atr_risk": False}
UPG.update({k: bool(v) for k, v in (_CFG.get("UPGRADES") or {}).items() if k in UPG})


def _cfg_int(key: str, default: int) -> int:
    try:
        v = _CFG.get(key)
        if v is None or v == "":
            v = os.getenv(key)
        return int(float(v)) if v is not None and v != "" else int(default)
    except Exception:
        return int(default)


# 서킷브레이커: 일일·주간 누적 실현손실 기준선(원). config.json 또는 환경변수로 조정
# 일일 한도는 기존 '하루 2패 컷'(-25pt×2 = -134만원)보다 살짝 위에 두어 같은 순간에 경보가 겹치지 않게 한다
DAILY_LOSS_LIMIT_KRW = _cfg_int("DAILY_LOSS_LIMIT_KRW", 1_500_000)
WEEKLY_LOSS_LIMIT_KRW = _cfg_int("WEEKLY_LOSS_LIMIT_KRW", 4_500_000)   # 300만→450만: 단일 최대 손실(-90pt)보다 작아 2~3연패 주에 걸리던 값(15년 -143만·MDD -1,240만 악화 → +2,829만·MDD 1,596만 개선)


def _cfg_bool(key: str, default: bool) -> bool:
    v = _CFG.get(key)
    if v is None or v == "":
        v = os.getenv(key)
    if v is None or v == "":
        return bool(default)
    return str(v).strip().lower() in ("1", "true", "yes", "on", "y")


# 5분봉 단타 메인 알림 스위치 (2026-12-03 '고승률 소수정예 한방형' 개편)
# 기본 OFF = 승률 40%대 5분봉 진입/청산 알림을 보내지 않고 1H·1D·1W 정예 신호만 발송.
# 보유 중인 기존 5분봉 포지션은 청산까지 계속 추적한다. 켜려면 config.json에 "ENABLE_5M_ALERTS": true
ENABLE_5M_ALERTS = _cfg_bool("ENABLE_5M_ALERTS", False)

# 1H 중간 손절선 이동(본절·추적) 알림 스위치 (2026-12-06 재호님 요청)
# 기본 OFF = 본절·추적 알림을 보내지 않는다. 손절선 이동 자체는 봇 내부에서 그대로 추적하고
# 청산 알림은 이 스위치와 무관하게 항상 나간다. 켜려면 config.json에 "ENABLE_1H_SL_MOVE_ALERTS": true
ENABLE_1H_SL_MOVE_ALERTS = _cfg_bool("ENABLE_1H_SL_MOVE_ALERTS", False)

# 나스닥100 단일 종목 집중: 오일(CL) 자동 감시·알림 기본 OFF. 켜려면 config.json에 "ENABLE_CL_BOT": true
ENABLE_CL_BOT = _cfg_bool("ENABLE_CL_BOT", False)

# [가설 H2] 1H 진입 규칙 개별 ON/OFF. 판정 순서는 아래 순서 고정.
# 2026-12-04: daily_sr(과거 일봉 지지·저항 반등/반락)을 기본 4번째 규칙으로 승격.
# 2026-12-05: 상태형 앵커 빗각(K=3,W=48,R=12)을 5번째 규칙으로 반영.
# 2026-12-06 (G1 · 재호님 승인): 6번째로 donchian_55(55봉 신고가/신저가 돌파)를 추가하고
#   ema20_pullback 은 기본 OFF(코드는 config로 되살릴 수 있게 유지).
#   근거: holdout_g1/REPORT.md — 야후 1년 G1 +1억 8,442만 vs 현행 +1억 6,159만(MDD 1.26배),
#   15년 2010~19 +8,372만 · 2020~26 +2억 8,795만, 미래참조 0건.
# config.json의 "H1_RULES"("prevday_break,daily_sr,larry" 등)로 언제든 바꿀 수 있다.
H1_RULE_ORDER = ("prevday_break", "ema20_pullback", "daily_sr", "larry", "bitgak", "donchian_55")


def _cfg_rules(key: str, default: tuple[str, ...], allowed: tuple[str, ...] | None = None) -> frozenset[str]:
    valid = allowed if allowed is not None else default
    raw = _CFG.get(key)
    if raw is None:
        raw = os.getenv(key)
    if raw is None:
        return frozenset(default)
    if isinstance(raw, str):
        items = raw.split(",")
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        return frozenset(default)
    names = [str(x).strip().lower() for x in items if str(x).strip()]
    unknown = [x for x in names if x not in valid]
    if unknown:
        print(f"⚠️ [{key}] 알 수 없는 규칙 이름 무시: {unknown} (가능: {list(valid)})")
    picked = frozenset(x for x in names if x in valid)
    if not picked:
        print(f"⚠️ [{key}] 유효한 규칙이 없어 기본값으로 동작합니다: {list(default)}")
    return picked or frozenset(default)


# G1 기본 규칙(2026-12-06) = prevday_break · daily_sr · larry · bitgak · donchian_55 (ema20_pullback OFF)
H1_DEFAULT_RULES = ("prevday_break", "daily_sr", "larry", "bitgak", "donchian_55")
H1_RULES = _cfg_rules("H1_RULES", H1_DEFAULT_RULES, allowed=H1_RULE_ORDER)

# 1H 보호 수치 — daily_sr (③안 · 2026-12-15): +35pt 본절(진입±5pt) · +90pt부터 고점∓70pt 추적.
# 2026-12-04 이전 = +80pt부터 고점∓35pt, 2026-12-04~12-14 = TR90/40(∓40pt).
# 모의·실전 알림 문구도 이 값을 그대로 쓴다.
H1_BE_TRIGGER_PTS = 35.0   # 본절 이동 발동 수익폭
H1_BE_LOCK_PTS = 5.0       # 본절 손절선 = 진입가 ±5pt
H1_TRAIL_START_PTS = 90.0  # 추적 손절 발동 수익폭
H1_TRAIL_GAP_PTS = 70.0    # 추적 손절 거리 = 고점∓70pt (③안: 40→70)
# 1H 빗각(bitgak) 전용 보호 수치 (2026-12-05 · 백테스트 150,70,50과 같은 값)
#   +50pt 본절(진입±5) · +150pt부터 peak∓70 추적 · 01:00 정리 없이 손절 예약만 걸고 오버나잇 유지
BITGAK_BE_TRIGGER_PTS = 50.0
BITGAK_BE_LOCK_PTS = 5.0
BITGAK_TRAIL_START_PTS = 150.0
BITGAK_TRAIL_GAP_PTS = 70.0
BITGAK_MOVE_HOURS = (23, 0)   # 손절선을 옮길 수 있는 창구 봉(23시봉·00시봉)의 KST 시각
# 1H 추세형 3종(larry·prevday_break·donchian_55) 전용 청산 — G1 → ③안 (2026-12-15 · 재호님 선택)
#   +50pt 본절(진입±20) · +200pt부터 peak∓200 추적 · 손절선은 23·00시 봉에서만 이동 · 01:00 정리 없음(오버나잇)
#   ③안 15년 재생(공식 기준선 재현 확인): 1,730건 · 승률 49.0% · 순수익 +5억 3,282만(현행 +4억 3,413만)
#   · 청산MDD -2,629만(현행과 동일) · 전반 +6,762만 / 후반 +46,520만 · 최근 1년 +1억 6,190만
H1_TREND_RULES = frozenset({"larry", "prevday_break", "donchian_55"})
# 01:00 정리 없이 손절 예약만 걸고 밤새 보유하는 규칙(추세형 3종 + 빗각 + MIT22)
H1_OVERNIGHT_RULES = frozenset(H1_TREND_RULES | {"bitgak", "mit22"})
H1_TREND_BE_TRIGGER_PTS = 50.0
H1_TREND_BE_LOCK_PTS = 20.0       # ③안: 5→20pt (본절에서 20pt 확보)
H1_TREND_TRAIL_START_PTS = 200.0
H1_TREND_TRAIL_GAP_PTS = 200.0    # ③안: 100→200pt (추세를 훨씬 길게 태운다)
H1_TREND_MOVE_HOURS = (23, 0)
# MIT22 (2026-12-10 · 하이브리드 A) — 22시봉 고점 MIT 롱(1D 상승추세) 진입
#   청산: +30pt 본절(진입+10pt) · +150pt부터 peak-70pt 추적 · 손절선은 '매 1H 봉 마감'마다(낮 포함) 이동 · 01:00 정리 없음
#   2026-12-15 ③안(재호님 선택: "승률도 높고 수익도 높아야지") — 추세형·daily_sr 청산만 바꾸고 MIT22 본절은 30pt 그대로 둔다.
#   15년 백테스트(엄격 1계약 · -3pt): 하이브리드 A(mit22+G1) +4억 5,035만 · 승률 49.7% · PF 1.47 · MDD -2,707만
MIT22_BE_TRIGGER_PTS = 30.0
MIT22_BE_LOCK_PTS = 10.0
MIT22_TRAIL_START_PTS = 150.0
MIT22_TRAIL_GAP_PTS = 70.0
MIT22_MOVE_HOURS = None          # None = 1H 봉이 마감될 때마다 이동(밤·낮 전부)
MIT22_PREALERT_HHMM = (2300, 2319)   # 23:00 정각 (22시봉 마감 직후) 예약 알림 · 늦게 떠도 23:19까지는 보낸다
# 1H 손절 하한/상한 — G1 진입 패키지: min(90, max(30, round(ATR14×1.1)))
H1_SL_MIN_PTS = 30.0
H1_SL_MAX_PTS = 90.0
H1_SL_ATR_MULT = 1.1
# donchian_55 = 55봉 신고가/신저가 돌파 (돈치안 채널)
DONCHIAN_N = 55
# 바닥 숏 차단(G1 진입 패키지): 20세션 저가 위 3×ATR14 이내에서 SHORT 금지
BOTTOM_SHORT_SESSIONS = 20
BOTTOM_SHORT_MIN_SESSIONS = 60   # 세션 특징을 쓰려면 직전 60세션 이상 필요(백테스트 run_lib 와 같은 조건)
BOTTOM_SHORT_ATR_MULT = 3.0
# 넓은 꼬리봉 차단 (2026-12-16 · 재호님 승인 · filter_bt_work/RESULT.md 채택안)
#   신호봉(방금 마감된 22시·23시 1H 봉)이 (고가-저가) ≥ 1.5×ATR14 이면서 |종가-시가| ≤ 0.4×(고가-저가) 이면
#   그 봉의 G1 진입만 건너뛴다(변동성은 크게 터졌는데 몸통이 얇다 = 꼬리로 밀린 휩쏘 봉).
#   MIT22(23:00 예약·23:30~00:59 체결)와 보조 2종·손절/익절/본절/추적 청산은 건드리지 않는다.
#   15년 전수검증(③안 기준선 대비): 1,730→1,638건 · 승률 49.0→50.7% · PF 1.57→1.69
#   · 순수익 +5억 3,282만→+5억 7,895만(+4,612만) · 청산MDD -2,629만→-2,141만 · 최장연패 10→9
WIDE_WICK_RANGE_ATR = 1.5     # 차단 최소 봉폭 = ATR14 × 1.5
WIDE_WICK_BODY_RATIO = 0.4    # 차단 최대 몸통 = 봉폭 × 0.4
# 지표 엔진: "auto"(NumPy 있으면 가속) / "python"(순수 파이썬 강제 — 비교·장애 대비용)
INDICATOR_ENGINE = str(_CFG.get("INDICATOR_ENGINE") or os.getenv("INDICATOR_ENGINE") or "auto").strip().lower()
# ==============================================================================

KST = timezone(timedelta(hours=9))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:
    ET = timezone(timedelta(hours=-5))
TV_SYMBOL = "OANDA:NAS100USD"
USD_KRW = 1340
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state.json")

SL_POINTS = 25.0
BREAKEVEN_TRIGGER_PTS = 20.0
BREAKEVEN_LOCK_PTS = 2.0
TRAIL_START_PTS = 50.0
TRAIL_OFFSET_PTS = 20.0
TRAIL_NOTIFY_STEP = 5.0  # 트레일링 손절선이 최소 5pt 이상 변할 때만 텔레그램 알림
STALE_BAR_SEC = 420      # 마지막 봉 개시 후 7분(5분봉+2분) 초과 시 피드 정지로 보고 신호 보류
VOLUME_MULT = 1.1
MAX_TRADES_PER_DAY = 3
ALLOW_INSTANT_SWITCH = False
CHECK_INTERVAL_SEC = 30
# 터미널 '대기 중' 로그 간격 (2026-12-16 · 재호님 요청) — 30초 폴링(시세·신호 판정)은 그대로 두고
# 이 출력만 5분에 1회 또는 상태(글로벌 흐름·보유·잠금)가 바뀔 때만 찍는다.
IDLE_LOG_INTERVAL_SEC = 300

US_MARKET_HOLIDAYS = {"2026-12-25", "2027-01-01", "2027-01-18", "2027-02-15",
                      "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"}  # NYSE 기준 — CME 단축/정상 여부는 직접 확인

MACRO_EVENTS_ET = {
    "2026-12-04": {"name": "미국 비농업 고용지표(NFP)", "type": "DATA_0830"},
    "2026-12-09": {"name": "FOMC 금리결정(14:00 ET)", "type": "FOMC_1400"},
    "2026-12-10": {"name": "미국 CPI", "type": "DATA_0830"},
    "2026-12-15": {"name": "미국 생산자물가지수(PPI)", "type": "DATA_0830"},
}


def _nth_sunday(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))


def us_dst_on_date(d: date) -> bool:
    return _nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1)


def to_et(dt: datetime) -> datetime:
    utc = dt.astimezone(timezone.utc)
    et = utc - timedelta(hours=5)
    if us_dst_on_date(et.date()):
        et = utc - timedelta(hours=4)
    return et.replace(tzinfo=None)


def et_to_kst(d: date, hh: int, mm: int) -> datetime:
    off = 4 if us_dst_on_date(d) else 5
    naive_utc = datetime(d.year, d.month, d.day, hh, mm) + timedelta(hours=off)
    return naive_utc.replace(tzinfo=timezone.utc).astimezone(KST)


def round_tick(price: float, tick: float = 0.25) -> float:
    return round(round(price / tick) * tick, 2)


# NQ·CL 중 한쪽이 PENDING/OPEN이면 다른 쪽 신규 진입 보류 (1계약·수동 주문 여력 보호). 끄려면 False.
EXCLUSIVE_NQ_CL = False


def _cl_active() -> bool:
    if not ENABLE_CL_BOT or not EXCLUSIVE_NQ_CL:
        return False
    try:
        import cl_signal_bot
        return bool(cl_signal_bot.has_active_pos())
    except Exception:
        return False


def _pullback_pts(sig: dict) -> float:
    """진입 지정가 눌림폭. 모멘텀형(돌파·장악·반전·FVG)만 짧게 (UPG momentum_short_limit)."""
    if UPG["momentum_short_limit"]:
        txt = f"{sig.get('strategy', '')} {sig.get('regime', '')}"
        if any(k in txt for k in ("ORB", "돌파", "이탈", "장악", "반전", "FVG")):
            return 3.0
    return 10.0


def entry_confirm_markup(kind: str, signal_id: str = "") -> dict:
    suffix = f"{kind}:{signal_id}" if signal_id else kind
    return {
        "inline_keyboard": [[
            {"text": "✅ Yes (진입했어요)", "callback_data": f"entry_yes:{suffix}"},
            {"text": "❌ No (패스)", "callback_data": f"entry_no:{suffix}"},
        ]]
    }


def _answer_callback(cb_id: str, text: str = "") -> None:
    token = TELEGRAM_BOT_TOKEN.strip()
    if not token or not cb_id:
        return
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/answerCallbackQuery",
            data=json.dumps({"callback_query_id": cb_id, "text": text}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass


def _clear_inline_buttons(chat_id: str, message_id: int) -> None:
    token = TELEGRAM_BOT_TOKEN.strip()
    if not token or not chat_id or not message_id:
        return
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/editMessageReplyMarkup",
            data=json.dumps({"chat_id": chat_id, "message_id": message_id, "reply_markup": {"inline_keyboard": []}}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass


def send_telegram(message: str, reply_markup: dict | None = None) -> bool:
    token = TELEGRAM_BOT_TOKEN.strip()
    chat_id = TELEGRAM_CHAT_ID.strip()
    if not token or not chat_id:
        print("[텔레그램 미설정] 콘솔에만 표시합니다.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = {"chat_id": chat_id, "text": message}
    if reply_markup is not None:
        body["reply_markup"] = reply_markup
    payload = json.dumps(body).encode("utf-8")
    for attempt in range(3):
        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    return True
        except Exception as exc:
            print(f"[텔레그램 전송 오류 {attempt + 1}/3] {exc}")
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    return False


def send_telegram_photo(photo_path: str, caption: str = "") -> bool:
    token = TELEGRAM_BOT_TOKEN.strip()
    chat_id = TELEGRAM_CHAT_ID.strip()
    if not token or not chat_id or not os.path.exists(photo_path):
        return False
    boundary = f"----PickleChartBoundary{int(time.time() * 1000)}"
    with open(photo_path, "rb") as f:
        img_bytes = f.read()
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode("utf-8"),
    ]
    if caption:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"nq_chart.png\"\r\nContent-Type: image/png\r\n\r\n".encode("utf-8")
        + img_bytes
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    body = b"".join(parts)
    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    # 일시적 네트워크 오류([Errno 104] Connection reset by peer, timeout 등)로 차트가 유실되지 않도록
    # 최대 3회 시도한다. 시도마다 Request 객체를 새로 만든다(1초, 2초 간격).
    last_exc: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(body))},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status == 200:
                    return True
        except Exception as exc:
            last_exc = exc
        if attempt < 2:
            time.sleep(1.0 * (attempt + 1))
    print(f"[텔레그램 차트 전송 오류] 3회 시도 실패: {last_exc}")
    return False


# ==================== 백그라운드 워커 (텔레그램 파일·차트 전송) ====================
# 실시간 감시 루프가 파일 업로드/차트 렌더링을 기다리지 않도록 queue.Queue 로 넘긴다.
_BG_QUEUE: "queue.Queue" = queue.Queue(maxsize=80)
_BG_STARTED = False
_BG_LOCK = threading.Lock()


def _bg_worker_loop() -> None:
    while True:
        fn, args, kwargs = _BG_QUEUE.get()
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            print(f"[백그라운드 작업 오류] {exc}")
        finally:
            _BG_QUEUE.task_done()


def start_bg_worker() -> None:
    global _BG_STARTED
    with _BG_LOCK:
        if _BG_STARTED:
            return
        threading.Thread(target=_bg_worker_loop, name="bg-worker", daemon=True).start()
        _BG_STARTED = True


def enqueue_bg(fn, *args, **kwargs) -> bool:
    """백그라운드 작업 추가. 큐가 가득 차면 감시 루프를 막지 않기 위해 건더뛴다."""
    start_bg_worker()
    try:
        _BG_QUEUE.put_nowait((fn, args, kwargs))
        return True
    except Exception:
        print("[백그라운드 큐 포화] 작업 생략")
        return False


def _chart_job(timeframe: str, title: str, count: int, entry: float, sl: float, caption: str, offset: float, notify_fail: bool = False) -> None:
    """차트 생성 + 텔레그램 사진 전송 (백그라운드 워커 전용)."""
    try:
        import chart_renderer
        bars, _used = _tv_fetch_timed(timeframe, count, TV_SYMBOL)
        if not bars or len(bars) < 30:
            print("[차트] 시세 부족으로 생략")
            if notify_fail:
                send_telegram("⚠️ 차트 데이터를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")
            return
        compute_indicators(bars)
        out_png = os.path.join(BASE_DIR, "logs", f"nq_chart_{timeframe}m.png")
        active = {"entry": float(entry), "sl": float(sl)} if entry else None
        chart_renderer.render_nq_chart_png(
            bars, offset=float(offset), active_signal=active, out_path=out_png,
            title=title, detect_signals=(timeframe == "5"),
        )
        if not caption:
            cur = float(bars[-1]["close"]) + float(offset)
            caption = f"📊 {title} 실시간 차트 ({cur:,.2f} · {bars[-1]['dt'].strftime('%H:%M')} 현재봉)"
        if not send_telegram_photo(out_png, caption=caption):
            print("[차트] 사진 전송 실패")
            if notify_fail:
                send_telegram("⚠️ 차트 이미지 전송에 실패했어요.")
    except Exception as exc:
        print(f"[차트] 생성/전송 오류: {exc}")
        if notify_fail:
            send_telegram(f"⚠️ 차트 생성 오류: {exc}")


def queue_entry_chart(raw_dir: str, entry: float, sl: float, offset: float, timeframe: str = "5") -> None:
    """진입 신호 차트를 백그라운드로 함게 보낸다(실패해도 텍스트 신호는 그대로)."""
    try:
        side = "롱" if raw_dir == "LONG" else "숏"
        step = "5분봉" if timeframe == "5" else "1시간봉"
        title = "NQ 5M" if timeframe == "5" else "NQ 1H"
        cap = (f"📊 {step} 진입 신호 차트 · {side} · 진입 {float(entry) + float(offset):,.2f} "
               f"· 손절 {float(sl) + float(offset):,.2f}")
        enqueue_bg(_chart_job, timeframe, title, 120 if timeframe == "5" else 150,
                   float(entry), float(sl), cap, float(offset))
    except Exception as exc:
        print(f"[차트 예약 오류] {exc}")


def _log_sync_job(caption: str, upload_github: bool) -> None:
    """06:05 매매로그 전송(최대 3회 시도) + GitHub 업로드 — 백그라운드 전용."""
    ok, msg = False, ""
    for attempt in range(3):
        ok, msg = send_trade_log_telegram(caption)
        if ok:
            break
        time.sleep(3.0 * (attempt + 1))
    if not ok:
        send_telegram(msg)
    if upload_github:
        try:
            ok_g, msg_g = upload_trade_log_github()
            if not ok_g:
                send_telegram(msg_g)
        except Exception as exc:
            print(f"[로그 업로드 오류] {exc}")


def load_bot_state() -> dict:
    defaults = {
        "margin_krw": DEFAULT_MARGIN_KRW,
        "consec_losses": 0,
        "last_update_id": 0,
        "active_signal": None,
        "active_1h_signal": None,
        "basis_offset": 43.5,
        "manual_offset": False,
        "price_source": "oanda",
        "pending_tg_queue": [],
        "trades_today": 0,
        "daily_losses": 0,
        "kill_switch_notified": False,
        "swing_notified_date": "",
        "rollover_notified_date": "",
        "last_1h_trade_date": "",
        "last_1h_bar": "",
        # AI 마을 1일 차 신규 상태 키(밤 손절선·낮장 결과·묵은 신호 알림)
        "last_1h_stop_sent": None,
        "last_1h_stale_bar": "",
        "low_watch": None,
        "last_1h_at01_close_date": "",
        "last_1h_missed_at01_warn_date": "",
        # MIT22 (하이브리드 A) — 23:00 예약 알림 · 23:30~00:59 돌파 체결
        "mit22_target": None,
        "last_mit22_date": "",
        "trade_date": (datetime.now(KST) - timedelta(hours=6)).date().isoformat(),
        "last_signal_bar": "",
    }
    try:
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                defaults.update(saved)
    except Exception as exc:
        print(f"[상태 파일 읽기 오류] {exc}")
    for _k in ("active_signal", "active_1h_signal"):
        _v = defaults.get(_k)
        if not isinstance(_v, dict) or not {"dir", "entry", "sl", "peak"}.issubset(_v.keys()):
            defaults[_k] = None
    return defaults


def send_reliable(message: str, state: dict, reply_markup: dict | None = None) -> bool:
    ok = send_telegram(message, reply_markup=reply_markup)
    if not ok:
        q = list(state.get("pending_tg_queue", []))
        ts = datetime.now(KST).strftime("%H:%M:%S")
        q.append(f"[{ts} 지연] {message}")
        state["pending_tg_queue"] = q[-10:]
        save_bot_state(state)
    return ok


def flush_tg_queue(state: dict) -> None:
    q = state.get("pending_tg_queue", [])
    if not q:
        return
    remaining = []
    for idx, msg in enumerate(q):
        if not send_telegram(f"[재전송] {msg}"):
            remaining = q[idx:]
            break
    if len(remaining) != len(q):
        state["pending_tg_queue"] = remaining
        save_bot_state(state)


def _pos_sync_digest(pos: dict | None) -> dict | None:
    if not isinstance(pos, dict):
        return None
    return {k: v for k, v in pos.items() if k not in ("peak", "last_notified_sl")}


_LAST_SYNCED_POS_SIG = json.dumps({"active_5m": None, "active_1h": None}, sort_keys=True)
_STATE_LOCK = threading.Lock()   # 메인/백그라운드 스레드의 상태파일 동시 쓰기 방지

def save_bot_state(state: dict) -> None:
    global _LAST_SYNCED_POS_SIG
    try:
        tmp = STATE_FILE + ".tmp"
        with _STATE_LOCK:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            os.replace(tmp, STATE_FILE)
        pos_snap = {
            "active_5m": _pos_sync_digest(state.get("active_signal")),
            "active_1h": _pos_sync_digest(state.get("active_1h_signal")),
        }
        sig_str = json.dumps(pos_snap, sort_keys=True, ensure_ascii=False)
        if sig_str != _LAST_SYNCED_POS_SIG:
            _LAST_SYNCED_POS_SIG = sig_str
            sync_live_position_async({
                "active_5m": state.get("active_signal"),
                "active_1h": state.get("active_1h_signal"),
                "basis_offset": state.get("basis_offset", 43.5),
            })
    except Exception as exc:
        print(f"[상태 파일 저장 오류] {exc}")


def calc_position_plan(margin_krw: int, consec_losses: int = 0) -> dict:
    # 재호님 고정 원칙: 일반 NQ 1계약 고정 (다계약·물타기 절대 금지)
    product = "NQ (일반 나스닥)"
    pt_value_krw = 20 * USD_KRW

    qty = 1
    reduced = False
    risk_per_trade = int(SL_POINTS * pt_value_krw * qty)
    risk_pct = (risk_per_trade / max(1, margin_krw)) * 100.0

    mode_code = "STANDARD"
    mode_name = "⚡ 일반 NQ 1계약 고정 (거래량 1.3배 · 스위칭 OFF)"
    vol_mult = 1.3
    allow_switch = False
    partial_tp = False

    return {
        "product": product,
        "qty": qty,
        "reduced": reduced,
        "risk_krw": risk_per_trade,
        "risk_pct": risk_pct,
        "mode_code": mode_code,
        "mode_name": mode_name,
        "vol_mult": vol_mult,
        "allow_switch": allow_switch,
        "partial_tp": partial_tp,
    }


def _parse_margin_krw(text: str) -> int | None:
    cleaned = text.replace(",", "").replace(" ", "")
    m = re.search(r"(\d+(?:\.\d+)?)(억|만원|만|원)?", cleaned)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2) or ""
    if unit == "억":
        return int(num * 100000000)
    if unit in ("만원", "만"):
        return int(num * 10000)
    if unit == "원":
        return int(num)
    if num < 100000:
        return int(num * 10000)
    return int(num)


# ============ 텔레그램 수신: 전용 스레드 + 큐 (2026-12-06 · 정각 지연 제거) ============
# 기존에는 메인 루프가 2초마다 getUpdates(timeout=1, HTTP timeout=5s)를 동기 호출해
# 시세·시그널 루프가 매번 1~5초씩 멈췄다(23:30·00:00 정각 판정이 그만큼 늦어짐).
# 이제 getUpdates 네트워크 대기만 데몬 스레드가 전담하고, 수신한 update 는 queue.Queue 에
# 쌓아 메인 루프가 get_nowait() 로 0ms 만에 꺼내 처리한다.
# ★ state 읽기/쓰기는 지금처럼 메인 루프에서만 한다 — 수신 스레드는 state 를 건드리지 않는다.
_TG_UPDATE_QUEUE: "queue.Queue" = queue.Queue(maxsize=200)
_TG_NEXT_OFFSET = 0              # 수신 스레드만 만지는 다음 getUpdates offset
_TG_POLL_THREAD: "threading.Thread | None" = None
_TG_POLL_STARTED = False         # 한 번이라도 시작했는지(스레드가 죽었을 때만 메인 루프가 재시작)
_TG_POLL_LOCK = threading.Lock()
_TG_STOP = threading.Event()     # 테스트·정상 종료용 정지 신호
_TG_ABORT_REQUESTED = False      # 5회 연속 수신 실패 → 메인 루프가 자가 재시작 판단(기존 동작)
TG_POLL_GAP_SEC = 2.0            # getUpdates 호출 간격(기존 2초 주기 유지)
TG_POLL_TIMEOUT_SEC = 1          # 텔레그램 long-poll 대기(서버 측)
TG_POLL_HTTP_TIMEOUT = 5
_POLL_NET_ERR_COUNT = 0


def _tg_fetch_updates() -> list | None:
    """getUpdates 1회 (수신 스레드 전용). 성공 시 update 목록, 실패 시 None."""
    global _TG_NEXT_OFFSET, _POLL_NET_ERR_COUNT, _TG_ABORT_REQUESTED
    token = TELEGRAM_BOT_TOKEN.strip()
    if not token:
        return None
    url = f"https://api.telegram.org/bot{token}/getUpdates?offset={_TG_NEXT_OFFSET}&timeout={TG_POLL_TIMEOUT_SEC}"
    try:
        req = urllib.request.Request(url, headers={"Connection": "close", "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=TG_POLL_HTTP_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        err_s = str(exc)
        _ignore_net = ("timed out", "104", "Connection reset", "EOF", "RemoteDisconnected", "Broken pipe")
        if not any(k in err_s for k in _ignore_net):
            print(f"[명령 수신 오류] {exc}")
        _POLL_NET_ERR_COUNT += 1
        if _POLL_NET_ERR_COUNT >= 5:
            _TG_ABORT_REQUESTED = True   # 재시작 여부는 포지션 상태를 아는 메인 루프가 정한다
        return None
    _POLL_NET_ERR_COUNT = 0
    return data.get("result", []) or []


def _tg_poll_loop() -> None:
    """getUpdates 네트워크 대기 전담 데몬 스레드 — 수신분은 큐에 넣고 다음 대기로.

    큐에 넣은 뒤에만 offset 을 올린다(큐가 가득 차면 offset 을 그대로 두고 다음 주기에 다시 받는다).
    state 는 읽지도 쓰지도 않는다.
    """
    global _TG_NEXT_OFFSET
    while not _TG_STOP.is_set():
        t0 = time.time()
        try:
            updates = _tg_fetch_updates()
            if updates:
                for upd in updates:
                    try:
                        _TG_UPDATE_QUEUE.put_nowait(upd)
                    except queue.Full:
                        break
                    _TG_NEXT_OFFSET = max(_TG_NEXT_OFFSET, int(upd.get("update_id", 0) or 0) + 1)
        except Exception as exc:
            print(f"[텔레그램 수신 스레드 오류] {exc}")
        gap = TG_POLL_GAP_SEC - (time.time() - t0)
        _TG_STOP.wait(gap if gap > 0 else 0.05)


def start_telegram_poller(state: dict) -> bool:
    """텔레그램 수신 스레드 시작 (이미 살아 있으면 아무 것도 하지 않는다).

    시작 offset 은 state['last_update_id'] 다음부터 — 재시작해도 이미 처리한 명령을 다시 받지 않는다.
    state 는 여기(메인 스레드)서 한 번만 읽는다.
    """
    global _TG_POLL_THREAD, _TG_NEXT_OFFSET, _TG_POLL_STARTED
    if not TELEGRAM_BOT_TOKEN.strip() or not TELEGRAM_CHAT_ID.strip():
        return False
    with _TG_POLL_LOCK:
        if _TG_POLL_THREAD is not None and _TG_POLL_THREAD.is_alive():
            return False
        _TG_NEXT_OFFSET = max(_TG_NEXT_OFFSET, int(state.get("last_update_id", 0) or 0) + 1)
        _TG_STOP.clear()
        _TG_POLL_THREAD = threading.Thread(target=_tg_poll_loop, name="tg-poller", daemon=True)
        _TG_POLL_THREAD.start()
        _TG_POLL_STARTED = True
    return True


def stop_telegram_poller(timeout: float = 1.0) -> None:
    """수신 스레드 정지(테스트용) — 정지 신호만 세우고 짧게 기다린다."""
    global _TG_POLL_THREAD, _TG_POLL_STARTED
    _TG_STOP.set()
    th = _TG_POLL_THREAD
    if th is not None and th.is_alive():
        th.join(timeout=timeout)
    _TG_POLL_THREAD = None
    _TG_POLL_STARTED = False


def _drain_telegram_updates(max_items: int = 50) -> list:
    """큐에 쌓인 update 를 블로킹 없이 꺼낸다(메인 루프)."""
    out = []
    for _ in range(max_items):
        try:
            out.append(_TG_UPDATE_QUEUE.get_nowait())
        except queue.Empty:
            break
    return out


def _handle_tg_net_abort(state: dict) -> None:
    """5회 연속 수신 실패 → 기존과 같은 자가 재시작 판단(포지션 보유 중이면 보류)."""
    global _TG_ABORT_REQUESTED, _POLL_NET_ERR_COUNT
    if not _TG_ABORT_REQUESTED:
        return
    _TG_ABORT_REQUESTED = False
    if state.get("active_signal") or state.get("active_1h_signal"):
        print("⚠️ [포지션 감시 우선] 텔레그램 네트워크 오류 5회 누적되었으나 포지션 보유 중이므로 재시작을 보류합니다.")
        _POLL_NET_ERR_COUNT = 0   # 같은 경고를 매 주기 반복하지 않는다
    else:
        print("♻️ [자가 복구] 네트워크 오류 5회 연속 발생 -> 5초 후 자동 재시작합니다.")
        sys.exit(1)


def poll_telegram_commands(state: dict, cached_bias: tuple) -> None:
    """큐에 쌓인 텔레그램 update 처리 — 네트워크 대기 0ms(수신은 _tg_poll_loop 담당).

    state 갱신은 이 함수(메인 루프)에서만 한다 → 레이스 컨디션 원천 차단.
    """
    global _POLL_NET_ERR_COUNT
    token = TELEGRAM_BOT_TOKEN.strip()
    chat_id = TELEGRAM_CHAT_ID.strip()
    if not token or not chat_id:
        return
    updates = _drain_telegram_updates()
    _handle_tg_net_abort(state)
    if _TG_POLL_STARTED and (_TG_POLL_THREAD is None or not _TG_POLL_THREAD.is_alive()):
        start_telegram_poller(state)   # 스레드가 죽었을 때만 메인 루프가 스스로 복구
    if not updates:
        return
    try:
        for upd in updates:
            state["last_update_id"] = max(state.get("last_update_id", 0), upd.get("update_id", 0))
            cb = upd.get("callback_query")
            if cb:
                cb_msg = cb.get("message") or {}
                if str(cb_msg.get("chat", {}).get("id", "")) == chat_id:
                    cb_data = cb.get("data", "")
                    cb_id = cb.get("id", "")
                    mid = int(cb_msg.get("message_id", 0) or 0)
                    if cb_data.startswith("entry_yes:5m"):
                        parts_cb = cb_data.split(":")
                        btn_sid = parts_cb[2] if len(parts_cb) >= 3 else ""
                        act_5m = state.get("active_signal")
                        if not act_5m or (btn_sid and act_5m.get("signal_id") != btn_sid):
                            _answer_callback(cb_id, "이미 종료되거나 만료된 신호입니다.")
                            _clear_inline_buttons(chat_id, mid)
                        else:
                            _answer_callback(cb_id, "진입 확인됨!")
                            _clear_inline_buttons(chat_id, mid)
                            send_telegram("✅ [5분봉 단타 진입 확인] 본절·트레일링까지 끝까지 실시간 추적할게요!")
                    elif cb_data.startswith("entry_no:5m"):
                        parts_cb = cb_data.split(":")
                        btn_sid = parts_cb[2] if len(parts_cb) >= 3 else ""
                        act_5m = state.get("active_signal")
                        if not act_5m or (btn_sid and act_5m.get("signal_id") != btn_sid):
                            _answer_callback(cb_id, "이미 만료된 옛날 신호라 현재 포지션은 유지합니다.")
                            _clear_inline_buttons(chat_id, mid)
                        elif act_5m.get("status", "PENDING") != "PENDING":
                            _answer_callback(cb_id, "이미 체결(OPEN)된 포지션이라 패스할 수 없습니다.")
                            _clear_inline_buttons(chat_id, mid)
                        else:
                            state["active_signal"] = None
                            state["trades_today"] = max(0, int(state.get("trades_today", 1)) - 1)
                            _answer_callback(cb_id, "패스 처리됨! (금일 횟수 복원)")
                            _clear_inline_buttons(chat_id, mid)
                            send_telegram("❌ [5분봉 패스 처리] 포지션 잠금을 풀고 금일 진입 횟수를 복원했어요. 다음 새 신호를 기다립니다.")
                    elif cb_data.startswith("entry_yes:1h"):
                        parts_cb = cb_data.split(":")
                        btn_sid = parts_cb[2] if len(parts_cb) >= 3 else ""
                        act_1h = state.get("active_1h_signal")
                        if not act_1h or (btn_sid and act_1h.get("signal_id") != btn_sid):
                            _answer_callback(cb_id, "이미 종료되거나 만료된 1시간봉 신호입니다.")
                            _clear_inline_buttons(chat_id, mid)
                        else:
                            _answer_callback(cb_id, "1시간봉 진입 확인됨!")
                            _clear_inline_buttons(chat_id, mid)
                            send_telegram("✅ [1시간봉 진입 확인] 본절·트레일링까지 끝까지 실시간 추적할게요!")
                    elif cb_data.startswith("entry_no:1h"):
                        parts_cb = cb_data.split(":")
                        btn_sid = parts_cb[2] if len(parts_cb) >= 3 else ""
                        act_1h = state.get("active_1h_signal")
                        if not act_1h or (btn_sid and act_1h.get("signal_id") != btn_sid):
                            _answer_callback(cb_id, "이미 만료된 옛날 1시간봉 신호라 현재 포지션은 유지합니다.")
                            _clear_inline_buttons(chat_id, mid)
                        else:
                            state["active_1h_signal"] = None
                            state["last_1h_trade_date"] = ""
                            _answer_callback(cb_id, "1시간봉 패스 처리됨!")
                            _clear_inline_buttons(chat_id, mid)
                            send_telegram("❌ [1시간봉 패스 처리] 포지션 잠금을 풀었어요. 5분봉·1시간봉 다음 신호를 정상 수신합니다.")
                    elif cb_data == "entry_yes:test":
                        _answer_callback(cb_id, "테스트 Yes 눌림!")
                        _clear_inline_buttons(chat_id, mid)
                        send_telegram("✅ [버튼 테스트 성공] Yes 버튼이 정상 작동해요! (실제 포지션엔 영향 없음)")
                    elif cb_data == "entry_no:test":
                        _answer_callback(cb_id, "테스트 No 눌림!")
                        _clear_inline_buttons(chat_id, mid)
                        send_telegram("❌ [버튼 테스트 성공] No 패스 버튼이 정상 작동해요! (실제 포지션엔 영향 없음)")
                continue
            msg = upd.get("message") or {}
            if str(msg.get("chat", {}).get("id", "")) != chat_id:
                continue
            text = (msg.get("text") or "").strip()
            if not text:
                continue
            if text in ("/테스트", "테스트", "/test"):
                send_telegram(
                    "🧪 [신호 · Yes/No 버튼 테스트]\n"
                    "• 테스트용 샘플 신호입니다 (실전 포지션 무관)\n"
                    "• 권장 수량: NQ (일반 나스닥) 1계약 고정\n"
                    "━━━━━━━━━━━━━━\n"
                    "❓ 진입하셨나요?",
                    reply_markup=entry_confirm_markup("test"),
                )
                continue
            if text in ("/도움", "도움", "도움말", "명령어", "/help", "/start"):
                send_telegram(
                    "📘 [나스닥100 봇 간편 사용설명서]\n"
                    "━━━━━━━━━━━━━━\n"
                    "⚡ 자주 쓰는 핵심 명령 (터치 시 바로 실행)\n"
                    "• /차트 : 5분봉 차트 + 진입 화살표(시간 표시) 이미지\n"
                    "• /상태 : 현재 포지션·실시간 시세·오프셋·시세 지연(ms) 확인\n"
                    "• /오일 : WTI 시세·오프셋·보유/대기·EIA 회피 여부\n"
                    "• /결산 : 오늘·이번 주 실전/모의 원화 손익·승률\n"
                    "• /잠금해제 : 일일·주간 손실한도 잠금 해제\n"
                    "• /업데이트 : 깃허브 최신 버전 즉시 동기화\n"
                    "• /로그동기화 : 오늘 매매일지(trade_log.csv) 파일 받기\n"
                    "• /테스트 : 가상 신호 및 Yes/No 버튼 테스트\n\n"
                    "⚙️ 간편 설정 (채팅창에 그대로 입력)\n"
                    "• 오프셋 43.5 : HTS 가격 차이 보정 (숫자만 변경 가능)\n"
                    "• /jev API키 : Jev AI 실시간 진입 확률 연동 (해제: /jev 해제)\n\n"
                    "🎯 매매 원칙 요약\n"
                    "• 시간: 평일 밤 23:35 ~ 01:00 KST (장외는 💎특급만 정각 알림)\n"
                    "• 1H 진입: 23:30 ~ 00:59 (01:00부터 신규 진입 없음 · 미보호 1H 포지션은 01:00 정리 알림)\n"
                    "• 수량: NQ 1계약 고정\n"
                    "• 손절: 🛡️ 안정 -25pt / 🔥 공격 -40pt\n"
                    "• 익절: 🎯 짧게 +30pt / 🚀 길게 +70~100pt\n"
                    "• 보호: +20pt 시 본절 이동 / +40pt부터 -15pt 추적청산\n"
                    "━━━━━━━━━━━━━━\n"
                    "💡 팁: 채팅 입력창 왼쪽 아래 [/] 버튼을 누르면 모든 명령어가 메뉴로 뜹니다!"
                )
            elif text in ("/차트", "차트", "/chart"):
                _act = state.get("active_signal") or {}
                enqueue_bg(
                    _chart_job, "5", "NQ 5M", 120,
                    float(_act.get("entry") or 0.0), float(_act.get("sl") or 0.0),
                    "", float(state.get("basis_offset", 43.5)), True,
                )
            elif text in ("/모의", "모의", "모의투자", "/paper"):
                try:
                    req_p = urllib.request.Request(
                        f"https://raw.githubusercontent.com/jangho85/nasdaq-signal-bot/paper-data/paper_summary.json?t={int(time.time())}",
                        headers={"User-Agent": "Mozilla/5.0"},
                    )
                    with urllib.request.urlopen(req_p, timeout=10) as rp:
                        ps = json.loads(rp.read().decode("utf-8"))
                    t_cnt = ps.get("total_trades", 0)
                    w_cnt = ps.get("wins", 0)
                    l_cnt = ps.get("losses", 0)
                    wr = (w_cnt / t_cnt * 100) if t_cnt else 0.0
                    lines_p = [
                        f"🧪 [모의투자 현황 · NQ 1계약]",
                        f"📊 누적: {t_cnt}전 {w_cnt}승 {l_cnt}패 ({wr:.1f}%)",
                        f"💰 총 손익: {ps.get('total_pt', 0):+.2f}pt ({ps.get('total_krw', 0):+,d}원)",
                    ]
                    p5 = ps.get("pos_5m")
                    p1h = ps.get("pos_1h")
                    if p5:
                        lines_p.append(f"• 5m 보유: {p5.get('style')} {p5.get('dir')} ({p5.get('ep')} / 손절 {p5.get('sl')})")
                    else:
                        lines_p.append("• 5m 보유: 없음")
                    if p1h:
                        lines_p.append(f"• 1H 보유: {p1h.get('style')} {p1h.get('dir')} ({p1h.get('ep')} / 손절 {p1h.get('sl')})")
                    rec = ps.get("recent", [])
                    if rec:
                        lines_p.append("\n🕒 최근 청산:")
                        for r in rec[:5]:
                            lines_p.append(f"• {r.get('closed_at', '')[5:16]} {r.get('style')} {r.get('dir')} {int(float(r.get('pnl_krw', 0))):+,d}원")
                    send_telegram("\n".join(lines_p))
                except Exception as exc_p:
                    send_telegram(f"⚠️ 모의투자 조회 실패: {exc_p}")
            elif text in ("/업데이트", "업데이트", "/update"):
                check_and_auto_update(force=True, active_signal=None)
            elif text in ("/로그동기화", "로그동기화", "/sync"):
                send_telegram("📄 매매일지를 백그라운드에서 전송합니다…")
                enqueue_bg(_log_sync_job, "📄 오늘 매매 로그 (trade_log.csv)", bool(_CFG.get("GITHUB_TOKEN")))
            elif text.startswith(("/깃허브토큰", "깃허브토큰")):
                parts = text.split(maxsplit=1)
                if len(parts) >= 2 and parts[1].strip() in ("해제", "끄기", "off", "OFF"):
                    _CFG["GITHUB_TOKEN"] = ""
                    _save_config(_CFG)
                    send_telegram("🔌 GitHub 로그 자동 업로드를 해제했습니다.")
                elif len(parts) >= 2 and parts[1].strip():
                    _CFG["GITHUB_TOKEN"] = parts[1].strip()
                    _save_config(_CFG)
                    ok_g, msg_g = upload_trade_log_github()
                    send_telegram(f"🔑 GitHub 토큰 저장 완료!\n{msg_g}\n(이제 매일 06:05 자동으로 올라갑니다!)")
                else:
                    send_telegram("❓ 사용법: `/깃허브토큰 발급받은토큰` (해제: `/깃허브토큰 해제`)")
            elif text in ("/백업", "백업", "/backup"):
                files = sorted(os.listdir(BACKUP_DIR), reverse=True) if os.path.isdir(BACKUP_DIR) else []
                if not files:
                    send_telegram("💾 아직 저장된 백업 파일이 없습니다.")
                else:
                    lst = "\n".join(f"• {fn}" for fn in files[:10])
                    send_telegram(f"💾 백업 파일 목록 (최근 10개)\n{lst}\n\n되돌리려면 태블릿에서 bash rollback.sh 를 실행하세요.")
            elif text.startswith(("/jev", "/JEV", "jev")):
                parts = text.split(maxsplit=1)
                if len(parts) >= 2 and parts[1].strip() in ("해제", "끄기", "off", "OFF"):
                    _CFG["JEV_API_KEY"] = ""
                    _save_config(_CFG)
                    send_telegram("🔌 Jev AI 연동을 해제했습니다.")
                elif len(parts) >= 2 and parts[1].strip():
                    _CFG["JEV_API_KEY"] = parts[1].strip()
                    _save_config(_CFG)
                    send_telegram("✅ Jev AI 연동 완료! 이제 단타 신호마다 Jev 진입 확률과 점수가 함께 표시됩니다.")
                else:
                    send_telegram("❓ 사용법: `/jev 발급받은API키` (해제: `/jev 해제`)")
            elif text in ("/상태", "상태", "/status"):
                _st_px = None
                if state.get("active_1h_signal") or state.get("active_signal"):
                    try:
                        _st_px = fetch_latest_price()   # 보유 중일 때만 현재 손익 표시용 1회 조회
                    except Exception:
                        _st_px = None
                send_telegram(build_status_message(state, cached_bias, _st_px))
            elif text in ("/오일", "오일", "/oil", "/OIL"):
                send_telegram(build_oil_message(datetime.now(KST)))
            elif text in ("/결산", "결산", "/정산", "/summary"):
                send_telegram(build_settlement_message(datetime.now(KST)))
            elif text in ("/잠금해제", "잠금해제", "/unlock"):
                state["risk_lock_day"] = ""
                state["risk_lock_week"] = ""
                state["circuit_day"] = ""
                state["circuit_week"] = ""
                save_bot_state(state)
                send_telegram("🔓 [손실한도 잠금 해제] 신규 진입 잠금을 풀었습니다. 오늘 남은 시간은 스스로 판단해 진입하세요.")
            elif text.startswith(("오프셋", "/오프셋", "차이", "/차이")):
                m = re.search(r"(-?\d+(?:\.\d+)?)", text)
                if m:
                    new_off = round_tick(float(m.group(1)))
                    state["basis_offset"] = new_off
                    state["manual_offset"] = True
                    save_bot_state(state)
                    send_telegram(f"🎯 [HTS 선물 가격 보정 완료]\n• 적용 오프셋: {new_off:+.2f}pt\n다음 신호부터 이 기준으로 HTS 가격을 계산해 드립니다!")
                else:
                    send_telegram("❓ 숫자를 같이 입력해 주세요. (예: 오프셋 43.5)")
            elif "증거금" in text or re.fullmatch(r"[\d,\.]+\s*(억|만원|만|원)?", text):
                new_margin = _parse_margin_krw(text)
                if new_margin and new_margin >= 100000:
                    state["margin_krw"] = new_margin
                    save_bot_state(state)
                    plan = calc_position_plan(new_margin, state.get("consec_losses", 0))
                    send_telegram(
                        f"💰 [증거금 적용 완료] {new_margin:,}원\n"
                        f"━━━━━━━━━━━━━━\n"
                        f"• 추천 상품: {plan['product']}\n"
                        f"• 권장 수량: {plan['qty']}계약\n"
                        f"• 1회 손절(-25pt): 약 {plan['risk_krw']:,}원 (계좌의 {plan['risk_pct']:.1f}%)\n"
                        f"다음 신호부터 이 기준이 자동 적용됩니다!"
                    )
                else:
                    send_telegram("❓ 최소 10만원 이상으로 입력해 주세요. (예: 증거금 40 또는 300만원)")
        save_bot_state(state)
        _POLL_NET_ERR_COUNT = 0
        return
    except Exception as exc:
        # 명령 처리 중 예외는 기존과 같이 카운트한다(5회 연속이면 포지션 유무에 따라 재시작 판단).
        err_s = str(exc)
        _ignore_net = ("timed out", "104", "Connection reset", "EOF", "RemoteDisconnected", "Broken pipe")
        if not any(k in err_s for k in _ignore_net):
            print(f"[명령 처리 오류] {exc}")
        _POLL_NET_ERR_COUNT += 1
        if _POLL_NET_ERR_COUNT >= 5:
            if state.get("active_signal") or state.get("active_1h_signal"):
                print("⚠️ [포지션 감시 우선] 텔레그램 네트워크 오류 5회 누적되었으나 포지션 보유 중이므로 재시작을 보류합니다.")
            else:
                print("♻️ [자가 복구] 네트워크 오류 5회 연속 발생 -> 5초 후 자동 재시작합니다.")
                sys.exit(1)


# ---------------- TradingView 무료 0초 실시간 WebSocket ----------------
def _tv_ws_send(sock: socket.socket, text: str) -> None:
    data = text.encode("utf-8")
    header = bytearray([0x81])
    n = len(data)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    mask = os.urandom(4)
    header.extend(mask)
    sock.sendall(bytes(header) + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("WebSocket closed")
        buf += chunk
    return buf


def _tv_ws_read_frame(sock: socket.socket) -> tuple[int, str]:
    hdr = _recv_exact(sock, 2)
    opcode = hdr[0] & 0x0F
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(sock, 8))[0]
    payload = _recv_exact(sock, length)
    return opcode, payload.decode("utf-8", errors="ignore")


def _tv_msg(func: str, args: list) -> str:
    body = json.dumps({"m": func, "p": args})
    return f"~m~{len(body)}~m~{body}"


_TV_STATS = {"ok": 0, "fail": 0}
# 동시에 여는 TradingView 웹소켓 수를 3개로 제한 (병렬화로 인한 차단 방지)
_TV_SEM = threading.BoundedSemaphore(3)
# OANDA 피드가 응답하지 않을 때 자동으로 갈아타는 대체 심볼
TV_FAILOVER = {
    TV_SYMBOL: "CAPITALCOM:NAS100",
    "OANDA:WTICOUSD": "CAPITALCOM:OIL_CRUDE",
}
_FAILOVER_COOLDOWN = 120.0   # 백업 사용 중에는 기본 심볼 재시도를 이 간격으로만
_FAILOVER_STATE: dict = {}
_ACTIVE_CFD_SYMBOL = TV_SYMBOL   # 현재 나스닥 가격을 읽고 있는 CFD 심볼(오프셋 기준)
_TV_HEALTH_LOCK = threading.Lock()
_TV_HEALTH = {
    "last_ms": None, "last_src": "", "last_bar_age": None,
    "oks": 0, "fails": 0, "samples": [], "by_symbol": {}, "events": [],
}


def _bar_age_sec(bars: list[dict]) -> float | None:
    try:
        return max(0.0, (datetime.now(KST) - bars[-1]["dt"]).total_seconds())
    except Exception:
        return None


def _record_fetch(primary: str, used: str, ms: float, ok: bool, age) -> None:
    with _TV_HEALTH_LOCK:
        _TV_HEALTH["last_ms"] = round(ms, 1)
        _TV_HEALTH["last_src"] = used
        _TV_HEALTH["last_bar_age"] = None if age is None else int(age)
        if ok:
            _TV_HEALTH["oks"] += 1
            samples = _TV_HEALTH["samples"]
            samples.append(round(ms, 1))
            if len(samples) > 30:
                del samples[:-30]
        else:
            _TV_HEALTH["fails"] += 1
        _TV_HEALTH["by_symbol"][primary] = {
            "ms": round(ms, 1), "src": used, "ok": bool(ok), "ts": time.time(),
            "bar_age": None if age is None else int(age),
        }


def _feed_event(msg: str) -> None:
    with _TV_HEALTH_LOCK:
        evs = _TV_HEALTH["events"]
        evs.append(msg)
        if len(evs) > 10:
            del evs[:-10]


def take_feed_events() -> list[str]:
    """시세 전환/복구 알림을 메인 루프에서 꺼내 간다(텔레그램은 메인 스레드에서만 보낸다)."""
    with _TV_HEALTH_LOCK:
        evs = list(_TV_HEALTH["events"])
        _TV_HEALTH["events"] = []
    return evs


def _health_summary() -> dict:
    with _TV_HEALTH_LOCK:
        samples = sorted(_TV_HEALTH["samples"])
        p50 = samples[len(samples) // 2] if samples else None
        return {
            "last_ms": _TV_HEALTH["last_ms"],
            "p50_ms": p50,
            "last_src": _TV_HEALTH["last_src"] or TV_SYMBOL,
            "last_bar_age": _TV_HEALTH["last_bar_age"],
            "oks": _TV_HEALTH["oks"],
            "fails": _TV_HEALTH["fails"],
            "by_symbol": dict(_TV_HEALTH["by_symbol"]),
            "failover": any(v.get("active") for v in _FAILOVER_STATE.values()),
            "failover_primary": [k for k, v in _FAILOVER_STATE.items() if v.get("active")],
        }


def _tv_fetch_timed(timeframe: str = "5", count: int = 150, symbol: str = TV_SYMBOL):
    """시세 수집 + 응답시간(ms)·최신봉 신선도 기록 + OANDA 실패 시 CAPITALCOM 자동 전환.

    - 기본 심볼이 연속 2회 실패해야 백업으로 전환한다(순간 끊김에 의한 알림 남발 방지).
    - 백업 사용 중에는 120초마다 기본 심볼을 다시 시도하고, 5초 이상 정상이면 복귀한다.
    반환: (bars|None, 실제 사용한 심볼)
    """
    global _ACTIVE_CFD_SYMBOL
    primary = symbol
    alt = TV_FAILOVER.get(primary)
    st = _FAILOVER_STATE.get(primary)
    if st is None:
        st = _FAILOVER_STATE[primary] = {
            "active": False, "until": 0.0, "alt": alt, "fails": 0, "oks": 0, "since": 0.0,
        }
    use_alt = bool(alt and st["active"] and time.time() < st["until"])

    t0 = time.perf_counter()
    bars = _tv_fetch_raw(timeframe, count, alt if use_alt else primary)
    ms = (time.perf_counter() - t0) * 1000.0

    if bars:
        used = alt if use_alt else primary
        recover_msg = ""
        if not use_alt:
            with _TV_HEALTH_LOCK:
                st["fails"] = 0
                st["oks"] = int(st.get("oks", 0)) + 1
            if st["active"] and time.time() - float(st.get("since", 0.0)) >= 5.0:
                st["active"] = False
                st["until"] = 0.0
                recover_msg = f"✅ [시세 복구] {primary} 정상 응답 → 대체 시세({alt}) 해제"
        if primary == TV_SYMBOL:
            _ACTIVE_CFD_SYMBOL = used
        _record_fetch(primary, used, ms, True, _bar_age_sec(bars))
        if recover_msg:
            _feed_event(recover_msg)
        return bars, used

    if use_alt:
        st["until"] = time.time() + 15.0   # 백업도 실패 → 짧게 쉬고 다음 사이클에 재시도
        _record_fetch(primary, alt, ms, False, None)
        return None, alt

    with _TV_HEALTH_LOCK:
        st["fails"] = int(st.get("fails", 0)) + 1
        n_fails = st["fails"]

    if alt:
        t1 = time.perf_counter()
        alt_bars = _tv_fetch_raw(timeframe, count, alt)
        alt_ms = (time.perf_counter() - t1) * 1000.0
        if alt_bars:
            switch_msg = ""
            if not st["active"] and n_fails >= 2:
                st["active"] = True
                st["since"] = time.time()
                st["until"] = time.time() + _FAILOVER_COOLDOWN
                switch_msg = f"⚠️ [시세 자동 백업] {primary} 응답 없음 → {alt}로 전환 (HTS 가격과 대조하세요)"
            elif st["active"]:
                st["until"] = time.time() + _FAILOVER_COOLDOWN
            if primary == TV_SYMBOL:
                _ACTIVE_CFD_SYMBOL = alt
            _record_fetch(primary, alt, alt_ms, True, _bar_age_sec(alt_bars))
            if switch_msg:
                _feed_event(switch_msg)
            return alt_bars, alt
        if st["active"]:
            st["until"] = time.time() + 15.0
        _record_fetch(primary, alt, ms, False, None)
        return None, alt

    _record_fetch(primary, primary, ms, False, None)
    return None, primary


def fetch_tv_bars(timeframe: str = "5", count: int = 150, symbol: str = TV_SYMBOL) -> list[dict] | None:
    bars, _used = _tv_fetch_timed(timeframe, count, symbol)
    return bars


def _parallel_tv(specs: list[tuple], max_workers: int = 3) -> list[tuple]:
    """여러 시세를 ThreadPoolExecutor로 동시에 받는다. specs=[(timeframe, count, symbol)]

    반환은 입력 순서를 유지한 [(bars|None, 사용심볼)] 리스트.
    """
    if not specs:
        return []
    if len(specs) == 1:
        tf, cnt, sym = specs[0]
        return [_tv_fetch_timed(tf, cnt, sym)]
    out: list = [None] * len(specs)
    workers = max(1, min(len(specs), max_workers))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tv") as ex:
        futs = {ex.submit(_tv_fetch_timed, tf, cnt, sym): i for i, (tf, cnt, sym) in enumerate(specs)}
        for fut in concurrent.futures.as_completed(futs):
            i = futs[fut]
            try:
                out[i] = fut.result()
            except Exception:
                out[i] = (None, specs[i][2])
    return out


def _tv_fetch_raw(timeframe: str = "5", count: int = 150, symbol: str = TV_SYMBOL) -> list[dict] | None:
    sock = None
    got_slot = _TV_SEM.acquire(timeout=15)
    try:
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(
            socket.create_connection(("data.tradingview.com", 443), timeout=8),
            server_hostname="data.tradingview.com",
        )
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall(
            (
                "GET /socket.io/websocket HTTP/1.1\r\n"
                "Host: data.tradingview.com\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "Origin: https://www.tradingview.com\r\n"
                "User-Agent: Mozilla/5.0\r\n\r\n"
            ).encode()
        )
        sock.recv(4096)

        cs = "cs_" + "".join(random.choices(string.ascii_letters, k=10))
        _tv_ws_send(sock, _tv_msg("set_auth_token", ["unauthorized_user_token"]))
        _tv_ws_send(sock, _tv_msg("chart_create_session", [cs, ""]))
        _tv_ws_send(sock, _tv_msg("switch_timezone", [cs, "Asia/Seoul"]))
        _tv_ws_send(
            sock,
            _tv_msg(
                "resolve_symbol",
                [cs, "sds_sym_1", f'={{"symbol":"{symbol}","adjustment":"splits"}}'],
            ),
        )
        _tv_ws_send(sock, _tv_msg("create_series", [cs, "sds_1", "s1", "sds_sym_1", timeframe, count]))

        raw_bars = []
        deadline = time.time() + 10.0
        for _ in range(25):
            if time.time() > deadline:
                break
            op, txt = _tv_ws_read_frame(sock)
            if op == 0x8:
                break
            if "~h~" in txt:
                for h in re.findall(r"~m~\d+~m~~h~\d+", txt):
                    _tv_ws_send(sock, h)
            if "timescale_update" in txt:
                m = re.search(r'"s":\[(.*)\]', txt)
                if m:
                    raw_bars = re.findall(r'"v":\[(.*?)\]', m.group(1))
                    if raw_bars:
                        break
            if "series_error" in txt or "symbol_error" in txt:
                return None

        bars = []
        for item in raw_bars:
            parts = [float(x) for x in item.split(",")]
            if len(parts) < 6:
                continue
            ts, o, h, l, c, v = parts[:6]
            if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
                continue
            bars.append(
                {
                    "dt": datetime.fromtimestamp(int(ts), tz=KST),
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "volume": v if v > 0 else 1.0,
                }
            )
        bars.sort(key=lambda x: x["dt"])
        # 단일 봉 비정상 스파이크(>10% 급변) 방어
        if len(bars) >= 3:
            clean = [bars[0]]
            for b in bars[1:]:
                ref_c = clean[-1]["close"]
                if ref_c > 0 and (b["high"] - b["low"]) / ref_c > 0.10:
                    continue
                clean.append(b)
            bars = clean
        _TV_STATS["ok" if bars else "fail"] += 1
        return bars if bars else None
    except Exception:
        _TV_STATS["fail"] += 1
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        try:
            if got_slot:
                _TV_SEM.release()
        except Exception:
            pass


# ---------------- Yahoo Finance 비상 백업 ----------------
def fetch_yahoo_bars(interval: str = "5m", days: int = 5) -> list[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/NQ=F?interval={interval}&range={days}d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    res = data["chart"]["result"][0]
    ts_list, q = res["timestamp"], res["indicators"]["quote"][0]
    bars = []
    for i, ts in enumerate(ts_list):
        o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i] or 0
        if None in (o, h, l, c):
            continue
        bars.append(
            {
                "dt": datetime.fromtimestamp(ts, tz=KST),
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(v) if v > 0 else 1.0,
            }
        )
    return bars


def fetch_5m_bars(prefer_source: str | None = None) -> tuple[list[dict], str]:
    # 실시간 전용: TradingView 웹소켓(0초 실시간). OANDA 장애 시 CAPITALCOM로 자동 백업
    bars_tv, used = _tv_fetch_timed("5", 150, TV_SYMBOL)
    if bars_tv and len(bars_tv) >= 70:
        label = "실시간" if used == TV_SYMBOL else "자동 백업"
        return bars_tv, f"TradingView {label} ({used})"
    return [], "시세 연결 실패"


def fetch_1h_bars(prefer_source: str | None = None) -> tuple[list[dict], str]:
    bars_tv, used = _tv_fetch_timed("60", 150, TV_SYMBOL)
    if bars_tv and len(bars_tv) >= 70:
        label = "실시간" if used == TV_SYMBOL else "자동 백업"
        return bars_tv, f"TradingView {label} ({used})"
    return [], "시세 연결 실패"


_DAILY_SR_CACHE: dict[str, tuple[list[float], list[float]]] = {}
_DAILY_SR_FAIL_TS: dict[str, float] = {}   # 일봉 조회 실패 시각(같은 날 반복 재조회로 판정 지연되는 것 방지)
DAILY_SR_RETRY_SEC = 600


def get_past_daily_sr_levels(target_date) -> tuple[list[float], list[float]]:
    """현재 세션 이전 일봉의 주요 지지·저항(최근 5일 고·저 + 최근 60일 2-2 스윙 고·저).

    daily_sr이 기본 규칙이 되면서 일봉 조회가 실패해도 1H 판정 전체가 멈추지 않아야 한다.
    실패는 10분간 재시도하지 않고 빈 레벨로 그 판정만 건너뛰며, 사유를 stdout에 남긴다.
    """
    key = target_date.isoformat()
    if key in _DAILY_SR_CACHE:
        return _DAILY_SR_CACHE[key]
    if time.time() - _DAILY_SR_FAIL_TS.get(key, 0.0) < DAILY_SR_RETRY_SEC:
        return [], []
    try:
        raw_d = fetch_yahoo_bars("1d", 180)
    except Exception as exc:
        _DAILY_SR_FAIL_TS[key] = time.time()
        print(f"[daily_sr] 일봉 조회 실패 — 이번 판정은 daily_sr 규칙 생략({type(exc).__name__}: {exc})")
        return [], []
    if len(raw_d) < 15:
        return [], []
    past = [b for b in raw_d if b["dt"].date() < target_date]
    if len(past) < 10:
        return [], []
    hist_h = [max(b["high"] for b in past[-5:])]
    hist_l = [min(b["low"] for b in past[-5:])]
    sub = past[-60:]
    for m in range(2, len(sub) - 2):
        if sub[m]["high"] > sub[m - 1]["high"] and sub[m]["high"] > sub[m - 2]["high"] and sub[m]["high"] > sub[m + 1]["high"] and sub[m]["high"] > sub[m + 2]["high"]:
            hist_h.append(sub[m]["high"])
        if sub[m]["low"] < sub[m - 1]["low"] and sub[m]["low"] < sub[m - 2]["low"] and sub[m]["low"] < sub[m + 1]["low"] and sub[m]["low"] < sub[m + 2]["low"]:
            hist_l.append(sub[m]["low"])
    _DAILY_SR_CACHE[key] = (hist_h, hist_l)
    return hist_h, hist_l


# ── 1H 빗각(추세선) 역추세 차단 필터 (2026-12-05, 사용자 선택 2번) ─────────────────
# 마감이 끝난 1H 봉만으로 스윙 피벗(left=4, right=4)을 확정하고, 확정된 피벗 2개로 그은
# 하락 빗각의 현재 연장선 위 / 상승 빗각의 현재 연장선 아래에 종가가 있으면 daily_sr 역추세
# 신호를 차단한다(추세 방향 쪽 daily_sr 신호는 그대로 통과).
# 피벗 p 는 p + right <= i (i = 방금 마감된 봉 index)일 때만 확정된 것으로 쓰므로 현재 진행 중인
# 봉·다음 봉은 참조하지 않는다 → 리페인팅·미래 봉 참조 없음.
TL_PIVOT_LEFT = 4      # 피벗 확정에 쓰는 왼쪽 봉 수
TL_PIVOT_RIGHT = 4     # 피벗 확정에 필요한 오른쪽 봉 수 (p + 4 <= 현재 마감 봉 index)
TL_MAX_AGE = 80        # 최근 확정 피벗(2번째)이 현재 봉에서 이만큼 안쪽이어야 현재 빗각으로 인정


def _swing_pivots(bars: list[dict], i: int, kind: str) -> list[tuple[int, float]]:
    """i 번(마감 완료) 봉까지 확정된 스윙 피벗 [(index, price)] — kind: "high"(고점) / "low"(저점).

    p 번 봉이 피벗이려면 좌우 4봉보다 엄격히 높아야(고점) / 낮아야(저점) 하고, 오른쪽 4봉이
    이미 마감돼야 확정이므로 p + TL_PIVOT_RIGHT <= i 인 피벗만 돌려준다(무리페인팅).
    """
    out = []
    for p in range(TL_PIVOT_LEFT, i - TL_PIVOT_RIGHT + 1):
        v = float(bars[p][kind])
        near = [float(bars[p - k][kind]) for k in range(1, TL_PIVOT_LEFT + 1)] + \
               [float(bars[p + k][kind]) for k in range(1, TL_PIVOT_RIGHT + 1)]
        if (kind == "high" and all(v > x for x in near)) or (kind == "low" and all(v < x for x in near)):
            out.append((p, v))
    return out


def h1_trendline_state(bars: list[dict], i: int | None = None) -> dict:
    """마감 완료 1H 봉 기준 빗각 상태 (미래 봉 미참조). i = 판정할 마감 봉 index(기본 마지막 봉).

    above_dntl: 최근 확정 스윙 고점 2개로 그린 '하락' 빗각의 현재 연장값보다 종가가 위
    below_uptl: 최근 확정 스윙 저점 2개로 그린 '상승' 빗각의 현재 연장값보다 종가가 아래
    dntl/uptl  : 빗각을 만든 피벗·기울기·연장값(디버깅·로그용, 없으면 None)
    """
    n = len(bars)
    if i is None:
        i = n - 1
    out = {"i": i, "close": None, "above_dntl": False, "below_uptl": False, "dntl": None, "uptl": None}
    if i >= n or i < 2 * TL_PIVOT_LEFT:
        return out
    close = float(bars[i]["close"])
    out["close"] = close

    hi = _swing_pivots(bars, i, "high")
    if len(hi) >= 2:
        (x1, y1), (x2, y2) = hi[-2], hi[-1]
        if x2 > x1 and (i - x2) <= TL_MAX_AGE:
            slope = (y2 - y1) / float(x2 - x1)
            if slope < 0:
                cur = y2 + slope * float(i - x2)
                out["dntl"] = {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "slope": slope, "cur": cur}
                out["above_dntl"] = close > cur

    lo = _swing_pivots(bars, i, "low")
    if len(lo) >= 2:
        (a1, b1), (a2, b2) = lo[-2], lo[-1]
        if a2 > a1 and (i - a2) <= TL_MAX_AGE:
            slope = (b2 - b1) / float(a2 - a1)
            if slope > 0:
                cur = b2 + slope * float(i - a2)
                out["uptl"] = {"x1": a1, "y1": b1, "x2": a2, "y2": b2, "slope": slope, "cur": cur}
                out["below_uptl"] = close < cur
    return out


def h1_trendline_blocks(direction: str, tl: dict) -> bool:
    """daily_sr 신호가 빗각 역추세인지 — LONG은 상승 빗각 아래, SHORT은 하락 빗각 위일 때 차단."""
    return (direction == "LONG" and bool(tl.get("below_uptl"))) or \
           (direction == "SHORT" and bool(tl.get("above_dntl")))


# ── 1H 상태형 앵커 빗각 진입 규칙 (K=3, W=48, R=12 · 2026-12-05 정식 반영) ─────────────
# 2026-12-05 1년 실차트 Holdout: 4종 대비 188회(빗각 57회) · PF 2.05 · +1억 6,929만 원 ·
# 전반 +8,508만/후반 +8,421만 · MDD -490.5pt(기준 -327.0pt의 1.5배 이내).
#  - 확정 피벗: 좌우 K봉 (j + K <= i 인 피벗만 사용 → 무리페인팅 없음)
#  - 앵커 2개: 최근 W봉 안 확정 피벗 중 가장 높은(낮은) A + A+6봉 이후 기울기가 가장 완만한 B
#  - 신선도 R봉: 최근 R봉 안에 종가가 선을 돌파(이탈)했고, 판정 봉 종가도 아직 선 밖일 때만 유효
# 백테스트(tests/backtest_h1_rules.py)가 이 함수들을 그대로 가져다 쓴다(단일 소스).
BITGAK_K = 3      # 피벗 확정 좌우 봉 수
BITGAK_W = 48     # 앵커를 찾는 최근 봉 수
BITGAK_R = 12     # 돌파·이탈 후 유효 봉 수(신선도)
BITGAK_ANCHOR_GAP = 6   # 첫 앵커 A 에서 이만큼 지난 확정 피벗만 두 번째 앵커 B 후보


def bitgak_pivots(bars: list[dict], k: int = BITGAK_K, i: int | None = None) -> tuple[list[int], list[int]]:
    """(저점 피벗 index, 고점 피벗 index) — i 번 마감 봉 시점에 확정된 것만.

    피벗 j 는 좌우 k봉(총 2k+1봉) 중 최저(최고)이고, 오른쪽 k봉이 이미 마감돼야(j + k <= i) 확정이다.
    동률은 피벗으로 인정한다(백테스트 하네스와 같은 규칙).
    """
    n = len(bars)
    if i is None:
        i = n - 1
    if k < 1 or i < 2 * k:
        return [], []
    lo = [float(b["low"]) for b in bars]
    hi = [float(b["high"]) for b in bars]
    lows = [j for j in range(k, i - k + 1) if lo[j] == min(lo[j - k:j + k + 1])]
    highs = [j for j in range(k, i - k + 1) if hi[j] == max(hi[j - k:j + k + 1])]
    return lows, highs


def bitgak_line(bars: list[dict], i: int, kind: str, k: int = BITGAK_K, w: int = BITGAK_W,
                pivots: tuple[list[int], list[int]] | None = None,
                anchor_gap: int = BITGAK_ANCHOR_GAP):
    """i 봉 시점의 앵커 빗각 연장함수 f(m) 또는 None (kind: "down" 하락선 / "up" 상승선).

    kind="down": 최근 w봉 확정 고점 중 가장 높은 A 에서, A+anchor_gap 이후 고점 B 중 기울기가 가장
    완만한(위쪽) 점으로 그은 하락선(그 사이 고점들 위). kind="up" 은 저점으로 같은 방식의 상승선.
    """
    lows, highs = pivots if pivots is not None else bitgak_pivots(bars, k, i)
    pivs = highs if kind == "down" else lows
    key = "high" if kind == "down" else "low"
    ps = [j for j in pivs if i - w <= j <= i - k]
    if len(ps) < 2:
        return None
    arr = lambda j: float(bars[j][key])  # noqa: E731
    a = max(ps, key=arr) if kind == "down" else min(ps, key=arr)
    after = [j for j in ps if j >= a + anchor_gap]
    if not after:
        return None
    slope_of = lambda j: (arr(j) - arr(a)) / float(j - a)  # noqa: E731
    b = max(after, key=slope_of) if kind == "down" else min(after, key=slope_of)
    slope = slope_of(b)
    if (kind == "down" and slope >= 0) or (kind == "up" and slope <= 0):
        return None
    return lambda m: arr(a) + slope * float(m - a)


def bitgak_signal(bars: list[dict], i: int | None = None, k: int = BITGAK_K, w: int = BITGAK_W,
                  r: int = BITGAK_R, pivots: tuple[list[int], list[int]] | None = None) -> str | None:
    """상태형 앵커 빗각 진입 — 하락선 돌파+선 위 유지 = LONG, 상승선 이탈+선 아래 유지 = SHORT.

    최근 r봉 안에서 종가가 선을 넘은 적이 있고, 판정 봉(i) 종가도 아직 선 밖에 있어야 한다.
    과거·현재 마감 봉만 본다(리페인팅 없음). pivots 를 미리 계산해 넘기면 재계산을 건너뛴다
    (백테스트 하네스가 전체 봉 기준 피벗을 캐시해 넘긴다 — 미래 피벗은 bitgak_line 이 걸러낸다).
    """
    n = len(bars)
    if i is None:
        i = n - 1
    if i < 2 * k + 1:
        return None
    c = float(bars[i]["close"])
    if pivots is None:
        pivots = bitgak_pivots(bars, k, i)
    for kind, side in (("down", "LONG"), ("up", "SHORT")):
        for m in range(i, max(i - r, 1), -1):
            f = bitgak_line(bars, m, kind, k, w, pivots)
            if f is None:
                continue
            cm, cp = float(bars[m]["close"]), float(bars[m - 1]["close"])
            crossed = (cm > f(m) and cp <= f(m - 1)) if side == "LONG" else (cm < f(m) and cp >= f(m - 1))
            if crossed:
                if (c > f(i)) if side == "LONG" else (c < f(i)):
                    return side
                break
    return None


def bitgak_protect_sl(side: str, entry: float, peak: float, act: float = BITGAK_TRAIL_START_PTS,
                      dist: float = BITGAK_TRAIL_GAP_PTS, be: float = BITGAK_BE_TRIGGER_PTS,
                      lock: float = BITGAK_BE_LOCK_PTS) -> float | None:
    """빗각 전용 보호 손절선 — 수익(peak 기준) 150pt↑ = peak∓70, 50pt↑ = 본절(진입±5), 아니면 None."""
    sgn = 1.0 if side == "LONG" else -1.0
    gain = (float(peak) - float(entry)) * sgn
    if gain >= act:
        return round_tick(float(peak) - dist * sgn)
    if gain >= be:
        return round_tick(float(entry) + lock * sgn)
    return None


def h1_bitgak_can_move(now_kst: datetime) -> bool:
    """빗각 전용 손절선 이동 창구(23시봉·00시봉)인지 — 그 밖에는 손절선을 고정한다."""
    return now_kst.hour in BITGAK_MOVE_HOURS


# ── G1 (2026-12-06) 진입·청산 규칙 ──────────────────────────────────────────────
# G1 = 진입(E) + 추세형 3종 오버나잇 청산. 검증: holdout_g1/REPORT.md · research/hold_longer/run_lib.py
def h1_sl_pts(atr: float) -> float:
    """1H 손절폭 = min(90pt, max(30pt, round(ATR14×1.1))) — G1 손절 하한 30pt."""
    return min(H1_SL_MAX_PTS, max(H1_SL_MIN_PTS, float(round(float(atr) * H1_SL_ATR_MULT))))


def wide_wick_block(bar: dict, atr14: float | None = None) -> bool:
    """넓은 꼬리봉 차단 — 이 신호봉의 G1 진입을 건너뛸지 판정한다(True = 건너뛴다).

    검증 엔진(`filter_bt_work/fbt.py`의 `rangeATR`·`body`, `widewick.py`의 차단식)과 같은 형태다:
        rng = high - low · body = |close - open| · atr14 = 같은 봉 기준 ATR14
        atr14 > 0 and rng > 0 and rng >= 1.5×atr14 and body <= 0.4×rng  →  차단
    넓은데 몸통이 얇은 봉만 손실 덩어리였고(단독 체결 평균 -9.1pt·승률 30.8%) 좁은 도지 봉은
    오히려 좋은 자리였으므로 두 조건을 **함께** 본다. 값이 없거나 비정상이면 차단하지 않는다(기본 허용).
    """
    try:
        hi, lo = float(bar["high"]), float(bar["low"])
        op, cl = float(bar["open"]), float(bar["close"])
        atr = float(bar.get("atr14", 0.0)) if atr14 is None else float(atr14)
    except (KeyError, TypeError, ValueError):
        return False
    rng = hi - lo
    if rng <= 0 or atr <= 0:
        return False
    return rng >= WIDE_WICK_RANGE_ATR * atr and abs(cl - op) <= WIDE_WICK_BODY_RATIO * rng


def h1_exit_params(rule: str | None) -> dict:
    """규칙별 1H 보호 수치 — (본절 발동, 본절 잠금, 추적 발동, 추적 간격, 이동 창구, 01:00 정리 여부).

    추세형 3종(larry·prevday_break·donchian_55) = 200/200/50 오버나잇(③안),
    빗각 = 150/70/50 오버나잇, 그 밖(daily_sr·ema20_pullback) = +90/70 + 01:00 정리.
    move_hours=None 이면 창구 제한 없음(아무 때나 손절선을 옮긴다).
    """
    if rule in H1_TREND_RULES:
        return {"be": H1_TREND_BE_TRIGGER_PTS, "lock": H1_TREND_BE_LOCK_PTS,
                "start": H1_TREND_TRAIL_START_PTS, "gap": H1_TREND_TRAIL_GAP_PTS,
                "move_hours": H1_TREND_MOVE_HOURS, "at01": False}
    if rule == "bitgak":
        return {"be": BITGAK_BE_TRIGGER_PTS, "lock": BITGAK_BE_LOCK_PTS,
                "start": BITGAK_TRAIL_START_PTS, "gap": BITGAK_TRAIL_GAP_PTS,
                "move_hours": BITGAK_MOVE_HOURS, "at01": False}
    if rule == "mit22":
        return {"be": MIT22_BE_TRIGGER_PTS, "lock": MIT22_BE_LOCK_PTS,
                "start": MIT22_TRAIL_START_PTS, "gap": MIT22_TRAIL_GAP_PTS,
                "move_hours": MIT22_MOVE_HOURS, "at01": False}
    return {"be": H1_BE_TRIGGER_PTS, "lock": H1_BE_LOCK_PTS,
            "start": H1_TRAIL_START_PTS, "gap": H1_TRAIL_GAP_PTS,
            "move_hours": None, "at01": True}


def h1_is_overnight(rule: str | None) -> bool:
    """01:00 정리 없이 밤새 보유하는 규칙인지(추세형 3종·빗각)."""
    return rule in H1_OVERNIGHT_RULES


def h1_closed_bar_start(now_kst: datetime) -> datetime:
    """now_kst 시점에 가장 최근 마감된 1H 봉의 시작 시각(KST 정시)."""
    return now_kst.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)


def h1_entry_move_key(now_kst: datetime, signal_bar_dt: datetime, rule: str | None = None) -> str:
    """진입 때 기록할 last_move_bar — 첫 손절선 이동 시점을 백테스트와 맞춘다.

    00:00 진입(23시봉 신호): 신호 봉(23시봉)을 기록 → 첫 이동은 00시봉 마감(01:00).
    23:30 진입(22시봉 신호): 진행 중인 23시봉을 기록 → 00:00 에는 옮기지 않고 첫 이동은 01:00.
    (백테스트 run_exit_bitgak 은 23:30 진입 뒤 23:30~24:00 을 하위봉으로 손절만 보고, 00시봉부터 봉 마감 이동을 한다)
    daily_sr 등 01:00 정리 규칙은 백테스트(run_exit)가 23:30~24:00 에도 손절선을 옮기므로 신호 봉을 기록해
    00:00(23시봉 마감)에 첫 이동을 한다.
    """
    if not h1_is_overnight(rule):
        return signal_bar_dt.isoformat()
    if now_kst.hour == 23:   # 23:30~23:59 진입 = 22시봉 신호 → 진행 중인 23시봉까지 처리한 것으로 기록
        return now_kst.replace(minute=0, second=0, microsecond=0).isoformat()
    return signal_bar_dt.isoformat()   # 00:00~00:59 진입(늦은 진입 포함) → 첫 이동은 00시봉 마감(01:00)


def h1_track_update(sig: dict, now_kst: datetime, cur_p: float, bars_1m: list[dict]) -> dict:
    """1H 보유 포지션 1회 추적 — 백테스트(run_exit · run_exit_bitgak)와 같은 순서로 판정한다.

    ① 직전 확인 이후 1분봉을 시간순으로 보며 '현재' 손절선에 닿았는지 먼저 본다(봉 안에서는 손절 먼저).
    ② sig["last_move_bar"] 보다 새로 마감된 1H 봉이 있으면 그 봉까지의 peak 로 본절·추적선을 옮긴다.
       추세형 3종·빗각은 마감 봉이 23시봉·00시봉일 때만(= 00:00·01:00), daily_sr 등은 매 봉 마감마다.
    ③ 마감 이후(현재 봉) 1분봉·현재가는 새 손절선으로 다시 본다.
    봉 중간에는 손절선을 옮기지 않는다 — 예전처럼 장중 고점으로 본절을 올렸다가 같은 봉 안에서 되돌림에
    걸려 청산되는 일(백테스트에는 없는 청산)을 없앤다.

    청산가는 손절 예약가(그 1분봉이 손절선 너머에서 시작했으면 그 시가)로 돌려준다.
    sig 의 sl·peak·last_move_bar 를 갱신한다. 반환: {"exit_px": float|None, "moves": [(kind, 이전sl, 새sl)]}.
    """
    ex = h1_exit_params(sig.get("rule"))
    dr = sig["dir"]
    sgn = 1.0 if dr == "LONG" else -1.0
    entry = float(sig["entry"])
    closed = h1_closed_bar_start(now_kst)
    cur_start = closed + timedelta(hours=1)
    closed_key = closed.isoformat()
    try:
        _lm = datetime.fromisoformat(sig["last_move_bar"]) if sig.get("last_move_bar") else None
    except (TypeError, ValueError):
        _lm = None
    pending = _lm is None or closed > _lm   # 기록보다 '새로' 마감된 봉이 있을 때만(23:30 진입의 23시봉 기록 보호)
    seq = sorted(bars_1m or [], key=lambda b: b["dt"])
    pre = [b for b in seq if b["dt"] < cur_start] if pending else []
    post = [b for b in seq if b["dt"] >= cur_start] if pending else seq

    def _scan(bars_):
        sl = float(sig["sl"])
        for b in bars_:
            lo, hi, op = float(b["low"]), float(b["high"]), float(b["open"])
            if dr == "LONG" and lo <= sl:
                return min(op, sl)
            if dr == "SHORT" and hi >= sl:
                return max(op, sl)
            fav = hi if dr == "LONG" else lo
            sig["peak"] = max(float(sig["peak"]), fav) if dr == "LONG" else min(float(sig["peak"]), fav)
        return None

    px = _scan(pre)
    if px is not None:
        return {"exit_px": round_tick(px), "moves": []}
    moves = []
    if pending:
        # 봇이 꺼져 있던 사이 마감된 봉도 본다: 기록 이후 마감 봉 중 하나라도 이동 창구 봉이면 이동(peak 는 누적값)
        _hrs = [closed.hour] if _lm is None else [
            (_lm + timedelta(hours=k)).hour for k in range(1, min(int((closed - _lm).total_seconds() // 3600), 48) + 1)]
        if ex["move_hours"] is None or any(h in ex["move_hours"] for h in _hrs):
            old = float(sig["sl"])
            ns = bitgak_protect_sl(dr, entry, float(sig["peak"]), ex["start"], ex["gap"], ex["be"], ex["lock"])
            if ns is not None:
                new = max(old, ns) if dr == "LONG" else min(old, ns)
                if new != old:
                    sig["sl"] = new
                    gain = (float(sig["peak"]) - entry) * sgn
                    moves.append(("trail" if gain >= ex["start"] else "be", old, new))
        sig["last_move_bar"] = closed_key
    px = _scan(post)
    if px is None:
        sl = float(sig["sl"])
        if (dr == "LONG" and cur_p <= sl) or (dr == "SHORT" and cur_p >= sl):
            px = cur_p   # 1분봉이 비어 꼬리를 못 본 경우: 현재가로 기록
        else:
            sig["peak"] = max(float(sig["peak"]), cur_p) if dr == "LONG" else min(float(sig["peak"]), cur_p)
    return {"exit_px": None if px is None else round_tick(px), "moves": moves}


def donchian55_signal(bars: list[dict], i: int | None = None, n: int = DONCHIAN_N) -> str | None:
    """돈치안 55봉 돌파 — i 봉 종가가 직전 n봉 최고가 위(신고가)·최저가 아래(신저가)를 이번 봉에서 새로 돌파.

    비교 기준은 i-n ~ i-1 봉(현재 봉 제외)이고 이전 봉 종가가 아직 채널 안이어야 한다(신선도).
    미래 봉을 보지 않는다(마감 봉만 사용). 백테스트 run_lib·regime_lib 의 donchian 과 같은 수식.
    """
    if i is None:
        i = len(bars) - 1
    if i < n + 1:
        return None
    c = float(bars[i]["close"])
    hh = max(float(b["high"]) for b in bars[i - n:i])
    ll = min(float(b["low"]) for b in bars[i - n:i])
    if c > hh and float(bars[i - 1]["close"]) <= hh:
        return "LONG"
    if c < ll and float(bars[i - 1]["close"]) >= ll:
        return "SHORT"
    return None


def h1_session_lows(bars: list[dict], n: int = BOTTOM_SHORT_SESSIONS,
                    min_sessions: int = BOTTOM_SHORT_MIN_SESSIONS) -> list[float] | None:
    """현재 세션 이전 n세션의 세션 저가 목록(오래된→최근) — 바닥 숏 차단용.

    세션 = KST 08:00 경계(백테스트 sess_of(dt)=dt-8h 와 같다). 직전 세션이 min_sessions개
    미만이면 None(백테스트처럼 차단 판단을 하지 않는다). 현재(진행 중) 세션은 제외한다.
    """
    if not bars:
        return None
    s_cur = (bars[-1]["dt"] + timedelta(hours=1) - timedelta(hours=8)).date()
    lows: dict = {}
    for b in bars:
        s = (b["dt"] - timedelta(hours=8)).date()
        lo = float(b["low"])
        lows[s] = lo if s not in lows else min(lows[s], lo)
    prior = [lows[s] for s in sorted(lows) if s < s_cur]
    if len(prior) < min_sessions:
        return None
    return prior[-n:]


def h1_bottom_short_blocked(side: str, close: float, low: float, atr: float,
                            session_lows: list[float] | None) -> bool:
    """바닥 숏 차단 — 20세션 저가 위 3×ATR14 이내면 SHORT 금지(롱·데이터 없음은 통과).

    수식: close - min(20세션 저가, 판정 봉 저가) <= 3 × ATR14.
    """
    if side != "SHORT" or not session_lows or not atr or float(atr) <= 0:
        return False
    return float(close) - min(min(float(x) for x in session_lows), float(low)) <= BOTTOM_SHORT_ATR_MULT * float(atr)


H1_CTX_BARS = 1600   # 60세션(≈22봉/일) 확보용 1H 봉 수 — 바닥 숏 차단 문맥
_H1_CTX_CACHE: dict[str, list[float] | None] = {}


def h1_bottom_short_levels(now_kst: datetime, session: str) -> list[float] | None:
    """현재 세션의 바닥 숏 차단용 20세션 저가 — 세션당 1회만 넓게 받아 캐시한다.

    실패하거나 세션이 부족하면 None(차단하지 않음 — 백테스트와 같게 판단 불가로 본다).
    """
    if session in _H1_CTX_CACHE:
        return _H1_CTX_CACHE[session]
    try:
        raw, _ = _tv_fetch_timed("60", H1_CTX_BARS, TV_SYMBOL)
    except Exception as exc:
        print(f"[바닥 숏 차단] 1H 문맥 조회 실패 — 이번 판정은 차단 생략({type(exc).__name__}: {exc})")
        return None
    bars = [b for b in (raw or []) if b["dt"] + timedelta(hours=1, seconds=3) <= now_kst]
    got = h1_session_lows(bars) if len(bars) >= 100 else None
    if len(_H1_CTX_CACHE) > 8:
        _H1_CTX_CACHE.clear()
    _H1_CTX_CACHE[session] = got
    return got


# ── 정각 시그널 사전 워밍업 (2026-12-06 · 정각 지연 제거) ────────────────────
# 23:30·00:00 에 1H 봉이 마감되는 순간 처음 조회하면 일봉 180봉(Yahoo 지지/저항)과
# 60분봉 1,600봉(바닥 숏 차단용 20세션 저가)의 네트워크 대기가 그대로 정각 시그널 지연이 된다.
# 평일 23:25~23:29 / 23:55~23:59 에 미리 받아 캐시해 두면 정각 판정은 네트워크 대기 0초다.
# 캐시 키가 세션 날짜이고 값도 세션 중 변하지 않으므로(현재 세션은 바닥 숏 문맥에서 제외)
# 판정 결과는 워밍업 전과 100% 같다 — 시점만 앞당길 뿐 계산은 그대로다.
WARMUP_WINDOWS = ((2325, 2329), (2355, 2359))   # KST HHMM, 평일만
WARMUP_RETRY_SEC = 300                          # 같은 세션 재시도 간격(30초 루프에서 매번 재조회 금지)
_WARMUP_ATTEMPT_TS: dict[str, float] = {}


def warm_1h_signal_caches(now_kst: datetime, state: dict) -> list[str]:
    """정각 1H 판정에 필요한 캐시를 미리 채운다 (평일 23:25~23:29 / 23:55~23:59).

    - state 에 active_1h_signal 이 있으면 신규 판정이 없으므로 하지 않는다.
    - 이미 캐시된 항목은 다시 받지 않는다(두 번째 창구는 실패분 재시도 역할).
    - 반환값: 이번 호출에서 실제로 준비한 캐시 이름 목록(로그·테스트용).
    """
    if state.get("active_1h_signal") is not None:
        return []
    if now_kst.weekday() >= 5:          # 주말은 1H 신규 진입 없음
        return []
    hhmm = now_kst.hour * 100 + now_kst.minute
    if not any(lo <= hhmm <= hi for lo, hi in WARMUP_WINDOWS):
        return []
    s_date = session_date_kst(now_kst)
    now_ts = time.time()
    if now_ts - _WARMUP_ATTEMPT_TS.get(s_date, 0.0) < WARMUP_RETRY_SEC:
        return []
    if len(_WARMUP_ATTEMPT_TS) > 16:
        _WARMUP_ATTEMPT_TS.clear()
    _WARMUP_ATTEMPT_TS[s_date] = now_ts
    target = date.fromisoformat(s_date)
    warmed: list[str] = []
    if s_date not in _DAILY_SR_CACHE and now_ts - _DAILY_SR_FAIL_TS.get(s_date, 0.0) >= DAILY_SR_RETRY_SEC:
        try:
            get_past_daily_sr_levels(target)
        except Exception as exc:
            print(f"[정각 워밍업] daily_sr 실패 — 이번엔 생략({type(exc).__name__}: {exc})")
        if s_date in _DAILY_SR_CACHE:
            warmed.append("daily_sr")
    if s_date not in _H1_CTX_CACHE:
        try:
            h1_bottom_short_levels(now_kst, s_date)
        except Exception as exc:
            print(f"[정각 워밍업] 1H 문맥 실패 — 이번엔 생략({type(exc).__name__}: {exc})")
        if s_date in _H1_CTX_CACHE:
            warmed.append("h1_ctx")
    if warmed:
        print(f"[정각 워밍업] {s_date} 캐시 준비: {', '.join(warmed)}")
    return warmed


def h1_target_pts(rule: str | None) -> tuple[float, float]:
    """1H 진입 알림 목표 표시값 (1차, 2차) pt — 표시 전용.

    추세형 3종(larry·prevday_break·donchian_55) 50/200 · 빗각 50/150 · 그 밖(daily_sr·ema20_pullback) 50/90.
    """
    if rule in H1_TREND_RULES:
        return 50.0, 200.0
    if rule == "bitgak":
        return 50.0, 150.0
    if rule == "mit22":
        return MIT22_TRAIL_START_PTS, 200.0   # +150pt = 추적 시작 / +200pt = 큰 목표
    return 50.0, 90.0


def build_1h_entry_message(badge: str, grade_1h: str, entry: float, sl: float, sl_pts_1h: float, state: dict,
                           rule: str = "") -> str:
    """1시간봉 진입 알림 문구 — 진입가 + 목표가만 (여유폭 자동 포함 · 매매 로직과 분리된 표시 전용).

    2026-12-06 재호님 요청: 손절은 직접 걸고, 진입 때는 '진입가 + 1·2차 목표가'만 본다.
    본절·추적 손절선 문구는 진입 알림에서 뺀다(추적은 봇 내부에서 그대로, 손절 이동 알림은 별도 스위치).
    """
    sgn = 1.0 if sl < entry else -1.0          # 롱: 손절이 진입가 아래
    base = to_hts(entry, state)                # 목표가는 화면에 보인 진입가 기준(반올림 어긋남 방지)
    rel = lambda pts: fmt_px(base + sgn * pts)
    grade = grade_1h.replace("(길게 추천)", "").replace("(짧게 추천)", "").strip()
    sub = grade + (f" · {rule_kr(rule)}" if rule else "")
    t1, t2 = h1_target_pts(rule)
    return (
        f"{badge} 진입 · 1시간봉 (NQ 1계약)\n"
        f"{sub}\n"
        f"▶ 진입: {fmt_px(base)}\n"
        f"🎯 1차 목표: {rel(t1)} (+{t1:.0f}pt)\n"
        f"🎯 2차 목표: {rel(t2)} (+{t2:.0f}pt)\n"
        f"{MSG_DIV}\n"
        f"{need_margin_line(sl_pts_1h)}\n"
        f"❓ 진입하셨나요?"
    )


def build_1h_sl_move_message(kind: str, dr: str, entry: float, prev_sl: float, new_sl: float,
                             extreme: float, state: dict, trigger_pts: float | None = None) -> str:
    """1H 손절선 이동 알림 (kind: "be" 본절 / "trail" 추적) — 표시 전용.

    HTS에서 할 일(이전 손절 → 새 손절)과 확보된 손익(원화 먼저)을 한눈에 보이게 한다.
    trigger_pts: 본절 발동 수익폭 표시값(빗각 거래는 +50pt, 4종은 +35pt).
    """
    px = lambda p: fmt_px(to_hts(p, state))
    sgn = 1.0 if dr == "LONG" else -1.0
    locked = round_tick(sgn * (new_sl - entry))
    if kind == "be":
        head = f"🛡️ 본절 이동 · 1시간봉 {side_badge(dr)}"
        sub = f"진입 {px(entry)} → +{float(trigger_pts if trigger_pts is not None else H1_BE_TRIGGER_PTS):.0f}pt 도달"
    else:
        head = f"{'📈' if dr == 'LONG' else '📉'} 추적 손절 {'올림' if dr == 'LONG' else '내림'} · 1시간봉 {side_badge(dr)}"
        sub = f"진입 {px(entry)} · {'고점' if dr == 'LONG' else '저점'} {px(extreme)} ({fmt_pts(sgn * (extreme - entry))}pt)"
    return (
        f"{head}\n"
        f"{sub}\n"
        f"{MSG_DIV}\n"
        f"👉 HTS 손절 예약: {px(prev_sl)} → {px(new_sl)}\n"
        f"💰 확보: {krw_approx(locked * PT_KRW)} ({fmt_pts(locked)}pt · 수수료 전)"
    )


def build_1h_night_stop_message(dr: str, entry: float, sl: float, sig: dict, state: dict) -> str:
    """밤 손절선 1줄 — 이동 알림 OFF여도 00:00·01:00에 HTS 예약가를 맞추게 한다.

    백테스트(run_exit_bitgak·run_exit)는 손절선을 23시·00시봉 마감(=00:00·01:00)에만 옮긴다.
    재호님이 그 두 시각에 1줄만 확인해 HTS 예약가를 바꾸면 백테스트와 같은 손절 경로가 된다.
    """
    sgn = 1.0 if dr == "LONG" else -1.0
    lock = round_tick(sgn * (sl - entry))
    rule_txt = rule_kr(sig.get("rule")) or "규칙 미상"
    return (
        f"🛡️ 밤 손절선 · 1시간봉 {side_badge(dr)}\n"
        f"{side_badge(dr)} 1계약 · {rule_txt} · 진입 {fmt_px(to_hts(entry, state))}\n"
        f"{MSG_DIV}\n"
        f"👉 HTS 손절 예약을 {fmt_px(to_hts(sl, state))} 로 맞춰 주세요\n"
        f"💰 확보: {krw_approx(lock * PT_KRW)} ({fmt_pts(lock)}pt · 수수료 전)\n"
        f"(00:00·01:00 1H 손절 이동 창구에만 발송 · 하루 최대 2줄)"
    )


def build_1h_stale_skip_message(dr: str, bar_dt: datetime, close_px: float, live_px: float,
                                atr: float, state: dict) -> str:
    """23:30 진입 폐기 1줄 — 22시봉 신호가 30분 사이 15pt/0.3ATR 이상 벗어나 버려질 때.

    지금은 콘솔에만 찍혀 '신호가 없다'와 '신호가 버려졌다'를 구분할 수 없었다(22:30 브리핑은
    23:30 진입 알림을 약속한다). 폐기 자체는 유지한다 — 폐기 신호를 그 가격에 잡으면
    15년 -6,681만·MDD 1.9배. 2026년 112회/년(주 2회 남짓)으로 하루 1줄을 넘지 않는다.
    """
    gap = float(live_px) - float(close_px)
    sgn = 1.0 if dr == "LONG" else -1.0
    side = "정방향(추격)" if gap * sgn > 0 else "역방향(실패)"
    thr = max(15.0, 0.3 * float(atr))
    return (
        f"⚠️ 23:30 진입 폐기 · 묵은 신호 {side_badge(dr)}\n"
        f"{bar_dt:%H:%M}봉 종가 {fmt_px(to_hts(close_px, state))} → 현재 {fmt_px(to_hts(live_px, state))} "
        f"({fmt_pts(gap)}pt · {side})\n"
        f"규칙: 30분 사이 {thr:.0f}pt 이상 벌어지면 진입하지 않음 · 다음 봉 판정"
    )


def build_1h_exit_message(dr: str, entry: float, exit_px: float, pnl_pts: float, state: dict) -> str:
    """1H 손절·추적 청산 알림 — 3줄: 방향 / 진입→청산 가격 / 원화 순손익(수수료 차감)."""
    net = int(round(float(pnl_pts) * PT_KRW - FEE_KRW))
    return (
        f"🔔 청산 · 1시간봉 {side_badge(dr)}\n"
        f"진입 {fmt_px(to_hts(entry, state))} → 청산 {fmt_px(to_hts(exit_px, state))}\n"
        f"💰 {krw_approx(net)} ({fmt_pts(pnl_pts)}pt)"
    )


# 1H 신규 진입 허용 창구 (KST HHMM, 자정 넘김) = 23:30 ~ 00:59
# 01:00 정각에 마감되는 00시봉 판정은 '1H C안(01시 신규 진입 금지)'으로 제외한다.
H1_ENTRY_WINDOW = (2330, 59)


def h1_window_text() -> str:
    """1H 진입 창구 표시용 문구 (예: "23:30~00:59")."""
    start, end = H1_ENTRY_WINDOW
    return f"{start // 100:02d}:{start % 100:02d}~{end // 100:02d}:{end % 100:02d}"


def in_1h_entry_window(now_kst: datetime) -> bool:
    """1H 신규 진입 창구 여부 — 23:30부터 00:59까지.

    01:00 정각에는 00시봉이 마감되지만 그 봉으로는 진입하지 않는다(C안).
    남은 00시봉 구간에서 진입하면 자는 사이 보호선(본절·추적)까지 못 가고 정리도 못 하므로,
    1H 신규 진입은 23:30 ~ 00:59(= 00시봉 마감 판정 제외)로 제한한다.
    """
    hhmm = now_kst.hour * 100 + now_kst.minute
    start, end = H1_ENTRY_WINDOW
    return hhmm >= start or hhmm <= end


def in_signal_pinch(now_kst: datetime) -> bool:
    """정각 시그널 판정 창구(23:29~23:31 · 23:59~00:01) 여부.

    이 구간에서는 오프셋 갱신·글로벌 바이어스·자동 업데이트 같은 비필수 동기 호출을 건너뛰어
    23:30·00:00 1H 봉 마감 판정이 네트워크 대기 없이 바로 돌게 한다(판정 수식은 그대로).
    """
    hhmm = now_kst.hour * 100 + now_kst.minute
    return (2329 <= hhmm <= 2331) or hhmm == 2359 or hhmm <= 1   # 00:00·00:01 포함


def session_date_kst(now_kst: datetime) -> str:
    """1H 거래일(세션) 키 — KST 08:00에서 하루를 끊는다.

    밤 매매(23:30 진입 → 01:00 정리)가 같은 세션으로 묶이도록 08:00 경계를 쓴다.
    (손익 집계는 별도로 06:00 경계 _sess_date_str 를 쓴다)
    """
    return (now_kst - timedelta(hours=8)).date().isoformat()


def h1_is_protected(sig: dict) -> bool:
    """1H 포지션이 본절 또는 추적 손절로 '보호'된 상태인지.

    본절 이동은 손절선을 진입가 너머(롱 +5pt / 숏 -5pt)로 옮기고, 추적은 그보다 더 멀리 옮긴다.
    따라서 손절선이 진입가 이상(롱) / 이하(숏)이면 보호된 상태다(원 손절선은 진입가 반대편에 있다).
    """
    entry = float(sig.get("entry", 0.0))
    sl = float(sig.get("sl", 0.0))
    return sl >= entry if sig.get("dir") == "LONG" else sl <= entry


def h1_at01_cleanup_due(now_kst: datetime, sig: dict, state: dict) -> bool:
    """01:00 마감 정리(C안)가 필요한 시점인지.

    조건: ① 01:00~07:59 (정리 창구) ② 진입한 세션의 밤 안(08:00에 세션이 바뀜)
          ③ 본절·추적 미도달(미보호) ④ 이 세션에서 아직 정리하지 않음

    ①은 시각(hour)으로 판정한다 — 예전의 `hhmm < 100` 판정은 23:30~23:59(hhmm=2330~2359)를
    '01:00 이후'로 통과시켜, 22시봉(23:30) 진입을 1분 뒤에 청산 알림으로 정리해 버렸다.
    봇이 01:00을 넘겨 꺼져 있다가 08:00 이후에 돌아오면 과거 포지션을 소급 청산하지 않는다
    (그 시점 가격으로 매매일지에 기록하면 실제 체결과 어긋나기 때문 → 대신 1회 경고: h1_missed_at01_warn_due).

    세션 키는 `session_date`가 없으면(옛 상태 파일) `last_1h_trade_date`로 채운다.
    그날 밤 진입이면 날짜가 같으므로 실전 상태에서는 정상 정리되고, 둘 다 비어 있을 때만 건너뛴다.
    """
    if not (1 <= now_kst.hour < 8):   # 01:00~07:59에서만 (23:30~00:59 진입 직후 조기 정리 금지)
        return False
    sd = sig.get("session_date") or state.get("last_1h_trade_date") or ""
    if not sd or session_date_kst(now_kst) != sd:
        return False
    if state.get("last_1h_at01_close_date") == sd:
        return False
    return not h1_is_protected(sig)


def h1_missed_at01_warn_due(now_kst: datetime, sig: dict, state: dict) -> bool:
    """봇이 01:00~07:59 내내 꺼져 있어 미보호 1H 포지션이 남은 채 다음 세션으로 넘어왔는지.

    소급 청산은 하지 않지만(위 h1_at01_cleanup_due 참고), 원 손절선만 걸린 채 추적이 이어지는
    포지션이므로 HTS 포지션을 직접 확인하라는 경고를 세션당 1회 보낸다.
    """
    if h1_is_protected(sig):
        return False          # 본절·추적에 닿은 포지션은 그대로 유지(경고 대상 아님)
    sd = sig.get("session_date") or state.get("last_1h_trade_date") or ""
    if not sd:
        return False          # 어느 세션 포지션인지 알 수 없는 옛 상태 → 경고도 보류
    if state.get("last_1h_at01_close_date") == sd:
        return False          # 이미 01:00 정리를 했던 세션
    if session_date_kst(now_kst) == sd:
        return False          # 아직 그 세션의 밤(01:00~07:59) 안 → 정리 로직이 담당
    return state.get("last_1h_missed_at01_warn_date") != sd


def warn_missed_1h_at01(now_kst: datetime, sig: dict, state: dict) -> None:
    """01:00 정리 누락 경고 — 소급 청산·매매일지 기록 없이 알림만 보내고 포지션 추적은 유지한다."""
    sd = sig.get("session_date") or state.get("last_1h_trade_date") or ""
    dr = sig.get("dir", "")
    rule_txt = rule_kr(sig.get("rule")) or "규칙 미상"
    msg = (
        "⚠️ HTS 포지션을 확인해 주세요 · 01:00 정리 누락\n"
        "밤새 봇이 꺼져 미보호 1H 포지션이 남아 있습니다\n"
        f"{side_badge(dr)} 1계약 · {rule_txt}\n"
        f"{MSG_DIV}\n"
        f"▶ 진입가 {fmt_px(to_hts(float(sig.get('entry', 0.0)), state))}\n"
        f"✖ 손절선 {fmt_px(to_hts(float(sig.get('sl', 0.0)), state))} (본절·추적 미도달)\n"
        f"세션 {sd} (01:00~07:59 봇 꺼짐 → 정리 알림 못 보냄)\n"
        f"{MSG_DIV}\n"
        "소급 청산·매매일지 기록은 하지 않았습니다. 청산은 직접 판단해 주세요(봇은 계속 추적합니다)."
    )
    send_reliable(msg, state)
    state["last_1h_missed_at01_warn_date"] = sd
    save_bot_state(state)
    print(f"[1H 01:00 정리 누락] {now_kst:%m-%d %H:%M} 미보호 포지션 잔존 — HTS 확인 경고 발송")


def close_unprotected_1h_at01(now_kst: datetime, sig: dict, cur_p: float, state: dict) -> None:
    """01:00 마감 정리 — 미보호 1H 포지션을 현재가로 정리하고 알림·매매일지를 남긴다(C안).

    재호님이 직접 청산하는 구조이므로 '지금 청산하세요' 알림을 보내고, 봇 상태의 1H 포지션은
    닫아 같은 포지션으로 손절·추적 알림이 다시 나가지 않게 한다.
    """
    dr = sig["dir"]
    entry = float(sig["entry"])
    sl = float(sig["sl"])
    pnl_pts = round_tick(cur_p - entry) if dr == "LONG" else round_tick(entry - cur_p)
    rule_txt = rule_kr(sig.get("rule")) or "규칙 미상"
    msg = (
        f"⏰ 지금 청산하세요 · 01:00 마감 정리\n"
        f"{side_badge(dr)} 1계약 · {rule_txt}\n"
        f"{MSG_DIV}\n"
        f"진입가 {fmt_px(to_hts(entry, state))} → 현재가 {fmt_px(to_hts(cur_p, state))}\n"
        f"{pnl_net_line(pnl_pts).replace('💰 ', '💰 예상 손익: ', 1)}\n"
        f"✖ 손절 {fmt_px(to_hts(sl, state))} (본절/추적 미도달)\n"
        f"{MSG_DIV}\n"
        f"이유: 01:00(00시봉 마감)까지 본절(+{H1_BE_TRIGGER_PTS:.0f}pt)에 못 가서 밤새 두면 위험\n"
        f"(본절·추적에 닿은 포지션은 이 알림 없이 그대로 유지)\n"
        f"👉 지금 시장가로 청산하세요"
    )
    ok = send_reliable(msg, state)
    log_trade_event("1H_EXIT", dr, cur_p, state, sl_oanda=sl, pnl_pts=pnl_pts, telegram_ok=ok,
                    note=f"01시미보호청산 | rule={sig.get('rule', 'unknown')}")
    state["active_1h_signal"] = None
    state["last_1h_stop_sent"] = None
    state["last_1h_at01_close_date"] = sig.get("session_date") or state.get("last_1h_trade_date") or ""
    save_bot_state(state)
    print(f"[1H 01:00 정리] {now_kst:%m-%d %H:%M} 미보호 포지션 청산 알림 — {dr} {entry:.2f} → {cur_p:.2f} ({pnl_pts:+.2f}pt)")


# ── MIT22 (2026-12-10 · 하이브리드 A) ─────────────────────────────────────────
# 1D 상승추세(EMA20 > EMA60)인 날, 23:00에 22시봉 고점을 MIT 롱 예약가로 미리 알린다.
# 23:30~00:59에 그 가격을 뚫으면 초입 진입(진입가 = 예약가, 손절 = 예약가 - 손절폭),
# 뚫리기 전에 G1 5종 신호가 먼저 나오면 G1 으로 들어가고 예약은 해제한다.
# 보유 중에는 매 1H 봉 마감마다 +30pt→진입+10pt 본절 · +150pt→peak-70pt 추적(01:00 정리 없음).
_MIT22_DAILY_CACHE: dict[str, bool] = {}
_MIT22_DAILY_FAIL_TS: dict[str, float] = {}


def _ema_last(closes: list[float], span: int) -> float | None:
    """EMA(span) 마지막 값 — 봇의 1H EMA20/60 과 같은 점화식(첫 값에서 시작)."""
    if not closes:
        return None
    k = 2.0 / (span + 1.0)
    e = None
    for c in closes:
        e = float(c) if e is None else float(c) * k + e * (1.0 - k)
    return e


def mit22_daily_trend_up(daily_bars: list[dict], session_date: str) -> bool | None:
    """1D 상승추세(EMA20 > EMA60) — '세션 당일 이전에 마감된 일봉'만 쓴다(미래참조·진행 봉 없음).

    백테스트(daily_trend_series)와 같다: 세션 s 의 방향은 s 이전 세션들의 종가로 만든 EMA20/60 으로 판정.
    표본이 60봉 미만이면 None(판단 불가 → 예약하지 않음).
    """
    closes: list[float] = []
    for b in sorted(daily_bars or [], key=lambda x: x["dt"]):
        try:
            if b["dt"].date().isoformat() >= session_date:   # 진행 중(또는 미래) 일봉 제외
                continue
            closes.append(float(b["close"]))
        except (KeyError, TypeError, ValueError):
            continue
    if len(closes) < 60:
        return None
    e20, e60 = _ema_last(closes, 20), _ema_last(closes, 60)
    if e20 is None or e60 is None:
        return None
    return e20 > e60


def mit22_daily_up(session_date: str, state: dict | None = None) -> bool:
    """세션의 1D 상승추세 여부(세션당 1회 조회 후 캐시) — 실패·표본 부족은 False(예약 안 함)."""
    if session_date in _MIT22_DAILY_CACHE:
        return bool(_MIT22_DAILY_CACHE[session_date])
    if time.time() - _MIT22_DAILY_FAIL_TS.get(session_date, 0.0) < DAILY_SR_RETRY_SEC:
        return False
    try:
        daily = fetch_yahoo_bars("1d", 180)
    except Exception as exc:
        _MIT22_DAILY_FAIL_TS[session_date] = time.time()
        print(f"[MIT22] 일봉 조회 실패 — 이번 세션은 예약 없음({type(exc).__name__}: {exc})")
        return False
    up = mit22_daily_trend_up(daily, session_date)
    if up is None:
        _MIT22_DAILY_FAIL_TS[session_date] = time.time()
        print(f"[MIT22] 일봉 표본 부족({len(daily or [])}봉) — 이번 세션은 예약 없음")
        return False
    if len(_MIT22_DAILY_CACHE) > 8:
        _MIT22_DAILY_CACHE.clear()
    _MIT22_DAILY_CACHE[session_date] = bool(up)
    return bool(up)


def h1_atr14_from_bars(bars: list[dict]) -> float:
    """마감 1H 봉 목록의 마지막 봉 ATR14 — 진입 경로와 같은 식(TR 평균 14)."""
    trs: list[float] = []
    for i, b in enumerate(bars):
        c = float(b["close"])
        pc = float(bars[i - 1]["close"]) if i > 0 else c
        trs.append(max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - pc), abs(float(b["low"]) - pc)))
    return sum(trs[-14:]) / min(len(trs), 14) if trs else 0.0


def build_mit22_prealert_message(t: dict, state: dict) -> str:
    """23:00 예약 알림 — HTS에 그대로 걸 수 있는 '예약가·손절가·목표'만."""
    target, sl, sl_pts = float(t["target"]), float(t["sl"]), float(t["sl_pts"])
    px = lambda p: fmt_px(to_hts(p, state))
    tp1, tp2 = h1_target_pts("mit22")
    return (
        "🎯 MIT22 예약 · 1D 상승추세 (NQ 1계약)\n"
        f"{t.get('session_date', '')} 세션 · 22시봉 고점 {px(target)}\n"
        f"{MSG_DIV}\n"
        f"👉 MIT 매수 예약가: {px(target)}\n"
        f"✖ 손절 예약가: {px(sl)} (-{sl_pts:.0f}pt · 약 {int(round(sl_pts * PT_KRW)):,}원)\n"
        f"🎯 목표: +{tp1:.0f}pt(추적 시작) · +{tp2:.0f}pt\n"
        "⏰ 23:30~01:00에 뚫리면 체결 · 01:00까지 안 오면 취소\n"
        "※ 22:30 브리핑에서 건 낮장 지정가(①번)와 같이 걸면 2계약 — 1계약 원칙대로 하나만\n"
        f"{MSG_DIV}\n"
        f"체결 뒤 +{MIT22_BE_TRIGGER_PTS:.0f}pt 가면 손절을 진입가+{MIT22_BE_LOCK_PTS:.0f}pt 로,"
        f" +{MIT22_TRAIL_START_PTS:.0f}pt 부터는 고점-{MIT22_TRAIL_GAP_PTS:.0f}pt 로 봇이 알려드립니다\n"
        f"{need_margin_line(sl_pts)}"
    )


def build_mit22_entry_message(t: dict, entry: float, sl: float, sl_pts: float, state: dict) -> str:
    """MIT22 체결 알림 — 진입·손절·목표(표시 전용, 매매 로직과 분리)."""
    px = lambda p: fmt_px(to_hts(p, state))
    tp1, tp2 = h1_target_pts("mit22")
    return (
        "🎯 MIT22 체결 · 1D 상승추세 (NQ 1계약)\n"
        f"22시봉 고점 {px(float(t['target']))} 돌파\n"
        f"▶ 진입: {px(entry)}\n"
        f"✖ 손절: {px(sl)} (-{sl_pts:.0f}pt · 약 {int(round(sl_pts * PT_KRW)):,}원)\n"
        f"🎯 목표: +{tp1:.0f}pt(추적 시작) · +{tp2:.0f}pt\n"
        f"{MSG_DIV}\n"
        f"+{MIT22_BE_TRIGGER_PTS:.0f}pt 본절(+{MIT22_BE_LOCK_PTS:.0f}pt) · +{MIT22_TRAIL_START_PTS:.0f}pt 추적(고점-{MIT22_TRAIL_GAP_PTS:.0f}pt) — 1시간봉 마감마다\n"
        "❓ 진입하셨나요?"
    )


def send_mit22_prealert(now_kst: datetime, state: dict) -> bool:
    """23:00(22시봉 마감 직후) MIT 롱 예약 알림 — 1일 1회, state['mit22_target'] 저장.

    조건: 평일 · 23:00~23:19 · 1D 상승추세 · 오늘 1H 진입/보유 없음 · 다른 포지션(5m·오일) 없음 · 손실한도 잠금 아님.
    1D 하락/데이터 없음이면 오늘은 예약하지 않는다(last_mit22_date 기록 → 같은 세션 재조회 금지).
    """
    if now_kst.weekday() >= 5:
        return False
    lo, hi = MIT22_PREALERT_HHMM
    hhmm = now_kst.hour * 100 + now_kst.minute
    if not (lo <= hhmm <= hi):
        return False
    s_date = session_date_kst(now_kst)
    if state.get("last_mit22_date") == s_date:
        return False
    if state.get("active_signal") is not None or state.get("active_1h_signal") is not None or _cl_active():
        return False
    if state.get("last_1h_trade_date") == s_date:
        return False
    if _risk_locked(state, now_kst):
        return False
    if not mit22_daily_up(s_date, state):
        state["last_mit22_date"] = s_date
        save_bot_state(state)
        print(f"[MIT22] {s_date} 1D 하락/데이터 없음 — 오늘 밤 예약 없음")
        return False
    try:
        bars, _src = fetch_1h_bars()
    except Exception as exc:
        print(f"[MIT22] 1H 조회 실패 — 다음 루프 재시도({type(exc).__name__}: {exc})")
        return False
    bars = [b for b in bars if b["dt"] + timedelta(hours=1, seconds=3) <= now_kst]
    if len(bars) < 70:
        return False
    last = bars[-1]
    if last["dt"].hour != 22:
        return False          # 22시봉이 아직 마감 전(23:00 정각 3초 포함) → 다음 루프
    target = round_tick(float(last["high"]))
    sl_pts = h1_sl_pts(h1_atr14_from_bars(bars))
    t = {"session_date": s_date, "target": target, "sl_pts": sl_pts,
         "sl": round_tick(target - sl_pts), "bar_dt": last["dt"].isoformat(),
         "created": now_kst.isoformat(), "last_chk": time.time()}
    ok = send_reliable(build_mit22_prealert_message(t, state), state)
    state["mit22_target"] = t
    state["last_mit22_date"] = s_date
    save_bot_state(state)
    print(f"[MIT22] {s_date} 예약 알림 — MIT 롱 {target:.2f} · 손절 {t['sl']:.2f} (-{sl_pts:.0f}pt) · 텔레그램 {'OK' if ok else '지연'}")
    return True


def mit22_target_for_session(now_kst: datetime, state: dict) -> dict | None:
    """이번 세션에 유효한 MIT22 예약이면 dict, 아니면 None."""
    t = state.get("mit22_target")
    if not isinstance(t, dict):
        return None
    if t.get("session_date") != session_date_kst(now_kst):
        return None
    try:
        float(t["target"])
        float(t["sl"])
    except (KeyError, TypeError, ValueError):
        return None
    return t


def mit22_window_start_ts(now_kst: datetime) -> float:
    """이번 세션 23:30(본장 시작)의 epoch — 돌파 판정에서 23:30 이전 꼬리는 보지 않는다."""
    s_date = date.fromisoformat(session_date_kst(now_kst))
    return datetime.combine(s_date, datetime.min.time(), tzinfo=KST).replace(hour=23, minute=30).timestamp()


def enter_mit22(now_kst: datetime, state: dict, t: dict) -> None:
    """MIT22 체결 처리 — 진입가 = 예약가(사용자가 HTS에 건 MIT 지정가), 손절 = 예약가 - 손절폭."""
    s_date = t["session_date"]
    entry = round_tick(float(t["target"]))
    sl_pts = float(t["sl_pts"])
    sl = round_tick(entry - sl_pts)
    src_tag = classify_feed_source(str(state.get("price_source", "oanda")))
    sig_id = str(int(time.time()))
    ok = send_reliable(build_mit22_entry_message(t, entry, sl, sl_pts, state), state,
                       reply_markup=entry_confirm_markup("1h", sig_id))
    log_trade_event("1H_ENTRY", "LONG", entry, state, sl_oanda=sl, telegram_ok=ok,
                    note="rule=mit22 | 22시봉 고점 MIT 롱 돌파 (1D 상승추세)")
    queue_entry_chart("LONG", entry, sl, float(state.get("basis_offset", 43.5)), timeframe="60")
    state["last_1h_trade_date"] = s_date
    state["last_1h_bar"] = t.get("bar_dt", "")
    state["last_1h_stop_sent"] = sl
    state["active_1h_signal"] = {
        "signal_id": sig_id, "dir": "LONG", "entry": entry, "sl": sl, "last_notified_sl": sl,
        "peak": entry, "be_notified": False, "source": src_tag, "is_switch": False, "last_chk": time.time(),
        "rule": "mit22", "session_date": s_date,
        "last_move_bar": now_kst.replace(minute=0, second=0, microsecond=0).isoformat(),
    }
    state["mit22_target"] = None
    save_bot_state(state)
    print(f"[MIT22] {now_kst:%m-%d %H:%M} 체결 — LONG {entry:.2f} · 손절 {sl:.2f} (-{sl_pts:.0f}pt)")


def check_mit22_fill(now_kst: datetime, state: dict) -> bool:
    """23:30~00:59 실시간 돌파 체결 확인 — 예약가 이상이면 즉시 1H 포지션으로 진입 처리."""
    t = mit22_target_for_session(now_kst, state)
    if not t:
        return False
    if not in_1h_entry_window(now_kst):
        return False
    if state.get("active_signal") is not None or state.get("active_1h_signal") is not None or _cl_active():
        return False
    if state.get("last_1h_trade_date") == t["session_date"]:
        return False
    if _risk_locked(state, now_kst):
        return False
    start_ts = mit22_window_start_ts(now_kst)
    since = max(float(t.get("last_chk", start_ts)), start_ts)
    cur_p, bars_1m = _live_price_and_bars(since)
    t["last_chk"] = time.time()
    if cur_p is None:
        state["mit22_target"] = t
        return False
    hi = max([float(b["high"]) for b in bars_1m if b["dt"].timestamp() >= start_ts] + [float(cur_p)])
    if hi < float(t["target"]):
        state["mit22_target"] = t
        return False
    enter_mit22(now_kst, state, t)
    return True


def expire_mit22_target(now_kst: datetime, state: dict) -> bool:
    """01:00 이남·세션 변경 시 MIT22 예약 정리 — 01:00 을 넘긴 미체결 예약은 취소 안내 1줄."""
    t = state.get("mit22_target")
    if not isinstance(t, dict):
        return False
    s_date = session_date_kst(now_kst)
    same = t.get("session_date") == s_date
    expired = same and 1 <= now_kst.hour < 8      # 01:00(00시봉 마감 뒤)부터는 신규 체결 금지
    if not (expired or not same):
        return False
    state["mit22_target"] = None
    if expired:
        try:
            px = fmt_px(to_hts(float(t["target"]), state))
        except (KeyError, TypeError, ValueError):
            px = "-"
        send_reliable(
            "⏰ MIT22 미체결 — 01:00 지났습니다\n"
            f"HTS에 걸어둔 MIT 매수 예약(예약가 {px})을 취소해 주세요\n"
            "오늘 밤 MIT22 예약은 여기서 끝 · 다음 세션 23:00에 다시 알려드립니다",
            state,
        )
    save_bot_state(state)
    print(f"[MIT22] {now_kst:%m-%d %H:%M} 예약 정리 — {'미체결 취소 안내' if expired else '이전 세션 예약 폐기'}")
    return True


# ── 보조 2종 독립 시그널 (2026-12-15 · 재호님 승인 ③안과 함께) ──────────────────
# 전수 탐색(all_ind_work/RESULT.md)에서 '하이브리드 A 순수익'은 못 넘었지만 낙폭이 절반인 두 후보를
# 보조·보험으로 채택했다.
#   ① 30M 켈트너 EMA20/ATR21×3.5 롱 — 종가가 상단밴드 돌파하면 진입 / 하단밴드 아래 마감하면 청산 (SL 없음)
#   ② 4H 스토캐스틱 9/K1/D5 (25→85) 롱 — %K가 %D를 25 미만에서 상향 / 85 초과에서 하향 (%K·%D 교차가 청산)
# 재호님 지시: "포지션은 어차피 내가 하나만 들어가는거니까 상관없지 포지션은 계속 없는것처럼 주도록하고"
#   → 기존 포지션(active_signal · active_1h_signal) 유무와 무관하게 독립 발송하고,
#     같은 봉·같은 세션 중복만 막는다(state['supp_signals'] · _SUPP_LAST_EVAL).
# 창구: 진입봉 시가가 23:30~01:00 KST 안 (탐색 WIN=(23,30,1,0)과 같다) · 세션당 1회
SUPP_ENTRY_WINDOW = (2330, 100)
KELTNER_EMA_P = 20
KELTNER_ATR_P = 21
KELTNER_MULT = 3.5
STOCH_P = 9
STOCH_K_SMOOTH = 1
STOCH_D_SMOOTH = 5
STOCH_OS = 25.0
STOCH_OB = 85.0
SUPP_30M_COUNT = 200           # 30M 봉 요청 수(EMA20·ATR21 워밍업)
SUPP_1H_COUNT_FOR_4H = 400     # 4H 봉은 1H 4개 → 약 100봉 확보
SUPP_KINDS = ("keltner30", "stoch4h")
SUPP_NAME = {"keltner30": "30M 켈트너", "stoch4h": "4H 스토캐스틱"}
SUPP_STATS = {"keltner30": "146건 · 승률 49.3% · PF 2.65 (MTM MDD -2,793만)",
              "stoch4h": "42건 · 승률 92.9% · PF 41.4 (표본 적음 · MTM MDD -2,664만)"}
SUPP_EVAL_GRACE_SEC = 300            # 봉 마감 뒤 이 시간 안에서만 시세를 조회한다(폴링 부담 제한)
_SUPP_LAST_EVAL: dict[str, str] = {}   # kind → 마지막으로 평가한 마감봉(재조회 방지 · 메모리만)


def supp_in_entry_window(dt: datetime) -> bool:
    """보조 시그널 진입 창구 — 진입봉 시가가 23:30~01:00 KST 안인지."""
    if dt is None:
        return False
    hhmm = dt.hour * 100 + dt.minute
    start, end = SUPP_ENTRY_WINDOW
    return hhmm >= start or hhmm <= end


# ── 지표 (순수 파이썬 · 봇의 다른 지표와 같은 점화식) ──
def _ema_series(vals: list[float], span: int) -> list[float]:
    k = 2.0 / (span + 1.0)
    out, e = [], None
    for v in vals:
        e = float(v) if e is None else float(v) * k + e * (1.0 - k)
        out.append(e)
    return out


def _rma_series(vals: list[float], p: int) -> list[float]:
    """Wilder 평활(ATR) = ewm(alpha=1/p) — pandas adjust=False 와 같은 점화식."""
    a = 1.0 / float(p)
    out, e = [], None
    for v in vals:
        e = float(v) if e is None else float(v) * a + e * (1.0 - a)
        out.append(e)
    return out


def _true_ranges(bars: list[dict]) -> list[float]:
    out = []
    for i, b in enumerate(bars):
        h, lo = float(b["high"]), float(b["low"])
        pc = float(bars[i - 1]["close"]) if i > 0 else float(b["close"])
        out.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    return out


def keltner_bands(bars: list[dict], ep: int = KELTNER_EMA_P, ap: int = KELTNER_ATR_P,
                  mult: float = KELTNER_MULT) -> tuple[list[float], list[float], list[float]]:
    """켈트너 밴드 = EMA(ep) ± mult × ATR(ap, Wilder). 반환 (ema, lower, upper)."""
    e = _ema_series([float(b["close"]) for b in bars], ep)
    a = _rma_series(_true_ranges(bars), ap)
    lo = [x - mult * y for x, y in zip(e, a)]
    up = [x + mult * y for x, y in zip(e, a)]
    return e, lo, up


def _sma_of(vals: list[float | None], p: int) -> list[float | None]:
    if p <= 1:
        return list(vals)
    out: list[float | None] = [None] * len(vals)
    for i in range(len(vals)):
        win = vals[i - p + 1:i + 1]
        if len(win) < p or any(v is None for v in win):
            continue
        out[i] = sum(win) / float(p)
    return out


def stochastic_kd(bars: list[dict], p: int = STOCH_P, ks: int = STOCH_K_SMOOTH,
                  ds: int = STOCH_D_SMOOTH) -> tuple[list[float | None], list[float | None]]:
    """스토캐스틱 %K·%D — %K=100×(C-LL(p))/(HH(p)-LL(p)) → K평활 ks → D평활 ds(SMA)."""
    n = len(bars)
    raw: list[float | None] = [None] * n
    for i in range(p - 1, n):
        hh = max(float(b["high"]) for b in bars[i - p + 1:i + 1])
        ll = min(float(b["low"]) for b in bars[i - p + 1:i + 1])
        raw[i] = 100.0 * (float(bars[i]["close"]) - ll) / (hh - ll) if hh > ll else None
    k = _sma_of(raw, ks)
    return k, _sma_of(k, ds)


def resample_4h(bars_1h: list[dict]) -> list[dict]:
    """1H 봉 → 4H 봉 (KST 00·04·08·12·16·20시 시작 · 라벨 = 시작 시각) — 탐색 데이터와 같은 경계."""
    out: list[dict] = []
    for b in bars_1h:
        dt = b["dt"]
        start = dt.replace(hour=(dt.hour // 4) * 4, minute=0, second=0, microsecond=0)
        if out and out[-1]["dt"] == start:
            o = out[-1]
            o["high"] = max(o["high"], float(b["high"]))
            o["low"] = min(o["low"], float(b["low"]))
            o["close"] = float(b["close"])
            o["volume"] = float(o.get("volume", 0.0)) + float(b.get("volume", 0.0))
        else:
            out.append({"dt": start, "open": float(b["open"]), "high": float(b["high"]),
                        "low": float(b["low"]), "close": float(b["close"]),
                        "volume": float(b.get("volume", 0.0))})
    return out


# ── 상태 판정 (마지막 마감봉 기준) ──
def keltner_status(bars: list[dict]) -> dict | None:
    """켈트너 롱 상태 — 상단밴드 상향 돌파(enter) / 하단밴드 하향 이탈(exit)."""
    if len(bars) < max(KELTNER_EMA_P, KELTNER_ATR_P) + 3:
        return None
    e, lo, up = keltner_bands(bars)
    i = len(bars) - 1
    c1, c0 = float(bars[i]["close"]), float(bars[i - 1]["close"])
    return {"close": c1, "ema": e[i], "lower": lo[i], "upper": up[i],
            "enter": c1 > up[i] and c0 <= up[i - 1],
            "exit": c1 < lo[i] and c0 >= lo[i - 1],
            "band_pts": up[i] - lo[i]}


def stoch_status(bars: list[dict]) -> dict | None:
    """4H 스토캐스틱 롱 상태 — %K<25에서 %K/%D 상향(enter) / %K>85에서 하향(exit)."""
    if len(bars) < STOCH_P + STOCH_D_SMOOTH + 2:
        return None
    k, d = stochastic_kd(bars)
    i = len(bars) - 1
    if None in (k[i], d[i], k[i - 1], d[i - 1]):
        return None
    return {"k": k[i], "d": d[i],
            "enter": (k[i] > d[i] and k[i - 1] <= d[i - 1] and k[i] < STOCH_OS),
            "exit": (k[i] < d[i] and k[i - 1] >= d[i - 1] and k[i] > STOCH_OB)}


# ── 조회 (마감봉만) ──
def _supp_bars_30m(now_kst: datetime) -> list[dict]:
    bars, _used = _tv_fetch_timed("30", SUPP_30M_COUNT, TV_SYMBOL)
    if not bars:
        return []
    return [b for b in bars if b["dt"] + timedelta(minutes=30, seconds=3) <= now_kst]


def _supp_bars_4h(now_kst: datetime) -> list[dict]:
    bars, _used = _tv_fetch_timed("60", SUPP_1H_COUNT_FOR_4H, TV_SYMBOL)
    if not bars:
        return []
    b1h = [b for b in bars if b["dt"] + timedelta(hours=1, seconds=3) <= now_kst]
    return [b for b in resample_4h(b1h) if b["dt"] + timedelta(hours=4, seconds=3) <= now_kst]


# ── 알림 문구 ──
def build_supp_signal_message(kind: str, entry: float, st: dict, state: dict, entry_dt: datetime) -> str:
    """보조 시그널 진입 알림 — 포지션·진입 자리·청산 기준만 간결하게(현재 포지션과 무관)."""
    px = lambda p: fmt_px(to_hts(float(p), state))
    name = SUPP_NAME.get(kind, kind)
    if kind == "keltner30":
        body = (f"▶ 진입: {px(entry)} 지금 시장가 (NQ 1계약)\n"
                f"🎯 청산: 30M 종가가 하단밴드 {px(st['lower'])} 아래로 마감하면 정리\n"
                f"🛡️ 손절 없음(밴드 이탈이 청산) · 지금 밴드폭 {st['band_pts']:.0f}pt")
    else:
        body = (f"▶ 진입: {px(entry)} 지금 시장가 (NQ 1계약)\n"
                f"🎯 청산: 4H %K가 %D를 아래로 꺾이면(%K {STOCH_OB:.0f} 위일 때) 정리\n"
                f"🛡️ 손절 없음 · 지금 %K {st['k']:.0f} / %D {st['d']:.0f}")
    return (f"📐 보조 시그널 · {name} 롱\n"
            f"{entry_dt:%m/%d %H:%M} 창구(23:30~01:00) · 독립 시그널(1일 1회 · 다른 포지션과 별개)\n"
            f"{MSG_DIV}\n{body}\n"
            f"📊 검증 {SUPP_STATS.get(kind, '')} — 비중은 작게")


def build_supp_exit_message(kind: str, rec: dict, st: dict, state: dict) -> str:
    """보조 시그널 청산 알림 — 진입 때 잡은 자리가 청산 조건에 닿았을 때 1회."""
    px = lambda p: fmt_px(to_hts(float(p), state))
    name = SUPP_NAME.get(kind, kind)
    entry = float(rec.get("entry", 0.0))
    cur = float(st["close"]) if "close" in st else entry
    gain = cur - entry if entry else 0.0
    why = (f"30M 종가 {px(cur)} → 하단밴드 {px(st['lower'])} 아래"
           if kind == "keltner30" else f"4H %K {st['k']:.0f}가 %D {st['d']:.0f}를 하향(%K {STOCH_OB:.0f} 위)")
    return (f"📐 보조 청산 · {name} 롱\n"
            f"{why}\n"
            f"{MSG_DIV}\n"
            f"진입 {px(entry)} → 지금 {px(cur)} ({fmt_pts(gain)}pt)\n"
            "보유 중이면 정리하세요 (봇은 포지션을 잡지 않습니다)")


# ── 실행 루프 ──
def _supp_closed_bar_start(now_kst: datetime, minutes: int) -> datetime:
    """now 기준으로 가장 최근에 '마감된' 봉의 시작 시각 — KST 자정 경계(30M·4H 봉과 같은 정렬).

    KST 는 UTC+9 라 4시간 봉은 UTC 기준으로 자르면 3시간 어긋난다 → 자정からの 경과분으로 계산한다.
    """
    since_midnight = now_kst.replace(second=0, microsecond=0) - now_kst.replace(hour=0, minute=0, second=0, microsecond=0)
    mins = int(since_midnight.total_seconds() // 60)
    start = (mins // minutes) * minutes - minutes
    return now_kst.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=start)


def process_supp_signals(now_kst: datetime, state: dict) -> None:
    """보조 2종 독립 시그널 — 기존 포지션과 무관하게 진입/청산 1줄씩 보낸다.

    진입: 새로 마감된 봉의 다음 봉 시가(=진입 시각)가 23:30~01:00 안일 때, 세션당 1회.
    청산: 이 시그널로 보낸 진입이 state 에 열려 있으면 이후 마감봉에서 청산 조건이 뜰 때 1회.
    같은 마감봉 재평가는 _SUPP_LAST_EVAL 로 막고, 발송 성공 때만 state 를 갱신해 실패 시 다음 주기에 재시도한다.
    """
    supp = state.get("supp_signals")
    if not isinstance(supp, dict):
        supp = state["supp_signals"] = {}
    for kind, mins in (("keltner30", 30), ("stoch4h", 240)):
        rec = supp.get(kind) if isinstance(supp.get(kind), dict) else {}
        # 봉 마감 직후 SUPP_EVAL_GRACE_SEC 안에서만 조회한다(30초마다 시세를 다시 받지 않게).
        closed_start = _supp_closed_bar_start(now_kst, mins)
        if (now_kst - (closed_start + timedelta(minutes=mins))).total_seconds() > SUPP_EVAL_GRACE_SEC:
            continue
        if _SUPP_LAST_EVAL.get(kind) == closed_start.isoformat():
            continue
        try:
            bars = _supp_bars_30m(now_kst) if kind == "keltner30" else _supp_bars_4h(now_kst)
            st = keltner_status(bars) if (bars and kind == "keltner30") else (stoch_status(bars) if bars else None)
        except Exception as exc:
            print(f"[보조 시그널 {kind} 계산 오류] {exc}")
            continue
        if not bars or st is None:
            continue
        last = bars[-1]
        if last["dt"] != closed_start:
            continue          # 방금 마감한 봉이 아직 시세에 안 들어옴 → 다음 주기에 재시도
        bar_key = last["dt"].isoformat()
        bar_len = timedelta(minutes=30) if kind == "keltner30" else timedelta(hours=4)
        entry_dt = last["dt"] + bar_len
        session = session_date_kst(entry_dt)
        want_entry = (st.get("enter") and supp_in_entry_window(entry_dt) and rec.get("date") != session
                      and (now_kst - entry_dt).total_seconds() <= 600.0)   # 재시작·장지연으로 낡은 진입 금지
        open_ref = bool(rec.get("open")) and rec.get("bar") and last["dt"].isoformat() > str(rec.get("bar"))
        want_exit = bool(st.get("exit")) and open_ref
        if not (want_entry or want_exit):
            continue
        if want_entry:
            cur = fetch_latest_price()
            entry = float(cur if cur is not None else st.get("close", last["close"]))
            ok = send_reliable(build_supp_signal_message(kind, entry, st, state, entry_dt), state)
            if ok:
                _SUPP_LAST_EVAL[kind] = bar_key
                supp[kind] = {"date": session, "bar": bar_key, "entry": round(entry, 2),
                              "signal_at": now_kst.isoformat(), "open": True}
                state["supp_signals"] = supp
                save_bot_state(state)
                print(f"[보조 시그널] {now_kst:%m-%d %H:%M} {kind} 롱 진입 알림 {entry:.2f}")
            continue
        ok = send_reliable(build_supp_exit_message(kind, rec, st, state), state)
        if ok:
            _SUPP_LAST_EVAL[kind] = bar_key
            rec = dict(rec)
            rec.update({"open": False, "exit_at": now_kst.isoformat(), "exit_bar": bar_key})
            supp[kind] = rec
            state["supp_signals"] = supp
            save_bot_state(state)
            print(f"[보조 시그널] {now_kst:%m-%d %H:%M} {kind} 청산 알림")


def process_1h_dayswing(now_kst: datetime, state: dict) -> None:
    expire_mit22_target(now_kst, state)     # 01:00 넘긴 MIT22 예약은 신규 체결 금지·정리
    sig1h = state.get("active_1h_signal")
    if sig1h is not None:
        # 규칙별 보호 수치와 이동 창구를 쓴다(G1 · 2026-12-06 → ③안 2026-12-15).
        #   추세형 3종(larry·prevday_break·donchian_55) = 200/200/50 오버나잇
        #   빗각 = 150/70/50 오버나잇, 그 밖(daily_sr·ema20_pullback) = +90/70 + 01:00 정리
        ex = h1_exit_params(sig1h.get("rule"))
        be_trig, be_lock, tr_start, tr_gap = ex["be"], ex["lock"], ex["start"], ex["gap"]
        overnight_rule = not ex["at01"]
        # 01:00~07:59 내내 봇이 꺼져 있었으면 미보호 포지션이 그대로 남는다 →
        # 소급 청산·기록은 하지 않되 HTS 확인 경고를 세션당 1회 보낸다(포지션 추적은 계속).
        # 오버나잇 규칙(추세형 3종·빗각)은 밤새 보유가 정상이므로 이 경고 대상이 아니다.
        if (not overnight_rule) and h1_missed_at01_warn_due(now_kst, sig1h, state):
            warn_missed_1h_at01(now_kst, sig1h, state)
        # 현재가와 직전 확인 이후 1분봉(꼬리 확인용)을 1회 수집으로 함께 구한다
        cur_p, bars_1m = _live_price_and_bars(float(sig1h.get("last_chk", time.time() - 60.0)))
        if cur_p is None:
            return
        dr = sig1h["dir"]
        entry = float(sig1h["entry"])
        last_notified_sl = float(sig1h.get("last_notified_sl", sig1h["sl"]))
        # 표시용: 사용자가 HTS에 마지막으로 걸어 둔 손절(본절 알림 후면 본절가) — 판정에는 쓰지 않음
        _be_px = round_tick(entry + be_lock) if dr == "LONG" else round_tick(entry - be_lock)
        _told_sl = last_notified_sl
        if sig1h.get("be_notified"):
            _told_sl = max(_told_sl, _be_px) if dr == "LONG" else min(_told_sl, _be_px)
        sig1h["last_chk"] = time.time()
        # 손절선은 1H 봉이 마감될 때만 옮긴다(백테스트 run_exit·run_exit_bitgak 과 같은 순서:
        # 그 봉 안에서는 손절 먼저 → 봉 마감 고점으로 본절·추적 이동). 2026-12-06 실전·백테스트 일치화.
        res = h1_track_update(sig1h, now_kst, cur_p, bars_1m)
        _mit22 = sig1h.get("rule") == "mit22"
        for kind, prev_sl, new_sl in res["moves"]:
            # 손절선 이동 자체는 스위치와 무관하게 위 h1_track_update 가 이미 sig1h["sl"] 에 반영했다.
            # 여기서는 텔레그램 발송만 스위치로 막는다(기본 OFF = 청산 알림만 받기).
            # MIT22 는 손절선 이동이 승률의 핵심이라 스위치와 무관하게 1줄 알림을 보낸다(사용자가 HTS 예약가를 바꿔야 함).
            if kind == "trail":
                if abs(new_sl - last_notified_sl) >= 10.0:
                    sig1h["last_notified_sl"] = new_sl
                    if _mit22 or ENABLE_1H_SL_MOVE_ALERTS:
                        send_reliable(build_1h_sl_move_message("trail", dr, entry, _told_sl, new_sl, sig1h["peak"], state), state)
            elif not sig1h.get("be_notified", False):
                sig1h["be_notified"] = True
                if _mit22 or ENABLE_1H_SL_MOVE_ALERTS:
                    send_reliable(build_1h_sl_move_message("be", dr, entry, _told_sl, new_sl, sig1h["peak"], state,
                                                           trigger_pts=be_trig), state)
        hit = res["exit_px"] is not None
        # 01:00 정리 대상(미보호 daily_sr)이면 밤 손절선 대신 '지금 청산하세요'만 보낸다(서로 모순되는 지시 방지)
        _cleanup_due = (not overnight_rule) and h1_at01_cleanup_due(now_kst, sig1h, state)
        # 이동 알림 OFF여도 00:00·01:00(백테스트 손절 이동 창구)에는 HTS 손절선 1줄만 보낸다.
        if (not hit) and (not _cleanup_due) and now_kst.hour in (0, 1) and now_kst.minute <= 10:
            _sl_now = float(sig1h["sl"])
            _prev_sent = state.get("last_1h_stop_sent")
            if _prev_sent is None or abs(_sl_now - float(_prev_sent)) >= 1.0:
                send_reliable(build_1h_night_stop_message(dr, entry, _sl_now, sig1h, state), state)
                state["last_1h_stop_sent"] = _sl_now
                save_bot_state(state)
        if hit:
            cur_p = float(res["exit_px"])   # 손절 예약가(갭이면 그 1분봉 시가)로 기록 — HTS 예약 체결과 같은 기준
            pnl_pts = round_tick(cur_p - entry) if dr == "LONG" else round_tick(entry - cur_p)
            log_trade_event("1H_EXIT", dr, cur_p, state, sl_oanda=float(sig1h["sl"]), pnl_pts=pnl_pts, telegram_ok=True,
                            note=f"rule={sig1h.get('rule', 'unknown')}")
            send_reliable(build_1h_exit_message(dr, entry, cur_p, pnl_pts, state), state)
            state["active_1h_signal"] = None
            state["last_1h_stop_sent"] = None
        elif _cleanup_due:
            # C안: 01:00까지 본절·추적 보호가 없던 1H 포지션은 세션당 1회 정리 알림 + 기록
            # (오버나잇 규칙(추세형 3종·빗각)은 01:00 정리 없이 손절 예약만 걸고 밤새 유지)
            close_unprotected_1h_at01(now_kst, sig1h, cur_p, state)   # 상태 저장 포함
            return
        else:
            state["active_1h_signal"] = sig1h
        save_bot_state(state)
        return

    # 재호님 실전 원칙: 낮장 신규 진입 완전 차단, 실전 매매 창구 23:30 ~ 01:00 KST 전용 (COLLABORATION.md 4-2)
    # 1H 신규 진입은 C안으로 23:30 ~ 00:59 (01:00 정각 00시봉 판정 제외)
    kst_hhmm = now_kst.hour * 100 + now_kst.minute
    s_date = session_date_kst(now_kst)
    _brief_due = (
        now_kst.weekday() < 5 and 2230 <= kst_hhmm <= 2320 and state.get("last_2230_brief_date") != s_date
        and time.time() - float(state.get("last_2230_try_ts", 0.0)) >= 60.0
    )
    if _brief_due:
        _blk, _blk_name, _ = get_macro_status(now_kst)  # 8:30 ET 지표 발표 직전~직후엔 보류
        if _blk or to_et(now_kst).strftime("%Y-%m-%d") in US_MARKET_HOLIDAYS:
            _brief_due = False
    if _brief_due:
        state["last_2230_try_ts"] = time.time()  # 성공 후에만 date 기록 -> 실패 시 60초 간격 재시도
        save_bot_state(state)
        try:
            bars_a, src_a = fetch_1h_bars()
            bars_a = [b for b in bars_a if b["dt"] + timedelta(hours=1, seconds=3) <= now_kst]
            if len(bars_a) >= 70:
                compute_indicators(bars_a)
                last_a = bars_a[-1]
                e20a = float(last_a["ema20"])
                e60a = float(last_a["ema60"])
                adx_a = float(last_a.get("adx", 0.0))
                st_a = int(last_a.get("supertrend_dir", 1))
                trs_a = [
                    max(float(ba["high"]) - float(ba["low"]), abs(float(ba["high"]) - float(bars_a[idx_a - 1]["close"])), abs(float(ba["low"]) - float(bars_a[idx_a - 1]["close"])))
                    for idx_a, ba in enumerate(bars_a) if idx_a > 0
                ]
                atr_a = sum(trs_a[-14:]) / min(len(trs_a), 14)
                sl_d = min(90.0, max(45.0, round(atr_a * 1.1)))   # 낮장(1H EMA60) 기존 손절폭 유지
                sl_1h = h1_sl_pts(atr_a)                            # G1 1H 규칙(래리·추세) 손절 하한 30pt
                view_a = state if _is_cfd(src_a) else {**state, "basis_offset": 0.0}
                want_dir = 1 if e20a > e60a else -1
                # 🌙 낮장 포지션 (하루 1회, 11개월 낮장 승률 60.0% · +3,674만 원 1등: 1H EMA60 + ST)
                _c_a = float(last_a["close"])
                _side_ok = (_c_a > e60a) if want_dir == 1 else (_c_a < e60a)
                day_active = False
                if st_a == want_dir and _side_ok and abs(_c_a - e60a) <= 1.5 * atr_a:
                    day_active = True
                    day_side = "🟢 롱" if want_dir == 1 else "🔴 숏"
                    day_sl = (e60a - sl_d) if want_dir == 1 else (e60a + sl_d)
                    # 목표 0.5R — 15년 검증(2026-12-07, 359~380건): 1.5R은 기대값 +1,548만·MDD -3,911만·승률 43.2%,
                    # 0.5R은 +6,519만·MDD -1,200만·승률 68.9%. 목표를 줄일수록 승률·순손익↑ MDD↓(단조).
                    day_tp = (e60a + 0.5 * sl_d) if want_dir == 1 else (e60a - 0.5 * sl_d)
                    # 2026-12-08 문구 개편: '무엇을·얼마에·언제까지'를 한 줄씩, 원화 손실까지 붙인다(로직 불변)
                    day_head = f"① 잘 때 걸어둘 예약 (1H EMA60 {day_side})"
                    day_body = (
                        f"▶ {fmt_px(to_hts(e60a, view_a))} 오면 {'매수' if want_dir == 1 else '매도'} 체결\n"
                        f"🎯 익절 {fmt_px(to_hts(day_tp, view_a))} (+{0.5 * sl_d:.0f}pt) · "
                        f"✖ 손절 {fmt_px(to_hts(day_sl, view_a))} (-{sl_d:.0f}pt, 약 {int(round(sl_d * PT_KRW)):,}원)\n"
                        f"⏰ {'금요일이라 토 07:00 전 취소' if now_kst.weekday() == 4 else '내일 밤 22:00까지 안 오면 취소'}"
                    )
                elif st_a == want_dir:
                    day_head = "① 잘 때 걸어둘 예약 (1H EMA60): 없음"
                    day_body = "⏸️ 관망 (EMA60 지정가가 현재가와 너무 멀거나 방향 불일치)"
                else:
                    day_head = "① 잘 때 걸어둘 예약 (1H EMA60): 없음"
                    day_body = "⏸️ 관망 (추세·슈퍼트렌드 불일치)"

                # ⚡ 본장용 1순위 (1년 수익률 1등: 1H 래리돌파)
                # 실전 래리는 1H 봉 '종가' 판정 → 브리핑 가격은 22시봉 종가 기준선이다(장중 돌파 예약은 PR #4로 기각).
                prev_rng_a = float(last_a["high"]) - float(last_a["low"])
                cur_open_a = float(bars_a[-1]["close"])
                l_side = "🟢 롱" if st_a == 1 else "🔴 숏"
                l_rel = "위로" if st_a == 1 else "아래로"
                l_ep = cur_open_a + 0.5 * prev_rng_a if st_a == 1 else cur_open_a - 0.5 * prev_rng_a
                l_head = f"② 23:30 본장 보고 들어갈 자리 (래리 {l_side} 대기)"
                l_body = (f"▶ 22시봉이 {fmt_px(to_hts(l_ep, view_a))} {l_rel} 끝나면 23:30 알림\n"
                          f"✖ 손절 약 -{sl_1h:.0f}pt (약 {int(round(sl_1h * PT_KRW)):,}원)")
                if "larry" not in H1_RULES:
                    l_head = "② 23:30 본장 보고 들어갈 자리 (래리): 없음"
                    l_body = "⏸️ 래리 규칙 OFF (H1_RULES) — 오늘 밤 래리 신호 없음"
                sw_line, lg_line = "없음", "없음"
                sw_s = lg_s = None
                try:
                    import nasdaq_swing_long as swl
                    db_a = swl.fetch_yahoo_bars("1d", "1y")
                    wb_a = swl.fetch_yahoo_bars("1wk", "3y")
                    sw_s = swl.evaluate_swing_signal(db_a) if db_a else None
                    lg_s = swl.evaluate_long_signal(wb_a) if wb_a else None
                    if sw_s:
                        ic = "🟢 롱" if sw_s["side"] == "LONG" else "🔴 숏"
                        _sw_krw = int(round(float(sw_s["sl_dist"]) * PT_KRW))
                        sw_line = (f"{ic}\n▶ 지정가 {fmt_px(sw_s['limit_entry'])} · ✖ 손절 {fmt_px(sw_s['sl'])}"
                                   f" (-{float(sw_s['sl_dist']):.0f}pt, 약 {_sw_krw:,}원)")
                    if lg_s:
                        ic = "🟢 롱" if lg_s["side"] == "LONG" else "🔴 숏"
                        _lg_pts = abs(float(lg_s["limit_entry"]) - float(lg_s["sl_ref"]))
                        lg_line = (f"{ic}\n▶ 진입 {fmt_px(lg_s['limit_entry'])} · ✖ 방어선 {fmt_px(lg_s['sl_ref'])}"
                                   f" (-{_lg_pts:.0f}pt, 약 {int(round(_lg_pts * PT_KRW)):,}원)")
                except Exception:
                    pass
                extra_sw = ""
                if sw_line != "없음":
                    extra_sw += f"\n\n③ 일봉 스윙 {sw_line}"
                if lg_line != "없음":
                    extra_sw += f"\n\n{'④' if sw_line != '없음' else '③'} 주봉 장기 {lg_line}"
                # 이 밤에 실제로 열려 있는 자리 (번호, 손절폭 pt) — 하단 '선택 가이드'용
                # ※ margin_block·night_exposure_block 함수는 다른 곳에서 쓰므로 그대로 남긴다(22:30은 새 가이드 사용).
                _seats = []
                if day_active:
                    _seats.append(("①", "낮장(1H EMA60)", float(sl_d)))
                if "larry" in H1_RULES:
                    _seats.append(("②", "본장 돌파(래리)", float(sl_1h)))
                if sw_s:
                    _seats.append(("③", "일봉 스윙", float(sw_s["sl_dist"])))
                if lg_s:
                    _seats.append(("④" if sw_s else "③", "주봉 장기",
                                   abs(float(lg_s["limit_entry"]) - float(lg_s["sl_ref"]))))
                _guide = ["💡 오늘 밤 선택 가이드",
                          "· 23:30 본장 볼 거면 → ①번 걸지 말고 ②번 알림만 대기",
                          "· 바로 잘 거면 → ①번만 예약 걸고 취침 (②번 무시)"]
                if len(_seats) >= 2:
                    _tot_pt = sum(p for _, _, p in _seats)
                    _nums = "·".join(n for n, _, _ in _seats)
                    _word = "둘 다" if len(_seats) == 2 else "전부"
                    _guide.append(f"⚠️ 1계약 원칙: {_nums} 동시 진입 금지 ({_word} 손절 시 -{_tot_pt:.0f}pt, "
                                  f"약 {int(round(_tot_pt * PT_KRW)):,}원)")
                elif len(_seats) == 1:
                    _guide.append("⚠️ 1계약 원칙 유지")
                else:
                    _guide.append("⚠️ 오늘 밤 걸 자리 없음 — 그냥 주무세요")
                _guide_txt = "\n".join(_guide)
                _low_note = ""
                _lw = state.get("low_watch")
                if _lw:
                    # 5분봉으로 사후 판정(하루 = 300봉). 실패하면 1H 봉으로 근사 판정.
                    _lv_bars, _ = _tv_fetch_timed("5", 300, TV_SYMBOL)
                    _lr = check_low_order_result(_lv_bars or bars_a, _lw)
                    if _lr["state"] in ("unfilled", "closed"):
                        _low_note = low_order_result_line(_lr) + "\n\n"
                        state["low_watch"] = None
                    # filled(진행 중)는 조용히 추적 지속 — 매일 같은 줄을 반복하지 않는다
                msg_2230 = (
                    f"🌙 22:30 자기 전 브리핑 (딱 1개만 선택!)\n\n"
                    f"{_low_note}{day_head}\n{day_body}\n\n"
                    f"{l_head}\n{l_body}{extra_sw}\n"
                    f"{MSG_DIV}\n{_guide_txt}"
                )
                _d_key = to_et(now_kst).strftime("%Y-%m-%d")
                _evs = list(_DYNAMIC_MACRO_EVENTS.get(_d_key, [])) + ([MACRO_EVENTS_ET[_d_key]] if _d_key in MACRO_EVENTS_ET else [])
                for _e in _evs:
                    msg_2230 += f"\n⚠️ 오늘 {_e.get('name', '주요 지표')} — 낮장 지정가 보유 시 주의"
                send_reliable(msg_2230, state)
                # 오늘 밤 낮장 자리를 다음 브리핑에서 결과 확인할 수 있게 남긴다(주문을 실제로 걸었는지는 재호님만 안다).
                state["low_watch"] = ({"created": now_kst.isoformat(),
                                      "until": low_order_until(now_kst).isoformat(),
                                      "side": ("LONG" if want_dir == 1 else "SHORT"),
                                      "limit": round(float(e60a), 2), "sl": round(float(day_sl), 2),
                                      "tp": round(float(day_tp), 2)} if day_active else None)
                state["last_2230_brief_date"] = s_date
                save_bot_state(state)
        except Exception:
            pass

    # MIT22(하이브리드 A): 23:00(22시봉 마감 직후) 1D 상승추세면 MIT 롱 예약가를 미리 알린다.
    send_mit22_prealert(now_kst, state)

    if not in_1h_entry_window(now_kst):
        return
    if _risk_locked(state, now_kst):
        return  # 일일·주간 손실한도 잠금 중: 신규 진입 보류(보유 포지션 추적은 위에서 이미 처리)
    if state.get("last_1h_trade_date") == s_date:
        return
    if state.get("active_signal") is not None or _cl_active():
        return  # 1계약 고정: 5분봉 포지션(또는 오일 포지션)이 있으면 1H 신규 진입 보류
    # MIT22(하이브리드 A): 23:00 예약가를 뚫었으면 즉시 진입 — G1 판정보다 먼저 본다.
    if check_mit22_fill(now_kst, state):
        return
    bars, feed_src = fetch_1h_bars()
    bars = [b for b in bars if b["dt"] + timedelta(hours=1, seconds=3) <= now_kst]
    if len(bars) < 70 or (now_kst - bars[-1]["dt"]).total_seconds() > 7800:
        return
    e20 = e60 = None
    k20, k60 = 2.0 / 21.0, 2.0 / 61.0
    trs_1h = []
    for idx_b, b in enumerate(bars):
        c = b["close"]
        e20 = c if e20 is None else c * k20 + e20 * (1.0 - k20)
        e60 = c if e60 is None else c * k60 + e60 * (1.0 - k60)
        b["ema20"], b["ema60"] = e20, e60
        pc_b = float(bars[idx_b - 1]["close"]) if idx_b > 0 else float(c)
        tr_b = max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - pc_b), abs(float(b["low"]) - pc_b))
        trs_1h.append(tr_b)
        b["atr14"] = sum(trs_1h[-14:]) / min(len(trs_1h), 14)
    day_hl, cur_d, hi, lo = {}, None, -1e9, 1e9
    for b in bars:
        sd = (b["dt"] - timedelta(hours=8)).date()
        if cur_d != sd:
            if cur_d is not None:
                day_hl[cur_d] = (hi, lo)
            cur_d, hi, lo = sd, b["high"], b["low"]
        else:
            hi, lo = max(hi, b["high"]), min(lo, b["low"])
    if cur_d is not None:
        day_hl[cur_d] = (hi, lo)
    ds = sorted(day_hl.keys())
    if len(ds) < 2:
        return
    prev_hi, prev_lo = day_hl[ds[-2]]
    last, prev = bars[-1], bars[-2]
    # 1H 선행 예고: 1H EMA20 도달 25pt 전 미리 지정가 예약 안내 (하루 1회)
    if state.get("last_1h_prealert_date") != s_date and "ema20_pullback" in H1_RULES:
        live_1h = fetch_latest_price(prefer_source=feed_src)
        if live_1h is not None:
            e20_1h, e60_1h = float(last["ema20"]), float(last["ema60"])
            atr_1h = float(last.get("atr14", 55.0))
            dyn_sl_p = h1_sl_pts(atr_1h)
            view_1h = state if _is_cfd(feed_src) else {**state, "basis_offset": 0.0}
            if e20_1h > e60_1h and 0.0 < (live_1h - e20_1h) <= 25.0:
                state["last_1h_prealert_date"] = s_date
                save_bot_state(state)
                sl_p = round_tick(e20_1h - dyn_sl_p)
                send_reliable(
                    f"📡 [1시간봉 데이스윙 · 사전 예고] 🟢 롱 예약 대기\n"
                    f"👉 예약 지정가: {to_hts(e20_1h, view_1h)} (1H EMA20 · 현재 {live_1h - e20_1h:.1f}pt 남음)\n"
                    f"💰 현재가: {to_hts(live_1h, view_1h)}\n"
                    f"🛡️ 손절: {to_hts(sl_p, view_1h)} (-{dyn_sl_p:.0f}pt)\n"
                    f"🎯 목표: +50pt (짧게) · +150pt (길게)\n"
                    f"{need_margin_line(dyn_sl_p)}",
                    state,
                )
            elif e20_1h < e60_1h and 0.0 < (e20_1h - live_1h) <= 25.0:
                state["last_1h_prealert_date"] = s_date
                save_bot_state(state)
                sl_p = round_tick(e20_1h + dyn_sl_p)
                send_reliable(
                    f"📡 [1시간봉 데이스윙 · 사전 예고] 🔴 숏 예약 대기\n"
                    f"👉 예약 지정가: {to_hts(e20_1h, view_1h)} (1H EMA20 · 현재 {e20_1h - live_1h:.1f}pt 남음)\n"
                    f"💰 현재가: {to_hts(live_1h, view_1h)}\n"
                    f"🛡️ 손절: {to_hts(sl_p, view_1h)} (-{dyn_sl_p:.0f}pt)\n"
                    f"🎯 목표: +50pt (짧게) · +150pt (길게)\n"
                    f"{need_margin_line(dyn_sl_p)}",
                    state,
                )
    if last["dt"].isoformat() == state.get("last_1h_bar"):
        return
    # 넓은 꼬리봉 차단 (2026-12-16): 이 봉이 휩쏘 봉이면 G1 진입만 건너뛴다.
    #   MIT22 예약·체결(check_mit22_fill)은 위에서 이미 처리됐고 여기서 손대지 않는다.
    #   차단은 스팸이 되지 않게 알림 없이 로그로만 남기고, 봉은 소비 처리해 다음 루프 재판정을 막는다.
    _atr_ww = float(last.get("atr14", 55.0))
    if wide_wick_block(last, _atr_ww):
        state["last_1h_bar"] = last["dt"].isoformat()
        save_bot_state(state)
        _rng_ww = float(last["high"]) - float(last["low"])
        _body_ww = abs(float(last["close"]) - float(last["open"]))
        print(f"[넓은 꼬리봉 차단] {last['dt']:%m-%d %H:%M} 봉 폭 {_rng_ww:.1f}pt ≥ {WIDE_WICK_RANGE_ATR}×ATR {_atr_ww:.1f}"
              f" · 몸통 {_body_ww:.1f}pt ≤ {WIDE_WICK_BODY_RATIO}×폭 {_rng_ww * WIDE_WICK_BODY_RATIO:.1f} — G1 진입 건너뜀")
        return
    c, pc = last["close"], prev["close"]
    sig_dir = None
    reason_1h = "전일 고·저점 돌파 + 1시간봉 20/60EMA 추세"
    rule_1h = "prevday_break"   # 진입 규칙 식별자(매매일지 note) — 규칙별 성적 분리 판정용
    _atr_1h = float(last.get("atr14", 55.0))
    _bs_ctx: dict = {}

    def _bottom_short_blocked(side_: str) -> bool:
        """바닥 숏 차단 — 20세션 저가 위 3×ATR 이내 SHORT 는 버리고 다음 규칙으로 넘어간다."""
        if side_ != "SHORT":
            return False
        if "lows" not in _bs_ctx:
            _bs_ctx["lows"] = h1_bottom_short_levels(now_kst, s_date)
        return h1_bottom_short_blocked(side_, float(c), float(last["low"]), _atr_1h, _bs_ctx["lows"])

    def _rule_signal(name: str):
        """name 규칙의 i 봉 마감 판정 — (방향, 사유) 또는 None. 과거·현재 마감 봉만 쓴다."""
        if name == "prevday_break":
            if pc <= prev_hi and c > prev_hi and last["ema20"] > last["ema60"]:
                return "LONG", "전일 고·저점 돌파 + 1시간봉 20/60EMA 추세"
            if pc >= prev_lo and c < prev_lo and last["ema20"] < last["ema60"]:
                return "SHORT", "전일 고·저점 돌파 + 1시간봉 20/60EMA 추세"
            return None
        if name == "ema20_pullback":
            if last["ema20"] > last["ema60"] and float(last["low"]) <= last["ema20"] + 15.0 and c > last["ema20"] and c > float(last["open"]):
                return "LONG", "🧬 EMA20 지지 반등 (EMA20>60 추세 눌림)"
            if last["ema20"] < last["ema60"] and float(last["high"]) >= last["ema20"] - 15.0 and c < last["ema20"] and c < float(last["open"]):
                return "SHORT", "🧬 EMA20 저항 반락 (EMA20<60 추세 반락)"
            return None
        if name == "daily_sr":
            hh_d, hl_d = get_past_daily_sr_levels(ds[-1])
            _off_sr = float(state.get("basis_offset", 0.0))  # Yahoo(CME) 레벨 -> OANDA 가격 공간
            hh_d = [x - _off_sr for x in hh_d]
            hl_d = [x - _off_sr for x in hl_d]
            got = None
            if hl_d and any(last["low"] <= lv + 20 and c > lv and c > last["open"] and (c - last["open"]) >= 15 for lv in hl_d):
                got = ("LONG", "과거 일봉 주요 지지선 반등 + 1시간봉 양봉")
            elif hh_d and any(last["high"] >= lv - 20 and c < lv and c < last["open"] and (last["open"] - c) >= 15 for lv in hh_d):
                got = ("SHORT", "과거 일봉 주요 저항선 반락 + 1시간봉 음봉")
            if got is not None and h1_trendline_blocks(got[0], h1_trendline_state(bars)):
                # 빗각 역추세 차단: 상승 빗각 아래 롱 / 하락 빗각 위 숏은 daily_sr 만 버리고 다음 규칙으로
                _edge = "상승 빗각 아래" if got[0] == "LONG" else "하락 빗각 위"
                print(f"[daily_sr 차단] {got[0]} 신호 — 1H {_edge} 종가 {c:.1f} (역추세 빗각)")
                return None
            return got
        if name == "larry":
            compute_indicators(bars)
            st_1h = int(bars[-1].get("supertrend_dir", 1))
            prev_rng_1h = float(prev["high"]) - float(prev["low"])
            if c > float(last["open"]) + 0.5 * prev_rng_1h and st_1h == 1:
                return "LONG", "⚡ 래리 윌리엄스 1H 변동성 돌파 + 슈퍼트렌드 롱"
            if c < float(last["open"]) - 0.5 * prev_rng_1h and st_1h == -1:
                return "SHORT", "⚡ 래리 윌리엄스 1H 변동성 돌파 + 슈퍼트렌드 숏"
            return None
        if name == "bitgak":
            _bg_dir = bitgak_signal(bars)
            if _bg_dir:
                return _bg_dir, ("📐 상태형 앵커 빗각 — 하락 빗각 돌파 후 선 위 유지" if _bg_dir == "LONG"
                                 else "📐 상태형 앵커 빗각 — 상승 빗각 이탈 후 선 아래 유지")
            return None
        if name == "donchian_55":
            _dc_dir = donchian55_signal(bars)
            if _dc_dir:
                return _dc_dir, ("📈 돈치안 55봉 신고가 돌파" if _dc_dir == "LONG" else "📉 돈치안 55봉 신저가 이탈")
            return None
        return None

    # 판정 순서는 H1_RULE_ORDER 고정 — 앞 규칙이 서면 뒤 규칙은 보지 않는다.
    # 바닥 숏 차단에 걸린 SHORT 만 버리고 다음 규칙으로 넘어간다(백테스트 run_lib 와 같은 동작).
    for _rule in H1_RULE_ORDER:
        if _rule not in H1_RULES:
            continue
        _sig = _rule_signal(_rule)
        if not _sig:
            continue
        if _bottom_short_blocked(_sig[0]):
            print(f"[바닥 숏 차단] {_sig[0]} 신호({_rule}) — 20세션 저가 위 3×ATR {_atr_1h:.1f} 이내, 다음 규칙으로")
            continue
        sig_dir, rule_1h, reason_1h = _sig[0], _rule, _sig[1]
        break
    if not sig_dir:
        return

    _atr_g = float(last.get("atr14", 55.0))
    _live_g = fetch_latest_price(prefer_source=feed_src)
    if _live_g is None:
        # 현재가를 못 받으면 묵은 신호 검사·진입가 계산이 불가 → 이번 루프는 진입하지 않고 다음 루프에 다시 판정
        # (last_1h_bar 를 기록하지 않으므로 시세가 돌아오면 같은 봉으로 재판정. 백테스트도 px 없으면 스킵)
        print("[1H 신호 보류] 현재가 조회 실패 — 다음 루프에 재판정")
        return
    if abs(_live_g - float(c)) > max(15.0, 0.3 * _atr_g):
        state["last_1h_bar"] = last["dt"].isoformat()
        # 폐기된 이유를 1줄 알린다(봉당 1회) — '신호 없음'과 '신호 폐기'를 구분할 수 있게.
        if state.get("last_1h_stale_bar") != last["dt"].isoformat():
            state["last_1h_stale_bar"] = last["dt"].isoformat()
            send_reliable(build_1h_stale_skip_message(sig_dir, last["dt"], float(c), _live_g, _atr_g, state), state)
        save_bot_state(state)
        print(f"[1H 신호 스킵] 마감가 {c:.1f} 대비 현재가 {_live_g:.1f} 이탈(묵은 신호)")
        return

    src_tag = classify_feed_source(feed_src)
    if state.get("active_signal") is None:
        state["price_source"] = src_tag
        if not state.get("manual_offset", False):
            state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source="oanda")
    entry = round_tick(_live_g)
    sl_pts_1h = h1_sl_pts(float(last.get("atr14", 55.0)))
    sl = round_tick(entry - sl_pts_1h) if sig_dir == "LONG" else round_tick(entry + sl_pts_1h)
    badge = "🟢 롱" if sig_dir == "LONG" else "🔴 숏"
    is_aligned_1h = (sig_dir == "LONG" and e20 > e60) or (sig_dir == "SHORT" and e20 < e60)
    grade_1h = "💎 추세일치(길게 추천)" if is_aligned_1h else "⚡ 역추세(짧게 추천)"
    msg = build_1h_entry_message(badge, grade_1h, entry, sl, sl_pts_1h, state, rule=rule_1h)
    sig_id_1h = str(int(time.time()))
    ok = send_reliable(msg, state, reply_markup=entry_confirm_markup("1h", sig_id_1h))
    log_trade_event("1H_ENTRY", sig_dir, entry, state, sl_oanda=sl, telegram_ok=ok, note=f"rule={rule_1h} | {reason_1h}")
    queue_entry_chart(sig_dir, entry, sl, float(state.get("basis_offset", 43.5)), timeframe="60")
    state["last_1h_trade_date"] = s_date
    state["last_1h_bar"] = last["dt"].isoformat()
    state["last_1h_stop_sent"] = sl
    if state.get("mit22_target"):
        # MIT22 예약보다 G1 신호가 먼저 나왔다 — 예약은 해제하고 G1 으로 간다(같은 밤 1계약 원칙).
        state["mit22_target"] = None
        print(f"[MIT22] 23:30·00:00 G1 신호({rule_1h}) 선점 — 오늘 MIT22 예약 해제")
    state["active_1h_signal"] = {
        "signal_id": sig_id_1h,
        "dir": sig_dir, "entry": entry, "sl": sl, "last_notified_sl": sl,
        "peak": entry, "be_notified": False, "source": src_tag, "is_switch": False, "last_chk": time.time(),
        "rule": rule_1h, "session_date": s_date, "last_move_bar": h1_entry_move_key(now_kst, last["dt"], rule_1h),
    }
    save_bot_state(state)


def classify_feed_source(feed_name: str) -> str:
    return "capitalcom" if "CAPITALCOM" in (feed_name or "").upper() else "oanda"


def _is_cfd(source: str) -> bool:
    """오프셋(HTS 보정)을 그대로 적용해야 하는 CFD 시세인지 (OANDA·CAPITALCOM 모두 해당)."""
    return (source or "oanda") in ("oanda", "capitalcom")


def fetch_latest_price(prefer_source: str | None = None) -> float | None:
    bars_tv = fetch_tv_bars(timeframe="1", count=2)
    return bars_tv[-1]["close"] if bars_tv else None


def _live_price_and_range(since_ts: float) -> tuple[float | None, float | None, float | None]:
    """현재가와 (since_ts 이후 고가·저가)를 1분봉 1회 수집으로 동시에 구한다(기존 2회 호출 병합)."""
    bars_tv, _src = _tv_fetch_timed("1", 12, TV_SYMBOL)
    if not bars_tv:
        return None, None, None
    cur = float(bars_tv[-1]["close"])
    cut = since_ts - (since_ts % 60)
    sel = [b for b in bars_tv if b["dt"].timestamp() >= cut]
    if not sel:
        return cur, None, None
    return cur, max(float(b["high"]) for b in sel), min(float(b["low"]) for b in sel)


def _live_price_and_bars(since_ts: float) -> tuple[float | None, list[dict]]:
    """현재가와 since_ts 가 속한 1분봉부터의 1분봉 목록(시간순)을 1회 수집으로 구한다."""
    bars_tv, _src = _tv_fetch_timed("1", 12, TV_SYMBOL)
    if not bars_tv:
        return None, []
    cut = since_ts - (since_ts % 60)
    return float(bars_tv[-1]["close"]), [b for b in bars_tv if b["dt"].timestamp() >= cut]


def fetch_1m_range_since(since_ts: float) -> tuple[float | None, float | None]:
    """since_ts가 속한 1분봉부터 현재까지의 (고가, 저가). 폴링 사이의 꼬리(wick)를 놓치지 않기 위함."""
    bars_tv = fetch_tv_bars(timeframe="1", count=12)
    if not bars_tv:
        return None, None
    cut = since_ts - (since_ts % 60)
    sel = [b for b in bars_tv if b["dt"].timestamp() >= cut]
    if not sel:
        return None, None
    return max(float(b["high"]) for b in sel), min(float(b["low"]) for b in sel)


def _fetch_daily_pct(symbol: str) -> float | None:
    try:
        u = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?interval=1d&range=5d"
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        data = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
        closes = [x for x in data["chart"]["result"][0]["indicators"]["quote"][0]["close"] if x is not None]
        if len(closes) >= 2 and closes[-2] != 0:
            return (closes[-1] - closes[-2]) / closes[-2] * 100.0
    except Exception:
        return None
    return None


def get_global_bias() -> tuple[str, int, str]:
    score = 0
    details = []

    asia_vals = [v for v in (_fetch_daily_pct("^N225"), _fetch_daily_pct("^KS11")) if v is not None]
    if asia_vals:
        avg_asia = sum(asia_vals) / len(asia_vals)
        score += 1 if avg_asia >= 0.3 else (-1 if avg_asia <= -0.3 else 0)
        details.append(f"아시아 {avg_asia:+.2f}%")

    eu_vals = [v for v in (_fetch_daily_pct("^GDAXI"), _fetch_daily_pct("^STOXX50E")) if v is not None]
    if eu_vals:
        avg_eu = sum(eu_vals) / len(eu_vals)
        score += 1 if avg_eu >= 0.3 else (-1 if avg_eu <= -0.3 else 0)
        details.append(f"유럽 {avg_eu:+.2f}%")

    tnx = _fetch_daily_pct("^TNX")
    if tnx is not None:
        score += 1 if tnx <= -0.5 else (-1 if tnx >= 0.5 else 0)
        details.append(f"미10년금리 {tnx:+.2f}%")

    vix = _fetch_daily_pct("^VIX")
    if vix is not None:
        score += 1 if vix <= -1.0 else (-1 if vix >= 2.0 else 0)
        details.append(f"VIX {vix:+.2f}%")

    bias = "BULLISH (롱 우위)" if score >= 2 else ("BEARISH (숏 우위)" if score <= -2 else "NEUTRAL (중립)")
    return bias, score, ", ".join(details)


def _compute_indicators_py(bars: list[dict], vwap_anchor_et: tuple = (9, 30)) -> None:
    """기존 순수 파이썬 지표 계산 (NumPy 미설치·오류 시 폴백 / 결과값 기준선)"""
    ema20 = ema60 = None
    k20, k60 = 2.0 / 21.0, 2.0 / 61.0
    cum_pv = cum_vol = 0.0
    cur_date = None
    atr = p_dm_avg = m_dm_avg = adx = None

    for i, b in enumerate(bars):
        c, h, l = b["close"], b["high"], b["low"]
        if ema20 is None:
            ema20 = ema60 = c
        else:
            ema20 = c * k20 + ema20 * (1.0 - k20)
            ema60 = c * k60 + ema60 * (1.0 - k60)

        dt_et = to_et(b["dt"])
        b_date = dt_et.date() if (dt_et.hour, dt_et.minute) >= tuple(vwap_anchor_et) else (dt_et.date() - timedelta(days=1))
        if cur_date != b_date:
            cur_date = b_date
            cum_pv = cum_vol = 0.0
        tp = (h + l + c) / 3.0
        cum_pv += tp * b["volume"]
        cum_vol += b["volume"]
        vwap = cum_pv / cum_vol if cum_vol > 0 else c

        if i == 0:
            adx_val = 20.0
        else:
            prev = bars[i - 1]
            tr = max(h - l, abs(h - prev["close"]), abs(l - prev["close"]))
            up_move = h - prev["high"]
            dn_move = prev["low"] - l
            p_dm = up_move if (up_move > dn_move and up_move > 0) else 0.0
            m_dm = dn_move if (dn_move > up_move and dn_move > 0) else 0.0

            if atr is None:
                atr, p_dm_avg, m_dm_avg = tr, p_dm, m_dm
            else:
                atr = (atr * 13 + tr) / 14.0
                p_dm_avg = (p_dm_avg * 13 + p_dm) / 14.0
                m_dm_avg = (m_dm_avg * 13 + m_dm) / 14.0

            p_di = 100.0 * (p_dm_avg / atr) if atr > 0 else 0.0
            m_di = 100.0 * (m_dm_avg / atr) if atr > 0 else 0.0
            dx = 100.0 * abs(p_di - m_di) / (p_di + m_di) if (p_di + m_di) > 0 else 0.0
            adx = dx if adx is None else (adx * 13 + dx) / 14.0
            adx_val = adx

        vols = sorted(bars[j]["volume"] for j in range(max(0, i - 20), i))
        if len(vols) > 5:
            trimmed = vols[:-3]
            avg_vol = sum(trimmed) / len(trimmed)
        else:
            avg_vol = sum(vols) / max(1, len(vols))
        b["ema20"], b["ema60"], b["vwap"], b["adx"], b["avg_vol"] = ema20, ema60, vwap, adx_val, avg_vol
        b.setdefault("atr14", atr if atr is not None else (h - l))  # Wilder ATR14 (1H 경로가 먼저 넣은 값은 유지)

    # Supertrend(10, 3.0) 방향 계산 (1=LONG, -1=SHORT)
    st_dir_arr = [1] * len(bars)
    f_up = [0.0] * len(bars)
    f_dn = [0.0] * len(bars)
    trs_st = []
    for i, b in enumerate(bars):
        pc_st = bars[i - 1]["close"] if i > 0 else b["open"]
        tr_st = max(b["high"] - b["low"], abs(b["high"] - pc_st), abs(b["low"] - pc_st))
        trs_st.append(tr_st)
        atr10 = sum(trs_st[-10:]) / min(len(trs_st), 10)
        hl2 = (b["high"] + b["low"]) / 2.0
        b_up = hl2 + 3.0 * atr10
        b_dn = hl2 - 3.0 * atr10
        if i == 0:
            f_up[i], f_dn[i], st_dir_arr[i] = b_up, b_dn, 1
        else:
            f_up[i] = b_up if (b_up < f_up[i - 1] or bars[i - 1]["close"] > f_up[i - 1]) else f_up[i - 1]
            f_dn[i] = b_dn if (b_dn > f_dn[i - 1] or bars[i - 1]["close"] < f_dn[i - 1]) else f_dn[i - 1]
            if st_dir_arr[i - 1] == 1:
                st_dir_arr[i] = -1 if b["close"] < f_dn[i] else 1
            else:
                st_dir_arr[i] = 1 if b["close"] > f_up[i] else -1
        b["supertrend_dir"] = st_dir_arr[i]

    # Larry Connors RSI(2)
    gains_2, losses_2 = [0.0], [0.0]
    for i in range(1, len(bars)):
        d2 = float(bars[i]["close"]) - float(bars[i - 1]["close"])
        gains_2.append(max(0.0, d2))
        losses_2.append(max(0.0, -d2))
    for i in range(len(bars)):
        if i < 2:
            bars[i]["rsi2"] = 50.0
        else:
            ag2 = (gains_2[i - 1] + gains_2[i]) / 2.0
            al2 = (losses_2[i - 1] + losses_2[i]) / 2.0
            bars[i]["rsi2"] = 100.0 - (100.0 / (1.0 + ag2 / al2)) if al2 > 0 else 100.0


# ---------- NumPy 가속 경로 (위 순수 파이썬 계산과 값이 같아야 한다) ----------
_IND_LAST_ENGINE = "python"
_IND_LAST_MS = 0.0


def _compute_indicators_np(bars: list[dict], vwap_anchor_et: tuple = (9, 30)) -> None:
    """compute_indicators 와 동일한 수식·동일한 연산 순서를 NumPy 배열로 계산한다.

    재귀식(EMA·Wilder ATR/ADX·Supertrend)은 순서를 바꾸면 값이 달라지므로 그대로 두고,
    배열 연산(TR·DI·VWAP 누적·거래량 창·RSI2)만 벡터화한다. 모든 결과는 마지막에
    한꺼번에 기록해 중간 예외가 나도 원본이 반쯤 덮이지 않게 한다.
    """
    n = len(bars)
    if np is None or n < 2:
        raise RuntimeError("numpy path unavailable")

    O = np.array([b["open"] for b in bars], dtype=np.float64)
    H = np.array([b["high"] for b in bars], dtype=np.float64)
    L = np.array([b["low"] for b in bars], dtype=np.float64)
    C = np.array([b["close"] for b in bars], dtype=np.float64)
    V = np.array([b["volume"] for b in bars], dtype=np.float64)
    closes = C.tolist()
    highs = H.tolist()
    lows = L.tolist()

    # --- EMA20 / EMA60 (재귀식 그대로) ---
    k20, k60 = 2.0 / 21.0, 2.0 / 61.0
    ema20 = [0.0] * n
    ema60 = [0.0] * n
    e20 = e60 = closes[0]
    ema20[0] = ema60[0] = closes[0]
    for i in range(1, n):
        c = closes[i]
        e20 = c * k20 + e20 * (1.0 - k20)
        e60 = c * k60 + e60 * (1.0 - k60)
        ema20[i] = e20
        ema60[i] = e60

    # --- VWAP: ET 앵커(기본 09:30) 기준 날짜별 누적 ---
    anchor = tuple(vwap_anchor_et)
    tp = (H + L + C) / 3.0
    dst_cache: dict = {}
    day_keys: list = []
    for b in bars:
        utc = b["dt"].astimezone(timezone.utc)
        et = utc - timedelta(hours=5)
        d = et.date()
        flag = dst_cache.get(d)
        if flag is None:
            flag = dst_cache[d] = us_dst_on_date(d)
        if flag:
            et = utc - timedelta(hours=4)
        d = et.date()
        day_keys.append(d if (et.hour, et.minute) >= anchor else d - timedelta(days=1))

    pv = (tp * V).tolist()
    vv = V.tolist()
    cum_pv = [0.0] * n
    cum_vol = [0.0] * n
    cp = cv = 0.0
    for i in range(n):
        if i == 0 or day_keys[i] != day_keys[i - 1]:
            cp = cv = 0.0
        cp += pv[i]
        cv += vv[i]
        cum_pv[i] = cp
        cum_vol[i] = cv
    cum_pv_a = np.array(cum_pv, dtype=np.float64)
    cum_vol_a = np.array(cum_vol, dtype=np.float64)
    safe_cv = np.where(cum_vol_a > 0, cum_vol_a, 1.0)
    vwap = np.where(cum_vol_a > 0, cum_pv_a / safe_cv, C)

    # --- TR / Wilder ATR14 / DI / ADX14 ---
    tr = np.zeros(n)
    tr[1:] = np.maximum.reduce([H[1:] - L[1:], np.abs(H[1:] - C[:-1]), np.abs(L[1:] - C[:-1])])
    up = np.zeros(n)
    dn = np.zeros(n)
    up[1:] = H[1:] - H[:-1]
    dn[1:] = L[:-1] - L[1:]
    p_dm = np.where((up > dn) & (up > 0), up, 0.0)
    m_dm = np.where((dn > up) & (dn > 0), dn, 0.0)

    tr_l = tr.tolist()
    p_l = p_dm.tolist()
    m_l = m_dm.tolist()
    atr_arr = [0.0] * n
    adx_arr = [20.0] * n
    atr_val = pda = mda = adx_val = None
    atr_arr[0] = highs[0] - lows[0]
    for i in range(1, n):
        if atr_val is None:
            atr_val, pda, mda = tr_l[i], p_l[i], m_l[i]
        else:
            atr_val = (atr_val * 13 + tr_l[i]) / 14.0
            pda = (pda * 13 + p_l[i]) / 14.0
            mda = (mda * 13 + m_l[i]) / 14.0
        p_di = 100.0 * (pda / atr_val) if atr_val > 0 else 0.0
        m_di = 100.0 * (mda / atr_val) if atr_val > 0 else 0.0
        dx = 100.0 * abs(p_di - m_di) / (p_di + m_di) if (p_di + m_di) > 0 else 0.0
        adx_val = dx if adx_val is None else (adx_val * 13 + dx) / 14.0
        adx_arr[i] = adx_val
        atr_arr[i] = atr_val

    # --- avg_vol: 직전 최대 20봉 중 큰 3개를 뺀 평균 ---
    idx = np.arange(n)[:, None] - 20 + np.arange(20)[None, :]
    valid = idx >= 0
    window_vals = V[np.clip(idx, 0, n - 1)]
    Vw = np.where(valid, window_vals, np.nan)
    Vs = np.sort(Vw, axis=1)  # 오름차순 정렬(합산 순서를 파이썬과 동일하게 유지), NaN은 뒤로
    ks = valid.sum(axis=1)
    m_trim = np.where(ks > 5, ks - 3, ks)
    safe_m = np.maximum(m_trim, 1)
    cum_w = np.cumsum(Vs, axis=1)
    take = np.maximum(m_trim - 1, 0)
    sums = np.take_along_axis(cum_w, take[:, None], axis=1)[:, 0]
    with np.errstate(invalid="ignore", divide="ignore"):
        avg_vol = np.where(ks > 0, sums / safe_m, 0.0)

    # --- Supertrend(10, 3.0) ---
    pcs = np.empty(n)
    pcs[0] = O[0]
    pcs[1:] = C[:-1]
    tr_st = np.maximum.reduce([H - L, np.abs(H - pcs), np.abs(L - pcs)]).tolist()
    st_dir = [1] * n
    f_up = [0.0] * n
    f_dn = [0.0] * n
    for i in range(n):
        win = tr_st[max(0, i - 9): i + 1]
        atr10 = sum(win) / min(len(win), 10)
        hl2 = (highs[i] + lows[i]) / 2.0
        b_up = hl2 + 3.0 * atr10
        b_dn = hl2 - 3.0 * atr10
        if i == 0:
            f_up[i], f_dn[i], st_dir[i] = b_up, b_dn, 1
        else:
            f_up[i] = b_up if (b_up < f_up[i - 1] or closes[i - 1] > f_up[i - 1]) else f_up[i - 1]
            f_dn[i] = b_dn if (b_dn > f_dn[i - 1] or closes[i - 1] < f_dn[i - 1]) else f_dn[i - 1]
            if st_dir[i - 1] == 1:
                st_dir[i] = -1 if closes[i] < f_dn[i] else 1
            else:
                st_dir[i] = 1 if closes[i] > f_up[i] else -1

    # --- Larry Connors RSI(2) ---
    d2 = np.zeros(n)
    d2[1:] = C[1:] - C[:-1]
    gains = np.maximum(d2, 0.0)
    losses = np.maximum(-d2, 0.0)
    rsi2 = np.full(n, 50.0)
    if n > 2:
        ag = (gains[1:-1] + gains[2:]) / 2.0
        al = (losses[1:-1] + losses[2:]) / 2.0
        with np.errstate(divide="ignore", invalid="ignore"):
            rr = 100.0 - (100.0 / (1.0 + ag / al))
        rsi2[2:] = np.where(al > 0, rr, 100.0)

    # --- 결과 기록 ---
    vwap_l = vwap.tolist()
    avg_l = avg_vol.tolist()
    rsi_l = rsi2.tolist()
    for i, b in enumerate(bars):
        b["ema20"] = ema20[i]
        b["ema60"] = ema60[i]
        b["vwap"] = vwap_l[i]
        b["adx"] = adx_arr[i]
        b["avg_vol"] = avg_l[i]
        b.setdefault("atr14", atr_arr[i])
        b["supertrend_dir"] = st_dir[i]
        b["rsi2"] = rsi_l[i]


def compute_indicators(bars: list[dict], vwap_anchor_et: tuple = (9, 30)) -> None:
    """지표 계산 진입점 — NumPy가 있으면 가속 경로, 없거나 실패하면 순수 파이썬."""
    global _IND_LAST_ENGINE, _IND_LAST_MS
    if np is not None and INDICATOR_ENGINE != "python" and len(bars) >= 2:
        t0 = time.perf_counter()
        try:
            _compute_indicators_np(bars, vwap_anchor_et)
            _IND_LAST_ENGINE = "numpy"
            _IND_LAST_MS = (time.perf_counter() - t0) * 1000.0
            return
        except Exception as exc:
            print(f"[지표 엔진] NumPy 경로 실패 → 순수 파이썬 폴백: {exc}")
    t0 = time.perf_counter()
    _compute_indicators_py(bars, vwap_anchor_et)
    _IND_LAST_ENGINE = "python"
    _IND_LAST_MS = (time.perf_counter() - t0) * 1000.0


def get_pivot_and_swing_levels(bars: list[dict], upto_idx: int | None = None) -> tuple[dict | None, list[float], list[float]]:
    end_idx = len(bars) if upto_idx is None else upto_idx
    if end_idx < 10:
        return None, [], []
    sub = bars[:end_idx]
    cur_et_d = to_et(sub[-1]["dt"]).date()
    daily_hlc: dict = {}
    for b in sub:
        d = to_et(b["dt"]).date()
        if d not in daily_hlc:
            daily_hlc[d] = {"high": b["high"], "low": b["low"], "close": b["close"]}
        else:
            daily_hlc[d]["high"] = max(daily_hlc[d]["high"], b["high"])
            daily_hlc[d]["low"] = min(daily_hlc[d]["low"], b["low"])
            daily_hlc[d]["close"] = b["close"]
    pv = None
    prev_dates = sorted(d for d in daily_hlc if d < cur_et_d)
    if prev_dates:
        pd = daily_hlc[prev_dates[-1]]
        h, l, c = pd["high"], pd["low"], pd["close"]
        pp = (h + l + c) / 3.0
        pv = {"pdh": h, "pdl": l, "pp": pp, "r1": 2 * pp - l, "s1": 2 * pp - h, "r2": pp + (h - l), "s2": pp - (h - l)}

    sw_h: list[float] = []
    sw_l: list[float] = []
    start_m = max(2, end_idx - 72)
    for m in range(start_m, end_idx - 2):
        if (
            sub[m]["high"] > sub[m - 1]["high"]
            and sub[m]["high"] > sub[m - 2]["high"]
            and sub[m]["high"] > sub[m + 1]["high"]
            and sub[m]["high"] > sub[m + 2]["high"]
        ):
            sw_h.append(sub[m]["high"])
        if (
            sub[m]["low"] < sub[m - 1]["low"]
            and sub[m]["low"] < sub[m - 2]["low"]
            and sub[m]["low"] < sub[m + 1]["low"]
            and sub[m]["low"] < sub[m + 2]["low"]
        ):
            sw_l.append(sub[m]["low"])
    return pv, sw_h[-5:], sw_l[-5:]


_PREV_DAY_CACHE: dict = {"key": "", "pv": None}


def get_prev_day_pivots_tv() -> dict | None:
    """OANDA 일봉(D)의 직전 완성봉으로 전일 H/L/C·피벗 계산 (5분봉 150개로 '전일'을 만들던 오류 대체)."""
    key = (datetime.now(KST) - timedelta(hours=6)).date().isoformat()
    if _PREV_DAY_CACHE["key"] == key and _PREV_DAY_CACHE["pv"]:
        return _PREV_DAY_CACHE["pv"]
    bars_d = fetch_tv_bars("D", 6)
    if not bars_d or len(bars_d) < 3:
        return None
    pdb = bars_d[-2]
    h, l, c = float(pdb["high"]), float(pdb["low"]), float(pdb["close"])
    pp = (h + l + c) / 3.0
    pv = {"pdh": h, "pdl": l, "pp": pp, "r1": 2 * pp - l, "s1": 2 * pp - h, "r2": pp + (h - l), "s2": pp - (h - l)}
    _PREV_DAY_CACHE["key"], _PREV_DAY_CACHE["pv"] = key, pv
    return pv


def get_range_levels(bars: list[dict], et_hour: int, et_min: int) -> tuple[float | None, float | None]:
    latest_et = to_et(bars[-1]["dt"])
    start_dt = et_to_kst(latest_et.date(), et_hour, et_min)
    end_dt = start_dt + timedelta(minutes=15)

    sub = [b for b in bars if start_dt <= b["dt"] < end_dt]
    if len(sub) < 3:
        return None, None
    return max(b["high"] for b in sub), min(b["low"] for b in sub)


_MACRO_LAST_FETCH_DATE = ""
_DYNAMIC_MACRO_EVENTS: dict[str, list[dict]] = {}


_MACRO_LAST_TRY_TS = 0.0

def refresh_macro_calendar(et_now: datetime) -> None:
    global _MACRO_LAST_FETCH_DATE, _MACRO_LAST_TRY_TS
    today_s = et_now.strftime("%Y-%m-%d")
    if _MACRO_LAST_FETCH_DATE == today_s:
        return
    if time.time() - _MACRO_LAST_TRY_TS < 1800:
        return
    _MACRO_LAST_TRY_TS = time.time()
    merged: dict[str, list[dict]] = {}
    for url in (
        "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
    ):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            items = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8"))
            for item in items:
                if item.get("country") != "USD" or item.get("impact") != "High":
                    continue
                raw_dt = item.get("date", "")
                title = item.get("title", "미국 주요 경제지표")
                try:
                    dt_et = to_et(datetime.fromisoformat(raw_dt))
                except Exception:
                    continue
                d_key = dt_et.strftime("%Y-%m-%d")
                hhmm = dt_et.hour * 100 + dt_et.minute
                ev_type = "DATA_0830" if hhmm == 830 else ("FOMC_1400" if hhmm == 1400 else f"HHMM_{hhmm:04d}")
                merged.setdefault(d_key, []).append({"name": title, "type": ev_type, "hhmm": hhmm})
        except Exception:
            continue
    if merged:
        _MACRO_LAST_FETCH_DATE = today_s
    if merged:
        _DYNAMIC_MACRO_EVENTS.clear()
        _DYNAMIC_MACRO_EVENTS.update(merged)


def get_ichimoku_signal(bars_list: list[dict], idx: int | None = None) -> str | None:
    i = len(bars_list) - 1 if idx is None else idx
    if i < 51:
        return None
    tk = (max(b["high"] for b in bars_list[i - 8 : i + 1]) + min(b["low"] for b in bars_list[i - 8 : i + 1])) / 2.0
    kj = (max(b["high"] for b in bars_list[i - 25 : i + 1]) + min(b["low"] for b in bars_list[i - 25 : i + 1])) / 2.0
    tk_p = (max(b["high"] for b in bars_list[i - 34 : i - 25]) + min(b["low"] for b in bars_list[i - 34 : i - 25])) / 2.0
    kj_p = (max(b["high"] for b in bars_list[i - 51 : i - 25]) + min(b["low"] for b in bars_list[i - 51 : i - 25])) / 2.0
    sa = (tk_p + kj_p) / 2.0
    sb = (max(b["high"] for b in bars_list[i - 51 : i - 25]) + min(b["low"] for b in bars_list[i - 51 : i - 25])) / 2.0
    c_top, c_bot = max(sa, sb), min(sa, sb)
    b = bars_list[i]
    p, op, hi, lo = b["close"], b["open"], b["high"], b["low"]
    if p > c_top and tk > kj and (lo <= c_top + 8 or lo <= kj + 5) and p > op and (p - op) >= 6:
        return "LONG"
    if p < c_bot and tk < kj and (hi >= c_bot - 8 or hi >= kj - 5) and p < op and (op - p) >= 6:
        return "SHORT"
    return None


def get_macro_status(now_kst: datetime) -> tuple[bool, str, bool]:
    et = to_et(now_kst)
    refresh_macro_calendar(et)
    d_key = et.strftime("%Y-%m-%d")
    hhmm = et.hour * 100 + et.minute

    dyn_list = _DYNAMIC_MACRO_EVENTS.get(d_key, [])
    for ev in dyn_list:
        if ev["type"] == "DATA_0830":
            if 815 <= hhmm < 845:
                return True, ev["name"], False
            if 845 <= hhmm <= 930:
                return False, ev["name"], True
        elif ev["type"] == "FOMC_1400" and 1345 <= hhmm <= 1500:
            return True, ev["name"], False
        else:
            ev_dt = et.replace(hour=ev["hhmm"] // 100, minute=ev["hhmm"] % 100, second=0, microsecond=0)
            if abs((et - ev_dt).total_seconds()) <= 900:
                return True, ev["name"], False

    ev = MACRO_EVENTS_ET.get(d_key)
    if not ev:
        return False, "", False
    if ev["type"] == "DATA_0830":
        if 815 <= hhmm < 845:
            return True, ev["name"], False
        if 845 <= hhmm <= 930:
            return False, ev["name"], True
    elif ev["type"] == "FOMC_1400" and 1345 <= hhmm <= 1500:
        return True, ev["name"], False
    return False, ev["name"], False


def evaluate_market(now_kst: datetime, bias_info: tuple[str, int, str], vol_mult: float = VOLUME_MULT, include_live_bar: bool = False) -> dict | None:
    blocked, event_name, post_news_mode = get_macro_status(now_kst)
    if blocked:
        print(f"[발표 휩쏘 차단] {event_name} 구간이므로 신규 진입 보류")
        return None

    if UPG["macro_day_skip"]:
        _dk = to_et(now_kst).strftime("%Y-%m-%d")
        _names = [e.get("name", "") for e in _DYNAMIC_MACRO_EVENTS.get(_dk, [])] + ([MACRO_EVENTS_ET[_dk]["name"]] if _dk in MACRO_EVENTS_ET else [])
        if any(k in n for n in _names for k in ("CPI", "NFP", "Non-Farm", "비농업", "FOMC", "금리", "Federal Funds", "PCE")):
            return None

    bias_label, bias_score, bias_detail = bias_info
    allow_long = bias_score > -2
    allow_short = bias_score < 2

    bars, feed_source = fetch_5m_bars()
    if not bars:
        return None
    if not include_live_bar:
        # 마지막 봉(bars[-1]) 제외 + 시계 판정(+3초) 이중 필터로 미완성 봉 완전 차단
        bars = [b for b in bars if b["dt"] + timedelta(minutes=5, seconds=3) <= now_kst]
    if len(bars) < 70:
        return None
    if not include_live_bar and (now_kst - bars[-1]["dt"]).total_seconds() > STALE_BAR_SEC:
        return None

    compute_indicators(bars)
    last, prev = bars[-1], bars[-2]
    if last["volume"] < last["avg_vol"] * vol_mult:
        return None

    price, open_p, high_p, low_p = last["close"], last["open"], last["high"], last["low"]
    prev_close, prev_high = prev["close"], prev["high"]
    ema20, ema60, vwap, adx = last["ema20"], last["ema60"], last["vwap"], last["adx"]
    if abs(ema20 - ema60) < 12.0:
        return None

    orb_high, orb_low = get_range_levels(bars, 9, 30)
    news_high, news_low = get_range_levels(bars, 8, 30)

    regime = strategy = ""
    direction = None

    if post_news_mode and news_high is not None and news_low is not None:
        regime = f"지표 발표 후 추세 ({event_name})"
        if allow_long and price > news_high and prev_close <= news_high and price > vwap:
            direction, strategy = "LONG", "발표 후 15분 고점 돌파 (거래량 동반)"
        elif allow_short and price < news_low and prev_close >= news_low and price < vwap:
            direction, strategy = "SHORT", "발표 후 15분 저점 이탈 (거래량 동반)"

    elif adx >= 22 and ema20 > ema60 and allow_long:
        regime = f"상승장 (ADX {adx:.1f})"
        if orb_high is not None and price > orb_high and prev_close <= orb_high and price > vwap:
            direction, strategy = "LONG", "15분 ORB 고점 돌파 + 거래량 확인"
        elif low_p <= vwap * 1.0005 and price > vwap and price > open_p:
            # 안전 눌림 보완: 꼬리 긴 도지 휩쏘 차단 (반등 양봉 몸통 50% 이상만 진입)
            if (high_p - low_p) > 0 and (price - open_p) / (high_p - low_p) >= 0.50:
                direction, strategy = "LONG", "상승장 VWAP 눌림 양봉 반등 (단단한 몸통 확인)"

    elif adx >= 22 and ema20 < ema60 and allow_short:
        regime = f"하락장 (ADX {adx:.1f})"
        touched = (high_p >= vwap * 0.9995 or prev_high >= vwap * 0.9995) or (
            high_p >= ema20 * 0.9995 or prev_high >= ema20 * 0.9995
        )
        if touched and price < vwap and price < ema20 and price < open_p:
            # 안전 눌림 보완: 꼬리 긴 도지 휩쏘 차단 (반락 음봉 몸통 50% 이상만 진입)
            if (high_p - low_p) > 0 and (open_p - price) / (high_p - low_p) >= 0.50:
                direction, strategy = "SHORT", "하락장 반등 실패 (VWAP/EMA20 리젝션 · 단단한 몸통 확인)"
        elif orb_low is not None and price < orb_low and prev_close >= orb_low and price < vwap:
            direction, strategy = "SHORT", "하락장 15분 ORB 저점 이탈"

    if direction is None:
        pv, sw_h, sw_l = get_prev_day_pivots_tv(), [], []
        if pv:
            if allow_long and price > open_p and ((price - open_p) >= 6 and any(low_p <= lv <= price for lv in [pv["s2"], pv["s1"], pv["pp"], pv["pdl"]]) or (low_p <= pv["pdl"] + 8 and price > pv["pdl"])):
                regime = regime or f"전일저점·피벗 지지 반등 (ADX {adx:.1f})"
                direction, strategy = "LONG", "전일 고·저/피벗 지지선 반등 + 거래량 확인"
            elif allow_short and price < open_p and ((open_p - price) >= 6 and any(price <= lv <= high_p for lv in [pv["r2"], pv["r1"], pv["pp"], pv["pdh"]]) or (high_p >= pv["pdh"] - 8 and price < pv["pdh"])):
                regime = regime or f"전일고점·피벗 저항 반락 (ADX {adx:.1f})"
                direction, strategy = "SHORT", "전일 고·저/피벗 저항선 반락 + 거래량 확인"

    limit_override = None
    signal_style = "🛡️ 안전한 시그널 (승률 63%)"
    if direction is None:
        # 3갈래(공격적): 밤 본장(23:35~01:00) 음봉/양봉 직후 강한 반전 장악 + VWAP 방향 (몸통 60%↑, 종가 0.70/0.30)
        bar_rng_early = max(0.001, high_p - low_p)
        b_ratio_early = abs(price - open_p) / bar_rng_early
        c_pos_early = (price - low_p) / bar_rng_early
        prev_o, prev_c = float(prev["open"]), float(prev["close"])
        if b_ratio_early >= 0.60 and bar_rng_early < 100.0:
            if prev_c < prev_o and price > float(prev["high"]) and price > vwap and c_pos_early >= 0.70:
                h1_ok_e, _ = get_htf_alignment("LONG")
                if h1_ok_e:
                    regime = "음봉 후 강한 반등 장악 (공격적 · 1H일치)"
                    direction, strategy = "LONG", "23:35~01:00 반전 + VWAP 위 + 1H일치"
                    signal_style = "🔥 공격적 시그널 (승률 63%)"
            elif prev_c > prev_o and price < float(prev["low"]) and price < vwap and c_pos_early <= 0.30:
                h1_ok_e, _ = get_htf_alignment("SHORT")
                if h1_ok_e:
                    regime = "양봉 후 강한 하락 장악 (공격적 · 1H일치)"
                    direction, strategy = "SHORT", "23:35~01:00 반전 + VWAP 아래 + 1H일치"
                    signal_style = "🔥 공격적 시그널 (승률 63%)"

    if direction is None and len(bars) >= 3:
        # 4갈래(ICT FVG): 3봉 불균형 갭(5pt↑) + VWAP 방향 + 갭 경계 지정가 진입 (60일 승률 77.5% · +3,178만)
        p2 = bars[-3]
        if float(p2["high"]) < low_p - 5.0 and float(prev["close"]) > float(prev["open"]) and price > vwap:
            regime = "ICT 3봉 상승 FVG 불균형 갭"
            direction, strategy = "LONG", "FVG 갭 상단 되돌림 지정가 + VWAP 위"
            signal_style = "⚡ FVG 갭 시그널 (승률 54%)"
            limit_override = round_tick(low_p)
        elif float(p2["low"]) > high_p + 5.0 and float(prev["close"]) < float(prev["open"]) and price < vwap:
            regime = "ICT 3봉 하락 FVG 불균형 갭"
            direction, strategy = "SHORT", "FVG 갭 하단 되돌림 지정가 + VWAP 아래"
            signal_style = "⚡ FVG 갭 시그널 (승률 54%)"
            limit_override = round_tick(high_p)

    # 4번 분기: 래리 코너스 RSI(2) 극단적 눌림 반전
    is_rsi2_sig = False
    if direction is None:
        rsi2_v = float(last.get("rsi2", 50.0))
        if ema20 > ema60 and rsi2_v <= 10.0 and price > vwap:
            regime = "래리 코너스 RSI(2) 과매도 눌림"
            direction, strategy = "LONG", "정배열 중 RSI(2)≤10 투매 바닥 지정가"
            signal_style = "🎯 코너스 RSI(2) (승률 46%)"
            is_rsi2_sig = True
        elif ema20 < ema60 and rsi2_v >= 90.0 and price < vwap:
            regime = "래리 코너스 RSI(2) 과매수 반락"
            direction, strategy = "SHORT", "역배열 중 RSI(2)≥90 과열 고점 지정가"
            signal_style = "🎯 코너스 RSI(2) (승률 46%)"
            is_rsi2_sig = True

    # 5번 분기: IBS (Internal Bar Strength) 추세 중 꼬리 눌림
    if direction is None:
        ibs_rng = max(0.001, high_p - low_p)
        ibs_v = (price - low_p) / ibs_rng
        if ema20 > ema60 and ibs_v <= 0.25 and price > vwap:
            regime = "IBS 추세 중 꼬리 눌림"
            direction, strategy = "LONG", "정배열+VWAP 위 IBS≤0.25 저가권 매수"
            signal_style = "🎯 IBS 눌림 (5m 업그레이드)"
            is_rsi2_sig = True
        elif ema20 < ema60 and ibs_v >= 0.75 and price < vwap:
            regime = "IBS 하락 중 꼬리 반등"
            direction, strategy = "SHORT", "역배열+VWAP 아래 IBS≥0.75 고가권 매도"
            signal_style = "🎯 IBS 눌림 (5m 업그레이드)"
            is_rsi2_sig = True

    if direction is None:
        return None

    # VWAP 기울기 필터: 기존 안전한 시그널에만 적용 (공격적 반전 시그널은 즉시 포착)
    if signal_style.startswith("🛡️ 안전한 시그널") and len(bars) >= 4:
        vwap_prev3 = bars[-4].get("vwap", vwap)
        if direction == "LONG" and vwap <= vwap_prev3:
            return None
        if direction == "SHORT" and vwap >= vwap_prev3:
            return None

    # 클로드+Jev 검증(엄격 PF 4.85, MDD -161만 원): 진입봉 몸통 50%↑ + 종가 위치 상위 35% 필터 (RSI2 눌림 제외)
    bar_rng = max(0.001, high_p - low_p)
    b_ratio = abs(price - open_p) / bar_rng
    c_pos = (price - low_p) / bar_rng
    if not is_rsi2_sig:
        if b_ratio < 0.50:
            return None
        if direction == "LONG" and c_pos < 0.65:
            return None
        if direction == "SHORT" and c_pos > 0.35:
            return None

    if UPG["chase_filter"] and (signal_style.startswith("🛡️") or is_rsi2_sig):
        _atr_c = float(last.get("atr14", 0.0))
        if _atr_c > 0 and abs(price - vwap) > 1.2 * _atr_c:
            print(f"[추격 방지] VWAP 이격 {abs(price - vwap):.1f}pt > 1.2×ATR({_atr_c:.1f}) 스킵")
            return None

    entry = round_tick(price)
    candle_rng = max(0.0, high_p - low_p)
    st_expected = "LONG" if last.get("supertrend_dir", 1) == 1 else "SHORT"
    if direction != st_expected:
        print(f"[슈퍼트렌드 필터] {direction} 진입 보류 (현재 Supertrend: {st_expected})")
        return None
    body_ratio = (abs(price - open_p) / candle_rng) if candle_rng > 0 else 0.0
    if direction == "LONG":
        return {
            "feed": feed_source, "bias": f"{bias_label} ({bias_detail})", "regime": regime,
            "strategy": strategy, "raw_dir": "LONG", "direction": "🟢 롱 진입 (매수)", "entry": entry,
            "limit_entry": limit_override,
            "signal_style": signal_style,
            "adx": round(adx, 1), "body_ratio": round(body_ratio, 2), "atr5": round(float(last.get("atr14", 0.0)), 2),
            "bar_time": last["dt"].isoformat(),
            "be_trigger": round_tick(entry + BREAKEVEN_TRIGGER_PTS),
            "be_stop": round_tick(entry + BREAKEVEN_LOCK_PTS),
            "trail_start": round_tick(entry + TRAIL_START_PTS),
            "sl": round_tick(entry - SL_POINTS),
        }
    return {
        "feed": feed_source, "bias": f"{bias_label} ({bias_detail})", "regime": regime,
        "strategy": strategy, "raw_dir": "SHORT", "direction": "🔴 숏 진입 (매도)", "entry": entry,
        "limit_entry": limit_override,
        "signal_style": signal_style,
        "adx": round(adx, 1), "body_ratio": round(body_ratio, 2), "atr5": round(float(last.get("atr14", 0.0)), 2),
        "bar_time": last["dt"].isoformat(),
        "be_trigger": round_tick(entry - BREAKEVEN_TRIGGER_PTS),
        "be_stop": round_tick(entry - BREAKEVEN_LOCK_PTS),
        "trail_start": round_tick(entry - TRAIL_START_PTS),
        "sl": round_tick(entry + SL_POINTS),
    }


def in_trading_window(now_kst: datetime) -> bool:
    et = to_et(now_kst)
    day = et.strftime("%Y-%m-%d")
    if et.weekday() >= 5 or day in US_MARKET_HOLIDAYS:
        return False
    # 재호님 실전 시간 고정: 23:35 ~ 01:00 KST (런던 마감 후 추격 차단)
    kst_hhmm = now_kst.hour * 100 + now_kst.minute
    return kst_hhmm >= 2335 or kst_hhmm <= 100


def _ema_dir_from_closes(closes: list[float]) -> int | None:
    """EMA20/60 방향(+1/-1) — 15m·1H·4H 정렬 판정 공통 계산."""
    e20 = e60 = None
    for c in closes:
        c = float(c)
        e20 = c if e20 is None else c * (2.0 / 21.0) + e20 * (1.0 - 2.0 / 21.0)
        e60 = c if e60 is None else c * (2.0 / 61.0) + e60 * (1.0 - 2.0 / 61.0)
    if e20 is None or e60 is None:
        return None
    return 1 if e20 > e60 else -1


def _m15_ok_from_bars(b15: list[dict], want: int) -> bool:
    if b15 and len(b15) >= 65:
        d = _ema_dir_from_closes([b["close"] for b in b15[:-1]])
        return d is not None and d == want
    return False


def _h4_ok_from_yahoo(b30: list[dict], want: int) -> bool:
    if not b30 or len(b30) < 100:
        return False
    buckets: dict = {}
    for b in b30:
        dt = b["dt"]
        bm = ((dt.hour * 60 + dt.minute) // 240) * 240
        k = dt.replace(hour=bm // 60, minute=bm % 60, second=0, microsecond=0)
        if k not in buckets:
            buckets[k] = {"dt": k, "close": b["close"]}
        else:
            buckets[k]["close"] = b["close"]
    b4h = sorted(buckets.values(), key=lambda x: x["dt"])[:-1]  # 진행 중인 4H 버킷 제외
    if len(b4h) >= 62:
        d = _ema_dir_from_closes([b["close"] for b in b4h])
        return d is not None and d == want
    return False


def _htf_ok_from_bars(b1h: list[dict], b30: list[dict], want: int) -> tuple[bool, bool]:
    h1_ok = False
    if b1h and len(b1h) >= 65:
        d = _ema_dir_from_closes([b["close"] for b in b1h[:-1]])  # 진행 중인 1H봉 제외
        h1_ok = d is not None and d == want
    return h1_ok, _h4_ok_from_yahoo(b30, want)


def get_15m_alignment(raw_dir: str) -> bool:
    """15분봉 20/60EMA 방향이 진입 방향과 일치하는지 반환 (승률 60.9% · PF 4.98 등급 기준)"""
    want = 1 if raw_dir == "LONG" else -1
    try:
        b15 = fetch_tv_bars(timeframe="15", count=80)
        return _m15_ok_from_bars(b15 or [], want)
    except Exception:
        pass
    return False


def get_htf_alignment(raw_dir: str) -> tuple[bool, bool]:
    """1시간봉(최근 ~7일)과 4시간봉(최근 ~30일)의 20/60EMA 방향이 진입 방향과 일치하는지 반환"""
    want = 1 if raw_dir == "LONG" else -1
    h1_ok = h4_ok = False
    try:
        b1h, _ = fetch_1h_bars()
        if len(b1h) >= 65:
            h1_ok, _ = _htf_ok_from_bars(b1h, [], want)
    except Exception:
        pass
    try:
        b30 = fetch_yahoo_bars("60m", 30)
        h4_ok = _h4_ok_from_yahoo(b30, want)
    except Exception:
        pass
    return h1_ok, h4_ok


def _alignment_bundle(raw_dir: str) -> tuple[bool, bool, bool, float | None]:
    """1H·4H·15M 정렬과 현재가를 병렬 수집으로 한 번에 계산한다.

    반환: (h1_ok, h4_ok, m15_ok, 현재가) — 각 값은 기존 get_htf_alignment/get_15m_alignment 와 동일 계산.
    """
    want = 1 if raw_dir == "LONG" else -1
    b1h: list = []
    b15: list = []
    b1m: list = []
    b30: list = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="align") as ex:
            f_1h = ex.submit(_tv_fetch_timed, "60", 150, TV_SYMBOL)
            f_15 = ex.submit(_tv_fetch_timed, "15", 80, TV_SYMBOL)
            f_1m = ex.submit(_tv_fetch_timed, "1", 2, TV_SYMBOL)
            f_4h = ex.submit(fetch_yahoo_bars, "60m", 30)
            for fut, key in ((f_1h, "1h"), (f_15, "15m"), (f_1m, "1m")):
                try:
                    got = fut.result()
                except Exception:
                    got = None
                bars = got[0] if isinstance(got, tuple) else got
                if key == "1h":
                    b1h = bars or []
                elif key == "15m":
                    b15 = bars or []
                else:
                    b1m = bars or []
            try:
                b30 = f_4h.result() or []
            except Exception:
                b30 = []
    except Exception as exc:
        print(f"[정렬 병렬수집 오류] {exc}")
    h1_ok, h4_ok = _htf_ok_from_bars(b1h, b30, want)
    m15_ok = _m15_ok_from_bars(b15, want)
    live = float(b1m[-1]["close"]) if b1m else None
    return h1_ok, h4_ok, m15_ok, live


def fetch_nq_basis_offset(fallback: float = 38.5, price_source: str | None = None) -> float:
    """TradingView CME_MINI:NQ1! vs 현재 사용 중인 CFD(NAS100) 동일 시각 1분봉 중앙값 자동 보정

    두 시세를 병렬로 받아 대기 시간을 줄이고, OANDA 장애로 CAPITALCOM를 쓰는 중이면
    그 심볼 기준으로 오프셋을 다시 계산해 HTS 가격 표시가 틀어지지 않게 한다.
    """
    cfd = _ACTIVE_CFD_SYMBOL or TV_SYMBOL
    try:
        res = _parallel_tv([
            ("1", 15, (_CFG.get("NQ_BASIS_SYMBOL") or "CME_MINI:NQ1!")),
            ("1", 30, cfd),
        ])
        cme = res[0][0]
        oanda = res[1][0]
        if cme and oanda:
            o_map = {b["dt"]: b["close"] for b in oanda}
            diffs_m = [round_tick(b["close"] - o_map[b["dt"]]) for b in cme if b["dt"] in o_map]
            diffs_m = [d for d in diffs_m if -50.0 <= d <= 400.0]  # 롤 직후 분기 스프레드(수백pt)도 수용
            if diffs_m:
                diffs_m.sort()
                return round_tick(diffs_m[len(diffs_m) // 2])
        print("[오프셋] 유효한 CME/CFD 매칭 봉이 없어 이전 값 유지")
    except Exception as exc:
        print(f"[오프셋 오류] {exc}")
    return fallback


def to_hts(price: float, state: dict) -> int:
    return int(round(float(price) + float(state.get("basis_offset", 43.5))))


# ==================== 실현손익 집계 · 서킷브레이커 · 텔레그램 요약 ====================
PT_KRW = 20 * USD_KRW          # NQ 1계약 1pt = 26,800원 (1계약 고정 원칙)
CL_USD_KRW = 1_340_000         # CL 1계약 $1.00 = 134만 원 (cl_signal_bot.DOLLAR_KRW 와 동일)


def need_margin_line(sl_pts: float) -> str:
    """진입 알림 하단에 붙는 '필요 로스컷 여유폭' 한 줄 (NQ 1계약 · 1pt = 26,800원)."""
    pts = abs(float(sl_pts))
    return f"⚠️ 필요 여유폭: 최소 -{pts:.0f}pt (1계약 약 {int(round(pts * PT_KRW)):,}원)"


# ==================== 알림 표시 도우미 (표시 전용 · 매매 판정과 무관) ====================
MSG_DIV = "━━━━━━━━━━━━"
FEE_KRW = 6_700                # NQ 1계약 왕복 수수료
H1_RULE_KR = {
    "mit22": "MIT22 (22시봉 고점)",
    "prevday_break": "전일 고저 돌파",
    "ema20_pullback": "EMA20 눌림",
    "daily_sr": "일봉 지지·저항",
    "larry": "래리 돌파",
    "bitgak": "빗각 돌파",
    "donchian_55": "돈치안 55 돌파",
}


def rule_kr(rule: str | None) -> str:
    """진입 규칙 코드명 → 알림용 한글 이름 (모르는 이름은 그대로)."""
    return H1_RULE_KR.get(rule or "", rule or "")


def side_badge(dr: str | None) -> str:
    return "🟢 롱" if dr == "LONG" else "🔴 숏"


def fmt_px(v: float) -> str:
    """HTS 가격 표기: 천 단위 쉼표 + 0.25틱이면 소수 유지 (21,544 / 21,380.25)."""
    v = round(float(v) * 4) / 4
    return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}".rstrip("0")


def fmt_pts(v: float) -> str:
    """pt 표기: 부호 + 불필요한 소수 제거 (+56 / -12.25 / +7.5)."""
    s = f"{float(v):+.2f}".rstrip("0").rstrip(".")
    return "+0" if s in ("+0", "-0") else s


def krw_approx(krw: float) -> str:
    """원화를 한눈에: 1만 원 이상은 '약 +149만 원', 미만은 '+6,700원'."""
    k = int(round(float(krw)))
    sign = "+" if k >= 0 else "-"
    a = abs(k)
    if a < 10_000:
        return f"{sign}{a:,}원"
    return f"약 {sign}{a / 10_000:,.0f}만 원"


def pnl_net_line(pnl_pts: float) -> str:
    """청산 손익 한 줄 — 원화(수수료 차감) 먼저, pt 보조."""
    net = int(round(float(pnl_pts) * PT_KRW - FEE_KRW))
    return f"💰 {krw_approx(net)} ({fmt_pts(pnl_pts)}pt · 수수료 차감 {net:+,}원)"


def margin_block(items: list) -> str:
    """22:30 자기 전 브리핑처럼 한 메시지에 여러 자리가 있을 때의 여유폭 표.

    items: [(자리 이름, 손절폭 pt), ...]
    """
    rows = [(str(lbl), abs(float(pts))) for lbl, pts in items if pts]
    if not rows:
        return ""
    lines = ["⚠️ 필요 여유폭 (1계약 · 1pt = 26,800원)"]
    for lbl, pts in rows:
        lines.append(f"  • {lbl}: 최소 -{pts:.0f}pt (약 {int(round(pts * PT_KRW)):,}원)")
    return "\n".join(lines)


def night_exposure_block(items: list) -> str:
    """22:30 브리핑 하단 — 그 밤 내민 자리를 전부 걸었을 때의 '합산' 손절 노출.

    margin_block 은 자리별 여유폭만 보여 준다. 자리가 늘면 계약 수도 같이 늘어나는데
    (1계약 원칙은 자리 사이에서 지켜지지 않는다), 합계·계약 수·손실한도 대비 배수를
    한 번에 보여 준다. items: [(자리 이름, 손절폭 pt), ...]

    ※ 낮장·일봉·주봉 자리는 trade_log.csv 에 남지 않아 일일·주간 손실한도 집계 밖이다.
    """
    rows = [(str(lbl), abs(float(pts))) for lbl, pts in items if pts]
    if not rows:
        return ""
    total = sum(p for _, p in rows)
    krw = int(round(total * PT_KRW))
    head = (f"🧮 이 밤 합산 노출 — {len(rows)}자리 전부 체결 시 {len(rows)}계약" if len(rows) > 1
            else "🧮 이 밤 노출 — 1계약")
    lines = [head, f"  • 최악 -{total:.0f}pt (약 {krw:,}원)"]
    mult = []
    if DAILY_LOSS_LIMIT_KRW > 0:
        mult.append(f"일일 한도(-{DAILY_LOSS_LIMIT_KRW:,}원)의 {krw / DAILY_LOSS_LIMIT_KRW:.1f}배")
    if WEEKLY_LOSS_LIMIT_KRW > 0:
        mult.append(f"주간 한도(-{WEEKLY_LOSS_LIMIT_KRW:,}원)의 {krw / WEEKLY_LOSS_LIMIT_KRW:.1f}배")
    if mult:
        lines.append("  • " + " · ".join(mult))
    if len(rows) >= 2:
        lines.append("  • ⚠️ 한 자리만 (1계약 원칙) — 동시 체결은 계획 밖")
    lines.append("  • 자동 잠금(손실한도)은 1H·5분봉 청산만 집계 — 낮장·스윙·장기 제외")
    return "\n".join(lines)


def check_low_order_result(bars: list[dict], watch: dict) -> dict:
    """어젯밤 낮장 지정가의 체결·청산을 하위 봉(5분 권장)으로 사후 판정한다(기록·보고 전용).

    watch = {"created": ISO 시각, "until": ISO 시각(주문 취소 시점), "side": LONG/SHORT,
             "limit": px, "sl": px, "tp": px}
    반환 = {"state": "unfilled" | "filled" | "closed", "pnl_pts": float|None, "exit_px": float|None, "exit_kind": str|None}
    · 주문 수명(created~until) 사이에 지정가에 닿아야 '체결'이다(수명 뒤 터치는 무효).
    · 한 봉 안에서 손절·목표가 겹치면 보수적으로 손절을 먼저 본다.
    """
    side = str(watch.get("side"))
    lim, sl, tp = float(watch["limit"]), float(watch["sl"]), float(watch["tp"])
    try:
        t0 = datetime.fromisoformat(str(watch["created"]))
        t1 = datetime.fromisoformat(str(watch.get("until"))) if watch.get("until") else None
    except Exception:
        return {"state": "unfilled", "pnl_pts": None, "exit_px": None, "exit_kind": None}
    filled = False
    for b in bars:
        if b["dt"] < t0:
            continue
        if not filled and t1 is not None and b["dt"] >= t1:
            break                      # 주문 수명 종료 — 이후 터치는 체결이 아니다
        if not filled:
            if (side == "LONG" and float(b["low"]) <= lim) or (side == "SHORT" and float(b["high"]) >= lim):
                filled = True
                # 지정가보다 유리하게 열렸으면 시가에 체결된다(매수 지정가는 아래로 갭 시 시가).
                entry = min(lim, float(b["open"])) if side == "LONG" else max(lim, float(b["open"]))
            else:
                continue
        if side == "LONG":
            if float(b["low"]) <= sl:
                px = min(float(b["open"]), sl)
                return {"state": "closed", "pnl_pts": round(px - entry, 2), "exit_px": px, "exit_kind": "SL"}
            if float(b["high"]) >= tp:
                px = max(float(b["open"]), tp)
                return {"state": "closed", "pnl_pts": round(px - entry, 2), "exit_px": px, "exit_kind": "TP"}
        else:
            if float(b["high"]) >= sl:
                px = max(float(b["open"]), sl)
                return {"state": "closed", "pnl_pts": round(entry - px, 2), "exit_px": px, "exit_kind": "SL"}
            if float(b["low"]) <= tp:
                px = min(float(b["open"]), tp)
                return {"state": "closed", "pnl_pts": round(entry - px, 2), "exit_px": px, "exit_kind": "TP"}
    return {"state": "filled" if filled else "unfilled", "pnl_pts": None, "exit_px": None, "exit_kind": None}


def low_order_result_line(res: dict) -> str:
    """어젯밤 낮장 결과 한 줄 — 봇이 임의로 손익을 장부에 넣지는 않는다(주문 여부는 재호님만 안다)."""
    st = res.get("state")
    if st == "unfilled":
        return "📝 어젯밤 낮장 지정가: 미체결 — HTS에서 주문 취소 확인"
    if st == "filled":
        return "📝 어젯밤 낮장 지정가: 체결 후 진행 중 — 손절·목표 예약 유지 확인"
    if st == "closed":
        p = float(res.get("pnl_pts") or 0.0)
        net = int(round(p * PT_KRW - FEE_KRW))
        return (f"📝 어젯밤 낮장 결과: {'목표' if res.get('exit_kind') == 'TP' else '손절'} "
                f"{p:+.1f}pt ({net:+,}원) · HTS 잔고와 대조")
    return ""


def low_order_until(created: datetime) -> datetime:
    """낮장 지정가 수명 — 메시지대로 '익일 22:00 취소', 금요일은 토 07:00(주말 휴장) 전."""
    if created.weekday() == 4:
        return (created + timedelta(days=1)).replace(hour=7, minute=0, second=0, microsecond=0)
    return created + timedelta(hours=23, minutes=30)


def _week_start(now: datetime) -> datetime:
    d = now.date() - timedelta(days=now.weekday())
    return datetime(d.year, d.month, d.day, tzinfo=KST)


def _sess_date_str(now: datetime) -> str:
    return (now - timedelta(hours=6)).date().isoformat()


def _read_exit_rows(path: str | None = None) -> list[dict]:
    """실전 매매일지(trade_log.csv)에서 실제 손익이 난 청산 행만 읽는다."""
    path = path or TRADE_LOG_FILE
    if not os.path.exists(path):
        alt = os.path.join(BASE_DIR, "logs", "trade_log.csv")   # 저장소에 함께 올라온 사본
        if os.path.exists(alt):
            path = alt
    rows: list[dict] = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                ev = (row.get("event") or "").strip().upper()
                if ev not in ("EXIT", "1H_EXIT", "EOD_EXIT"):
                    continue
                try:
                    ts = datetime.strptime((row.get("timestamp_kst") or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                    pnl = float(row.get("pnl_pts") or 0.0)
                except Exception:
                    continue
                rows.append({"ts": ts, "pnl": pnl, "event": ev, "dir": row.get("direction", "")})
    except Exception as exc:
        print(f"[매매일지 읽기 오류] {exc}")
    return rows


def _read_cl_exit_rows() -> list[dict]:
    path = os.path.join(BASE_DIR, "logs", "cl_trade_log.csv")
    rows: list[dict] = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if (row.get("event") or "").strip().upper() != "EXIT":
                    continue
                try:
                    ts = datetime.strptime((row.get("timestamp_kst") or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                    pnl = float(row.get("pnl_usd") or 0.0)
                except Exception:
                    continue
                rows.append({"ts": ts, "pnl": pnl})
    except Exception:
        pass
    return rows


def _read_paper_exit_rows() -> list[dict]:
    path = os.path.join(BASE_DIR, "logs", "paper_trades.csv")
    rows: list[dict] = []
    if not os.path.exists(path):
        return rows
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                try:
                    ts = datetime.strptime((row.get("closed_at") or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                    krw = int(float(row.get("pnl_krw") or 0))
                except Exception:
                    continue
                rows.append({"ts": ts, "pnl": krw})
    except Exception:
        pass
    return rows


def _agg(rows: list[dict], krw_per_unit: float) -> dict:
    n = len(rows)
    w = sum(1 for r in rows if float(r["pnl"]) > 0)
    total = sum(float(r["pnl"]) for r in rows)
    return {"n": n, "w": w, "l": n - w, "pts": round(total, 2), "krw": int(round(total * krw_per_unit))}


def _split_day_week(rows: list[dict], now: datetime) -> tuple[list[dict], list[dict]]:
    # 청산 시각도 현재 시각과 같은 '06:00 경계 세션'으로 환산해 비교한다.
    # (23:30~00:59 창구는 자정을 넘기므로, 00:20 청산은 전날 세션 손익이다)
    sess = _sess_date_str(now)
    wk = _week_start(now - timedelta(hours=6))
    day_rows = [r for r in rows if _sess_date_str(r["ts"]) == sess]
    wk_rows = [r for r in rows if r["ts"] - timedelta(hours=6) >= wk]
    return day_rows, wk_rows


def realized_summary(now: datetime) -> dict:
    rows = _read_exit_rows()
    day_rows, wk_rows = _split_day_week(rows, now)
    return {"day": _agg(day_rows, PT_KRW), "week": _agg(wk_rows, PT_KRW)}


def _risk_locked(state: dict, now: datetime) -> bool:
    """일일·주간 손실한도 잠금 상태 (지난 세션·지난 주의 잠금은 자동으로 풀린다)."""
    if state.get("risk_lock_day") == _sess_date_str(now):
        return True
    return state.get("risk_lock_week") == _week_start(now - timedelta(hours=6)).date().isoformat()


def check_loss_circuit(state: dict, now: datetime) -> None:
    """일일·주간 누적 실현손실이 기준선을 넘으면 경보 + 신규 진입 잠금.

    보유 포지션 추적(본절·트레일링·손절 알림)은 그대로 계속한다.
    기준선: DAILY_LOSS_LIMIT_KRW(기본 150만원) / WEEKLY_LOSS_LIMIT_KRW(기본 450만원)
    """
    try:
        s = realized_summary(now)
    except Exception as exc:
        print(f"[서킷브레이커 집계 오류] {exc}")
        return
    sess = _sess_date_str(now)
    wk_key = _week_start(now - timedelta(hours=6)).date().isoformat()
    changed = False
    if DAILY_LOSS_LIMIT_KRW > 0 and s["day"]["krw"] <= -DAILY_LOSS_LIMIT_KRW and state.get("circuit_day") != sess:
        state["circuit_day"] = sess
        state["risk_lock_day"] = sess
        changed = True
        a = s["day"]
        send_reliable(
            "🛑 [서킷브레이커 · 일일 손실 한도 도달]\n"
            f"• 오늘 실현손익: {a['krw']:+,d}원 ({a['pts']:+.2f}pt) · {a['n']}전 {a['w']}승 {a['l']}패\n"
            f"• 한도: -{DAILY_LOSS_LIMIT_KRW:,}원\n"
            "• 신규 진입을 자동 잠갔습니다. 보유 포지션은 계속 추적합니다.\n"
            "• 해제: /잠금해제 (다음 세션 06:00에 자동 해제)",
            state,
        )
    if WEEKLY_LOSS_LIMIT_KRW > 0 and s["week"]["krw"] <= -WEEKLY_LOSS_LIMIT_KRW and state.get("circuit_week") != wk_key:
        state["circuit_week"] = wk_key
        state["risk_lock_week"] = wk_key
        changed = True
        a = s["week"]
        send_reliable(
            "🛑 [서킷브레이커 · 주간 손실 한도 도달]\n"
            f"• 이번 주 실현손익: {a['krw']:+,d}원 ({a['pts']:+.2f}pt) · {a['n']}전 {a['w']}승 {a['l']}패\n"
            f"• 한도: -{WEEKLY_LOSS_LIMIT_KRW:,}원\n"
            "• 이번 주 신규 진입을 잠갔습니다. 이번 주는 쉬어가는 게 맞습니다.\n"
            "• 해제: /잠금해제 (다음 주 월요일 06:00에 자동 해제)",
            state,
        )
    if changed:
        save_bot_state(state)


def _fmt_settle(a: dict, unit: str = "pt") -> str:
    """unit: "pt"(NQ 포인트+원) / "krw"(모의: 원화만) / "$"(오일: 달러+원)"""
    if a["n"] == 0:
        return "기록 없음"
    wr = a["w"] / a["n"] * 100.0
    if unit == "$":
        return f"{a['n']}전 {a['w']}승 {a['l']}패 ({wr:.1f}%) · {a['pts']:+.2f}$ · {a['krw']:+,d}원"
    if unit == "krw":
        return f"{a['n']}전 {a['w']}승 {a['l']}패 ({wr:.1f}%) · {a['krw']:+,d}원"
    return f"{a['n']}전 {a['w']}승 {a['l']}패 ({wr:.1f}%) · {a['pts']:+.2f}pt · {a['krw']:+,d}원"


def _monthly_pace_pt(now: datetime) -> tuple[float | None, int]:
    """이번 달 실현(trade_log) 손익으로 월간 페이스(pt/월)를 추정한다. 기록이 없으면 (None, 0)."""
    try:
        rows = _read_exit_rows()
    except Exception:
        return None, 0
    mrows = [r for r in rows if r["ts"].year == now.year and r["ts"].month == now.month]
    if not mrows:
        return None, 0
    total = sum(float(r["pnl"]) for r in mrows)
    days = max(1, int(now.day))
    return round(total / days * 30.0, 1), len(mrows)


def build_compound_guide(now: datetime) -> str:
    """`/결산` 하단 1줄 — 월 1억(3,730pt · 1계약) 목표에 필요한 계약 수 가이드."""
    pace, n = _monthly_pace_pt(now)
    target_pt = 3_730.0          # NQ 1계약 1pt=26,800원 → 3,730pt ≈ 1억 원
    if pace is None:
        return f"💡 억 단위 복리 참고: 월 1억 목표({target_pt:,.0f}pt) 기준 — 이번 달 실현 기록 없음 · 목표 페이스(3,730pt/월)면 1계약"
    if pace <= 0:
        return (
            f"💡 억 단위 복리 참고: 월 1억 목표({target_pt:,.0f}pt) 기준 — 이번 달 페이스 {pace:+.0f}pt/월(적자) "
            f"→ 흑자 전환 후 계약 수 산출 · 목표 페이스(3,730pt/월)면 1계약"
        )
    if pace >= target_pt:
        return f"💡 억 단위 복리 참고: 월 1억 목표({target_pt:,.0f}pt) 기준 — 이번 달 페이스 {pace:+.0f}pt/월({n}건) → 1계약으로 이미 도달"
    need = int(math.ceil(target_pt / pace))
    need_txt = "999+" if need > 999 else str(need)
    return (
        f"💡 억 단위 복리 참고: 월 1억 목표({target_pt:,.0f}pt) 기준 — 이번 달 페이스 {pace:+.0f}pt/월({n}건) "
        f"→ 약 {need_txt}계약 필요"
    )


def build_settlement_message(now: datetime) -> str:
    """텔레그램 /결산 — 오늘·이번 주 실전(trade_log) + 모의(paper_trades) 원화 손익·승률."""
    try:
        real = realized_summary(now)
    except Exception as exc:
        real = {"day": {"n": 0, "w": 0, "l": 0, "pts": 0.0, "krw": 0}, "week": {"n": 0, "w": 0, "l": 0, "pts": 0.0, "krw": 0}}
        print(f"[결산 오류] {exc}")
    try:
        prows = _read_paper_exit_rows()
        pd, pw = _split_day_week(prows, now)
        paper = {"day": _agg(pd, 1.0), "week": _agg(pw, 1.0)}
    except Exception:
        paper = {"day": {"n": 0, "w": 0, "l": 0, "pts": 0.0, "krw": 0}, "week": {"n": 0, "w": 0, "l": 0, "pts": 0.0, "krw": 0}}
    lines = [
        "📊 [결산 · 오늘 / 이번 주]",
        "■ 실전 (NQ 1계약 · 1pt = 26,800원)",
        f"• 오늘: {_fmt_settle(real['day'])}",
        f"• 이번 주(월~): {_fmt_settle(real['week'])}",
        "■ 모의투자",
        f"• 오늘: {_fmt_settle(paper['day'], 'krw')}",
        f"• 이번 주: {_fmt_settle(paper['week'], 'krw')}",
    ]
    if ENABLE_CL_BOT:
        try:
            crows = _read_cl_exit_rows()
            if crows:
                cd, cw = _split_day_week(crows, now)
                lines.append("🛢️ 오일(참고)")
                lines.append(f"• 오늘: {_fmt_settle(_agg(cd, CL_USD_KRW), '$')}")
                lines.append(f"• 이번 주: {_fmt_settle(_agg(cw, CL_USD_KRW), '$')}")
        except Exception:
            pass
    lines.append(build_compound_guide(now))
    return "\n".join(lines)


def build_oil_message(now: datetime) -> str:
    """텔레그램 /오일 — WTI 시세·오프셋·보유/대기·EIA 회피 여부."""
    try:
        import cl_signal_bot
        s = cl_signal_bot.status_snapshot(fetch_tv_bars, now)
    except Exception as exc:
        return f"⚠️ 오일 상태 조회 실패: {exc}"
    off = float(s.get("offset", 0.0))
    lines = ["🛢️ [오일(CL) 현재 상태]"]
    if s.get("price") is None:
        lines.append(f"• WTI 시세: 조회 실패 (오프셋 {off:+.2f}$)")
    else:
        lines.append(f"• WTI 시세: {float(s['price']) + off:.2f} (HTS 기준 · 오프셋 {off:+.2f}$)")
    p = s.get("pos")
    if not p:
        lines.append("• 포지션: 없음 (신규 신호 대기)")
    else:
        stt = "지정가 대기" if p.get("status") == "PENDING" else "보유 중"
        side = "🟢 롱" if p.get("dir") == "LONG" else "🔴 숏"
        lines.append(f"• 포지션: {stt} {side} · 진입 {p['ep'] + off:.2f} · 손절 {p['sl'] + off:.2f}")
        if p.get("reason"):
            lines.append(f"  └ 사유: {p['reason']}")
    lines.append(f"• 오늘 손실: {s.get('daily_losses', 0)}/2회 (2회면 당일 중단)")
    w0, w1 = s.get("window", (2200, 130))
    lines.append(f"• 신규 진입 창: {'열림 ✅' if s.get('in_window') else '닫힘'} ({w0:04d}~{w1:04d} KST)")
    lines.append(f"• EIA 회피: {'⛔ 회피 중 (수 10:30 ET 전후)' if s.get('eia_avoid') else '정상'}")
    if s.get("last_5m_bar"):
        lines.append(f"• 마지막 5분봉 판정: {str(s['last_5m_bar'])[11:16]}")
    return "\n".join(lines)


def build_position_block(state: dict, cur_p: float | None = None) -> list:
    """/상태 맨 위 '보유 포지션' 블록 — 1H·5분봉(봇 상태) + 1D 스윙·1W 장기(swing_state.json). 표시 전용."""
    lines = ["📍 보유 포지션"]
    px = lambda p: fmt_px(to_hts(p, state))
    found = False
    for key, name in (("active_1h_signal", "1시간봉"), ("active_signal", "5분봉")):
        sig = state.get(key)
        if not sig:
            continue
        found = True
        dr = sig.get("dir")
        entry, sl = float(sig.get("entry", 0.0)), float(sig.get("sl", 0.0))
        rule = f" · {rule_kr(sig.get('rule'))}" if sig.get("rule") else ""
        pend = " (지정가 대기)" if sig.get("status") == "PENDING" else ""
        lines.append(f"{side_badge(dr)} · {name}{rule}{pend} · 진입 {px(entry)}")
        if not h1_is_protected(sig):       # 손절선이 아직 진입가 반대편
            guard = "원 손절"
        elif abs(sl - entry) > H1_BE_LOCK_PTS + 0.01:
            guard = "추적 중"
        else:
            guard = "본절 완료"
        row = f"✖ 손절 {px(sl)} ({guard})"
        if cur_p is not None and not pend:
            g = (cur_p - entry) if dr == "LONG" else (entry - cur_p)
            row += f" · 현재 {fmt_pts(round_tick(g))}pt {krw_approx(g * PT_KRW)}"
        lines.append(row)
    try:
        import nasdaq_swing_long as _swl
        with open(_swl.SWING_STATE_FILE, "r", encoding="utf-8") as f:
            sws = json.load(f)
    except Exception:
        sws = {}
    sp = sws.get("swing_pos")
    if sp:
        found = True
        stt = "보유" if sp.get("filled") else "지정가 대기"
        lines.append(f"{side_badge(sp.get('side'))} · 일봉 스윙 ({stt}) · 진입 {fmt_px(sp.get('entry', 0.0))}")
        lines.append(f"✖ 손절 {fmt_px(sp.get('sl', 0.0))}")
    lp = sws.get("long_pos")
    if lp:
        found = True
        lines.append(f"{side_badge(lp.get('side'))} · 주봉 장기 · 진입 {fmt_px(lp.get('entry', 0.0))}")
        if lp.get("sl_ref") is not None:
            lines.append(f"✖ 방어선 {fmt_px(lp['sl_ref'])}")
    if not found:
        lines.append("없음 (신규 신호 대기)")
    return lines


def build_status_message(state: dict, cached_bias: tuple, cur_p: float | None = None) -> str:
    """텔레그램 /상태 — 포지션·증거금·오프셋 + 시세 지연시간·사용 소스·지표 엔진."""
    plan = calc_position_plan(state["margin_krw"], state.get("consec_losses", 0))
    h = _health_summary()
    # /상태는 나스닥(NQ) 시세 기준으로 표시한다 (오일 조회에 마지막으로 쓴 심볼이 섞이지 않게)
    info = (h["by_symbol"] or {}).get(TV_SYMBOL)
    if info:
        src = info.get("src") or TV_SYMBOL
        mode = "자동 백업" if src != TV_SYMBOL else "실시간"
        last_ms = info.get("ms")
        bar_age = info.get("bar_age")
    else:
        src = f"{TV_SYMBOL} · 아직 수신 전"
        mode = "실시간"
        last_ms = None
        bar_age = None
    ms_txt = "-" if last_ms is None else f"{last_ms:.0f}ms"
    p50_txt = f" / 평균 {h['p50_ms']:.0f}ms" if h["p50_ms"] else ""
    age_txt = "-" if bar_age is None else f"{bar_age}초 전"
    eng = ("NumPy 가속" if _IND_LAST_ENGINE == "numpy" else "순수 파이썬") + (f" ({_IND_LAST_MS:.1f}ms)" if _IND_LAST_MS > 0 else "")
    lines = build_position_block(state, cur_p) + [
        MSG_DIV,
        "📊 [현재 봇 상태]",
        f"• 시세 출처: TradingView {mode} ({src})",
        f"• 시세 지연: {ms_txt}{p50_txt} · 최신봉 {age_txt}",
        f"• 지표 엔진: {eng}",
        f"• 설정 증거금: {state['margin_krw']:,}원",
        f"• 적용 기법 모드: {plan['mode_name']}",
        f"• 적용 상품/수량: {plan['product']} {plan['qty']}계약",
        f"• 5분봉 단타 알림: {'ON (5분봉 포함)' if ENABLE_5M_ALERTS else 'OFF (고승률 1H·스윙·장기 집중)'}",
        f"• 1H 손절 이동 알림: {'ON (본절·추적)' if ENABLE_1H_SL_MOVE_ALERTS else 'OFF (청산 알림만)'}",
        f"• 1H 진입 규칙: {' · '.join(r for r in H1_RULE_ORDER if r in H1_RULES)}"
        + ("" if len(H1_RULES) == len(H1_RULE_ORDER) else " (일부 OFF)"),
        f"• 1H 창구: {h1_window_text()} (01:00 진입 없음 · 01:00 정리는 daily·EMA20 규칙만)",
        f"• 1회 손절(-25pt): 약 {plan['risk_krw']:,}원 ({plan['risk_pct']:.1f}%)",
        f"• 선물 가격 보정: {float(state.get('basis_offset', 0.0)):+.2f}pt (HTS 기준)",
        f"• 연패 방어: {'⚠️ 3연패 절반 축소 중' if plan['reduced'] else '정상 가동'}",
        f"• 금일 거래: {state.get('trades_today', 0)}/{MAX_TRADES_PER_DAY} | 흐름: {cached_bias[0]}",
    ]
    if _risk_locked(state, datetime.now(KST)):
        lines.append("• 🛑 손실한도 잠금 중 — 해제: /잠금해제")
    return "\n".join(lines)




BACKUP_DIR = os.path.join(BASE_DIR, "backups")
LAST_UPDATE_CHECK = 0.0

def send_trade_log_telegram(caption: str = "📄 오늘 매매 로그 (trade_log.csv)") -> tuple[bool, str]:
    """태블릿의 trade_log.csv를 텔레그램 파일로 전송한다."""
    if not os.path.exists(TRADE_LOG_FILE):
        return False, "📄 아직 생성된 trade_log.csv 파일이 없습니다."
    try:
        import urllib.request
        boundary = f"----PickleBoundary{int(time.time()*1000)}"
        with open(TRADE_LOG_FILE, "rb") as f:
            file_bytes = f.read()
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{TELEGRAM_CHAT_ID}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"trade_log.csv\"\r\nContent-Type: text/csv\r\n\r\n".encode()
            + file_bytes + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        body = b"".join(parts)
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status == 200:
                return True, "📤 trade_log.csv 전송 완료!"
        return False, "⚠️ 텔레그램 파일 전송 실패"
    except Exception as e:
        return False, f"⚠️ trade_log.csv 전송 오류: {e}"


import threading as _threading
_SYNC_COND = _threading.Condition()
_SYNC_PENDING: list = [None]      # 아직 올리지 못한 '가장 최신' 포지션 스냅샷 1개만 보관
_SYNC_STARTED = [False]
_SYNC_RETRY_DELAYS = (5.0, 15.0, 45.0, 120.0)


def _put_live_position(gh_tok: str, pos_snap: dict) -> bool:
    """GitHub Contents API로 logs/live_position.json 1회 업로드. 성공 여부를 돌려준다."""
    api_url = "https://api.github.com/repos/jangho85/nasdaq-signal-bot/contents/logs/live_position.json"
    headers = {
        "Authorization": f"Bearer {gh_tok}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "nasdaq-signal-bot",
        "Content-Type": "application/json",
    }
    try:
        sha = None
        try:
            req_get = urllib.request.Request(api_url, headers=headers, method="GET")
            with urllib.request.urlopen(req_get, timeout=10) as r:
                sha = json.loads(r.read().decode("utf-8")).get("sha")
        except urllib.error.HTTPError as he:
            if he.code != 404:
                return False
        body = {**pos_snap, "updated_at": datetime.now(KST).isoformat()}
        b64 = base64.b64encode(json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")).decode("ascii")
        payload = {"message": "Sync live_position.json", "content": b64, "branch": "main"}
        if sha:
            payload["sha"] = sha
        req_put = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="PUT")
        with urllib.request.urlopen(req_put, timeout=10) as resp:
            return resp.status in (200, 201)
    except Exception as exc:
        print(f"[포지션 동기화 실패] {type(exc).__name__}")
        return False


def _live_position_sync_loop() -> None:
    """단일 워커: 항상 '가장 최신' 스냅샷만 올린다.

    기존에는 변경마다 스레드를 새로 띄워 Lock 획득 순서가 보장되지 않았고(묵은 스냅샷이
    나중에 덮어쓸 수 있음), 실패해도 재시도가 없어 Kkomi가 틀린 포지션을 볼 수 있었다.
    """
    attempt = 0
    last = None
    while True:
        with _SYNC_COND:
            while _SYNC_PENDING[0] is None:
                _SYNC_COND.wait()
            snap = _SYNC_PENDING[0]
        if snap is not last:
            attempt, last = 0, snap   # 새 스냅샷이면 재시도 횟수 초기화
        gh_tok = str(_CFG.get("GITHUB_TOKEN", "")).strip()
        ok = bool(gh_tok) and _put_live_position(gh_tok, snap)
        with _SYNC_COND:
            if _SYNC_PENDING[0] is snap:
                if ok or not gh_tok or attempt >= len(_SYNC_RETRY_DELAYS):
                    _SYNC_PENDING[0] = None   # 성공 / 토큰 없음 / 재시도 소진 → 다음 변경을 기다린다
                    continue
                delay = _SYNC_RETRY_DELAYS[attempt]
                attempt += 1
                _SYNC_COND.wait(timeout=delay)   # 그사이 더 새 스냅샷이 오면 깨어나 그것을 올린다
            # else: 업로드 중에 더 새 스냅샷이 들어옴 → 루프 처음으로 가서 바로 그것을 올린다


def sync_live_position_async(pos_snap: dict) -> None:
    """보유 포지션 변동 시 GitHub(logs/live_position.json)에 비동기 업로드해 어시스트와 공유"""
    if not str(_CFG.get("GITHUB_TOKEN", "")).strip():
        return
    with _SYNC_COND:
        _SYNC_PENDING[0] = json.loads(json.dumps(pos_snap, ensure_ascii=False, default=str))  # 이후 상태 변경과 분리된 사본
        if not _SYNC_STARTED[0]:
            _threading.Thread(target=_live_position_sync_loop, name="pos-sync", daemon=True).start()
            _SYNC_STARTED[0] = True
        _SYNC_COND.notify()


def upload_trade_log_github() -> tuple[bool, str]:
    """GitHub Contents API로 logs/trade_log.csv 업로드 (로컬 git 커밋 없이 충돌 0%)"""
    gh_tok = str(_CFG.get("GITHUB_TOKEN", "")).strip()
    if not gh_tok:
        return False, "🔑 GITHUB_TOKEN이 아직 등록되지 않았습니다."
    if not os.path.exists(TRADE_LOG_FILE):
        return True, "📄 토큰 확인 완료 (아직 첫 매매 로그가 없어 첫 신호 후 자동 업로드됩니다.)"
    try:
        api_url = "https://api.github.com/repos/jangho85/nasdaq-signal-bot/contents/logs/trade_log.csv"
        headers = {
            "Authorization": f"Bearer {gh_tok}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "nasdaq-signal-bot",
            "Content-Type": "application/json",
        }
        sha = None
        try:
            req_get = urllib.request.Request(api_url, headers=headers, method="GET")
            with urllib.request.urlopen(req_get, timeout=15) as r:
                sha = json.loads(r.read().decode("utf-8")).get("sha")
        except urllib.error.HTTPError as he:
            if he.code != 404:
                return False, f"⚠️ GitHub 조회 오류 ({he.code})"
        with open(TRADE_LOG_FILE, "rb") as f:
            b64_content = base64.b64encode(f.read()).decode("ascii")
        payload = {
            "message": f"Auto-sync trade_log.csv ({datetime.now(KST).strftime('%Y-%m-%d %H:%M')})",
            "content": b64_content,
            "branch": "main",
        }
        if sha:
            payload["sha"] = sha
        req_put = urllib.request.Request(
            api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        with urllib.request.urlopen(req_put, timeout=20) as resp:
            if resp.status in (200, 201):
                return True, "☁️ GitHub(logs/trade_log.csv) 자동 업로드 완료!"
        return False, "⚠️ GitHub 업로드 실패"
    except Exception as e:
        return False, f"⚠️ GitHub 업로드 오류: {e}"


def backup_current_script() -> str | None:
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        ts = datetime.now(KST).strftime("%Y%m%d_%H%M%S")
        dst = os.path.join(BACKUP_DIR, f"nasdaq_smart_signal_{ts}.py")
        shutil.copy2(os.path.abspath(__file__), dst)
        return os.path.basename(dst)
    except Exception as e:
        print(f"[백업 오류] {e}")
        return None

UPDATE_CODE_FILES = ("nasdaq_smart_signal.py", "cl_signal_bot.py", "nasdaq_swing_long.py", "chart_renderer.py", "paper_trader.py")
_BAD_UPDATE_REV = [""]   # 문법 오류로 거부한 원격 커밋 (같은 커밋을 30분마다 다시 받지 않도록)


def _first_compile_error(base_dir: str) -> str | None:
    """코드 파일을 컴파일해 보고, 첫 오류의 '파일명:줄'을 돌려준다(정상이면 None)."""
    import py_compile
    for _pyf in UPDATE_CODE_FILES:
        _p = os.path.join(base_dir, _pyf)
        if not os.path.exists(_p):
            continue
        try:
            py_compile.compile(_p, doraise=True)
        except py_compile.PyCompileError as exc:
            line = getattr(exc.exc_value, "lineno", "?")
            return f"{_pyf}:{line}"
        except Exception as exc:
            return f"{_pyf}: {type(exc).__name__}"
    return None


def _remote_head_rev(base_dir: str) -> str | None:
    """`git fetch origin main` 직후 원격 main의 실제 커밋 해시를 읽는다.

    `git fetch origin main`은 FETCH_HEAD만 갱신하고 refs/remotes/origin/main은
    갱신하지 않는 환경(shallow/single-branch, fetch refspec 없는 클론)이 있다.
    그런 곳에서 origin/main을 읽으면 옛 커밋에 멈춰 "이미 최신"으로 헛돈다.
    → FETCH_HEAD를 우선 읽고, 없을 때만 origin/main으로 물러난다.
    """
    for ref in ("FETCH_HEAD", "refs/remotes/origin/main", "origin/main"):
        try:
            rev = subprocess.check_output(
                ["git", "-C", base_dir, "rev-parse", "--verify", ref + "^{commit}"],
                text=True, stderr=subprocess.DEVNULL, timeout=5
            ).strip()
        except Exception:
            continue
        if rev:
            return rev
    return None


def check_and_auto_update(force: bool = False, active_signal=None) -> None:
    global LAST_UPDATE_CHECK
    now_ts = time.time()
    if not force and (now_ts - LAST_UPDATE_CHECK < 1800):
        return
    if not force and (active_signal is not None or in_trading_window(datetime.now(KST))):
        return  # 포지션 진행 중이거나 장중에는 자동 업데이트 금지 (장 마감 후에만 반영)
    LAST_UPDATE_CHECK = now_ts
    if not os.path.isdir(os.path.join(BASE_DIR, ".git")):
        return
    try:
        subprocess.run(["git", "-C", BASE_DIR, "fetch", "origin", "main"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        local_rev = subprocess.check_output(["git", "-C", BASE_DIR, "rev-parse", "HEAD"], text=True, timeout=5).strip()
        remote_rev = _remote_head_rev(BASE_DIR)
        if not remote_rev:
            raise RuntimeError("원격 main 커밋을 읽지 못했습니다(FETCH_HEAD/origin/main 없음)")
        # 방금 받은 원격 커밋으로 origin/main 참조도 맞춰 둔다 (다음 실행부터 어긋나지 않게)
        try:
            subprocess.run(
                ["git", "-C", BASE_DIR, "update-ref", "refs/remotes/origin/main", remote_rev],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5
            )
        except Exception:
            pass
        if local_rev == remote_rev:
            if force:
                send_telegram("✅ 현재 이미 최신 버전입니다.")
            return
        diff_files = subprocess.check_output(
            ["git", "-C", BASE_DIR, "diff", "--name-only", "HEAD", remote_rev],
            text=True, timeout=5
        ).splitlines()
        code_changed = any(f.endswith((".py", ".sh")) for f in diff_files)
        if not code_changed:
            if force:
                send_telegram("✅ 현재 코드가 이미 최신 버전입니다. (로그 파일만 변경됨)")
            return
        if remote_rev == _BAD_UPDATE_REV[0]:
            if force:
                send_telegram(f"⛔ 최신 커밋 {remote_rev[:7]}은 문법 오류로 이미 거부된 버전입니다. 수정 커밋을 기다립니다.")
            return
        bname = backup_current_script()
        subprocess.run(["git", "-C", BASE_DIR, "reset", "--hard", remote_rev], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        bad = _first_compile_error(BASE_DIR)
        if bad:
            # 새 코드가 깨졌으면 디스크를 즉시 직전 정상 커밋으로 되돌린다.
            # (그대로 두면 지금 프로세스는 살아 있어도 다음 재시작부터 즉사 반복)
            subprocess.run(["git", "-C", BASE_DIR, "reset", "--hard", local_rev], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
            _BAD_UPDATE_REV[0] = remote_rev
            send_telegram(
                f"⛔ [업데이트 거부] {remote_rev[:7]} 문법 오류({bad})\n"
                f"• 기존 정상 버전 {local_rev[:7]}로 되돌렸고, 봇은 계속 동작합니다."
            )
            print(f"[자동 업데이트 거부] {remote_rev[:7]} 컴파일 실패: {bad} -> {local_rev[:7]} 복구")
            return
        if force:
            msg = "🔄 봇 코드 자동 업데이트 완료\n"
            if bname:
                msg += f"💾 기존 파일 백업: backups/{bname}\n"
            msg += "♻️ 최신 버전으로 지금 재시작합니다."
            send_telegram(msg)
        print(f"[자동 업데이트] {local_rev[:7]} -> {remote_rev[:7]}, 백업: {bname}")
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])
    except Exception as e:
        if force:
            send_telegram(f"⚠️ 업데이트 확인 실패: {e}")


def idle_log_due(last: dict, now_ts: float, key: tuple, interval: float = IDLE_LOG_INTERVAL_SEC) -> bool:
    """터미널 '대기 중' 로그를 지금 찍을지 — 5분에 1회 또는 상태(key)가 바뀌었을 때만 True.

    30초 폴링(시세 확인·신호 판정)은 그대로 두고 **이 출력만** 줄인다.
    오류·진입·청산·자동 업데이트 같은 중요 로그는 이 함수를 거치지 않고 즉시 찍힌다.
    last = {"key": ..., "ts": ...} 를 제자리에서 갱신한다(호출부 상태 보관용).
    """
    try:
        same = key == last.get("key")
        since = float(now_ts) - float(last.get("ts", 0.0))
    except (TypeError, ValueError):
        same, since = False, interval
    if same and since < interval:
        return False
    last["key"], last["ts"] = key, float(now_ts)
    return True


def main() -> None:
    print("나스닥100 텔레그램 시그널 봇 시작 (최종 완전체 · HTS NQ 기준)...")
    start_bg_worker()  # 텔레그램 파일·차트 전송용 백그라운드 워커
    state = load_bot_state()
    start_telegram_poller(state)  # getUpdates 네트워크 대기는 전용 스레드가 전담 → 메인 루프 블로킹 0ms
    if state.get("active_signal") is None and state.get("active_1h_signal") is None:
        try:
            _, init_feed = fetch_5m_bars()
            init_src = classify_feed_source(init_feed)
            state["price_source"] = init_src
            if not _is_cfd(init_src):
                state["basis_offset"] = 0.0
            elif not state.get("manual_offset", False):
                state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source=init_src)
            save_bot_state(state)
        except Exception as exc:
            print(f"[부팅 시세 초기화 오류] {exc}")
    cached_bias = get_global_bias()
    last_bias_refresh = datetime.now(KST)
    last_offset_refresh = datetime.now(KST)
    last_heartbeat_ts = time.time()
    idle_log = {"key": None, "ts": 0.0}   # '대기 중' 터미널 로그 쓰로틀(5분 경과·상태 변경 시에만)
    tv_fail_count = 0
    tv_alerted = False
    plan = calc_position_plan(state["margin_krw"], state.get("consec_losses", 0))

    print(
        f"🚀 [나스닥100 신호 봇 가동] 글로벌 흐름: {cached_bias[0]} | "
        f"{state['margin_krw']:,}원 ({plan['product']} {plan['qty']}계약) | "
        f"보정: {float(state['basis_offset']):+.2f}pt"
    )

    while True:
        now = datetime.now(KST)
        poll_telegram_commands(state, cached_bias)
        flush_tg_queue(state)
        if not in_signal_pinch(now):   # 정각 창구에는 git fetch 등 비필수 동기 작업 미실행
            check_and_auto_update(force=False, active_signal=(state.get('active_signal') or state.get('active_1h_signal')))

        today = (now - timedelta(hours=6)).date().isoformat()
        if state.get("trade_date") != today and now.hour >= 6:
            state["trades_today"] = 0
            state["daily_losses"] = 0
            state["kill_switch_notified"] = False
            state["trade_date"] = today
            save_bot_state(state)

        # 일일·주간 손실 한도 서킷브레이커 (기준선 초과 시 경보 + 신규 진입 잠금)
        try:
            check_loss_circuit(state, now)
        except Exception as exc:
            print(f"[서킷브레이커 오류] {exc}")

        # OANDA 끊김→CAPITALCOM 전환/복구 같은 시세 이벤트 알림
        for _ev in take_feed_events():
            send_reliable(_ev, state)

        if (now - last_offset_refresh).total_seconds() >= 15 and not in_signal_pinch(now):
            # 정각 판정 창구(23:29~23:31·23:59~00:01)에는 15초 오프셋 갱신을 건너뛴다
            # → 23:30·00:00 1H 봉 마감 판정이 네트워크 대기 없이 바로 돈다(창구가 끝나면 즉시 갱신).
            if state.get("active_signal") is None and state.get("active_1h_signal") is None and not state.get("manual_offset", False):
                try:
                    cur_src = state.get("price_source", "oanda")
                    if not _is_cfd(cur_src):
                        state["basis_offset"] = 0.0
                    else:
                        new_off = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source=cur_src)
                        if abs(new_off - float(state.get("basis_offset", 43.5))) >= 0.25:
                            if abs(new_off - float(state.get("basis_offset", 43.5))) >= 25.0:
                                send_reliable(f"⚠️ [오프셋 급변] {float(state.get('basis_offset', 43.5)):+.1f} → {new_off:+.1f}pt\n롤오버/월물 불일치 가능 — HTS 가격과 대조 후 사용하세요.", state)
                            state["basis_offset"] = new_off
                            save_bot_state(state)
                except Exception:
                    pass
            last_offset_refresh = now

        if (now - last_bias_refresh).total_seconds() >= 1800 and not in_trading_window(now) and not in_signal_pinch(now):  # 장중·정각 창구에는 블로킹 방지
            cached_bias = get_global_bias()
            if state.get("active_signal") is None and state.get("active_1h_signal") is None:
                try:
                    _, cur_feed = fetch_5m_bars()
                    cur_src = classify_feed_source(cur_feed)
                    state["price_source"] = cur_src
                    if not _is_cfd(cur_src):
                        state["basis_offset"] = 0.0
                    elif not state.get("manual_offset", False):
                        state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source=cur_src)
                    save_bot_state(state)
                except Exception as exc:
                    print(f"[시세 갱신 오류] {exc}")
            last_bias_refresh = now

        if now.hour == 6 and 5 <= now.minute <= 20 and state.get("last_log_sync_date") != today:
            # 파일 전송·GitHub 업로드는 백그라운드 워커에 넘겨 감시 루프를 막지 않는다
            enqueue_bg(_log_sync_job, f"📄 [{today}] 간밤 매매 로그 (trade_log.csv)", bool(_CFG.get("GITHUB_TOKEN")))
            state["last_log_sync_date"] = today
            save_bot_state(state)

        if now.hour == 1 and 5 <= now.minute <= 20 and state.get("last_hb_date") != today:
            state["last_hb_date"] = today
            send_reliable(
                f"🫀 [야간 점검] 5분봉 신호 {int(state.get('trades_today', 0))}건 · 손절 {int(state.get('daily_losses', 0))}회 · "
                f"시세 성공 {_TV_STATS['ok']}/실패 {_TV_STATS['fail']} · 지연 {(_health_summary()['last_ms'] or 0):.0f}ms · "
                f"오프셋 {float(state.get('basis_offset', 0.0)):+.1f}pt",
                state,
            )
            _TV_STATS["ok"] = _TV_STATS["fail"] = 0
            save_bot_state(state)

        warm_1h_signal_caches(now, state)   # 23:25~23:29 / 23:55~23:59 사전 워밍업(정각 판정 네트워크 대기 0초)
        try:
            process_1h_dayswing(now, state)
        except Exception as exc:
            print(f"[1시간봉 데이스윙 오류] {exc}")

        # 보조 2종(30M 켈트너 · 4H 스토캐스틱) — 기존 포지션과 무관한 독립 시그널
        if not _risk_locked(state, now):
            try:
                process_supp_signals(now, state)
            except Exception as exc:
                print(f"[보조 2종 시그널 오류] {exc}")

        if ENABLE_CL_BOT:
            try:
                import cl_signal_bot
                cl_signal_bot.run_cl_cycle(
                    now, fetch_tv_bars, compute_indicators, lambda m: send_reliable(m, state),
                    block_new=bool((EXCLUSIVE_NQ_CL and (state.get("active_signal") or state.get("active_1h_signal"))) or _risk_locked(state, now)),
                )
            except Exception as exc:
                print(f"[오일 봇 오류] {exc}")

        if now.hour == 23 and now.minute >= 30 and state.get("rollover_notified_date") != today:
            d_kst = now.date()
            if d_kst.month in (3, 6, 9, 12):
                # 셋째 주 금요일 계산 (해당 월 15~21일 중 금요일)
                first_day = d_kst.replace(day=1)
                first_fri = 1 + (4 - first_day.weekday()) % 7
                third_fri = d_kst.replace(day=first_fri + 14)
                days_left = (third_fri - d_kst).days
                if 0 <= days_left <= 3:
                    state["rollover_notified_date"] = today
                    save_bot_state(state)
                    next_m = {3: "6월물", 6: "9월물", 9: "12월물", 12: "내년 3월물"}[d_kst.month]
                    send_reliable(
                        f"🔄 [나스닥 선물 만기 롤오버 안내 (D-{days_left})]\n"
                        f"이번 주 금요일({third_fri.strftime('%m/%d')})은 {d_kst.month}월물 만기일입니다.\n"
                        f"━━━━━━━━━━━━━━\n"
                        f"• 단타: 목~금요일부터 HTS 종목창을 {next_m}로 변경해 매매하세요.\n"
                        f"• 스윙·장기 보유 시: 목요일 밤 기존 월물 청산 후 {next_m}로 재진입하세요.",
                        state,
                    )

        if now.hour == 7 and 5 <= now.minute <= 15 and state.get("swing_notified_date") != today:
            try:
                import nasdaq_swing_long as sl_mod
                if sl_mod.check_and_notify() is not False:  # 전송 실패 시 07:15 까지 재시도
                    state["swing_notified_date"] = today
                    save_bot_state(state)
            except Exception as exc:
                print(f"[스윙·장기 알림 오류] {exc}")

        active_signal = state.get("active_signal")
        trades_today = int(state.get("trades_today", 0))

        if active_signal is not None:
            try:
                et_now = to_et(now)
                if et_now.hour >= 16:
                    dr = active_signal["dir"]
                    entry = float(active_signal["entry"])
                    cur_p = fetch_latest_price(prefer_source=active_signal.get("source")) or entry
                    pnl_pts = round_tick(cur_p - entry) if dr == "LONG" else round_tick(entry - cur_p)
                    side_kr = "롱(매수)" if dr == "LONG" else "숏(매도)"
                    ok = send_reliable(f"🌇 [미국 정규장 마감] {side_kr} 자동 추적 종료\n• HTS 마감가: {to_hts(cur_p, state)}\n• 전략 기준 손익: {pnl_pts:+.2f}pt", state)
                    log_trade_event("EOD_EXIT", dr, cur_p, state, sl_oanda=float(active_signal["sl"]), pnl_pts=pnl_pts, telegram_ok=ok)
                    state["active_signal"] = None
                    save_bot_state(state)
                    continue

                if active_signal.get("status", "OPEN") != "PENDING":
                    # 보유 중: 현재가 + 직전 확인 이후 고저를 1회 수집으로 함께 처리
                    cur_p, ext_hi, ext_lo = _live_price_and_range(float(active_signal.get("last_chk", time.time() - 60.0)))
                    if cur_p is not None:
                        active_signal["last_chk"] = time.time()
                else:
                    cur_p = fetch_latest_price(prefer_source=active_signal.get("source"))
                    ext_hi = ext_lo = None
                src_label = "고수탑" if active_signal.get("source") == "gosutop" else "TradingView"
                if cur_p is None:
                    tv_fail_count += 1
                    if tv_fail_count >= 6 and not tv_alerted:
                        send_telegram(f"⚠️ [시세 끊김 경고] {src_label} 시세가 3분 이상 수신되지 않습니다. HTS를 직접 확인해 주세요!")
                        tv_alerted = True
                if cur_p is not None:
                    if tv_alerted:
                        send_telegram(f"✅ [시세 복구] {src_label} 실시간 시세가 다시 연결되었습니다.")
                        tv_alerted = False
                    tv_fail_count = 0
                    dr = active_signal["dir"]
                    entry = float(active_signal["entry"])
                    old_sl = float(active_signal["sl"])
                    last_notified_sl = float(active_signal.get("last_notified_sl", old_sl))
                    old_peak = float(active_signal["peak"])

                    if active_signal.get("status", "OPEN") == "PENDING":
                        created_ts = float(active_signal.get("created_at", time.time()))
                        exp_ts = float(active_signal.get("expires_at", created_ts + 600.0))
                        b1m = fetch_tv_bars("1", 8) or []
                        # 알림 이후(+20초)에 진행된 봉만 사용, 터치가 아니라 1틱(0.25) 관통을 체결로 간주
                        rec_1m = [x for x in b1m if x["dt"].timestamp() + 60.0 > created_ts + 20.0]
                        if dr == "LONG":
                            lo_1m = min([cur_p] + [float(x["low"]) for x in rec_1m])
                            filled = lo_1m <= entry - 0.25
                        else:
                            hi_1m = max([cur_p] + [float(x["high"]) for x in rec_1m])
                            filled = hi_1m >= entry + 0.25
                        if filled:
                            active_signal["status"] = "OPEN"
                            _t_fill = time.time()
                            active_signal["filled_at"] = _t_fill
                            active_signal["last_chk"] = _t_fill - (_t_fill % 60) + 60.0  # 체결 분봉(체결 전 고저 오염) 제외
                            active_signal["peak"] = entry
                            state["active_signal"] = active_signal
                            save_bot_state(state)
                            ok_f = send_reliable(f"✅ [지정가 체결 확인] HTS {to_hts(entry, state)} 도달! 지금부터 본절·손절 추적 시작", state)
                            log_trade_event("FILLED", dr, entry, state, sl_oanda=old_sl, telegram_ok=ok_f)
                            time.sleep(3)
                            continue
                        elif time.time() >= exp_ts:
                            log_trade_event("EXPIRED", dr, cur_p, state, sl_oanda=old_sl, telegram_ok=True, note="10m_unfilled")
                            send_reliable(f"⌛ [미체결 취소] 지정가 {to_hts(entry, state)} 10분 내 미도달로 추적 종료", state)
                            state["active_signal"] = None
                            save_bot_state(state)
                            continue
                        else:
                            time.sleep(3)  # busy-loop 방지 (TV WebSocket 과다 접속 차단 위험)
                            continue

                    cur_plan = calc_position_plan(state["margin_krw"], state.get("consec_losses", 0))
                    _be_trig = float(active_signal.get("be_trig", BREAKEVEN_TRIGGER_PTS))
                    _be_lock = float(active_signal.get("be_lock", BREAKEVEN_LOCK_PTS))
                    _tr_start = float(active_signal.get("tr_start", TRAIL_START_PTS))
                    _tr_off = float(active_signal.get("tr_off", TRAIL_OFFSET_PTS))
                    if UPG["time_stop_alert"] and active_signal.get("filled_at") and not active_signal.get("ts_notified"):
                        if time.time() - float(active_signal["filled_at"]) >= 2400.0:
                            _g0 = (float(active_signal["peak"]) - entry) if dr == "LONG" else (entry - float(active_signal["peak"]))
                            if _g0 < 10.0:
                                active_signal["ts_notified"] = True
                                send_reliable("⏱️ [시간 스톱 점검] 진입 후 40분 경과, 최대 유리폭 +10pt 미만 — 청산(또는 손절 상향)을 검토하세요.", state)
                    if dr == "LONG":
                        active_signal["peak"] = max(old_peak, cur_p, ext_hi if ext_hi is not None else cur_p)
                        gain = active_signal["peak"] - entry
                        if cur_plan["partial_tp"] and gain >= 25.0 and not active_signal.get("partial_notified", False):
                            half_q = max(1, cur_plan["qty"] // 2)
                            active_signal["partial_notified"] = True
                            ok = send_reliable(f"💰 [1차 분할익절 +25pt] {half_q}계약 수익 확정! (HTS {to_hts(cur_p, state)})\n• 나머지 {cur_plan['qty'] - half_q}계약은 본절/트레일링 추적 중", state)
                            log_trade_event("PARTIAL_TP", "LONG", cur_p, state, sl_oanda=old_sl, pnl_pts=25.0, telegram_ok=ok)
                        if gain >= _tr_start:
                            new_sl = max(old_sl, round_tick(active_signal["peak"] - _tr_off))
                            if new_sl > old_sl:
                                active_signal["sl"] = new_sl
                                if new_sl - last_notified_sl >= TRAIL_NOTIFY_STEP:
                                    active_signal["last_notified_sl"] = new_sl
                                    ok = send_reliable(f"📈 [트레일링 손절 상향] HTS 기준가 {to_hts(cur_p, state)}\n• 새 손절가: {to_hts(new_sl, state)} (+{round_tick(new_sl - entry)}pt 확보)", state)
                                    log_trade_event("TRAILING", "LONG", cur_p, state, sl_oanda=new_sl, pnl_pts=round_tick(new_sl - entry), telegram_ok=ok)
                        elif gain >= _be_trig and not active_signal.get("be_notified", False):
                            be_sl = round_tick(entry + _be_lock)
                            active_signal["sl"] = be_sl
                            active_signal["last_notified_sl"] = be_sl
                            active_signal["be_notified"] = True
                            ok = send_reliable(f"🛡️ [본절 이동] HTS 현재가 {to_hts(cur_p, state)} (+{_be_trig:.0f}pt 돌파)\n• 손절가를 {to_hts(be_sl, state)}로 올리세요!", state)
                            log_trade_event("BREAKEVEN", "LONG", cur_p, state, sl_oanda=be_sl, telegram_ok=ok)

                        _wick = ext_lo is not None and ext_lo <= old_sl  # 폴링 사이 꼬리로 손절선 터치(손절 우선)
                        stopped = cur_p <= float(active_signal["sl"]) or _wick
                        _stop_lvl = old_sl if _wick else float(active_signal["sl"])
                        if _wick and cur_p > _stop_lvl:
                            cur_p = _stop_lvl
                        pnl_pts = round_tick(_stop_lvl - entry)
                    else:
                        active_signal["peak"] = min(old_peak, cur_p, ext_lo if ext_lo is not None else cur_p)
                        gain = entry - active_signal["peak"]
                        if cur_plan["partial_tp"] and gain >= 25.0 and not active_signal.get("partial_notified", False):
                            half_q = max(1, cur_plan["qty"] // 2)
                            active_signal["partial_notified"] = True
                            ok = send_reliable(f"💰 [1차 분할익절 +25pt] {half_q}계약 수익 확정! (HTS {to_hts(cur_p, state)})\n• 나머지 {cur_plan['qty'] - half_q}계약은 본절/트레일링 추적 중", state)
                            log_trade_event("PARTIAL_TP", "SHORT", cur_p, state, sl_oanda=old_sl, pnl_pts=25.0, telegram_ok=ok)
                        if gain >= _tr_start:
                            new_sl = min(old_sl, round_tick(active_signal["peak"] + _tr_off))
                            if new_sl < old_sl:
                                active_signal["sl"] = new_sl
                                if last_notified_sl - new_sl >= TRAIL_NOTIFY_STEP:
                                    active_signal["last_notified_sl"] = new_sl
                                    ok = send_reliable(f"📉 [트레일링 손절 하향] HTS 기준가 {to_hts(cur_p, state)}\n• 새 손절가: {to_hts(new_sl, state)} (+{round_tick(entry - new_sl)}pt 확보)", state)
                                    log_trade_event("TRAILING", "SHORT", cur_p, state, sl_oanda=new_sl, pnl_pts=round_tick(entry - new_sl), telegram_ok=ok)
                        elif gain >= _be_trig and not active_signal.get("be_notified", False):
                            be_sl = round_tick(entry - _be_lock)
                            active_signal["sl"] = be_sl
                            active_signal["last_notified_sl"] = be_sl
                            active_signal["be_notified"] = True
                            ok = send_reliable(f"🛡️ [본절 이동] HTS 현재가 {to_hts(cur_p, state)} (+{_be_trig:.0f}pt 돌파)\n• 손절가를 {to_hts(be_sl, state)}로 내리세요!", state)
                            log_trade_event("BREAKEVEN", "SHORT", cur_p, state, sl_oanda=be_sl, telegram_ok=ok)

                        _wick = ext_hi is not None and ext_hi >= old_sl
                        stopped = cur_p >= float(active_signal["sl"]) or _wick
                        _stop_lvl = old_sl if _wick else float(active_signal["sl"])
                        if _wick and cur_p < _stop_lvl:
                            cur_p = _stop_lvl
                        pnl_pts = round_tick(entry - _stop_lvl)

                    if stopped:
                        state["consec_losses"] = state.get("consec_losses", 0) + 1 if pnl_pts < 0 else 0
                        if pnl_pts < 0:
                            state["daily_losses"] = int(state.get("daily_losses", 0)) + 1
                        if pnl_pts < 0 and ALLOW_INSTANT_SWITCH and cur_plan["allow_switch"] and in_trading_window(now) and trades_today < MAX_TRADES_PER_DAY and int(state.get("daily_losses", 0)) < 2 and not active_signal.get("is_switch", False):
                            trades_today += 1
                            state["trades_today"] = trades_today
                            sw_dir = "SHORT" if dr == "LONG" else "LONG"
                            sw_entry = round_tick(cur_p)
                            sw_sl = round_tick(sw_entry + SL_POINTS) if sw_dir == "SHORT" else round_tick(sw_entry - SL_POINTS)
                            plan = calc_position_plan(state["margin_krw"], state["consec_losses"])
                            warn = "\n⚠️ 3연패 방어: 계약 수 절반 축소 중" if plan["reduced"] else ""
                            badge = "🔴 숏 진입 (매도)" if sw_dir == "SHORT" else "🟢 롱 진입 (매수)"
                            be_t = round_tick(sw_entry - BREAKEVEN_TRIGGER_PTS) if sw_dir == "SHORT" else round_tick(sw_entry + BREAKEVEN_TRIGGER_PTS)
                            tr_t = round_tick(sw_entry - TRAIL_START_PTS) if sw_dir == "SHORT" else round_tick(sw_entry + TRAIL_START_PTS)
                            msg = (
                                f"🔄 [즉시 스위칭 #{trades_today}] {badge}\n"
                                f"사유: 직전(-25pt) 손절 → 즉시 반대 전환\n"
                                f"━━━━━━━━━━━━━━\n"
                                f"• 권장 수량: {plan['product']} {plan['qty']}계약 (손절 약 {plan['risk_krw']:,}원){warn}\n"
                                f"• 진입가 (HTS 기준): {to_hts(sw_entry, state)}\n"
                                f"• 손절가: {to_hts(sw_sl, state)} (-25pt)\n"
                                f"• 1차 목표(본절): {to_hts(be_t, state)} (+20pt)\n"
                                f"• 2차 목표(추적): {to_hts(tr_t, state)} (+40pt~)"
                            )
                            print("\n" + msg)
                            ok = send_reliable(msg, state)
                            log_trade_event("SWITCH", sw_dir, sw_entry, state, sl_oanda=sw_sl, pnl_pts=pnl_pts, telegram_ok=ok, note=f"prev_{dr}_sl")
                            state["active_signal"] = {
                                "dir": sw_dir, "entry": sw_entry, "sl": sw_sl, "last_notified_sl": sw_sl,
                                "peak": sw_entry, "be_notified": False, "is_switch": True,
                                "source": active_signal.get("source"),
                            }
                            last_heartbeat_ts = time.time()
                        else:
                            side_kr = "롱(매수)" if dr == "LONG" else "숏(매도)"
                            actual_pnl = round_tick(cur_p - entry) if dr == "LONG" else round_tick(entry - cur_p)
                            ok = send_reliable(f"🔔 [지금 청산하세요!] {side_kr} 청산\n• HTS 청산가: {to_hts(cur_p, state)}\n• 전략 손절선: {pnl_pts:+.2f}pt | 현재가 기준: {actual_pnl:+.2f}pt", state)
                            log_trade_event("EXIT", dr, cur_p, state, sl_oanda=float(active_signal["sl"]), pnl_pts=pnl_pts, telegram_ok=ok, note=f"cur_pnl={actual_pnl:+.2f}pt")
                            state["active_signal"] = None
                        if int(state.get("daily_losses", 0)) >= 2 and not state.get("kill_switch_notified", False):
                            state["kill_switch_notified"] = True
                            send_reliable("🛑 [서킷 브레이커 발동 · 오늘은 쉬어가자!]\n금일 5분봉 손절 2회 도달로 오늘 밤 단타 신호를 자동 종료합니다.\n이런 날은 멈추고 쉬어가는 게 제일 크게 버는 거예요. 내일 본장에서 다시 뵙겠습니다!", state)
                    else:
                        state["active_signal"] = active_signal
                        last_heartbeat_ts = time.time()
                    save_bot_state(state)
            except Exception as exc:
                print(f"[신호 추적 오류] {exc}")

        elif ENABLE_5M_ALERTS and in_trading_window(now) and trades_today < MAX_TRADES_PER_DAY and int(state.get("daily_losses", 0)) < 2 and state.get("active_1h_signal") is None and not _cl_active() and not _risk_locked(state, now):
            try:
                plan = calc_position_plan(state["margin_krw"], state.get("consec_losses", 0))
                sig = evaluate_market(now, cached_bias, vol_mult=plan["vol_mult"])
                if not sig and (now.minute % 5 == 4) and (5 <= now.second <= 50):
                    pre_sig = evaluate_market(now, cached_bias, vol_mult=plan["vol_mult"], include_live_bar=True)
                    if pre_sig and pre_sig.get("bar_time") != state.get("last_5m_prealert_bar", ""):
                        state["last_5m_prealert_bar"] = pre_sig.get("bar_time", "")
                        save_bot_state(state)
                        p_src = classify_feed_source(pre_sig.get("feed", ""))
                        p_view = state if (_is_cfd(p_src) or state.get("active_1h_signal") is None) else {**state, "basis_offset": 0.0}
                        p_lim = pre_sig.get("limit_override") or (round_tick(pre_sig["entry"] - 10.0) if pre_sig["raw_dir"] == "LONG" else round_tick(pre_sig["entry"] + 10.0))
                        send_reliable(
                            f"👀 [5분봉 마감 1분 전 · 호가창 준비만! (선진입 금지)]\n"
                            f"• 예상 방향: {pre_sig['direction']} ({pre_sig.get('signal_style', '안전')})\n"
                            f"💰 현재가: {to_hts(pre_sig['entry'], p_view)} · 예상 지정가: {to_hts(p_lim, p_view)}\n"
                            f"⚠️ 1분 뒤 마감 확정 후 🚨 신호가 뜰 때만 주문 넣으세요!",
                            state,
                        )
                if sig and sig.get("bar_time") != state.get("last_signal_bar", ""):
                    sig_src = classify_feed_source(sig.get("feed", ""))
                    if state.get("active_1h_signal") is None:
                        state["price_source"] = sig_src
                        if not _is_cfd(sig_src):
                            state["basis_offset"] = 0.0
                        elif not state.get("manual_offset", False):
                            state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source=sig_src)
                    trades_today += 1
                    state["trades_today"] = trades_today
                    state["last_signal_bar"] = sig.get("bar_time", "")
                    adx_val = float(sig.get("adx", 20.0))
                    # 1H·4H·15M 정렬 + 현재가를 병렬 수집 (기존 순차 3~4회 호출 → 1회 대기)
                    h1_ok, h4_ok, m15_ok, live_now_par = _alignment_bundle(sig["raw_dir"])
                    tags = []
                    if h4_ok:
                        tags.append("4H일치")
                    if h1_ok:
                        tags.append("1H일치")
                    tags.append(f"ADX {adx_val:.1f}")
                    if float(sig.get("body_ratio", 0.0)) >= 0.6:
                        tags.append("🔥 강한 몸통")
                    if h4_ok and h1_ok:
                        grade_tag = f"💎 특급 ({' · '.join(tags)})"
                    elif h4_ok or adx_val >= 25.0:
                        grade_tag = f"🥇 우량 ({' · '.join(tags)})"
                    else:
                        grade_tag = f"⚡ 일반 ({' · '.join(tags)})"
                    jev_line = ""
                    sl_pts, be_trig, be_lock, tr_start, tr_off = SL_POINTS, BREAKEVEN_TRIGGER_PTS, BREAKEVEN_LOCK_PTS, TRAIL_START_PTS, TRAIL_OFFSET_PTS
                    if UPG["atr_risk"] and float(sig.get("atr5", 0.0)) > 0:
                        _a5 = float(sig["atr5"])
                        if _a5 > 28.0:  # 뉴스성 과변동
                            trades_today = max(0, trades_today - 1)
                            state["trades_today"] = trades_today
                            save_bot_state(state)
                            print(f"[신호 스킵] 5m ATR {_a5:.1f} > 28 (과변동)")
                            continue
                        sl_pts = float(min(32.0, max(20.0, round(1.5 * _a5))))
                        be_trig, be_lock, tr_start, tr_off = float(round(0.8 * sl_pts)), 4.0, float(round(2.0 * sl_pts)), float(round(0.8 * sl_pts))
                    _pb = _pullback_pts(sig)
                    lim_entry = sig.get("limit_entry") or (round_tick(sig["entry"] - _pb) if sig["raw_dir"] == "LONG" else round_tick(sig["entry"] + _pb))
                    lim_label = "FVG 갭 경계" if sig.get("limit_entry") else "-10pt 눌림"
                    lim_sl = round_tick(lim_entry - sl_pts) if sig["raw_dir"] == "LONG" else round_tick(lim_entry + sl_pts)
                    lim_sl_agg = round_tick(lim_entry - 40.0) if sig["raw_dir"] == "LONG" else round_tick(lim_entry + 40.0)
                    lim_be = round_tick(lim_entry + BREAKEVEN_TRIGGER_PTS) if sig["raw_dir"] == "LONG" else round_tick(lim_entry - BREAKEVEN_TRIGGER_PTS)
                    lim_tr = round_tick(lim_entry + TRAIL_START_PTS) if sig["raw_dir"] == "LONG" else round_tick(lim_entry - TRAIL_START_PTS)
                    lim_short_tp = round_tick(lim_entry + 30.0) if sig["raw_dir"] == "LONG" else round_tick(lim_entry - 30.0)
                    lim_long_tp = round_tick(lim_entry + (100.0 if (h4_ok and h1_ok) else 70.0)) if sig["raw_dir"] == "LONG" else round_tick(lim_entry - (100.0 if (h4_ok and h1_ok) else 70.0))
                    tp_guide = "🚀 추세 대폭발 구간! (길게 목표가 우선)" if (h4_ok and h1_ok) else ("🥇 우량 탄력 구간 (추적 따라가기)" if (h4_ok or adx_val >= 25.0) else "⚡ 일반 구간 (짧게 목표가 익절 권장)")
                    view_state = state if (_is_cfd(sig_src) or state.get("active_1h_signal") is None) else {**state, "basis_offset": 0.0}
                    live_now = live_now_par or sig["entry"]
                    dist_pts = (live_now - lim_entry) if sig["raw_dir"] == "LONG" else (lim_entry - live_now)
                    if dist_pts >= 30.0:
                        trades_today = max(0, trades_today - 1)
                        state["trades_today"] = trades_today
                        save_bot_state(state)
                        print(f"[신호 스킵] 이미 지정가 대비 +{dist_pts:.1f}pt 선행 이탈로 추격 방지 스킵")
                        continue
                    if dist_pts >= 20.0:
                        live_status_line = f"🚫 현재가 {to_hts(live_now, view_state)} (+{dist_pts:.1f}pt 이탈 · 추격 금지, 지정가만 대기)"
                    elif dist_pts > 0.0:
                        live_status_line = f"💰 현재가 {to_hts(live_now, view_state)} (지정가까지 {dist_pts:.1f}pt 눌림 대기)"
                    else:
                        live_status_line = f"⚡ 현재가 {to_hts(live_now, view_state)} (지정가 도달! 즉시 진입 구간)"
                    grade_short = "💎특급(15m+ST)" if m15_ok else ("🥇우량" if (h4_ok or adx_val >= 25.0) else "⚡일반")
                    side_icon = "🟢 롱" if sig["raw_dir"] == "LONG" else "🔴 숏"
                    warn_chase = " 🚫추격금지" if dist_pts >= 20.0 else ""
                    msg = (
                        f"🚨 [{sig.get('signal_style', '안전')} · {grade_short}] #{trades_today} {side_icon}\n"
                        f"👉 지정가: {to_hts(lim_entry, view_state)} (현재 {to_hts(live_now, view_state)}{warn_chase})\n"
                        f"🛑 손절: {to_hts(lim_sl, view_state)} (-{sl_pts:.0f}pt) / {to_hts(lim_sl_agg, view_state)} (-40pt)\n"
                        f"🎯 목표: +30pt (짧게) · +{100 if (h4_ok and h1_ok) else 70}pt (길게)\n"
                        f"{need_margin_line(sl_pts)}"
                    )
                    print("\n" + msg)
                    sig_id_5m = str(int(time.time()))
                    ok = send_reliable(msg, state, reply_markup=entry_confirm_markup("5m", sig_id_5m))
                    log_trade_event("ENTRY", sig["raw_dir"], lim_entry, state, sl_oanda=lim_sl, telegram_ok=ok, note=f"{sig['regime']} | {sig['strategy']} | pull-10pt")
                    queue_entry_chart(sig["raw_dir"], lim_entry, lim_sl, float(view_state.get("basis_offset", 43.5)), timeframe="5")
                    last_heartbeat_ts = time.time()
                    state["active_signal"] = {
                        "signal_id": sig_id_5m,
                        "status": "PENDING",
                        "created_at": time.time(),
                        "expires_at": time.time() + (180.0 if _pb < 10.0 else 600.0),
                        "sl_pts": sl_pts, "be_trig": be_trig, "be_lock": be_lock, "tr_start": tr_start, "tr_off": tr_off,
                        "dir": sig["raw_dir"], "entry": lim_entry, "sl": lim_sl,
                        "last_notified_sl": lim_sl, "peak": lim_entry,
                        "be_notified": False, "is_switch": False,
                        "source": sig_src,
                    }
                    save_bot_state(state)
                    time.sleep(2)
            except Exception as exc:
                print(f"[오류] {exc}")

        else:
            _idle_key = (str(cached_bias[0]), int(cached_bias[1]) if len(cached_bias) > 1 else 0,
                         int(state.get("margin_krw", 0)), int(trades_today),
                         bool(state.get("active_1h_signal")), bool(_risk_locked(state, now)))
            if idle_log_due(idle_log, time.time(), _idle_key):
                print(f"[{now.strftime('%H:%M:%S')}] 대기 중 ({cached_bias[0]}, 증거금 {state['margin_krw']:,}원, 금일 {trades_today}/{MAX_TRADES_PER_DAY})")

        wait_until = time.time() + CHECK_INTERVAL_SEC
        while time.time() < wait_until:
            poll_telegram_commands(state, cached_bias)
            time.sleep(0.5)


if __name__ == "__main__":
    main()
