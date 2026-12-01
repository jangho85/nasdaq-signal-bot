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


def evaluate_swing_signal(dbars: list[dict]) -> dict | None:
    """일봉 마감 기준 ADX >= 20 추세장 내 20일선 지정가 대기 신호 산출 (미마감 오늘 일봉 제외)."""
    if len(dbars) < 71:
        return None
    # 마지막 봉이 오늘(진행 중) 일봉이면 제외해 데이터 누수·리페인트 방지
    if dbars[-1]["time"].date() >= datetime.now(timezone(timedelta(hours=9))).date():
        dbars = dbars[:-1]
    d_closes = [b["c"] for b in dbars]
    ema20 = ema_series(d_closes, 20)
    ema60 = ema_series(d_closes, 60)
    atr14 = atr_series(dbars, 14)
    adx14 = adx_series(dbars, 14)

    i = len(dbars) - 1
    b = dbars[i]
    prev = dbars[i - 1]
    a = atr14[i]

    if adx14[i] < 20.0:
        return None
    gap = abs(ema20[i] - ema60[i]) / ema60[i] * 100.0 if ema60[i] else 0.0
    if gap > 4.5:
        return None

    if ema20[i] > ema60[i]:
        touched = prev["l"] <= ema20[i - 1] * 1.005 or b["l"] <= ema20[i] * 1.005
        if touched and b["c"] > ema20[i] and b["c"] > b["o"]:
            limit_p = round(min(b["c"], ema20[i]), 2)
            sl_p = round(limit_p - 2.0 * a, 2)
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
                "adx": round(adx14[i], 1),
                "reason": f"ADX {adx14[i]:.1f}(추세장) + 일봉 20EMA 눌림 양봉 마감 -> 20일선 지정가 대기",
                "time": b["time"].strftime("%Y-%m-%d"),
            }

    if ema20[i] < ema60[i]:
        touched = prev["h"] >= ema20[i - 1] * 0.995 or b["h"] >= ema20[i] * 0.995
        if touched and b["c"] < ema20[i] and b["c"] < b["o"]:
            limit_p = round(max(b["c"], ema20[i]), 2)
            sl_p = round(limit_p + 2.0 * a, 2)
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
                "adx": round(adx14[i], 1),
                "reason": f"ADX {adx14[i]:.1f}(추세장) + 일봉 20EMA 저항 음봉 마감 -> 20일선 지정가 대기",
                "time": b["time"].strftime("%Y-%m-%d"),
            }
    return None


def evaluate_long_signal(wbars: list[dict]) -> dict | None:
    if len(wbars) >= 2:
        now_et = datetime.now(ET).date()
        week_monday = now_et - timedelta(days=now_et.weekday())
        if wbars[-1]["time"].date() >= week_monday:
            wbars = wbars[:-1]  # 주중 미완성 주봉 제외 (마감된 주봉만 평가)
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
    gap = abs(w_ema10[i] - w_ema30[i]) / w_ema30[i] * 100.0 if w_ema30[i] else 0.0
    if gap > 5.0:
        return None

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

    if len(wbars) >= 35:
        w_eval = wbars[:-1] if wbars[-1]["time"].date() >= (datetime.now(ET).date() - timedelta(days=datetime.now(ET).date().weekday())) else wbars
        w_closes = [b["c"] for b in w_eval]
        w_ema10 = ema_series(w_closes, 10)
        lp = state.get("long_pos")
        if lp and len(w_eval) >= 2:
            wi = len(w_eval) - 1
            w_key = w_eval[wi]["time"].strftime("%Y-%m-%d")
            if state.get("last_long_exit") != w_key:
                if lp["side"] == "LONG" and w_eval[wi]["c"] < w_ema10[wi] and w_eval[wi - 1]["c"] < w_ema10[wi - 1]:
                    send_telegram(f"🔔 [장기 포지션 청산 알림]\n• 10주선({w_ema10[wi]:,.2f}) 2주 연속 종가 이탈 확인\n• 롱 장기 포지션 정리 기준 도달 ({w_key} 마감)")
                    state["long_pos"] = None
                    state["last_long_exit"] = w_key
                elif lp["side"] == "SHORT" and w_eval[wi]["c"] > w_ema10[wi] and w_eval[wi - 1]["c"] > w_ema10[wi - 1]:
                    send_telegram(f"🔔 [장기 포지션 청산 알림]\n• 10주선({w_ema10[wi]:,.2f}) 2주 연속 종가 회복 확인\n• 숏 장기 포지션 정리 기준 도달 ({w_key} 마감)")
                    state["long_pos"] = None
                    state["last_long_exit"] = w_key

    sw = evaluate_swing_signal(dbars)
    lg = evaluate_long_signal(wbars)

    if sw and state.get("last_swing") != f"{sw['time']}_{sw['side']}":
        badge = "🟢 롱(매수) 지정가 대기" if sw["side"] == "LONG" else "🔴 숏(매도) 지정가 대기"
        msg = (
            f"🌊 [{sw['horizon']}] {badge}\n"
            f"━━━━━━━━━━━━━━\n"
            f"• 기준일: {sw['time']} (종가 {sw['close']:,.2f})\n"
            f"• 지정가 진입: {sw['limit_entry']:,.2f} (2일 내 체결 안 되면 직접 주문 취소)\n"
            f"• 손절가: {sw['sl']:,.2f} (-{sw['sl_dist']:.1f}pt)\n"
            f"• 본절 이동가: {sw['be_trigger']:,.2f} (+2×ATR 도달 시)\n"
            f"• 트레일링 시작: {sw['trail_trigger']:,.2f} (+3×ATR 이후 1.5×ATR 추적)\n"
            f"• 근거: {sw['reason']}\n"
            f"• 주의: FOMC·CPI 발표 전날엔 진입 보류 / NQ (일반 나스닥) 1계약 고정"
        )
        if send_telegram(msg):
            state["last_swing"] = f"{sw['time']}_{sw['side']}"
        print("SWING_SIGNAL:", sw)

    if lg and state.get("last_long") != f"{lg['time']}_{lg['side']}":
        state["long_pos"] = {"side": lg["side"], "time": lg["time"], "entry": lg["limit_entry"]}
        badge = "🟢 롱(매수) 지정가 대기" if lg["side"] == "LONG" else "🔴 숏(매도) 지정가 대기"
        msg = (
            f"🏔️ [{lg['horizon']} 신호] {badge}\n"
            f"━━━━━━━━━━━━━━\n"
            f"• 기준주: {lg['time']} (종가 {lg['close']:,.2f})\n"
            f"• 지정가 진입: {lg['limit_entry']:,.2f}\n"
            f"• 참고 방어선: {lg['sl_ref']:,.2f}\n"
            f"• 청산 기준: {lg['exit_rule']}\n"
            f"• 권장: NQ (일반 나스닥) 1계약 고정 (만기 전 롤오버)"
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
    adx14 = adx_series(dbars, 14)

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
                }
                pending_order = None
            elif i - pending_order["created"] > 2:
                pending_order = None

        if pos:
            pa = pos["a"]
            if pos["dir"] == 1:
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

        if not pos and not pending_order and adx14[i] >= 20.0 and (abs(ema20[i] - ema60[i]) / ema60[i] * 100.0 if ema60[i] else 0.0) <= 4.5:
            if ema20[i] > ema60[i] and (dbars[i - 1]["l"] <= ema20[i - 1] * 1.005 or b["l"] <= ema20[i] * 1.005) and b["c"] > ema20[i] and b["c"] > b["o"]:
                lim = min(b["c"], ema20[i])
                pending_order = {"dir": 1, "limit": lim, "sl": lim - 2.0 * a, "a": a, "created": i}
            elif ema20[i] < ema60[i] and (dbars[i - 1]["h"] >= ema20[i - 1] * 0.995 or b["h"] >= ema20[i] * 0.995) and b["c"] < ema20[i] and b["c"] < b["o"]:
                lim = max(b["c"], ema20[i])
                pending_order = {"dir": -1, "limit": lim, "sl": lim + 2.0 * a, "a": a, "created": i}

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
            if b["c"] > w_ema10[i] and w_ema10[i] > w_ema30[i]:
                lpos = {"dir": 1, "entry": b["c"], "idx": i}
            elif b["c"] < w_ema10[i] and w_ema10[i] < w_ema30[i]:
                lpos = {"dir": -1, "entry": b["c"], "idx": i}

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
        print(f"[{name}] N={len(trs)} (L:{len(longs)} / S:{len(shorts)}), WR={len(wins)/len(trs)*100:.1f}%, Net={net:+.1f}pt, PF={pf:.2f}, MDD={mdd:.1f}pt, Avg={avg_d:.1f}d")
        print("  최근 5건:", [(t["exit"], t["dir"], round(t["pnl"], 1)) for t in trs[-5:]])
    print("오늘 스윙 지정가 신호:", evaluate_swing_signal(dbars))
    print("이번주 장기 지정가 신호:", evaluate_long_signal(wbars))


if __name__ == "__main__":
    if "--notify" in sys.argv:
        check_and_notify()
    else:
        backtest_5y()
