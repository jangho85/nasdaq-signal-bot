#!/usr/bin/env python3
"""
나스닥100 선물(NQ=F) 스윙(1~3주) & 장기(2~3개월) 안전한 지정가 롱/숏 신호 봇
- 기존 단타 봇(nasdaq_smart_signal.py)과 전략/상태 파일이 완전히 분리됨
- 안전한 진입 3원칙 적용:
  1. 일봉/주봉 마감 확정 후 신호 판단 (장중 꼬리 털기 방지)
  2. 종가 추격 금지 -> 20일선(스윙) / 10주선(장기) 눌림 지정가 진입가 제시 (안 오면 패스)
  3. 지정가 기준 손절폭 축소 (1.5*ATR) 및 손익비 극대화
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
SWING_STATE_FILE = os.path.join(BASE_DIR, "swing_state.json")


def load_tg_config() -> tuple[str, str]:
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                c = json.load(f)
            return str(c.get("telegram_bot_token", "")), str(c.get("telegram_chat_id", ""))
        except Exception:
            pass
    return "", ""


def send_telegram(msg: str) -> bool:
    token, chat_id = load_tg_config()
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": msg}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8")).get("ok", False)
    except Exception:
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


def evaluate_swing_signal(dbars: list[dict]) -> dict | None:
    """일봉 마감 기준 다음 날 20일선 지정가 대기 신호 산출."""
    if len(dbars) < 70:
        return None
    d_closes = [b["c"] for b in dbars]
    ema20 = ema_series(d_closes, 20)
    ema60 = ema_series(d_closes, 60)
    atr14 = atr_series(dbars, 14)

    i = len(dbars) - 1
    b = dbars[i]
    prev = dbars[i - 1]
    a = atr14[i]

    # 롱: EMA20 > EMA60 상승추세 중 눌림 후 양봉 마감 -> 다음날 20일선(ema20[i])에 지정가 매수 대기
    if ema20[i] > ema60[i]:
        touched = prev["l"] <= ema20[i - 1] * 1.005 or b["l"] <= ema20[i] * 1.005
        if touched and b["c"] > ema20[i] and b["c"] > b["o"]:
            limit_p = round(min(b["c"], ema20[i] * 1.002), 2)
            sl_p = round(limit_p - 1.5 * a, 2)
            tp_p = round(limit_p + 3.5 * a, 2)
            return {
                "horizon": "스윙 (1~3주 · 지정가)",
                "side": "LONG",
                "close": round(b["c"], 2),
                "limit_entry": limit_p,
                "sl": sl_p,
                "tp": tp_p,
                "sl_dist": round(limit_p - sl_p, 1),
                "reason": "일봉 20EMA 눌림 양봉 마감 확인 -> 20일선 지정가 매수 대기",
                "time": b["time"].strftime("%Y-%m-%d"),
            }

    # 숏: EMA20 < EMA60 하락추세 중 반등 저항 음봉 마감 -> 다음날 20일선(ema20[i])에 지정가 매도 대기
    if ema20[i] < ema60[i]:
        touched = prev["h"] >= ema20[i - 1] * 0.995 or b["h"] >= ema20[i] * 0.995
        if touched and b["c"] < ema20[i] and b["c"] < b["o"]:
            limit_p = round(max(b["c"], ema20[i] * 0.998), 2)
            sl_p = round(limit_p + 1.5 * a, 2)
            tp_p = round(limit_p - 3.5 * a, 2)
            return {
                "horizon": "스윙 (1~3주 · 지정가)",
                "side": "SHORT",
                "close": round(b["c"], 2),
                "limit_entry": limit_p,
                "sl": sl_p,
                "tp": tp_p,
                "sl_dist": round(sl_p - limit_p, 1),
                "reason": "일봉 20EMA 저항 음봉 마감 확인 -> 20일선 지정가 매도 대기",
                "time": b["time"].strftime("%Y-%m-%d"),
            }
    return None


def evaluate_long_signal(wbars: list[dict]) -> dict | None:
    """주봉 마감 기준 다음 주 10주선 지정가 대기 신호 산출."""
    if len(wbars) < 35:
        return None
    w_closes = [b["c"] for b in wbars]
    w_ema10 = ema_series(w_closes, 10)
    w_ema30 = ema_series(w_closes, 30)
    w_atr = atr_series(wbars, 10)
    i = len(wbars) - 1
    b = wbars[i]
    prev = wbars[i - 1]
    a = w_atr[i]

    if b["c"] > w_ema10[i] and w_ema10[i] > w_ema30[i] and not (prev["c"] > w_ema10[i - 1] and w_ema10[i - 1] > w_ema30[i - 1]):
        limit_p = round(min(b["c"], w_ema10[i] * 1.005), 2)
        return {
            "horizon": "장기 (2~3개월 · 지정가)",
            "side": "LONG",
            "close": round(b["c"], 2),
            "limit_entry": limit_p,
            "sl_ref": round(limit_p - 2.0 * a, 2),
            "exit_rule": "주봉 종가 10주선 2주 연속 이탈 시 청산",
            "time": b["time"].strftime("%Y-%m-%d"),
        }

    if b["c"] < w_ema10[i] and w_ema10[i] < w_ema30[i] and not (prev["c"] < w_ema10[i - 1] and w_ema10[i - 1] < w_ema30[i - 1]):
        limit_p = round(max(b["c"], w_ema10[i] * 0.995), 2)
        return {
            "horizon": "장기 (2~3개월 · 지정가)",
            "side": "SHORT",
            "close": round(b["c"], 2),
            "limit_entry": limit_p,
            "sl_ref": round(limit_p + 2.0 * a, 2),
            "exit_rule": "주봉 종가 10주선 2주 연속 회복 시 청산",
            "time": b["time"].strftime("%Y-%m-%d"),
        }
    return None


def check_and_notify() -> None:
    dbars = fetch_yahoo_bars("1d", "2y")
    wbars = fetch_yahoo_bars("1wk", "5y")
    state = {}
    if os.path.exists(SWING_STATE_FILE):
        try:
            with open(SWING_STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
        except Exception:
            state = {}

    sw = evaluate_swing_signal(dbars)
    lg = evaluate_long_signal(wbars)

    if sw and state.get("last_swing") != f"{sw['time']}_{sw['side']}":
        badge = "🟢 롱(매수) 지정가 대기" if sw["side"] == "LONG" else "🔴 숏(매도) 지정가 대기"
        msg = (
            f"🌊 [{sw['horizon']}] {badge}\n"
            f"━━━━━━━━━━━━━━\n"
            f"• 기준일: {sw['time']} (종가 {sw['close']:,.2f})\n"
            f"• 지정가 진입: {sw['limit_entry']:,.2f} (안 오면 패스)\n"
            f"• 손절가: {sw['sl']:,.2f} (-{sw['sl_dist']:.1f}pt)\n"
            f"• 목표가: {sw['tp']:,.2f}\n"
            f"• 근거: {sw['reason']}\n"
            f"• 주의: FOMC·CPI 발표 전날엔 진입 보류 / MNQ 1계약 권장"
        )
        if send_telegram(msg):
            state["last_swing"] = f"{sw['time']}_{sw['side']}"
        print("SWING_SIGNAL:", sw)

    if lg and state.get("last_long") != f"{lg['time']}_{lg['side']}":
        badge = "🟢 롱(매수) 지정가 대기" if lg["side"] == "LONG" else "🔴 숏(매도) 지정가 대기"
        msg = (
            f"🏔️ [{lg['horizon']}] {badge}\n"
            f"━━━━━━━━━━━━━━\n"
            f"• 기준주: {lg['time']} (종가 {lg['close']:,.2f})\n"
            f"• 지정가 진입: {lg['limit_entry']:,.2f}\n"
            f"• 참고 방어선: {lg['sl_ref']:,.2f}\n"
            f"• 청산 기준: {lg['exit_rule']}\n"
            f"• 권장: MNQ(마이크로) 1계약 (만기 전 롤오버)"
        )
        if send_telegram(msg):
            state["last_long"] = f"{lg['time']}_{lg['side']}"
        print("LONG_SIGNAL:", lg)

    tmp = SWING_STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SWING_STATE_FILE)


def backtest_5y() -> None:
    dbars = fetch_yahoo_bars("1d", "5y")
    wbars = fetch_yahoo_bars("1wk", "5y")
    d_closes = [b["c"] for b in dbars]
    ema20 = ema_series(d_closes, 20)
    ema60 = ema_series(d_closes, 60)
    atr14 = atr_series(dbars, 14)

    # 안전한 지정가 대기 스윙 백테스트: 신호 발생 다음 2거래일 내에 지정가(ema20) 터치 시에만 체결
    swing_trades = []
    pos = None
    pending_order = None
    for i in range(65, len(dbars)):
        b = dbars[i]
        if pending_order and not pos:
            if i - pending_order["created"] <= 2:
                if pending_order["dir"] == 1 and b["l"] <= pending_order["limit"] <= b["h"]:
                    pos = {"dir": 1, "entry": pending_order["limit"], "sl": pending_order["sl"], "tp": pending_order["tp"], "idx": i}
                    pending_order = None
                elif pending_order["dir"] == -1 and b["l"] <= pending_order["limit"] <= b["h"]:
                    pos = {"dir": -1, "entry": pending_order["limit"], "sl": pending_order["sl"], "tp": pending_order["tp"], "idx": i}
                    pending_order = None
            else:
                pending_order = None

        if pos:
            if pos["dir"] == 1:
                if b["l"] <= pos["sl"]:
                    swing_trades.append({"dir": "LONG", "pnl": pos["sl"] - pos["entry"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
                elif b["h"] >= pos["tp"]:
                    swing_trades.append({"dir": "LONG", "pnl": pos["tp"] - pos["entry"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
                elif b["c"] < ema60[i]:
                    swing_trades.append({"dir": "LONG", "pnl": b["c"] - pos["entry"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
            else:
                if b["h"] >= pos["sl"]:
                    swing_trades.append({"dir": "SHORT", "pnl": pos["entry"] - pos["sl"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
                elif b["l"] <= pos["tp"]:
                    swing_trades.append({"dir": "SHORT", "pnl": pos["entry"] - pos["tp"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None
                elif b["c"] > ema60[i]:
                    swing_trades.append({"dir": "SHORT", "pnl": pos["entry"] - b["c"], "days": i - pos["idx"], "exit": b["time"].strftime("%Y-%m-%d")})
                    pos = None

        if not pos and not pending_order:
            a = atr14[i]
            if ema20[i] > ema60[i] and (dbars[i - 1]["l"] <= ema20[i - 1] * 1.005 or b["l"] <= ema20[i] * 1.005) and b["c"] > ema20[i] and b["c"] > b["o"]:
                lim = min(b["c"], ema20[i] * 1.002)
                pending_order = {"dir": 1, "limit": lim, "sl": lim - 1.5 * a, "tp": lim + 3.5 * a, "created": i}
            elif ema20[i] < ema60[i] and (dbars[i - 1]["h"] >= ema20[i - 1] * 0.995 or b["h"] >= ema20[i] * 0.995) and b["c"] < ema20[i] and b["c"] < b["o"]:
                lim = max(b["c"], ema20[i] * 0.998)
                pending_order = {"dir": -1, "limit": lim, "sl": lim + 1.5 * a, "tp": lim - 3.5 * a, "created": i}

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
        if not lpos:
            if b["c"] > w_ema10[i] and w_ema10[i] > w_ema30[i]:
                lpos = {"dir": 1, "entry": b["c"], "idx": i}
            elif b["c"] < w_ema10[i] and w_ema10[i] < w_ema30[i]:
                lpos = {"dir": -1, "entry": b["c"], "idx": i}

    for name, trs in [("스윙 지정가 대기 (일봉 EMA20/60)", swing_trades), ("장기 (주봉 EMA10/30 추세)", long_trades)]:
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
        print(f"[{name}] N={len(trs)} (L:{len(longs)} / S:{len(shorts)}), WR={len(wins)/len(trs)*100:.1f}%, Net={net:+.1f}pt, PF={pf:.2f}, MDD={mdd:.1f}pt, Avg={avg_d:.1f}d")
        print("  최근 5건:", [(t["exit"], t["dir"], round(t["pnl"], 1)) for t in trs[-5:]])
    print("오늘 스윙 지정가 신호:", evaluate_swing_signal(dbars))
    print("이번주 장기 지정가 신호:", evaluate_long_signal(wbars))


if __name__ == "__main__":
    if "--notify" in sys.argv:
        check_and_notify()
    else:
        backtest_5y()
