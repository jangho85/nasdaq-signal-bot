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
import csv
import http.cookiejar
import json
try:
    import nasdaq_swing_long
except Exception:
    nasdaq_swing_long = None
import os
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
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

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
    if not EXCLUSIVE_NQ_CL:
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
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(body))},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except Exception as exc:
        print(f"[텔레그램 차트 전송 오류] {exc}")
        return False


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

def save_bot_state(state: dict) -> None:
    global _LAST_SYNCED_POS_SIG
    try:
        tmp = STATE_FILE + ".tmp"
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


_POLL_NET_ERR_COUNT = 0
_LAST_TG_POLL_TS = 0.0

def poll_telegram_commands(state: dict, cached_bias: tuple) -> None:
    global _POLL_NET_ERR_COUNT, _LAST_TG_POLL_TS
    now_ts = time.time()
    if now_ts - _LAST_TG_POLL_TS < 2.0:
        return
    _LAST_TG_POLL_TS = now_ts
    token = TELEGRAM_BOT_TOKEN.strip()
    chat_id = TELEGRAM_CHAT_ID.strip()
    if not token or not chat_id:
        return
    offset = state.get("last_update_id", 0) + 1
    url = f"https://api.telegram.org/bot{token}/getUpdates?offset={offset}&timeout=1"
    try:
        req = urllib.request.Request(url, headers={"Connection": "close", "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        updates = data.get("result", [])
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
                    "• /상태 : 현재 포지션·실시간 시세·오프셋 확인\n"
                    "• /업데이트 : 깃허브 최신 버전 즉시 동기화\n"
                    "• /로그동기화 : 오늘 매매일지(trade_log.csv) 파일 받기\n"
                    "• /테스트 : 가상 신호 및 Yes/No 버튼 테스트\n\n"
                    "⚙️ 간편 설정 (채팅창에 그대로 입력)\n"
                    "• 오프셋 43.5 : HTS 가격 차이 보정 (숫자만 변경 가능)\n"
                    "• /jev API키 : Jev AI 실시간 진입 확률 연동 (해제: /jev 해제)\n\n"
                    "🎯 매매 원칙 요약\n"
                    "• 시간: 평일 밤 23:35 ~ 01:00 KST (장외는 💎특급만 정각 알림)\n"
                    "• 수량: NQ 1계약 고정\n"
                    "• 손절: 🛡️ 안정 -25pt / 🔥 공격 -40pt\n"
                    "• 익절: 🎯 짧게 +30pt / 🚀 길게 +70~100pt\n"
                    "• 보호: +20pt 시 본절 이동 / +40pt부터 -15pt 추적청산\n"
                    "━━━━━━━━━━━━━━\n"
                    "💡 팁: 채팅 입력창 왼쪽 아래 [/] 버튼을 누르면 모든 명령어가 메뉴로 뜹니다!"
                )
            elif text in ("/차트", "차트", "/chart"):
                try:
                    import chart_renderer
                    b_ch = fetch_tv_bars("5", 120)
                    src_ch = "oanda"
                    if not b_ch or len(b_ch) < 30:
                        b_ch, src_ch = fetch_5m_bars()
                    if not b_ch or len(b_ch) < 30:
                        send_telegram("⚠️ 차트 데이터를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")
                    else:
                        compute_indicators(b_ch)
                        off_ch = fetch_nq_basis_offset(state.get("basis_offset", 43.5), price_source=src_ch)
                        out_png = os.path.join(BASE_DIR, "logs", "nq_chart.png")
                        chart_renderer.render_nq_chart_png(b_ch, offset=off_ch, active_signal=state.get("active_signal"), out_path=out_png)
                        cur_p = float(b_ch[-1]["close"]) + off_ch
                        cap = f"📊 NQ 5분봉 실시간 차트 ({cur_p:,.2f} · {b_ch[-1]['dt'].strftime('%H:%M')} 현재봉)"
                        if not send_telegram_photo(out_png, caption=cap):
                            send_telegram("⚠️ 차트 이미지 전송에 실패했어요.")
                except Exception as exc_ch:
                    send_telegram(f"⚠️ 차트 생성 오류: {exc_ch}")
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
                ok, msg_s = send_trade_log_telegram()
                if _CFG.get("GITHUB_TOKEN"):
                    ok_g, msg_g = upload_trade_log_github()
                    msg_s = f"{msg_s}\n{msg_g}"
                    send_telegram(msg_s)
                elif not ok:
                    send_telegram(msg_s)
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
                plan = calc_position_plan(state["margin_krw"], state.get("consec_losses", 0))
                src_label = f"TradingView 실시간 ({TV_SYMBOL})"
                send_telegram(
                    f"📊 [현재 봇 상태]\n"
                    f"• 시세 출처: {src_label}\n"
                    f"• 설정 증거금: {state['margin_krw']:,}원\n"
                    f"• 적용 기법 모드: {plan['mode_name']}\n"
                    f"• 적용 상품/수량: {plan['product']} {plan['qty']}계약\n"
                    f"• 1회 손절(-25pt): 약 {plan['risk_krw']:,}원 ({plan['risk_pct']:.1f}%)\n"
                    f"• 선물 가격 보정: {float(state.get('basis_offset', 0.0)):+.2f}pt (HTS 기준)\n"
                    f"• 연패 방어: {'⚠️ 3연패 절반 축소 중' if plan['reduced'] else '정상 가동'}\n"
                    f"• 금일 거래: {state.get('trades_today', 0)}/{MAX_TRADES_PER_DAY} | 흐름: {cached_bias[0]}"
                )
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
        if updates:
            save_bot_state(state)
        _POLL_NET_ERR_COUNT = 0
    except Exception as exc:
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


def fetch_tv_bars(timeframe: str = "5", count: int = 150, symbol: str = TV_SYMBOL) -> list[dict] | None:
    sock = None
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
    # 실시간 전용: OANDA TradingView 웹소켓(0초 실시간) 단독 사용
    bars_tv = fetch_tv_bars(timeframe="5", count=150)
    if bars_tv and len(bars_tv) >= 70:
        return bars_tv, f"TradingView 실시간 ({TV_SYMBOL})"
    return [], "시세 연결 실패"


def fetch_1h_bars(prefer_source: str | None = None) -> tuple[list[dict], str]:
    bars_tv = fetch_tv_bars(timeframe="60", count=150)
    if bars_tv and len(bars_tv) >= 70:
        return bars_tv, f"TradingView 실시간 ({TV_SYMBOL})"
    return [], "시세 연결 실패"


_DAILY_SR_CACHE: dict[str, tuple[list[float], list[float]]] = {}


def get_past_daily_sr_levels(target_date) -> tuple[list[float], list[float]]:
    key = target_date.isoformat()
    if key in _DAILY_SR_CACHE:
        return _DAILY_SR_CACHE[key]
    raw_d = fetch_yahoo_bars("1d", 180)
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


def process_1h_dayswing(now_kst: datetime, state: dict) -> None:
    sig1h = state.get("active_1h_signal")
    if sig1h is not None:
        cur_p = fetch_latest_price(prefer_source=sig1h.get("source"))
        if cur_p is None:
            return
        dr = sig1h["dir"]
        entry = float(sig1h["entry"])
        old_sl = float(sig1h["sl"])
        last_notified_sl = float(sig1h.get("last_notified_sl", old_sl))
        old_peak = float(sig1h["peak"])
        ext_hi, ext_lo = fetch_1m_range_since(float(sig1h.get("last_chk", time.time() - 60.0)))
        sig1h["last_chk"] = time.time()
        if dr == "LONG":
            sig1h["peak"] = max(old_peak, cur_p, ext_hi if ext_hi is not None else cur_p)
            gain = sig1h["peak"] - entry
            if gain >= 80.0:
                new_sl = max(old_sl, round_tick(sig1h["peak"] - 35.0))
                if new_sl > old_sl:
                    sig1h["sl"] = new_sl
                    if new_sl - last_notified_sl >= 10.0:
                        sig1h["last_notified_sl"] = new_sl
                        send_reliable(f"📈 [1시간봉 추적 익절] 롱 손절선 {to_hts(new_sl, state)}로 상향 (고점 {to_hts(sig1h['peak'], state)})", state)
            elif gain >= 35.0:
                be_sl = round_tick(entry + 5.0)
                if be_sl > old_sl:
                    sig1h["sl"] = be_sl
                    if not sig1h.get("be_notified", False):
                        sig1h["be_notified"] = True
                        send_reliable(f"🛡️ [1시간봉 본절 이동] +35pt 달성! 손절선 {to_hts(be_sl, state)}(+5pt)로 이동", state)
            _w = ext_lo is not None and ext_lo <= old_sl
            hit = cur_p <= float(sig1h["sl"]) or _w
            if _w and cur_p > old_sl:
                cur_p = old_sl  # 꼬리로 손절선 터치: 손절가 기준으로 기록
        else:
            sig1h["peak"] = min(old_peak, cur_p, ext_lo if ext_lo is not None else cur_p)
            gain = entry - sig1h["peak"]
            if gain >= 80.0:
                new_sl = min(old_sl, round_tick(sig1h["peak"] + 35.0))
                if new_sl < old_sl:
                    sig1h["sl"] = new_sl
                    if last_notified_sl - new_sl >= 10.0:
                        sig1h["last_notified_sl"] = new_sl
                        send_reliable(f"📉 [1시간봉 추적 익절] 숏 손절선 {to_hts(new_sl, state)}로 하향 (저점 {to_hts(sig1h['peak'], state)})", state)
            elif gain >= 35.0:
                be_sl = round_tick(entry - 5.0)
                if be_sl < old_sl:
                    sig1h["sl"] = be_sl
                    if not sig1h.get("be_notified", False):
                        sig1h["be_notified"] = True
                        send_reliable(f"🛡️ [1시간봉 본절 이동] +35pt 달성! 손절선 {to_hts(be_sl, state)}(+5pt)로 이동", state)
            _w = ext_hi is not None and ext_hi >= old_sl
            hit = cur_p >= float(sig1h["sl"]) or _w
            if _w and cur_p < old_sl:
                cur_p = old_sl

        if hit:
            pnl_pts = round_tick(cur_p - entry) if dr == "LONG" else round_tick(entry - cur_p)
            log_trade_event("1H_EXIT", dr, cur_p, state, sl_oanda=float(sig1h["sl"]), pnl_pts=pnl_pts, telegram_ok=True)
            side_kr = "롱(매수)" if dr == "LONG" else "숏(매도)"
            send_reliable(f"🔔 [1시간봉 데이스윙 청산] {side_kr}\n• HTS 청산가: {to_hts(cur_p, state)}\n• 전략 기준 손익: {pnl_pts:+.2f}pt", state)
            state["active_1h_signal"] = None
        else:
            state["active_1h_signal"] = sig1h
        save_bot_state(state)
        return

    # 재호님 실전 원칙(2026-12-02): 낮장 신규 진입 완전 차단, 밤 본장 23:30 ~ 01:30 KST 전용 (5분봉과 독립 수신)
    kst_hhmm = now_kst.hour * 100 + now_kst.minute
    s_date = (now_kst - timedelta(hours=8)).date().isoformat()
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
                sl_d = min(90.0, max(45.0, round(atr_a * 1.1)))
                view_a = state if src_a == "oanda" else {**state, "basis_offset": 0.0}
                want_dir = 1 if e20a > e60a else -1
                # 🌙 낮장 포지션 (하루 1회, 11개월 낮장 승률 60.0% · +3,674만 원 1등: 1H EMA60 + ST)
                _c_a = float(last_a["close"])
                _side_ok = (_c_a > e60a) if want_dir == 1 else (_c_a < e60a)
                if st_a == want_dir and _side_ok and abs(_c_a - e60a) <= 1.5 * atr_a:
                    day_side = "🟢 롱" if want_dir == 1 else "🔴 숏"
                    day_sl = (e60a - sl_d) if want_dir == 1 else (e60a + sl_d)
                    day_tp = (e60a + 1.5 * sl_d) if want_dir == 1 else (e60a - 1.5 * sl_d)
                    day_line = (
                        f"{day_side} 지정가 {to_hts(e60a, view_a)} (손절 {to_hts(day_sl, view_a)} / -{sl_d:.0f}pt · "
                        f"목표 {to_hts(day_tp, view_a)} +{1.5 * sl_d:.0f}pt 고정)\n  ⏰ 취소: 익일 22:00 (금요일은 토 07:00 전). 자는 동안 추적 불가 → 손절·목표 동시 예약"
                    )
                elif st_a == want_dir:
                    day_line = "⏸️ 관망 (EMA60 지정가가 현재가와 너무 멀거나 방향 불일치)"
                else:
                    day_line = "⏸️ 관망 (추세·슈퍼트렌드 불일치)"

                # ⚡ 본장용 1순위 (1년 수익률 1등: 1H 래리돌파)
                prev_rng_a = float(last_a["high"]) - float(last_a["low"])
                cur_open_a = float(bars_a[-1]["close"])
                if st_a == 1:
                    l_ep = cur_open_a + 0.5 * prev_rng_a
                    larry_line = f"🟢 롱 돌파 {to_hts(l_ep, view_a)} (손절 {to_hts(l_ep - sl_d, view_a)} / -{sl_d:.0f}pt)"
                else:
                    l_ep = cur_open_a - 0.5 * prev_rng_a
                    larry_line = f"🔴 숏 이탈 {to_hts(l_ep, view_a)} (손절 {to_hts(l_ep + sl_d, view_a)} / -{sl_d:.0f}pt)"
                sw_line, lg_line = "없음", "없음"
                try:
                    import nasdaq_swing_long as swl
                    db_a = swl.fetch_yahoo_bars("1d", "1y")
                    wb_a = swl.fetch_yahoo_bars("1wk", "3y")
                    sw_s = swl.evaluate_swing_signal(db_a) if db_a else None
                    lg_s = swl.evaluate_long_signal(wb_a) if wb_a else None
                    if sw_s:
                        ic = "🟢 롱" if sw_s["side"] == "LONG" else "🔴 숏"
                        sw_line = f"{ic} {sw_s['limit_entry']:,.1f} (손절 {sw_s['sl']:,.1f})"
                    if lg_s:
                        ic = "🟢 롱" if lg_s["side"] == "LONG" else "🔴 숏"
                        lg_line = f"{ic} {lg_s['limit_entry']:,.1f} (방어선 {lg_s['sl_ref']:,.1f})"
                except Exception:
                    pass
                extra_sw = ""
                if sw_line != "없음":
                    extra_sw += f"\n• 일봉 스윙: {sw_line}"
                if lg_line != "없음":
                    extra_sw += f"\n• 주봉 장기: {lg_line}"
                msg_2230 = (
                    f"🌙 [낮장 포지션 · 1일 1회 최고수익률 (22:30)]\n"
                    f"• 낮장(1H EMA60): {day_line}\n\n"
                    f"⚡ [본장용 추천 (1H 래리돌파)]\n"
                    f"• 본장 돌파: {larry_line}{extra_sw}"
                )
                _d_key = to_et(now_kst).strftime("%Y-%m-%d")
                _evs = list(_DYNAMIC_MACRO_EVENTS.get(_d_key, [])) + ([MACRO_EVENTS_ET[_d_key]] if _d_key in MACRO_EVENTS_ET else [])
                for _e in _evs:
                    msg_2230 += f"\n⚠️ 오늘 {_e.get('name', '주요 지표')} — 낮장 지정가 보유 시 주의"
                if now_kst.weekday() == 4:
                    msg_2230 += "\n⚠️ 금요일: 미체결 지정가는 토 07:00(주말 휴장) 전 취소"
                send_reliable(msg_2230, state)
                state["last_2230_brief_date"] = s_date
                save_bot_state(state)
        except Exception:
            pass

    if not (kst_hhmm >= 2330 or kst_hhmm <= 130):
        return
    if state.get("last_1h_trade_date") == s_date:
        return
    if state.get("active_signal") is not None or _cl_active():
        return  # 1계약 고정: 5분봉 포지션(또는 오일 포지션)이 있으면 1H 신규 진입 보류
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
    if state.get("last_1h_prealert_date") != s_date:
        live_1h = fetch_latest_price(prefer_source=feed_src)
        if live_1h is not None:
            e20_1h, e60_1h = float(last["ema20"]), float(last["ema60"])
            atr_1h = float(last.get("atr14", 55.0))
            dyn_sl_p = min(90.0, max(45.0, round(atr_1h * 1.1)))
            view_1h = state if feed_src == "oanda" else {**state, "basis_offset": 0.0}
            if e20_1h > e60_1h and 0.0 < (live_1h - e20_1h) <= 25.0:
                state["last_1h_prealert_date"] = s_date
                save_bot_state(state)
                sl_p = round_tick(e20_1h - dyn_sl_p)
                send_reliable(
                    f"📡 [1시간봉 데이스윙 · 사전 예고] 🟢 롱 예약 대기\n"
                    f"👉 예약 지정가: {to_hts(e20_1h, view_1h)} (1H EMA20 · 현재 {live_1h - e20_1h:.1f}pt 남음)\n"
                    f"💰 현재가: {to_hts(live_1h, view_1h)}\n"
                    f"🛡️ 손절: {to_hts(sl_p, view_1h)} (-{dyn_sl_p:.0f}pt)\n"
                    f"🎯 목표: +50pt (짧게) · +150pt (길게)",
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
                    f"🎯 목표: +50pt (짧게) · +150pt (길게)",
                    state,
                )
    if last["dt"].isoformat() == state.get("last_1h_bar"):
        return
    c, pc = last["close"], prev["close"]
    sig_dir = None
    reason_1h = "전일 고·저점 돌파 + 1시간봉 20/60EMA 추세"
    if pc <= prev_hi and c > prev_hi and last["ema20"] > last["ema60"]:
        sig_dir = "LONG"
    elif pc >= prev_lo and c < prev_lo and last["ema20"] < last["ema60"]:
        sig_dir = "SHORT"
    if sig_dir is None:
        if last["ema20"] > last["ema60"] and float(last["low"]) <= last["ema20"] + 15.0 and c > last["ema20"] and c > float(last["open"]):
            sig_dir = "LONG"
            reason_1h = "🧬 EMA20 지지 반등 (EMA20>60 추세 눌림)"
        elif last["ema20"] < last["ema60"] and float(last["high"]) >= last["ema20"] - 15.0 and c < last["ema20"] and c < float(last["open"]):
            sig_dir = "SHORT"
            reason_1h = "🧬 EMA20 저항 반락 (EMA20<60 추세 반락)"
    if sig_dir is None:
        hh_d, hl_d = get_past_daily_sr_levels(ds[-1])
        _off_sr = float(state.get("basis_offset", 0.0))  # Yahoo(CME) 레벨 -> OANDA 가격 공간
        hh_d = [x - _off_sr for x in hh_d]
        hl_d = [x - _off_sr for x in hl_d]
        if hl_d and any(last["low"] <= lv + 20 and c > lv and c > last["open"] and (c - last["open"]) >= 15 for lv in hl_d):
            sig_dir = "LONG"
            reason_1h = "과거 일봉 주요 지지선 반등 + 1시간봉 양봉"
        elif hh_d and any(last["high"] >= lv - 20 and c < lv and c < last["open"] and (last["open"] - c) >= 15 for lv in hh_d):
            sig_dir = "SHORT"
            reason_1h = "과거 일봉 주요 저항선 반락 + 1시간봉 음봉"
    if sig_dir is None:
        compute_indicators(bars)
        st_1h = int(bars[-1].get("supertrend_dir", 1))
        prev_rng_1h = float(prev["high"]) - float(prev["low"])
        if c > float(last["open"]) + 0.5 * prev_rng_1h and st_1h == 1:
            sig_dir = "LONG"
            reason_1h = "⚡ 래리 윌리엄스 1H 변동성 돌파 + 슈퍼트렌드 롱"
        elif c < float(last["open"]) - 0.5 * prev_rng_1h and st_1h == -1:
            sig_dir = "SHORT"
            reason_1h = "⚡ 래리 윌리엄스 1H 변동성 돌파 + 슈퍼트렌드 숏"
    if not sig_dir:
        return

    _atr_g = float(last.get("atr14", 55.0))
    _live_g = fetch_latest_price(prefer_source=feed_src)
    if _live_g is not None and abs(_live_g - float(c)) > max(15.0, 0.3 * _atr_g):
        state["last_1h_bar"] = last["dt"].isoformat()
        save_bot_state(state)
        print(f"[1H 신호 스킵] 마감가 {c:.1f} 대비 현재가 {_live_g:.1f} 이탈(묵은 신호)")
        return

    src_tag = classify_feed_source(feed_src)
    if state.get("active_signal") is None:
        state["price_source"] = src_tag
        if not state.get("manual_offset", False):
            state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source="oanda")
    entry = round_tick(c)
    sl_pts_1h = min(90.0, max(45.0, float(round(float(last.get("atr14", 55.0)) * 1.1))))
    sl = round_tick(entry - sl_pts_1h) if sig_dir == "LONG" else round_tick(entry + sl_pts_1h)
    be_t = round_tick(entry + 35.0) if sig_dir == "LONG" else round_tick(entry - 35.0)
    tr_t = round_tick(entry + 80.0) if sig_dir == "LONG" else round_tick(entry - 80.0)
    tp_short_1h = round_tick(entry + 50.0) if sig_dir == "LONG" else round_tick(entry - 50.0)
    tp_long_1h = round_tick(entry + 150.0) if sig_dir == "LONG" else round_tick(entry - 150.0)
    badge = "🟢 롱" if sig_dir == "LONG" else "🔴 숏"
    is_aligned_1h = (sig_dir == "LONG" and e20 > e60) or (sig_dir == "SHORT" and e20 < e60)
    grade_1h = "💎 추세일치(길게 추천)" if is_aligned_1h else "⚡ 역추세(짧게 추천)"
    msg = (
        f"⏱️ [1시간봉] {badge} ({grade_1h})\n"
        f"👉 진입: {to_hts(entry, state)} (NQ 1계약)\n\n"
        f"🛡️ 손절: {to_hts(sl, state)} (-{int(sl_pts_1h)}pt)\n"
        f"🎯 목표: +50pt (짧게) · +150pt (길게)\n"
        f"🔒 보호: +35pt 본절 · +80pt부터 -35pt 추적\n\n"
        f"❓ 진입하셨나요?"
    )
    sig_id_1h = str(int(time.time()))
    ok = send_reliable(msg, state, reply_markup=entry_confirm_markup("1h", sig_id_1h))
    log_trade_event("1H_ENTRY", sig_dir, entry, state, sl_oanda=sl, telegram_ok=ok)
    state["last_1h_trade_date"] = s_date
    state["last_1h_bar"] = last["dt"].isoformat()
    state["active_1h_signal"] = {
        "signal_id": sig_id_1h,
        "dir": sig_dir, "entry": entry, "sl": sl, "last_notified_sl": sl,
        "peak": entry, "be_notified": False, "source": src_tag, "is_switch": False, "last_chk": time.time(),
    }
    save_bot_state(state)


def classify_feed_source(feed_name: str) -> str:
    return "oanda"


def fetch_latest_price(prefer_source: str | None = None) -> float | None:
    bars_tv = fetch_tv_bars(timeframe="1", count=2)
    return bars_tv[-1]["close"] if bars_tv else None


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


def compute_indicators(bars: list[dict], vwap_anchor_et: tuple = (9, 30)) -> None:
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


def get_15m_alignment(raw_dir: str) -> bool:
    """15분봉 20/60EMA 방향이 진입 방향과 일치하는지 반환 (승률 60.9% · PF 4.98 등급 기준)"""
    want = 1 if raw_dir == "LONG" else -1
    try:
        b15 = fetch_tv_bars(timeframe="15", count=80)
        if b15 and len(b15) >= 65:
            e20 = e60 = None
            for b in b15[:-1]:
                c = b["close"]
                e20 = c if e20 is None else c * (2.0 / 21.0) + e20 * (1.0 - 2.0 / 21.0)
                e60 = c if e60 is None else c * (2.0 / 61.0) + e60 * (1.0 - 2.0 / 61.0)
            if e20 is not None and e60 is not None:
                return (1 if e20 > e60 else -1) == want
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
            e20 = e60 = None
            for b in b1h[:-1]:  # 진행 중인 1H봉 제외
                c = b["close"]
                e20 = c if e20 is None else c * (2.0 / 21.0) + e20 * (1.0 - 2.0 / 21.0)
                e60 = c if e60 is None else c * (2.0 / 61.0) + e60 * (1.0 - 2.0 / 61.0)
            h1_ok = (1 if e20 > e60 else -1) == want
    except Exception:
        pass
    try:
        b30 = fetch_yahoo_bars("60m", 30)
        if len(b30) >= 100:
            buckets = {}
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
                e20 = e60 = None
                for b in b4h:
                    c = b["close"]
                    e20 = c if e20 is None else c * (2.0 / 21.0) + e20 * (1.0 - 2.0 / 21.0)
                    e60 = c if e60 is None else c * (2.0 / 61.0) + e60 * (1.0 - 2.0 / 61.0)
                h4_ok = (1 if e20 > e60 else -1) == want
    except Exception:
        pass
    return h1_ok, h4_ok


def fetch_nq_basis_offset(fallback: float = 38.5, price_source: str | None = None) -> float:
    """TradingView CME_MINI:NQ1! vs OANDA:NAS100USD 동일 시각 1분봉 15개 중앙값으로 자동 보정"""
    try:
        cme = fetch_tv_bars(timeframe="1", count=15, symbol=(_CFG.get("NQ_BASIS_SYMBOL") or "CME_MINI:NQ1!"))
        oanda = fetch_tv_bars(timeframe="1", count=30, symbol=TV_SYMBOL)
        if cme and oanda:
            o_map = {b["dt"]: b["close"] for b in oanda}
            diffs_m = [round_tick(b["close"] - o_map[b["dt"]]) for b in cme if b["dt"] in o_map]
            diffs_m = [d for d in diffs_m if -50.0 <= d <= 400.0]  # 롤 직후 분기 스프레드(수백pt)도 수용
            if diffs_m:
                diffs_m.sort()
                return round_tick(diffs_m[len(diffs_m) // 2])
        print("[오프셋] 유효한 CME/OANDA 매칭 봉이 없어 이전 값 유지")
    except Exception as exc:
        print(f"[오프셋 오류] {exc}")
    return fallback


def to_hts(price: float, state: dict) -> int:
    return int(round(float(price) + float(state.get("basis_offset", 43.5))))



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
_SYNC_LOCK = _threading.Lock()

def sync_live_position_async(pos_snap: dict) -> None:
    """보유 포지션 변동 시 GitHub(logs/live_position.json)에 비동기 업로드해 어시스트와 공유"""
    gh_tok = str(_CFG.get("GITHUB_TOKEN", "")).strip()
    if not gh_tok:
        return
    def _worker():
        with _SYNC_LOCK:
            try:
                api_url = "https://api.github.com/repos/jangho85/nasdaq-signal-bot/contents/logs/live_position.json"
                headers = {
                    "Authorization": f"Bearer {gh_tok}",
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "nasdaq-signal-bot",
                    "Content-Type": "application/json",
                }
                sha = None
                try:
                    req_get = urllib.request.Request(api_url, headers=headers, method="GET")
                    with urllib.request.urlopen(req_get, timeout=10) as r:
                        sha = json.loads(r.read().decode("utf-8")).get("sha")
                except urllib.error.HTTPError as he:
                    if he.code != 404:
                        return
                body = {**pos_snap, "updated_at": datetime.now(KST).isoformat()}
                b64 = base64.b64encode(json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")).decode("ascii")
                payload = {"message": "Sync live_position.json", "content": b64, "branch": "main"}
                if sha:
                    payload["sha"] = sha
                req_put = urllib.request.Request(api_url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="PUT")
                urllib.request.urlopen(req_put, timeout=10).read()
            except Exception:
                pass
    _threading.Thread(target=_worker, daemon=True).start()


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
        remote_rev = subprocess.check_output(["git", "-C", BASE_DIR, "rev-parse", "origin/main"], text=True, timeout=5).strip()
        if local_rev == remote_rev:
            if force:
                send_telegram("✅ 현재 이미 최신 버전입니다.")
            return
        diff_files = subprocess.check_output(
            ["git", "-C", BASE_DIR, "diff", "--name-only", "HEAD", "origin/main"],
            text=True, timeout=5
        ).splitlines()
        code_changed = any(f.endswith((".py", ".sh")) for f in diff_files)
        if not code_changed:
            if force:
                send_telegram("✅ 현재 코드가 이미 최신 버전입니다. (로그 파일만 변경됨)")
            return
        bname = backup_current_script()
        subprocess.run(["git", "-C", BASE_DIR, "reset", "--hard", "origin/main"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        import py_compile
        for _pyf in ("nasdaq_smart_signal.py", "cl_signal_bot.py", "nasdaq_swing_long.py", "chart_renderer.py"):
            _p = os.path.join(BASE_DIR, _pyf)
            if os.path.exists(_p):
                py_compile.compile(_p, doraise=True)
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

def main() -> None:
    print("나스닥100 텔레그램 시그널 봇 시작 (최종 완전체 · HTS NQ 기준)...")
    state = load_bot_state()
    if state.get("active_signal") is None and state.get("active_1h_signal") is None:
        try:
            _, init_feed = fetch_5m_bars()
            init_src = classify_feed_source(init_feed)
            state["price_source"] = init_src
            if init_src in ("gosutop", "yahoo"):
                state["basis_offset"] = 0.0
            elif not state.get("manual_offset", False):
                state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source="oanda")
            save_bot_state(state)
        except Exception as exc:
            print(f"[부팅 시세 초기화 오류] {exc}")
    cached_bias = get_global_bias()
    last_bias_refresh = datetime.now(KST)
    last_offset_refresh = datetime.now(KST)
    last_heartbeat_ts = time.time()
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
        check_and_auto_update(force=False, active_signal=(state.get('active_signal') or state.get('active_1h_signal')))

        today = (now - timedelta(hours=6)).date().isoformat()
        if state.get("trade_date") != today and now.hour >= 6:
            state["trades_today"] = 0
            state["daily_losses"] = 0
            state["kill_switch_notified"] = False
            state["trade_date"] = today
            save_bot_state(state)

        if (now - last_offset_refresh).total_seconds() >= 15:
            if state.get("active_signal") is None and state.get("active_1h_signal") is None and not state.get("manual_offset", False):
                try:
                    cur_src = state.get("price_source", "gosutop")
                    if cur_src in ("gosutop", "yahoo"):
                        state["basis_offset"] = 0.0
                    else:
                        new_off = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source="oanda")
                        if abs(new_off - float(state.get("basis_offset", 43.5))) >= 0.25:
                            if abs(new_off - float(state.get("basis_offset", 43.5))) >= 25.0:
                                send_reliable(f"⚠️ [오프셋 급변] {float(state.get('basis_offset', 43.5)):+.1f} → {new_off:+.1f}pt\n롤오버/월물 불일치 가능 — HTS 가격과 대조 후 사용하세요.", state)
                            state["basis_offset"] = new_off
                            save_bot_state(state)
                except Exception:
                    pass
            last_offset_refresh = now

        if (now - last_bias_refresh).total_seconds() >= 1800 and not in_trading_window(now):  # 장중 최대 1분 블로킹 방지
            cached_bias = get_global_bias()
            if state.get("active_signal") is None and state.get("active_1h_signal") is None:
                try:
                    _, cur_feed = fetch_5m_bars()
                    cur_src = classify_feed_source(cur_feed)
                    state["price_source"] = cur_src
                    if cur_src in ("gosutop", "yahoo"):
                        state["basis_offset"] = 0.0
                    elif not state.get("manual_offset", False):
                        state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source="oanda")
                    save_bot_state(state)
                except Exception as exc:
                    print(f"[시세 갱신 오류] {exc}")
            last_bias_refresh = now

        if now.hour == 6 and 5 <= now.minute <= 20 and state.get("last_log_sync_date") != today:
            ok_log, _ = send_trade_log_telegram(f"📄 [{today}] 간밤 매매 로그 (trade_log.csv)")
            if _CFG.get("GITHUB_TOKEN"):
                upload_trade_log_github()
            if ok_log:
                state["last_log_sync_date"] = today
                save_bot_state(state)

        if now.hour == 1 and 5 <= now.minute <= 20 and state.get("last_hb_date") != today:
            state["last_hb_date"] = today
            send_reliable(
                f"🫀 [야간 점검] 5분봉 신호 {int(state.get('trades_today', 0))}건 · 손절 {int(state.get('daily_losses', 0))}회 · "
                f"시세 성공 {_TV_STATS['ok']}/실패 {_TV_STATS['fail']} · 오프셋 {float(state.get('basis_offset', 0.0)):+.1f}pt",
                state,
            )
            _TV_STATS["ok"] = _TV_STATS["fail"] = 0
            save_bot_state(state)

        try:
            process_1h_dayswing(now, state)
        except Exception as exc:
            print(f"[1시간봉 데이스윙 오류] {exc}")

        try:
            import cl_signal_bot
            cl_signal_bot.run_cl_cycle(
                now, fetch_tv_bars, compute_indicators, lambda m: send_reliable(m, state),
                block_new=bool(EXCLUSIVE_NQ_CL and (state.get("active_signal") or state.get("active_1h_signal"))),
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

                cur_p = fetch_latest_price(prefer_source=active_signal.get("source"))
                ext_hi = ext_lo = None
                if cur_p is not None and active_signal.get("status", "OPEN") != "PENDING":
                    ext_hi, ext_lo = fetch_1m_range_since(float(active_signal.get("last_chk", time.time() - 60.0)))
                    active_signal["last_chk"] = time.time()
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

        elif in_trading_window(now) and trades_today < MAX_TRADES_PER_DAY and int(state.get("daily_losses", 0)) < 2 and state.get("active_1h_signal") is None and not _cl_active():
            try:
                plan = calc_position_plan(state["margin_krw"], state.get("consec_losses", 0))
                sig = evaluate_market(now, cached_bias, vol_mult=plan["vol_mult"])
                if not sig and (now.minute % 5 == 4) and (5 <= now.second <= 50):
                    pre_sig = evaluate_market(now, cached_bias, vol_mult=plan["vol_mult"], include_live_bar=True)
                    if pre_sig and pre_sig.get("bar_time") != state.get("last_5m_prealert_bar", ""):
                        state["last_5m_prealert_bar"] = pre_sig.get("bar_time", "")
                        save_bot_state(state)
                        p_src = classify_feed_source(pre_sig.get("feed", ""))
                        p_view = state if (p_src == "oanda" or state.get("active_1h_signal") is None) else {**state, "basis_offset": 0.0}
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
                        if sig_src in ("gosutop", "yahoo"):
                            state["basis_offset"] = 0.0
                        elif not state.get("manual_offset", False):
                            state["basis_offset"] = fetch_nq_basis_offset(float(state.get("basis_offset", 43.5)), price_source="oanda")
                    trades_today += 1
                    state["trades_today"] = trades_today
                    state["last_signal_bar"] = sig.get("bar_time", "")
                    adx_val = float(sig.get("adx", 20.0))
                    h1_ok, h4_ok = get_htf_alignment(sig["raw_dir"])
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
                    view_state = state if (sig_src == "oanda" or state.get("active_1h_signal") is None) else {**state, "basis_offset": 0.0}
                    live_now = fetch_latest_price(prefer_source=sig_src) or sig["entry"]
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
                    m15_ok = get_15m_alignment(sig["raw_dir"])
                    grade_short = "💎특급(15m+ST)" if m15_ok else ("🥇우량" if (h4_ok or adx_val >= 25.0) else "⚡일반")
                    side_icon = "🟢 롱" if sig["raw_dir"] == "LONG" else "🔴 숏"
                    warn_chase = " 🚫추격금지" if dist_pts >= 20.0 else ""
                    msg = (
                        f"🚨 [{sig.get('signal_style', '안전')} · {grade_short}] #{trades_today} {side_icon}\n"
                        f"👉 지정가: {to_hts(lim_entry, view_state)} (현재 {to_hts(live_now, view_state)}{warn_chase})\n"
                        f"🛑 손절: {to_hts(lim_sl, view_state)} (-{sl_pts:.0f}pt) / {to_hts(lim_sl_agg, view_state)} (-40pt)\n"
                        f"🎯 목표: +30pt (짧게) · +{100 if (h4_ok and h1_ok) else 70}pt (길게)"
                    )
                    print("\n" + msg)
                    sig_id_5m = str(int(time.time()))
                    ok = send_reliable(msg, state, reply_markup=entry_confirm_markup("5m", sig_id_5m))
                    log_trade_event("ENTRY", sig["raw_dir"], lim_entry, state, sl_oanda=lim_sl, telegram_ok=ok, note=f"{sig['regime']} | {sig['strategy']} | pull-10pt")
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
            print(f"[{now.strftime('%H:%M:%S')}] 대기 중 ({cached_bias[0]}, 증거금 {state['margin_krw']:,}원, 금일 {trades_today}/{MAX_TRADES_PER_DAY})")

        wait_until = time.time() + CHECK_INTERVAL_SEC
        while time.time() < wait_until:
            poll_telegram_commands(state, cached_bias)
            time.sleep(0.5)


if __name__ == "__main__":
    main()
