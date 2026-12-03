#!/usr/bin/env python3
"""
크루드오일(WTI / CL) 전용 시그널 모듈 (검수 패치판)
- 5분봉 단타: 유동성 스윕 반전 + 코너스 RSI(2) + Supertrend(10,3)
  · 신규 진입 창: 23:30~01:00 KST (HTS 직접 주문 가능 시간) — config.json 의 "CL_ENTRY_WINDOW" 로 변경 가능
- 주봉 장기: 20주 돈치안 채널 돌파 (봉 단위 1회 알림)
- 4시간봉 슈퍼트렌드 전환 스윙
- 1분봉 지정가 추적 (PENDING -> OPEN / EXPIRED) + 하루 2패 서킷 브레이커 (세션 날짜 기준)

패치 요약
  · 폴링 사이 1분봉을 전부 순회해 손절/추적 판정 (꼬리 놓침 방지, 같은 봉에서는 손절 우선)
  · 체결 판정: 알림 이후 봉 + 1틱(0.01) 관통 기준, 체결 봉은 손절만 점검(체결 전 고저 오염 차단)
  · 피드 장애 시에도 PENDING 만료 처리, 토요일 새벽(금요일 세션) 청산 추적 유지
  · atr14 키 누락 버그 수정, VWAP 앵커를 CL 세션(18:00 ET)으로
  · EIA 차단을 ET 기준으로, 킬스위치를 세션 날짜 기준으로
  · NQ 포지션 보유 중이면 신규 진입 보류(block_new), has_active_pos() 제공
  · 거래 로그 logs/cl_trade_log.csv
  · 개선안은 config.json "UPGRADES" 플래그(기본 OFF): cl_pullback / cl_atr_risk / cl_sweep_wick
"""
from __future__ import annotations

import csv
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    ET = timezone(timedelta(hours=-5))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
CL_STATE_PATH = os.path.join(BASE_DIR, "logs", "cl_state.json")
CL_LOG_PATH = os.path.join(BASE_DIR, "logs", "cl_trade_log.csv")
CL_TV_SYM = "OANDA:WTICOUSD"
CL_CME_SYM = "NYMEX:CL1!"
DOLLAR_KRW = 1340000  # CL 1계약 $1.00 = $1,000 ≈ 134만 원
TICK = 0.01
COST = 0.02           # 왕복 슬리피지/수수료 가정 ($)
BASE_SL = 0.25
BASE_BE_G, BASE_TR_G, BASE_TR_OFF = 0.35, 0.80, 0.25


def _cfg() -> dict:
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _upg() -> dict:
    u = {"cl_pullback": False, "cl_atr_risk": False, "cl_sweep_wick": False}
    u.update({k: bool(v) for k, v in (_cfg().get("UPGRADES") or {}).items() if k in u})
    return u


def _entry_window() -> tuple[int, int]:
    w = _cfg().get("CL_ENTRY_WINDOW") or [2200, 130]
    try:
        return int(w[0]), int(w[1])
    except Exception:
        return 2200, 130


def _in_window(hhmm: int, win: tuple[int, int]) -> bool:
    a, b = win
    return (hhmm >= a or hhmm <= b) if a > b else (a <= hhmm <= b)


def _sess_date(now_kst: datetime) -> str:
    """세션 날짜: 06:00 KST 기준 (금요일 밤 → 토요일 새벽도 금요일 세션)."""
    return (now_kst - timedelta(hours=6)).date().isoformat()


def _load_cl_state() -> dict:
    if os.path.exists(CL_STATE_PATH):
        try:
            with open(CL_STATE_PATH, "r", encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict):
                st.setdefault("daily_losses", {})
                st.setdefault("offset", 0.0)
                st.setdefault("last_offset_ts", 0.0)
                st.setdefault("active_pos", None)
                return st
        except Exception:
            pass
    return {"offset": 0.0, "last_offset_ts": 0.0, "daily_losses": {}, "active_pos": None}


def _save_cl_state(st: dict) -> None:
    os.makedirs(os.path.dirname(CL_STATE_PATH), exist_ok=True)
    tmp = CL_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CL_STATE_PATH)


def has_active_pos() -> bool:
    """오일 포지션(PENDING/OPEN)이 있으면 True — NQ 봇이 신규 진입 보류 판단에 사용."""
    return _load_cl_state().get("active_pos") is not None


def _log_event(event: str, pos: dict | None, price: float = 0.0, pnl: float = 0.0, offset: float = 0.0, note: str = "") -> None:
    try:
        os.makedirs(os.path.dirname(CL_LOG_PATH), exist_ok=True)
        is_new = not os.path.exists(CL_LOG_PATH)
        with open(CL_LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(["timestamp_kst", "event", "dir", "oanda_price", "offset", "hts_price", "sl", "pnl_usd", "note"])
            w.writerow([
                datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S"), event, (pos or {}).get("dir", ""),
                round(float(price), 3), round(float(offset), 2), round(float(price) + float(offset), 2),
                (pos or {}).get("sl", ""), round(float(pnl), 3), note,
            ])
    except Exception:
        pass


def _fmt_cl(price: float, offset: float) -> str:
    return f"{price + offset:.2f}"


def _ensure_atr(bars: list[dict], n: int = 14) -> None:
    """compute_indicators 가 atr14 를 넣어주지 않는 구버전이어도 동작하도록 보강."""
    if bars and "atr14" in bars[-1]:
        return
    atr = None
    for i, b in enumerate(bars):
        pc = float(bars[i - 1]["close"]) if i > 0 else float(b["open"])
        tr = max(float(b["high"]) - float(b["low"]), abs(float(b["high"]) - pc), abs(float(b["low"]) - pc))
        atr = tr if atr is None else (atr * (n - 1) + tr) / n
        b["atr14"] = atr


def _compute(compute_indicators, bars: list[dict], anchor=None) -> None:
    try:
        if anchor is not None:
            compute_indicators(bars, vwap_anchor_et=anchor)
        else:
            compute_indicators(bars)
    except TypeError:
        compute_indicators(bars)
    _ensure_atr(bars)


def _refresh_cl_offset(now_kst: datetime, st: dict, fetch_tv_bars, send_tg=None) -> float:
    now_ts = now_kst.timestamp()
    if now_ts - float(st.get("last_offset_ts", 0.0)) < 1800:
        return float(st.get("offset", 0.0))
    try:
        # CME(오프셋 기준)와 OANDA(실사용 피드) 1분봉을 병렬로 받아 대기 시간을 줄인다
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="cl-off") as ex:
            f_cme = ex.submit(fetch_tv_bars, "1", 40, CL_CME_SYM)
            f_oan = ex.submit(fetch_tv_bars, "1", 60, CL_TV_SYM)
            try:
                b_cme = f_cme.result()
            except Exception:
                b_cme = None
            try:
                b_oan = f_oan.result()
            except Exception:
                b_oan = None
        if b_cme and b_oan:
            omap = {b["dt"]: b["close"] for b in b_oan}
            diffs = [b["close"] - omap[b["dt"]] for b in b_cme if b["dt"] in omap][-15:]
            diffs = [d for d in diffs if -6.0 <= d <= 6.0]  # 월물 불일치(롤 직후) 이상치 제거
            if len(diffs) >= 5:
                new_off = round(statistics.median(diffs), 2)
                old_off = float(st.get("offset", 0.0))
                if send_tg and old_off and abs(new_off - old_off) >= 0.5:
                    send_tg(f"⚠️ [오일 오프셋 급변] {old_off:+.2f} → {new_off:+.2f}$ — 월물 롤/캘린더 스프레드 가능, HTS 가격과 대조하세요.")
                st["offset"] = new_off
                st["last_offset_ts"] = now_ts
                _save_cl_state(st)
    except Exception:
        pass
    return float(st.get("offset", 0.0))


def _bar_step(pos: dict, hi: float, lo: float, fresh: bool = False) -> tuple[bool, float, str]:
    """1분봉 하나로 손절/본절/추적을 갱신. 같은 봉에서는 (고가로 스탑 갱신 → 저가 터치) 순으로 보수적으로 판정.
    fresh=True(체결 봉): 체결 전 고저가 섞여 있으므로 피크 갱신 없이 손절만 점검."""
    ep = float(pos["ep"])
    mult = float(pos.get("mult", 1.0))
    be_g, tr_g, tr_off = BASE_BE_G * mult, BASE_TR_G * mult, BASE_TR_OFF * mult
    is_l = pos["dir"] == "LONG"
    if is_l:
        if lo <= float(pos["sl"]):
            return True, float(pos["sl"]), "본절/추적" if pos.get("be") else "손절"
        if not fresh:
            pos["pk"] = max(float(pos["pk"]), hi)
            g = pos["pk"] - ep
            if g >= tr_g:
                pos["sl"] = max(float(pos["sl"]), round(pos["pk"] - tr_off, 2))
                pos["be"] = True
            elif g >= be_g and not pos.get("be"):
                pos["sl"] = max(float(pos["sl"]), round(ep + 0.04, 2))
                pos["be"] = True
            if lo <= float(pos["sl"]):
                return True, float(pos["sl"]), "본절/추적"
    else:
        if hi >= float(pos["sl"]):
            return True, float(pos["sl"]), "본절/추적" if pos.get("be") else "손절"
        if not fresh:
            pos["pk"] = min(float(pos["pk"]), lo)
            g = ep - pos["pk"]
            if g >= tr_g:
                pos["sl"] = min(float(pos["sl"]), round(pos["pk"] + tr_off, 2))
                pos["be"] = True
            elif g >= be_g and not pos.get("be"):
                pos["sl"] = min(float(pos["sl"]), round(ep - 0.04, 2))
                pos["be"] = True
            if hi >= float(pos["sl"]):
                return True, float(pos["sl"]), "본절/추적"
    return False, 0.0, ""


def _finalize(st: dict, pos: dict, ex: float, rsn: str, now_kst: datetime, offset: float, send_tg) -> None:
    ep = float(pos["ep"])
    is_l = pos["dir"] == "LONG"
    pnl = round(((ex - ep) if is_l else (ep - ex)) - COST, 2)
    krw = int(pnl * DOLLAR_KRW)
    today = _sess_date(now_kst)
    if pnl < 0:
        dl = st.setdefault("daily_losses", {})
        dl[today] = int(dl.get(today, 0)) + 1
        for k in sorted(dl.keys())[:-7]:  # 최근 7일만 유지
            dl.pop(k, None)
    st["active_pos"] = None
    _save_cl_state(st)
    _log_event("EXIT", pos, ex, pnl, offset, rsn)
    tag = "✅ 익절" if pnl > 0 else "🛑 손절"
    send_tg(f"🛢️ [오일 청산 · {tag}] {pos['dir']} ({rsn})\n👉 청산가(HTS): {_fmt_cl(ex, offset)}\n💰 {pnl:+.2f}$ ({krw:+,d}원)")
    if pnl < 0 and st["daily_losses"].get(today, 0) >= 2:
        send_tg("🛑 [오일 서킷 브레이커 발동 · 오늘은 쉬어가자!] (2패 컷)")


def _check_1m_fill_and_exit(now_kst: datetime, st: dict, offset: float, fetch_tv_bars, send_tg) -> None:
    pos = st.get("active_pos")
    if not pos:
        return
    now_ts = now_kst.timestamp()
    try:
        b1 = fetch_tv_bars("1", 15, symbol=CL_TV_SYM)
    except Exception:
        b1 = None
    is_l = pos["dir"] == "LONG"
    just_filled_bar = None

    if pos.get("status") == "PENDING":
        ep = float(pos["ep"])
        created_ts = float(pos.get("created_ts", 0.0))
        if b1:
            for b in b1:
                if float(b["dt"].timestamp()) + 60.0 <= created_ts + 20.0:
                    continue  # 알림 이전에 끝난 봉
                if (is_l and float(b["low"]) <= ep - TICK) or ((not is_l) and float(b["high"]) >= ep + TICK):
                    just_filled_bar = b
                    break
        if just_filled_bar is None:
            if created_ts and now_ts - created_ts >= 600:  # 피드 장애여도 만료는 처리
                st["active_pos"] = None
                _save_cl_state(st)
                _log_event("EXPIRED", pos, ep, 0.0, offset, "10m_unfilled")
                send_tg(f"🛢️ [오일 미체결 만료] {pos['dir']} ({_fmt_cl(ep, offset)}) 10분 경과 취소")
            return
        pos["status"] = "OPEN"
        pos["fresh_ts"] = float(just_filled_bar["dt"].timestamp())
        pos["last_bar_ts"] = pos["fresh_ts"] - 1.0
        _save_cl_state(st)
        _log_event("FILLED", pos, ep, 0.0, offset)
        icon = "🟢 롱" if is_l else "🔴 숏"
        send_tg(f"🛢️ [오일 체결] {icon} 진입 ({_fmt_cl(ep, offset)}) · 손절 {_fmt_cl(pos['sl'], offset)}")

    # ---- OPEN 추적: 마지막 확인 이후의 1분봉을 모두 순회 ----
    if not b1:
        return
    last_ts = float(pos.get("last_bar_ts", 0.0))
    fresh_ts = float(pos.get("fresh_ts", -1.0))
    hit, ex, rsn = False, 0.0, ""
    for b in b1:
        ts = float(b["dt"].timestamp())
        if ts <= last_ts:
            continue
        hit, ex, rsn = _bar_step(pos, float(b["high"]), float(b["low"]), fresh=(ts == fresh_ts))
        if ts + 60.0 <= now_ts:
            pos["last_bar_ts"] = ts  # 완성된 봉만 '처리 완료'로 표시 (진행 중 봉은 다음 루프에서 재평가)
        if hit:
            break
    if hit:
        _finalize(st, pos, ex, rsn, now_kst, offset, send_tg)
    else:
        if _sess_hhmm_after_window(now_kst) and not pos.get("after_win_warned"):
            pos["after_win_warned"] = True
            send_tg(f"⏰ [오일 포지션 보유 중] HTS 주문 가능 시간 종료 — 손절 {_fmt_cl(pos['sl'], offset)} 스탑 주문이 걸려 있는지 확인하세요.")
        st["active_pos"] = pos
        _save_cl_state(st)


def _sess_hhmm_after_window(now_kst: datetime) -> bool:
    hhmm = now_kst.hour * 100 + now_kst.minute
    a, b = _entry_window()
    return b < hhmm < a  # 진입 창 밖 (예: 01:00 ~ 23:30)


def status_snapshot(fetch_tv_bars, now_kst: datetime | None = None) -> dict:
    """텔레그램 /오일 명령용 오일 봇 현황 스냅숏 (읽기 전용, 상태를 바꾸지 않는다)."""
    now_kst = now_kst or datetime.now(KST)
    st = _load_cl_state()
    sess = _sess_date(now_kst)
    sess_wd = (now_kst - timedelta(hours=6)).weekday()
    offset = float(st.get("offset", 0.0))
    price = None
    src = ""
    try:
        b = fetch_tv_bars("1", 2, symbol=CL_TV_SYM)
        if b:
            price = float(b[-1]["close"])
            src = CL_TV_SYM
    except Exception:
        price = None
    hhmm = now_kst.hour * 100 + now_kst.minute
    eia_avoid = False
    try:
        et = now_kst.astimezone(ET)
        eia_avoid = et.weekday() == 2 and 930 <= et.hour * 100 + et.minute <= 1130
    except Exception:
        eia_avoid = False
    st_pos = st.get("active_pos")
    pos = None
    if isinstance(st_pos, dict):
        pos = {
            "dir": st_pos.get("dir"),
            "ep": float(st_pos.get("ep", 0.0)),
            "sl": float(st_pos.get("sl", 0.0)),
            "status": st_pos.get("status", "PENDING"),
            "reason": st_pos.get("reason", ""),
            "created_ts": float(st_pos.get("created_ts", 0.0)),
            "pk": float(st_pos.get("pk", 0.0)),
        }
    return {
        "price": price,
        "source": src,
        "offset": offset,
        "pos": pos,
        "daily_losses": int(st.get("daily_losses", {}).get(sess, 0)),
        "in_window": _in_window(hhmm, _entry_window()),
        "window": _entry_window(),
        "eia_avoid": eia_avoid,
        "sess": sess,
        "weekday": sess_wd,
        "last_5m_bar": st.get("last_5m_bar", ""),
        "last_4h_bar": st.get("last_4h_bar", ""),
        "last_1w_sig_bar": st.get("last_1w_sig_bar", ""),
    }


def run_cl_cycle(now_kst: datetime, fetch_tv_bars, compute_indicators, send_tg, block_new: bool = False) -> None:
    st = _load_cl_state()
    sess = _sess_date(now_kst)
    sess_wd = (now_kst - timedelta(hours=6)).weekday()  # 금요일 밤~토요일 새벽도 금요일(4)

    # 청산/체결 추적은 요일과 무관하게 항상 수행 (금요일 밤 포지션 방치 방지)
    offset = _refresh_cl_offset(now_kst, st, fetch_tv_bars, send_tg) if sess_wd < 5 else float(st.get("offset", 0.0))
    _check_1m_fill_and_exit(now_kst, st, offset, fetch_tv_bars, send_tg)
    st = _load_cl_state()  # 추적 중 갱신된 상태 반영
    if sess_wd >= 5:
        return

    hhmm = now_kst.hour * 100 + now_kst.minute

    # 1) 주봉 20주 돈치안 돌파 + 슈퍼트렌드 (주봉 1개당 1회 알림, 22:30~23:30 하루 1회 점검)
    if (2230 <= hhmm <= 2330) and st.get("last_1w_date") != sess:
        st["last_1w_date"] = sess
        _save_cl_state(st)
        try:
            bw = fetch_tv_bars("W", 100, symbol=CL_TV_SYM)
            if bw and len(bw) >= 25:
                _compute(compute_indicators, bw)
                cur_w = bw[-2]  # 직전 확정 주봉
                wk_iso = cur_w["dt"].isoformat()
                if st.get("last_1w_sig_bar") != wk_iso:
                    hi20 = max(float(x["high"]) for x in bw[-22:-2])
                    lo20 = min(float(x["low"]) for x in bw[-22:-2])
                    cw = float(cur_w["close"])
                    st_w = int(cur_w.get("supertrend_dir", 1))
                    atr_w = max(1.0, float(cur_w.get("atr14", 3.0)))
                    sl_d = round(atr_w * 1.2, 2)
                    msg = None
                    if cw > hi20 and st_w == 1:
                        msg = (
                            f"🛢️ [오일 주봉 장기] 🟢 20주 신고가 돌파 + ST 롱\n"
                            f"👉 진입가: {_fmt_cl(cw, offset)}\n"
                            f"🛡️ 손절: {_fmt_cl(cw - sl_d, offset)} (-${sl_d:.2f})\n"
                            f"🎯 목표: 본절 +${sl_d * 1.2:.2f} · 추적 +${sl_d * 2.5:.2f}"
                        )
                    elif cw < lo20 and st_w == -1:
                        msg = (
                            f"🛢️ [오일 주봉 장기] 🔴 20주 신저가 이탈 + ST 숏\n"
                            f"👉 진입가: {_fmt_cl(cw, offset)}\n"
                            f"🛡️ 손절: {_fmt_cl(cw + sl_d, offset)} (-${sl_d:.2f})\n"
                            f"🎯 목표: 본절 +${sl_d * 1.2:.2f} · 추적 +${sl_d * 2.5:.2f}"
                        )
                    if msg:
                        send_tg(msg)
                        st["last_1w_sig_bar"] = wk_iso
                        _save_cl_state(st)
        except Exception:
            pass

    # 1-2) 4시간봉 슈퍼트렌드 전환 (22:00~01:30 KST, 10분 간격 점검)
    if (hhmm >= 2200 or hhmm <= 130) and time.time() - float(st.get("last_4h_try_ts", 0.0)) >= 600.0:
        st["last_4h_try_ts"] = time.time()
        _save_cl_state(st)
        try:
            b4 = fetch_tv_bars("240", 100, symbol=CL_TV_SYM)
            if b4 and len(b4) >= 65:
                b4_c = [b for b in b4 if b["dt"] + timedelta(hours=4, seconds=3) <= now_kst]
                if len(b4_c) >= 62:
                    b4_iso = b4_c[-1]["dt"].isoformat()
                    if st.get("last_4h_bar") != b4_iso:
                        st["last_4h_bar"] = b4_iso
                        _save_cl_state(st)
                        _compute(compute_indicators, b4_c)
                        cur4, prev4 = b4_c[-1], b4_c[-2]
                        st_cur = int(cur4.get("supertrend_dir", 1))
                        st_prev = int(prev4.get("supertrend_dir", 1))
                        if st_cur != st_prev:
                            c4 = float(cur4["close"])
                            atr4 = max(0.5, float(cur4.get("atr14", 1.5)))
                            sl4 = round(atr4 * 1.2, 2)
                            sgn = 1 if st_cur == 1 else -1
                            send_tg(
                                f"🛢️ [오일 4H 스윙 · 슈퍼트렌드 전환] {'🟢 롱' if sgn == 1 else '🔴 숏'}\n"
                                f"👉 진입가: {_fmt_cl(c4, offset)}\n"
                                f"🛡️ 손절: {_fmt_cl(c4 - sgn * sl4, offset)} (-${sl4:.2f})\n"
                                f"🎯 목표: 본절 +${sl4 * 1.2:.2f} · 추적 +${sl4 * 2.5:.2f}"
                            )
        except Exception:
            pass

    # 2) 5분봉 단타 (신규 진입 창 23:30~01:00, EIA 회피, 하루 2패 시 중단)
    if not _in_window(hhmm, _entry_window()):
        return
    try:
        et = now_kst.astimezone(ET)
        if et.weekday() == 2 and 930 <= et.hour * 100 + et.minute <= 1130:  # EIA(수 10:30 ET) 전후
            return
    except Exception:
        pass
    if int(st.get("daily_losses", {}).get(sess, 0)) >= 2:
        return
    if st.get("active_pos") is not None or block_new:
        return

    # 봉 마감 직후 1회만 평가 (second<=12 게이트 제거: 루프 지연으로 봉을 놓치지 않도록)
    bnd = now_kst.replace(minute=now_kst.minute - now_kst.minute % 5, second=0, microsecond=0)
    if (now_kst - bnd).total_seconds() < 2.0:
        return
    if st.get("last_5m_bar") == (bnd - timedelta(minutes=5)).isoformat():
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
    if (now_kst - last["dt"]).total_seconds() > 600:  # 피드 정지(오래된 봉) 시 신호 보류
        return
    st["last_5m_bar"] = bar_iso
    _save_cl_state(st)

    _compute(compute_indicators, b5, anchor=(18, 0))  # CL 세션 시작(18:00 ET) 앵커 VWAP
    last = b5[-1]
    c, o = float(last["close"]), float(last["open"])
    hi, lo = float(last["high"]), float(last["low"])
    e20, e60, vwap = float(last["ema20"]), float(last["ema60"]), float(last["vwap"])
    st_dir, rsi2 = int(last.get("supertrend_dir", 1)), float(last.get("rsi2", 50.0))
    atr5 = float(last.get("atr14", 0.0))
    if atr5 <= 0:
        return
    upg = _upg()

    hi12 = max(float(x["high"]) for x in b5[-13:-1])
    lo12 = min(float(x["low"]) for x in b5[-13:-1])
    wick_ok_l = (not upg["cl_sweep_wick"]) or (lo12 - lo) >= 0.3 * atr5
    wick_ok_s = (not upg["cl_sweep_wick"]) or (hi - hi12) >= 0.3 * atr5

    sdir = None
    reason = ""
    if lo < lo12 and c > lo12 and c > o and e20 > e60 and st_dir == 1 and wick_ok_l:
        sdir, reason = "LONG", "유동성 스윕 반등 (1시간 저점 털기)"
    elif hi > hi12 and c < hi12 and c < o and e20 < e60 and st_dir == -1 and wick_ok_s:
        sdir, reason = "SHORT", "유동성 스윕 반락 (1시간 고점 털기)"
    elif e20 > e60 and rsi2 <= 10.0 and c > vwap and st_dir == 1:
        sdir, reason = "LONG", "코너스 RSI(2)≤10 눌림"
    elif e20 < e60 and rsi2 >= 90.0 and c < vwap and st_dir == -1:
        sdir, reason = "SHORT", "코너스 RSI(2)≥90 반락"

    if not sdir:
        return

    sgn = 1 if sdir == "LONG" else -1
    sl_d = BASE_SL
    if upg["cl_atr_risk"]:
        sl_d = float(min(0.40, max(0.20, round(1.5 * atr5, 2))))
    mult = sl_d / BASE_SL
    pb = 0.0
    if upg["cl_pullback"]:
        pb = float(min(0.08, max(0.02, round(0.25 * atr5, 2))))
    ep = round(c - sgn * pb, 2)
    sl = round(ep - sgn * sl_d, 2)
    st["active_pos"] = {
        "dir": sdir, "ep": ep, "sl": sl, "pk": ep, "be": False, "status": "PENDING",
        "created_ts": now_kst.timestamp(), "sl_d": sl_d, "mult": mult, "reason": reason,
    }
    _save_cl_state(st)
    _log_event("SIGNAL", st["active_pos"], ep, 0.0, offset, reason)

    emoji_dir = "🟢 롱" if sdir == "LONG" else "🔴 숏"
    send_tg(
        f"🛢️ [오일 5m 단타 · {reason}] {emoji_dir}\n"
        f"👉 진입 지정가: {_fmt_cl(ep, offset)} (10분 내 미체결 시 취소)\n"
        f"🛡️ 손절: {_fmt_cl(sl, offset)} (-${sl_d:.2f} · -{sl_d * DOLLAR_KRW / 10000:.1f}만)\n"
        f"🎯 목표: +${BASE_BE_G * mult:.2f} (본절) · +${BASE_TR_G * mult:.2f} (추적)"
    )
