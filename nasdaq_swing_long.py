#!/usr/bin/env python3
"""
나스닥100 선물(NQ=F) 스윙(1~3주) & 장기(2~3개월) 안전한 지정가 롱/숏 신호 봇
- 기존 단타 봇(nasdaq_smart_signal.py)과 전략/상태 파일이 완전히 분리됨
- 스윙(D번 최적화): 일봉 ADX14 >= 20(횡보장 제거) + EMA20/60 정·역배열 눌림목 20일선 지정가 대기
  · 손절 1.5*ATR / +2*ATR 도달 시 본절 이동 / +3*ATR 도달 후 고점(저점) 대비 1.5*ATR 트레일링 익절
  · 5년 NQ=F 검증: 20전, 승률 65.0%, 순손익 +7,921.4pt, PF 4.03, MDD -715.5pt
- 장기: 주봉 EMA10/30 추세 진입 & 10주선 2주 연속 이탈 시 청산
  · 5년 NQ=F 검증: 13전, 승률 53.8%, 순손익 +9,596.2pt, PF 3.39, MDD -1,496.5pt
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

KST = timezone(timedelta(hours=9))
ET = ZoneInfo("America/New_York")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
SWING_STATE_FILE = os.path.join(BASE_DIR, "swing_state.json")


def load_tg_config() -> tuple[str, str]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                c = json.load(f)
            token = str(c.get("TELEGRAM_BOT_TOKEN") or c.get("telegram_bot_token") or token)
            chat_id = str(c.get("TELEGRAM_CHAT_ID") or c.get("telegram_chat_id") or chat_id)
        except Exception:
            pass
    return token, chat_id


_SEND_FAIL = [0]
COST_PT = 2.0  # 백테스트 왕복 슬리피지·수수료 가정 (NQ pt)
PT_VAL_KRW = 26_800  # NQ 1계약 1pt 원화 가치 (nasdaq_smart_signal.PT_KRW 와 동일)


def need_margin_line(sl_pts: float) -> str:
    """진입 알림 하단의 '필요 로스컷 여유폭' 한 줄 (1계약 · 1pt = 26,800원)."""
    pts = abs(float(sl_pts))
    return f"⚠️ 필요 여유폭: 최소 -{pts:.0f}pt (1계약 약 {int(round(pts * PT_VAL_KRW)):,}원)"


MSG_DIV = "━━━━━━━━━━━━"
FEE_KRW = 6_700  # NQ 1계약 왕복 수수료


def fmt_px(v: float) -> str:
    """가격 표기: 천 단위 쉼표 + 0.25틱이면 소수 유지 (21,380 / 21,380.25)."""
    v = round(float(v) * 4) / 4
    return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}".rstrip("0")


def fmt_pts(v: float) -> str:
    s = f"{float(v):+.2f}".rstrip("0").rstrip(".")
    return "+0" if s in ("+0", "-0") else s


def krw_approx(krw: float) -> str:
    k = int(round(float(krw)))
    sign = "+" if k >= 0 else "-"
    a = abs(k)
    return f"{sign}{a:,}원" if a < 10_000 else f"약 {sign}{a / 10_000:,.0f}만 원"


def pnl_net_line(pnl_pts: float) -> str:
    """청산 손익 한 줄 — 원화(수수료 차감) 먼저, pt 보조."""
    net = int(round(float(pnl_pts) * PT_VAL_KRW - FEE_KRW))
    return f"💰 {krw_approx(net)} ({fmt_pts(pnl_pts)}pt · 수수료 차감 {net:+,}원)"


def build_swing_message(sw: dict) -> str:
    badge = "🟢 롱" if sw["side"] == "LONG" else "🔴 숏"
    return (
        f"{badge} 지정가 · 일봉 스윙 (NQ 1계약)\n"
        f"⏳ 지정가 2거래일 유효\n"
        f"{MSG_DIV}\n"
        f"▶ 지정가 {fmt_px(sw['limit_entry'])}\n"
        f"✖ 손절 {fmt_px(sw['sl'])} (-{float(sw['sl_dist']):.0f}pt)\n"
        f"{MSG_DIV}\n"
        f"🔒 본절: {fmt_px(sw['be_trigger'])} 닿으면 (+2×ATR)\n"
        f"📈 추적: {fmt_px(sw['trail_trigger'])}부터 (+3×ATR)\n"
        f"🚪 청산: 일봉 종가가 60EMA 반대편으로 마감 시\n"
        f"{MSG_DIV}\n"
        f"{need_margin_line(sw['sl_dist'])}\n"
        f"⚠️ FOMC·CPI 전날 보류"
    )


def build_long_message(lg: dict) -> str:
    badge = "🟢 롱" if lg["side"] == "LONG" else "🔴 숏"
    sl_pts = abs(float(lg["limit_entry"]) - float(lg["sl_ref"]))
    return (
        f"{badge} 진입 · 주봉 장기 (대추세 · NQ 1계약)\n"
        f"{MSG_DIV}\n"
        f"▶ 진입 {fmt_px(lg['limit_entry'])}\n"
        f"✖ 방어선 {fmt_px(lg['sl_ref'])} (-{sl_pts:.0f}pt)\n"
        f"{MSG_DIV}\n"
        f"🚪 청산: 12주선 2주 연속 이탈 시\n"
        f"{need_margin_line(sl_pts)}\n"
    )


def send_telegram(msg: str) -> bool:
    token, chat_id = load_tg_config()
    if not token or not chat_id:
        _SEND_FAIL[0] += 1
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": msg}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            ok = bool(json.loads(resp.read().decode("utf-8")).get("ok", False))
        if not ok:
            _SEND_FAIL[0] += 1
        return ok
    except Exception:
        _SEND_FAIL[0] += 1
        return False


def fetch_yahoo_bars(interval: str, range_str: str) -> list[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/NQ=F?interval={interval}&range={range_str}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    res = data["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    bars = []
    for i in range(len(ts)):
        if None in (q["open"][i], q["high"][i], q["low"][i], q["close"][i]):
            continue
        bars.append({
            "time": datetime.fromtimestamp(ts[i], tz=KST),
            "o": float(q["open"][i]),
            "h": float(q["high"][i]),
            "l": float(q["low"][i]),
            "c": float(q["close"][i]),
        })
    return bars


def ema_series(vals: list[float], period: int) -> list[float]:
    k = 2.0 / (period + 1)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def atr_series(bars: list[dict], period: int = 14) -> list[float]:
    trs = [bars[0]["h"] - bars[0]["l"]]
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]["c"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p), abs(b["l"] - p)))
    out = [trs[0]]
    for tr in trs[1:]:
        out.append((out[-1] * (period - 1) + tr) / period)
    return out


def rsi_simple(vals: list[float], period: int = 2) -> list[float]:
    out = [50.0] * len(vals)
    for i in range(period, len(vals)):
        g = l = 0.0
        for j in range(i - period + 1, i + 1):
            d = vals[j] - vals[j - 1]
            if d > 0:
                g += d
            else:
                l -= d
        ag, al = g / period, l / period
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def supertrend_dir(bars: list[dict], period: int = 10, mult: float = 3.0) -> list[int]:
    n = len(bars)
    trs = [bars[0]["h"] - bars[0]["l"]]
    for i in range(1, n):
        b, p = bars[i], bars[i - 1]["c"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p), abs(b["l"] - p)))
    atr = [0.0] * n
    if n >= period:
        atr[period - 1] = sum(trs[:period]) / period
        for i in range(period, n):
            atr[i] = (atr[i - 1] * (period - 1) + trs[i]) / period
    fu = [0.0] * n; fl = [0.0] * n; st = [1] * n
    for i in range(n):
        hl2 = (bars[i]["h"] + bars[i]["l"]) / 2.0
        bu = hl2 + mult * atr[i]; bl = hl2 - mult * atr[i]
        if i == 0:
            fu[i], fl[i], st[i] = bu, bl, 1
            continue
        fu[i] = bu if (bu < fu[i - 1] or bars[i - 1]["c"] > fu[i - 1]) else fu[i - 1]
        fl[i] = bl if (bl > fl[i - 1] or bars[i - 1]["c"] < fl[i - 1]) else fl[i - 1]
        if st[i - 1] == 1:
            st[i] = -1 if bars[i]["c"] < fl[i] else 1
        else:
            st[i] = 1 if bars[i]["c"] > fu[i] else -1
    return st


def adx_series(bars: list[dict], n: int = 14) -> list[float]:
    plus_dm, minus_dm, trs = [0.0], [0.0], [bars[0]["h"] - bars[0]["l"]]
    for i in range(1, len(bars)):
        up = bars[i]["h"] - bars[i - 1]["h"]
        dn = bars[i - 1]["l"] - bars[i]["l"]
        plus_dm.append(up if up > dn and up > 0 else 0.0)
        minus_dm.append(dn if dn > up and dn > 0 else 0.0)
        b, p = bars[i], bars[i - 1]["c"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - p), abs(b["l"] - p)))

    def smooth(vals: list[float]) -> list[float]:
        out = [sum(vals[1 : n + 1])]
        for v in vals[n + 1 :]:
            out.append(out[-1] - out[-1] / n + v)
        return [0.0] * n + out

    s_tr = smooth(trs)
    s_p = smooth(plus_dm)
    s_m = smooth(minus_dm)
    dx = [0.0] * len(bars)
    for i in range(n, len(bars)):
        if s_tr[i] == 0:
            continue
        pdi = 100.0 * s_p[i] / s_tr[i]
        mdi = 100.0 * s_m[i] / s_tr[i]
        if pdi + mdi > 0:
            dx[i] = 100.0 * abs(pdi - mdi) / (pdi + mdi)
    adx = [0.0] * len(bars)
    if len(bars) > 2 * n:
        adx[2 * n] = sum(dx[n : 2 * n + 1]) / (n + 1)
        for i in range(2 * n + 1, len(bars)):
            adx[i] = (adx[i - 1] * (n - 1) + dx[i]) / n
    return adx


SWING_SL_CAP_PT = 500.0
SWING_RSI2_TH = 12.0
SWING_MAX_ATR_PCT = 1.8
SWING_RSI2_MAX_GAP_PCT = 7.0


def evaluate_swing_signal(dbars: list[dict]) -> dict | None:
    """일봉 마감 기준 ADX >= 20 추세장 내 20일선 지정가 + 상승장 RSI(2)<=12(ATR%<=1.8%, SL 500pt 캡) 신호 산출."""
    if len(dbars) < 71:
        return None
    # 마지막 봉이 오늘(진행 중) 일봉이면 제외해 데이터 누수·리페인트 방지
    if dbars[-1]["time"].date() >= datetime.now(timezone(timedelta(hours=9))).date():
        dbars = dbars[:-1]
    if len(dbars) < 71:
        return None
    d_closes = [b["c"] for b in dbars]
    ema20 = ema_series(d_closes, 20)
    ema60 = ema_series(d_closes, 60)
    atr14 = atr_series(dbars, 14)
    adx14 = adx_series(dbars, 14)
    st10 = supertrend_dir(dbars, 10, 3.0)
    rsi2 = rsi_simple(d_closes, 2)

    i = len(dbars) - 1
    b = dbars[i]
    prev = dbars[i - 1]
    a = atr14[i]
    sl_dist_base = 2.0 * a
    sl_dist_rsi2 = min(2.0 * a, SWING_SL_CAP_PT)

    if adx14[i] < 20.0:
        return None
    gap = abs(ema20[i] - ema60[i]) / ema60[i] * 100.0 if ema60[i] else 0.0
    if gap <= 4.5:
        if ema20[i] > ema60[i]:
            touched = prev["l"] <= ema20[i - 1] * 1.005 or b["l"] <= ema20[i] * 1.005
            if touched and b["c"] > ema20[i] and b["c"] > b["o"]:
                limit_p = round(min(b["c"], ema20[i]), 2)
                sl_p = round(limit_p - sl_dist_base, 2)
                be_trigger = round(limit_p + 2.0 * a, 2)
                trail_trigger = round(limit_p + 3.0 * a, 2)
                return {
                    "horizon": "스윙 (D번 · ADX≥20 지정가)",
                    "side": "LONG",
                    "close": round(b["c"], 2),
                    "limit_entry": limit_p,
                    "sl": sl_p,
                    "be_trigger": be_trigger,
                    "trail_trigger": trail_trigger,
                    "sl_dist": round(limit_p - sl_p, 1),
                    "atr": round(a, 2),
                    "adx": round(adx14[i], 1),
                    "reason": f"ADX {adx14[i]:.1f}(추세장) + 일봉 20EMA 눌림 양봉 마감 -> 20일선 지정가 대기",
                    "time": b["time"].strftime("%Y-%m-%d"),
                }

        if ema20[i] < ema60[i]:
            touched = prev["h"] >= ema20[i - 1] * 0.995 or b["h"] >= ema20[i] * 0.995
            if touched and b["c"] < ema20[i] and b["c"] < b["o"]:
                limit_p = round(max(b["c"], ema20[i]), 2)
                sl_p = round(limit_p + sl_dist_base, 2)
                be_trigger = round(limit_p - 2.0 * a, 2)
                trail_trigger = round(limit_p - 3.0 * a, 2)
                return {
                    "horizon": "스윙 (D번 · ADX≥20 지정가)",
                    "side": "SHORT",
                    "close": round(b["c"], 2),
                    "limit_entry": limit_p,
                    "sl": sl_p,
                    "be_trigger": be_trigger,
                    "trail_trigger": trail_trigger,
                    "sl_dist": round(sl_p - limit_p, 1),
                    "atr": round(a, 2),
                    "adx": round(adx14[i], 1),
                    "reason": f"ADX {adx14[i]:.1f}(추세장) + 일봉 20EMA 저항 음봉 마감 -> 20일선 지정가 대기",
                    "time": b["time"].strftime("%Y-%m-%d"),
                }

    atr_pct = (a / b["c"] * 100.0) if b["c"] else 999.0
    if (
        gap <= SWING_RSI2_MAX_GAP_PCT
        and st10[i] == 1
        and ema20[i] > ema60[i]
        and rsi2[i] <= SWING_RSI2_TH
        and b["c"] > ema20[i]
        and atr_pct <= SWING_MAX_ATR_PCT
    ):
        limit_p = round(b["c"], 2)
        sl_p = round(limit_p - sl_dist_rsi2, 2)
        be_trigger = round(limit_p + 2.0 * a, 2)
        trail_trigger = round(limit_p + 3.0 * a, 2)
        return {
            "horizon": "스윙 (D+RSI2 · 상승장 눌림 지정가)",
            "side": "LONG",
            "close": round(b["c"], 2),
            "limit_entry": limit_p,
            "sl": sl_p,
            "be_trigger": be_trigger,
            "trail_trigger": trail_trigger,
            "sl_dist": round(limit_p - sl_p, 1),
            "atr": round(a, 2),
            "adx": round(adx14[i], 1),
            "reason": f"ADX {adx14[i]:.1f} · ST상승 · RSI2 {rsi2[i]:.1f}≤{SWING_RSI2_TH:.0f} (ATR {atr_pct:.2f}%≤{SWING_MAX_ATR_PCT}%)",
            "time": b["time"].strftime("%Y-%m-%d"),
        }
    return None


def evaluate_long_signal(wbars: list[dict]) -> dict | None:
    if len(wbars) >= 2:
        now_et = datetime.now(ET).date()
        week_monday = now_et - timedelta(days=now_et.weekday())
        if wbars[-1]["time"].date() >= week_monday:
            wbars = wbars[:-1]  # 주중 미완성 주봉 제외 (마감된 주봉만 평가)
    if len(wbars) < 65:
        return None
    w_closes = [b["c"] for b in wbars]
    w_ema12 = ema_series(w_closes, 12)
    w_ema26 = ema_series(w_closes, 26)
    w_ema60 = ema_series(w_closes, 60)
    w_atr = atr_series(wbars, 14)
    w_adx = adx_series(wbars, 14)
    w_rsi2 = rsi_simple(w_closes, 2)
    w_st = supertrend_dir(wbars, 10, 3.0)
    i = len(wbars) - 1
    b = wbars[i]
    prev = wbars[i - 1]
    a = w_atr[i]
    gap = abs(w_ema12[i] - w_ema26[i]) / w_ema26[i] * 100.0 if w_ema26[i] else 0.0

    v60_pct = ((b["c"] - w_ema60[i]) / w_ema60[i] * 100.0) if w_ema60[i] else 0.0
    if gap <= 5.0 and b["c"] > w_ema12[i] and w_ema12[i] > w_ema26[i] and not (prev["c"] > w_ema12[i - 1] and w_ema12[i - 1] > w_ema26[i - 1]) and v60_pct <= 15.0:
        limit_p = round(b["c"], 2)
        return {
            "horizon": "장기 (2~3개월 · EMA12/26)",
            "side": "LONG",
            "close": round(b["c"], 2),
            "limit_entry": limit_p,
            "sl_ref": round(limit_p - 2.0 * a, 2),
            "exit_rule": "본절 +500pt · +1,500pt 돌파 후 -600pt 추적 (또는 12주선 2주 이탈)",
            "time": b["time"].strftime("%Y-%m-%d"),
        }

    # 상승장 중 주봉 RSI(2)<=25 눌림 롱 (7.6년 90.9% · +4억4,605만 원)
    if w_ema12[i] > w_ema26[i] and b["c"] > w_ema60[i] and w_rsi2[i] <= 25.0 and w_st[i] == 1:
        limit_p = round(b["c"], 2)
        return {
            "horizon": "장기 상승장 눌림 (주봉 RSI2≤25)",
            "side": "LONG",
            "close": round(b["c"], 2),
            "limit_entry": limit_p,
            "sl_ref": round(limit_p - 2.0 * a, 2),
            "exit_rule": "본절 +500pt · +1,500pt 돌파 후 -600pt 추적 (또는 12주선 2주 이탈)",
            "time": b["time"].strftime("%Y-%m-%d"),
        }

    # 진짜 하락장 숏 3중 필터: 60주선 아래 + 주봉 ADX>=22 + 패닉바닥(ATR%<=7%) + 최대 손절 -500pt 캡
    atr_pct = (a / b["c"] * 100.0) if b["c"] > 0 else 99.0
    if (
        gap <= 5.0
        and b["c"] < w_ema12[i]
        and w_ema12[i] < w_ema26[i]
        and not (prev["c"] < w_ema12[i - 1] and w_ema12[i - 1] < w_ema26[i - 1])
        and b["c"] < w_ema60[i]
        and w_adx[i] >= 22.0
        and atr_pct <= 7.0
    ):
        limit_p = round(b["c"], 2)
        sl_pts = min(2.0 * a, 500.0)
        return {
            "horizon": "장기 하락장 숏 (EMA12/26 · 3중필터)",
            "side": "SHORT",
            "close": round(b["c"], 2),
            "limit_entry": limit_p,
            "sl_ref": round(limit_p + sl_pts, 2),
            "exit_rule": "최대손절 -500pt · 본절 +500pt · +1,200pt 돌파 후 -500pt 추적 (또는 12주선 2주 회복)",
            "time": b["time"].strftime("%Y-%m-%d"),
        }
    return None


def advance_swing_pos(sp: dict | None, d_eval: list[dict], d_ema60: list[float], d_atr14: list[float]) -> tuple[dict | None, str | None]:
    """백테스트와 동일한 규칙(2거래일 체결 유효, 본절+2ATR, 추적+3ATR, 손절·EMA60 이탈)으로 swing_pos를 봉 순서대로 갱신한다."""
    if not sp or len(d_eval) < 2:
        return sp, None
    sig_dt = datetime.strptime(sp["time"], "%Y-%m-%d").date()
    last_chk = datetime.strptime(sp.get("last_checked", sp["time"]), "%Y-%m-%d").date()
    bars_after_sig = 0
    for idx, b in enumerate(d_eval):
        b_dt = b["time"].date()
        if b_dt <= sig_dt:
            continue
        bars_after_sig += 1
        if b_dt <= last_chk:
            continue
        sp["last_checked"] = b["time"].strftime("%Y-%m-%d")
        fresh = False
        if not sp.get("filled"):
            if bars_after_sig <= 2 and b["l"] <= sp["entry"] <= b["h"]:
                sp["filled"] = True
                sp["peak"] = sp["entry"]
                sp["trough"] = sp["entry"]
                fresh = True
            elif bars_after_sig >= 2:
                sp["exit_reason"] = "expired"
                return None, None
        if sp.get("filled"):
            pa = float(sp.get("atr") or d_atr14[idx] or 200.0)
            a_now = float(d_atr14[idx] or pa)
            if sp["side"] == "LONG":
                if not fresh:
                    sp["peak"] = max(float(sp.get("peak", sp["entry"])), b["h"])
                if sp["peak"] - sp["entry"] >= 2.0 * pa:
                    sp["sl"] = max(float(sp["sl"]), sp["entry"] + 0.1 * pa)
                if sp["peak"] - sp["entry"] >= 3.0 * pa:
                    sp["sl"] = max(float(sp["sl"]), sp["peak"] - 1.5 * a_now)
                if b["l"] <= sp["sl"] or b["c"] < d_ema60[idx]:
                    hit = b["l"] <= sp["sl"]
                    sp["exit_reason"] = "stop" if hit else "ema60"
                    sp["exit_px"] = round(float(sp["sl"]) if hit else float(b["c"]), 2)
                    return None, b["time"].strftime("%Y-%m-%d")
            else:
                if not fresh:
                    sp["trough"] = min(float(sp.get("trough", sp["entry"])), b["l"])
                if sp["entry"] - sp["trough"] >= 2.0 * pa:
                    sp["sl"] = min(float(sp["sl"]), sp["entry"] - 0.1 * pa)
                if sp["entry"] - sp["trough"] >= 3.0 * pa:
                    sp["sl"] = min(float(sp["sl"]), sp["trough"] + 1.5 * a_now)
                if b["h"] >= sp["sl"] or b["c"] > d_ema60[idx]:
                    hit = b["h"] >= sp["sl"]
                    sp["exit_reason"] = "stop" if hit else "ema60"
                    sp["exit_px"] = round(float(sp["sl"]) if hit else float(b["c"]), 2)
                    return None, b["time"].strftime("%Y-%m-%d")
    return sp, None


def build_swing_track_message(sp: dict, new_sp: dict | None, exit_key: str | None, was_filled: bool, old_sl: float) -> str | None:
    """1D 스윙 추적 결과를 재호님이 HTS에서 따라 할 알림 문구로 만든다(없으면 None)."""
    badge = "🟢 롱" if sp.get("side") == "LONG" else "🔴 숏"
    entry = float(sp.get("entry", 0.0))
    if new_sp is None:
        reason = sp.get("exit_reason")
        if reason == "expired":
            return (f"⌛ 신호 만료 · 일봉 스윙 {badge}\n"
                    f"지정가 {fmt_px(entry)} 2거래일 미체결\n"
                    f"{MSG_DIV}\n"
                    f"👉 HTS에 걸어 둔 지정가 주문을 취소하세요")
        if exit_key and reason in ("stop", "ema60"):
            px = float(sp.get("exit_px", entry))
            pnl = (px - entry) if sp.get("side") == "LONG" else (entry - px)
            why = "손절선 터치" if reason == "stop" else "60일선 종가 이탈 → HTS 예약 불가, 직접 청산하세요"
            return (f"🔔 청산 · 일봉 스윙 {badge}\n"
                    f"{exit_key} 마감 기준 {why}\n"
                    f"{MSG_DIV}\n"
                    f"진입 {fmt_px(entry)} → 청산 기준 {fmt_px(px)}\n"
                    f"{pnl_net_line(pnl)}")
        return None
    if new_sp.get("filled") and not was_filled:
        return (f"✅ 체결 확인 · 일봉 스윙 {badge}\n"
                f"지정가 {fmt_px(entry)} 체결 (일봉 기준)\n"
                f"{MSG_DIV}\n"
                f"✖ 손절 {fmt_px(new_sp['sl'])} 예약 유지")
    if new_sp.get("filled") and abs(float(new_sp["sl"]) - old_sl) >= 0.25:
        new_sl = float(new_sp["sl"])
        locked = (new_sl - entry) if sp.get("side") == "LONG" else (entry - new_sl)
        return (f"🔒 손절선 이동(본절·추적) · 일봉 스윙 {badge}\n"
                f"진입 {fmt_px(entry)}\n"
                f"{MSG_DIV}\n"
                f"👉 HTS 손절 예약: {fmt_px(old_sl)} → {fmt_px(new_sl)}\n"
                f"💰 확보: {krw_approx(locked * PT_VAL_KRW)} ({fmt_pts(locked)}pt · 수수료 전)")
    return None


def check_and_notify() -> bool:
    """알림 점검. 전송 실패가 있었으면 False (호출자가 같은 창 안에서 재시도할 수 있음)."""
    _SEND_FAIL[0] = 0
    dbars = fetch_yahoo_bars("1d", "2y")
    wbars = fetch_yahoo_bars("1wk", "5y")
    state = {}
    if os.path.exists(SWING_STATE_FILE):
        try:
            with open(SWING_STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    if len(wbars) >= 65:
        w_eval = wbars[:-1] if wbars[-1]["time"].date() >= (datetime.now(ET).date() - timedelta(days=datetime.now(ET).date().weekday())) else wbars
        w_closes = [b["c"] for b in w_eval]
        w_ema12 = ema_series(w_closes, 12)
        lp = state.get("long_pos")
        if lp and len(w_eval) >= 2:
            wi = len(w_eval) - 1
            w_key = w_eval[wi]["time"].strftime("%Y-%m-%d")
            sl_ref = lp.get("sl_ref")
            stop_hit = sl_ref is not None and lp.get("time", "") < w_key and (
                (lp["side"] == "LONG" and w_eval[wi]["l"] <= float(sl_ref)) or (lp["side"] == "SHORT" and w_eval[wi]["h"] >= float(sl_ref)))
            if state.get("last_long_exit") != w_key and stop_hit:
                badge_k = "🟢 롱" if lp["side"] == "LONG" else "🔴 숏"
                e_px = float(lp.get("entry", sl_ref))
                pnl = (float(sl_ref) - e_px) if lp["side"] == "LONG" else (e_px - float(sl_ref))
                if send_telegram(f"🔔 방어선 도달 · 주봉 장기 {badge_k}\n"
                                 f"방어선 {fmt_px(sl_ref)} 터치 ({w_key} 주봉)\n"
                                 f"{MSG_DIV}\n"
                                 f"진입 {fmt_px(e_px)} → 방어선 {fmt_px(sl_ref)}\n"
                                 f"{pnl_net_line(pnl)}\n"
                                 f"장기 포지션 기록을 정리합니다"):
                    state["long_pos"] = None
                    state["last_long_exit"] = w_key
            elif state.get("last_long_exit") != w_key and lp.get("time", "") < w_key:   # 신호 주봉 자체로는 청산하지 않음
                if lp["side"] == "LONG" and w_eval[wi]["c"] < w_ema12[wi] and w_eval[wi - 1]["c"] < w_ema12[wi - 1]:
                    if send_telegram(f"🔔 청산 알림 · 주봉 장기 🟢 롱\n12주선({fmt_px(w_ema12[wi])}) 2주 연속 종가 이탈 ({w_key} 마감)\n{MSG_DIV}\n👉 장기 롱 포지션을 정리하세요"):
                        state["long_pos"] = None
                        state["last_long_exit"] = w_key
                elif lp["side"] == "SHORT" and w_eval[wi]["c"] > w_ema12[wi] and w_eval[wi - 1]["c"] > w_ema12[wi - 1]:
                    if send_telegram(f"🔔 청산 알림 · 주봉 장기 🔴 숏\n12주선({fmt_px(w_ema12[wi])}) 2주 연속 종가 회복 ({w_key} 마감)\n{MSG_DIV}\n👉 장기 숏 포지션을 정리하세요"):
                        state["long_pos"] = None
                        state["last_long_exit"] = w_key

    if len(dbars) >= 65:
        d_eval = dbars[:-1] if dbars[-1]["time"].date() >= datetime.now(KST).date() else dbars
        sp = state.get("swing_pos")
        if sp and len(d_eval) >= 2:
            d_ema60 = ema_series([x["c"] for x in d_eval], 60)
            d_atr14 = atr_series(d_eval, 14)
            was_filled, old_sl = bool(sp.get("filled")), float(sp["sl"])
            new_sp, exit_key = advance_swing_pos(sp, d_eval, d_ema60, d_atr14)
            state["swing_pos"] = new_sp
            if exit_key:
                state["last_swing_exit"] = exit_key
            note = build_swing_track_message(sp, new_sp, exit_key, was_filled, old_sl)
            if note:
                state.setdefault("swing_pending_msgs", []).append(note)

    # 스윙 추적 알림(청산·만료·손절선 변경): 전송 실패분은 다음 점검 때 다시 보낸다
    pend = state.get("swing_pending_msgs") or []
    state["swing_pending_msgs"] = [m for m in pend if not send_telegram(m)]

    sw = evaluate_swing_signal(dbars)
    lg = evaluate_long_signal(wbars)
    # 1W 보유 중 같은 방향 재신호는 차단(1계약 원칙). 반대 방향이면 기존 포지션 청산 안내를 함께 보낸다.
    lp_now = state.get("long_pos")
    if lg and lp_now and lp_now.get("side") == lg["side"]:
        print("LONG_SIGNAL(보유 중 차단):", lg)
        lg = None

    if sw and not state.get("swing_pos") and state.get("last_swing") != f"{sw['time']}_{sw['side']}":
        msg = build_swing_message(sw)
        if send_telegram(msg):
            state["last_swing"] = f"{sw['time']}_{sw['side']}"
            state["swing_pos"] = {
                "side": sw["side"],
                "time": sw["time"],
                "last_checked": sw["time"],
                "entry": sw["limit_entry"],
                "sl": sw["sl"],
                "atr": sw.get("atr", 200.0),
                "filled": False,
            }
        print("SWING_SIGNAL:", sw)

    if lg and state.get("last_long") != f"{lg['time']}_{lg['side']}":
        msg = build_long_message(lg)
        if lp_now:
            old = "롱" if lp_now.get("side") == "LONG" else "숏"
            msg = f"⚠️ 기존 장기 {old} 포지션을 먼저 정리한 뒤 진입하세요 (1계약 원칙)\n\n" + msg
        if send_telegram(msg):
            state["last_long"] = f"{lg['time']}_{lg['side']}"
            state["long_pos"] = {"side": lg["side"], "time": lg["time"], "entry": lg["limit_entry"], "sl_ref": lg.get("sl_ref")}
        print("LONG_SIGNAL:", lg)

    # 신호가 있는데 상태에 기록되지 않았다면 전송 실패 → False (보유 중 차단은 정상)
    _unsent = bool(state.get("swing_pending_msgs")) or bool(sw and not state.get("swing_pos") and state.get("last_swing") != f"{sw['time']}_{sw['side']}") or bool(lg and state.get("last_long") != f"{lg['time']}_{lg['side']}")
    tmp = SWING_STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SWING_STATE_FILE)
    return _SEND_FAIL[0] == 0 and not _unsent


def backtest_5y() -> None:
    dbars = fetch_yahoo_bars("1d", "5y")
    wbars = fetch_yahoo_bars("1wk", "5y")
    d_closes = [b["c"] for b in dbars]
    ema20 = ema_series(d_closes, 20)
    ema60 = ema_series(d_closes, 60)
    atr14 = atr_series(dbars, 14)
    adx14 = adx_series(dbars, 14)
    st10 = supertrend_dir(dbars, 10, 3.0)
    rsi2 = rsi_simple(d_closes, 2)

    swing_trades = []
    pos = None
    pending_order = None
    for i in range(65, len(dbars)):
        b = dbars[i]
        a = atr14[i]
        if pending_order and not pos:
            if i - pending_order["created"] <= 2 and b["l"] <= pending_order["limit"] <= b["h"]:
                pos = {
                    "dir": pending_order["dir"],
                    "entry": pending_order["limit"],
                    "sl": pending_order["sl"],
                    "peak": pending_order["limit"],
                    "trough": pending_order["limit"],
                    "a": pending_order["a"],
                    "idx": i,
                    "fresh": True,
                }
                pending_order = None
            elif i - pending_order["created"] > 2:
                pending_order = None

        if pos:
            pa = pos["a"]
            fresh = pos.pop("fresh", False)  # 체결 봉: 체결 전 고저가 섞여 있어 피크/트로프 갱신 제외(손절만 점검)
            if pos["dir"] == 1:
                if not fresh:
                    pos["peak"] = max(pos["peak"], b["h"])
                if pos["peak"] - pos["entry"] >= 2.0 * pa:
                    pos["sl"] = max(pos["sl"], pos["entry"] + 0.1 * pa)
                if pos["peak"] - pos["entry"] >= 3.0 * pa:
                    pos["sl"] = max(pos["sl"], pos["peak"] - 1.5 * a)
                if b["l"] <= pos["sl"]:
                    swing_trades.append({"dir": "LONG", "pnl": pos["sl"] - pos["entry"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
                elif b["c"] < ema60[i]:
                    swing_trades.append({"dir": "LONG", "pnl": b["c"] - pos["entry"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
            else:
                if not fresh:
                    pos["trough"] = min(pos["trough"], b["l"])
                if pos["entry"] - pos["trough"] >= 2.0 * pa:
                    pos["sl"] = min(pos["sl"], pos["entry"] - 0.1 * pa)
                if pos["entry"] - pos["trough"] >= 3.0 * pa:
                    pos["sl"] = min(pos["sl"], pos["trough"] + 1.5 * a)
                if b["h"] >= pos["sl"]:
                    swing_trades.append({"dir": "SHORT", "pnl": pos["entry"] - pos["sl"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
                elif b["c"] > ema60[i]:
                    swing_trades.append({"dir": "SHORT", "pnl": pos["entry"] - b["c"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None

        if not pos and not pending_order and adx14[i] >= 20.0:
            _gap = abs(ema20[i] - ema60[i]) / ema60[i] * 100.0 if ema60[i] else 0.0
            _sl_base = 2.0 * a
            _sl_rsi2 = min(2.0 * a, SWING_SL_CAP_PT)
            if _gap <= 4.5:
                if ema20[i] > ema60[i] and (dbars[i - 1]["l"] <= ema20[i - 1] * 1.005 or b["l"] <= ema20[i] * 1.005) and b["c"] > ema20[i] and b["c"] > b["o"]:
                    lim = min(b["c"], ema20[i])
                    pending_order = {"dir": 1, "limit": lim, "sl": lim - _sl_base, "a": a, "created": i}
                elif ema20[i] < ema60[i] and (dbars[i - 1]["h"] >= ema20[i - 1] * 0.995 or b["h"] >= ema20[i] * 0.995) and b["c"] < ema20[i] and b["c"] < b["o"]:
                    lim = max(b["c"], ema20[i])
                    pending_order = {"dir": -1, "limit": lim, "sl": lim + _sl_base, "a": a, "created": i}
            _atr_pct = (a / b["c"] * 100.0) if b["c"] else 999.0
            if not pending_order and _gap <= SWING_RSI2_MAX_GAP_PCT and st10[i] == 1 and ema20[i] > ema60[i] and rsi2[i] <= SWING_RSI2_TH and b["c"] > ema20[i] and _atr_pct <= SWING_MAX_ATR_PCT:
                lim = b["c"]
                pending_order = {"dir": 1, "limit": lim, "sl": lim - _sl_rsi2, "a": a, "created": i}

    w_closes = [b["c"] for b in wbars]
    w_ema10 = ema_series(w_closes, 10)
    w_ema30 = ema_series(w_closes, 30)
    long_trades = []
    lpos = None
    for i in range(32, len(wbars)):
        b = wbars[i]
        if lpos:
            if lpos["dir"] == 1 and b["c"] < w_ema10[i] and wbars[i - 1]["c"] < w_ema10[i - 1]:
                long_trades.append({"dir": "LONG", "pnl": b["c"] - lpos["entry"], "days": (i - lpos["idx"]) * 7, "exit": b["time"].strftime("%Y-%m-%d")})
                lpos = None
            elif lpos["dir"] == -1 and b["c"] > w_ema10[i] and wbars[i - 1]["c"] > w_ema10[i - 1]:
                long_trades.append({"dir": "SHORT", "pnl": lpos["entry"] - b["c"], "days": (i - lpos["idx"]) * 7, "exit": b["time"].strftime("%Y-%m-%d")})
                lpos = None
        if not lpos and (abs(w_ema10[i] - w_ema30[i]) / w_ema30[i] * 100.0 if w_ema30[i] else 0.0) <= 5.0:
            _prev_up = wbars[i - 1]["c"] > w_ema10[i - 1] and w_ema10[i - 1] > w_ema30[i - 1]
            _prev_dn = wbars[i - 1]["c"] < w_ema10[i - 1] and w_ema10[i - 1] < w_ema30[i - 1]
            if b["c"] > w_ema10[i] and w_ema10[i] > w_ema30[i] and not _prev_up:
                lpos = {"dir": 1, "entry": b["c"], "idx": i}
            elif b["c"] < w_ema10[i] and w_ema10[i] < w_ema30[i] and not _prev_dn:
                lpos = {"dir": -1, "entry": b["c"], "idx": i}

    for _t in swing_trades + long_trades:
        _t["pnl"] -= COST_PT  # 왕복 비용 반영
    for name, trs in [("스윙 D번 (ADX>=20 + 지정가 + 트레일링)", swing_trades), ("장기 (주봉 EMA10/30 추세)", long_trades)]:
        wins = [t["pnl"] for t in trs if t["pnl"] > 0]
        losses = [t["pnl"] for t in trs if t["pnl"] <= 0]
        net = sum(t["pnl"] for t in trs)
        pf = sum(wins) / abs(sum(losses)) if losses and sum(losses) != 0 else 99.0
        eq, peak, mdd = 0.0, 0.0, 0.0
        for t in trs:
            eq += t["pnl"]; peak = max(peak, eq); mdd = min(mdd, eq - peak)
        avg_d = sum(t["days"] for t in trs) / len(trs) if trs else 0
        longs = [t for t in trs if t["dir"] == "LONG"]
        shorts = [t for t in trs if t["dir"] == "SHORT"]
        if not trs:
            print(f"[{name}] 거래 없음")
            continue
        print(f"[{name}] N={len(trs)} (L:{len(longs)} / S:{len(shorts)}), WR={len(wins)/len(trs)*100:.1f}%, Net={net:+.1f}pt, PF={pf:.2f}, MDD={mdd:.1f}pt, Avg={avg_d:.1f}d")
        print("  최근 5건:", [(t["exit"], t["dir"], round(t["pnl"], 1)) for t in trs[-5:]])
    print("오늘 스윙 지정가 신호:", evaluate_swing_signal(dbars))
    print("이번주 장기 지정가 신호:", evaluate_long_signal(wbars))


def check_yahoo() -> None:
    """Yahoo NQ=F 일봉의 타임스탬프 규칙/마지막 봉 완성 여부를 육안 확인 (최초 1회 실행 권장)."""
    for itv, rng in (("1d", "10d"), ("1wk", "2mo")):
        bs = fetch_yahoo_bars(itv, rng)
        print(f"--- {itv} 마지막 4봉 (KST / ET)")
        for b in bs[-4:]:
            print(b["time"].strftime("%Y-%m-%d %H:%M KST"), "|", b["time"].astimezone(ET).strftime("%Y-%m-%d %H:%M ET"), "| O/H/L/C", b["o"], b["h"], b["l"], b["c"])
    print("now:", datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"), "|", datetime.now(ET).strftime("%Y-%m-%d %H:%M ET"))


if __name__ == "__main__":
    if "--check-yahoo" in sys.argv:
        check_yahoo()
    elif "--notify" in sys.argv:
        check_and_notify()
    else:
        backtest_5y()
