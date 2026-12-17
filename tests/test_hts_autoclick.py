"""HTS 마우스 도구 순수 로직 검증 — 네트워크·화면·윈도우 없이 실행.

python3 tests/test_hts_autoclick.py
"""
import os
import re
import sys
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "hts_autoclick"))
import core  # noqa: E402

PASS = FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", name)


KST = core.KST
T0 = datetime(2026, 12, 4, 23, 40, 0, tzinfo=KST)
SID = str(int(T0.timestamp()))


def doc(entry=27100.0, sl=27040.0, d="LONG", src="oanda", basis=40.5):
    return {"active_5m": None, "basis_offset": basis, "updated_at": T0.isoformat(),
            "active_1h": {"signal_id": SID, "dir": d, "entry": entry, "sl": sl, "source": src, "rule": "larry"}}


# 1) 가격 파싱
check("parse plain", core.parse_price("27065.00") == 27065.0)
check("parse with pct", core.parse_price("27064.75-2.14%") == 27064.75)
check("parse comma", core.parse_price("27,149.50") == 27149.5)
check("parse O as 0", core.parse_price("27O65.25") == 27065.25)
check("reject non-tick", core.parse_price("27065.10") is None)
check("reject pct only", core.parse_price("-2.14%") is None)
check("int", core.parse_int("보유 1") == 1 and core.parse_int("") is None)

# 2) 신호 변환: CFD면 보정폭 더함, CME면 그대로
s = core.parse_live_position(doc())
check("hts entry cfd", s.entry_hts == 27140.5 and s.sl_hts == 27080.5)
s2 = core.parse_live_position(doc(src="tv_cme"))
check("hts entry cme", s2.entry_hts == 27100.0)
check("tick rounding", core.parse_live_position(doc(basis=40.6)).entry_hts == 27140.5)
check("no position", core.parse_live_position({"active_1h": None}) is None)
check("bad sl side long", core.parse_live_position(doc(sl=27200.0)) is None)
check("bad sl side short", core.parse_live_position(doc(d="SHORT", sl=27000.0)) is None)
check("garbage", core.parse_live_position({"active_1h": {"dir": "LONG"}}) is None)

# 3) 진입 판정
lim = core.Limits()
st = core.DayState(day=core.trading_day(T0))
good = dict(hts_price=27141.0, position_qty=0, realized_usd=0.0, screen_ok=True)
check("ok", core.check_entry(s, T0 + timedelta(seconds=20), st, lim, **good).ok)
v = core.check_entry(s, T0 + timedelta(seconds=200), st, lim, **good)
check("stale", not v.ok and "오래됨" in v.reason)
v = core.check_entry(s, T0, st, lim, **{**good, "hts_price": 27160.0})
check("gap", not v.ok and "벗어남" in v.reason)
v = core.check_entry(s, T0, st, lim, **{**good, "position_qty": 1})
check("max position", not v.ok)
v = core.check_entry(s, T0, st, lim, **{**good, "position_qty": None})
check("qty unreadable halts", not v.ok and v.halt)
v = core.check_entry(s, T0, st, lim, **{**good, "screen_ok": False})
check("screen mismatch halts", not v.ok and v.halt)
v = core.check_entry(s, T0, st, lim, **{**good, "realized_usd": -300.0})
check("daily loss halts", not v.ok and v.halt)
v = core.check_entry(s, T0, core.DayState(seen_ids=[SID]), lim, **good)
check("duplicate id", not v.ok and "이미" in v.reason)
v = core.check_entry(s, T0, core.DayState(entries=2), lim, **good)
check("max entries", not v.ok)
v = core.check_entry(s, T0, core.DayState(consecutive_losses=2), lim, **good)
check("consec losses halt", not v.ok and v.halt)
noon = T0.replace(hour=12)
s_noon = core.Signal(SID, "LONG", 27140.5, 27080.5, "", noon, noon)
check("outside window", not core.check_entry(s_noon, noon, st, lim, **good).ok)
check("window wraps midnight", core.in_active_window(T0.replace(hour=1, minute=30), "22:00", "02:00"))
check("window end exclusive", not core.in_active_window(T0.replace(hour=2, minute=0), "22:00", "02:00"))

# 4) 호가 사다리
rows = [core.Row(27065.0 - 0.25 * i, 100 + 20 * i) for i in range(12)]
check("ladder ok", core.validate_ladder(rows)[0])
bad = rows[:5] + [core.Row(27000.0, 220)] + rows[6:]
check("ladder gap detected", not core.validate_ladder(bad)[0])
check("ladder short", not core.validate_ladder(rows[:3])[0])
check("ladder order", not core.validate_ladder(list(reversed(rows)))[0])
check("find row", core.find_row(rows, 27064.5).y == 140)
check("wheel up", core.wheel_needed(rows, 27100.0) == 1)
check("wheel down", core.wheel_needed(rows, 27000.0) == -1)
check("wheel none", core.wheel_needed(rows, 27063.0) == 0)
check("columns long", core.order_columns("LONG") == {"entry": "buy", "stop": "sell_mit"})
check("columns short", core.order_columns("SHORT") == {"entry": "sell", "stop": "buy_mit"})
check("stop text", "-60pt" in core.stop_text(s) and "$120" in core.stop_text(s))

# 4-1) 일부 줄만 읽혀도 직선으로 채우기 (재호님 PC 실측: 22px/틱, 5줄만 읽힘)
raw = [core.Row(27034.75, 459), core.Row(27033.75, 547), core.Row(27033.25, 591),
       core.Row(27032.75, 635), core.Row(27031.75, 723)]
full, ok, why = core.complete_ladder(raw, 440, 745)
check("complete ok", ok)
check("complete fills gaps", core.find_row(full, 27034.5).y == 481 and core.find_row(full, 27032.0).y == 701)
check("complete within box", all(440 <= r.y <= 745 for r in full) and len(full) >= 12)
check("complete misread", not core.complete_ladder(raw[:4] + [core.Row(27081.75, 723)], 440, 745)[1])
check("complete moved row", not core.complete_ladder(raw[:4] + [core.Row(27031.75, 730)], 440, 745)[1])
check("complete too few", not core.complete_ladder(raw[:2], 440, 745)[1])
check("complete order", not core.complete_ladder([core.Row(27030.0, 459)] + raw[1:], 440, 745)[1])
check("int O->0", core.parse_int("O") == 0)

# 4-2) 호가고정 OFF 대비: 마우스 아래 칸 확인
check("hover ok", core.hover_ok(rows, 27064.5, 140))
check("hover ok within tol", core.hover_ok(rows, 27064.5, 143))
shifted = [core.Row(r.price + 1.0, r.y) for r in rows]          # 호가창이 4틱 움직임
check("hover shifted", not core.hover_ok(shifted, 27064.5, 140))
check("hover between rows", not core.hover_ok(rows, 27064.5, 150))
check("hover empty", not core.hover_ok([], 27064.5, 140))
import app  # noqa: E402  (윈도우 모듈은 지연 import라 리눅스에서도 로드됨)
check("orders empty ok", not app._orders_without("", 27140.5))
check("orders right price", not app._orders_without("지정가 MNQZ26 매수 1 27,140.50 27,141.00", 27140.5))
check("orders wrong price", app._orders_without("지정가 MNQZ26 매수 1 27,150.50 27,141.00", 27140.5))

# 5) 날짜 경계(07:00 KST)
check("trading day before 7", core.trading_day(T0.replace(hour=6) + timedelta(days=1)) == "2026-12-04")
st2 = core.roll_day(core.DayState(day="2026-12-03", entries=2, halted_reason="x", seen_ids=["1"]), T0)
check("roll day resets", st2.entries == 0 and not st2.halted_reason and st2.seen_ids == ["1"])

# 6) 안전: 1·2단계 코드에 클릭 기능이 없어야 한다
for fn in ("win.py", "app.py", "core.py"):
    src = open(os.path.join(ROOT, "hts_autoclick", fn), encoding="utf-8").read()
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    check(f"no click in {fn}", not re.search(r"LEFTDOWN|RIGHTDOWN|0x0002|0x0008|double_click|left_click|SendInput|pyautogui", code))

# 7) 연습 모드만 모서리 정지 끔, Ctrl+Alt+Q는 모든 모드 유지
app_src = open(os.path.join(ROOT, "hts_autoclick", "app.py"), encoding="utf-8").read()
win_src = open(os.path.join(ROOT, "hts_autoclick", "win.py"), encoding="utf-8").read()
check("corner off only in practice", 'KillSwitch(STOP_FILE, corner=(mode != "practice"))' in app_src)
check("corner check gated", "if self.corner and x <=" in win_src)
check("hotkey not gated", "RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT" in win_src)

# 8) 연습 모드는 텔레그램 없음, 시작 알림은 로컬만
check("practice no telegram", 'Alerter(cfg, telegram=(mode != "practice"))' in app_src)
a = app.Alerter({"TELEGRAM_BOT_TOKEN": "x", "TELEGRAM_CHAT_ID": "y"}, telegram=False)
check("alerter disabled", a.token == "" and a.chat == "")
check("start local only", 'else " / 마우스 왼쪽 위 모서리"), local_only=True)' in app_src)

print(f"{PASS} PASS / {FAIL} FAIL")
sys.exit(1 if FAIL else 0)
