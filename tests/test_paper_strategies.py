#!/usr/bin/env python3
"""[PR #16] 모의투자 신규 2트랙(FHB · Noise Area) 검증 (네트워크·텔레그램 없이 실행).

검증 항목
  (a) FHB — 첫 1시간 고·저 산출(봉 부족 시 건너뜀)
  (b) FHB — 5분봉 종가 상향 돌파 롱 진입 · 손절 = max(첫1시간 저점, 진입-60pt)
  (c) FHB — +35pt 본절(진입+5pt) · 세션당 1회 진입
  (d) FHB — 원형 수집: 01:00 KST에 청산하지 않고 at01 스냅샷만 기록 · 01:00 이후 진입도 허용 · 16:00 ET 청산
  (e) Noise — 시간대별 σ = |slot 종가 - 그날 시가| · 14거래일 워밍업 게이트
  (f) Noise — 밴드(상단 max·하단 min)+VWAP 돌파 진입 · 0.1×ATR 갭 필터
  (g) Noise — 밴드/VWAP 이탈 · 0.2×ATR 손절 · 16:00 ET 전량 청산
  (h) Noise — 하락갭 날 하단 밴드 = min(시가, 전일 종가) - σ (클로드 재현 케이스)
  (i) Noise — 슬롯 없는 세션도 직전 종가(prev_close) 사슬에 반영
  (j) 반일장(13:00 ET) 다음 봉 청산 사유 문구
  (k) CSV — `strategy`·`at01` 컬럼 · 기존 9/11/12컬럼 마이그레이션 호환 · 텔레그램 없음

실행: python3 tests/test_paper_strategies.py
"""
import csv
import os
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import paper_trader as pt  # noqa: E402

KST = pt.KST
PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def _tmp():
    return tempfile.mkdtemp(prefix="paper_tracks_")


def B(day, hh, mm, o, h, l, c, **kw):
    """ET 2026-12-{day} HH:MM 봉 → KST aware dict (5분봉)."""
    dt = datetime(2026, 12, day, hh, mm, tzinfo=pt.ET).astimezone(KST)
    b = {"dt": dt, "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": 100.0}
    b.update(kw)
    return b


def _seed(ldir, **kw):
    st = {"pos_5m": None, "pend_5m": None, "pos_1h": None, "last_5m_ts": "", "last_1h_ts": "",
          "last_1h_signal_bar": "", "fhb": None, "noise": None}
    st.update(kw)
    pt._save_state(st, ldir, os.path.join(ldir, "paper_state.json"))


def _rows(ldir):
    p = os.path.join(ldir, "paper_trades.csv")
    if not os.path.exists(p):
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _h1_flat(n=20, px=20000.0, rng=55.0):
    """ATR14 = rng 이 나오는 평평한 1H 봉(노이즈 트랙의 갭 필터·손절 기준)."""
    out = []
    start = datetime(2026, 12, 2, 12, 0, tzinfo=KST)
    for i in range(n):
        out.append({"dt": start + timedelta(hours=i), "open": px, "high": px + rng / 2,
                    "low": px - rng / 2, "close": px, "volume": 100.0})
    return out


# ── (a)~(d) FHB ────────────────────────────────────────────────────────────
def _fhb_first_hour_bars(day=3, hi=21050.0, lo=21000.0):
    """ET 09:30~10:25 12개 5분봉 (첫 1시간)."""
    out = []
    for i in range(12):
        minute = 30 + 5 * i
        hh = 9 + minute // 60
        mm = minute % 60
        out.append(B(day, hh, mm, 21010, hi, lo, 21020))
    return out


def test_fhb_levels():
    print("\n[(a) FHB 첫 1시간 고·저]")
    bars = _fhb_first_hour_bars()
    hi, lo, n = pt._fhb_first_hour(bars, datetime(2026, 12, 3).date())
    check("첫 1시간 고점·저점 산출", (hi, lo, n) == (21050.0, 21000.0, 12), f"{hi}/{lo}/{n}")
    short = bars[:9]
    hi2, lo2, n2 = pt._fhb_first_hour(short, datetime(2026, 12, 3).date())
    check("봉 10개 미만이면 None(그날 FHB 건너뜀)", hi2 is None and lo2 is None and n2 == 9, f"{hi2}/{lo2}/{n2}")
    other = pt._fhb_first_hour(bars, datetime(2026, 12, 4).date())
    check("다른 날짜 세션은 빈 결과", other == (None, None, 0), str(other))


def _fhb_run(bars, ldir, extra=None):
    last_ts = (bars[0]["dt"] - timedelta(minutes=5)).isoformat()
    _seed(ldir, fhb={"session": "", "entered": False, "cleanup_done": False, "pos": None, "last_ts": last_ts})
    st = pt.step(bars, [], 0.0, log_dir=ldir, now=bars[-1]["dt"] + timedelta(minutes=5))
    if extra:
        st = pt.step(bars + extra, [], 0.0, log_dir=ldir, now=(bars + extra)[-1]["dt"] + timedelta(minutes=5))
    return st


def test_fhb_entry():
    print("\n[(b)(c) FHB 진입·손절·본절]")
    ldir = _tmp()
    bars = _fhb_first_hour_bars()
    bars.append(B(3, 10, 30, 21020, 21045, 21015, 21040))                  # 고점 미돌파(21040<21050)
    bars.append(B(3, 10, 35, 21040, 21062, 21030, 21060))                  # 종가 21060 > 21050 → 진입
    st = _fhb_run(bars, ldir)
    pos = (st.get("fhb") or {}).get("pos") or {}
    check("첫 1시간 고점 돌파 → 롱 진입", pos.get("dir") == "LONG" and abs(pos.get("ep", 0) - 21060.0) < 1e-9, str(pos))
    check("손절 = max(첫1시간 저점, 진입-60) = 21000", abs(pos.get("sl", 0) - 21000.0) < 1e-9, str(pos))
    check("포지션 strategy = fhb_long", pos.get("strategy") == pt.STRATEGY_FHB, str(pos))
    opens = [e for e in st["events"] if e["type"] == "OPEN"]
    check("OPEN 이벤트 1건", len(opens) == 1 and opens[0]["strategy"] == "fhb_long", str(st["events"]))

    # +35pt → 본절(진입+5pt)
    st = pt.step(bars + [B(3, 10, 40, 21070, 21098, 21065, 21095)], [], 0.0, log_dir=ldir,
                 now=datetime(2026, 12, 3, 10, 45, tzinfo=pt.ET).astimezone(KST))
    pos = (st.get("fhb") or {}).get("pos") or {}
    check("+35pt 도달 → 본절 이동(진입+5 = 21065)", abs(pos.get("sl", 0) - 21065.0) < 1e-9 and pos.get("be") is True,
          str(pos))

    # 세션당 1회 — 같은 날 다시 고점을 넘어도 두 번째 진입 없음
    st = pt.step(bars + [B(3, 10, 45, 21096, 21120, 21090, 21115)], [], 0.0, log_dir=ldir,
                 now=datetime(2026, 12, 3, 10, 50, tzinfo=pt.ET).astimezone(KST))
    opens = [e for e in st["events"] if e["type"] == "OPEN"]
    check("세션당 1회 진입(재돌파 무시)", not opens and (st["fhb"].get("entered") is True), str(st["events"]))


def test_fhb_sl_cap():
    print("\n[(b) FHB 손절 상한 60pt]")
    ldir = _tmp()
    bars = _fhb_first_hour_bars(hi=21050.0, lo=20800.0)     # 첫 1시간 저점이 아주 낮음
    bars.append(B(3, 10, 35, 21100, 21125, 21095, 21120))   # 진입 21120 → 21120-60 = 21060 > 저점 20800
    st = _fhb_run(bars, ldir)
    pos = (st.get("fhb") or {}).get("pos") or {}
    check("저점이 너무 멀면 진입-60pt로 손절 제한", abs(pos.get("sl", 0) - 21060.0) < 1e-9, str(pos))


def test_fhb_01_snapshot():
    print("\n[(d) FHB 원형 수집 — 01:00 KST 상태 기록(청산하지 않음)]")
    ldir = _tmp()
    bars = _fhb_first_hour_bars()
    bars.append(B(3, 10, 35, 21040, 21062, 21030, 21060))   # 진입 21060, 손절 21000(미보호)
    st = _fhb_run(bars, ldir)
    check("진입(전제)", (st.get("fhb") or {}).get("pos") is not None, str(st.get("fhb")))
    # ET 11:00 = KST 01:00 → 예전에는 여기서 미보호 청산했지만, 이제는 보유 + at01 기록만
    nxt = [B(3, 11, 0, 21058, 21062, 21050, 21055)]
    st = pt.step(bars + nxt, [], 0.0, log_dir=ldir, now=datetime(2026, 12, 3, 11, 5, tzinfo=pt.ET).astimezone(KST))
    pos = (st.get("fhb") or {}).get("pos") or {}
    at01 = pos.get("at01") or {}
    check("01:00 KST에도 원형대로 보유(청산 없음)", pos.get("dir") == "LONG" and _rows(ldir) == [], str(pos))
    check("at01 = 미보호 상태 기록", at01.get("state") == "unprotected", str(at01))
    check("at01 손익 = 01:00 봉 시가 - 진입 = -2.0pt", abs(float(at01.get("pnl_pt", 0)) - (-2.0)) < 1e-9, str(at01))
    check("at01 시각 = 01:00 KST", str(at01.get("at", "")).endswith("01:00:00"), str(at01))
    # 01:00 이후 고점을 넘어도, 같은 세션에서 두 번째 진입은 없다(세션당 1회는 그대로)
    st = pt.step(bars + nxt + [B(3, 11, 5, 21060, 21100, 21058, 21095)], [], 0.0, log_dir=ldir,
                 now=datetime(2026, 12, 3, 11, 10, tzinfo=pt.ET).astimezone(KST))
    pos = (st.get("fhb") or {}).get("pos") or {}
    check("세션당 1회 유지(추가 진입 없음)", abs(float(pos.get("ep", 0)) - 21060.0) < 1e-9, str(pos))


def test_fhb_entry_after_01():
    print("\n[(d) FHB 01:00 KST 이후 진입 허용(원형)]")
    ldir = _tmp()
    bars = _fhb_first_hour_bars()
    bars.append(B(3, 11, 30, 21040, 21062, 21030, 21060))   # ET 11:30 = KST 01:30, 첫1시간 고점 돌파
    st = _fhb_run(bars, ldir)
    pos = (st.get("fhb") or {}).get("pos") or {}
    check("01:00 이후 돌파도 진입(원형 수집)", pos.get("dir") == "LONG" and abs(pos.get("ep", 0) - 21060.0) < 1e-9, str(pos))
    check("at01 = after(01:00 제약 시나리오에는 없는 거래)", (pos.get("at01") or {}).get("state") == "after", str(pos.get("at01")))
    check("at01 손익은 비운다(비교 시 제외용)", (pos.get("at01") or {}).get("pnl_pt") is None, str(pos.get("at01")))


def test_fhb_close_at_1600():
    print("\n[(d) FHB 16:00 ET 장마감 청산 · at01 컬럼]")
    ldir = _tmp()
    bars = _fhb_first_hour_bars()
    bars.append(B(3, 10, 35, 21040, 21062, 21030, 21060))
    bars.append(B(3, 10, 40, 21070, 21098, 21065, 21095))   # +35pt → 본절(보호)
    bars.append(B(3, 11, 0, 21070, 21075, 21068, 21072))    # KST 01:00 — at01 = protected
    st = _fhb_run(bars, ldir)
    check("본절 도달(보호)", (st.get("fhb") or {}).get("pos", {}).get("be") is True, str(st.get("fhb")))
    tail = [B(3, 15, 55, 21100, 21105, 21098, 21102), B(3, 16, 0, 21102, 21110, 21100, 21105)]
    st = pt.step(bars + tail, [], 0.0, log_dir=ldir, now=datetime(2026, 12, 3, 16, 5, tzinfo=pt.ET).astimezone(KST))
    rows = _rows(ldir)
    check("16:00 ET 장마감 청산", len(rows) == 1 and "16:00" in rows[0]["reason"], str(rows))
    check("장마감 청산가 = 16:00 봉 시가", rows and abs(float(rows[0]["exit"]) - 21102.0) < 1e-9, str(rows))
    check("보호된 포지션은 01:00에 살아 있었다", len(rows) == 1 and "01:00" not in rows[0]["reason"], str(rows))
    check("CSV at01 = protected", rows and rows[0]["at01"] == "protected", str(rows[:1]))
    check("CSV at01_pnl_pt = 01:00 봉 시가 - 진입 = +10.0",
          rows and abs(float(rows[0]["at01_pnl_pt"]) - 10.0) < 1e-9, str(rows[:1]))
    check("CSV at01_at = 01:00", rows and rows[0]["at01_at"].endswith("01:00:00"), str(rows[:1]))


def test_fhb_half_day_reason():
    print("\n[(j) 반일장(13:00 ET) 청산 사유 문구]")
    ldir = _tmp()
    bars = _fhb_first_hour_bars()
    bars.append(B(3, 10, 35, 21040, 21062, 21030, 21060))   # 진입(미보호)
    bars.append(B(3, 12, 55, 21060, 21065, 21058, 21062))   # 반일장 마지막 RTH 봉(13:00 ET 마감)
    st = _fhb_run(bars, ldir)
    check("반일장 마감 전에는 보유", (st.get("fhb") or {}).get("pos") is not None, str(st.get("fhb")))
    nxt = [B(3, 18, 0, 21064, 21070, 21060, 21066)]         # 재개 봉에서 청산
    st = pt.step(bars + nxt, [], 0.0, log_dir=ldir, now=datetime(2026, 12, 3, 18, 5, tzinfo=pt.ET).astimezone(KST))
    rows = _rows(ldir)
    check("사유에 13:00 반일장 표기", len(rows) == 1 and "13:00 ET 반일장" in rows[0]["reason"], str(rows))
    check("16:00으로 잘못 적지 않는다", rows and "16:00" not in rows[0]["reason"], str(rows))
    check("반일장 청산가 = 재개 봉 시가", rows and abs(float(rows[0]["exit"]) - 21064.0) < 1e-9, str(rows))


# ── (e)~(g) Noise Area ─────────────────────────────────────────────────────
def _noise_hist(n=14, ref=20000.0, sigma=30.0, slots=(1000, 1030, 1100), close=None):
    """세션 히스토리 — open 기준 σ 표본(|slot - open|). close 기본값 = ref - 20(전일 종가 역할)."""
    return [{"date": f"2026-11-{i + 1:02d}", "open": ref, "ref_up": ref, "ref_lo": ref,
             "close": (ref - 20.0 if close is None else close),
             "slots": {str(s): ref + sigma for s in slots}} for i in range(n)]


def _noise_day(entry_close=20040.0, pre_close=20010.0, vwap=20005.0):
    """ET 09:30 ~ 11:00 5분봉 — 10:30 슬롯에서 밴드 상단(20030)을 넘는 봉."""
    out = [B(3, 9, 30, 20000, 20008, 19995, 20005)]
    out.append(B(3, 9, 55, 20005, 20012, 20000, pre_close, vwap=20003.0))       # 10:00 슬롯
    out.append(B(3, 10, 25, pre_close, entry_close + 2, pre_close - 2, entry_close, vwap=vwap))   # 10:30 슬롯
    return out


def _noise_run(bars, ldir, hist, h1=None, extra=None):
    """step 한 번으로 노이즈 트랙 진행 — 1H ATR14(55pt)는 합성 1H 봉으로 공급한다."""
    h1 = h1 if h1 is not None else _h1_flat()
    last_ts = (bars[0]["dt"] - timedelta(minutes=5)).isoformat()
    _seed(ldir, noise={"hist": hist, "sess": None, "pos": None, "last_ts": last_ts})
    st = pt.step(bars, h1, 0.0, log_dir=ldir, now=bars[-1]["dt"] + timedelta(minutes=5))
    if extra:
        st = pt.step(bars + extra, h1, 0.0, log_dir=ldir, now=(bars + extra)[-1]["dt"] + timedelta(minutes=5))
    return st


def test_noise_sigma():
    print("\n[(e) Noise σ 계산 · 워밍업]")
    hist = _noise_hist(14, sigma=30.0)
    sig, n = pt._noise_sigma(hist, 1030)
    check("14거래일 평균 |slot - 시가| σ = 30", abs(sig - 30.0) < 1e-9 and n == 14, f"{sig}/{n}")
    sig2, n2 = pt._noise_sigma(hist[:13], 1030)
    check("13거래일이면 σ 없음(워밍업)", sig2 is None and n2 == 13, f"{sig2}/{n2}")
    check("슬롯별 σ 독립", pt._noise_sigma(_noise_hist(14, sigma=12.0), 1000)[0] == 12.0)
    # σ 표본 기준은 '그날 시가' — 시가와 전일 종가가 벌어진 날도 시가로 잰다(구 state는 ref로 대체)
    mixed = _noise_hist(14, sigma=30.0)
    for s in mixed:
        s["ref"] = 20050.0          # 구 state 잔여값 — σ 계산에서 무시되어야 한다
    check("σ 표본은 시가 기준(ref 무시)", abs(pt._noise_sigma(mixed, 1030)[0] - 30.0) < 1e-9,
          str(pt._noise_sigma(mixed, 1030)))
    legacy = [{"date": s["date"], "ref": 20050.0, "close": 19980.0, "slots": s["slots"]} for s in mixed]
    check("구 state(ref만 있는 항목)는 ref를 시가로 간주", abs(pt._noise_sigma(legacy, 1030)[0] - 20.0) < 1e-9,
          str(pt._noise_sigma(legacy, 1030)))
    ldir = _tmp()
    st = _noise_run(_noise_day(), ldir, _noise_hist(5))
    check("히스토리 부족 → 진입 없음", (st.get("noise") or {}).get("pos") is None and _rows(ldir) == [], str(st.get("noise")))
    warm = (st.get("noise") or {}).get("warmup") or {}
    check("워밍업 진행 상황을 state에 남긴다", warm.get("sessions") == 5 and warm.get("need") == 14, str(warm))


def test_noise_entry():
    print("\n[(f) Noise 밴드+VWAP 돌파 진입 · 갭 필터]")
    ldir = _tmp()
    st = _noise_run(_noise_day(), ldir, _noise_hist(14))
    pos = (st.get("noise") or {}).get("pos") or {}
    check("10:30 슬롯 종가가 상단 밴드(20030) 돌파 → 롱", pos.get("dir") == "LONG" and abs(pos.get("ep", 0) - 20040.0) < 1e-9,
          str(pos))
    check("손절 = 진입 - 0.2×ATR14(55) = 20029", abs(pos.get("sl", 0) - 20029.0) < 1e-9, str(pos))
    check("밴드·σ 기록", abs(pos.get("band_up", 0) - 20030.0) < 1e-9 and abs(pos.get("sigma", 0) - 30.0) < 1e-9, str(pos))
    check("포지션 strategy = noise_area", pos.get("strategy") == pt.STRATEGY_NOISE, str(pos))

    # VWAP 위에서만 진입 — 종가가 밴드는 넘어도 VWAP 아래면 진입 없음
    ldir2 = _tmp()
    bars = _noise_day()
    bars[-1] = B(3, 10, 25, 20010, 20045, 20005, 20040, vwap=20050.0)
    st2 = _noise_run(bars, ldir2, _noise_hist(14))
    check("VWAP 아래면 진입 없음", (st2.get("noise") or {}).get("pos") is None, str(st2.get("noise")))

    # 갭 필터 — 상승갭(시가가 전일 종가보다 0.1×ATR 이상)이면 숏 금지
    #   하단 밴드 = min(시가 20060, 전일 19980) - 30 = 19950 → 19940 이탈은 밴드상 유효한 숏, 갭 필터만 막는다
    ldir3 = _tmp()
    gap_bars = [B(3, 9, 30, 20060, 20065, 20055, 20060),
                B(3, 9, 55, 20060, 20062, 20040, 20045, vwap=20055.0),
                B(3, 10, 25, 20045, 20048, 19938, 19940, vwap=19960.0)]   # 하단 밴드(19950) 아래로 이탈
    st3 = _noise_run(gap_bars, ldir3, _noise_hist(14))
    check("상승갭 → 숏 진입 금지", (st3.get("noise") or {}).get("pos") is None, str(st3.get("noise")))

    # 같은 밴드·같은 슬롯에서 갭이 없으면(시가 = 전일 종가) 숏 허용
    ldir4 = _tmp()
    flat_gap = [B(3, 9, 30, 19980, 19985, 19975, 19980),
                B(3, 9, 55, 19980, 19982, 19965, 19970, vwap=19975.0),
                B(3, 10, 25, 19970, 19972, 19935, 19940, vwap=19960.0)]   # 하단 밴드(19950) 이탈
    st4 = _noise_run(flat_gap, ldir4, _noise_hist(14))
    pos4 = (st4.get("noise") or {}).get("pos") or {}
    check("갭 없음 → 하단 밴드 이탈 숏 허용", pos4.get("dir") == "SHORT", str(pos4))


def test_noise_exits():
    print("\n[(g) Noise VWAP/밴드 이탈 · 손절 · 16:00 청산]")
    # (1) VWAP 이탈 → 청산 (손절선 20029는 지키고 종가만 VWAP 아래)
    ldir = _tmp()
    bars = _noise_day(vwap=20038.0)
    st = _noise_run(bars, ldir, _noise_hist(14))
    check("진입(전제)", (st.get("noise") or {}).get("pos") is not None, str(st.get("noise")))
    st = pt.step(bars + [B(3, 10, 55, 20035, 20036, 20032, 20033, vwap=20038.0)], _h1_flat(), 0.0, log_dir=ldir,
                 now=datetime(2026, 12, 3, 11, 0, tzinfo=pt.ET).astimezone(KST))
    rows = _rows(ldir)
    check("VWAP 이탈 → 청산", len(rows) == 1 and "밴드/VWAP" in rows[0]["reason"], str(rows))
    check("청산가 = 신호봉 종가", rows and abs(float(rows[0]["exit"]) - 20033.0) < 1e-9, str(rows))

    # (2) 밴드 이탈 → 청산 (손절이 밴드보다 멀 때: ATR 500 → 손절 100pt = 19940, 하단 밴드 19950)
    ldir_b = _tmp()
    bars_b = _noise_day(vwap=20005.0)
    st_b = _noise_run(bars_b, ldir_b, _noise_hist(14), h1=_h1_flat(rng=500.0))
    check("고변동 진입(전제)", (st_b.get("noise") or {}).get("pos") is not None, str(st_b.get("noise")))
    st_b = pt.step(bars_b + [B(3, 10, 55, 19990, 19992, 19948, 19945, vwap=19900.0)], _h1_flat(rng=500.0), 0.0,
                   log_dir=ldir_b, now=datetime(2026, 12, 3, 11, 0, tzinfo=pt.ET).astimezone(KST))
    rows_b = _rows(ldir_b)
    check("하단 밴드(19950) 이탈 → 청산(VWAP보다 먼저)", len(rows_b) == 1 and "밴드/VWAP" in rows_b[0]["reason"], str(rows_b))
    check("밴드 이탈 청산가 = 신호봉 종가", rows_b and abs(float(rows_b[0]["exit"]) - 19945.0) < 1e-9, str(rows_b))

    # (3) 0.2×ATR 손절
    ldir2 = _tmp()
    bars2 = _noise_day()
    st2 = _noise_run(bars2, ldir2, _noise_hist(14))
    st2 = pt.step(bars2 + [B(3, 10, 35, 20038, 20040, 20020, 20025, vwap=20026.0)], _h1_flat(), 0.0, log_dir=ldir2,
                  now=datetime(2026, 12, 3, 10, 40, tzinfo=pt.ET).astimezone(KST))
    rows2 = _rows(ldir2)
    check("0.2×ATR 손절(20029) 터치 → 손절 청산", len(rows2) == 1 and "손절" in rows2[0]["reason"], str(rows2))
    check("손절 청산가 = 20029", rows2 and abs(float(rows2[0]["exit"]) - 20029.0) < 1e-9, str(rows2))

    # (4) 16:00 ET 전량 청산
    ldir3 = _tmp()
    bars3 = _noise_day()
    st3 = _noise_run(bars3, ldir3, _noise_hist(14))
    st3 = pt.step(bars3 + [B(3, 15, 55, 20040, 20045, 20038, 20042),
                           B(3, 16, 0, 20041, 20045, 20038, 20044, vwap=20040.0)], _h1_flat(), 0.0, log_dir=ldir3,
                  now=datetime(2026, 12, 3, 16, 5, tzinfo=pt.ET).astimezone(KST))
    rows3 = _rows(ldir3)
    check("16:00 ET 장마감 전량 청산", len(rows3) == 1 and "16:00" in rows3[0]["reason"], str(rows3))


# ── (h)(i) Noise 밴드·prev_close ────────────────────────────────────────────
def test_noise_gap_down_band():
    print("\n[(h) 하락갭 날 하단 밴드 = min(시가, 전일 종가) - σ]")
    check("기준선: 상단 max · 하단 min", pt._noise_refs(19880.0, 19980.0) == (19980.0, 19880.0),
          str(pt._noise_refs(19880.0, 19980.0)))
    check("전일 종가 없으면 시가 하나로", pt._noise_refs(19880.0, None) == (19880.0, 19880.0))
    # 클로드 재현: 전일 종가 19980 · 오늘 시가 19880(-100 갭) · σ=30 · 10:30 종가 19940(VWAP 19942 아래)
    bars = [B(3, 9, 30, 19880, 19888, 19875, 19880),
            B(3, 9, 55, 19880, 19895, 19870, 19900, vwap=19905.0),                 # 10:00 슬롯
            B(3, 10, 25, 19900, 19945, 19898, 19940, vwap=19942.0)]               # 10:30 슬롯
    ldir = _tmp()
    st = _noise_run(bars, ldir, _noise_hist(14))
    nz = st.get("noise") or {}
    sess = nz.get("sess") or {}
    check("하단 밴드 19850(19880-30)로 잡힌다", abs(float(sess.get("ref_lo", 0)) - 19880.0) < 1e-9
          and abs(float(sess.get("ref_up", 0)) - 19980.0) < 1e-9, str(sess))
    check("상·하단 밴드를 세션에 함께 둔다(ref 하나가 아님)", "ref" not in sess or sess["ref_up"] != sess["ref_lo"], str(sess))
    check("하락갭 → 숏 진입 없음(19850 아래여야)", nz.get("pos") is None and _rows(ldir) == [], str(nz.get("pos")))
    check("구 밴드(19980-30=19950)에서는 19940 < 19950로 숏이 나왔을 자리", 19940.0 < 19980.0 - 30.0)


def test_noise_prev_close_chain():
    print("\n[(i) 슬롯 없는 세션도 prev_close 사슬에 반영]")
    # 구 state 세션(ref 하나·슬롯 없음)도 보정되는지
    old_sess = {"date": "2026-12-02", "open": 20000.0, "prev_close": 19990.0, "slots": {},
                "close": 19950.0, "entered": [], "ref": 20000.0}
    norm = pt._noise_norm_sess(dict(old_sess))
    check("구 state 세션 밴드 기준선 보정", norm.get("ref_up") == 20000.0 and norm.get("ref_lo") == 19990.0, str(norm))

    ldir = _tmp()
    bars = _noise_day()
    last_ts = (bars[0]["dt"] - timedelta(minutes=5)).isoformat()
    _seed(ldir, noise={"hist": _noise_hist(14), "sess": dict(old_sess), "pos": None, "last_ts": last_ts})
    st = pt.step(bars, _h1_flat(), 0.0, log_dir=ldir, now=bars[-1]["dt"] + timedelta(minutes=5))
    nz = st["noise"]
    check("prev_close = 슬롯 없는 직전 세션 종가(19950)", abs(float(nz["sess"]["prev_close"]) - 19950.0) < 1e-9, str(nz["sess"]))
    check("직전 세션 종가를 last_close로 남긴다", abs(float(nz.get("last_close")) - 19950.0) < 1e-9, str(nz.get("last_close")))
    check("히스토리에는 슬롯 있는 세션만 쌓인다", all(h.get("slots") for h in nz["hist"]), str(len(nz["hist"])))


# ── (k) CSV 호환 ───────────────────────────────────────────────────────────
def test_csv():
    print("\n[(k) CSV strategy·at01 컬럼 · 마이그레이션 호환]")
    check("COLS: 12번째 strategy · 마지막 3개 at01", pt.COLS[11] == "strategy" and pt.COLS[-3:] == ["at01", "at01_pnl_pt", "at01_at"]
          and len(pt.COLS) == 15, str(pt.COLS))
    check("구 9컬럼 헤더 = closed_at~reason", list(pt.LEGACY_COLS) == pt.COLS[:9], str(pt.LEGACY_COLS))

    # 구 11컬럼(이전 버전) 파일 → 12컬럼으로 값 보존 마이그레이션
    ldir = _tmp()
    path = os.path.join(ldir, "paper_trades.csv")
    head11 = ",".join(pt.COLS[:11])
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(head11 + "\r\n")
        f.write("2026-12-02 23:38:34,1H,1H래리돌파,LONG,27377.45,27474.05,96.1,2575480,1H본절/추적,2026-12-02 23:30:00,True\r\n")
    changed = pt._migrate_csv(path)
    rows = _rows(ldir)
    with open(path, newline="", encoding="utf-8") as f:
        head_now = f.readline().strip()
    check("11→15컬럼 마이그레이션 실행", changed is True and head_now == ",".join(pt.COLS), head_now)
    check("기존 값 보존 + strategy 빈 값", rows and rows[0]["pnl_pt"] == "96.1"
          and rows[0]["opened_at"] == "2026-12-02 23:30:00" and rows[0]["strategy"] == "", str(rows))

    # 신규 트랙 기록은 strategy 로 구분된다 (FHB: 01:00 상태도 함께 남는다)
    ldir2 = _tmp()
    bars = _fhb_first_hour_bars() + [B(3, 10, 35, 21040, 21062, 21030, 21060)]
    st = _fhb_run(bars, ldir2)
    st = pt.step(bars + [B(3, 11, 0, 21058, 21062, 21050, 21055),          # KST 01:00 — 미보호 상태 기록
                         B(3, 15, 55, 21060, 21065, 21058, 21062),
                         B(3, 16, 0, 21100, 21105, 21098, 21102)], [], 0.0, log_dir=ldir2,
                 now=datetime(2026, 12, 3, 16, 5, tzinfo=pt.ET).astimezone(KST))
    rows2 = _rows(ldir2)
    check("FHB 기록 strategy=fhb_long", rows2 and rows2[0]["strategy"] == "fhb_long", str(rows2))
    check("FHB 기록 at01=unprotected", rows2 and rows2[0]["at01"] == "unprotected", str(rows2[:1]))
    check("FHB 기록 at01_pnl_pt = -2.0", rows2 and abs(float(rows2[0]["at01_pnl_pt"]) - (-2.0)) < 1e-9, str(rows2[:1]))

    # 12컬럼(직전 버전, strategy까지) 파일 → 15컬럼으로 값 보존
    ldir4 = _tmp()
    path12 = os.path.join(ldir4, "paper_trades.csv")
    with open(path12, "w", encoding="utf-8", newline="") as f:
        f.write(",".join(pt.COLS[:12]) + "\r\n")
        f.write("2026-12-03 10:00:00,5m,노이즈밴드돌파,SHORT,20040.0,20010.0,29.75,797300,노이즈 손절,"
                "2026-12-03 09:55:00,True,noise_area\r\n")
    changed12 = pt._migrate_csv(path12)
    rows12 = _rows(ldir4)
    check("12→15컬럼 마이그레이션 실행", changed12 is True, str(changed12))
    check("12컬럼 값 보존 + at01 빈 값", rows12 and rows12[0]["strategy"] == "noise_area" and rows12[0]["pnl_pt"] == "29.75"
          and rows12[0]["at01"] == "", str(rows12[:1]))

    ldir3 = _tmp()
    bars3 = _noise_day()
    st3 = _noise_run(bars3, ldir3, _noise_hist(14))
    st3 = pt.step(bars3 + [B(3, 10, 55, 20040, 20042, 19955, 19960, vwap=19990.0)], _h1_flat(), 0.0, log_dir=ldir3,
                  now=datetime(2026, 12, 3, 11, 0, tzinfo=pt.ET).astimezone(KST))
    rows3 = _rows(ldir3)
    check("Noise 기록 strategy=noise_area", rows3 and rows3[0]["strategy"] == "noise_area", str(rows3))
    check("기존 트랙 기록은 strategy 5m/1h", pt._close_row({"dir": "LONG", "ep": 1.0}, 2.0, "1H", "x", 0.0,
                                                          datetime(2026, 12, 4)).get("strategy") == "1h")

    # 텔레그램 발송 코드 없음(이 모듈은 데이터 전용)
    src = open(os.path.join(ROOT, "paper_trader.py"), encoding="utf-8").read().lower()
    check("신규 트랙도 텔레그램 미발송", "sendmessage" not in src and "send_reliable" not in src)


if __name__ == "__main__":
    test_fhb_levels()
    test_fhb_entry()
    test_fhb_sl_cap()
    test_fhb_01_snapshot()
    test_fhb_entry_after_01()
    test_fhb_close_at_1600()
    test_fhb_half_day_reason()
    test_noise_sigma()
    test_noise_entry()
    test_noise_exits()
    test_noise_gap_down_band()
    test_noise_prev_close_chain()
    test_csv()
    print(f"\n결과: {len(PASS)} PASS / {len(FAIL)} FAIL")
    if FAIL:
        for f in FAIL:
            print("  - FAIL:", f)
        sys.exit(1)
