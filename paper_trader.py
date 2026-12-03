"""모의투자 엔진 — 실전 봇(nasdaq_smart_signal.py)의 기법을 24시간 수집·검증하는 데이터 엔진.

목적: 24시간 백테스팅(기법 검증)용 데이터 축적. 우리 기법(5분봉 + 1H)의 시그널을 빠짐없이
받아서 paper_trades.csv · paper_data(paper_summary.json)에 저장한다. **텔레그램 알림은 보내지 않는다**
(스케줄 액션 check.sh가 기록 후 sys.exit(1)로 조용히 끝나는 구조 유지).

1H 진입 판정은 실전 1H 3종 정예(prevday_break → ema20_pullback → larry)와 같은 조건식·같은
손절/청산 수치(ATR14×1.1 동적 45~90pt, +35pt 본절(진입+5pt), +80pt부터 고점∓35pt)를 쓴다.
다만 24시간 수집이므로 실전의 '23:30~01:00 창구 제한·세션당 1회'는 진입을 막지 않고
`in_main_window` 컬럼(본장 창구 진입 여부)으로만 표시해, 나중에 창구 안/밖 성적을 나눠 볼 수 있게 한다.

호출(스케줄 액션 check.sh): paper_trader.step(bars, b1h, offset, log_dir="state")
"""
import csv
import json
import os
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
STATE_PATH = os.path.join(LOG_DIR, "paper_state.json")
CSV_PATH = os.path.join(LOG_DIR, "paper_trades.csv")
PT_VAL_KRW = 26800   # NQ 1계약 1pt = 26,800원

# ── 실전 봇과 맞춰야 하는 값 ────────────────────────────────────────────────
# 실전 모듈을 읽지 못했을 때만 쓰는 기본값이다(정상 경로는 _live_cfg()가 실전 값을 읽는다).
H1_RULE_ORDER = ("prevday_break", "ema20_pullback", "daily_sr", "larry")
H1_DEFAULT_RULES = ("prevday_break", "ema20_pullback", "larry")
H1_ENTRY_WINDOW = (2330, 100)   # 실전 H1_ENTRY_WINDOW (KST HHMM, 자정 넘김) = 23:30~01:00
ENTRY_GRACE_SEC = 300           # 봉 마감 후 폴링 지연 보정(5분 체크 1주기) — in_main_window 판정용
MAX_BAR_AGE_SEC = 7800          # 실전과 동일: 마지막 1H 봉이 130분 넘게 묵은 봉으로는 진입하지 않음

# 규칙 → 매매일지 style 이름 (규칙별 성적을 나눠 보기 위한 표기)
H1_STYLE = {
    "prevday_break": "1H전일고저돌파",
    "ema20_pullback": "1H EMA20눌림",
    "larry": "1H래리돌파",
}

COLS = ["closed_at", "horizon", "style", "dir", "entry", "exit", "pnl_pt", "pnl_krw", "reason",
        "opened_at", "in_main_window"]


# ── 실전 설정 읽기 ─────────────────────────────────────────────────────────
def _live_cfg() -> dict:
    """실전 봇의 현재 1H 설정(진입 규칙·창구)을 그대로 읽어온다.

    실전 봇의 config.json/환경변수로 규칙이 바뀌면 모의투자 판정도 같이 따라가게 하는 것이 목적.
    테스트에서는 이 함수를 패치해 고정한다.
    """
    try:
        import nasdaq_smart_signal as live
        rules = tuple(r for r in live.H1_RULE_ORDER if r in live.H1_RULES)
        return {
            "rules": rules or H1_DEFAULT_RULES,
            "window": tuple(live.H1_ENTRY_WINDOW),
            "compute": live.compute_indicators,
            "round_tick": live.round_tick,
        }
    except Exception:
        return {
            "rules": H1_DEFAULT_RULES,
            "window": H1_ENTRY_WINDOW,
            "compute": None,
            "round_tick": round_tick,
        }


def round_tick(price: float, tick: float = 0.25) -> float:
    """실전 round_tick과 동일(0.25틱)."""
    return round(round(price / tick) * tick, 2)


def _as_kst(dt) -> datetime:
    if dt is None:
        return datetime.now(KST)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=KST)


def in_entry_window(dt: datetime, window: tuple = H1_ENTRY_WINDOW) -> bool:
    """실전 in_1h_entry_window과 동일 — 23:30~01:00 KST (01:00대 1분 안 포함)."""
    hhmm = dt.hour * 100 + dt.minute
    start, end = window
    return hhmm >= start or hhmm <= end


def in_main_window(now: datetime, bar_close: datetime | None = None, window: tuple = H1_ENTRY_WINDOW) -> str:
    """본장 창구(23:30~01:00 KST) 진입 여부 라벨 — "True"/"False".

    모의는 5분 폴링이라 01:00 봉 마감(01:00:03)을 놓칠 수 있어, 봉 마감 시각이 창구 안이고
    1주기(5분) 이내면 창구 진입으로 본다(실전이 그 시각에 잡았을 자리).
    """
    ok = in_entry_window(now, window)
    if not ok and bar_close is not None:
        ok = in_entry_window(bar_close, window) and 0 <= (now - bar_close).total_seconds() <= ENTRY_GRACE_SEC
    return "True" if ok else "False"


# ── 상태·기록 파일 ─────────────────────────────────────────────────────────
def _load_state(state_path: str = STATE_PATH) -> dict:
    if os.path.exists(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                st = json.load(f)
            for k, v in (("pos_5m", None), ("pend_5m", None), ("pos_1h", None),
                         ("last_5m_ts", ""), ("last_1h_ts", ""), ("last_1h_signal_bar", "")):
                st.setdefault(k, v)
            return st
        except Exception:
            pass
    return {"pos_5m": None, "pend_5m": None, "pos_1h": None, "last_5m_ts": "", "last_1h_ts": "",
            "last_1h_signal_bar": ""}


def _save_state(st: dict, log_dir: str = LOG_DIR, state_path: str = STATE_PATH) -> None:
    os.makedirs(log_dir, exist_ok=True)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, state_path)


def _migrate_csv(csv_path: str) -> bool:
    """구 9컬럼 파일(closed_at ~ reason)에 opened_at·in_main_window 컬럼을 붙인다(원자적·1회성).

    기존 거래 기록은 값 그대로 보존하고, 새 컬럼만 빈 값으로 채운다(과거 진입 시각은 복원 불가).
    """
    if not os.path.exists(csv_path):
        return False
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if not rows:
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(COLS)
        return True
    header = rows[0]
    if header == COLS:
        return False
    recs = [dict(zip(header, r)) for r in rows[1:]]
    tmp = csv_path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for rec in recs:
            w.writerow({c: rec.get(c, "") or "" for c in COLS})
    os.replace(tmp, csv_path)
    return True


def _append_trade(row: dict, log_dir: str = LOG_DIR, csv_path: str = CSV_PATH) -> None:
    os.makedirs(log_dir, exist_ok=True)
    _migrate_csv(csv_path)
    exists = os.path.exists(csv_path)
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        if not exists:
            w.writeheader()
        w.writerow({c: row.get(c, "") for c in COLS})


# ── 지표 (실전 1H 판정과 같은 계산) ────────────────────────────────────────
def _h1_indicators(bars: list) -> tuple:
    """실전 process_1h_dayswing의 EMA20/60·ATR14 계산을 그대로 옮긴 것(시드까지 동일)."""
    e20 = e60 = None
    k20, k60 = 2.0 / 21.0, 2.0 / 61.0
    trs = []
    for i, b in enumerate(bars):
        c = float(b["close"])
        e20 = c if e20 is None else c * k20 + e20 * (1.0 - k20)
        e60 = c if e60 is None else c * k60 + e60 * (1.0 - k60)
        pc = float(bars[i - 1]["close"]) if i > 0 else c
        trs.append(max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - pc), abs(float(b["low"]) - pc)))
    atr14 = sum(trs[-14:]) / min(len(trs), 14)
    return e20, e60, atr14


def _day_hl(bars: list) -> dict:
    """실전과 같은 세션 구분((dt - 8h).date())으로 일자별 고·저."""
    out, cur_d, hi, lo = {}, None, -1e9, 1e9
    for b in bars:
        sd = (b["dt"] - timedelta(hours=8)).date()
        if cur_d != sd:
            if cur_d is not None:
                out[cur_d] = (hi, lo)
            cur_d, hi, lo = sd, float(b["high"]), float(b["low"])
        else:
            hi, lo = max(hi, float(b["high"])), min(lo, float(b["low"]))
    if cur_d is not None:
        out[cur_d] = (hi, lo)
    return out


def sl_pts_of(atr14: float) -> float:
    """실전 1H 동적 손절폭 = min(90, max(45, round(ATR14 × 1.1)))."""
    return min(90.0, max(45.0, float(round(float(atr14) * 1.1))))


def judge_h1_rules(rules: tuple, bars: list, last: dict, prev: dict, e20: float, e60: float,
                   day_hl: dict, compute=None) -> tuple:
    """실전 1H 진입 판정(3종 정예)을 그대로 옮긴 것. 반환 = (방향|None, 규칙|None).

    순서 고정: prevday_break → ema20_pullback → larry (daily_sr은 정예에서 빠져 있음).
    """
    c, o = float(last["close"]), float(last["open"])
    sig, rule = None, None
    if "prevday_break" in rules:
        ds = sorted(day_hl.keys())
        if len(ds) >= 2:
            prev_hi, prev_lo = day_hl[ds[-2]]
            pc = float(prev["close"])
            if pc <= prev_hi and c > prev_hi and e20 > e60:
                sig, rule = "LONG", "prevday_break"
            elif pc >= prev_lo and c < prev_lo and e20 < e60:
                sig, rule = "SHORT", "prevday_break"
    if sig is None and "ema20_pullback" in rules:
        if e20 > e60 and float(last["low"]) <= e20 + 15.0 and c > e20 and c > o:
            sig, rule = "LONG", "ema20_pullback"
        elif e20 < e60 and float(last["high"]) >= e20 - 15.0 and c < e20 and c < o:
            sig, rule = "SHORT", "ema20_pullback"
    if sig is None and "larry" in rules:
        if compute is not None:
            compute(bars)   # 슈퍼트렌드 계산(실전과 동일 함수). 이미 계산된 봉이면 덮어써도 값이 같다.
        st_dir = int(last.get("supertrend_dir", 1))
        prev_rng = float(prev["high"]) - float(prev["low"])
        if c > o + 0.5 * prev_rng and st_dir == 1:
            sig, rule = "LONG", "larry"
        elif c < o - 0.5 * prev_rng and st_dir == -1:
            sig, rule = "SHORT", "larry"
    return sig, rule


def _close_row(pos: dict, exit_px: float, horizon: str, reason: str, offset: float, now: datetime) -> dict:
    is_l = pos["dir"] == "LONG"
    fee = 0.5 if horizon == "1H" else 0.25   # 왕복 수수료·슬리피지 차감(pt)
    pnl = round(((exit_px - pos["ep"]) if is_l else (pos["ep"] - exit_px)) - fee, 2)
    return {
        "opened_at": pos.get("opened_at", ""),
        "closed_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "horizon": horizon, "style": pos.get("style", ""), "dir": pos["dir"],
        "entry": round(pos["ep"] + offset, 2), "exit": round(exit_px + offset, 2),
        "pnl_pt": pnl, "pnl_krw": int(pnl * PT_VAL_KRW), "reason": reason,
        "in_main_window": pos.get("in_main_window", ""),
    }


def _manage_5m(st: dict, last5: dict, offset: float, events: list, ldir: str, cpath: str, now: datetime) -> None:
    """보유 5분봉 포지션 추적 — -25pt 손절 / +20pt 본절 +2pt / +50pt부터 고점-20pt."""
    p5 = st.get("pos_5m")
    if not p5:
        return
    h5, l5 = float(last5["high"]), float(last5["low"])
    is_l = p5["dir"] == "LONG"
    hit = False
    ex = None
    rsn = ""
    if is_l:
        if l5 <= p5["sl"]:
            hit, ex, rsn = True, p5["sl"], "손절/추적청산"
        else:
            p5["pk"] = max(p5["pk"], h5)
            g = p5["pk"] - p5["ep"]
            if g >= 50.0:
                p5["sl"] = max(p5["sl"], p5["pk"] - 20.0)
            elif g >= 20.0 and not p5.get("be"):
                p5["sl"] = max(p5["sl"], p5["ep"] + 2.0)
                p5["be"] = True
            if l5 <= p5["sl"]:
                hit, ex, rsn = True, p5["sl"], "본절/추적청산"
    else:
        if h5 >= p5["sl"]:
            hit, ex, rsn = True, p5["sl"], "손절/추적청산"
        else:
            p5["pk"] = min(p5["pk"], l5)
            g = p5["ep"] - p5["pk"]
            if g >= 50.0:
                p5["sl"] = min(p5["sl"], p5["pk"] + 20.0)
            elif g >= 20.0 and not p5.get("be"):
                p5["sl"] = min(p5["sl"], p5["ep"] - 2.0)
                p5["be"] = True
            if h5 >= p5["sl"]:
                hit, ex, rsn = True, p5["sl"], "본절/추적청산"
    if hit:
        row = _close_row(p5, ex, "5m", rsn, offset, now)
        _append_trade(row, ldir, cpath)
        events.append({"type": "CLOSE", **row})
        st["pos_5m"] = None


def _manage_1h(st: dict, last1: dict, offset: float, events: list, ldir: str, cpath: str, now: datetime) -> None:
    """보유 1H 포지션 추적 — 실전 process_1h_dayswing과 동일(+35pt 본절 진입+5pt / +80pt부터 고점-35pt)."""
    p1 = st.get("pos_1h")
    if not p1:
        return
    h1, l1 = float(last1["high"]), float(last1["low"])
    is_l = p1["dir"] == "LONG"
    hit = False
    ex = None
    rsn = ""
    if is_l:
        if l1 <= p1["sl"]:
            hit, ex, rsn = True, p1["sl"], "1H손절/추적"
        else:
            p1["pk"] = max(p1["pk"], h1)
            g = p1["pk"] - p1["ep"]
            if g >= 80.0:
                p1["sl"] = max(p1["sl"], round_tick(p1["pk"] - 35.0))
            elif g >= 35.0 and not p1.get("be"):
                p1["sl"] = max(p1["sl"], round_tick(p1["ep"] + 5.0))
                p1["be"] = True
            if l1 <= p1["sl"]:
                hit, ex, rsn = True, p1["sl"], "1H본절/추적"
    else:
        if h1 >= p1["sl"]:
            hit, ex, rsn = True, p1["sl"], "1H손절/추적"
        else:
            p1["pk"] = min(p1["pk"], l1)
            g = p1["ep"] - p1["pk"]
            if g >= 80.0:
                p1["sl"] = min(p1["sl"], round_tick(p1["pk"] + 35.0))
            elif g >= 35.0 and not p1.get("be"):
                p1["sl"] = min(p1["sl"], round_tick(p1["ep"] - 5.0))
                p1["be"] = True
            if h1 <= p1["sl"]:
                hit, ex, rsn = True, p1["sl"], "1H본절/추적"
    if hit:
        row = _close_row(p1, ex, "1H", rsn, offset, now)
        _append_trade(row, ldir, cpath)
        events.append({"type": "CLOSE", **row})
        st["pos_1h"] = None


def _new_5m_signal(last5: dict, prev5: dict, prev5_2: dict, h1_dir_5: str) -> tuple:
    """5분봉 4기법(안전눌림·공격장악·FVG갭·코너스RSI2·IBS눌림) 판정 — 기존 모의 로직 그대로."""
    if any(last5.get(k) is None for k in ("ema20", "ema60", "vwap", "adx")):
        return None, ""
    h5, l5 = float(last5["high"]), float(last5["low"])
    c5, o5 = float(last5["close"]), float(last5["open"])
    po, pc, ph, pl = float(prev5["open"]), float(prev5["close"]), float(prev5["high"]), float(prev5["low"])
    e20, e60, vwap, adx = float(last5["ema20"]), float(last5["ema60"]), float(last5["vwap"]), float(last5["adx"])
    rng = max(0.001, h5 - l5)
    br = abs(c5 - o5) / rng
    sdir = None
    style = ""
    if abs(e20 - e60) < 12.0:
        return None, ""
    if adx >= 22.0 and br >= 0.50:
        if e20 > e60 and l5 <= vwap * 1.0005 and c5 > vwap and c5 > o5:
            sdir, style = "LONG", "안전눌림"
        elif e20 < e60 and (h5 >= vwap * 0.9995 or h5 >= e20 * 0.9995) and c5 < vwap and c5 < e20 and c5 < o5:
            sdir, style = "SHORT", "안전눌림"
    if not sdir and rng < 100.0 and br >= 0.60:
        if pc < po and c5 > ph and c5 > vwap and (c5 - l5) / rng >= 0.70 and h1_dir_5 == "LONG":
            sdir, style = "LONG", "공격장악"
        elif pc > po and c5 < pl and c5 < vwap and (c5 - l5) / rng <= 0.30 and h1_dir_5 == "SHORT":
            sdir, style = "SHORT", "공격장악"
    if not sdir and adx >= 18.0:
        if l5 > float(prev5_2["high"]) + 3.0 and c5 > o5 and c5 > vwap:
            sdir, style = "LONG", "FVG갭"
        elif h5 < float(prev5_2["low"]) - 3.0 and c5 < o5 and c5 < vwap:
            sdir, style = "SHORT", "FVG갭"
    if not sdir:
        rsi2_5 = float(last5.get("rsi2", 50.0))
        if e20 > e60 and rsi2_5 <= 10.0 and c5 > vwap:
            sdir, style = "LONG", "코너스RSI2"
        elif e20 < e60 and rsi2_5 >= 90.0 and c5 < vwap:
            sdir, style = "SHORT", "코너스RSI2"
    if not sdir:
        ibs_v = (c5 - l5) / max(0.01, h5 - l5)
        if e20 > e60 and ibs_v <= 0.25 and c5 > vwap:
            sdir, style = "LONG", "IBS눌림"
        elif e20 < e60 and ibs_v >= 0.75 and c5 < vwap:
            sdir, style = "SHORT", "IBS눌림"
    if sdir:
        st_exp = "LONG" if int(last5.get("supertrend_dir", 1)) == 1 else "SHORT"
        if sdir != st_exp:
            sdir = None
    return sdir, style if sdir else ""


def step(bars_5m: list, bars_1h: list, offset: float, log_dir: str | None = None,
         now: datetime | None = None, live_price: float | None = None) -> dict:
    """봉이 새로 마감될 때마다 호출 — 보유 포지션 추적 + 신규 시그널 수집(24시간).

    log_dir: 상태·기록 저장 폴더(스케줄 액션은 "state")
    now: 판정 시각(기본 현재 KST). 테스트에서 고정할 때 사용.
    live_price: 현재가(묵은 신호 차단용). 없으면 그 차단만 생략된다.
    """
    ldir = log_dir or LOG_DIR
    spath = os.path.join(ldir, "paper_state.json")
    cpath = os.path.join(ldir, "paper_trades.csv")
    st = _load_state(spath)
    events: list = []
    now = _as_kst(now)
    cfg = _live_cfg()

    # ── 1) 5분봉: 24시간 수집(보유 추적 → 대기 주문 체결 → 신규 시그널) ─────
    if bars_5m and len(bars_5m) >= 30:
        last5 = bars_5m[-1]
        ts5 = last5["dt"].isoformat()
        if ts5 != st.get("last_5m_ts"):
            st["last_5m_ts"] = ts5
            _manage_5m(st, last5, offset, events, ldir, cpath, now)
            h5, l5 = float(last5["high"]), float(last5["low"])
            pend = st.get("pend_5m")
            if pend and not st.get("pos_5m"):
                pend["bars_left"] -= 1
                sl_v = pend["lim"] - 25.0 if pend["dir"] == "LONG" else pend["lim"] + 25.0
                if (pend["dir"] == "LONG" and l5 <= pend["lim"]) or (pend["dir"] == "SHORT" and h5 >= pend["lim"]):
                    win = in_main_window(now, now, cfg["window"])
                    pk0 = max(pend["lim"], h5) if pend["dir"] == "LONG" else min(pend["lim"], l5)
                    st["pos_5m"] = {"dir": pend["dir"], "style": pend["style"], "ep": pend["lim"], "sl": sl_v,
                                    "pk": pk0, "be": False,
                                    "opened_at": now.strftime("%Y-%m-%d %H:%M:%S"), "in_main_window": win}
                    events.append({"type": "OPEN", "horizon": "5m", "style": pend["style"], "dir": pend["dir"],
                                   "entry": round(pend["lim"] + offset, 2), "sl": round(sl_v + offset, 2),
                                   "opened_at": st["pos_5m"]["opened_at"], "in_main_window": win})
                    st["pend_5m"] = None
                elif pend["bars_left"] <= 0:
                    st["pend_5m"] = None
            if not st.get("pos_5m") and not st.get("pend_5m"):
                h1_dir_5 = ("LONG" if float(bars_1h[-1].get("ema20", 0.0)) > float(bars_1h[-1].get("ema60", 0.0))
                            else "SHORT") if bars_1h else "LONG"
                sdir, style = _new_5m_signal(last5, bars_5m[-2], bars_5m[-3], h1_dir_5)
                if sdir:
                    c5 = float(last5["close"])
                    lim = round((c5 - 10.0) if sdir == "LONG" else (c5 + 10.0), 2)
                    st["pend_5m"] = {"dir": sdir, "style": style, "lim": lim, "bars_left": 2}
                    sl_v = lim - 25.0 if sdir == "LONG" else lim + 25.0
                    events.append({"type": "PENDING", "horizon": "5m", "style": style, "dir": sdir,
                                   "entry": round(lim + offset, 2), "sl": round(sl_v + offset, 2)})

    # ── 2) 1H: 24시간 수집(보유 추적 → 신규 진입) ───────────────────────────
    if bars_1h and len(bars_1h) >= 70:
        last1, prev1 = bars_1h[-1], bars_1h[-2]
        ts1 = last1["dt"].isoformat()
        if ts1 != st.get("last_1h_ts"):
            st["last_1h_ts"] = ts1
            _manage_1h(st, last1, offset, events, ldir, cpath, now)

        fresh = (now - last1["dt"]).total_seconds() <= MAX_BAR_AGE_SEC
        if ts1 != st.get("last_1h_signal_bar") and fresh and not st.get("pos_1h"):
            e20, e60, atr14 = _h1_indicators(bars_1h)
            sig_dir, rule = judge_h1_rules(cfg["rules"], bars_1h, last1, prev1, e20, e60, _day_hl(bars_1h),
                                           cfg["compute"])
            if sig_dir is None:
                st["last_1h_signal_bar"] = ts1
            else:
                c = float(last1["close"])
                # 실전과 동일한 '묵은 신호' 차단: 마감가와 현재가가 ATR의 30%(최소 15pt) 넘게 벌어지면 진입 안 함
                if live_price is not None and abs(float(live_price) - c) > max(15.0, 0.3 * atr14):
                    st["last_1h_signal_bar"] = ts1
                    events.append({"type": "SKIP", "horizon": "1H", "style": H1_STYLE[rule], "dir": sig_dir,
                                   "reason": f"묵은 신호(마감 {c:.2f} vs 현재 {float(live_price):.2f})"})
                else:
                    rt = cfg["round_tick"] or round_tick
                    pts = sl_pts_of(atr14)
                    ep = rt(c)
                    sl = rt(ep - pts) if sig_dir == "LONG" else rt(ep + pts)
                    opened_at = now.strftime("%Y-%m-%d %H:%M:%S")
                    win = in_main_window(now, last1["dt"] + timedelta(hours=1), cfg["window"])
                    st["pos_1h"] = {"dir": sig_dir, "style": H1_STYLE[rule], "rule": rule, "ep": ep, "sl": sl,
                                    "pk": ep, "be": False, "opened_at": opened_at, "in_main_window": win,
                                    "entry_bar": ts1}
                    st["last_1h_signal_bar"] = ts1
                    events.append({"type": "OPEN", "horizon": "1H", "style": H1_STYLE[rule], "rule": rule,
                                   "dir": sig_dir, "entry": round(ep + offset, 2), "sl": round(sl + offset, 2),
                                   "opened_at": opened_at, "in_main_window": win})

    _save_state(st, ldir, spath)
    st["events"] = events
    return st
