"""모의투자 엔진 — 실전 봇(nasdaq_smart_signal.py)의 기법을 24시간 수집·검증하는 데이터 엔진.

목적: 24시간 백테스팅(기법 검증)용 데이터 축적. 기존 5분봉·1H 트랙에 **독립된 신규 2트랙**
(FHB 첫 1시간 돌파 · Noise Area 노이즈 밴드 돌파)을 더해, 검증 없이 실전에 넣지 않을 후보 기법의
성적을 먼저 쌓는다. **텔레그램 알림은 보내지 않는다**
(스케줄 액션 check.sh가 기록 후 sys.exit(1)로 조용히 끝나는 구조 유지).

1H 진입 판정은 실전 1H 4종 정예(prevday_break → ema20_pullback → daily_sr → larry)와 같은 조건식·
같은 손절/청산 수치(ATR14×1.1 동적 45~90pt, 추세형은 +50pt 본절(진입+20pt)·+200pt부터 고점∓200pt,
나머지는 +35pt 본절(진입+5pt)·+90pt부터 고점∓70pt = ③안 2026-12-15)를 쓴다. 다만 24시간 수집이므로
실전의 '23:30~00:59 창구 제한·세션당 1회'는 진입을 막지 않고
`in_main_window` 컬럼(본장 창구 진입 여부)으로만 표시해, 나중에 창구 안/밖 성적을 나눠 볼 수 있게 한다.

호출(스케줄 액션 check.sh): paper_trader.step(bars, b1h, offset, log_dir="state")

FHB는 **원형대로 수집**한다(ET 10:30~16:00 진입 · 16:00 ET 청산). 실전 1H C안의 01:00 KST 제약은
진입·청산을 막지 않고, 01:00 시점의 보호 여부와 손익을 CSV `at01`·`at01_pnl_pt`·`at01_at`에 남겨
사후에 '01:00 제약'과 '원형' 둘 다 계산할 수 있게 한다. Noise Area 밴드는 원형대로
상단 `max(오늘 시가, 전일 RTH 종가)+σ` · 하단 `min(오늘 시가, 전일 RTH 종가)-σ`이고
σ 표본은 `|slot 종가 - 그날 시가|`다.
"""
import csv
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:                       # tzdata 없는 환경 — 미국 동부 표준시(EST) 고정
    ET = timezone(timedelta(hours=-5))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
STATE_PATH = os.path.join(LOG_DIR, "paper_state.json")
CSV_PATH = os.path.join(LOG_DIR, "paper_trades.csv")
PT_VAL_KRW = 26800   # NQ 1계약 1pt = 26,800원

# ── 실전 봇과 맞춰야 하는 값 ────────────────────────────────────────────────
# 실전 모듈을 읽지 못했을 때만 쓰는 기본값이다(정상 경로는 _live_cfg()가 실전 값을 읽는다).
H1_RULE_ORDER = ("prevday_break", "ema20_pullback", "daily_sr", "larry")
H1_DEFAULT_RULES = ("prevday_break", "ema20_pullback", "larry", "daily_sr")
H1_ENTRY_WINDOW = (2330, 59)    # 실전 H1_ENTRY_WINDOW (KST HHMM, 자정 넘김) = 23:30~00:59 (C안: 01:00 진입 제외)
ENTRY_GRACE_SEC = 300           # 봉 마감 후 폴링 지연 보정(5분 체크 1주기) — in_main_window 판정용
MAX_BAR_AGE_SEC = 7800          # 실전과 동일: 마지막 1H 봉이 130분 넘게 묵은 봉으로는 진입하지 않음

# 1H 보호 수치 — 실전 모듈(nasdaq_smart_signal H1_BE_*/H1_TRAIL_*)과 같아야 한다.
# test_paper_sync ①이 두 값을 직접 대조해 어긋나면 실패시킨다.
# ③안(2026-12-15): daily_sr·ema20_pullback 추적 폭 40→70pt.
H1_BE_TRIGGER_PTS = 35.0   # +35pt 본절
H1_BE_LOCK_PTS = 5.0       # 본절 손절선 = 진입±5pt
H1_TRAIL_START_PTS = 90.0  # ③안: +90pt부터 추적
H1_TRAIL_GAP_PTS = 70.0    # ③안: 추적 거리 = 고점∓70pt (40→70)
# 추세형 3종(larry·prevday_break·donchian_55) 전용 청산 — 실전 H1_TREND_* 와 같아야 한다(③안).
# 실전과 같은 값으로 수집해야 '수집 데이터의 추세형 성적'이 실전과 어긋나지 않는다.
H1_TREND_RULES = ("larry", "prevday_break", "donchian_55")
H1_TREND_BE_TRIGGER_PTS = 50.0
H1_TREND_BE_LOCK_PTS = 20.0        # ③안: 5→20pt
H1_TREND_TRAIL_START_PTS = 200.0
H1_TREND_TRAIL_GAP_PTS = 200.0     # ③안: 100→200pt
# 넓은 꼬리봉 차단 (2026-12-16 · 실전 nasdaq_smart_signal 과 같은 식·같은 값) —
#   신호봉이 (고가-저가) ≥ 1.5×ATR14 이면서 |종가-시가| ≤ 0.4×(고가-저가) 이면 그 봉의 G1 진입을 건너뛴다.
# test_paper_sync 가 실전 함수와 결과를 직접 대조해 어긋나면 실패시킨다.
WIDE_WICK_RANGE_ATR = 1.5
WIDE_WICK_BODY_RATIO = 0.4


def wide_wick_block(bar: dict, atr14: float | None = None) -> bool:
    """넓은 꼬리봉 차단 — True 면 그 봉의 G1 진입을 건너뛴다(실전과 같은 식).

    넓은데 몸통이 얇은 봉(꼬리로 밀린 휩쏘)만 손실 덩어리라 두 조건을 함께 본다.
    값이 없거나 비정상이면 차단하지 않는다(기본 허용) — 실전과 동일.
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


def h1_exit_of(rule: str | None) -> dict:
    """규칙별 1H 본절·추적 수치 — 실전 nasdaq_smart_signal.h1_exit_params 와 같은 값(③안).

    (be=본절 발동pt, lock=본절 잠금pt, start=추적 발동pt, gap=추적 폭pt)
    모의는 이동 창구(move_hours)·01:00 정리까지는 흔하지 않는다(24시간 수집용 단순 모델).
    """
    if rule in H1_TREND_RULES:
        return {"be": H1_TREND_BE_TRIGGER_PTS, "lock": H1_TREND_BE_LOCK_PTS,
                "start": H1_TREND_TRAIL_START_PTS, "gap": H1_TREND_TRAIL_GAP_PTS}
    return {"be": H1_BE_TRIGGER_PTS, "lock": H1_BE_LOCK_PTS,
            "start": H1_TRAIL_START_PTS, "gap": H1_TRAIL_GAP_PTS}

# 규칙 → 매매일지 style 이름 (규칙별 성적을 나눠 보기 위한 표기)
H1_STYLE = {
    "prevday_break": "1H전일고저돌파",
    "ema20_pullback": "1H EMA20눌림",
    "daily_sr": "1H일봉지지저항",
    "larry": "1H래리돌파",
}

# ── 신규 전략 트랙 (모의 수집 전용 · 실전 신호와 무관) ──────────────
STRATEGY_FHB = "fhb_long"          # FHB: 첫 1시간 고점 돌파 (롱 전용)
STRATEGY_NOISE = "noise_area"      # Noise Area: 노이즈 밴드 돌파 (롱·숏)
STRATEGY_5M = "5m"                 # 기존 5분봉 4기법
STRATEGY_1H = "1h"                 # 기존 1H 4종 정예

# FHB (First Hour Breakout)
FHB_FIRST_HOUR_START = 930   # ET 09:30
FHB_FIRST_HOUR_END = 1030    # ET 10:30 (첫 1시간)
FHB_MIN_BARS = 10            # 첫 1시간 5분봉 12개 중 이만큼 없으면 그날 FHB는 건넌다
FHB_SL_CAP_PTS = 60.0        # 손절 = max(첫1시간 저점, 진입-60pt)
FHB_BE_TRIGGER_PTS = 35.0    # +35pt → 본절
FHB_BE_LOCK_PTS = 5.0        # 본절 = 진입+5pt
KST_0100_HHMM = 100          # KST 01:00 — 미보호 청산 + 이후 신규 진입 금지(실전 1H C안과 같은 이유)
KST_SESSION_END_HHMM = 700   # KST 07:00 — 01:00 이후 정리 구간의 끝(CME 브레이크 전)
RTH_OPEN = 930               # ET 정규장
RTH_CLOSE = 1600             # ET 정규장 마감

# Noise Area Breakout
NOISE_LOOKBACK = 14          # 최근 14거래일 RTH 시간대별 이동폭 평균
NOISE_SLOTS = tuple(h * 100 + m for h in range(10, 16) for m in (0, 30))   # 10:00 · 10:30 · … · 15:30 (봉 마감 시각)
NOISE_GAP_ATR = 0.1          # 갭 필터 = 0.1 × ATR14(1H)
NOISE_STOP_ATR = 0.2         # 손절 = 0.2 × ATR14(1H)


COLS = ["closed_at", "horizon", "style", "dir", "entry", "exit", "pnl_pt", "pnl_krw", "reason",
        "opened_at", "in_main_window", "strategy",
        # FHB 원형 수집용 — 01:00 KST 시점 상태(사후에 '01:00 제약' vs '원형' 둘 다 계산)
        "at01", "at01_pnl_pt", "at01_at"]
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
        # 모의가 실제로 판정하는 규칙(paper H1_RULE_ORDER ∩ 실전 H1_RULES)만 싣는다.
        # 2026-12-05 실전에 추가된 빗각(bitgak)은 전용 청산(50/150/70·오버나잇)이 필요해 모의 수집에서는 뺀다.
        rules = tuple(r for r in H1_RULE_ORDER if r in live.H1_RULES)
        return {
            "rules": rules or H1_DEFAULT_RULES,
            "window": tuple(live.H1_ENTRY_WINDOW),
            "compute": live.compute_indicators,
            "round_tick": live.round_tick,
            "daily_sr": getattr(live, "get_past_daily_sr_levels", None),   # daily_sr 규칙용 일봉 지지·저항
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
            "daily_sr": None,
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
                         ("last_5m_ts", ""), ("last_1h_ts", ""), ("last_1h_signal_bar", ""),
                         ("fhb", None), ("noise", None)):
                st.setdefault(k, v)
            return st
        except Exception:
            pass
    return {"pos_5m": None, "pend_5m": None, "pos_1h": None, "last_5m_ts": "", "last_1h_ts": "",
            "last_1h_signal_bar": "", "fhb": None, "noise": None}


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
    if header[:len(LEGACY_COLS)] != LEGACY_COLS or len(header) > len(COLS):
        # 헤더 없음/모르는 포맷 — 기존 값을 지우지 않는다. 원본은 .bak, 새 CSV로 이어쓴다.
        bak = _backup_file(csv_path)
        _write_csv_file(csv_path, [])
        _warn(f"알 수 없는 CSV 헤더{header[:len(LEGACY_COLS)]} — 원본을 {os.path.basename(bak)}으로 보존하고 새 CSV로 시작")
        return True
    # 구 9·11·12컬럼 = COLS의 앞부분 → 있는 컬럼은 이름으로, 모자란 컬럼은 빈 값으로 붙인다.
    recs = []
    for r in rows[1:]:
        if len(r) > len(header):
            recs.append(dict(zip(COLS, r)))                  # 값이 더 많은 혼합 행 — 위치로 매핑(값 보존)
        else:
            recs.append(dict(zip(header, r)))                # 컬럼명으로 매핑(없는 신규 컬럼은 빈 값)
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
                   day_hl: dict, compute=None, daily_sr_fn=None, offset: float = 0.0,
                   session=None) -> tuple:
    """실전 1H 진입 판정(4종 정예)을 그대로 옮긴 것. 반환 = (방향|None, 규칙|None).

    순서 고정: prevday_break → ema20_pullback → daily_sr → larry.
    daily_sr 은 실전과 같은 get_past_daily_sr_levels(일봉) 결과를 offset(현재 시세 공간 보정)만큼
    옮겨 쓴다. 일봉 조회가 불가능한 환경(daily_sr_fn=None)에서는 이 규칙만 건너뛰고 나머지로 판정한다.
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
    if sig is None and "daily_sr" in rules and daily_sr_fn is not None and session is not None:
        try:
            hh_d, hl_d = daily_sr_fn(session)
        except Exception as exc:      # 일봉 조회 실패 → daily_sr만 건넌다(수집은 계속)
            _warn(f"daily_sr 일봉 레벨 조회 실패: {type(exc).__name__}: {exc}")
            hh_d, hl_d = [], []
        hh_d = [float(x) - offset for x in hh_d]
        hl_d = [float(x) - offset for x in hl_d]
        if hl_d and any(float(last["low"]) <= lv + 20 and c > lv and c > o and (c - o) >= 15 for lv in hl_d):
            sig, rule = "LONG", "daily_sr"
        elif hh_d and any(float(last["high"]) >= lv - 20 and c < lv and c < o and (o - c) >= 15 for lv in hh_d):
            sig, rule = "SHORT", "daily_sr"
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
    at01 = pos.get("at01") or {}
    return {
        "opened_at": pos.get("opened_at", ""),
        "closed_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "horizon": horizon, "style": pos.get("style", ""), "dir": pos["dir"],
        "entry": round(pos["ep"] + offset, 2), "exit": round(exit_px + offset, 2),
        "pnl_pt": pnl, "pnl_krw": int(pnl * PT_VAL_KRW), "reason": reason,
        "in_main_window": pos.get("in_main_window", ""),
        # 구 트랙은 5m/1h, 신규 트랙은 fhb_long·noise_area 로 구분한다.
        "strategy": pos.get("strategy") or (STRATEGY_1H if horizon == "1H" else STRATEGY_5M),
        # FHB: 01:00 KST 시점 보호 여부와 그 시점 손익(pt, 수수료 전) — 01:00 제약 사후 계산용
        "at01": at01.get("state", ""),
        "at01_pnl_pt": at01.get("pnl_pt", ""),
        "at01_at": at01.get("at", ""),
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
    """보유 1H 포지션 추적 — 실전 process_1h_dayswing 과 동일한 규칙별 수치(③안).

    추세형(larry·prevday_break·donchian_55): +50pt 본절(진입+20pt) / +200pt부터 고점∓200pt
    나머지(daily_sr·ema20_pullback): +35pt 본절(진입+5pt) / +90pt부터 고점∓70pt
    """
    p1 = st.get("pos_1h")
    if not p1:
        return
    xp = h1_exit_of(p1.get("rule"))
    be_trig, be_lock, tr_start, tr_gap = xp["be"], xp["lock"], xp["start"], xp["gap"]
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
            if g >= tr_start:
                p1["sl"] = max(p1["sl"], round_tick(p1["pk"] - tr_gap))
            elif g >= be_trig and not p1.get("be"):
                p1["sl"] = max(p1["sl"], round_tick(p1["ep"] + be_lock))
                p1["be"] = True
            if l1 <= p1["sl"]:
                hit, ex, rsn = True, p1["sl"], "1H본절/추적"
    else:
        if h1 >= p1["sl"]:
            hit, ex, rsn = True, p1["sl"], "1H손절/추적"
        else:
            p1["pk"] = min(p1["pk"], l1)
            g = p1["ep"] - p1["pk"]
            if g >= tr_start:
                p1["sl"] = min(p1["sl"], round_tick(p1["pk"] + tr_gap))
            elif g >= be_trig and not p1.get("be"):
                p1["sl"] = min(p1["sl"], round_tick(p1["ep"] - be_lock))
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


# ── 신규 전략 트랙 공통 유틸 (미국 동부 세션 기준) ─────────────────────────
def _et(dt) -> datetime:
    """KST(또는 aware) 시각 → 미국 동부(ET). naive는 KST로 간주한다(서머타임은 zoneinfo가 처리)."""
    return _as_kst(dt).astimezone(ET)


def _et_hhmm(dt) -> int:
    e = _et(dt)
    return e.hour * 100 + e.minute


def _kst_hhmm(dt) -> int:
    k = _as_kst(dt)
    return k.hour * 100 + k.minute


def _kst_after_0100(dt) -> bool:
    """KST 01:00~06:59 구간인지 — 실전 1H C안과 같은 '01:00 이후' 구간(자정 넘김 숫자 비교 주의)."""
    return KST_0100_HHMM <= _kst_hhmm(dt) < KST_SESSION_END_HHMM


def _bar_close_dt(bar: dict) -> datetime:
    """5분봉 마감 시각(봉 시작 + 5분)."""
    return _as_kst(bar["dt"]) + timedelta(minutes=5)


def _et_bar_end_hhmm(hhmm: int) -> int:
    """ET 봉 시작 HHMM → 마감 HHMM(5분봉)."""
    h, m = divmod(int(hhmm), 100)
    m += 5
    if m >= 60:
        h, m = h + 1, m - 60
    return h * 100 + m


def _rth_close_reason(prefix: str, last_rth_end: int | None) -> str:
    """RTH 장마감 청산 사유 — 정규장(16:00 ET)·반일장(13:00 ET)·데이터 공백을 문구로 구분한다.

    반일장에는 16:00 봉이 없어 다음 봉(18:00 ET 재개)에서 청산되므로, 그때 '16:00 ET 청산'이라고
    적으면 실제 가격(다음 봉 시가)과 시각이 어긋난다. 마지막 RTH 봉의 마감 시각을 적되,
    공백으로 16:00도 13:00도 아니면 시각을 단정하지 않는다.
    """
    if last_rth_end is None or last_rth_end == RTH_CLOSE:
        return f"{prefix} 16:00 ET 장마감 청산"
    if last_rth_end == 1300:
        return f"{prefix} 장마감(13:00 ET 반일장) 후 다음 봉 시가 청산"
    return f"{prefix} 장마감 후 다음 봉 시가 청산(마지막 RTH 봉 {last_rth_end // 100:02d}:{last_rth_end % 100:02d} ET)"


def _side_pnl(dirn: str, ep: float, px: float) -> float:
    """방향 보정 손익(pt) — 수수료 차감 전."""
    return (float(px) - float(ep)) if dirn == "LONG" else (float(ep) - float(px))


def _new_bars(bars: list, last_ts: str) -> list:
    """last_ts 이후에 마감된 봉만 시간순으로(재시작·공백 후 따라잡기)."""
    out = [b for b in bars if _as_kst(b["dt"]).isoformat() > (last_ts or "")]
    out.sort(key=lambda b: _as_kst(b["dt"]))
    return out


def _track_close(pos: dict, exit_px: float, horizon: str, reason: str, offset: float,
                 close_dt: datetime, ldir: str, cpath: str, events: list, strategy: str) -> dict:
    """신규 트랙 포지션 정리 — CSV 기록 + 이벤트(텔레그램 없음)."""
    row = _close_row(dict(pos, strategy=pos.get("strategy") or strategy), exit_px, horizon, reason, offset, close_dt)
    _append_trade(row, ldir, cpath)
    events.append({"type": "CLOSE", **row})
    return row


# ── 트랙 1: FHB(First Hour Breakout · 롱 전용) ────────────────────────────
def _fhb_first_hour(bars: list, session) -> tuple:
    """세션(ET 날짜) 첫 1시간(09:30~10:30) 고·저. 5분봉이 FHB_MIN_BARS개 미만이면 (None, None, n)."""
    hi = lo = None
    n = 0
    for b in bars:
        e = _et(b["dt"])
        if e.date() != session:
            continue
        hhmm = e.hour * 100 + e.minute
        if FHB_FIRST_HOUR_START <= hhmm < FHB_FIRST_HOUR_END:
            n += 1
            h, l = float(b["high"]), float(b["low"])
            hi = h if hi is None else max(hi, h)
            lo = l if lo is None else min(lo, l)
    if n < FHB_MIN_BARS:
        return None, None, n
    return hi, lo, n


def _fhb_bar(fh: dict, bar: dict, bars: list, window: tuple, offset: float, events: list,
             ldir: str, cpath: str) -> None:
    """FHB 5분봉 1개 처리 — 보유 추적 → 본절 → 01:00 KST 상태 기록 → 16:00 ET 청산 → 신규 돌파 진입.

    모의 수집 원칙(PR #16 리뷰 반영): FHB는 **원형**(10:30~16:00 ET 진입 · 16:00 ET 청산)대로 수집한다.
    실전 1H C안의 01:00 KST 제약(미보호 청산 · 이후 진입 금지)은 진입·청산을 막지 않고,
    01:00 시점의 보호 여부·손익을 `pos["at01"]`(CSV `at01`·`at01_pnl_pt`·`at01_at`)에 1회 남겨
    사후에 '01:00 제약'과 '원형' 둘 다 계산할 수 있게 한다.
    """
    close_dt = _bar_close_dt(bar)
    e = _et(bar["dt"])
    ses = e.date().isoformat()
    hhmm = e.hour * 100 + e.minute
    if fh.get("session") != ses:
        if fh.get("pos"):
            _track_close(fh["pos"], float(bar["open"]), "5m", "FHB 세션 교체 정리", offset,
                         close_dt, ldir, cpath, events, STRATEGY_FHB)
        fh.update({"session": ses, "entered": False, "pos": None, "rth_end": None})
    if RTH_OPEN <= hhmm < RTH_CLOSE:
        fh["rth_end"] = _et_bar_end_hhmm(hhmm)      # 마지막 RTH 봉 마감 시각(반일장 문구용)

    pos = fh.get("pos")
    if pos is not None:
        # 01:00 KST 시점 상태 1회 기록 — 원형 보유는 그대로 두고, 01:00 제약 계산용 스냅샷만 남긴다.
        if pos.get("at01") is None and _kst_after_0100(bar["dt"]):
            pos["at01"] = {
                "state": "protected" if pos.get("be") else "unprotected",
                "at": _as_kst(bar["dt"]).strftime("%Y-%m-%d %H:%M:%S"),
                "px": round(float(bar["open"]), 2),
                "sl": round(float(pos["sl"]), 2),
                "peak": round(float(pos["pk"]), 2),
                "pnl_pt": round(_side_pnl(pos["dir"], pos["ep"], float(bar["open"])), 2),
            }
        if float(bar["low"]) <= pos["sl"]:
            _track_close(pos, min(float(bar["open"]), pos["sl"]), "5m", "FHB 손절/추적", offset,
                         close_dt, ldir, cpath, events, STRATEGY_FHB)
            fh["pos"] = None
        elif hhmm >= RTH_CLOSE:
            _track_close(pos, float(bar["open"]), "5m", _rth_close_reason("FHB", fh.get("rth_end")),
                         offset, close_dt, ldir, cpath, events, STRATEGY_FHB)
            fh["pos"] = None
        else:
            pos["pk"] = max(float(pos["pk"]), float(bar["high"]))
            if float(pos["pk"]) - float(pos["ep"]) >= FHB_BE_TRIGGER_PTS and not pos.get("be"):
                pos["sl"] = max(float(pos["sl"]), round_tick(float(pos["ep"]) + FHB_BE_LOCK_PTS))
                pos["be"] = True

    if fh.get("pos") is not None or fh.get("entered"):
        return
    if not (FHB_FIRST_HOUR_END <= hhmm < RTH_CLOSE):
        return
    hi, lo, _n = _fhb_first_hour(bars, e.date())
    if hi is None:
        return      # 첫 1시간 봉이 모자라면 그날 FHB는 건넌다
    c = float(bar["close"])
    if c <= hi:
        return      # 5분봉 종가가 첫 1시간 고점을 상향 돌파할 때만 롱
    ep = round_tick(c)
    sl = round_tick(max(float(lo), ep - FHB_SL_CAP_PTS))
    if sl >= ep:
        return
    fh["entered"] = True
    fh["pos"] = {"dir": "LONG", "ep": ep, "sl": sl, "pk": ep, "be": False, "strategy": STRATEGY_FHB,
                 "style": "FHB첫1시간돌파", "opened_at": close_dt.strftime("%Y-%m-%d %H:%M:%S"),
                 "in_main_window": in_main_window(close_dt, close_dt, window),
                 # 01:00 KST 이후 진입 = 01:00 제약 시나리오에서는 없을 거래
                 "at01": ({"state": "after", "at": _as_kst(bar["dt"]).strftime("%Y-%m-%d %H:%M:%S")}
                          if _kst_after_0100(bar["dt"]) else None)}
    events.append({"type": "OPEN", "horizon": "5m", "style": "FHB첫1시간돌파", "strategy": STRATEGY_FHB,
                   "dir": "LONG", "entry": round(ep + offset, 2), "sl": round(sl + offset, 2),
                   "opened_at": fh["pos"]["opened_at"], "in_main_window": fh["pos"]["in_main_window"]})


def _manage_fhb(st: dict, bars: list, window: tuple, offset: float, events: list,
                ldir: str, cpath: str) -> None:
    """FHB 트랙 진행 — 상태가 없으면 지금부터 수집(과거 봉 소급 진입 없음)."""
    fh = st.get("fhb")
    if not isinstance(fh, dict):
        fh = {}
    for k, v in (("session", ""), ("entered", False), ("pos", None), ("last_ts", ""), ("rth_end", None)):
        fh.setdefault(k, v)
    st["fhb"] = fh
    if not fh.get("last_ts"):
        fh["last_ts"] = _as_kst(bars[-1]["dt"]).isoformat()
        return
    for bar in _new_bars(bars, fh["last_ts"]):
        _fhb_bar(fh, bar, bars, window, offset, events, ldir, cpath)
        fh["last_ts"] = _as_kst(bar["dt"]).isoformat()


# ── 트랙 2: Noise Area Breakout(노이즈 밴드 돌파 · 롱/숏) ──────────────────
def _noise_refs(open_px: float, prev_close: float | None) -> tuple:
    """노이즈 밴드 기준선 — 상단 = max(오늘 시가, 전일 RTH 종가), 하단 = min(오늘 시가, 전일 RTH 종가).

    Noise Area 원형은 밴드를 오늘 시가 기준으로 대칭으로 만들기 때문에, 하락갭 날 하단 밴드가
    갭 폭만큼 위로 올라가면 안 된다(밴드를 하나의 max로 쓰면 하락갭 날 숏이 너무 일찍 나온다).
    """
    o = float(open_px)
    if prev_close is None:
        return o, o
    pc = float(prev_close)
    return max(o, pc), min(o, pc)


def _noise_sigma(hist: list, slot: int) -> tuple:
    """그 시간대(:00/:30)의 최근 14거래일 평균 |slot 종가 - 그날 시가| σ. 표본이 모자라면 (None, n).

    구 state(히스토리에 open 없이 ref만 있는 항목)는 ref를 시가로 간주해 이어 쓴다.
    """
    vals = []
    for s in hist:
        if str(slot) not in (s.get("slots") or {}):
            continue
        base = s.get("open", s.get("ref"))
        if base is None:
            continue
        vals.append(abs(float(s["slots"][str(slot)]) - float(base)))
    if len(vals) < NOISE_LOOKBACK:
        return None, len(vals)
    return sum(vals) / len(vals), len(vals)


def _noise_norm_sess(sess: dict) -> dict:
    """구 state 세션(ref 하나만 있던 구조)을 밴드 상·하단 기준선 구조로 보정한다."""
    if not isinstance(sess, dict):
        return sess
    if "ref_up" not in sess or "ref_lo" not in sess:
        o = sess.get("open", sess.get("ref"))
        if o is not None:
            sess["open"] = float(o)
            sess["ref_up"], sess["ref_lo"] = _noise_refs(o, sess.get("prev_close"))
    return sess


def _noise_push(nz: dict, sess: dict) -> None:
    """마감된 세션 → 히스토리(최근 14거래일 + 여유 1). 슬롯 기록이 없으면 히스토리에는 넣지 않는다.

    슬롯이 없는 세션도 '직전 세션 종가'(nz["last_close"])에는 반영된다 — 다음 날 갭 기준
    (prev_close)이 그보다 이전 세션 종가로 밀리지 않게 하기 위함(PR #16 리뷰 경미 1).
    """
    if not sess or not sess.get("slots") or sess.get("open") is None:
        return
    if any(h.get("date") == sess.get("date") for h in nz["hist"]):
        return
    ref_up, ref_lo = _noise_refs(sess["open"], sess.get("prev_close"))
    nz["hist"].append({"date": sess["date"], "open": float(sess["open"]),
                       "ref_up": ref_up, "ref_lo": ref_lo, "slots": dict(sess["slots"]),
                       "close": sess.get("close")})
    nz["hist"] = nz["hist"][-(NOISE_LOOKBACK + 1):]


def _noise_bar(nz: dict, bar: dict, window: tuple, offset: float, atr14: float | None,
               events: list, ldir: str, cpath: str) -> None:
    """노이즈 밴드 5분봉 1개 처리 — 장마감 청산 → 세션/슬롯 기록 → 추적 → 신규 진입."""
    close_dt = _bar_close_dt(bar)
    e = _et(bar["dt"])
    hhmm = e.hour * 100 + e.minute
    pos = nz.get("pos")
    if pos is not None and hhmm >= RTH_CLOSE:
        _track_close(pos, float(bar["open"]), "5m", _rth_close_reason("노이즈", nz.get("rth_end")),
                     offset, close_dt, ldir, cpath, events, STRATEGY_NOISE)
        nz["pos"] = None
        return
    if not (RTH_OPEN <= hhmm < RTH_CLOSE):
        return
    nz["rth_end"] = _et_bar_end_hhmm(hhmm)
    ses = e.date().isoformat()
    sess = nz.get("sess")
    if sess is None or sess.get("date") != ses:
        if sess is not None:
            _noise_push(nz, sess)
            if sess.get("close") is not None:
                nz["last_close"] = float(sess["close"])
        prev_close = nz.get("last_close")
        if prev_close is None and nz["hist"]:
            prev_close = nz["hist"][-1].get("close")
        sess = {"date": ses, "open": float(bar["open"]), "prev_close": prev_close,
                "slots": {}, "close": float(bar["close"]), "entered": []}
        sess["ref_up"], sess["ref_lo"] = _noise_refs(sess["open"], prev_close)
        nz["sess"] = sess
    sess["close"] = float(bar["close"])
    slot = None
    if e.minute in (25, 55):
        ce = e + timedelta(minutes=5)
        slot = ce.hour * 100 + ce.minute
    c = float(bar["close"])
    vwap = bar.get("vwap")
    if slot in NOISE_SLOTS:
        sess["slots"][str(slot)] = c

    pos = nz.get("pos")
    if pos is not None and pos.get("session") != ses:
        _track_close(pos, float(bar["open"]), "5m", "노이즈 세션 교체 정리", offset,
                     close_dt, ldir, cpath, events, STRATEGY_NOISE)
        nz["pos"] = None
        pos = None
    if pos is not None:
        is_l = pos["dir"] == "LONG"
        if is_l and float(bar["low"]) <= pos["sl"]:
            _track_close(pos, min(float(bar["open"]), pos["sl"]), "5m", "노이즈 손절", offset,
                         close_dt, ldir, cpath, events, STRATEGY_NOISE)
            nz["pos"] = None
        elif (not is_l) and float(bar["high"]) >= pos["sl"]:
            _track_close(pos, max(float(bar["open"]), pos["sl"]), "5m", "노이즈 손절", offset,
                         close_dt, ldir, cpath, events, STRATEGY_NOISE)
            nz["pos"] = None
        elif slot in NOISE_SLOTS and vwap is not None:
            sig, _n = _noise_sigma(nz["hist"], slot)
            if sig is not None:
                up, lo_b = float(sess["ref_up"]) + sig, float(sess["ref_lo"]) - sig
                if is_l and (c < lo_b or c < float(vwap)):
                    _track_close(pos, c, "5m", "노이즈 밴드/VWAP 이탈", offset,
                                 close_dt, ldir, cpath, events, STRATEGY_NOISE)
                    nz["pos"] = None
                elif (not is_l) and (c > up or c > float(vwap)):
                    _track_close(pos, c, "5m", "노이즈 밴드/VWAP 이탈", offset,
                                 close_dt, ldir, cpath, events, STRATEGY_NOISE)
                    nz["pos"] = None

    if nz.get("pos") is not None or slot not in NOISE_SLOTS:
        return
    if str(slot) in (sess.get("entered") or []):
        return
    if atr14 is None or vwap is None:
        return       # ATR14(1H)·VWAP 없이는 갭 필터·손절를 계산할 수 없다
    sig, _n = _noise_sigma(nz["hist"], slot)
    if sig is None:
        nz["warmup"] = {"slot": slot, "sessions": _n, "need": NOISE_LOOKBACK}
        return       # 14거래일 히스토리가 모이기 전에는 밴드를 만들지 않는다
    nz.pop("warmup", None)
    ref_up, ref_lo = float(sess["ref_up"]), float(sess["ref_lo"])
    up, lo_b = ref_up + sig, ref_lo - sig
    gap = float(sess["open"]) - float(sess["prev_close"]) if sess.get("prev_close") is not None else 0.0
    thr = NOISE_GAP_ATR * float(atr14)
    allow_long = allow_short = True
    if thr > 0 and gap >= thr:
        allow_short = False          # 상승갭 → 롱만
    elif thr > 0 and gap <= -thr:
        allow_long = False           # 하락갭 → 숏만
    if allow_long and c > up and c > float(vwap):
        dirn = "LONG"
    elif allow_short and c < lo_b and c < float(vwap):
        dirn = "SHORT"
    else:
        return
    ep = round_tick(c)
    stop = NOISE_STOP_ATR * float(atr14)
    sl = round_tick(ep - stop) if dirn == "LONG" else round_tick(ep + stop)
    if abs(ep - sl) < 0.5:
        return
    sess.setdefault("entered", []).append(str(slot))
    nz["pos"] = {"dir": dirn, "ep": ep, "sl": sl, "pk": ep, "be": False, "strategy": STRATEGY_NOISE,
                 "style": "노이즈밴드돌파", "opened_at": close_dt.strftime("%Y-%m-%d %H:%M:%S"),
                 "in_main_window": in_main_window(close_dt, close_dt, window), "session": ses,
                 "sigma": round(sig, 2), "band_up": round(up, 2), "band_lo": round(lo_b, 2)}
    events.append({"type": "OPEN", "horizon": "5m", "style": "노이즈밴드돌파", "strategy": STRATEGY_NOISE,
                   "dir": dirn, "entry": round(ep + offset, 2), "sl": round(sl + offset, 2),
                   "opened_at": nz["pos"]["opened_at"], "in_main_window": nz["pos"]["in_main_window"]})


def _noise_seed(nz: dict, bars: list) -> None:
    """첫 실행 — 지금 창에 있는 봉으로 세션 히스토리만 채운다(소급 진입·청산은 만들지 않는다)."""
    sessions, order = {}, []
    for bar in sorted(bars, key=lambda b: _as_kst(b["dt"])):
        e = _et(bar["dt"])
        hhmm = e.hour * 100 + e.minute
        if not (RTH_OPEN <= hhmm < RTH_CLOSE):
            continue
        d = e.date().isoformat()
        if d not in sessions:
            sessions[d] = {"date": d, "open": float(bar["open"]), "prev_close": None,
                           "slots": {}, "close": float(bar["close"]), "entered": []}
            order.append(d)
        s = sessions[d]
        s["close"] = float(bar["close"])
        if e.minute in (25, 55):
            ce = e + timedelta(minutes=5)
            slot = ce.hour * 100 + ce.minute
            if slot in NOISE_SLOTS:
                s["slots"][str(slot)] = float(bar["close"])
    prev_close = None
    for d in order:
        s = sessions[d]
        s["prev_close"] = prev_close
        s["ref_up"], s["ref_lo"] = _noise_refs(s["open"], prev_close)
        prev_close = s["close"]
    done = [sessions[d] for d in order]
    if done and bars and _et_hhmm(bars[-1]["dt"]) < RTH_CLOSE:
        nz["sess"] = done[-1]          # 마지막 세션은 진행 중 → 다음 봉부터 이어서 기록
        done = done[:-1]
    nz["hist"] = [s for s in done if s["slots"]][-(NOISE_LOOKBACK + 1):]
    nz["last_close"] = float(done[-1]["close"]) if done and done[-1].get("close") is not None else None


def _manage_noise(st: dict, bars: list, window: tuple, offset: float, atr14: float | None,
                  events: list, ldir: str, cpath: str) -> None:
    """Noise Area 트랙 진행 — 상태가 없으면 지금부터 수집(과거 봉 소급 진입 없음)."""
    nz = st.get("noise")
    if not isinstance(nz, dict):
        nz = {}
    for k, v in (("hist", []), ("sess", None), ("pos", None), ("last_ts", ""), ("last_close", None),
                 ("rth_end", None)):
        nz.setdefault(k, v)
    nz["sess"] = _noise_norm_sess(nz.get("sess"))      # 구 state 호환(밴드 상·하단 기준선)
    st["noise"] = nz
    if not nz.get("last_ts"):
        _noise_seed(nz, bars)
        nz["last_ts"] = _as_kst(bars[-1]["dt"]).isoformat()
        return
    for bar in _new_bars(bars, nz["last_ts"]):
        _noise_bar(nz, bar, window, offset, atr14, events, ldir, cpath)
        nz["last_ts"] = _as_kst(bar["dt"]).isoformat()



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
                                    "pk": pk0, "be": False, "strategy": STRATEGY_5M,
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
            session = (last1["dt"] - timedelta(hours=8)).date()   # 실전과 같은 세션 구분
            sig_dir, rule = judge_h1_rules(cfg["rules"], bars_1h, last1, prev1, e20, e60, _day_hl(bars_1h),
                                           cfg["compute"], daily_sr_fn=cfg.get("daily_sr"), offset=offset,
                                           session=session)
            if sig_dir is not None and wide_wick_block(last1, atr14):
                # 넓은 꼬리봉(휩쏘) 봉 — 실전과 같이 이 봉의 G1 진입은 건너뛴다(기록만, 알림 없음)
                st["last_1h_signal_bar"] = ts1
                events.append({"type": "SKIP", "horizon": "1H", "style": H1_STYLE[rule], "dir": sig_dir,
                               "reason": f"넓은 꼬리봉 차단(폭≥{WIDE_WICK_RANGE_ATR}×ATR14 & 몸통≤{WIDE_WICK_BODY_RATIO}×폭)"})
                sig_dir, rule = None, None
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
                                    "pk": ep, "be": False, "strategy": STRATEGY_1H, "opened_at": opened_at,
                                    "in_main_window": win, "entry_bar": ts1}
                    st["last_1h_signal_bar"] = ts1
                    events.append({"type": "OPEN", "horizon": "1H", "style": H1_STYLE[rule], "rule": rule,
                                   "dir": sig_dir, "entry": round(ep + offset, 2), "sl": round(sl + offset, 2),
                                   "opened_at": opened_at, "in_main_window": win})

    # ── 3) 신규 전략 트랙: FHB · Noise Area (5분봉 기반 · 모의 수집 전용 · 텔레그램 없음) ──
    if bars_5m:
        window = tuple(cfg.get("window") or H1_ENTRY_WINDOW)
        atr14_1h = _h1_indicators(bars_1h)[2] if len(bars_1h) >= 15 else None
        _manage_fhb(st, bars_5m, window, offset, events, ldir, cpath)
        _manage_noise(st, bars_5m, window, offset, atr14_1h, events, ldir, cpath)

    st["warnings"] = list(WARNINGS[-5:])
    _save_state(st, ldir, spath)
    st["events"] = events
    return st
