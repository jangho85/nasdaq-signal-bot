"""24-hour real-time paper trading engine for 5m 3-way & 1H Plan E strategies."""
import csv
import json
import os
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
STATE_PATH = os.path.join(LOG_DIR, "paper_state.json")
CSV_PATH = os.path.join(LOG_DIR, "paper_trades.csv")
PT_VAL_KRW = 26800


def _load_state(state_path: str = STATE_PATH) -> dict:
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"pos_5m": None, "pend_5m": None, "pos_1h": None, "last_5m_ts": "", "last_1h_ts": ""}


def _save_state(st: dict, log_dir: str = LOG_DIR, state_path: str = STATE_PATH) -> None:
    os.makedirs(log_dir, exist_ok=True)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, state_path)


def _append_trade(row: dict, log_dir: str = LOG_DIR, csv_path: str = CSV_PATH) -> None:
    os.makedirs(log_dir, exist_ok=True)
    exists = os.path.exists(csv_path)
    cols = ["closed_at", "horizon", "style", "dir", "entry", "exit", "pnl_pt", "pnl_krw", "reason"]
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        if not exists:
            w.writeheader()
        w.writerow(row)


def step(bars_5m: list, bars_1h: list, offset: float, log_dir: str | None = None) -> dict:
    """Update open paper positions and evaluate new entries on completed bars."""
    ldir = log_dir or LOG_DIR
    spath = os.path.join(ldir, "paper_state.json")
    cpath = os.path.join(ldir, "paper_trades.csv")
    st = _load_state(spath)
    events = []
    if not bars_5m or len(bars_5m) < 30 or not bars_1h or len(bars_1h) < 70:
        st["events"] = events
        return st

    last5 = bars_5m[-1]; prev5 = bars_5m[-2]; prev5_2 = bars_5m[-3]
    ts5 = last5["dt"].isoformat()
    if ts5 != st.get("last_5m_ts"):
        st["last_5m_ts"] = ts5
        h5, l5, c5, o5 = float(last5["high"]), float(last5["low"]), float(last5["close"]), float(last5["open"])

        # 1. Manage open 5m position
        p5 = st.get("pos_5m")
        if p5:
            is_l = p5["dir"] == "LONG"
            hit = False; ex = None; rsn = ""
            if is_l:
                if l5 <= p5["sl"]:
                    hit = True; ex = p5["sl"]; rsn = "손절/추적청산"
                else:
                    p5["pk"] = max(p5["pk"], h5)
                    g = p5["pk"] - p5["ep"]
                    if g >= 50.0:
                        p5["sl"] = max(p5["sl"], p5["pk"] - 20.0)
                    elif g >= 20.0 and not p5.get("be"):
                        p5["sl"] = max(p5["sl"], p5["ep"] + 2.0); p5["be"] = True
                    if l5 <= p5["sl"]:
                        hit = True; ex = p5["sl"]; rsn = "본절/추적청산"
            else:
                if h5 >= p5["sl"]:
                    hit = True; ex = p5["sl"]; rsn = "손절/추적청산"
                else:
                    p5["pk"] = min(p5["pk"], l5)
                    g = p5["ep"] - p5["pk"]
                    if g >= 50.0:
                        p5["sl"] = min(p5["sl"], p5["pk"] + 20.0)
                    elif g >= 20.0 and not p5.get("be"):
                        p5["sl"] = min(p5["sl"], p5["ep"] - 2.0); p5["be"] = True
                    if h5 >= p5["sl"]:
                        hit = True; ex = p5["sl"]; rsn = "본절/추적청산"
            if hit:
                pnl = round(((ex - p5["ep"]) if is_l else (p5["ep"] - ex)) - 0.25, 2)
                tr_row = {
                    "closed_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
                    "horizon": "5m", "style": p5["style"], "dir": p5["dir"],
                    "entry": round(p5["ep"] + offset, 2), "exit": round(ex + offset, 2),
                    "pnl_pt": pnl, "pnl_krw": int(pnl * PT_VAL_KRW), "reason": rsn,
                }
                _append_trade(tr_row, ldir, cpath)
                events.append({"type": "CLOSE", **tr_row})
                st["pos_5m"] = None

        # 2. Check pending 5m limit order (expires in 2 bars)
        pend = st.get("pend_5m")
        if pend and not st.get("pos_5m"):
            pend["bars_left"] -= 1
            if pend["dir"] == "LONG" and l5 <= pend["lim"]:
                sl_v = pend["lim"] - 25.0
                st["pos_5m"] = {"dir": "LONG", "style": pend["style"], "ep": pend["lim"], "sl": sl_v, "pk": max(pend["lim"], h5), "be": False}
                events.append({"type": "OPEN", "horizon": "5m", "style": pend["style"], "dir": "LONG", "entry": round(pend["lim"] + offset, 2), "sl": round(sl_v + offset, 2)})
                st["pend_5m"] = None
            elif pend["dir"] == "SHORT" and h5 >= pend["lim"]:
                sl_v = pend["lim"] + 25.0
                st["pos_5m"] = {"dir": "SHORT", "style": pend["style"], "ep": pend["lim"], "sl": sl_v, "pk": min(pend["lim"], l5), "be": False}
                events.append({"type": "OPEN", "horizon": "5m", "style": pend["style"], "dir": "SHORT", "entry": round(pend["lim"] + offset, 2), "sl": round(sl_v + offset, 2)})
                st["pend_5m"] = None
            elif pend["bars_left"] <= 0:
                st["pend_5m"] = None

        # 3. Evaluate new 5m entry (24h paper test)
        if not st.get("pos_5m") and not st.get("pend_5m"):
            h1_dir_5 = "LONG" if float(bars_1h[-1]["ema20"]) > float(bars_1h[-1]["ema60"]) else "SHORT"
            po, pc, ph, pl = float(prev5["open"]), float(prev5["close"]), float(prev5["high"]), float(prev5["low"])
            e20, e60, vwap, adx = float(last5["ema20"]), float(last5["ema60"]), float(last5["vwap"]), float(last5["adx"])
            rng = max(0.001, h5 - l5); br = abs(c5 - o5) / rng
            sdir = None; style = ""
            if abs(e20 - e60) < 12.0:
                pass
            elif adx >= 22.0 and br >= 0.50:
                if e20 > e60 and l5 <= vwap * 1.0005 and c5 > vwap and c5 > o5: sdir = "LONG"; style = "안전눌림"
                elif e20 < e60 and (h5 >= vwap * 0.9995 or h5 >= e20 * 0.9995) and c5 < vwap and c5 < e20 and c5 < o5: sdir = "SHORT"; style = "안전눌림"
            if abs(e20 - e60) >= 12.0 and not sdir and rng < 100.0 and br >= 0.60:
                if pc < po and c5 > ph and c5 > vwap and (c5 - l5) / rng >= 0.70 and h1_dir_5 == "LONG": sdir = "LONG"; style = "공격장악"
                elif pc > po and c5 < pl and c5 < vwap and (c5 - l5) / rng <= 0.30 and h1_dir_5 == "SHORT": sdir = "SHORT"; style = "공격장악"
            if abs(e20 - e60) >= 12.0 and not sdir and adx >= 18.0:
                if l5 > float(prev5_2["high"]) + 3.0 and c5 > o5 and c5 > vwap: sdir = "LONG"; style = "FVG갭"
                elif h5 < float(prev5_2["low"]) - 3.0 and c5 < o5 and c5 < vwap: sdir = "SHORT"; style = "FVG갭"
            if abs(e20 - e60) >= 12.0 and not sdir:
                rsi2_5 = float(last5.get("rsi2", 50.0))
                if e20 > e60 and rsi2_5 <= 10.0 and c5 > vwap: sdir = "LONG"; style = "코너스RSI2"
                elif e20 < e60 and rsi2_5 >= 90.0 and c5 < vwap: sdir = "SHORT"; style = "코너스RSI2"
            if abs(e20 - e60) >= 12.0 and not sdir:
                ibs_v = (c5 - l5) / max(0.01, h5 - l5)
                if e20 > e60 and ibs_v <= 0.25 and c5 > vwap: sdir = "LONG"; style = "IBS눌림"
                elif e20 < e60 and ibs_v >= 0.75 and c5 < vwap: sdir = "SHORT"; style = "IBS눌림"
            if sdir:
                st_exp = "LONG" if int(last5.get("supertrend_dir", 1)) == 1 else "SHORT"
                if sdir != st_exp:
                    sdir = None
            if sdir:
                lim = round((c5 - 10.0) if sdir == "LONG" else (c5 + 10.0), 2)
                st["pend_5m"] = {"dir": sdir, "style": style, "lim": lim, "bars_left": 2}
                sl_v = lim - 25.0 if sdir == "LONG" else lim + 25.0
                events.append({"type": "PENDING", "horizon": "5m", "style": style, "dir": sdir, "entry": round(lim + offset, 2), "sl": round(sl_v + offset, 2)})

    # 4. Manage 1H Plan E position
    last1 = bars_1h[-1]; prev1 = bars_1h[-2]
    ts1 = last1["dt"].isoformat()
    if ts1 != st.get("last_1h_ts"):
        st["last_1h_ts"] = ts1
        h1, l1, c1, o1 = float(last1["high"]), float(last1["low"]), float(last1["close"]), float(last1["open"])
        p1 = st.get("pos_1h")
        if p1:
            is_l = p1["dir"] == "LONG"
            hit = False; ex = None; rsn = ""
            if is_l:
                if l1 <= p1["sl"]:
                    hit = True; ex = p1["sl"]; rsn = "1H손절/추적"
                else:
                    p1["pk"] = max(p1["pk"], h1)
                    g = p1["pk"] - p1["ep"]
                    if g >= 80.0: p1["sl"] = max(p1["sl"], p1["pk"] - 35.0)
                    elif g >= 35.0 and not p1.get("be"): p1["sl"] = max(p1["sl"], p1["ep"] + 5.0); p1["be"] = True
                    if l1 <= p1["sl"]:
                        hit = True; ex = p1["sl"]; rsn = "1H본절/추적"
            else:
                if h1 >= p1["sl"]:
                    hit = True; ex = p1["sl"]; rsn = "1H손절/추적"
                else:
                    p1["pk"] = min(p1["pk"], l1)
                    g = p1["ep"] - p1["pk"]
                    if g >= 80.0: p1["sl"] = min(p1["sl"], p1["pk"] + 35.0)
                    elif g >= 35.0 and not p1.get("be"): p1["sl"] = min(p1["sl"], p1["ep"] - 5.0); p1["be"] = True
                    if h1 >= p1["sl"]:
                        hit = True; ex = p1["sl"]; rsn = "1H본절/추적"
            if hit:
                pnl = round(((ex - p1["ep"]) if is_l else (p1["ep"] - ex)) - 0.5, 2)
                tr_row = {
                    "closed_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"),
                    "horizon": "1H", "style": p1["style"], "dir": p1["dir"],
                    "entry": round(p1["ep"] + offset, 2), "exit": round(ex + offset, 2),
                    "pnl_pt": pnl, "pnl_krw": int(pnl * PT_VAL_KRW), "reason": rsn,
                }
                _append_trade(tr_row, ldir, cpath)
                events.append({"type": "CLOSE", **tr_row})
                st["pos_1h"] = None

        if not st.get("pos_1h"):
            e20, e60, atr14 = float(last1["ema20"]), float(last1["ema60"]), float(last1.get("atr14", 55.0))
            c2, o2 = float(prev1["close"]), float(prev1["open"])
            sdir = None; style = ""
            if c1 > e20 > e60 and l1 <= e20 and c1 > o1: sdir = "LONG"; style = "1H추세눌림"
            elif c1 < e20 < e60 and h1 >= e20 and c1 < o1: sdir = "SHORT"; style = "1H추세눌림"
            if not sdir:
                prev1_rng = float(prev1["high"]) - float(prev1["low"])
                st1 = int(last1.get("supertrend_dir", 1))
                if c1 > o1 + 0.5 * prev1_rng and st1 == 1: sdir = "LONG"; style = "1H래리돌파"
                elif c1 < o1 - 0.5 * prev1_rng and st1 == -1: sdir = "SHORT"; style = "1H래리돌파"
            if sdir:
                dsl = min(90.0, max(45.0, float(round(atr14 * 1.1))))
                sl = round((c1 - dsl) if sdir == "LONG" else (c1 + dsl), 2)
                st["pos_1h"] = {"dir": sdir, "style": style, "ep": c1, "sl": sl, "pk": c1, "be": False}
                events.append({"type": "OPEN", "horizon": "1H", "style": style, "dir": sdir, "entry": round(c1 + offset, 2), "sl": round(sl + offset, 2)})

    _save_state(st, ldir, spath)
    st["events"] = events
    return st
