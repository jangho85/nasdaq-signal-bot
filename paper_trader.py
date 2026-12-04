"""모의투자 엔진 — 실전 봇(nasdaq_smart_signal.py)의 기법을 24시간 수집·검증하는 데이터 엔진.

목적: 24시간 백테스팅(기법 검증)용 데이터 축적. 우리 기법(5분봉 + 1H)의 시그널을 빠짐없이
받아서 paper_trades.csv · paper_data(paper_summary.json)에 저장한다. **텔레그램 알림은 보내지 않는다**
(스케줄 액션 check.sh가 기록 후 sys.exit(1)로 조용히 끝나는 구조 유지).

1H 진입 판정은 실전 1H 3종 정예(prevday_break → ema20_pullback → larry)와 같은 조건식·같은
손절/청산 수치(ATR14×1.1 동적 45~90pt, +35pt 본절(진입+5pt), +80pt부터 고점∓35pt)를 쓴다.
다만 24시간 수집이므로 실전의 '23:30~00:59 창구 제한·세션당 1회'는 진입을 막지 않고
`in_main_window` 컬럼(본장 창구 진입 여부)으로만 표시해, 나중에 창구 안/밖 성적을 나눠 볼 수 있게 한다.

호출(스케줄 액션 check.sh): paper_trader.step(bars, b1h, offset, log_dir="state")
"""
import csv
import json
import os
import shutil
import sys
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
H1_ENTRY_WINDOW = (2330, 59)    # 실전 H1_ENTRY_WINDOW (KST HHMM, 자정 넘김) = 23:30~00:59 (C안: 01:00 진입 제외)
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
LEGACY_COLS = COLS[:9]          # 구 9컬럼(closed_at ~ reason) — 이 헤더일 때만 마이그레이션한다

# 수집이 조용히 망가지는 것을 막기 위한 경고 보관함(최근 것만). step()이 state["warnings"]·events(WARN)로 내보낸다.
WARNINGS: list = []
WARNINGS_MAX = 20


def _warn(msg: str) -> None:
    """경고를 모으고 stderr에도 남긴다(텔레그램은 쓰지 않는다 — 이 모듈은 데이터 전용)."""
    try:
        if msg not in WARNINGS:
            WARNINGS.append(msg)
            del WARNINGS[:-WARNINGS_MAX]
        sys.stderr.write(f"[paper_trader] {msg}\n")
    except Exception:
        pass


# ── 실전 설정 읽기 ─────────────────────────────────────────────────────────
def _import_live():
    """실전 모듈 import — 테스트에서 실패를 흉내낼 수 있게 분리해 둔다."""
    import nasdaq_smart_signal as live
    return live


def _live_cfg() -> dict:
    """실전 봇의 현재 1H 설정(진입 규칙·창구)을 그대로 읽어온다.

    실전 봇의 config.json/환경변수로 규칙이 바뀌면 모의투자 판정도 같이 따라가게 하는 것이 목적.
    테스트에서는 이 함수를 패치해 고정한다.

    import 실패 시 기본값으로 계속 돌되 조용히 넘어가지 않는다(sync_ok=False + 경고).
    특히 compute=None이면 슈퍼트렌트가 계산되지 않아 래리 숏이 나오지 않으므로,
    동기화가 깨졌다는 사실을 events(WARN)·state["warnings"]·stderr로 남긴다.
    """
    try:
        live = _import_live()
        rules = tuple(r for r in live.H1_RULE_ORDER if r in live.H1_RULES)
        return {
            "rules": rules or H1_DEFAULT_RULES,
            "window": tuple(live.H1_ENTRY_WINDOW),
            "compute": live.compute_indicators,
            "round_tick": live.round_tick,
            "sync_ok": True,
        }
    except Exception as exc:
        msg = (f"실전 설정 동기화 실패(nasdaq_smart_signal import): {type(exc).__name__}: {exc}"
               " — 기본 규칙·기본 손절로 수집만 계속(래리 숏 판정 불가)")
        _warn(msg)
        return {
            "rules": H1_DEFAULT_RULES,
            "window": H1_ENTRY_WINDOW,
            "compute": None,
            "round_tick": round_tick,
            "sync_ok": False,
            "sync_error": msg,
        }


def round_tick(price: float, tick: float = 0.25) -> float:
    """실전 round_tick과 동일(0.25틱)."""
    return round(round(price / tick) * tick, 2)


def _as_kst(dt) -> datetime:
    """KST aware 시각으로 맞춘다 — naive는 KST로 간주(replace), aware는 실제 변환(astimezone).

    aware 시각(UTC 등)을 replace로 두면 15:00 UTC가 15:00 KST로 읽혀 창구 판정이 뒤집히므로
    astimezone으로 바꾼다(UTC 15:00 → KST 00:00 → 창구 안).
    """
    if dt is None:
        return datetime.now(KST)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def in_entry_window(dt: datetime, window: tuple = H1_ENTRY_WINDOW) -> bool:
    """실전 in_1h_entry_window과 동일 — 23:30~00:59 KST (01:00 정각 00시봉 진입은 제외)."""
    hhmm = dt.hour * 100 + dt.minute
    start, end = window
    return hhmm >= start or hhmm <= end


def in_main_window(now: datetime, bar_close: datetime | None = None, window: tuple = H1_ENTRY_WINDOW) -> str:
    """본장 창구(23:30~00:59 KST) 진입 여부 라벨 — "True"/"False".

    모의는 5분 폴링이라 봉 마감 직후를 놓칠 수 있어, 봉 마감 시각이 창구 안이고
    1주기(5분) 이내면 창구 진입으로 본다.

    주의: True는 '창구 안에서 수집됐다'는 뜻일 뿐, 실전이 그 자리에서 진입했을 자리와 같지는 않다.
    실전의 세션당 1회 제한·5분봉 보유 중 차단·손실 한도 잠금은 모의 수집에 반영되지 않으므로
    창구 안 성적을 실전 기대치로 그대로 읽으면 과대평가될 수 있다.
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


def _backup_file(path: str) -> str:
    """원본을 .bak으로 남긴다(이미 있으면 시각을 붙여 지우지 않는다)."""
    bak = path + ".bak"
    if os.path.exists(bak):
        bak = f"{path}.{datetime.now(KST):%Y%m%d-%H%M%S}.bak"
    shutil.copy2(path, bak)
    return bak


def _read_csv_rows(csv_path: str) -> tuple:
    """CSV 읽기 — BOM(엑셀 'CSV UTF-8')은 utf-8-sig, 실패하면 cp949(엑셀 한글 기본)로 재시도.

    반환 = (행 목록 | None, 사용한 encoding | None). 둘 다 실패하면 (None, None).
    """
    for enc in ("utf-8-sig", "cp949"):
        try:
            with open(csv_path, newline="", encoding=enc) as f:
                return list(csv.reader(f)), enc
        except UnicodeDecodeError:
            continue
    return None, None


def _write_csv_file(csv_path: str, recs: list) -> None:
    """COLS 헤더 + recs를 원자적으로 쓴다(.tmp → replace)."""
    tmp = csv_path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for rec in recs:
            w.writerow({c: rec.get(c, "") or "" for c in COLS})
    os.replace(tmp, csv_path)


def _migrate_csv(csv_path: str) -> bool:
    """구 9컬럼 파일(closed_at ~ reason)에 opened_at·in_main_window 컬럼을 붙인다(원자적·1회성).

    기존 거래 기록은 값 그대로 보존하고, 새 컬럼만 빈 값으로 채운다(과거 진입 시각은 복원 불가).
    방어 규칙(클로드 리뷰 PR #9):
      · BOM은 utf-8-sig로 읽어 첫 컬럼명을 지키고, cp949 파일도 읽어 살린다.
      · 구 9컬럼 헤더를 확인했을 때만 변환한다 — 헤더가 없거나 모르는 포맷이면 값을 덮어쓰지 않고
        원본을 .bak으로 남긴 뒤 새 CSV로 시작한다(수집 중단·반복 크래시 방지).
      · 빈 줄은 건너뛰고, 11값이 섞인 행은 위치로 매핑해 opened_at을 잃지 않는다.
    """
    if not os.path.exists(csv_path):
        return False
    try:
        if os.path.getsize(csv_path) == 0:
            _write_csv_file(csv_path, [])
            return True
    except OSError:
        return False
    rows, enc = _read_csv_rows(csv_path)
    if rows is None:
        bak = _backup_file(csv_path)
        _write_csv_file(csv_path, [])
        _warn(f"CSV 디코딩 실패(utf-8/cp949 아님) — 원본을 {os.path.basename(bak)}으로 보존하고 새 CSV로 시작")
        return True
    rows = [r for r in rows if any((c or "").strip() for c in r)]   # 빈 줄 스킵
    if not rows:
        _write_csv_file(csv_path, [])
        return True
    header = [(c or "").strip().lstrip("\ufeff") for c in rows[0]]
    if header == COLS:
        return False
    if header[:len(LEGACY_COLS)] != LEGACY_COLS:
        # 헤더 없음/모르는 포맷 — 기존 값을 지우지 않는다. 원본은 .bak, 새 CSV로 이어쓴다.
        bak = _backup_file(csv_path)
        _write_csv_file(csv_path, [])
        _warn(f"알 수 없는 CSV 헤더{header[:len(LEGACY_COLS)]} — 원본을 {os.path.basename(bak)}으로 보존하고 새 CSV로 시작")
        return True
    recs = []
    n_old = len(LEGACY_COLS)
    for r in rows[1:]:
        if len(r) > n_old:
            recs.append(dict(zip(COLS, r)))            # 10~11값 혼합 행 — 위치로 매핑(값 보존)
        else:
            recs.append(dict(zip(header[:n_old], r)))  # 구 9값 행 — 이름으로 매핑
    _backup_file(csv_path)                            # 변환 전 원본 보존
    _write_csv_file(csv_path, recs)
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
            if h1 >= p1["sl"]:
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
    if not cfg.get("sync_ok", True):
        events.append({"type": "WARN", "reason": cfg.get("sync_error", "실전 설정 동기화 실패")})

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

    st["warnings"] = list(WARNINGS[-5:])
    _save_state(st, ldir, spath)
    st["events"] = events
    return st
