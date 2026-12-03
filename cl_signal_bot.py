#!/usr/bin/env python3
"""
크루드오일(WTI / CL) 전용 시그널 모듈
- 5분봉 단타: 유동성 스윕 반전 + 코너스 RSI(2) + Supertrend(10,3) (22:00~01:30 KST)
- 주봉 장기: 20주 돈치안 채널 돌파 (터틀)
- 1분봉 지정가 추적 (PENDING -> OPEN / EXPIRED) + 하루 2패 서킷 브레이커
"""
from __future__ import annotations

import json
import os
import statistics
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CL_STATE_PATH = os.path.join(BASE_DIR, "logs", "cl_state.json")
CL_TV_SYM = "OANDA:WTICOUSD"
CL_CME_SYM = "NYMEX:CL1!"
DOLLAR_KRW = 1340000  # CL 1계약 $1.00 = $1,000 ≈ 134만 원


def _load_cl_state() -> dict:
    if os.path.exists(CL_STATE_PATH):
        try:
            with open(CL_STATE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"offset": 0.0, "last_offset_ts": 0.0, "daily_losses": {}, "active_pos": None}


def _save_cl_state(st: dict) -> None:
    os.makedirs(os.path.dirname(CL_STATE_PATH), exist_ok=True)
    tmp = CL_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CL_STATE_PATH)


def _fmt_cl(price: float, offset: float) -> str:
    return f"{price + offset:.2f}"


def _refresh_cl_offset(now_kst: datetime, st: dict, fetch_tv_bars) -> float:
    now_ts = now_kst.timestamp()
    if now_ts - float(st.get("last_offset_ts", 0.0)) < 1800:
        return float(st.get("offset", 0.0))
    try:
        b_cme = fetch_tv_bars("1", 40, symbol=CL_CME_SYM)
        b_oan = fetch_tv_bars("1", 40, symbol=CL_TV_SYM)
        if b_cme and b_oan:
            omap = {b["dt"]: b["close"] for b in b_oan}
            diffs = [b["close"] - omap[b["dt"]] for b in b_cme if b["dt"] in omap][-15:]
            if len(diffs) >= 5:
                st["offset"] = round(statistics.median(diffs), 2)
                st["last_offset_ts"] = now_ts
                _save_cl_state(st)
    except Exception:
        pass
    return float(st.get("offset", 0.0))


def _check_1m_fill_and_exit(now_kst: datetime, st: dict, offset: float, fetch_tv_bars, send_tg) -> None:
    pos = st.get("active_pos")
    if not pos:
        return
    try:
        b1 = fetch_tv_bars("1", 5, symbol=CL_TV_SYM)
    except Exception:
        return
    if not b1:
        return
    cur = b1[-1]
    hi, lo, cl = float(cur["high"]), float(cur["low"]), float(cur["close"])

    if pos.get("status") == "PENDING":
        ep = float(pos["ep"])
        if pos["dir"] == "LONG" and lo <= ep <= hi:
            pos["status"] = "OPEN"
            _save_cl_state(st)
            send_tg(f"🛢️ [오일 체결] 🟢 롱 진입 ({_fmt_cl(ep, offset)}) · 손절 {_fmt_cl(pos['sl'], offset)}")
            return
        if pos["dir"] == "SHORT" and lo <= ep <= hi:
            pos["status"] = "OPEN"
            _save_cl_state(st)
            send_tg(f"🛢️ [오일 체결] 🔴 숏 진입 ({_fmt_cl(ep, offset)}) · 손절 {_fmt_cl(pos['sl'], offset)}")
            return
        created_ts = float(pos.get("created_ts", 0.0))
        if created_ts and (now_kst.timestamp() - created_ts) >= 600:
            st["active_pos"] = None
            _save_cl_state(st)
            send_tg(f"🛢️ [오일 미체결 만료] {pos['dir']} ({_fmt_cl(ep, offset)}) 10분 경과 취소")
        return

    # OPEN position tracking
    ep = float(pos["ep"])
    is_l = pos["dir"] == "LONG"
    hit = False
    ex = cl
    rsn = ""
    if is_l:
        if lo <= pos["sl"]:
            hit, ex, rsn = True, float(pos["sl"]), "손절/추적"
        else:
            pos["pk"] = max(float(pos["pk"]), hi)
            g = pos["pk"] - ep
            if g >= 0.80:
                pos["sl"] = max(float(pos["sl"]), round(pos["pk"] - 0.25, 2))
            elif g >= 0.35 and not pos.get("be"):
                pos["sl"] = max(float(pos["sl"]), round(ep + 0.04, 2))
                pos["be"] = True
            if lo <= pos["sl"]:
                hit, ex, rsn = True, float(pos["sl"]), "본절/추적"
    else:
        if hi >= pos["sl"]:
            hit, ex, rsn = True, float(pos["sl"]), "손절/추적"
        else:
            pos["pk"] = min(float(pos["pk"]), lo)
            g = ep - pos["pk"]
            if g >= 0.80:
                pos["sl"] = min(float(pos["sl"]), round(pos["pk"] + 0.25, 2))
            elif g >= 0.35 and not pos.get("be"):
                pos["sl"] = min(float(pos["sl"]), round(ep - 0.04, 2))
                pos["be"] = True
            if hi >= pos["sl"]:
                hit, ex, rsn = True, float(pos["sl"]), "본절/추적"

    if hit:
        pnl = round(((ex - ep) if is_l else (ep - ex)) - 0.02, 2)
        krw = int(pnl * DOLLAR_KRW)
        today = now_kst.strftime("%Y-%m-%d")
        if pnl < 0:
            dl = st.setdefault("daily_losses", {})
            dl[today] = int(dl.get(today, 0)) + 1
        st["active_pos"] = None
        _save_cl_state(st)
        tag = "✅ 익절" if pnl > 0 else "🛑 손절"
        send_tg(f"🛢️ [오일 청산 · {tag}] {pos['dir']} ({rsn})\n💰 {pnl:+.2f}$ ({krw:+,d}원)")
        if pnl < 0 and st["daily_losses"].get(today, 0) >= 2:
            send_tg("🛑 [오일 서킷 브레이커 발동 · 오늘은 쉬어가자!] (2패 컷)")
    else:
        _save_cl_state(st)


def run_cl_cycle(now_kst: datetime, fetch_tv_bars, compute_indicators, send_tg) -> None:
    st = _load_cl_state()
    if now_kst.weekday() >= 5:
        return
    offset = _refresh_cl_offset(now_kst, st, fetch_tv_bars)
    _check_1m_fill_and_exit(now_kst, st, offset, fetch_tv_bars, send_tg)

    today = now_kst.strftime("%Y-%m-%d")
    hhmm = now_kst.hour * 100 + now_kst.minute

    # 1) 주봉 20주 돈치안 채널 돌파 + 슈퍼트렌드 일치 체크 (하루 1회, 22:30~23:30)
    if (2230 <= hhmm <= 2330) and st.get("last_1w_date") != today:
        st["last_1w_date"] = today
        _save_cl_state(st)
        try:
            bw = fetch_tv_bars("W", 100, symbol=CL_TV_SYM)
            if bw and len(bw) >= 25:
                compute_indicators(bw)
                cur_w = bw[-2]  # 직전 확정 주봉
                hi20 = max(float(x["high"]) for x in bw[-22:-2])
                lo20 = min(float(x["low"]) for x in bw[-22:-2])
                cw = float(cur_w["close"])
                st_w = int(cur_w.get("supertrend_dir", 1))
                atr_w = max(1.0, float(cur_w.get("atr14", 3.0)))
                sl_d = round(atr_w * 1.2, 2)
                if cw > hi20 and st_w == 1:
                    send_tg(
                        f"🛢️ [오일 주봉 장기] 🟢 20주 신고가 돌파 + ST 롱\n"
                        f"👉 진입가: {_fmt_cl(cw, offset)}\n"
                        f"🛡️ 손절: {_fmt_cl(cw - sl_d, offset)} (-${sl_d:.2f})\n"
                        f"🎯 목표: 본절 +${sl_d*1.2:.2f} · 추적 +${sl_d*2.5:.2f}"
                    )
                elif cw < lo20 and st_w == -1:
                    send_tg(
                        f"🛢️ [오일 주봉 장기] 🔴 20주 신저가 이탈 + ST 숏\n"
                        f"👉 진입가: {_fmt_cl(cw, offset)}\n"
                        f"🛡️ 손절: {_fmt_cl(cw + sl_d, offset)} (-${sl_d:.2f})\n"
                        f"🎯 목표: 본절 +${sl_d*1.2:.2f} · 추적 +${sl_d*2.5:.2f}"
                    )
        except Exception:
            pass

    # 1-2) 4시간봉 슈퍼트렌드 전환 스윙 (매 4시간봉 체크, 22:00~01:30 KST)
    if (hhmm >= 2200 or hhmm <= 130) and now_kst.minute % 15 == 0 and now_kst.second <= 12:
        try:
            b4 = fetch_tv_bars("240", 100, symbol=CL_TV_SYM)
            if b4 and len(b4) >= 65:
                b4_c = [b for b in b4 if b["dt"] + timedelta(hours=4, seconds=3) <= now_kst]
                if len(b4_c) >= 62:
                    b4_iso = b4_c[-1]["dt"].isoformat()
                    if st.get("last_4h_bar") != b4_iso:
                        st["last_4h_bar"] = b4_iso
                        _save_cl_state(st)
                        compute_indicators(b4_c)
                        cur4, prev4 = b4_c[-1], b4_c[-2]
                        st_cur = int(cur4.get("supertrend_dir", 1))
                        st_prev = int(prev4.get("supertrend_dir", 1))
                        if st_cur != st_prev:
                            c4 = float(cur4["close"])
                            atr4 = max(0.5, float(cur4.get("atr14", 1.5)))
                            sl4 = round(atr4 * 1.2, 2)
                            if st_cur == 1:
                                send_tg(
                                    f"🛢️ [오일 4H 스윙 · 슈퍼트렌드 전환] 🟢 롱\n"
                                    f"👉 진입가: {_fmt_cl(c4, offset)}\n"
                                    f"🛡️ 손절: {_fmt_cl(c4 - sl4, offset)} (-${sl4:.2f})\n"
                                    f"🎯 목표: 본절 +${sl4*1.2:.2f} · 추적 +${sl4*2.5:.2f}"
                                )
                            else:
                                send_tg(
                                    f"🛢️ [오일 4H 스윙 · 슈퍼트렌드 전환] 🔴 숏\n"
                                    f"👉 진입가: {_fmt_cl(c4, offset)}\n"
                                    f"🛡️ 손절: {_fmt_cl(c4 + sl4, offset)} (-${sl4:.2f})\n"
                                    f"🎯 목표: 본절 +${sl4*1.2:.2f} · 추적 +${sl4*2.5:.2f}"
                                )
        except Exception:
            pass

    # 2) 5분봉 메인 단타 (22:00 ~ 01:30 KST, EIA 발표 회피, 하루 2패 시 중단)
    if not (hhmm >= 2200 or hhmm <= 130):
        return
    # 미국 EIA 원유 재고 발표 회피 (수요일 23:25~23:59, 목요일 00:00~00:50 KST)
    wd = now_kst.weekday()
    if (wd == 2 and hhmm >= 2325) or (wd == 3 and hhmm <= 50):
        return
    if int(st.get("daily_losses", {}).get(today, 0)) >= 2:
        return
    if st.get("active_pos") is not None:
        return
    if not (now_kst.minute % 5 == 0 and now_kst.second <= 12):
        return

    try:
        b5 = fetch_tv_bars("5", 120, symbol=CL_TV_SYM)
    except Exception:
        return
    if not b5 or len(b5) < 65:
        return
    b5 = [b for b in b5 if b["dt"] + timedelta(minutes=5, seconds=1) <= now_kst]
    if not b5:
        return
    last = b5[-1]
    bar_iso = last["dt"].isoformat()
    if st.get("last_5m_bar") == bar_iso:
        return
    st["last_5m_bar"] = bar_iso
    _save_cl_state(st)

    compute_indicators(b5)
    last = b5[-1]
    c, o = float(last["close"]), float(last["open"])
    hi, lo = float(last["high"]), float(last["low"])
    e20, e60, vwap = float(last["ema20"]), float(last["ema60"]), float(last["vwap"])
    st_dir, rsi2 = int(last.get("supertrend_dir", 1)), float(last.get("rsi2", 50.0))

    hi12 = max(float(x["high"]) for x in b5[-13:-1])
    lo12 = min(float(x["low"]) for x in b5[-13:-1])

    sdir = None
    reason = ""
    if lo < lo12 and c > lo12 and c > o and e20 > e60 and st_dir == 1:
        sdir, reason = "LONG", "유동성 스윕 반등 (1시간 저점 털기)"
    elif hi > hi12 and c < hi12 and c < o and e20 < e60 and st_dir == -1:
        sdir, reason = "SHORT", "유동성 스윕 반락 (1시간 고점 털기)"
    elif e20 > e60 and rsi2 <= 10.0 and c > vwap and st_dir == 1:
        sdir, reason = "LONG", "코너스 RSI(2)≤10 눌림"
    elif e20 < e60 and rsi2 >= 90.0 and c < vwap and st_dir == -1:
        sdir, reason = "SHORT", "코너스 RSI(2)≥90 반락"

    if not sdir:
        return

    sl = round((c - 0.25) if sdir == "LONG" else (c + 0.25), 2)
    tp_short = round((c + 0.35) if sdir == "LONG" else (c - 0.35), 2)
    tp_long = round((c + 0.80) if sdir == "LONG" else (c - 0.80), 2)
    st["active_pos"] = {
        "dir": sdir, "ep": round(c, 2), "sl": sl, "pk": round(c, 2),
        "be": False, "status": "PENDING", "created_ts": now_kst.timestamp(),
    }
    _save_cl_state(st)

    emoji_dir = "🟢 롱" if sdir == "LONG" else "🔴 숏"
    send_tg(
        f"🛢️ [오일 5m 단타 · {reason}] {emoji_dir}\n"
        f"👉 진입 지정가: {_fmt_cl(c, offset)}\n"
        f"🛡️ 손절: {_fmt_cl(sl, offset)} (-$0.25 · -33.5만)\n"
        f"🎯 목표: +$0.35 (본절) · +$0.80 (추적)"
    )
